from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from cv_stream_base.config import AppSettings, LoggingConfig, StorageConfig
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.logging import ErrorCode
from cv_stream_base.core.pipeline import FrameRenderer
from cv_stream_base.core.publish import VideoPublisher
from cv_stream_base.inference import MockImageDetector, MockJsonDetector
from cv_stream_base.main import create_app
from cv_stream_base.mock_rtsp import SyntheticRtspFeeder, VideoFileRtspFeeder


def test_dual_mode_inference_clients_and_renderer() -> None:
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    packet = FramePacket(image=frame, stream_id="cam_01", frame_id=60, capture_ts=1.0)
    renderer = FrameRenderer(show_hud=True)

    # 模式 A：JSON 检测结果 -> 推理器只输出原始框（不直接发业务告警），由 FrameRenderer 自动绘制框与标签
    json_client = MockJsonDetector({"alert_every_frames": 60, "alert_burst_frames": 3})
    json_res = json_client.process(packet)
    assert len(json_res.detections) == 1
    assert json_res.detections[0].is_alert is True
    assert json_res.alerts == []
    out_json = renderer.render(packet, json_res, stream_name="1号工位")
    assert out_json.shape == frame.shape
    assert out_json.sum() > 0

    # 模式 B：推理服务直接返回已标注图像并通过 extra.has_defect 透传信号
    img_client = MockImageDetector({"defect_interval_frames": 60})
    img_res = img_client.process(packet)
    assert img_res.rendered_image is not None
    assert img_res.extra["has_defect"] is True
    assert img_res.alerts == []
    out_img = renderer.render(packet, img_res, stream_name="2号工位")
    assert out_img.shape == frame.shape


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
    assert "rtsp://mediamtx:8554/live/cam_01" in cmd
    assert "libx264" in cmd
    assert "1280x720" in cmd


def test_mock_rtsp_feeders(tmp_path: Path) -> None:
    dummy_mp4 = tmp_path / "factory_line.mp4"
    dummy_mp4.write_bytes(b"")
    feeder = VideoFileRtspFeeder(dummy_mp4, rtsp_url="rtsp://127.0.0.1:8554/mock/factory_line")
    cmd = feeder.build_command()
    assert "-stream_loop" in cmd
    assert "-re" in cmd
    assert "rtsp://127.0.0.1:8554/mock/factory_line" in cmd

    synth = SyntheticRtspFeeder("synthetic_1", rtsp_url="rtsp://127.0.0.1:8554/mock/synthetic_1")
    img = synth.render_synthetic_frame(10)
    assert img.shape == (720, 1280, 3)


def test_fastapi_endpoints_and_biz_log_download(tmp_path: Path) -> None:
    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "app.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
        streams=[],
    )
    app = create_app(settings, auto_start_streams=False)

    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

        assert client.get("/api/streams").json() == {"items": []}

        # 触发一条业务异常日志并校验查询与下载接口
        log = app.state.log_hub.get_logger("test_mod", stream_id="cam_01")
        log.biz_error("测试现场报错", code=ErrorCode.ALGO_HTTP_ERROR)
        app.state.log_hub.flush()

        recent = client.get("/api/logs/biz/recent?stream_id=cam_01").json()["items"]
        assert len(recent) == 1
        assert recent[0]["error_code"] == "E-ALGO-002"

        today = datetime.now().strftime("%Y-%m-%d")
        dates = client.get("/api/logs/biz/dates").json()["dates"]
        assert today in dates

        history = client.get(f"/api/logs/biz/history?date={today}&level=ERROR").json()["items"]
        assert len(history) == 1

        dl = client.get(f"/api/logs/biz/download?date={today}")
        assert dl.status_code == 200
        assert "测试现场报错" in dl.text
