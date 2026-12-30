from __future__ import annotations

import contextlib
import math
import os
import re
import selectors
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Protocol

import cv2
import numpy as np

from cv_stream_base.core.i18n import t
from cv_stream_base.core.logging import ErrorCode, LogHub, ScopedLogger, sanitize_url

_HW_ENCODER_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_videotoolbox")
_PIPE_WRITE_TIMEOUT_SEC = 5.0
_HW_FALLBACK_FAILURE_THRESHOLD = 2
_HW_STABLE_FRAMES_THRESHOLD = 5
_DETECTED_ENCODER_CACHE: dict[str, str] = {}
_ENCODER_CACHE_LOCK = threading.Lock()
_ENCODER_PROBE_LOCKS: dict[str, threading.Lock] = {}
_BITRATE_RE = re.compile(r"^\d+(?:\.\d+)?[kKmM]?$")
_VALID_ENCODERS = frozenset({"auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"})
_ENCODER_ARGS: dict[str, list[str]] = {
    "libx264": ["-preset", "ultrafast", "-tune", "zerolatency"],
    "h264_nvenc": ["-preset", "p1", "-tune", "ull", "-zerolatency", "1"],
    "h264_qsv": ["-preset", "veryfast", "-bf", "0"],
    "h264_videotoolbox": ["-realtime", "true", "-bf", "0"],
}


