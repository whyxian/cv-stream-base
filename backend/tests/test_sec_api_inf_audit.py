from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
import pytest
from conftest import (
    DummyInferenceClient,
    FakePipelineManager,
    FakeStreamResponse,
    make_frame_packet,
    make_service_cfg,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.api import routes_logs, routes_streams
from cv_stream_base.config import (
    InferenceServiceConfig,
    MultiStreamRuleConfig,
    ReconnectConfig,
    RuleBindingConfig,
    StreamItemConfig,
    load_settings,
    validate_rtsp_url,
)
from cv_stream_base.inference import HttpInferenceClient, HttpInferenceParams, InferenceServiceRegistry
from cv_stream_base.inference.registry import _ManagedService, _retire_service


def test_load_settings_applies_env_overrides_without_yaml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    orig_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if self.name == "settings.yaml" else orig_exists(self))
    monkeypatch.delenv("CV_API_TOKEN", raising=False)
    envs = {
        "CV_SERVER_API_TOKEN": "alias-token-123",
        "CV_MEDIAMTX_RTSP_PUBLISH_BASE": "rtsp://mediamtx:8554",
        "CV_MEDIAMTX_WEBRTC_PUBLIC_BASE": "http://edge:8889",
        "CV_MEDIAMTX_HLS_PUBLIC_BASE": "http://edge:8888",
        "CV_MEDIAMTX_RTSP_PUBLIC_BASE": "rtsp://edge:8554",
        "CV_STORAGE_DB_PATH": str(tmp_path / "override.db"),
        "CV_LOG_ROOT_DIR": str(tmp_path / "override_logs"),
        "CV_LOCALE": "en-US",
    }
    for k, v in envs.items():
        monkeypatch.setenv(k, v)

    settings = load_settings()
    assert settings.server.api_token == "alias-token-123"
    assert settings.mediamtx.rtsp_publish_base == "rtsp://mediamtx:8554"
    assert settings.mediamtx.webrtc_public_base == "http://edge:8889"
    assert settings.mediamtx.hls_public_base == "http://edge:8888"
    assert settings.mediamtx.rtsp_public_base == "rtsp://edge:8554"
    assert settings.storage.db_path == str(tmp_path / "override.db")
    assert settings.logging.root_dir == str(tmp_path / "override_logs")
    assert settings.locale == "en-US"

    monkeypatch.setenv("CV_API_TOKEN", "primary-token-456")
    assert load_settings().server.api_token == "primary-token-456"


def test_config_pydantic_bounds_and_ssrf_blocking() -> None:
    for cls, kw in (
        (ReconnectConfig, {"base_delay_sec": 0}),
        (ReconnectConfig, {"base_delay_sec": 10.0, "max_delay_sec": 5.0}),
        (ReconnectConfig, {"backoff_factor": 0.5}),
        (InferenceServiceConfig, {"service_id": "bad id!", "name": "x", "driver": "mock_json"}),
        (InferenceServiceConfig, {"service_id": "a" * 65, "name": "x", "driver": "mock_json"}),
        (MultiStreamRuleConfig, {"rule_id": "bad/rule", "name": "x", "rule": "r", "stream_ids": ["cam_01"]}),
        (
            MultiStreamRuleConfig,
            {"rule_id": "rule_1", "name": "x", "rule": "r", "stream_ids": [f"c{i}" for i in range(65)]},
        ),
        (
            StreamItemConfig,
            {
                "stream_id": "cam_01",
                "name": "Cam",
                "rtsp_url": "rtsp://192.168.1.10:554/stream1",
                "rules": [RuleBindingConfig(rule="r") for _ in range(33)],
            },
        ),
        (HttpInferenceParams, {"endpoint": "http://169.254.169.254/latest/meta-data/"}),
        (HttpInferenceParams, {"endpoint": "http://[fe80::1]:9000/infer"}),
    ):
        with pytest.raises(ValidationError):
            cls(**kw)  # type: ignore[arg-type]

    for bad_rtsp in (
        "rtsp://169.254.169.254/latest/meta-data/",
        "rtsps://[fe80::1]:554/stream",
        "rtsp://[::ffff:169.254.169.254]:554/stream",
    ):
        with pytest.raises(ValueError):
            validate_rtsp_url(bad_rtsp)

    for good_rtsp in (
        "rtsp://127.0.0.1:8554/cam1",
        "rtsp://192.168.1.10:554/stream1",
        "rtsp://10.0.0.5:554/stream1",
        "rtsp://172.17.0.2:554/stream1",
    ):
        assert validate_rtsp_url(good_rtsp) == good_rtsp

    ok_http = HttpInferenceParams(
        endpoint="http://192.168.1.50:9000/infer",
        circuit_breaker_threshold=3,
        circuit_breaker_cooldown_sec=2.0,
        circuit_breaker_max_cooldown_sec=20.0,
    )
    assert ok_http.circuit_breaker_threshold == 3 and ok_http.circuit_breaker_cooldown_sec == 2.0
    assert ok_http.circuit_breaker_max_cooldown_sec == 20.0


