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
        description="通过 MediaMTX 将本地测试视频文件（或合成测试画面）循环转为实时 RTSP 测试流。"
    )
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        help="指定要推流的视频文件（可重复传入多个）",
    )
    parser.add_argument(
        "--dir",
        type=str,
        default=None,
        help="扫描该目录下所有视频文件（支持 .mp4/.avi/.mkv/.mov/.flv）",
    )
    parser.add_argument(
        "--rtsp-base",
        type=str,
        default="rtsp://127.0.0.1:8554",
        help="MediaMTX RTSP 基础地址",
    )
    parser.add_argument(
        "--prefix",
        type=str,
        default="mock",
        help="RTSP 路径前缀（例如 mock -> rtsp://host:8554/mock/<文件名>）",
    )
    parser.add_argument("--fps", type=float, default=25.0, help="合成流或重编码推流的目标帧率")
    parser.add_argument(
        "--reencode",
        action="store_true",
        help="循环推本地视频时强制转码为 H.264（适用于非 H.264 编码的 AVI/MOV 文件）",
    )
    parser.add_argument(
        "--synthetic-if-empty",
        action="store_true",
        help="未发现本地视频文件时，自动生成合成测试 RTSP 流",
    )
    parser.add_argument(
        "--synthetic-count",
        type=int,
        default=2,
        help="触发 --synthetic-if-empty 时生成的合成流路数",
    )
    parser.add_argument(
        "--drop-every",
        type=float,
        default=0.0,
        help="故障注入：每隔 N 秒模拟一次断流（0 表示关闭）",
    )
    parser.add_argument(
        "--drop-duration",
        type=float,
        default=5.0,
        help="故障注入：每次模拟断流持续的秒数",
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
    for video_file in files:
        if not video_file.exists():
            print(f"[mock-rtsp] Warning: file not found: {video_file}", file=sys.stderr)
            continue
        slug = sanitize_stream_path(video_file.stem)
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
        for idx in range(1, max(1, args.synthetic_count) + 1):
            label = f"synthetic_{idx}"
            url = f"{rtsp_base}/{prefix}/{label}" if prefix else f"{rtsp_base}/{label}"
            feeders.append(
                SyntheticRtspFeeder(
                    label,
                    rtsp_url=url,
                    fps=args.fps,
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

    for feeder in feeders:
        feeder.start()

    print(f"[mock-rtsp] Running {len(feeders)} mock RTSP stream(s). Press Ctrl+C to stop.", flush=True)
    try:
        while not stop_requested:
            time.sleep(0.5)
    finally:
        for feeder in feeders:
            feeder.stop()
        print("[mock-rtsp] Stopped.", flush=True)


if __name__ == "__main__":
    main()
