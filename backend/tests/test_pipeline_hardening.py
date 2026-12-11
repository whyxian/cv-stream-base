from __future__ import annotations

import io
import json
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import cv2
import httpx
import numpy as np
import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.config import (
    AppSettings,
    BizLogConfig,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    MediaMtxConfig,
    ServerConfig,
    StorageConfig,
    StreamItemConfig,
)
from cv_stream_base.core.ingest import FramePacket, RtspStream
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.pipeline import FrameRenderer, PipelineManager, StreamPipeline
from cv_stream_base.core.pipeline.manager import StreamAlreadyExistsError
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.publish import VideoPublisher
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import (
    BUILTIN_INFERENCE_CLIENTS,
    BUILTIN_INFERENCE_SPECS,
    HttpInferenceClient,
    HttpInferenceParams,
    InferenceServiceRegistry,
)
from cv_stream_base.main import create_app


def _make_packet(frame_id: int = 1, stream_id: str = "cam_01") -> FramePacket:
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    return FramePacket(image=img, stream_id=stream_id, frame_id=frame_id, capture_ts=1.0)


def test_http_inference_client_modes_validation_and_circuit_breaker() -> None:
    # 1) JSON 模式 + 自定义 headers 校验
    captured_headers: dict[str, str] = {}

    def json_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "detections": [
                    {
                        "bbox": [10, 20, 50, 60],
                        "label": "person",
                        "state": "helmet_missing",
                        "score": 0.9,
                        "is_alert": True,
                    }
                ],
                "alerts": [{"message": "alert", "level": "WARNING", "detail": {"rule": "ext"}}],
                "extra": {"k": "v"},
            },
        )

    client = HttpInferenceClient(
        {
            "endpoint": "http://mock.local/infer",
            "headers": {"X-Model-Key": "secret-123"},
            "circuit_breaker_threshold": 2,
            "circuit_breaker_cooldown_sec": 5.0,
        },
        response_mode="json",
    )
    client._client = httpx.Client(transport=httpx.MockTransport(json_handler))
    res = client.process(_make_packet())
    assert captured_headers.get("x-model-key") == "secret-123"
    assert len(res.detections) == 1
    assert res.detections[0].bbox == (10, 20, 50, 60)
    assert res.alerts[0].level == "WARNING"
    client.close()

    # 2) Image 模式校验
    ok, jpg = cv2.imencode(".jpg", np.full((64, 64, 3), 128, dtype=np.uint8))
    assert ok
    img_bytes = jpg.tobytes()

    img_client = HttpInferenceClient({"endpoint": "http://mock.local/infer"}, response_mode="image")
    img_client._client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=img_bytes)))
    img_res = img_client.process(_make_packet())
    assert img_res.rendered_image is not None
    assert img_res.rendered_image.shape == (64, 64, 3)
    img_client.close()

    # 3) bbox 非 4 元组、非法 alert.level、超 10MB 响应限制校验
    bad_bbox_client = HttpInferenceClient({"endpoint": "http://mock.local/infer"}, response_mode="json")
    bad_bbox_client._client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"detections": [{"bbox": [1, 2, 3]}]}))
    )
    with pytest.raises(ValueError, match="4-element"):
        bad_bbox_client.process(_make_packet())
    bad_bbox_client.close()

    bad_level_client = HttpInferenceClient({"endpoint": "http://mock.local/infer"}, response_mode="json")
    bad_level_client._client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"alerts": [{"message": "x", "level": "CRITICAL"}]})
        )
    )
    with pytest.raises(ValueError, match="Invalid alert level"):
        bad_level_client.process(_make_packet())
    bad_level_client.close()

    oversized_client = HttpInferenceClient({"endpoint": "http://mock.local/infer"}, response_mode="json")
    oversized_client._client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, headers={"content-length": str(11 * 1024 * 1024)}, content=b"{}")
        )
    )
    with pytest.raises(ValueError, match="10MB"):
        oversized_client.process(_make_packet())
    oversized_client.close()

    # 4) 连续失败触发熔断器
    cb_client = HttpInferenceClient(
        {
            "endpoint": "http://mock.local/infer",
            "circuit_breaker_threshold": 2,
            "circuit_breaker_cooldown_sec": 30.0,
        },
        response_mode="json",
    )
    cb_client._client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500, text="err")))
    with pytest.raises(httpx.HTTPStatusError):
        cb_client.process(_make_packet())
    with pytest.raises(httpx.HTTPStatusError):
        cb_client.process(_make_packet())
    with pytest.raises(RuntimeError, match="circuit breaker open"):
        cb_client.process(_make_packet())
    cb_client.close()


