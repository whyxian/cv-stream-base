from __future__ import annotations

import contextlib
import math
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from cv_stream_base.core.logging import sanitize_url
from cv_stream_base.core.publish import resolve_ffmpeg_binary
from cv_stream_base.core.publish.video_publisher import _write_all

VIDEO_EXTENSIONS = frozenset({".mp4", ".avi", ".mkv", ".mov", ".flv", ".ts", ".m4v"})


def discover_video_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)


def sanitize_stream_path(name: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in name).strip("_")
    return clean or "video"


class VideoFileRtspFeeder:
    """
    通过 FFmpeg -> MediaMTX 将本地测试视频文件（mp4/avi/mkv 等）循环推成实时 RTSP 流。
    支持可选断流故障注入（`drop_every_sec`、`drop_duration_sec`），用于验证拉流重连与日志链路。
    """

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
        if fps is not None and (isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0):
            raise ValueError("fps must be finite and > 0")
        if isinstance(drop_every_sec, bool) or not math.isfinite(drop_every_sec) or drop_every_sec < 0:
            raise ValueError("drop_every_sec must be finite and >= 0")
        if isinstance(drop_duration_sec, bool) or not math.isfinite(drop_duration_sec) or drop_duration_sec < 0:
            raise ValueError("drop_duration_sec must be finite and >= 0")
        self.video_path = Path(video_path)
        self.rtsp_url = rtsp_url
        self._ffmpeg_bin = ffmpeg_bin
        self._reencode = reencode
        self._fps = float(fps) if fps is not None else None
        self._drop_every_sec = drop_every_sec
        self._drop_duration_sec = drop_duration_sec
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def build_command(self) -> list[str]:
        # 1) 使用 -re 按原始帧率匀速推流、-stream_loop -1 无限循环，模拟 7x24 真实摄像头
        safe_input = f"file:{self.video_path.resolve()}"
        cmd = [
            self._ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-re",
            "-stream_loop",
            "-1",
            "-i",
            safe_input,
            "-an",
        ]
        # 2) 默认走 -c:v copy 零转码以节省 CPU；若源文件非 H.264 或需要改帧率则降级为低延迟软编
        if self._reencode or self._fps is not None:
            if self._fps is not None:
                cmd.extend(["-r", str(self._fps)])
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-tune",
                    "zerolatency",
                    "-pix_fmt",
                    "yuv420p",
                ]
            )
        else:
            cmd.extend(["-c:v", "copy"])

        cmd.extend(["-f", "rtsp", "-rtsp_transport", "tcp", self.rtsp_url])
        return cmd

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            resolved = resolve_ffmpeg_binary(self._ffmpeg_bin)
            if resolved is None:
                raise FileNotFoundError(f"FFmpeg binary not found: {self._ffmpeg_bin}")
            self._ffmpeg_bin = resolved
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name=f"mock-file-{self.video_path.stem}",
                daemon=True,
            )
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
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=2.0)

    def _run_loop(self) -> None:
        safe_url = sanitize_url(self.rtsp_url)
        while not self._stop_event.is_set():
            # 1) 拉起 FFmpeg 子进程向 MediaMTX 推送测试视频流
            cmd = self.build_command()
            print(f"[mock-rtsp] Publishing {self.video_path.name} -> {safe_url}", flush=True)
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
            with self._proc_lock:
                self._proc = proc
            started = time.monotonic()

            # 2) 守护子进程状态；若开启断流故障注入，到达间隔后主动强杀并静默等待恢复
            did_drop = False
            while not self._stop_event.is_set():
                if proc.poll() is not None:
                    break
                if 0 < self._drop_every_sec <= (time.monotonic() - started):
                    print(
                        f"[mock-rtsp] Injecting disconnect on {safe_url} for {self._drop_duration_sec}s",
                        flush=True,
                    )
                    self._terminate()
                    self._stop_event.wait(self._drop_duration_sec)
                    did_drop = True
                    break
                self._stop_event.wait(0.25)

            # 3) 清理残留进程；故障注入已完成等待则立即重推，否则短暂退避后自动重推
            self._terminate()
            if did_drop:
                continue
            if not self._stop_event.is_set():
                self._stop_event.wait(1.0)


