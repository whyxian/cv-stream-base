from __future__ import annotations

import contextlib
import math
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import IO, Any

import cv2
import numpy as np

from cv_stream_base.core.i18n import t
from cv_stream_base.core.logging import ErrorCode, LogHub, ScopedLogger, sanitize_url

_HW_ENCODER_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_videotoolbox")
_DETECTED_ENCODER_CACHE: dict[str, str] = {}
_ENCODER_CACHE_LOCK = threading.Lock()
_ENCODER_PROBE_LOCKS: dict[str, threading.Lock] = {}
_BITRATE_RE = re.compile(r"^\d+(?:\.\d+)?[kKmM]?$")
_VALID_ENCODERS = frozenset({"auto", "libx264", "h264_nvenc", "h264_qsv", "h264_videotoolbox"})


def resolve_ffmpeg_binary(ffmpeg_bin: str = "ffmpeg") -> str | None:
    """
    解析可用的 FFmpeg 可执行文件路径：
      1. 优先使用系统 PATH（或显式传入路径）中的 ffmpeg；
      2. 若宿主机未安装，自动回退到 imageio-ffmpeg 内置的静态 ffmpeg 二进制文件。
    """
    found = shutil.which(ffmpeg_bin)
    if found:
        return found
    if ffmpeg_bin == "ffmpeg":
        try:
            import imageio_ffmpeg

            bundled = imageio_ffmpeg.get_ffmpeg_exe()
            if bundled:
                return bundled
        except Exception:
            pass
    return None


def _has_encoder_token(encoders_output: str, encoder_name: str) -> bool:
    for line in encoders_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == encoder_name:
            return True
    return False


