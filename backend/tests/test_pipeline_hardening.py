from __future__ import annotations

import io
import json
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

import cv2
import httpx
import numpy as np
import pytest
from conftest import make_frame_packet, make_service_cfg, make_stream_cfg
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.config import AppSettings, MediaMtxConfig, StreamItemConfig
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


def _mock_http_client(handler: Callable[[httpx.Request], httpx.Response], **params: Any) -> HttpInferenceClient:
    mode = params.pop("response_mode", "json")
    client = HttpInferenceClient({"endpoint": "http://mock.local/infer", **params}, response_mode=mode)
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


def test_http_inference_client_modes_validation_and_circuit_breaker() -> None:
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

    client = _mock_http_client(
        json_handler,
        headers={"X-Model-Key": "secret-123"},
        circuit_breaker_threshold=2,
        circuit_breaker_cooldown_sec=5.0,
    )
    res = client.process(make_frame_packet(width=160, height=120))
    assert captured_headers.get("x-model-key") == "secret-123"
    assert len(res.detections) == 1 and res.detections[0].bbox == (10, 20, 50, 60)
    assert res.alerts[0].level == "WARNING"
    client.close()

    ok, jpg = cv2.imencode(".jpg", np.full((64, 64, 3), 128, dtype=np.uint8))
    assert ok
    img_client = _mock_http_client(lambda _r: httpx.Response(200, content=jpg.tobytes()), response_mode="image")
    img_res = img_client.process(make_frame_packet(width=160, height=120))
    assert img_res.rendered_image is not None and img_res.rendered_image.shape == (64, 64, 3)
    img_client.close()

    bad_cases: list[tuple[httpx.Response, str]] = [
        (httpx.Response(200, json={"detections": [{"bbox": [1, 2, 3]}]}), "4-element"),
        (httpx.Response(200, json={"alerts": [{"message": "x", "level": "CRITICAL"}]}), "Invalid alert level"),
        (httpx.Response(200, headers={"content-length": str(11 * 1024 * 1024)}, content=b"{}"), "10MB"),
    ]
    for resp, pattern in bad_cases:
        bad_c = _mock_http_client(lambda _r, r=resp: r)
        with pytest.raises(ValueError, match=pattern):
            bad_c.process(make_frame_packet(width=160, height=120))
        bad_c.close()

    cb_client = _mock_http_client(
        lambda _r: httpx.Response(500, text="err"), circuit_breaker_threshold=2, circuit_breaker_cooldown_sec=30.0
    )
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError):
            cb_client.process(make_frame_packet(width=160, height=120))
    with pytest.raises(RuntimeError, match="circuit breaker open"):
        cb_client.process(make_frame_packet(width=160, height=120))
    cb_client.close()


def test_stream_pipeline_run_loop_and_error_classification(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db("pipe.db")
    hub = make_hub(db=db)
    cfg = make_stream_cfg("cam_loop", name="LoopCam", rtsp_url="rtsp://127.0.0.1:8554/live/cam_loop")
    packets = [make_frame_packet("cam_loop", i, width=160, height=120) for i in range(1, 5)]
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
    assert metrics["processed_frames"] == 1 and metrics["algo_errors"] == 3

    hub.flush()
    codes = {e.error_code for e in hub.get_recent_biz_logs(limit=20, stream_id="cam_loop") if e.error_code}
    assert {
        ErrorCode.ALGO_TIMEOUT.value,
        ErrorCode.ALGO_HTTP_ERROR.value,
        ErrorCode.ALGO_INVALID_RESPONSE.value,
    }.issubset(codes)
    assert len(db.query_events(stream_id="cam_loop")) >= 1


def test_video_publisher_runtime_mock_popen() -> None:
    written_chunks: list[bytes] = []
    first_write = threading.Event()

    class FakeStdin(io.BytesIO):
        def write(self, b: Any) -> int:
            written_chunks.append(bytes(b))
            first_write.set()
            return super().write(b)

    fake_proc = MagicMock(stdin=FakeStdin(), stderr=io.BytesIO(b""), returncode=0)
    fake_proc.poll.return_value = None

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
        assert pub.push(np.zeros((120, 160, 3), dtype=np.uint8)) is True
        assert first_write.wait(timeout=2.0)
        pub.stop(timeout=2.0)

        metrics = pub.get_metrics()
        assert metrics["pushed_frames"] >= 1 and metrics["running"] is False and len(written_chunks) >= 1


def test_registry_concurrent_hot_reload_and_in_flight_refcount() -> None:
    closed_clients: list[str] = []
    created_clients: list[str] = []
    entered_infer, release_infer = threading.Event(), threading.Event()

    class TrackedClient:
        def __init__(self, tag: str, block_once: bool = False) -> None:
            self.tag, self._block_once = tag, block_once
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
            make_service_cfg("svc_a", name="A", driver="tracked", params={"tag": "a_v1", "block": True}),
            make_service_cfg("svc_b", name="B", driver="tracked", params={"tag": "b_v1"}),
        ]
    )
    proxy_a = registry.get_proxy("svc_a")
    result_holder: list[str] = []
    t1 = threading.Thread(
        target=lambda: result_holder.append(str(proxy_a.process(make_frame_packet()).extra.get("tag")))
    )
    t1.start()
    assert entered_infer.wait(timeout=2.0)

    registry.configure(
        [
            make_service_cfg("svc_a", name="A", driver="tracked", params={"tag": "a_v2", "block": False}),
            make_service_cfg("svc_b", name="B", driver="tracked", params={"tag": "b_v1"}),
        ]
    )
    assert "a_v1" not in closed_clients and created_clients.count("b_v1") == 1

    release_infer.set()
    t1.join(timeout=2.0)
    assert result_holder == ["a_v1"] and "a_v1" in closed_clients
    registry.close()
    assert "a_v2" in closed_clients and "b_v1" in closed_clients


