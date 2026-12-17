from __future__ import annotations

import contextlib
import math
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from cv_stream_base.core.logging import sanitize_url
from cv_stream_base.core.publish import resolve_ffmpeg_binary
from cv_stream_base.core.publish.video_publisher import _write_all

VIDEO_EXTENSIONS = frozenset({".mp4", ".avi", ".mkv", ".mov", ".flv", ".ts", ".m4v"})
_FFMPEG_HEAD = ["-hide_banner", "-loglevel", "warning"]
_X264_FLAGS = ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p"]
_RTSP_OUT_FLAGS = ["-f", "rtsp", "-rtsp_transport", "tcp"]
_RAW_IN_FLAGS = ["-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "bgr24"]


def discover_video_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)


def sanitize_stream_path(name: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in name).strip("_")
    return clean or "video"


def _validate_finite(value: float, name: str, *, allow_zero: bool) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or (value < 0 if allow_zero else value <= 0):
        raise ValueError(f"{name} must be finite and {'>=' if allow_zero else '>'} 0")
    return float(value)


class _BaseRtspFeeder(ABC):
    """RTSP 推流器基类：统一管理 FFmpeg 子进程生命周期、线程锁与断流故障注入。"""

    def __init__(
        self,
        rtsp_url: str,
        ffmpeg_bin: str,
        fps: float | None,
        drop_every_sec: float,
        drop_duration_sec: float,
        thread_name: str,
    ) -> None:
        self.rtsp_url = rtsp_url
        self._ffmpeg_bin = ffmpeg_bin
        self._fps = _validate_finite(fps, "fps", allow_zero=False) if fps is not None else None
        self._drop_every_sec = _validate_finite(drop_every_sec, "drop_every_sec", allow_zero=True)
        self._drop_duration_sec = _validate_finite(drop_duration_sec, "drop_duration_sec", allow_zero=True)
        self._thread_name = thread_name
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            resolved = resolve_ffmpeg_binary(self._ffmpeg_bin)
            if resolved is None:
                raise FileNotFoundError(f"FFmpeg binary not found: {self._ffmpeg_bin}")
            self._ffmpeg_bin = resolved
            self._stop_event.clear()
            thread = threading.Thread(target=self._run_loop, name=self._thread_name, daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_event.set()
            self._terminate()
            thread = self._thread
            if thread and thread.is_alive():
                thread.join(timeout=3.0)
            if thread and not thread.is_alive():
                self._thread = None

    def _terminate(self) -> None:
        with self._proc_lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=2.0)
        with contextlib.suppress(Exception):
            if proc.stdin:
                proc.stdin.close()

    def _open_proc(self, cmd: list[str], *, pipe_stdin: bool = False) -> tuple[subprocess.Popen[bytes], float]:
        proc = subprocess.Popen(  # noqa: S603 - 参数化列表拉起 FFmpeg 推流子进程
            cmd,
            stdin=subprocess.PIPE if pipe_stdin else None,
            stdout=subprocess.DEVNULL,
            bufsize=0 if pipe_stdin else -1,
        )
        with self._proc_lock:
            self._proc = proc
        return proc, time.monotonic()

    def _maybe_inject_drop(self, started: float, safe_url: str) -> bool:
        """到达故障注入间隔时主动强杀子进程并等待恢复时长，用于验证拉流重连。"""
        if not (0 < self._drop_every_sec <= (time.monotonic() - started)):
            return False
        print(f"[mock-rtsp] Injecting disconnect on {safe_url} for {self._drop_duration_sec}s", flush=True)
        self._terminate()
        self._stop_event.wait(self._drop_duration_sec)
        return True

    def _run_loop(self) -> None:
        safe_url = sanitize_url(self.rtsp_url)
        while not self._stop_event.is_set():
            try:
                did_drop = self._run_session(safe_url)
            finally:
                self._terminate()
            if not did_drop and not self._stop_event.is_set():
                self._stop_event.wait(1.0)

    @abstractmethod
    def _run_session(self, safe_url: str) -> bool:
        """启动单次推流会话并返回是否因断流故障注入而结束。"""


