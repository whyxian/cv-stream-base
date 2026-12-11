from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

from cv_stream_base.mock_rtsp.publisher import (
    SyntheticRtspFeeder,
    VideoFileRtspFeeder,
    discover_video_files,
    sanitize_stream_path,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Loop local video files (or synthetic test frames) as live RTSP streams via MediaMTX."
    )
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        help="Local video file to publish (repeatable)",
    )
    parser.add_argument(
        "--dir",
        type=str,
        default=None,
        help="Scan a directory for video files (.mp4/.avi/.mkv/.mov/.flv)",
    )
    parser.add_argument(
        "--rtsp-base",
        type=str,
        default="rtsp://127.0.0.1:8554",
        help="MediaMTX RTSP base URL",
    )
    parser.add_argument(
        "--prefix",
        type=str,
        default="mock",
        help="RTSP path prefix (e.g. mock -> rtsp://host:8554/mock/<stem>)",
    )
    parser.add_argument("--fps", type=float, default=None, help="Target FPS for synthetic or re-encoded streams")
    parser.add_argument(
        "--reencode",
        action="store_true",
        help="Force H.264 re-encoding for local files (needed for non-H.264 AVI/MOV sources)",
    )
    parser.add_argument(
        "--synthetic-if-empty",
        action="store_true",
        help="Generate synthetic test RTSP streams when no local video files are found",
    )
    parser.add_argument(
        "--synthetic-count",
        type=int,
        default=2,
        help="Number of synthetic streams to spawn when --synthetic-if-empty triggers",
    )
    parser.add_argument(
        "--drop-every",
        type=float,
        default=0.0,
        help="Fault injection: simulate a stream drop every N seconds (0 disables)",
    )
    parser.add_argument(
        "--drop-duration",
        type=float,
        default=5.0,
        help="Fault injection: duration in seconds for each simulated stream drop",
    )
    parser.add_argument("--ffmpeg-bin", type=str, default="ffmpeg")

    args = parser.parse_args()
    rtsp_base = args.rtsp_base.rstrip("/")
    prefix = args.prefix.strip("/")

    # 1) 汇总 --file 与 --dir 指定的本地视频素材，并为每个文件构建一路 RTSP 循环推流器
    files: list[Path] = [Path(f) for f in args.file]
    if args.dir:
        files.extend(discover_video_files(Path(args.dir)))

    feeders: list[VideoFileRtspFeeder | SyntheticRtspFeeder] = []
    used_slugs: set[str] = set()
    if files and args.fps is not None and not args.reencode:
        print(
            "[mock-rtsp] Warning: --fps has no effect on local files without --reencode.",
            file=sys.stderr,
        )
    for video_file in files:
        if not video_file.is_file():
            print(f"[mock-rtsp] Warning: file not found or not a regular file: {video_file}", file=sys.stderr)
            continue
        base_slug = sanitize_stream_path(video_file.stem)
        slug = base_slug
        suffix = 2
        while slug in used_slugs:
            slug = f"{base_slug}_{suffix}"
            suffix += 1
        used_slugs.add(slug)
        url = f"{rtsp_base}/{prefix}/{slug}" if prefix else f"{rtsp_base}/{slug}"
        feeders.append(
            VideoFileRtspFeeder(
                video_file,
                rtsp_url=url,
                ffmpeg_bin=args.ffmpeg_bin,
                reencode=args.reencode,
                fps=args.fps if args.reencode else None,
                drop_every_sec=args.drop_every,
                drop_duration_sec=args.drop_duration,
            )
        )

    # 2) 无可用本地视频且启用兜底开关时，自动退化为实时合成测试流，保证开箱即跑
    if not feeders and args.synthetic_if_empty:
        synth_fps = args.fps if args.fps is not None else 25.0
        for idx in range(1, max(1, args.synthetic_count) + 1):
            label = f"synthetic_{idx}"
            url = f"{rtsp_base}/{prefix}/{label}" if prefix else f"{rtsp_base}/{label}"
            feeders.append(
                SyntheticRtspFeeder(
                    label,
                    rtsp_url=url,
                    fps=synth_fps,
                    ffmpeg_bin=args.ffmpeg_bin,
                    drop_every_sec=args.drop_every,
                    drop_duration_sec=args.drop_duration,
                )
            )

    if not feeders:
        print(
            "[mock-rtsp] No video files found. Pass --file, --dir, or --synthetic-if-empty.",
            file=sys.stderr,
        )
        sys.exit(1)

    # 3) 监听 SIGINT/SIGTERM 信号并在 finally 中统一停止所有 FFmpeg 子进程，防止产生孤儿推流进程
    stop_requested = False

    def _handle_sig(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        for feeder in feeders:
            if stop_requested:
                break
            feeder.start()
        if not stop_requested:
            print(f"[mock-rtsp] Running {len(feeders)} mock RTSP stream(s). Press Ctrl+C to stop.", flush=True)
        while not stop_requested:
            time.sleep(0.5)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        for feeder in feeders:
            feeder.stop()
        print("[mock-rtsp] Stopped.", flush=True)


if __name__ == "__main__":
    main()