def test_api_auth_protection_and_verify_endpoint(make_client: Callable[..., TestClient]) -> None:
    client = make_client(api_token="secret-tok")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/verify").status_code == 401
    verify_ok = client.get("/api/auth/verify", headers={"X-API-Key": "secret-tok"})
    assert verify_ok.status_code == 200 and verify_ok.json() == {"code": "OK", "message": "ok", "data": {"ok": True}}

    protected = (
        "/api/metrics",
        "/api/streams",
        "/api/streams/cam_missing",
        "/api/streams/services",
        "/api/streams/rules/states",
        "/api/streams/rules/multi",
        "/api/logs/biz/recent",
        "/api/logs/biz/dates",
        "/api/logs/biz/history?date=2026-01-01",
        "/api/logs/biz/events",
        "/api/logs/biz/search",
        "/api/logs/biz/download?date=2026-01-01",
        "/api/logs/biz/stream",
    )
    for path in protected:
        assert client.get(path).status_code == 401, f"Expected 401 for {path}"

    headers = {"Authorization": "Bearer secret-tok"}
    for path in (
        "/api/metrics",
        "/api/streams",
        "/api/streams/services",
        "/api/streams/rules/states",
        "/api/streams/rules/multi",
        "/api/logs/biz/recent",
    ):
        assert client.get(path, headers=headers).status_code == 200


