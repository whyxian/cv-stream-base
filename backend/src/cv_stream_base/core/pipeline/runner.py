from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import httpx

from cv_stream_base.config import MediaMtxConfig, StreamItemConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgorithmAdapter
from cv_stream_base.core.pipeline.renderer import FrameRenderer, OverlayLayer
from cv_stream_base.core.publish import VideoPublisher
from cv_stream_base.inference.dispatcher import AsyncInferenceDispatcher, SecondaryInferenceRequest
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleContext
from cv_stream_base.rules.state_machine import RuleStateSnapshot

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.rules.base import StreamRule
    from cv_stream_base.rules.coordinator import RuleCoordinator
    from cv_stream_base.rules.state_machine import RuleStateHub


_SNAPSHOT_PRUNE_LOCK = threading.Lock()
_SNAPSHOT_LAST_PRUNE: dict[Path, float] = {}
_SNAPSHOT_WRITES_SINCE_PRUNE: dict[Path, int] = {}
_SNAPSHOT_PRUNE_INTERVAL_SEC = 30.0


def _prune_snapshot_dir(snapshot_dir: Path, max_files: int) -> None:
    """带进程级锁与节流的抓拍目录清理，避免多路并发删除竞态与高频扫盘风暴。"""
    now = time.monotonic()
    with _SNAPSHOT_PRUNE_LOCK:
        writes = _SNAPSHOT_WRITES_SINCE_PRUNE.get(snapshot_dir, 0) + 1
        _SNAPSHOT_WRITES_SINCE_PRUNE[snapshot_dir] = writes
        elapsed = now - _SNAPSHOT_LAST_PRUNE.get(snapshot_dir, -1e18)
        # 仅在首次/达到时间窗/小配额或写入累积达到阈值时执行扫盘清理
        if max_files > 10 and writes < max(1, max_files // 4) and elapsed < _SNAPSHOT_PRUNE_INTERVAL_SEC:
            return
        _SNAPSHOT_LAST_PRUNE[snapshot_dir] = now
        _SNAPSHOT_WRITES_SINCE_PRUNE[snapshot_dir] = 0
        entries: list[tuple[float, Path]] = []
        for path in snapshot_dir.glob("*.jpg"):
            try:
                entries.append((path.stat().st_mtime, path))
            except OSError:
                continue
        excess = len(entries) - max_files
        if excess <= 0:
            return
        entries.sort(key=lambda item: item[0])
        for _, stale in entries[:excess]:
            with contextlib.suppress(OSError):
                stale.unlink()


class StreamPipeline:
    """
    单路摄像头的三段异步解耦处理管线：
      阶段1（RtspStream 拉流线程）-> 阶段2（算法调用 + 画框线程）-> 阶段3（FFmpeg 推流线程）
    """

    def __init__(
        self,
        config: StreamItemConfig,
        *,
        inference_client: AlgorithmAdapter,
        mediamtx: MediaMtxConfig,
        ffmpeg_bin: str,
        log_hub: LogHub,
        rules: list[StreamRule] | None = None,
        rule_names: Sequence[str] | None = None,
        rule_coordinator: RuleCoordinator | None = None,
        rule_state_hub: RuleStateHub | None = None,
        inference_dispatcher: AsyncInferenceDispatcher | None = None,
        db: AppDatabase | None = None,
        heartbeat_interval_sec: float = 30.0,
        extra_overlay_layers: Sequence[OverlayLayer] | None = None,
        alert_snapshot_dir: str | Path | None = None,
        alert_snapshot_max_files: int = 500,
    ) -> None:
        self.config, self.stream_id, self.name = config, config.stream_id, config.name
        self._inference_client = inference_client
        self._rules: list[StreamRule] = list(rules or [])
        self._rule_names: list[str] = list(rule_names or [])
        self._rule_coordinator, self._rule_state_hub, self._db = rule_coordinator, rule_state_hub, db
        self._inference_dispatcher = inference_dispatcher
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline", stream_id=self.stream_id)
        self._renderer = FrameRenderer(show_hud=True, extra_layers=extra_overlay_layers)
        self._heartbeat_interval = heartbeat_interval_sec
        self._alert_snapshot_dir = Path(alert_snapshot_dir) if alert_snapshot_dir else None
        self._alert_snapshot_max_files = max(1, int(alert_snapshot_max_files))
        self._bind_rule_contexts()

        self.ingest = RtspStream(config.rtsp_url, stream_id=config.stream_id, name=config.name, log_hub=log_hub)
        ing = self.ingest
        ing.set_fps(config.target_fps).set_resolution(config.width, config.height).set_aspect_mode(config.aspect_mode)
        ing.set_transport(config.transport).set_read_timeout(config.read_timeout_sec).set_reconnect(
            max_retries=config.reconnect.max_retries,
            base_delay=config.reconnect.base_delay_sec,
            max_delay=config.reconnect.max_delay_sec,
            backoff=config.reconnect.backoff_factor,
        )
        self.publisher: VideoPublisher | None = None
        if config.publish_enabled:
            pub = VideoPublisher(
                stream_id=config.stream_id,
                name=config.name,
                mediamtx_rtsp_base=mediamtx.rtsp_publish_base,
                webrtc_public_base=mediamtx.webrtc_public_base,
                hls_public_base=mediamtx.hls_public_base,
                rtsp_public_base=mediamtx.rtsp_public_base,
                ffmpeg_bin=ffmpeg_bin,
                log_hub=log_hub,
            )
            pub.set_fps(config.publish_fps).set_resolution(config.publish_width, config.publish_height)
            pub.set_bitrate(config.publish_bitrate).set_encoder(config.publish_encoder)
            pub.set_keepalive(True, placeholder_text=f"{config.stream_id}: Connecting...")
            self.publisher = pub

        self._stop_event = threading.Event()
        self._run_generation = self._processed_frames = self._algo_errors = 0
        self._avg_algo_ms = 0.0
        self._lifecycle_lock, self._rule_lock, self._metrics_lock = (
            threading.Lock(),
            threading.Lock(),
            threading.Lock(),
        )
        self._thread: threading.Thread | None = None
        self._started_at: float | None = None

    def _bind_rule_contexts(self) -> None:
        """为声明了 `bind_context(ctx)` 的单流规则注入异步二次推理上下文。"""
        dispatcher = self._inference_dispatcher
        if dispatcher is None:
            return
        for idx, rule in enumerate(self._rules):
            bind_fn = getattr(rule, "bind_context", None)
            if not callable(bind_fn):
                continue
            r_name = self._rule_names[idx] if idx < len(self._rule_names) else None

            def _make_submit(rule_name: str | None) -> Any:
                def _submit(
                    service_id: str,
                    packets: list[Any],
                    on_result: Any,
                    dedup_key: str | None,
                ) -> bool:
                    last_pkt = packets[-1]
                    req_trace = uuid.uuid4().hex[:10]

                    def _on_alerts(alerts: list[AlgoAlert]) -> None:
                        snap_path: str | None = None
                        if self._alert_snapshot_dir is not None and any(
                            a.level in ("WARNING", "ERROR") for a in alerts
                        ):
                            snap_path = self._save_alert_snapshot(last_pkt.image, last_pkt.frame_id, req_trace)
                        for alert in alerts:
                            self._dispatch_alert(
                                alert,
                                last_pkt.frame_id,
                                req_trace,
                                image_path=snap_path,
                                rule_id=rule_name,
                                rule_name=rule_name,
                                rule_scope="single",
                            )

                    return dispatcher.submit(
                        SecondaryInferenceRequest(
                            service_id=service_id,
                            packets=packets,
                            on_result=on_result,
                            on_alerts=_on_alerts,
                            dedup_key=dedup_key,
                        )
                    )

                return _submit

            bind_fn(RuleContext(_make_submit(r_name)))

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._run_generation += 1
            run_gen, stop_event = self._run_generation, threading.Event()
            self._stop_event, self._started_at = stop_event, time.time()
            self.ingest.start()
            try:
                if self.publisher:
                    self.publisher.start()
                thread = threading.Thread(
                    target=self._run_loop, args=(run_gen, stop_event), name=f"pipeline-{self.stream_id}", daemon=True
                )
                self._thread = thread
                thread.start()
            except Exception:
                self._run_generation += 1
                stop_event.set()
                self._thread = None
                for comp in (self.publisher, self.ingest):
                    if comp is not None:
                        with contextlib.suppress(Exception):
                            comp.stop()
                raise
            self._log_hub.register_stream(self.stream_id, name=self.name, metrics_provider=self.get_metrics)
            self._log.breadcrumb("pipeline_started", inference_service_id=self.config.inference_service_id)

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._run_generation += 1
            self._stop_event.set()
            self.ingest.stop()
            thread, self._thread = self._thread, None
            if thread is not None and thread.is_alive():
                thread.join(timeout=5.0)
            if self.publisher:
                self.publisher.stop()
            with self._rule_lock:
                for rule in self._rules:
                    with contextlib.suppress(Exception):
                        rule.reset()
                if self._rule_coordinator is not None:
                    self._rule_coordinator.remove_stream(self.stream_id)
                if self._rule_state_hub is not None:
                    self._rule_state_hub.clear_owner("single", self.stream_id)
            self._log_hub.unregister_stream(self.stream_id)
            self._log.breadcrumb("pipeline_stopped")

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_play_urls(self) -> dict[str, str]:
        return self.publisher.get_play_urls() if self.publisher else {}

    def get_metrics(self) -> dict[str, Any]:
        with self._metrics_lock:
            p, e, avg = self._processed_frames, self._algo_errors, self._avg_algo_ms
        return {
            "stream_id": self.stream_id,
            "name": self.name,
            "inference_service_id": self.config.inference_service_id,
            "running": self.is_running(),
            "processed_frames": p,
            "algo_errors": e,
            "avg_algo_ms": round(avg, 2),
            "ingest": self.ingest.get_metrics(),
            "publish": self.publisher.get_metrics() if self.publisher else None,
        }

    @staticmethod
    def _classify_algo_error(exc: Exception) -> ErrorCode:
        if isinstance(exc, httpx.TimeoutException):
            return ErrorCode.ALGO_TIMEOUT
        if isinstance(exc, httpx.HTTPStatusError):
            return ErrorCode.ALGO_HTTP_ERROR
        return (
            ErrorCode.ALGO_INVALID_RESPONSE
            if isinstance(exc, (json.JSONDecodeError, ValueError, KeyError))
            else ErrorCode.ALGO_RUNTIME_ERROR
        )

    def _maybe_emit_heartbeat(self, last_hb: float, frames: int) -> tuple[float, int]:
        now = time.monotonic()
        if self._heartbeat_interval <= 0 or (now - last_hb) < self._heartbeat_interval:
            return last_hb, frames
        with self._metrics_lock:
            avg = self._avg_algo_ms
        self._log.biz_info(
            message_key="log.biz.pipeline_heartbeat",
            message_params={
                "name": self.name,
                "window_sec": int(now - last_hb),
                "frames": frames,
                "avg_ms": f"{avg:.0f}",
            },
            context={"frames_interval": frames, "avg_algo_ms": round(avg, 2)},
        )
        return now, 0

    def _log_phase_b_error(self, stage: str, frame_id: int, trace_id: str, exc: Exception) -> None:
        self._log.breadcrumb("rule_error", stage=stage, frame_id=frame_id, error=type(exc).__name__)
        self._log.biz_error(
            f"Rule evaluation error on {self.name} ({stage}): {exc}",
            code=ErrorCode.SYS_UNEXPECTED,
            dev_msg=f"Rule evaluation failed on stream {self.stream_id} ({stage})",
            context={"stream_id": self.stream_id, "frame_id": frame_id, "stage": stage},
            exc=exc,
            frame_id=frame_id,
            trace_id=trace_id,
        )

    def _save_alert_snapshot(self, image: Any, frame_id: int, trace_id: str) -> str | None:
        """在告警瞬间保存带叠加图层的抓拍 JPEG（受目录配额上限保护），用于 events.image_path 取证。"""
        if self._alert_snapshot_dir is None or image is None:
            return None
        try:
            ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok:
                return None
            self._alert_snapshot_dir.mkdir(parents=True, exist_ok=True)
            out_path = (
                self._alert_snapshot_dir / f"{self.stream_id}_{int(time.time() * 1000)}_{frame_id}_{trace_id[:6]}.jpg"
            )
            out_path.write_bytes(encoded.tobytes())
            _prune_snapshot_dir(self._alert_snapshot_dir, self._alert_snapshot_max_files)
            return str(out_path)
        except Exception:
            return None

    def _dispatch_alert(
        self,
        alert: AlgoAlert,
        frame_id: int,
        trace_id: str,
        *,
        image_path: str | None = None,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: str | None = None,
    ) -> None:
        v = alert.voice
        voice = v.to_dict(fallback_text=t(v.text_key, **v.text_params) if v.text_key else "") if v else None
        log_fn = {"ERROR": self._log.biz_error, "WARNING": self._log.biz_warning}.get(alert.level, self._log.biz_info)
        resolved_rule = rule_id or (str(alert.detail.get("rule") or "").strip() or None)
        resolved_name = rule_name or resolved_rule
        resolved_scope = "single" if (rule_scope == "single" or (rule_scope is None and resolved_rule)) else None
        entry = log_fn(
            alert.message,
            message_key=alert.message_key,
            message_params=alert.message_params,
            context=alert.detail,
            frame_id=frame_id,
            trace_id=trace_id,
            voice=voice,
            rule_id=resolved_rule,
            rule_name=resolved_name,
            rule_scope=resolved_scope,
        )
        if alert.outcome is None and alert.level not in ("WARNING", "ERROR"):
            return
        record_fn = getattr(self._log_hub, "record_event", None)
        sink = record_fn if callable(record_fn) else (self._db.insert_event if self._db is not None else None)
        if sink is not None:
            summary = (
                entry.message
                if entry
                else (t(alert.message_key, **alert.message_params) if alert.message_key else alert.message)
            )
            sink(
                stream_id=self.stream_id,
                event_type=str(alert.detail.get("rule", "stream_alert")),
                level=alert.level,
                summary=summary,
                image_path=image_path,
                detail=alert.detail,
                station_id=self.config.station_id.strip() or self.stream_id,
                outcome=alert.outcome,
            )

    def _is_active(self, run_gen: int, stop_event: threading.Event) -> bool:
        return not stop_event.is_set() and run_gen == self._run_generation

    def _push_fallback(self, image: Any) -> None:
        if self.publisher:
            with contextlib.suppress(Exception):
                self.publisher.push(image)

    def _process_packet(self, packet: Any, run_gen: int, stop_event: threading.Event) -> bool:
        trace_id, t0 = uuid.uuid4().hex[:10], time.perf_counter()
        try:
            result = self._inference_client.process(packet)
        except Exception as exc:
            with self._metrics_lock:
                self._algo_errors += 1
            err_code = self._classify_algo_error(exc)
            self._log.breadcrumb("algo_error", frame_id=packet.frame_id, error=type(exc).__name__, code=err_code.value)
            self._log.biz_error(
                message_key="log.biz.pipeline_algo_error",
                message_params={"name": self.name},
                code=err_code,
                dev_msg=t("log.dev.pipeline_algo_error"),
                context={"inference_service_id": self.config.inference_service_id, "frame_id": packet.frame_id},
                exc=exc,
                frame_id=packet.frame_id,
                trace_id=trace_id,
            )
            self._push_fallback(packet.image)
            return False

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if result.inference_ms <= 0:
            result.inference_ms = elapsed_ms
        with self._metrics_lock:
            self._processed_frames += 1
            self._avg_algo_ms = elapsed_ms if self._avg_algo_ms == 0.0 else self._avg_algo_ms * 0.9 + elapsed_ms * 0.1

        raw_mono = packet.extra.get("capture_mono_ts")
        capture_mono = (
            float(raw_mono)
            if isinstance(raw_mono, (int, float))
            else time.monotonic() - max(0.0, time.time() - packet.capture_ts)
        )
        snapshot = FrameInferenceSnapshot(
            stream_id=self.stream_id,
            stream_name=self.name,
            frame_id=packet.frame_id,
            mono_ts=capture_mono,
            wall_ts=packet.capture_ts,
            result=result,
            frame=packet.image,
        )
        tagged_alerts: list[tuple[AlgoAlert, str | None, str | None, str | None]] = [
            (a, None, None, None) for a in result.alerts
        ]
        with self._rule_lock:
            if self._is_active(run_gen, stop_event):
                for idx, rule in enumerate(self._rules):
                    if not self._is_active(run_gen, stop_event):
                        break
                    try:
                        r_name = self._rule_names[idx] if idx < len(self._rule_names) else None
                        emitted = rule.evaluate(snapshot)
                        tagged_alerts.extend((a, r_name, r_name, "single") for a in emitted)
                        get_state = getattr(rule, "get_state_snapshot", None)
                        if self._rule_state_hub is not None and callable(get_state):
                            rs = get_state()
                            if isinstance(rs, RuleStateSnapshot) and self._is_active(run_gen, stop_event):
                                rs.binding_index = idx
                                self._rule_state_hub.publish(rs)
                    except Exception as exc:
                        self._log_phase_b_error(f"rule[{idx}]", packet.frame_id, trace_id, exc)
                if self._rule_coordinator is not None and self._is_active(run_gen, stop_event):
                    try:
                        self._rule_coordinator.publish(snapshot)
                    except Exception as exc:
                        self._log_phase_b_error("rule_coordinator", packet.frame_id, trace_id, exc)

        # 先执行图层叠加渲染与推流（确保告警抓拍图包含检测框与电子围栏，且异常时回退原始帧）
        rendered_frame: Any = packet.image
        try:
            rendered = self._renderer.render(packet, result, stream_name=self.name)
            rendered_frame = rendered
            if self.publisher:
                self.publisher.push(rendered)
        except Exception as exc:
            self._log.breadcrumb("render_error", frame_id=packet.frame_id, error=type(exc).__name__)
            self._log.biz_error(
                f"Render/publish error on {self.name}: {exc}",
                code=ErrorCode.SYS_UNEXPECTED,
                dev_msg=f"Render/publish failed on stream {self.stream_id}",
                context={"stream_id": self.stream_id, "frame_id": packet.frame_id},
                exc=exc,
                frame_id=packet.frame_id,
                trace_id=trace_id,
            )
            if self.publisher:
                with contextlib.suppress(Exception):
                    self.publisher.push(packet.image)

        if self._is_active(run_gen, stop_event) and tagged_alerts:
            snapshot_path: str | None = None
            if self._alert_snapshot_dir is not None and any(
                a.level in ("WARNING", "ERROR") for a, _, _, _ in tagged_alerts
            ):
                snapshot_path = self._save_alert_snapshot(rendered_frame, packet.frame_id, trace_id)
            for idx, (alert, r_id, r_name, r_scope) in enumerate(tagged_alerts):
                if not self._is_active(run_gen, stop_event):
                    break
                try:
                    self._dispatch_alert(
                        alert,
                        packet.frame_id,
                        trace_id,
                        image_path=snapshot_path,
                        rule_id=r_id,
                        rule_name=r_name,
                        rule_scope=r_scope,
                    )
                except Exception as exc:
                    self._log_phase_b_error(f"alert[{idx}]", packet.frame_id, trace_id, exc)
        return True

    def _run_loop(self, run_gen: int | None = None, stop_event: threading.Event | None = None) -> None:
        run_gen = self._run_generation if run_gen is None else run_gen
        stop_event = self._stop_event if stop_event is None else stop_event
        last_heartbeat, frames_since_heartbeat = time.monotonic(), 0
        while not stop_event.is_set():
            packet = self.ingest.get_latest_frame(timeout=0.5, only_new=True)
            if packet is not None and self._process_packet(packet, run_gen, stop_event):
                frames_since_heartbeat += 1
            last_heartbeat, frames_since_heartbeat = self._maybe_emit_heartbeat(last_heartbeat, frames_since_heartbeat)
