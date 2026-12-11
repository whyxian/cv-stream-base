from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from cv_stream_base.config import MediaMtxConfig, StreamItemConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import RtspStream
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgorithmAdapter
from cv_stream_base.core.pipeline.renderer import FrameRenderer
from cv_stream_base.core.publish import VideoPublisher
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.state_machine import RuleStateSnapshot

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.rules.base import StreamRule
    from cv_stream_base.rules.coordinator import RuleCoordinator
    from cv_stream_base.rules.state_machine import RuleStateHub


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
        rule_coordinator: RuleCoordinator | None = None,
        rule_state_hub: RuleStateHub | None = None,
        db: AppDatabase | None = None,
        heartbeat_interval_sec: float = 30.0,
    ) -> None:
        self.config = config
        self.stream_id = config.stream_id
        self.name = config.name
        self._inference_client = inference_client
        self._rules: list[StreamRule] = list(rules or [])
        self._rule_coordinator = rule_coordinator
        self._rule_state_hub = rule_state_hub
        self._db = db
        self._log_hub = log_hub
        self._log = log_hub.get_logger("pipeline", stream_id=self.stream_id)
        self._renderer = FrameRenderer(show_hud=True)
        self._heartbeat_interval = heartbeat_interval_sec

        # 1) 装配阶段1：按流配置初始化 RTSP 拉流器
        self.ingest = (
            RtspStream(config.rtsp_url, stream_id=config.stream_id, name=config.name, log_hub=log_hub)
            .set_fps(config.target_fps)
            .set_resolution(config.width, config.height)
            .set_aspect_mode(config.aspect_mode)
            .set_transport(config.transport)
            .set_read_timeout(config.read_timeout_sec)
            .set_reconnect(
                max_retries=config.reconnect.max_retries,
                base_delay=config.reconnect.base_delay_sec,
                max_delay=config.reconnect.max_delay_sec,
                backoff=config.reconnect.backoff_factor,
            )
        )

        # 2) 装配阶段3：开启推流时初始化 FFmpeg 推流器，并启用连接中占位帧保活
        self.publisher: VideoPublisher | None = None
        if config.publish_enabled:
            self.publisher = (
                VideoPublisher(
                    stream_id=config.stream_id,
                    name=config.name,
                    mediamtx_rtsp_base=mediamtx.rtsp_publish_base,
                    webrtc_public_base=mediamtx.webrtc_public_base,
                    hls_public_base=mediamtx.hls_public_base,
                    rtsp_public_base=mediamtx.rtsp_public_base,
                    ffmpeg_bin=ffmpeg_bin,
                    log_hub=log_hub,
                )
                .set_fps(config.publish_fps)
                .set_resolution(config.publish_width, config.publish_height)
                .set_bitrate(config.publish_bitrate)
                .set_encoder(config.publish_encoder)
                .set_keepalive(True, placeholder_text=f"{config.stream_id}: Connecting...")
            )

        self._stop_event = threading.Event()
        self._run_generation: int = 0
        self._lifecycle_lock = threading.Lock()
        self._rule_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._metrics_lock = threading.Lock()
        self._processed_frames = 0
        self._algo_errors = 0
        self._avg_algo_ms = 0.0
        self._started_at: float | None = None

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._run_generation += 1
            run_gen = self._run_generation
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._started_at = time.time()
            self.ingest.start()
            try:
                if self.publisher:
                    self.publisher.start()

                thread = threading.Thread(
                    target=self._run_loop,
                    args=(run_gen, stop_event),
                    name=f"pipeline-{self.stream_id}",
                    daemon=True,
                )
                self._thread = thread
                thread.start()
            except Exception:
                self._run_generation += 1
                stop_event.set()
                self._thread = None
                if self.publisher:
                    with contextlib.suppress(Exception):
                        self.publisher.stop()
                with contextlib.suppress(Exception):
                    self.ingest.stop()
                raise

            # 向 LogHub 注册实时指标回调（仅在真正启动后注册，避免未启动管线泄漏引用）
            self._log_hub.register_stream(
                self.stream_id,
                name=self.name,
                metrics_provider=self.get_metrics,
            )
            self._log.breadcrumb("pipeline_started", inference_service_id=self.config.inference_service_id)

    def stop(self) -> None:
        with self._lifecycle_lock:
            # 1) 递增代次并置位当前 run 的停止事件，先停拉流器以解除 get_latest_frame() 阻塞
            self._run_generation += 1
            self._stop_event.set()
            self.ingest.stop()
            # 2) 清空线程引用防 join 超时后卡死后续 start()，等待处理线程退出后再停推流器
            thread = self._thread
            self._thread = None
            if thread is not None and thread.is_alive():
                thread.join(timeout=5.0)
            if self.publisher:
                self.publisher.stop()
            # 3) 在 _rule_lock 保护下清理规则状态，防止超时残留线程在 stop() 后回写幽灵状态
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
            processed = self._processed_frames
            algo_errors = self._algo_errors
            avg_algo_ms = self._avg_algo_ms
        return {
            "stream_id": self.stream_id,
            "name": self.name,
            "inference_service_id": self.config.inference_service_id,
            "running": self.is_running(),
            "processed_frames": processed,
            "algo_errors": algo_errors,
            "avg_algo_ms": round(avg_algo_ms, 2),
            "ingest": self.ingest.get_metrics(),
            "publish": self.publisher.get_metrics() if self.publisher else None,
        }

    @staticmethod
    def _classify_algo_error(exc: Exception) -> ErrorCode:
        """将推理/解析异常细分为超时、HTTP 状态异常、响应格式异常与运行时兜底错误码。"""
        if isinstance(exc, httpx.TimeoutException):
            return ErrorCode.ALGO_TIMEOUT
        if isinstance(exc, httpx.HTTPStatusError):
            return ErrorCode.ALGO_HTTP_ERROR
        if isinstance(exc, (json.JSONDecodeError, ValueError, KeyError)):
            return ErrorCode.ALGO_INVALID_RESPONSE
        return ErrorCode.ALGO_RUNTIME_ERROR

    def _maybe_emit_heartbeat(self, last_heartbeat: float, frames_since_heartbeat: int) -> tuple[float, int]:
        now = time.monotonic()
        if self._heartbeat_interval > 0 and (now - last_heartbeat) >= self._heartbeat_interval:
            with self._metrics_lock:
                avg_ms = self._avg_algo_ms
            self._log.biz_info(
                message_key="log.biz.pipeline_heartbeat",
                message_params={
                    "name": self.name,
                    "window_sec": int(now - last_heartbeat),
                    "frames": frames_since_heartbeat,
                    "avg_ms": f"{avg_ms:.0f}",
                },
                context={
                    "frames_interval": frames_since_heartbeat,
                    "avg_algo_ms": round(avg_ms, 2),
                },
            )
            return now, 0
        return last_heartbeat, frames_since_heartbeat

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

    def _dispatch_alert(self, alert: AlgoAlert, frame_id: int, trace_id: str) -> None:
        voice_dict = (
            alert.voice.to_dict(
                fallback_text=(t(alert.voice.text_key, **alert.voice.text_params) if alert.voice.text_key else "")
            )
            if alert.voice is not None
            else None
        )
        entry = None
        if alert.level == "ERROR":
            entry = self._log.biz_error(
                alert.message,
                message_key=alert.message_key,
                message_params=alert.message_params,
                context=alert.detail,
                frame_id=frame_id,
                trace_id=trace_id,
                voice=voice_dict,
            )
        elif alert.level == "WARNING":
            entry = self._log.biz_warning(
                alert.message,
                message_key=alert.message_key,
                message_params=alert.message_params,
                context=alert.detail,
                frame_id=frame_id,
                trace_id=trace_id,
                voice=voice_dict,
            )
        else:
            entry = self._log.biz_info(
                alert.message,
                message_key=alert.message_key,
                message_params=alert.message_params,
                context=alert.detail,
                frame_id=frame_id,
                trace_id=trace_id,
                voice=voice_dict,
            )
        if alert.level in ("WARNING", "ERROR"):
            summary = (
                entry.message
                if entry is not None
                else (t(alert.message_key, **alert.message_params) if alert.message_key else alert.message)
            )
            record_fn = getattr(self._log_hub, "record_event", None)
            if callable(record_fn):
                record_fn(
                    stream_id=self.stream_id,
                    event_type=str(alert.detail.get("rule", "stream_alert")),
                    level=alert.level,
                    summary=summary,
                    detail=alert.detail,
                )
            elif self._db is not None:
                self._db.insert_event(
                    stream_id=self.stream_id,
                    event_type=str(alert.detail.get("rule", "stream_alert")),
                    level=alert.level,
                    summary=summary,
                    detail=alert.detail,
                )

    def _run_loop(
        self,
        run_gen: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        if run_gen is None:
            run_gen = self._run_generation
        if stop_event is None:
            stop_event = self._stop_event
        last_heartbeat = time.monotonic()
        frames_since_heartbeat = 0

        while not stop_event.is_set():
            # 1) 阻塞等待拉流侧产出新帧（only_new=True 防止算法对同一帧重复推理）
            packet = self.ingest.get_latest_frame(timeout=0.5, only_new=True)
            if packet is None:
                last_heartbeat, frames_since_heartbeat = self._maybe_emit_heartbeat(
                    last_heartbeat, frames_since_heartbeat
                )
                continue

            # 2) 阶段A：算法推理（独立 try/except，确保仅推理异常计入 ALGO_* 错误）
            trace_id = uuid.uuid4().hex[:10]
            t0 = time.perf_counter()
            try:
                result = self._inference_client.process(packet)
            except Exception as exc:
                with self._metrics_lock:
                    self._algo_errors += 1
                err_code = self._classify_algo_error(exc)
                self._log.breadcrumb(
                    "algo_error", frame_id=packet.frame_id, error=type(exc).__name__, code=err_code.value
                )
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
                if self.publisher:
                    self.publisher.push(packet.image)
                last_heartbeat, frames_since_heartbeat = self._maybe_emit_heartbeat(
                    last_heartbeat, frames_since_heartbeat
                )
                continue

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if result.inference_ms <= 0:
                result.inference_ms = elapsed_ms

            with self._metrics_lock:
                self._processed_frames += 1
                self._avg_algo_ms = (
                    elapsed_ms if self._avg_algo_ms == 0.0 else self._avg_algo_ms * 0.9 + elapsed_ms * 0.1
                )
            frames_since_heartbeat += 1

            # 3) 阶段B：单流规则评估、跨流协调器上报与告警路由（逐规则/逐告警隔离，互不阻断）
            raw_capture_mono = packet.extra.get("capture_mono_ts")
            capture_mono = (
                float(raw_capture_mono)
                if isinstance(raw_capture_mono, (int, float))
                else time.monotonic() - max(0.0, time.time() - packet.capture_ts)
            )
            snapshot = FrameInferenceSnapshot(
                stream_id=self.stream_id,
                stream_name=self.name,
                frame_id=packet.frame_id,
                mono_ts=capture_mono,
                wall_ts=packet.capture_ts,
                result=result,
            )
            all_alerts: list[AlgoAlert] = list(result.alerts)
            with self._rule_lock:
                if not stop_event.is_set() and run_gen == self._run_generation:
                    for binding_idx, rule in enumerate(self._rules):
                        if stop_event.is_set() or run_gen != self._run_generation:
                            break
                        try:
                            all_alerts.extend(rule.evaluate(snapshot))
                            if (
                                self._rule_state_hub is not None
                                and not stop_event.is_set()
                                and run_gen == self._run_generation
                            ):
                                get_state_fn = getattr(rule, "get_state_snapshot", None)
                                if callable(get_state_fn):
                                    rule_state = get_state_fn()
                                    if (
                                        isinstance(rule_state, RuleStateSnapshot)
                                        and not stop_event.is_set()
                                        and run_gen == self._run_generation
                                    ):
                                        rule_state.binding_index = binding_idx
                                        self._rule_state_hub.publish(rule_state)
                        except Exception as exc:
                            self._log_phase_b_error(f"rule[{binding_idx}]", packet.frame_id, trace_id, exc)

                    if (
                        self._rule_coordinator is not None
                        and not stop_event.is_set()
                        and run_gen == self._run_generation
                    ):
                        try:
                            self._rule_coordinator.publish(snapshot)
                        except Exception as exc:
                            self._log_phase_b_error("rule_coordinator", packet.frame_id, trace_id, exc)

            if not stop_event.is_set() and run_gen == self._run_generation:
                for alert_idx, alert in enumerate(all_alerts):
                    if stop_event.is_set() or run_gen != self._run_generation:
                        break
                    try:
                        self._dispatch_alert(alert, packet.frame_id, trace_id)
                    except Exception as exc:
                        self._log_phase_b_error(f"alert[{alert_idx}]", packet.frame_id, trace_id, exc)

            # 4) 阶段C：渲染检测框与 HUD 状态条并推流（独立隔离，失败时兜底透传原图）
            try:
                rendered = self._renderer.render(packet, result, stream_name=self.name)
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

            # 5) 定时发送业务心跳摘要（即使流停滞无帧也会定期上报）
            last_heartbeat, frames_since_heartbeat = self._maybe_emit_heartbeat(last_heartbeat, frames_since_heartbeat)
