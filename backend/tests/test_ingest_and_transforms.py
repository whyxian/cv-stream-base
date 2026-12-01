from __future__ import annotations

from pathlib import Path

import av
import numpy as np

from cv_stream_base.core.ingest import AspectMode, RtspStream, StreamState, transform_frame


def _create_sample_mp4(path: Path, *, frames: int = 12, width: int = 320, height: int = 240) -> None:
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=24)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        for i in range(frames):
            img = np.full((height, width, 3), (i * 15 % 255, 80, 140), dtype=np.uint8)
            av_frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            for packet in stream.encode(av_frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


def test_transform_frame_aspect_modes() -> None:
    src = np.full((240, 320, 3), (50, 100, 150), dtype=np.uint8)  # 原始比例 4:3

    stretched = transform_frame(src, width=640, height=360, aspect_mode=AspectMode.STRETCH)
    assert stretched.shape == (360, 640, 3)

    letterboxed = transform_frame(src, width=640, height=360, aspect_mode=AspectMode.LETTERBOX)
    assert letterboxed.shape == (360, 640, 3)
    # 左右补边区域应为纯黑
    assert tuple(letterboxed[180, 2]) == (0, 0, 0)
    assert tuple(letterboxed[180, 320]) == (50, 100, 150)

    cropped = transform_frame(src, width=640, height=360, aspect_mode=AspectMode.CENTER_CROP)
    assert cropped.shape == (360, 640, 3)
    assert tuple(cropped[0, 0]) == (50, 100, 150)

    kept = transform_frame(src, width=640, height=360, aspect_mode=AspectMode.KEEP)
    assert kept.shape == (360, 480, 3)

    by_ratio = transform_frame(src, width=320, aspect_ratio=(16, 9), aspect_mode=AspectMode.STRETCH)
    assert by_ratio.shape == (180, 320, 3)


def test_rtsp_stream_reads_frames_with_fluent_api(tmp_path: Path) -> None:
    video_path = tmp_path / "sample.mp4"
    _create_sample_mp4(video_path, frames=15)

    stream = (
        RtspStream(str(video_path), stream_id="test_cam")
        .set_fps(15)
        .set_resolution(320, 180)
        .set_aspect_mode("letterbox")
        .set_reconnect(max_retries=0)
        .start()
    )
    try:
        packet = stream.get_latest_frame(timeout=3.0)
        assert packet is not None
        assert packet.stream_id == "test_cam"
        assert packet.image.shape == (180, 320, 3)
        assert packet.frame_id >= 1
    finally:
        stream.stop()


def test_rtsp_stream_exhausts_retries_on_invalid_url() -> None:
    stream = (
        RtspStream("rtsp://127.0.0.1:1/nonexistent", stream_id="bad_cam")
        .set_read_timeout(0.3)
        .set_reconnect(max_retries=1, base_delay=0.1, max_delay=0.2)
        .start()
    )
    try:
        # 等待重试次数耗尽并切至 ERROR 状态
        import time

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if stream.get_metrics()["state"] == StreamState.ERROR.value:
                break
            time.sleep(0.1)
        assert stream.get_metrics()["state"] == StreamState.ERROR.value
        assert stream.get_metrics()["reconnect_count"] >= 1
    finally:
        stream.stop()