def test_stream_pipeline_run_loop_and_error_classification(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "pipe.db")
    hub = LogHub(
        LoggingConfig(
            root_dir=str(tmp_path / "logs"),
            biz=BizLogConfig(dedup_window_sec=0.0, write_sqlite=True),
            dev=DevLogConfig(console_enabled=False),
        ),
        db=db,
    )
    try:
        cfg = StreamItemConfig(
            stream_id="cam_loop",
            name="LoopCam",
            rtsp_url="rtsp://127.0.0.1:8554/live/cam_loop",
            publish_enabled=False,
        )

        # 依次模拟：正常帧（带 WARNING 告警） -> Timeout -> HTTP 500 -> JSONDecodeError
        packets: list[FramePacket | None] = [
            _make_packet(1, "cam_loop"),
            _make_packet(2, "cam_loop"),
            _make_packet(3, "cam_loop"),
            _make_packet(4, "cam_loop"),
        ]
        idx = 0

        class FakeAdapter:
            def process(self, packet: FramePacket) -> AlgoResult:
                if packet.frame_id == 1:
                    return AlgoResult(
                        detections=[Detection(bbox=(5, 5, 40, 40), label="person", score=0.95, is_alert=True)],
                        alerts=[AlgoAlert(message="hit", level="WARNING", detail={"rule": "test_rule"})],
                    )
                if packet.frame_id == 2:
                    raise httpx.ReadTimeout("timeout")
                if packet.frame_id == 3:
                    req = httpx.Request("POST", "http://127.0.0.1:9000/infer")
                    raise httpx.HTTPStatusError("500", request=req, response=httpx.Response(500, request=req))
                raise json.JSONDecodeError("bad", "{", 1)

            def close(self) -> None:
                return None

        pipeline = StreamPipeline(
            cfg,
            inference_client=FakeAdapter(),
            mediamtx=MediaMtxConfig(),
            ffmpeg_bin="ffmpeg",
            log_hub=hub,
            db=db,
            heartbeat_interval_sec=0.0,
        )

        def fake_get_latest_frame(*, timeout: float | None = 0.5, only_new: bool = True) -> FramePacket | None:
            nonlocal idx
            if idx < len(packets):
                pkt = packets[idx]
                idx += 1
                return pkt
            pipeline._stop_event.set()
            return None

        pipeline.ingest.get_latest_frame = fake_get_latest_frame  # type: ignore[method-assign]
        pipeline._run_loop()

        metrics = pipeline.get_metrics()
        assert metrics["processed_frames"] == 1
        assert metrics["algo_errors"] == 3

        hub.flush()
        biz_logs = hub.get_recent_biz_logs(limit=20, stream_id="cam_loop")
        codes = {entry.error_code for entry in biz_logs if entry.error_code}
        assert ErrorCode.ALGO_TIMEOUT.value in codes
        assert ErrorCode.ALGO_HTTP_ERROR.value in codes
        assert ErrorCode.ALGO_INVALID_RESPONSE.value in codes
        assert len(db.query_events(stream_id="cam_loop")) >= 1
    finally:
        hub.close()
        db.close()


def test_video_publisher_runtime_mock_popen() -> None:
    written_chunks: list[bytes] = []
    first_write = threading.Event()

    class FakeStdin(io.BytesIO):
        def write(self, b: Any) -> int:
            written_chunks.append(bytes(b))
            first_write.set()
            return super().write(b)

    fake_proc = MagicMock()
    fake_proc.stdin = FakeStdin()
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.returncode = 0

    with (
        patch("cv_stream_base.core.publish.video_publisher.resolve_ffmpeg_binary", return_value="ffmpeg"),
        patch("cv_stream_base.core.publish.video_publisher.subprocess.Popen", return_value=fake_proc),
    ):
        pub = (
            VideoPublisher("cam_pub", mediamtx_rtsp_base="rtsp://127.0.0.1:8554")
            .set_fps(20)
            .set_resolution(160, 120)
            .set_encoder("libx264")
            .start()
        )
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        assert pub.push(frame) is True
        assert first_write.wait(timeout=2.0)
        pub.stop(timeout=2.0)

        metrics = pub.get_metrics()
        assert metrics["pushed_frames"] >= 1
        assert metrics["running"] is False
        assert len(written_chunks) >= 1


