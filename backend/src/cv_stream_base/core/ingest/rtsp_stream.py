from __future__ import annotations

import contextlib
import math
import threading
import time
from typing import Any, Literal

import av
from av.error import InvalidDataError

from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest.models import AspectMode, FramePacket, IngestMetrics, StreamState
from cv_stream_base.core.ingest.transforms import transform_frame
from cv_stream_base.core.logging import ErrorCode, LogHub, ScopedLogger, sanitize_url

_MAX_IO_TIMEOUT_SEC = 5.0


def _check_positive(value: float | int, msg: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(msg)
    return float(value)


def _pos_int(value: float | int, msg: str) -> int:
    if (iv := int(_check_positive(value, msg))) <= 0:
        raise ValueError(msg)
    return iv


class RtspStream:
    """基于 PyAV（FFmpeg C 绑定）的低延迟 RTSP 视频流拉取器（单槽保新、懒转换与断连退避）。"""

    def __init__(
        self,
        rtsp_url: str,
        *,
        stream_id: str | None = None,
        name: str | None = None,
        log_hub: LogHub | None = None,
    ) -> None:
        self.rtsp_url = rtsp_url
        self.stream_id = stream_id or f"stream_{id(self)}"
        self.name = name or self.stream_id
        self._log_hub = log_hub
        self._log: ScopedLogger | None = (
            log_hub.get_logger("rtsp_ingest", stream_id=self.stream_id) if log_hub else None
        )

        self._target_fps, self._read_timeout_sec = 12.0, 5.0
        self._width: int | None = None
        self._height: int | None = None
        self._aspect_mode = AspectMode.LETTERBOX
        self._aspect_ratio: tuple[int, int] | None = None
        self._transport: Literal["tcp", "udp"] = "tcp"
        self._max_retries = -1
        self._retry_base_delay, self._retry_max_delay, self._retry_backoff = 1.0, 30.0, 2.0

        self._stop_event = threading.Event()
        self._run_generation = self._last_consumed_id = 0
        self._lifecycle_lock, self._config_lock, self._metrics_lock = (
            threading.Lock(),
            threading.Lock(),
            threading.Lock(),
        )
        self._slot_cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._draining_threads: list[threading.Thread] = []
        self._latest_packet: FramePacket | None = None
        self._metrics = IngestMetrics(stream_id=self.stream_id)

    # ---- 链式配置方法 ----

    def _set_cfg(self, **kw: Any) -> RtspStream:
        with self._config_lock:
            for k, v in kw.items():
                setattr(self, k, v)
        return self

    def set_fps(self, fps: float) -> RtspStream:
        return self._set_cfg(_target_fps=_check_positive(fps, "fps must be finite and > 0"))

    def set_resolution(self, width: int | None, height: int | None) -> RtspStream:
        pw = _pos_int(width, "width must be > 0") if width is not None else None
        ph = _pos_int(height, "height must be > 0") if height is not None else None
        return self._set_cfg(_width=pw, _height=ph)

    def set_aspect_mode(self, mode: AspectMode | str) -> RtspStream:
        return self._set_cfg(_aspect_mode=mode if isinstance(mode, AspectMode) else AspectMode(mode))

    def set_aspect_ratio(self, w: int, h: int) -> RtspStream:
        return self._set_cfg(
            _aspect_ratio=(
                _pos_int(w, "aspect ratio components must be > 0"),
                _pos_int(h, "aspect ratio components must be > 0"),
            )
        )

    def set_transport(self, transport: Literal["tcp", "udp"]) -> RtspStream:
        return self._set_cfg(_transport=transport)

    def set_read_timeout(self, seconds: float) -> RtspStream:
        return self._set_cfg(_read_timeout_sec=_check_positive(seconds, "read timeout must be finite and > 0"))

    def set_reconnect(
        self, *, max_retries: int = -1, base_delay: float = 1.0, max_delay: float = 30.0, backoff: float = 2.0
    ) -> RtspStream:
        if not (math.isfinite(base_delay) and math.isfinite(max_delay) and math.isfinite(backoff)):
            raise ValueError("reconnect parameters must be finite")
        with self._config_lock:
            self._max_retries = max_retries
            self._retry_base_delay = max(0.1, float(base_delay))
            self._retry_max_delay = max(self._retry_base_delay, float(max_delay))
            self._retry_backoff = max(1.0, float(backoff))
        return self

    # ---- 生命周期管理 ----

    def _drain_pending_threads(self) -> None:
        """启动新拉流线程前等待残留退出线程释放相机 RTSP 会话，避免并发打爆相机连接上限。"""
        self._draining_threads = [thr for thr in self._draining_threads if thr.is_alive()]
        if not self._draining_threads:
            return
        with self._config_lock:
            wait_sec = min(self._read_timeout_sec, _MAX_IO_TIMEOUT_SEC)
        for old_thread in list(self._draining_threads):
            old_thread.join(timeout=wait_sec)
        self._draining_threads = [thr for thr in self._draining_threads if thr.is_alive()]

    def start(self) -> RtspStream:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._drain_pending_threads()
            self._run_generation += 1
            run_gen, stop_event = self._run_generation, threading.Event()
            self._stop_event = stop_event
            with self._metrics_lock:
                self._metrics.state = StreamState.CONNECTING
            thread = threading.Thread(
                target=self._run_loop, args=(run_gen, stop_event), name=f"rtsp-ingest-{self.stream_id}", daemon=True
            )
            self._thread = thread
            thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        with self._lifecycle_lock:
            self._run_generation += 1
            self._stop_event.set()
            with self._slot_cond:
                self._slot_cond.notify_all()
            thread, self._thread = self._thread, None
            if thread is not None and thread.is_alive():
                thread.join(timeout=timeout)
                if thread.is_alive():
                    self._draining_threads = [thr for thr in self._draining_threads if thr.is_alive()]
                    self._draining_threads.append(thread)
                    if self._log:
                        self._log.breadcrumb("rtsp_stop_draining", thread_name=thread.name)
            with self._metrics_lock:
                self._metrics.state = StreamState.STOPPED
        if self._log:
            self._log.breadcrumb("stopped")
            self._log.dev_info(t("log.dev.rtsp_stopped"))

    def __enter__(self) -> RtspStream:
        return self.start()

    def __exit__(self, *_: Any) -> None:
        self.stop()

    # ---- 消费端取帧接口 ----

    def get_latest_frame(
        self, *, timeout: float | None = 1.0, only_new: bool = True, last_frame_id: int | None = None
    ) -> FramePacket | None:
        """获取当前最新一帧（`only_new=True` 时等待新帧，支持多消费端传入 `last_frame_id`）。"""
        with self._slot_cond:
            if not only_new:
                return self._latest_packet
            cursor = self._last_consumed_id if last_frame_id is None else last_frame_id
            _has_new = lambda: (  # noqa: E731
                (self._latest_packet is not None and self._latest_packet.frame_id > cursor) or self._stop_event.is_set()
            )
            if not _has_new():
                self._slot_cond.wait_for(_has_new, timeout=timeout)
            if self._stop_event.is_set() or self._latest_packet is None or self._latest_packet.frame_id <= cursor:
                return None
            self._last_consumed_id = max(self._last_consumed_id, self._latest_packet.frame_id)
            return self._latest_packet

    def get_config_summary(self) -> dict[str, Any]:
        with self._config_lock:
            return {
                "stream_id": self.stream_id,
                "rtsp_url": sanitize_url(self.rtsp_url),
                "target_fps": self._target_fps,
                "width": self._width,
                "height": self._height,
                "aspect_mode": self._aspect_mode.value,
                "aspect_ratio": self._aspect_ratio,
                "transport": self._transport,
                "read_timeout_sec": self._read_timeout_sec,
                "max_retries": self._max_retries,
            }

    def get_metrics(self) -> dict[str, Any]:
        with self._metrics_lock:
            return {**self._metrics.to_dict(), "config": self.get_config_summary()}

    def _build_av_options(
        self, *, read_timeout_sec: float | None = None, transport: str | None = None
    ) -> dict[str, str]:
        if read_timeout_sec is None or transport is None:
            with self._config_lock:
                read_timeout_sec = self._read_timeout_sec if read_timeout_sec is None else read_timeout_sec
                transport = self._transport if transport is None else transport
        io_timeout = min(read_timeout_sec, _MAX_IO_TIMEOUT_SEC)
        timeout_us = str(int(io_timeout * 1_000_000))
        options: dict[str, str] = {"fflags": "nobuffer", "flags": "low_delay", "rw_timeout": timeout_us}
        if self.rtsp_url.lower().startswith(("rtsp://", "rtsps://")):
            options.update({"rtsp_transport": transport, "timeout": timeout_us, "max_delay": "500000"})
        return options

    def _set_state_if_active(
        self, run_gen: int, stop_event: threading.Event, state: StreamState, *, clear_error: bool = False
    ) -> bool:
        with self._metrics_lock:
            if stop_event.is_set() or run_gen != self._run_generation:
                return False
            self._metrics.state = state
            if clear_error:
                self._metrics.last_error = None
            return True

    def _handle_connect_error(
        self, run_gen: int, stop_event: threading.Event, exc: Exception, attempt: int
    ) -> float | None:
        sanitized_err = sanitize_url(f"{type(exc).__name__}: {exc}")
        with self._metrics_lock:
            if not stop_event.is_set() and run_gen == self._run_generation:
                self._metrics.reconnect_count += 1
                self._metrics.last_error = sanitized_err
        err_code = self._classify_error(exc)
        with self._config_lock:
            max_retries, base_delay, max_delay, backoff = (
                self._max_retries,
                self._retry_base_delay,
                self._retry_max_delay,
                self._retry_backoff,
            )
        exhausted = 0 <= max_retries < attempt
        try:
            delay = min(max_delay, base_delay * (backoff ** min(max(attempt - 1, 0), 30)))
        except OverflowError:
            delay = max_delay
        self._set_state_if_active(run_gen, stop_event, StreamState.ERROR if exhausted else StreamState.RECONNECTING)
        if self._log:
            if exhausted:
                self._log.breadcrumb("retry_exhausted", attempts=attempt - 1)
                self._log.biz_error(
                    message_key="log.biz.rtsp_retry_exhausted",
                    message_params={"name": self.name, "max_retries": max_retries},
                    code=ErrorCode.RTSP_RETRY_EXHAUSTED,
                    dev_msg=t("log.dev.rtsp_retry_exhausted"),
                    context=self.get_config_summary(),
                    exc=exc,
                )
            else:
                self._log.breadcrumb(
                    "reconnect_scheduled", attempt=attempt, delay_sec=round(delay, 2), error_code=err_code.value
                )
                self._log.biz_error(
                    message_key="log.biz.rtsp_reconnecting",
                    message_params={"name": self.name, "delay": f"{delay:.1f}", "attempt": attempt},
                    code=err_code,
                    dev_msg=t("log.dev.rtsp_connect_error"),
                    context={"attempt": attempt, "delay_sec": delay, **self.get_config_summary()},
                    exc=exc,
                )
        return None if exhausted else delay

    def _run_loop(self, run_gen: int | None = None, stop_event: threading.Event | None = None) -> None:
        run_gen = self._run_generation if run_gen is None else run_gen
        stop_event = self._stop_event if stop_event is None else stop_event
        attempt, had_connected_once = 0, False

        while not stop_event.is_set():
            with self._config_lock:
                read_timeout_sec, transport = self._read_timeout_sec, self._transport
            av_options = self._build_av_options(read_timeout_sec=read_timeout_sec, transport=transport)
            if not self._set_state_if_active(
                run_gen, stop_event, StreamState.RECONNECTING if attempt > 0 else StreamState.CONNECTING
            ):
                break
            if self._log:
                self._log.breadcrumb("connecting", attempt=attempt, url=sanitize_url(self.rtsp_url))

            container = None
            io_timeout = min(read_timeout_sec, _MAX_IO_TIMEOUT_SEC)
            try:
                container = av.open(self.rtsp_url, options=av_options, timeout=(io_timeout, io_timeout))
                if stop_event.is_set():
                    break
                if not container.streams.video:
                    raise RuntimeError("No video stream found in container")
                video_stream = container.streams.video[0]
                video_stream.thread_type = "SLICE"
                if not self._set_state_if_active(run_gen, stop_event, StreamState.RUNNING, clear_error=True):
                    break

                if self._log:
                    safe_url = sanitize_url(self.rtsp_url)
                    self._log.breadcrumb("connected", attempt=attempt)
                    self._log.dev_info(t("log.dev.rtsp_connected"), attempt=attempt, url=safe_url, transport=transport)
                    reconn = had_connected_once and attempt > 0
                    self._log.biz_info(
                        message_key="log.biz.rtsp_reconnected" if reconn else "log.biz.rtsp_connected",
                        message_params={"name": self.name},
                        dev_msg=t("log.biz.rtsp_reconnected", name=self.name)
                        if reconn
                        else t("log.dev.rtsp_connected"),
                        context={"attempt": attempt, "url": safe_url} if reconn else {"url": safe_url},
                    )

                had_connected_once, attempt = True, 0
                next_emit_mono, fps_window_start = 0.0, time.monotonic()
                decoded_in_window = emitted_in_window = consecutive_decode_errors = 0

                for av_packet in container.demux(video_stream):
                    if stop_event.is_set():
                        break
                    try:
                        frames = av_packet.decode()
                        consecutive_decode_errors = 0
                    except InvalidDataError as exc:
                        consecutive_decode_errors += 1
                        if consecutive_decode_errors >= 5:
                            raise
                        if self._log:
                            self._log.breadcrumb(
                                "rtsp_decode_packet_skipped",
                                consecutive=consecutive_decode_errors,
                                error=sanitize_url(str(exc)),
                            )
                        continue

                    for frame in frames:
                        if stop_event.is_set():
                            break
                        now_mono = time.monotonic()
                        decoded_in_window += 1
                        with self._metrics_lock:
                            self._metrics.total_decoded_frames += 1
                            if (elapsed := now_mono - fps_window_start) >= 1.0:
                                self._metrics.src_fps, self._metrics.out_fps = (
                                    decoded_in_window / elapsed,
                                    emitted_in_window / elapsed,
                                )
                                fps_window_start, decoded_in_window, emitted_in_window = now_mono, 0, 0

                        with self._config_lock:
                            min_interval = 1.0 / self._target_fps
                            w, h, am, ar = self._width, self._height, self._aspect_mode, self._aspect_ratio

                        if next_emit_mono == 0.0:
                            next_emit_mono = now_mono + min_interval
                        elif now_mono < next_emit_mono:
                            continue
                        else:
                            next_emit_mono = (
                                next_emit_mono + min_interval
                                if next_emit_mono + min_interval >= now_mono
                                else now_mono + min_interval
                            )

                        if not hasattr(frame, "to_ndarray"):
                            continue
                        bgr = frame.to_ndarray(format="bgr24")
                        orig_h, orig_w = bgr.shape[:2]
                        processed = transform_frame(bgr, width=w, height=h, aspect_mode=am, aspect_ratio=ar)
                        emitted_in_window += 1
                        now_wall = time.time()
                        with self._metrics_lock:
                            self._metrics.total_emitted_frames += 1
                            self._metrics.last_frame_ts = now_wall
                            fid, sfps = self._metrics.total_emitted_frames, self._metrics.src_fps
                        pkt = FramePacket(
                            image=processed,
                            stream_id=self.stream_id,
                            frame_id=fid,
                            capture_ts=now_wall,
                            src_fps=sfps,
                            original_size=(orig_w, orig_h),
                            extra={"capture_mono_ts": now_mono},
                        )
                        self._publish_slot(pkt)

                if stop_event.is_set():
                    break
                raise EOFError("Stream ended unexpectedly (EOF)")
            except Exception as exc:
                if stop_event.is_set():
                    break
                attempt += 1
                delay = self._handle_connect_error(run_gen, stop_event, exc, attempt)
                if delay is None:
                    break
                stop_event.wait(delay)
            finally:
                if container is not None:
                    with contextlib.suppress(Exception):
                        container.close()

    def _publish_slot(self, packet: FramePacket) -> None:
        with self._slot_cond:
            dropped = self._latest_packet is not None and self._latest_packet.frame_id > self._last_consumed_id
            self._latest_packet = packet
            self._slot_cond.notify_all()
        if dropped:
            with self._metrics_lock:
                self._metrics.dropped_frames += 1

    @staticmethod
    def _classify_error(exc: Exception) -> ErrorCode:
        msg = str(exc).lower()
        if "timeout" in msg or "timed out" in msg:
            return ErrorCode.RTSP_READ_TIMEOUT
        return ErrorCode.RTSP_DECODE_ERROR if isinstance(exc, InvalidDataError) else ErrorCode.RTSP_CONNECT_FAILED