class SyntheticRtspFeeder:
    """
    实时生成带高精度时钟、帧号和移动目标的合成视频画面，并推送至 MediaMTX 生成 RTSP 流。
    适合无物理摄像头或暂无现场测试视频素材时的快速联调。
    """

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
        if isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0:
            raise ValueError("fps must be finite and > 0")
        if width <= 0 or height <= 0:
            raise ValueError("width and height must be positive")
        if isinstance(drop_every_sec, bool) or not math.isfinite(drop_every_sec) or drop_every_sec < 0:
            raise ValueError("drop_every_sec must be finite and >= 0")
        if isinstance(drop_duration_sec, bool) or not math.isfinite(drop_duration_sec) or drop_duration_sec < 0:
            raise ValueError("drop_duration_sec must be finite and >= 0")
        self.stream_label = stream_label
        self.rtsp_url = rtsp_url
        self._width = max(2, int(width) // 2 * 2)
        self._height = max(2, int(height) // 2 * 2)
        self._fps = float(fps)
        self._ffmpeg_bin = ffmpeg_bin
        self._drop_every_sec = drop_every_sec
        self._drop_duration_sec = drop_duration_sec
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def render_synthetic_frame(self, frame_idx: int) -> np.ndarray:
        frame = np.full((self._height, self._width, 3), (26, 30, 38), dtype=np.uint8)

        # 绘制背景参考网格
        for x in range(0, self._width, 80):
            cv2.line(frame, (x, 0), (x, self._height), (38, 44, 56), 1)
        for y in range(0, self._height, 80):
            cv2.line(frame, (0, y), (self._width, y), (38, 44, 56), 1)

        # 绘制平滑移动目标，便于直观观察帧率、延迟与降帧效果
        angle = frame_idx * 0.06
        cx = int(self._width * (0.5 + 0.30 * math.cos(angle)))
        cy = int(self._height * (0.52 + 0.22 * math.sin(angle * 1.3)))
        cv2.circle(frame, (cx, cy), 46, (80, 190, 255), -1)
        cv2.circle(frame, (cx, cy), 48, (255, 255, 255), 2)

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        cv2.putText(
            frame,
            f"MOCK RTSP | {self.stream_label} | {self._fps:.0f} FPS",
            (32, 64),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (240, 245, 255),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            frame,
            f"TIME: {now_str}   FRAME: {frame_idx:06d}",
            (32, 112),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.85,
            (120, 230, 170),
            2,
            cv2.LINE_AA,
        )
        return np.ascontiguousarray(frame)

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            resolved = resolve_ffmpeg_binary(self._ffmpeg_bin)
            if resolved is None:
                raise FileNotFoundError(f"FFmpeg binary not found: {self._ffmpeg_bin}")
            self._ffmpeg_bin = resolved
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name=f"mock-synth-{self.stream_label}",
                daemon=True,
            )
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

    def _run_loop(self) -> None:
        interval = 1.0 / self._fps
        frame_idx = 0
        safe_url = sanitize_url(self.rtsp_url)

        while not self._stop_event.is_set():
            # 1) 启动接收 stdin 裸 bgr24 帧的 FFmpeg 进程，以低延迟 H.264 经 TCP 推送至 MediaMTX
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
                f"{self._width}x{self._height}",
                "-r",
                str(self._fps),
                "-i",
                "-",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-pix_fmt",
                "yuv420p",
                "-g",
                str(max(10, int(self._fps))),
                "-f",
                "rtsp",
                "-rtsp_transport",
                "tcp",
                self.rtsp_url,
            ]
            print(f"[mock-rtsp] Publishing synthetic stream -> {safe_url}", flush=True)
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0)
            with self._proc_lock:
                self._proc = proc
            started = time.monotonic()
            next_tick = started
            did_drop = False

            try:
                while not self._stop_event.is_set():
                    if proc.poll() is not None:
                        break
                    # 2) 可选断流故障注入：到点主动中断推流并等待指定时长，验证下游拉流重连机制
                    if 0 < self._drop_every_sec <= (time.monotonic() - started):
                        print(
                            f"[mock-rtsp] Injecting disconnect on {safe_url} for {self._drop_duration_sec}s",
                            flush=True,
                        )
                        self._terminate()
                        self._stop_event.wait(self._drop_duration_sec)
                        did_drop = True
                        break

                    # 3) 生成带实时时钟的合成帧并写入 FFmpeg 管道，采用单调时钟补偿漂移以稳住目标 FPS
                    frame_idx += 1
                    frame = self.render_synthetic_frame(frame_idx)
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
            finally:
                self._terminate()

            if did_drop:
                continue
            if not self._stop_event.is_set():
                self._stop_event.wait(1.0)