def test_registry_concurrent_hot_reload_and_in_flight_refcount() -> None:
    closed_clients: list[str] = []
    created_clients: list[str] = []
    entered_infer = threading.Event()
    release_infer = threading.Event()

    class TrackedClient:
        def __init__(self, tag: str, block_once: bool = False) -> None:
            self.tag = tag
            self._block_once = block_once
            created_clients.append(tag)

        def process(self, packet: FramePacket) -> AlgoResult:
            if self._block_once:
                entered_infer.set()
                release_infer.wait(timeout=3.0)
            return AlgoResult(extra={"tag": self.tag})

        def close(self) -> None:
            closed_clients.append(self.tag)

    registry = InferenceServiceRegistry(
        driver_factories={"tracked": lambda params: TrackedClient(params["tag"], params.get("block", False))}
    )
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a", name="A", driver="tracked", params={"tag": "a_v1", "block": True}
            ),
            InferenceServiceConfig(service_id="svc_b", name="B", driver="tracked", params={"tag": "b_v1"}),
        ]
    )
    proxy_a = registry.get_proxy("svc_a")

    result_holder: list[str] = []

    def worker() -> None:
        res = proxy_a.process(_make_packet())
        result_holder.append(str(res.extra.get("tag")))

    t1 = threading.Thread(target=worker)
    t1.start()
    assert entered_infer.wait(timeout=2.0)

    # 仅修改 svc_a，svc_b 应被复用而不重建；且 a_v1 在途请求未结束前不可关闭
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a", name="A", driver="tracked", params={"tag": "a_v2", "block": False}
            ),
            InferenceServiceConfig(service_id="svc_b", name="B", driver="tracked", params={"tag": "b_v1"}),
        ]
    )
    assert "a_v1" not in closed_clients
    assert created_clients.count("b_v1") == 1

    release_infer.set()
    t1.join(timeout=2.0)
    assert result_holder == ["a_v1"]
    assert "a_v1" in closed_clients
    registry.close()
    assert "a_v2" in closed_clients
    assert "b_v1" in closed_clients


def test_pipeline_manager_rollback_and_create_atomicity(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "mgr.db")
    hub = LogHub(
        LoggingConfig(root_dir=str(tmp_path / "logs"), dev=DevLogConfig(console_enabled=False)),
        db=db,
    )
    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS,
        driver_specs=BUILTIN_INFERENCE_SPECS,
    )
    registry.configure([InferenceServiceConfig(service_id="svc_mock_json", name="Mock", driver="mock_json")])
    manager = PipelineManager(
        AppSettings(),
        hub,
        registry,
        db=db,
        inference_specs=BUILTIN_INFERENCE_SPECS,
    )

    try:
        cfg = StreamItemConfig(
            stream_id="cam_atomic",
            name="Atomic",
            rtsp_url="rtsp://127.0.0.1:8554/live/cam_atomic",
            enabled=True,
            publish_enabled=False,
        )
        # 模拟写库失败，验证新启动的僵尸管线会被停止并从 _pipelines 移除
        with (
            patch.object(db, "upsert_stream", side_effect=RuntimeError("db write failed")),
            pytest.raises(RuntimeError, match="db write failed"),
        ):
            manager.upsert_stream(cfg)
        assert manager.get_pipeline("cam_atomic") is None
        assert manager.get_stream_config("cam_atomic") is None

        # 正常创建禁用流后，重复 create_stream 应抛出 StreamAlreadyExistsError
        disabled_cfg = cfg.model_copy(update={"enabled": False})
        manager.create_stream(disabled_cfg)
        with pytest.raises(StreamAlreadyExistsError):
            manager.create_stream(disabled_cfg)
    finally:
        manager.stop_all()
        registry.close()
        hub.close()
        db.close()