def _check_positive(value: float | int, msg: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(msg)
    return float(value)


def resolve_ffmpeg_binary(ffmpeg_bin: str = "ffmpeg") -> str | None:
    """解析可用的 FFmpeg 可执行文件路径（优先 PATH，其次 imageio-ffmpeg 内置二进制）。"""
    if found := shutil.which(ffmpeg_bin):
        return found
    if ffmpeg_bin == "ffmpeg":
        with contextlib.suppress(Exception):
            import imageio_ffmpeg

            if bundled := imageio_ffmpeg.get_ffmpeg_exe():
                return bundled
    return None


def _has_encoder_token(stdout: str, encoder: str) -> bool:
    """精确匹配 `ffmpeg -encoders` 输出中的编码器名称，避免子串误判。"""
    return encoder in {p[1] for line in stdout.splitlines() if len(p := line.split()) >= 2}


def detect_best_h264_encoder(ffmpeg_bin: str = "ffmpeg") -> str:
    """自动探测当前主机可用的最佳 H.264 编码器（优先硬编，不可用时回退 libx264）。"""
    resolved = resolve_ffmpeg_binary(ffmpeg_bin)
    if resolved is None:
        return "libx264"
    with _ENCODER_CACHE_LOCK:
        if resolved in _DETECTED_ENCODER_CACHE:
            return _DETECTED_ENCODER_CACHE[resolved]
        probe_lock = _ENCODER_PROBE_LOCKS.setdefault(resolved, threading.Lock())

    with probe_lock:
        with _ENCODER_CACHE_LOCK:
            if resolved in _DETECTED_ENCODER_CACHE:
                return _DETECTED_ENCODER_CACHE[resolved]
        detected = "libx264"
        transient_error = False
        try:
            proc = subprocess.run(  # noqa: S603 - 参数化列表调用 FFmpeg（无 shell=True）
                [resolved, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=5, check=False
            )
        except Exception:
            transient_error = True
            proc = None
        if proc is not None:
            for enc in _HW_ENCODER_CANDIDATES:
                if not _has_encoder_token(proc.stdout, enc):
                    continue
                smoke = [
                    resolved,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=160x120:r=5",
                    "-frames:v",
                    "1",
                    "-c:v",
                    enc,
                    "-f",
                    "null",
                    "-",
                ]
                try:
                    if subprocess.run(smoke, capture_output=True, timeout=5, check=False).returncode == 0:  # noqa: S603 - 参数化列表调用 FFmpeg 探测编码器
                        detected = enc
                        break
                except Exception:
                    transient_error = True
        if not transient_error or detected != "libx264":
            with _ENCODER_CACHE_LOCK:
                _DETECTED_ENCODER_CACHE[resolved] = detected
        return detected


class _BytesWriter(Protocol):
    def write(self, data: Any, /) -> int | None: ...


def _write_all(
    stdin: _BytesWriter,
    payload: bytes | memoryview,
    *,
    timeout: float | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    """循环写入全部字节到无缓冲 FileIO，防止短写造成 rawvideo 帧错位；支持 POSIX 管道超时防挂死。"""
    # 关键：3D numpy 帧创建的 memoryview 默认按首维（行数 height）索引和取 len()，
    # 必须先 cast("B") 展平为一维字节视图，否则非阻塞短写（如 64KB 管道缓冲）后按字节偏移切片会截断帧导致斜纹花屏！
    view = memoryview(payload).cast("B")
    total = len(view)
    fd: int | None = None
    if timeout is not None and os.name == "posix":
        fileno_fn = getattr(stdin, "fileno", None)
        if callable(fileno_fn):
            with contextlib.suppress(Exception):
                raw_fd = fileno_fn()
                if isinstance(raw_fd, int) and raw_fd >= 0:
                    fd = raw_fd

    if fd is not None and timeout is not None:
        os.set_blocking(fd, False)
        deadline = time.monotonic() + timeout
        offset = 0
        with selectors.DefaultSelector() as sel:
            sel.register(fd, selectors.EVENT_WRITE)
            while offset < total:
                if stop_event is not None and stop_event.is_set():
                    raise BrokenPipeError("FFmpeg push stopped")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"FFmpeg stdin pipe write timed out after {timeout:.1f}s")
                events = sel.select(timeout=min(remaining, 0.2))
                if not events:
                    continue
                try:
                    written = os.write(fd, view[offset:])
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise BrokenPipeError("FFmpeg stdin pipe wrote 0 bytes")
                offset += written
        return

    offset = 0
    while offset < total:
        written = stdin.write(view[offset:])
        if not written or written <= 0:
            raise BrokenPipeError("FFmpeg stdin pipe wrote 0 bytes")
        offset += written


@dataclass
class PublisherMetrics:
    stream_id: str
    running: bool = False
    encoder: str = "libx264"
    pushed_frames: int = 0
    keepalive_frames: int = 0
    dropped_frames: int = 0
    restart_count: int = 0
    push_fps: float = 0.0
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["push_fps"] = round(self.push_fps, 2)
        return d


class VideoPublisher:
    """非阻塞 FFmpeg -> MediaMTX RTSP 实时视频推流器。"""

    def __init__(
        self,
        stream_id: str,
        *,
        name: str | None = None,
        mediamtx_rtsp_base: str = "rtsp://127.0.0.1:8554",
        webrtc_public_base: str = "http://127.0.0.1:8889",
        hls_public_base: str = "http://127.0.0.1:8888",
        rtsp_public_base: str = "rtsp://127.0.0.1:8554",
        path_prefix: str = "live",
        ffmpeg_bin: str = "ffmpeg",
        log_hub: LogHub | None = None,
    ) -> None:
        self.stream_id, self.name = stream_id, name or stream_id
        self._rtsp_publish_base = mediamtx_rtsp_base.rstrip("/")
        self._webrtc_public_base = webrtc_public_base.rstrip("/")
        self._hls_public_base = hls_public_base.rstrip("/")
        self._rtsp_public_base = rtsp_public_base.rstrip("/")
        self._path = f"{path_prefix.strip('/')}/{stream_id}" if path_prefix else stream_id
        self._ffmpeg_bin = ffmpeg_bin
        self._log: ScopedLogger | None = log_hub.get_logger("stream_push", stream_id=stream_id) if log_hub else None
        self._fps, self._width, self._height = 12.0, 1280, 720
        self._bitrate, self._encoder, self._keepalive_enabled = "2M", "auto", True
        self._placeholder_text = f"Waiting for {self.stream_id}..."
        self._stop_event = threading.Event()
        self._lifecycle_lock, self._config_lock = threading.Lock(), threading.Lock()
        self._config_version: int = 0
        self._write_timeout_sec: float = _PIPE_WRITE_TIMEOUT_SEC
        self._hw_consecutive_failures: int = 0
        self._hw_fallback_to_software: bool = False
        self._lock, self._proc_lock = threading.Lock(), threading.Lock()
        self._metrics_lock, self._stderr_lock = threading.Lock(), threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._latest_seq = self._last_written_seq = 0
        self._placeholder_frame: np.ndarray | None = None
        self._placeholder_bytes: bytes | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=30)
        self._worker_thread: threading.Thread | None = None
        self._metrics = PublisherMetrics(stream_id=stream_id)

    def set_fps(self, fps: float) -> VideoPublisher:
        val = _check_positive(fps, "fps must be finite and > 0")
        with self._config_lock:
            self._fps = val
            self._config_version += 1
        return self

    def set_resolution(self, width: int, height: int) -> VideoPublisher:
        w = int(_check_positive(width, "width and height must be positive"))
        h = int(_check_positive(height, "width and height must be positive"))
        if w <= 0 or h <= 0:
            raise ValueError("width and height must be positive")
        with self._lifecycle_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                raise RuntimeError("Cannot change resolution while VideoPublisher is running")
            with self._config_lock:
                # H.264 编码要求宽高均为偶数
                self._width = max(2, w // 2 * 2)
                self._height = max(2, h // 2 * 2)
                self._placeholder_frame = None
                self._placeholder_bytes = None
        return self

    def set_bitrate(self, bitrate: str) -> VideoPublisher:
        cleaned = bitrate.strip()
        if not cleaned or not _BITRATE_RE.match(cleaned):
            raise ValueError(f"Invalid bitrate format: {bitrate!r}")
        with self._config_lock:
            self._bitrate = cleaned
            self._config_version += 1
        return self

    def set_encoder(self, encoder: str) -> VideoPublisher:
        cleaned = encoder.strip()
        if cleaned not in _VALID_ENCODERS:
            raise ValueError(f"Unsupported encoder: {encoder!r}")
        with self._config_lock:
            self._encoder = cleaned
            self._hw_consecutive_failures = 0
            self._hw_fallback_to_software = False
            self._config_version += 1
        return self

    def set_keepalive(self, enabled: bool = True, placeholder_text: str | None = None) -> VideoPublisher:
        with self._config_lock:
            self._keepalive_enabled = enabled
            if placeholder_text is not None:
                self._placeholder_text = placeholder_text
                self._placeholder_frame = None
                self._placeholder_bytes = None
        return self

    def is_running(self) -> bool:
        return self._worker_thread is not None and self._worker_thread.is_alive()

    def start(self) -> VideoPublisher:
        with self._lifecycle_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return self
            resolved_ffmpeg = resolve_ffmpeg_binary(self._ffmpeg_bin)
            if resolved_ffmpeg is None:
                self._stop_event.set()
                with self._metrics_lock:
                    self._metrics.running = False
                    self._metrics.last_error = sanitize_url(f"FFmpeg binary not found: {self._ffmpeg_bin}")
                if self._log:
                    self._log.biz_error(
                        message_key="log.biz.push_ffmpeg_missing",
                        message_params={"name": self.name},
                        code=ErrorCode.PUSH_FFMPEG_MISSING,
                        dev_msg=t("log.dev.push_ffmpeg_missing"),
                        context={"ffmpeg_bin": self._ffmpeg_bin},
                    )
                return self
            self._ffmpeg_bin = resolved_ffmpeg
            self._stop_event.clear()
            with self._config_lock:
                enc_choice = self._encoder
            selected = detect_best_h264_encoder(self._ffmpeg_bin) if enc_choice == "auto" else enc_choice
            with self._metrics_lock:
                self._metrics.encoder = selected
            worker = threading.Thread(target=self._push_loop, name=f"ffmpeg-push-{self.stream_id}", daemon=True)
            self._worker_thread = worker
            worker.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        with self._lifecycle_lock:
            self._stop_event.set()
            worker = self._worker_thread
            if worker is not None and worker.is_alive():
                worker.join(timeout=min(timeout, 2.0))
                if worker.is_alive():
                    self._terminate_process()
                    worker.join(timeout=max(0.5, timeout - 2.0))
            self._terminate_process()
            if worker is not None and not worker.is_alive():
                self._worker_thread = None
            with self._metrics_lock:
                self._metrics.running = False

    def push(self, frame: np.ndarray) -> bool:
        """非阻塞推送一帧 BGR 画面（丢旧保新）。"""
        if (
            self._stop_event.is_set()
            or not isinstance(frame, np.ndarray)
            or frame.size == 0
            or frame.ndim not in (2, 3)
        ):
            return False
        if frame.ndim == 2:
            frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        elif frame.shape[2] == 4:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        elif frame.shape[2] != 3:
            return False
        if frame.dtype != np.uint8:
            frame = np.clip(frame, 0, 255).astype(np.uint8)
        with self._config_lock:
            target_w, target_h = self._width, self._height
        if frame.shape[1] != target_w or frame.shape[0] != target_h:
            frame = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
        with self._lock:
            dropped = self._latest_seq > self._last_written_seq
            self._latest_frame = np.ascontiguousarray(frame)
            self._latest_seq += 1
        if dropped:
            self._inc_metric("dropped_frames")
        return True

    def get_play_urls(self) -> dict[str, str]:
        return {
            "webrtc_whep": f"{self._webrtc_public_base}/{self._path}/whep",
            "webrtc_page": f"{self._webrtc_public_base}/{self._path}",
            "hls": f"{self._hls_public_base}/{self._path}/index.m3u8",
            "rtsp": f"{self._rtsp_public_base}/{self._path}",
        }

    def get_metrics(self) -> dict[str, Any]:
        with self._metrics_lock:
            return self._metrics.to_dict()

    def build_ffmpeg_command(self) -> list[str]:
        target_url = f"{self._rtsp_publish_base}/{self._path}"
        with self._config_lock:
            fps, width, height, bitrate = self._fps, self._width, self._height, self._bitrate
        with self._metrics_lock:
            enc = self._metrics.encoder
        gop = str(max(int(round(fps)), 10))
        cmd = [
            self._ffmpeg_bin,
            *(
                f"-hide_banner -loglevel warning -f rawvideo -vcodec rawvideo -pix_fmt bgr24 "
                f"-s {width}x{height} -r {fps} -i - -an -c:v {enc} -pix_fmt yuv420p "
                f"-b:v {bitrate} -maxrate {bitrate} -bufsize {bitrate} -g {gop}"
            ).split(),
        ]
        cmd.extend(_ENCODER_ARGS.get(enc, ()))
        cmd.extend(["-f", "rtsp", "-rtsp_transport", "tcp", "-timeout", "5000000", target_url])
        return cmd

    def _spawn_process(self) -> subprocess.Popen[bytes]:
        cmd = self.build_ffmpeg_command()
        with self._stderr_lock:
            self._stderr_tail.clear()
        if self._log:
            with self._metrics_lock:
                enc = self._metrics.encoder
            self._log.breadcrumb("ffmpeg_starting", encoder=enc, path=self._path)
            self._log.dev_info(t("log.dev.push_ffmpeg_starting"), cmd=sanitize_url(" ".join(cmd)))
        proc = subprocess.Popen(  # noqa: S603 - 参数化列表拉起 FFmpeg 推流子进程
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0
        )
        t_err = threading.Thread(
            target=self._drain_stderr, args=(proc,), name=f"ffmpeg-stderr-{self.stream_id}", daemon=True
        )
        with self._proc_lock:
            self._proc = proc
            self._stderr_thread = t_err
        t_err.start()
        return proc

    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stderr is None:
            return
        try:
            with contextlib.suppress(Exception):
                for raw in iter(proc.stderr.readline, b""):
                    if line := raw.decode("utf-8", errors="replace").strip():
                        with self._stderr_lock:
                            self._stderr_tail.append(line)
        finally:
            with contextlib.suppress(Exception):
                proc.stderr.close()

    def _terminate_process(self) -> None:
        """先终止 FFmpeg 子进程打破阻塞写，再关闭 stdin，最后等待 stderr 排空线程收尾。"""
        with self._proc_lock:
            proc, self._proc = self._proc, None
            stderr_thread, self._stderr_thread = self._stderr_thread, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=2.0)
        with contextlib.suppress(Exception):
            if proc.stdin:
                proc.stdin.close()
        if stderr_thread is not None and stderr_thread.is_alive():
            stderr_thread.join(timeout=1.0)
        elif stderr_thread is None and proc.stderr:
            with contextlib.suppress(Exception):
                proc.stderr.close()

    def _get_placeholder_bytes(self) -> bytes:
        with self._config_lock:
            if self._placeholder_bytes is not None:
                return self._placeholder_bytes
            canvas = np.full((self._height, self._width, 3), (24, 28, 36), dtype=np.uint8)
            cv2.putText(
                canvas,
                self._placeholder_text,
                (40, self._height // 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (180, 195, 215),
                2,
                cv2.LINE_AA,
            )
            placeholder_frame = np.ascontiguousarray(canvas)
            placeholder_bytes = placeholder_frame.tobytes()
            self._placeholder_frame = placeholder_frame
            self._placeholder_bytes = placeholder_bytes
            return placeholder_bytes

    def _inc_metric(self, attr: str, delta: int = 1) -> None:
        with self._metrics_lock:
            setattr(self._metrics, attr, getattr(self._metrics, attr) + delta)

    def _next_payload(self) -> bytes | memoryview | None:
        with self._lock:
            frame, is_new = self._latest_frame, self._latest_seq > self._last_written_seq
            if is_new:
                self._last_written_seq = self._latest_seq
        if frame is None:
            with self._config_lock:
                keepalive = self._keepalive_enabled
            if not keepalive:
                return None
            self._inc_metric("keepalive_frames")
            return self._get_placeholder_bytes()
        if not is_new:
            self._inc_metric("keepalive_frames")
        return memoryview(frame)

    def _prepare_push_session(self) -> tuple[int, float, str, str]:
        """读取最新推流参数并刷新目标编码器，返回 (config_version, frame_interval, enc_choice, selected_encoder)。"""
        with self._config_lock:
            cfg_ver, fps, enc_choice, hw_fallback = (
                self._config_version,
                self._fps,
                self._encoder,
                self._hw_fallback_to_software,
            )
        if enc_choice == "auto":
            selected = "libx264" if hw_fallback else detect_best_h264_encoder(self._ffmpeg_bin)
        else:
            selected = enc_choice
        with self._metrics_lock:
            self._metrics.encoder = selected
        return cfg_ver, 1.0 / fps, enc_choice, selected

    def _record_hw_startup_failure(self, encoder: str) -> None:
        """硬编启动连续失败达阈值时自动回退至 libx264，避免消费级 GPU 会话超限后死循环。"""
        switched = False
        with self._config_lock:
            self._hw_consecutive_failures += 1
            if self._hw_consecutive_failures >= _HW_FALLBACK_FAILURE_THRESHOLD and not self._hw_fallback_to_software:
                self._hw_fallback_to_software = True
                switched = True
        if switched and self._log:
            self._log.breadcrumb("ffmpeg_hw_fallback_libx264", failed_encoder=encoder)
            self._log.dev_warning(
                f"Hardware encoder {encoder} failed repeatedly; falling back to libx264",
                stream_id=self.stream_id,
            )

    def _push_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            enc_choice, selected, session_pushed = "auto", "libx264", 0
            try:
                cfg_ver, frame_interval, enc_choice, selected = self._prepare_push_session()
                proc = self._spawn_process()
                if self._stop_event.is_set():
                    self._terminate_process()
                    break
                with self._metrics_lock:
                    self._metrics.running, self._metrics.last_error = True, None
                backoff = 1.0
                win_start = next_tick = time.monotonic()
                win_frames = 0

                while not self._stop_event.is_set():
                    with self._config_lock:
                        if self._config_version != cfg_ver:
                            break
                    if proc.poll() is not None:
                        with self._stderr_lock:
                            tail = " | ".join(list(self._stderr_tail)[-5:])
                        raise RuntimeError(f"FFmpeg exited with code {proc.returncode}: {tail}")
                    if (payload := self._next_payload()) is None:
                        self._stop_event.wait(0.05)
                        next_tick = time.monotonic()
                        continue
                    if (stdin := proc.stdin) is None:
                        raise RuntimeError("FFmpeg stdin pipe is unavailable")
                    _write_all(stdin, payload, timeout=self._write_timeout_sec, stop_event=self._stop_event)
                    self._inc_metric("pushed_frames")
                    session_pushed += 1
                    if session_pushed == _HW_STABLE_FRAMES_THRESHOLD:
                        with self._config_lock:
                            self._hw_consecutive_failures = 0
                    win_frames += 1
                    now = time.monotonic()
                    if now - win_start >= 1.0:
                        with self._metrics_lock:
                            self._metrics.push_fps = win_frames / (now - win_start)
                        win_start, win_frames = now, 0
                    next_tick += frame_interval
                    if (sleep_sec := next_tick - time.monotonic()) > 0:
                        self._stop_event.wait(sleep_sec)
                    else:
                        next_tick = time.monotonic()
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                if enc_choice == "auto" and selected != "libx264":
                    self._record_hw_startup_failure(selected)
                code = (
                    ErrorCode.PUSH_PIPE_BROKEN if isinstance(exc, BrokenPipeError) else ErrorCode.PUSH_PROCESS_CRASHED
                )
                self._handle_crash(code, exc, backoff)
                self._stop_event.wait(backoff)
                backoff = min(15.0, backoff * 2.0)
            finally:
                with self._metrics_lock:
                    self._metrics.running = False
                self._terminate_process()

    def _handle_crash(self, code: ErrorCode, exc: Exception, backoff: float) -> None:
        with self._metrics_lock:
            self._metrics.restart_count += 1
            self._metrics.last_error = sanitize_url(str(exc))
            restart_count, encoder = self._metrics.restart_count, self._metrics.encoder
        if self._log:
            with self._stderr_lock:
                stderr_tail = list(self._stderr_tail)[-10:]
            self._log.breadcrumb("ffmpeg_crashed", restart_count=restart_count)
            dev_key = (
                "log.dev.push_pipe_broken" if code == ErrorCode.PUSH_PIPE_BROKEN else "log.dev.push_process_crashed"
            )
            self._log.biz_error(
                message_key="log.biz.push_restarting",
                message_params={"name": self.name, "delay": f"{backoff:.1f}"},
                code=code,
                dev_msg=t(dev_key),
                context={"encoder": encoder, "path": self._path, "stderr_tail": stderr_tail},
                exc=exc,
            )