def test_put_stream_revalidates_path_stream_id_and_metrics_escapes_newline(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client()
    app: Any = client.app
    bad = client.put(
        "/api/streams/bad%20id!",
        json={"stream_id": "valid_id", "name": "Cam", "rtsp_url": "rtsp://127.0.0.1:8554/cam1", "enabled": False},
    )
    assert bad.status_code == 422

    orig_mgr = app.state.pipeline_manager
    app.state.pipeline_manager = FakePipelineManager(
        [{"stream_id": 'cam\\1"\ninject', "running": False, "processed_frames": 7, "avg_algo_ms": 1.5}]
    )
    try:
        assert r'stream_id="cam\\1\"\ninject"' in client.get("/api/metrics").text
    finally:
        app.state.pipeline_manager = orig_mgr


def test_put_services_and_rules_atomic_db_rollback(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    app: Any = client.app
    db = app.state.db
    before_services = db.list_inference_services()
    assert len(before_services) >= 1

    orig_configure = app.state.service_registry.configure
    app.state.service_registry.configure = lambda *a, **kw: (_ for _ in ()).throw(
        ValueError("simulated registry failure")
    )
    try:
        res = client.put(
            "/api/streams/services",
            json={
                "items": [
                    {"service_id": "svc_new", "name": "New", "driver": "mock_json", "enabled": True, "params": {}}
                ]
            },
        )
        assert res.status_code == 400 and db.list_inference_services() == before_services
    finally:
        app.state.service_registry.configure = orig_configure

    valid_rule = {
        "rule_id": "rule_initial",
        "name": "Initial",
        "rule": "multi_cam_co_alert",
        "stream_ids": ["cam_01", "cam_02"],
        "enabled": True,
        "params": {},
    }
    assert client.put("/api/streams/rules/multi", json={"items": [valid_rule]}).status_code == 200
    before_rules = db.list_multi_rules()

    orig_coord_cfg = app.state.rule_coordinator.configure
    app.state.rule_coordinator.configure = lambda *a, **kw: (_ for _ in ()).throw(
        ValueError("simulated coordinator failure")
    )
    try:
        res2 = client.put(
            "/api/streams/rules/multi",
            json={"items": [{**valid_rule, "rule_id": "rule_new", "name": "New"}]},
        )
        assert res2.status_code == 400 and db.list_multi_rules() == before_rules
    finally:
        app.state.rule_coordinator.configure = orig_coord_cfg


def test_probe_stream_id_forwarding_and_concurrency_cap(
    monkeypatch: pytest.MonkeyPatch, make_client: Callable[..., TestClient]
) -> None:
    client = make_client()
    app: Any = client.app
    captured: dict[str, Any] = {}

    def _fake_probe(
        rtsp_url: str,
        *,
        transport: str = "tcp",
        timeout_sec: float = 3.0,
        locale: str | None = None,
        stream_id: str | None = None,
    ) -> dict[str, Any]:
        captured["stream_id"] = stream_id
        return {"ok": True, "rtsp_url": rtsp_url}

    monkeypatch.setattr(app.state.pipeline_manager, "probe_rtsp", _fake_probe)
    res = client.post("/api/streams/probe", json={"rtsp_url": "rtsp://127.0.0.1:8554/cam1", "stream_id": "cam_01"})
    assert res.status_code == 200 and captured["stream_id"] == "cam_01"

    monkeypatch.setattr(routes_streams, "_probe_semaphore", threading.BoundedSemaphore(1))
    assert routes_streams._probe_semaphore.acquire(blocking=False)
    try:
        assert client.post("/api/streams/probe", json={"rtsp_url": "rtsp://127.0.0.1:8554/cam1"}).status_code == 429
    finally:
        routes_streams._probe_semaphore.release()


def test_logs_routes_date_validation_and_sse_cap(
    monkeypatch: pytest.MonkeyPatch, make_client: Callable[..., TestClient]
) -> None:
    client = make_client()
    assert client.get("/api/logs/biz/download?date=bad-date").status_code == 400
    assert client.get("/api/logs/biz/download?date=2026-99-99").status_code == 400
    assert client.get("/api/logs/biz/download?date=2026-01-01").status_code == 404
    assert client.get("/api/logs/biz/search?start_date=bad").status_code == 422
    assert client.get("/api/logs/biz/search?end_date=2026/01/01").status_code == 422

    monkeypatch.setattr(routes_logs, "_active_sse_subscribers", routes_logs._MAX_SSE_SUBSCRIBERS)
    assert client.get("/api/logs/biz/stream").status_code == 503


def test_registry_header_masking_preservation_cleanup_and_idempotent_retire() -> None:
    created_clients: list[DummyInferenceClient] = []

    def _tracked_factory(params: dict[str, Any]) -> DummyInferenceClient:
        c = DummyInferenceClient(params)
        created_clients.append(c)
        return c

    registry = InferenceServiceRegistry(driver_factories={"dummy": _tracked_factory})
    cfg = make_service_cfg(
        "svc_1",
        name="Svc1",
        driver="dummy",
        params={
            "headers": {
                "Authorization": "Bearer super-secret",
                "X-API-Key": "key-123",
                "X-Auth-Token": "tok-456",
                "X-Service-Secret": "sec-789",
                "X-Custom-Header": "plain-value",
            }
        },
    )
    registry.configure([cfg])
    headers = registry.list_services()[0]["params"]["headers"]
    for k in ("Authorization", "X-API-Key", "X-Auth-Token", "X-Service-Secret"):
        assert headers[k] == "***"
    assert headers["X-Custom-Header"] == "plain-value"

    resolved = registry.configure([cfg.model_copy(update={"params": {"headers": headers}})])
    assert resolved[0].params["headers"]["Authorization"] == "Bearer super-secret" and len(created_clients) == 1

    entry = _ManagedService(config=cfg, output_mode="json", client=created_clients[0], display_map={})
    _retire_service(entry)
    _retire_service(entry)
    assert created_clients[0].close_calls == 1

    reg2 = InferenceServiceRegistry(driver_factories={"flaky": _tracked_factory})
    with pytest.raises(RuntimeError, match="boom"):
        reg2.configure(
            [
                make_service_cfg("ok_svc", name="OK", driver="flaky", params={"fail": False}),
                make_service_cfg("bad_svc", name="Bad", driver="flaky", params={"fail": True}),
            ]
        )
    assert created_clients[-1].close_calls == 1
    reg2.close()
    registry.close()


def test_http_client_streaming_limit_trust_env_malformed_json_and_half_open_cb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pkt = make_frame_packet(width=32, height=32)

    def _stream_client(stream_fn: Any, **kw: Any) -> HttpInferenceClient:
        c = HttpInferenceClient({"endpoint": "http://127.0.0.1:9999/infer", **kw})
        monkeypatch.setattr(c._client, "stream", stream_fn)
        return c

    c0 = HttpInferenceClient({"endpoint": "http://127.0.0.1:9999/infer"})
    try:
        assert c0._client.trust_env is False
    finally:
        c0.close()

    c_oom = _stream_client(
        lambda *a, **kw: FakeStreamResponse([b"x" * (6 * 1024 * 1024), b"y" * (5 * 1024 * 1024)]),
        circuit_breaker_threshold=5,
    )
    with pytest.raises(ValueError, match="10MB"):
        c_oom.process(pkt)
    c_oom.close()

    for bad_body in (
        b'{"detections": "not-a-list"}',
        b'{"detections": ["not-a-dict"]}',
        b'{"detections": [{"label": "person"}]}',
        b'{"alerts": ["not-a-dict"]}',
    ):
        c_bad = _stream_client(lambda *a, _b=bad_body, **kw: FakeStreamResponse([_b]))
        with pytest.raises(ValueError):
            c_bad.process(pkt)
        c_bad.close()

    probe_entered, release_probe = threading.Event(), threading.Event()

    def _on_enter() -> None:
        probe_entered.set()
        release_probe.wait(timeout=2.0)

    c_cb = _stream_client(
        lambda *a, **kw: FakeStreamResponse(
            [b'{"detections": [], "alerts": []}'],
            on_enter=_on_enter,
        ),
        circuit_breaker_threshold=1,
        circuit_breaker_cooldown_sec=0.5,
    )
    c_cb._record_failure()
    c_cb._cb_open_until = time.monotonic() - 0.1

    probe_results: list[Any] = []
    t = threading.Thread(target=lambda: probe_results.append(c_cb.process(pkt)))
    t.start()
    assert probe_entered.wait(timeout=2.0)

    with pytest.raises(RuntimeError, match="half-open probe in progress"):
        c_cb.process(pkt)

    release_probe.set()
    t.join(timeout=2.0)
    assert len(probe_results) == 1 and c_cb._consecutive_failures == 0
    c_cb.close()
    assert isinstance(cv2.imencode(".jpg", pkt.image)[1], np.ndarray) and httpx.Client is not None