def test_renderer_roi_and_single_pil_roundtrip() -> None:
    frame = np.zeros((120, 200, 3), dtype=np.uint8)
    packet = FramePacket(image=frame, stream_id="cam_r", frame_id=5, capture_ts=1.0)
    result = AlgoResult(
        detections=[Detection(bbox=(10, 40, 80, 100), label="person", display_label="人员", score=0.91, is_alert=True)],
        inference_ms=4.2,
    )
    renderer = FrameRenderer(show_hud=True)
    with patch(
        "cv_stream_base.core.pipeline.renderer.Image.fromarray", wraps=__import__("PIL.Image").Image.fromarray
    ) as mock_fromarray:
        out = renderer.render(packet, result, stream_name="1号工位")
        assert out.shape == frame.shape
        # BBoxLayer 与 HudLayer 各自按紧致 ROI 渲染中文以保证图层 Z-order，合计最多 2 次小 ROI 转换
        assert mock_fromarray.call_count <= 2


def test_security_ssrf_auth_export_health_and_metrics(tmp_path: Path) -> None:
    # 1) StreamItemConfig & HttpInferenceParams 边界与 SSRF 校验
    with pytest.raises(ValidationError):
        StreamItemConfig(stream_id="bad id!", name="x", rtsp_url="rtsp://127.0.0.1:8554/a")
    with pytest.raises(ValidationError):
        StreamItemConfig(stream_id="cam_1", name="x", rtsp_url="file:///etc/passwd")
    with pytest.raises(ValidationError):
        StreamItemConfig(stream_id="cam_1", name="x", rtsp_url="rtsp://127.0.0.1:8554/a", target_fps=0)
    with pytest.raises(ValidationError):
        StreamItemConfig(stream_id="cam_1", name="x", rtsp_url="rtsp://127.0.0.1:8554/a", publish_bitrate="invalid")
    with pytest.raises(ValidationError):
        HttpInferenceParams(endpoint="ftp://127.0.0.1/infer")

    # RtspStream 直接构造仍允许本地文件路径（供单元测试）
    local_stream = RtspStream("/tmp/sample.mp4", stream_id="local_test")
    assert local_stream.stream_id == "local_test"

    # 2) CORS allow_credentials 策略 + Token 鉴权 + 默认脱敏导出 + /api/health + /api/metrics
    settings = AppSettings(
        server=ServerConfig(cors_origins=["*"], api_token="top-secret-token"),
        storage=StorageConfig(db_path=str(tmp_path / "sec.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs"), dev=DevLogConfig(console_enabled=False)),
        streams=[],
    )
    app = create_app(settings, auto_start_streams=False)
    cors_mw = next(m for m in app.user_middleware if m.cls is CORSMiddleware)
    assert cors_mw.kwargs["allow_credentials"] is False

    with TestClient(app) as client:
        # 健康检查与 Prometheus 指标
        health = client.get("/api/health")
        assert health.status_code == 200
        h_json = health.json()
        assert h_json["status"] == "ok"
        assert h_json["db_ok"] is True
        assert h_json["log_writer_alive"] is True

        assert client.get("/api/metrics").status_code == 401
        metrics_res = client.get("/api/metrics", headers={"X-API-Key": "top-secret-token"})
        assert metrics_res.status_code == 200
        assert "cv_db_healthy 1" in metrics_res.text
        assert "cv_streams_configured" in metrics_res.text

        # 无 Token 访问受保护接口应返回 401
        payload = {
            "stream_id": "cam_sec",
            "name": "SecCam",
            "rtsp_url": "rtsp://admin:MyPass123@192.168.1.10:554/stream1",
            "enabled": False,
        }
        assert client.post("/api/streams", json=payload).status_code == 401
        assert client.get("/api/streams/export").status_code == 401

        # 带 X-API-Key 创建后，默认 export 必须脱敏密码
        created = client.post("/api/streams", json=payload, headers={"X-API-Key": "top-secret-token"})
        assert created.status_code == 200

        exported = client.get("/api/streams/export", headers={"Authorization": "Bearer top-secret-token"})
        assert exported.status_code == 200
        assert exported.json()["items"][0]["rtsp_url"] == "rtsp://admin:***@192.168.1.10:554/stream1"

        # /api/streams/probe 拒绝非 rtsp:// 协议
        probe_bad = client.post(
            "/api/streams/probe",
            headers={"X-API-Key": "top-secret-token"},
            json={"rtsp_url": "http://169.254.169.254/latest/meta-data/"},
        )
        assert probe_bad.status_code == 422