def test_pipeline_manager_rollback_and_create_atomicity(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db("mgr.db")
    hub = make_hub(db=db)
    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS, driver_specs=BUILTIN_INFERENCE_SPECS
    )
    registry.configure([make_service_cfg("svc_mock_json", name="Mock")])
    manager = PipelineManager(AppSettings(), hub, registry, db=db, inference_specs=BUILTIN_INFERENCE_SPECS)

    try:
        cfg = make_stream_cfg("cam_atomic", name="Atomic", rtsp_url="rtsp://127.0.0.1:8554/live/cam_atomic")
        with (
            patch.object(db, "upsert_stream", side_effect=RuntimeError("db write failed")),
            pytest.raises(RuntimeError, match="db write failed"),
        ):
            manager.upsert_stream(cfg)
        assert manager.get_pipeline("cam_atomic") is None and manager.get_stream_config("cam_atomic") is None

        disabled_cfg = cfg.model_copy(update={"enabled": False})
        manager.create_stream(disabled_cfg)
        with pytest.raises(StreamAlreadyExistsError):
            manager.create_stream(disabled_cfg)
    finally:
        manager.stop_all()
        registry.close()


def test_renderer_roi_and_single_pil_roundtrip() -> None:
    packet = make_frame_packet("cam_r", frame_id=5, width=200, height=120)
    result = AlgoResult(
        detections=[Detection(bbox=(10, 40, 80, 100), label="person", display_label="人员", score=0.91, is_alert=True)],
        inference_ms=4.2,
    )
    with patch(
        "cv_stream_base.core.pipeline.renderer.Image.fromarray", wraps=__import__("PIL.Image").Image.fromarray
    ) as mock_fromarray:
        out = FrameRenderer(show_hud=True).render(packet, result, stream_name="1号工位")
        assert out.shape == packet.image.shape
        assert mock_fromarray.call_count <= 2


def test_security_ssrf_auth_export_health_and_metrics(make_client: Callable[..., TestClient]) -> None:
    for kw in (
        {"stream_id": "bad id!", "name": "x", "rtsp_url": "rtsp://127.0.0.1:8554/a"},
        {"stream_id": "cam_1", "name": "x", "rtsp_url": "file:///etc/passwd"},
        {"stream_id": "cam_1", "name": "x", "rtsp_url": "rtsp://127.0.0.1:8554/a", "target_fps": 0},
        {"stream_id": "cam_1", "name": "x", "rtsp_url": "rtsp://127.0.0.1:8554/a", "publish_bitrate": "invalid"},
    ):
        with pytest.raises(ValidationError):
            StreamItemConfig(**kw)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HttpInferenceParams(endpoint="ftp://127.0.0.1/infer")

    assert RtspStream("/tmp/sample.mp4", stream_id="local_test").stream_id == "local_test"

    client = make_client(api_token="top-secret-token")
    app: Any = client.app
    cors_mw = next(m for m in app.user_middleware if m.cls is CORSMiddleware)
    assert cors_mw.kwargs["allow_credentials"] is False

    health = client.get("/api/health")
    assert health.status_code == 200
    h_body = health.json()
    assert h_body["code"] == "OK"
    h_json = h_body["data"]
    assert h_json["status"] == "ok" and h_json["db_ok"] is True and h_json["log_writer_alive"] is True

    assert client.get("/api/metrics").status_code == 401
    metrics_res = client.get("/api/metrics", headers={"X-API-Key": "top-secret-token"})
    assert metrics_res.status_code == 200
    assert "cv_db_healthy 1" in metrics_res.text and "cv_streams_configured" in metrics_res.text

    payload = {
        "stream_id": "cam_sec",
        "name": "SecCam",
        "rtsp_url": "rtsp://admin:MyPass123@192.168.1.10:554/stream1",
        "enabled": False,
    }
    assert client.post("/api/streams", json=payload).status_code == 401
    assert client.get("/api/streams/export").status_code == 401

    assert client.post("/api/streams", json=payload, headers={"X-API-Key": "top-secret-token"}).status_code == 200
    exported = client.get("/api/streams/export", headers={"Authorization": "Bearer top-secret-token"})
    assert exported.status_code == 200
    assert exported.json()["data"]["items"][0]["rtsp_url"] == "rtsp://admin:***@192.168.1.10:554/stream1"

    probe_bad = client.post(
        "/api/streams/probe",
        headers={"X-API-Key": "top-secret-token"},
        json={"rtsp_url": "http://169.254.169.254/latest/meta-data/"},
    )
    assert probe_bad.status_code == 422