class VideoFileRtspFeeder(_BaseRtspFeeder):
    """将本地测试视频文件通过 FFmpeg -> MediaMTX 循环推成实时 RTSP 流。"""

    def __init__(
        self,
        video_path: Path,
        *,
        rtsp_url: str,
        ffmpeg_bin: str = "ffmpeg",
        reencode: bool = False,
        fps: float | None = None,
        drop_every_sec: float = 0.0,
        drop_duration_sec: float = 5.0,
    ) -> None:
        self.video_path = Path(video_path)
        self._reencode = reencode
        super().__init__(
            rtsp_url, ffmpeg_bin, fps, drop_every_sec, drop_duration_sec, f"mock-file-{self.video_path.stem}"
        )

    def build_command(self) -> list[str]:
        # 1) -re 按原始帧率匀速推流、-stream_loop -1 无限循环，模拟 7x24 真实摄像头
        cmd = [
            self._ffmpeg_bin,
            *_FFMPEG_HEAD,
            "-re",
            "-stream_loop",
            "-1",
            "-i",
            f"file:{self.video_path.resolve()}",
            "-an",
        ]
        # 2) 默认走 -c:v copy 零转码；若源文件非 H.264 或需要改帧率则降级为低延迟软编
        if self._reencode or self._fps is not None:
            if self._fps is not None:
                cmd.extend(["-r", str(self._fps)])
            cmd.extend(_X264_FLAGS)
        else:
            cmd.extend(["-c:v", "copy"])
        return [*cmd, *_RTSP_OUT_FLAGS, self.rtsp_url]

    def _run_session(self, safe_url: str) -> bool:
        print(f"[mock-rtsp] Publishing {self.video_path.name} -> {safe_url}", flush=True)
        proc, started = self._open_proc(self.build_command())
        while not self._stop_event.is_set():
            if proc.poll() is not None:
                return False
            if self._maybe_inject_drop(started, safe_url):
                return True
            self._stop_event.wait(0.25)
        return False


class SyntheticRtspFeeder(_BaseRtspFeeder):
    """实时生成带高精度时钟、帧号和移动目标的合成视频画面并推送至 MediaMTX。"""

    def __init__(
        self,
        stream_label: str,
        *,
        rtsp_url: str,
        width: int = 1280,
        height: int = 720,
        fps: float = 25.0,
        ffmpeg_bin: str = "ffmpeg",
        drop_every_sec: float = 0.0,
        drop_duration_sec: float = 5.0,
    ) -> None:
        if width <= 0 or height <= 0:
            raise ValueError("width and height must be positive")
        self.stream_label = stream_label
        self._width = max(2, int(width) // 2 * 2)
        self._height = max(2, int(height) // 2 * 2)
        super().__init__(rtsp_url, ffmpeg_bin, fps, drop_every_sec, drop_duration_sec, f"mock-synth-{stream_label}")
        self._frame_idx = 0

    def render_synthetic_frame(self, frame_idx: int) -> np.ndarray:
        frame = np.full((self._height, self._width, 3), (26, 30, 38), dtype=np.uint8)
        for x in range(0, self._width, 80):
            cv2.line(frame, (x, 0), (x, self._height), (38, 44, 56), 1)
        for y in range(0, self._height, 80):
            cv2.line(frame, (0, y), (self._width, y), (38, 44, 56), 1)
        angle = frame_idx * 0.06
        cx, cy = (
            int(self._width * (0.5 + 0.30 * math.cos(angle))),
            int(self._height * (0.52 + 0.22 * math.sin(angle * 1.3))),
        )
        cv2.circle(frame, (cx, cy), 46, (80, 190, 255), -1)
        cv2.circle(frame, (cx, cy), 48, (255, 255, 255), 2)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        fps_val = self._fps or 25.0
        for text, y, scale, color in (
            (f"MOCK RTSP | {self.stream_label} | {fps_val:.0f} FPS", 64, 1.0, (240, 245, 255)),
            (f"TIME: {now_str}   FRAME: {frame_idx:06d}", 112, 0.85, (120, 230, 170)),
        ):
            cv2.putText(frame, text, (32, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2, cv2.LINE_AA)
        return np.ascontiguousarray(frame)

    def _run_session(self, safe_url: str) -> bool:
        fps_val = self._fps or 25.0
        interval = 1.0 / fps_val
        cmd = [
            self._ffmpeg_bin,
            *_FFMPEG_HEAD,
            *_RAW_IN_FLAGS,
            "-s",
            f"{self._width}x{self._height}",
            "-r",
            str(fps_val),
            "-i",
            "-",
            "-an",
            *_X264_FLAGS,
            "-g",
            str(max(10, int(fps_val))),
            *_RTSP_OUT_FLAGS,
            self.rtsp_url,
        ]
        print(f"[mock-rtsp] Publishing synthetic stream -> {safe_url}", flush=True)
        proc, started = self._open_proc(cmd, pipe_stdin=True)
        next_tick = started
        try:
            while not self._stop_event.is_set():
                if proc.poll() is not None:
                    return False
                if self._maybe_inject_drop(started, safe_url):
                    return True
                self._frame_idx += 1
                frame = self.render_synthetic_frame(self._frame_idx)
                stdin = proc.stdin
                if stdin is None:
                    raise RuntimeError("FFmpeg stdin pipe is unavailable")
                _write_all(stdin, memoryview(frame))
                next_tick += interval
                sleep_sec = next_tick - time.monotonic()
                if sleep_sec > 0:
                    self._stop_event.wait(sleep_sec)
                else:
                    next_tick = time.monotonic()
        except (BrokenPipeError, ValueError, OSError, RuntimeError):
            pass
        return False