def detect_best_h264_encoder(ffmpeg_bin: str = "ffmpeg") -> str:
    """自动探测当前主机可用的最佳 H.264 编码器（优先硬编，不可用时回退 libx264）。"""
    # 1) 优先命中进程级缓存，并用 per-bin 锁消除并发冷启动时的惊群探测
    resolved = resolve_ffmpeg_binary(ffmpeg_bin)
    if resolved is None:
        return "libx264"
    with _ENCODER_CACHE_LOCK:
        cached = _DETECTED_ENCODER_CACHE.get(resolved)
        if cached is not None:
            return cached
        probe_lock = _ENCODER_PROBE_LOCKS.setdefault(resolved, threading.Lock())

    with probe_lock:
        with _ENCODER_CACHE_LOCK:
            cached = _DETECTED_ENCODER_CACHE.get(resolved)
        if cached is not None:
            return cached

        detected = "libx264"
        transient_error = False
        try:
            # 2) 查询 FFmpeg 编译支持的编码器列表，按 NVENC -> QSV -> VideoToolbox 优先级精确匹配
            proc = subprocess.run(
                [resolved, "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError, Exception):
            transient_error = True
            proc = None

        if proc is not None:
            out = proc.stdout
            for enc in _HW_ENCODER_CANDIDATES:
                if not _has_encoder_token(out, enc):
                    continue
                # 3) 对候选硬编执行 1 帧空输出冒烟测试：单候选超时或异常仅跳过该候选，不中断后续探测
                try:
                    test = subprocess.run(
                        [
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
                        ],
                        capture_output=True,
                        timeout=5,
                        check=False,
                    )
                    if test.returncode == 0:
                        detected = enc
                        break
                except (subprocess.TimeoutExpired, OSError, Exception):
                    transient_error = True
                    continue

        # 4) 仅在无瞬态错误或已成功命中硬编时写入缓存，避免启动抖动导致永久锁死在 libx264
        if not transient_error or detected != "libx264":
            with _ENCODER_CACHE_LOCK:
                _DETECTED_ENCODER_CACHE[resolved] = detected
        return detected


def _write_all(stdin: IO[bytes], payload: bytes | memoryview) -> None:
    """循环写入全部字节到无缓冲 FileIO，防止短写造成 rawvideo 帧错位；写入 0 字节视作断管。"""
    view = memoryview(payload)
    total = len(view)
    offset = 0
    while offset < total:
        written = stdin.write(view[offset:])
        if written is None or written <= 0:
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
        return {
            "stream_id": self.stream_id,
            "running": self.running,
            "encoder": self.encoder,
            "pushed_frames": self.pushed_frames,
            "keepalive_frames": self.keepalive_frames,
            "dropped_frames": self.dropped_frames,
            "restart_count": self.restart_count,
            "push_fps": round(self.push_fps, 2),
            "last_error": self.last_error,
        }


class VideoPublisher:
    """
    非阻塞 FFmpeg -> MediaMTX RTSP 实时视频推流器。

    使用示例：
        publisher = (
            VideoPublisher(stream_id="cam_01")
            .set_fps(12)
            .set_resolution(1280, 720)
            .set_bitrate("2M")
            .set_encoder("auto")
            .start()
        )
        publisher.push(frame)
        urls = publisher.get_play_urls()
    """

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
        self.stream_id = stream_id
        self.name = name or stream_id
        self._rtsp_publish_base = mediamtx_rtsp_base.rstrip("/")
        self._webrtc_public_base = webrtc_public_base.rstrip("/")
        self._hls_public_base = hls_public_base.rstrip("/")
        self._rtsp_public_base = rtsp_public_base.rstrip("/")
        self._path = f"{path_prefix.strip('/')}/{stream_id}" if path_prefix else stream_id
        self._ffmpeg_bin = ffmpeg_bin
        self._log: ScopedLogger | None = log_hub.get_logger("stream_push", stream_id=stream_id) if log_hub else None

        # 可配置参数
        self._fps: float = 12.0
        self._width: int = 1280
        self._height: int = 720
        self._bitrate: str = "2M"
        self._encoder: str = "auto"
        self._keepalive_enabled: bool = True
        self._placeholder_text: str = f"Waiting for {self.stream_id}..."

        # 运行态与单槽帧缓冲
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._metrics_lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._latest_seq: int = 0
        self._last_written_seq: int = 0
        self._placeholder_frame: np.ndarray | None = None
        self._placeholder_bytes: bytes | None = None

        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=30)
        self._worker_thread: threading.Thread | None = None
        self._metrics = PublisherMetrics(stream_id=stream_id)

    # ---- 链式配置方法 ----

    def set_fps(self, fps: float) -> VideoPublisher:
        if isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0:
            raise ValueError("fps must be finite and > 0")
        with self._config_lock:
            self._fps = float(fps)
        return self

    def set_resolution(self, width: int, height: int) -> VideoPublisher:
        if (
            isinstance(width, bool)
            or isinstance(height, bool)
            or not math.isfinite(width)
            or not math.isfinite(height)
            or int(width) <= 0
            or int(height) <= 0
        ):
            raise ValueError("width and height must be positive")
        with self._lifecycle_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                raise RuntimeError("Cannot change resolution while VideoPublisher is running")
            with self._config_lock:
                # H.264 编码要求宽高均为偶数
                self._width = max(2, int(width) // 2 * 2)
                self._height = max(2, int(height) // 2 * 2)
                self._placeholder_frame = None
                self._placeholder_bytes = None
        return self

    def set_bitrate(self, bitrate: str) -> VideoPublisher:
        cleaned = bitrate.strip()
        if not cleaned or not _BITRATE_RE.match(cleaned):
            raise ValueError(f"Invalid bitrate format: {bitrate!r}")
        with self._config_lock:
            self._bitrate = cleaned
        return self

    def set_encoder(self, encoder: str) -> VideoPublisher:
        cleaned = encoder.strip()
        if cleaned not in _VALID_ENCODERS:
            raise ValueError(f"Unsupported encoder: {encoder!r}")
        with self._config_lock:
            self._encoder = cleaned
        return self

    def set_keepalive(self, enabled: bool = True, placeholder_text: str | None = None) -> VideoPublisher:
        with self._config_lock:
            self._keepalive_enabled = enabled
            if placeholder_text is not None:
                self._placeholder_text = placeholder_text
                self._placeholder_frame = None
                self._placeholder_bytes = None
        return self

    # ---- 生命周期与推流接口 ----

    def start(self) -> VideoPublisher:
        with self._lifecycle_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return self

            resolved_ffmpeg = resolve_ffmpeg_binary(self._ffmpeg_bin)
            if resolved_ffmpeg is None:
                with self._metrics_lock:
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
            selected_encoder = detect_best_h264_encoder(self._ffmpeg_bin) if enc_choice == "auto" else enc_choice
            with self._metrics_lock:
                self._metrics.encoder = selected_encoder
            worker = threading.Thread(
                target=self._push_loop,
                name=f"ffmpeg-push-{self.stream_id}",
                daemon=True,
            )
            self._worker_thread = worker
            worker.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        with self._lifecycle_lock:
            self._stop_event.set()
            worker = self._worker_thread
            if worker is not None and worker.is_alive():
                # 1) 优先等待推流线程自行退出并由其 finally 回收子进程，避免 stdin.close() 与 stdin.write() 竞态
                worker.join(timeout=min(timeout, 2.0))
                if worker.is_alive():
                    # 2) 若线程正阻塞在 stdin.write() 上，先终止子进程打破阻塞再等待线程退出
                    self._terminate_process()
                    worker.join(timeout=max(0.5, timeout - 2.0))
            self._terminate_process()
            if worker is not None and not worker.is_alive():
                self._worker_thread = None
            with self._metrics_lock:
                self._metrics.running = False

    def push(self, frame: np.ndarray) -> bool:
        """
        非阻塞推送一帧处理后的 BGR 画面。
        采用丢旧保新策略，确保推流波动绝不阻塞算法主循环。
        """
        if self._stop_event.is_set():
            return False
        if not isinstance(frame, np.ndarray) or frame.size == 0 or frame.ndim not in (2, 3):
            return False

        # 1) 统一归一化为 bgr24 uint8，防止灰度/BGRA/异常 dtype 导致 FFmpeg rawvideo 管道错帧
        if frame.ndim == 2:
            frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        elif frame.shape[2] == 4:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        elif frame.shape[2] != 3:
            return False
        if frame.dtype != np.uint8:
            frame = np.clip(frame, 0, 255).astype(np.uint8)

        # 2) FFmpeg rawvideo 管道按固定帧字节数读入，输入分辨率不一致时必须先缩放对齐
        with self._config_lock:
            target_w = self._width
            target_h = self._height
        if frame.shape[1] != target_w or frame.shape[0] != target_h:
            frame = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_LINEAR)

        # 3) 加锁执行单槽覆盖：若上一帧尚未被推流线程取走则记为丢帧，并保证内存连续以便零拷贝写入
        with self._lock:
            dropped = self._latest_seq > self._last_written_seq
            self._latest_frame = np.ascontiguousarray(frame)
            self._latest_seq += 1
        if dropped:
            with self._metrics_lock:
                self._metrics.dropped_frames += 1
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

    # ---- FFmpeg 子进程管理与看门狗 ----

    def build_ffmpeg_command(self) -> list[str]:
        # 1) 构造 stdin(bgr24) -> H.264(yuv420p) -> RTSP/TCP 推流参数；GOP 约 1 秒兼顾首屏秒开与码率
        target_url = f"{self._rtsp_publish_base}/{self._path}"
        with self._config_lock:
            fps = self._fps
            width = self._width
            height = self._height
            bitrate = self._bitrate
        gop = max(int(round(fps)), 10)
        with self._metrics_lock:
            enc = self._metrics.encoder

        cmd = [
            self._ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{width}x{height}",
            "-r",
            f"{fps}",
            "-i",
            "-",
            "-an",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            bitrate,
            "-maxrate",
            bitrate,
            "-bufsize",
            bitrate,
            "-g",
            str(gop),
        ]

        # 2) 按所选编码器追加对应的零延迟/实时编码调优参数
        if enc == "libx264":
            cmd.extend(["-preset", "ultrafast", "-tune", "zerolatency"])
        elif enc == "h264_nvenc":
            cmd.extend(["-preset", "p1", "-tune", "ull", "-zerolatency", "1"])
        elif enc == "h264_qsv":
            cmd.extend(["-preset", "veryfast", "-bf", "0"])
        elif enc == "h264_videotoolbox":
            cmd.extend(["-realtime", "true", "-bf", "0"])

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

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
        )

        # 异步持续读取 stderr，防止管道缓冲区写满导致 FFmpeg 卡死
        stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(proc,),
            name=f"ffmpeg-stderr-{self.stream_id}",
            daemon=True,
        )
        self._stderr_thread = stderr_thread
        stderr_thread.start()
        return proc

    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stderr is None:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    with self._stderr_lock:
                        self._stderr_tail.append(line)
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                proc.stderr.close()

    def _terminate_process(self) -> None:
        """先终止 FFmpeg 子进程打破阻塞写，再关闭 stdin，最后等待 stderr 排空线程收尾。"""
        with self._proc_lock:
            proc = self._proc
            self._proc = None
            stderr_thread = self._stderr_thread
            self._stderr_thread = None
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
        if stderr_thread is not None:
            if stderr_thread.is_alive():
                stderr_thread.join(timeout=1.0)
        elif proc.stderr:
            with contextlib.suppress(Exception):
                proc.stderr.close()

    def _get_placeholder_bytes(self) -> bytes:
        with self._config_lock:
            if self._placeholder_bytes is None:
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
                self._placeholder_frame = np.ascontiguousarray(canvas)
                self._placeholder_bytes = self._placeholder_frame.tobytes()
            return self._placeholder_bytes

    def _push_loop(self) -> None:
        with self._config_lock:
            frame_interval = 1.0 / self._fps
        backoff = 1.0

        # 1) 外层看门狗循环：负责拉起 FFmpeg 并在管道断开/进程崩溃时按指数退避自动重建
        while not self._stop_event.is_set():
            try:
                proc = self._spawn_process()
                with self._proc_lock:
                    self._proc = proc
                if self._stop_event.is_set():
                    self._terminate_process()
                    break
                with self._metrics_lock:
                    self._metrics.running = True
                    self._metrics.last_error = None
                backoff = 1.0

                win_start = time.monotonic()
                win_frames = 0
                next_tick = time.monotonic()

                # 2) 内层定频写帧循环：按目标 FPS 持续喂帧，保证 MediaMTX 与 WebRTC 播放器不断流
                while not self._stop_event.is_set():
                    if proc.poll() is not None:
                        with self._stderr_lock:
                            tail = list(self._stderr_tail)[-5:]
                        raise RuntimeError(f"FFmpeg exited with code {proc.returncode}: " + " | ".join(tail))

                    # 3) 从单槽读取最新帧；尚未收到真实画面时按保活开关输出占位帧，无新帧时复用旧帧保活
                    with self._lock:
                        frame = self._latest_frame
                        is_new = self._latest_seq > self._last_written_seq
                        if is_new:
                            self._last_written_seq = self._latest_seq

                    payload: bytes | memoryview
                    if frame is None:
                        with self._config_lock:
                            keepalive_enabled = self._keepalive_enabled
                        if not keepalive_enabled:
                            self._stop_event.wait(0.05)
                            next_tick = time.monotonic()
                            continue
                        payload = self._get_placeholder_bytes()
                        with self._metrics_lock:
                            self._metrics.keepalive_frames += 1
                    else:
                        payload = memoryview(frame)
                        if not is_new:
                            with self._metrics_lock:
                                self._metrics.keepalive_frames += 1

                    # 4) 写入 FFmpeg stdin 管道并每秒刷新一次推流 FPS 指标
                    stdin = proc.stdin
                    if stdin is None:
                        raise RuntimeError("FFmpeg stdin pipe is unavailable")
                    _write_all(stdin, payload)
                    with self._metrics_lock:
                        self._metrics.pushed_frames += 1
                    win_frames += 1

                    now = time.monotonic()
                    if now - win_start >= 1.0:
                        with self._metrics_lock:
                            self._metrics.push_fps = win_frames / (now - win_start)
                        win_start = now
                        win_frames = 0

                    # 5) 漂移补偿节拍器：按单调时钟休眠至下一帧时刻；若已落后则重置基准避免追帧突刺
                    next_tick += frame_interval
                    sleep_sec = next_tick - time.monotonic()
                    if sleep_sec > 0:
                        self._stop_event.wait(sleep_sec)
                    else:
                        next_tick = time.monotonic()

            # 6) 异常恢复与清理：区分管道断开与进程崩溃，指数退避后重建，finally 确保回收旧子进程
            except BrokenPipeError as exc:
                if self._stop_event.is_set():
                    break
                self._handle_crash(ErrorCode.PUSH_PIPE_BROKEN, exc, backoff)
                self._stop_event.wait(backoff)
                backoff = min(15.0, backoff * 2.0)
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                self._handle_crash(ErrorCode.PUSH_PROCESS_CRASHED, exc, backoff)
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
            restart_count = self._metrics.restart_count
            encoder = self._metrics.encoder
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
                context={
                    "encoder": encoder,
                    "path": self._path,
                    "stderr_tail": stderr_tail,
                },
                exc=exc,
            )
