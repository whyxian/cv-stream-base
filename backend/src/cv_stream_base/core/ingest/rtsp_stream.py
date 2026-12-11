from __future__ import annotations

import contextlib
import math
import threading
import time
from typing import Any, Literal

import av
import av.error

from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest.models import AspectMode, FramePacket, IngestMetrics, StreamState
from cv_stream_base.core.ingest.transforms import transform_frame
from cv_stream_base.core.logging import ErrorCode, LogHub, ScopedLogger, sanitize_url


class RtspStream:
    """
    基于 PyAV（FFmpeg C 绑定）的高性能 RTSP 视频流拉取模块。

    设计亮点：
      - 链式配置 API（`RtspStream(url).set_fps(12).set_resolution(1280, 720).start()`）。
      - 后台线程全速消费解码器缓冲，杜绝长时间运行后画面延迟积压。
      - 懒加载 YUV->BGR 色彩转换：仅对命中目标 FPS 节流窗口的帧做转换，
        例如 25FPS 降到 12FPS 时可直接节省约 40% 的 CPU 开销。
      - 单槽位最新帧缓冲：消费端永远拿到当前最新画面。
      - 内置读流超时、指数退避断连重试，并与三层 LogHub 深度集成。
    """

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

        # 可配置参数
        self._target_fps: float = 12.0
        self._width: int | None = None
        self._height: int | None = None
        self._aspect_mode: AspectMode = AspectMode.LETTERBOX
        self._aspect_ratio: tuple[int, int] | None = None
        self._transport: Literal["tcp", "udp"] = "tcp"
        self._read_timeout_sec: float = 5.0
        self._max_retries: int = -1  # -1 表示无限重试
        self._retry_base_delay: float = 1.0
        self._retry_max_delay: float = 30.0
        self._retry_backoff: float = 2.0

        # 运行态与单槽最新帧缓冲
        self._stop_event = threading.Event()
        self._run_generation: int = 0
        self._lifecycle_lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._slot_cond = threading.Condition()
        self._metrics_lock = threading.Lock()
        self._latest_packet: FramePacket | None = None
        self._last_consumed_id: int = 0
        self._metrics = IngestMetrics(stream_id=self.stream_id)

    # ---- 链式配置方法 ----

    def set_fps(self, fps: float) -> RtspStream:
        if isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0:
            raise ValueError("fps must be finite and > 0")
        with self._config_lock:
            self._target_fps = float(fps)
        return self

    def set_resolution(self, width: int | None, height: int | None) -> RtspStream:
        parsed_w: int | None = None
        parsed_h: int | None = None
        if width is not None:
            if isinstance(width, bool) or not math.isfinite(width) or int(width) <= 0:
                raise ValueError("width must be > 0")
            parsed_w = int(width)
        if height is not None:
            if isinstance(height, bool) or not math.isfinite(height) or int(height) <= 0:
                raise ValueError("height must be > 0")
            parsed_h = int(height)
        with self._config_lock:
            self._width = parsed_w
            self._height = parsed_h
        return self

    def set_aspect_mode(self, mode: AspectMode | str) -> RtspStream:
        parsed = AspectMode(mode) if not isinstance(mode, AspectMode) else mode
        with self._config_lock:
            self._aspect_mode = parsed
        return self

    def set_aspect_ratio(self, w: int, h: int) -> RtspStream:
        if (
            isinstance(w, bool)
            or isinstance(h, bool)
            or not math.isfinite(w)
            or not math.isfinite(h)
            or int(w) <= 0
            or int(h) <= 0
        ):
            raise ValueError("aspect ratio components must be > 0")
        with self._config_lock:
            self._aspect_ratio = (int(w), int(h))
        return self

    def set_transport(self, transport: Literal["tcp", "udp"]) -> RtspStream:
        with self._config_lock:
            self._transport = transport
        return self

    def set_read_timeout(self, seconds: float) -> RtspStream:
        if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("read timeout must be finite and > 0")
        with self._config_lock:
            self._read_timeout_sec = float(seconds)
        return self

    def set_reconnect(
        self,
        *,
        max_retries: int = -1,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        backoff: float = 2.0,
    ) -> RtspStream:
        if not math.isfinite(base_delay) or not math.isfinite(max_delay) or not math.isfinite(backoff):
            raise ValueError("reconnect parameters must be finite")
        with self._config_lock:
            self._max_retries = max_retries
            self._retry_base_delay = max(0.1, float(base_delay))
            self._retry_max_delay = max(self._retry_base_delay, float(max_delay))
            self._retry_backoff = max(1.0, float(backoff))
        return self

    # ---- 生命周期管理 ----

    def start(self) -> RtspStream:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._run_generation += 1
            run_gen = self._run_generation
            stop_event = threading.Event()
            self._stop_event = stop_event
            with self._metrics_lock:
                self._metrics.state = StreamState.CONNECTING
            thread = threading.Thread(
                target=self._run_loop,
                args=(run_gen, stop_event),
                name=f"rtsp-ingest-{self.stream_id}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        with self._lifecycle_lock:
            # 1) 递增代次并置位当前 run 的停止事件，立即唤醒阻塞在 get_latest_frame() 上的消费线程
            self._run_generation += 1
            self._stop_event.set()
            with self._slot_cond:
                self._slot_cond.notify_all()
            # 2) 清空线程引用以防 join 超时后卡死后续 start()，等待后台拉流线程退出并锁定 STOPPED 状态
            thread = self._thread
            self._thread = None
            if thread is not None and thread.is_alive():
                thread.join(timeout=timeout)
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
        self,
        *,
        timeout: float | None = 1.0,
        only_new: bool = True,
        last_frame_id: int | None = None,
    ) -> FramePacket | None:
        """
        获取当前最新一帧（FramePacket）。

        当 `only_new=True` 时，最多等待 `timeout` 秒以获取比上次更新的新帧，
        避免算法端对同一帧画面重复推理。多消费端并发取帧时可传入各自维护的
        `last_frame_id` 游标，互不干扰。
        """
        with self._slot_cond:
            # 1) 非严格新帧模式：直接返回当前单槽快照
            if not only_new:
                return self._latest_packet

            # 2) 严格新帧模式：在条件变量上等待更高 frame_id 的新帧或停止信号，避免重复推理
            def _has_new() -> bool:
                cursor = self._last_consumed_id if last_frame_id is None else last_frame_id
                return (
                    self._latest_packet is not None and self._latest_packet.frame_id > cursor
                ) or self._stop_event.is_set()

            if not _has_new():
                self._slot_cond.wait_for(_has_new, timeout=timeout)

            if self._stop_event.is_set():
                return None

            # 3) 二次校验帧号并推进消费游标，防止超时唤醒或停止信号导致返回旧帧
            if self._latest_packet is None:
                return None
            cursor = self._last_consumed_id if last_frame_id is None else last_frame_id
            if self._latest_packet.frame_id <= cursor:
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
            data = self._metrics.to_dict()
        data["config"] = self.get_config_summary()
        return data

    # ---- 后台拉流与解码主循环 ----

    def _build_av_options(
        self,
        *,
        read_timeout_sec: float | None = None,
        transport: Literal["tcp", "udp"] | None = None,
    ) -> dict[str, str]:
        """构造低延迟、带读超时的 FFmpeg/PyAV 拆包参数，防止半开连接永久卡死。"""
        if read_timeout_sec is None or transport is None:
            with self._config_lock:
                if read_timeout_sec is None:
                    read_timeout_sec = self._read_timeout_sec
                if transport is None:
                    transport = self._transport
        timeout_us = str(int(read_timeout_sec * 1_000_000))
        options: dict[str, str] = {
            "fflags": "nobuffer",
            "flags": "low_delay",
            "rw_timeout": timeout_us,
        }
        if self.rtsp_url.lower().startswith(("rtsp://", "rtsps://")):
            options["rtsp_transport"] = transport
            options["timeout"] = timeout_us
            options["max_delay"] = "500000"
        return options

    def _set_state_if_active(
        self,
        run_gen: int,
        stop_event: threading.Event,
        state: StreamState,
        *,
        clear_error: bool = False,
    ) -> bool:
        """仅当当前运行代次仍有效且未收到停止信号时更新流状态，防止僵尸线程覆盖 STOPPED。"""
        with self._metrics_lock:
            if stop_event.is_set() or run_gen != self._run_generation:
                return False
            self._metrics.state = state
            if clear_error:
                self._metrics.last_error = None
            return True

    def _run_loop(
        self,
        run_gen: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        if run_gen is None:
            run_gen = self._run_generation
        if stop_event is None:
            stop_event = self._stop_event
        attempt = 0
        had_connected_once = False

        # 1) 外层重连循环：维护 CONNECTING / RECONNECTING 状态并按指数退避恢复断连
        while not stop_event.is_set():
            with self._config_lock:
                read_timeout_sec = self._read_timeout_sec
                transport = self._transport
            av_options = self._build_av_options(
                read_timeout_sec=read_timeout_sec,
                transport=transport,
            )
            if not self._set_state_if_active(
                run_gen,
                stop_event,
                StreamState.RECONNECTING if attempt > 0 else StreamState.CONNECTING,
            ):
                break
            if self._log:
                self._log.breadcrumb("connecting", attempt=attempt, url=sanitize_url(self.rtsp_url))

            container = None
            try:
                # 2) 打开 PyAV 容器、定位视频轨并启用切片级低延迟解码，连接成功后重置重试计数
                container = av.open(
                    self.rtsp_url,
                    options=av_options,
                    timeout=(read_timeout_sec, read_timeout_sec),
                )
                if stop_event.is_set():
                    break
                video_stream = container.streams.video[0] if container.streams.video else None
                if video_stream is None:
                    raise RuntimeError("No video stream found in container")

                video_stream.thread_type = "SLICE"
                if not self._set_state_if_active(run_gen, stop_event, StreamState.RUNNING, clear_error=True):
                    break

                if self._log:
                    self._log.breadcrumb("connected", attempt=attempt)
                    self._log.dev_info(
                        t("log.dev.rtsp_connected"),
                        attempt=attempt,
                        url=sanitize_url(self.rtsp_url),
                        transport=transport,
                    )
                    if had_connected_once and attempt > 0:
                        self._log.biz_info(
                            message_key="log.biz.rtsp_reconnected",
                            message_params={"name": self.name},
                            dev_msg=t("log.biz.rtsp_reconnected", name=self.name),
                            context={"attempt": attempt, "url": sanitize_url(self.rtsp_url)},
                        )
                    else:
                        self._log.biz_info(
                            message_key="log.biz.rtsp_connected",
                            message_params={"name": self.name},
                            dev_msg=t("log.dev.rtsp_connected"),
                            context={"url": sanitize_url(self.rtsp_url)},
                        )

                had_connected_once = True
                attempt = 0

                next_emit_mono = 0.0
                fps_window_start = time.monotonic()
                decoded_in_window = 0
                emitted_in_window = 0
                consecutive_decode_errors = 0

                # 3) 内层全速解码循环：持续排空解码器缓冲防延迟积压，每秒更新一次滑动窗口 FPS
                for av_packet in container.demux(video_stream):
                    if stop_event.is_set():
                        break
                    try:
                        frames = av_packet.decode()
                        consecutive_decode_errors = 0
                    except av.error.InvalidDataError as exc:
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
                        elapsed = now_mono - fps_window_start
                        with self._metrics_lock:
                            self._metrics.total_decoded_frames += 1
                            if elapsed >= 1.0:
                                self._metrics.src_fps = decoded_in_window / elapsed
                                self._metrics.out_fps = emitted_in_window / elapsed
                                fps_window_start = now_mono
                                decoded_in_window = 0
                                emitted_in_window = 0

                        with self._config_lock:
                            min_interval = 1.0 / self._target_fps
                            width = self._width
                            height = self._height
                            aspect_mode = self._aspect_mode
                            aspect_ratio = self._aspect_ratio

                        # 4) 懒加载 YUV->BGR 节流：使用单调目标时刻累加器消除量化漂移
                        if next_emit_mono == 0.0:
                            next_emit_mono = now_mono + min_interval
                        elif now_mono < next_emit_mono:
                            continue
                        else:
                            next_emit_mono += min_interval
                            if next_emit_mono < now_mono:
                                next_emit_mono = now_mono + min_interval

                        # 5) 命中窗口后执行 BGR 转换与分辨率变换，写入单槽缓冲唤醒下游消费端
                        if not isinstance(frame, av.VideoFrame):
                            continue
                        bgr = frame.to_ndarray(format="bgr24")
                        orig_h, orig_w = bgr.shape[:2]
                        processed = transform_frame(
                            bgr,
                            width=width,
                            height=height,
                            aspect_mode=aspect_mode,
                            aspect_ratio=aspect_ratio,
                        )

                        emitted_in_window += 1
                        now_wall = time.time()
                        with self._metrics_lock:
                            self._metrics.total_emitted_frames += 1
                            self._metrics.last_frame_ts = now_wall
                            frame_id = self._metrics.total_emitted_frames
                            src_fps = self._metrics.src_fps

                        packet = FramePacket(
                            image=processed,
                            stream_id=self.stream_id,
                            frame_id=frame_id,
                            capture_ts=now_wall,
                            src_fps=src_fps,
                            original_size=(orig_w, orig_h),
                            extra={"capture_mono_ts": now_mono},
                        )
                        self._publish_slot(packet)

                if stop_event.is_set():
                    break

                # 视频流意外到达结尾（EOF），主动抛错进入下方重连流程
                raise EOFError("Stream ended unexpectedly (EOF)")

            except Exception as exc:
                if stop_event.is_set():
                    break

                # 6) 异常归类与指数退避重连：超出最大重试次数进入 ERROR 态，否则可中断等待
                attempt += 1
                sanitized_err = sanitize_url(f"{type(exc).__name__}: {exc}")
                with self._metrics_lock:
                    if not stop_event.is_set() and run_gen == self._run_generation:
                        self._metrics.reconnect_count += 1
                        self._metrics.last_error = sanitized_err
                err_code = self._classify_error(exc)

                with self._config_lock:
                    max_retries = self._max_retries
                    base_delay = self._retry_base_delay
                    max_delay = self._retry_max_delay
                    backoff = self._retry_backoff

                if max_retries >= 0 and attempt > max_retries:
                    self._set_state_if_active(run_gen, stop_event, StreamState.ERROR)
                    if self._log:
                        self._log.breadcrumb("retry_exhausted", attempts=attempt - 1)
                        self._log.biz_error(
                            message_key="log.biz.rtsp_retry_exhausted",
                            message_params={"name": self.name, "max_retries": max_retries},
                            code=ErrorCode.RTSP_RETRY_EXHAUSTED,
                            dev_msg=t("log.dev.rtsp_retry_exhausted"),
                            context=self.get_config_summary(),
                            exc=exc,
                        )
                    break

                exp = min(max(attempt - 1, 0), 30)
                try:
                    delay = min(max_delay, base_delay * (backoff**exp))
                except OverflowError:
                    delay = max_delay
                self._set_state_if_active(run_gen, stop_event, StreamState.RECONNECTING)
                if self._log:
                    self._log.breadcrumb(
                        "reconnect_scheduled",
                        attempt=attempt,
                        delay_sec=round(delay, 2),
                        error_code=err_code.value,
                    )
                    self._log.biz_error(
                        message_key="log.biz.rtsp_reconnecting",
                        message_params={
                            "name": self.name,
                            "delay": f"{delay:.1f}",
                            "attempt": attempt,
                        },
                        code=err_code,
                        dev_msg=t("log.dev.rtsp_connect_error"),
                        context={"attempt": attempt, "delay_sec": delay, **self.get_config_summary()},
                        exc=exc,
                    )

                stop_event.wait(delay)
            finally:
                # 7) 无论正常退出还是异常中断，都确保关闭底层容器释放网络连接与解码器内存
                if container is not None:
                    with contextlib.suppress(Exception):
                        container.close()

    def _publish_slot(self, packet: FramePacket) -> None:
        """单槽位覆盖写入（丢旧保新）：若上一帧未被消费则计入丢帧，随后唤醒所有等待方。"""
        with self._slot_cond:
            dropped = self._latest_packet is not None and self._latest_packet.frame_id > self._last_consumed_id
            self._latest_packet = packet
            self._slot_cond.notify_all()
        if dropped:
            with self._metrics_lock:
                self._metrics.dropped_frames += 1

    @staticmethod
    def _classify_error(exc: Exception) -> ErrorCode:
        """将底层 PyAV / 网络异常映射为标准三层日志错误码。"""
        msg = str(exc).lower()
        if "timeout" in msg or "timed out" in msg:
            return ErrorCode.RTSP_READ_TIMEOUT
        if isinstance(exc, av.error.InvalidDataError):
            return ErrorCode.RTSP_DECODE_ERROR
        return ErrorCode.RTSP_CONNECT_FAILED
