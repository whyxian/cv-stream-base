from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from conftest import make_frame_packet
from fastapi.testclient import TestClient

from cv_stream_base.core.logging import ErrorCode
from cv_stream_base.core.pipeline import FrameRenderer
from cv_stream_base.core.publish import VideoPublisher
from cv_stream_base.inference import MockImageDetector, MockJsonDetector
from cv_stream_base.mock_rtsp import SyntheticRtspFeeder, VideoFileRtspFeeder


def test_dual_mode_inference_clients_and_renderer() -> None:
    packet = make_frame_packet(frame_id=60, width=640, height=360)
    renderer = FrameRenderer(show_hud=True)

    json_res = MockJsonDetector({"alert_every_frames": 60, "alert_burst_frames": 3}).process(packet)
    assert len(json_res.detections) == 1 and json_res.detections[0].is_alert is True and json_res.alerts == []
    out_json = renderer.render(packet, json_res, stream_name="1号工位")
    assert out_json.shape == packet.image.shape and out_json.sum() > 0

    img_res = MockImageDetector({"defect_interval_frames": 60}).process(packet)
    assert img_res.rendered_image is not None and img_res.extra["has_defect"] is True and img_res.alerts == []
    assert renderer.render(packet, img_res, stream_name="2号工位").shape == packet.image.shape


def test_video_publisher_urls_and_command() -> None:
    pub = (
        VideoPublisher(
            "cam_01",
            mediamtx_rtsp_base="rtsp://mediamtx:8554",
            webrtc_public_base="http://10.0.0.5:8889",
            hls_public_base="http://10.0.0.5:8888",
            rtsp_public_base="rtsp://10.0.0.5:8554",
        )
        .set_fps(12)
        .set_resolution(1280, 720)
        .set_bitrate("1.5M")
        .set_encoder("libx264")
    )
    urls = pub.get_play_urls()
    assert urls["webrtc_whep"] == "http://10.0.0.5:8889/live/cam_01/whep"
    assert urls["hls"] == "http://10.0.0.5:8888/live/cam_01/index.m3u8"
    assert urls["rtsp"] == "rtsp://10.0.0.5:8554/live/cam_01"

    cmd = pub.build_ffmpeg_command()
    assert "rtsp://mediamtx:8554/live/cam_01" in cmd and "libx264" in cmd and "1280x720" in cmd


def test_mock_rtsp_feeders(tmp_path: Path) -> None:
    dummy_mp4 = tmp_path / "factory_line.mp4"
    dummy_mp4.write_bytes(b"")
    cmd = VideoFileRtspFeeder(dummy_mp4, rtsp_url="rtsp://127.0.0.1:8554/mock/factory_line").build_command()
    assert "-stream_loop" in cmd and "-re" in cmd and "rtsp://127.0.0.1:8554/mock/factory_line" in cmd

    img = SyntheticRtspFeeder("synthetic_1", rtsp_url="rtsp://127.0.0.1:8554/mock/synthetic_1").render_synthetic_frame(
        10
    )
    assert img.shape == (720, 1280, 3)


def test_fastapi_endpoints_and_biz_log_download(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    app: Any = client.app
    resp = client.get("/api/health")
    assert resp.status_code == 200 and resp.json()["code"] == "OK" and resp.json()["data"]["status"] == "ok"
    assert client.get("/api/streams").json()["data"] == {"items": []}

    app.state.log_hub.get_logger("test_mod", stream_id="cam_01").biz_error(
        "测试现场报错", code=ErrorCode.ALGO_HTTP_ERROR
    )
    app.state.log_hub.flush()

    recent = client.get("/api/logs/biz/recent?stream_id=cam_01").json()["data"]["items"]
    assert len(recent) == 1 and recent[0]["error_code"] == "E-ALGO-002"

    today = datetime.now().strftime("%Y-%m-%d")
    assert today in client.get("/api/logs/biz/dates").json()["data"]["dates"]
    assert len(client.get(f"/api/logs/biz/history?date={today}&level=ERROR").json()["data"]["items"]) == 1

    dl = client.get(f"/api/logs/biz/download?date={today}")
    assert dl.status_code == 200 and "测试现场报错" in dl.text
