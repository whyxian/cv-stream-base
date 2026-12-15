from __future__ import annotations

import warnings
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest
from conftest import DummyInferenceClient, FakePipelineManager, make_frame_packet, make_service_cfg
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.api import routes_logs
from cv_stream_base.config import (
    AiLogConfig,
    BizLogConfig,
    DevLogConfig,
    ServerConfig,
    StreamItemConfig,
    validate_http_url,
    validate_rtsp_url,
)
from cv_stream_base.core.i18n import t
from cv_stream_base.inference.http_client import HttpInferenceClient
from cv_stream_base.inference.registry import InferenceServiceRegistry, _is_sensitive_header, _restore_masked_headers


def test_i18n_blocks_format_injection_and_width_dos() -> None:
    malicious_key = "{x.__class__.__init__.__globals__} {y:100000000}"
    assert t(malicious_key, x="ok", y=1) == malicious_key
    assert t("missing.{a}", a="injected") == "missing.{a}"

    rendered = t("log.biz.rtsp_reconnecting", locale="en-US", name="Cam01")
    assert "Cam01" in rendered and "{attempt}" in rendered


def test_registry_acquire_runtime_releases_locks_before_yield_and_deprecations() -> None:
    registry = InferenceServiceRegistry(driver_factories={"dummy": DummyInferenceClient})
    registry.configure([make_service_cfg("svc1", name="S1", driver="dummy")])

    with registry.acquire_runtime("missing") as (client, _):
        assert client is None and registry._lock.acquire(blocking=False)
        registry._lock.release()

    with registry.acquire_runtime("svc1") as (client, _):
        assert client is not None and registry._lock.acquire(blocking=False)
        registry._lock.release()
        entry = registry._services["svc1"]
        assert entry.lock.acquire(blocking=False)
        entry.lock.release()

    entry = registry._services["svc1"]
    entry.retired = True
    with registry.acquire_runtime("svc1") as (client, _):
        assert client is None and registry._lock.acquire(blocking=False)
        registry._lock.release()
        assert entry.lock.acquire(blocking=False)
        entry.lock.release()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        # noinspection PyDeprecation
        registry.get_client("svc1")
        # noinspection PyDeprecation
        registry.get_runtime("svc1")
        assert sum(1 for w in caught if issubclass(w.category, DeprecationWarning)) == 2


def test_registry_sensitive_headers_case_insensitive_restore_and_partial_failure() -> None:
    for header in (
        "Cookie",
        "Proxy-Authorization",
        "X-Password",
        "Passwd",
        "X-Auth-User",
        "Session-Id",
        "Authorization",
        "X-API-Key",
    ):
        assert _is_sensitive_header(header), f"Expected sensitive header: {header}"

    registry = InferenceServiceRegistry(driver_factories={"dummy": DummyInferenceClient})
    registry.configure(
        [
            make_service_cfg(
                "svc_a",
                name="OriginalA",
                driver="dummy",
                params={"headers": {"Authorization": "Bearer real-secret", "Cookie": "sid=abc"}},
            ),
            make_service_cfg("svc_b", name="OriginalB", driver="dummy"),
        ]
    )

    restored = _restore_masked_headers(
        make_service_cfg(
            "svc_a", name="UpdatedA", driver="dummy", params={"headers": {"authorization": "***", "cookie": "***"}}
        ),
        registry._services["svc_a"],
    )
    assert restored.params["headers"] == {"authorization": "Bearer real-secret", "cookie": "sid=abc"}

    previewed = registry.preview_configure(
        [make_service_cfg("svc_a", name="PreviewA", driver="dummy", params={"headers": {"authorization": "***"}})]
    )
    assert previewed[0].params["headers"]["authorization"] == "Bearer real-secret"
    assert registry.get_service("svc_a") is not None and registry.get_service("svc_a").name == "OriginalA"  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="driver init boom"):
        registry.configure(
            [
                make_service_cfg(
                    "svc_a",
                    name="MutatedA",
                    driver="dummy",
                    params={"headers": {"Authorization": "***", "Cookie": "***"}},
                ),
                make_service_cfg("svc_b", name="BrokenB", driver="dummy", params={"fail": True}),
            ]
        )
    svc_a = registry.get_service("svc_a")
    assert svc_a is not None and svc_a.name == "OriginalA"


def test_auth_non_ascii_token_query_param_restriction_and_meta_protection(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(api_token="top-secret")
    assert client.get("/api/streams/meta").status_code == 401
    assert client.get("/api/streams/meta", headers={"X-API-Key": "top-secret"}).status_code == 200
    assert client.get("/api/streams?token=top-secret").status_code == 401
    assert client.get("/api/logs/biz/recent?token=top-secret").status_code == 401
    assert client.get("/api/logs/biz/stream?token=中文密钥&replay=0").status_code == 401
    with client.stream("GET", "/api/logs/biz/stream?token=top-secret&replay=0") as sse:
        assert sse.status_code == 200
        next(sse.iter_lines())

    client_na = make_client(subdir="na", api_token="中文密钥")
    assert client_na.get("/api/streams", headers={"X-API-Key": "wrong"}).status_code == 401


def test_export_unmasked_audit_and_voice_stripping_on_history_endpoints(make_client: Callable[..., TestClient]) -> None:
    client = make_client(api_token="tok")
    app: Any = client.app
    headers = {"X-API-Key": "tok"}

    assert client.get("/api/streams/export?sanitize_password=false", headers=headers).status_code == 200
    app.state.log_hub.get_logger("rules", stream_id="cam_01").biz_warning(
        "Alert with voice", voice={"text": "hello", "priority": "high"}, deduplicate=False
    )
    app.state.log_hub.flush()

    recent = client.get("/api/logs/biz/recent", headers=headers).json()["data"]["items"]
    assert any("unmasked RTSP credentials" in item["message"] for item in recent)
    assert all(item.get("voice") is None for item in recent)

    dates = client.get("/api/logs/biz/dates", headers=headers).json()["data"]["dates"]
    assert dates
    for path in (f"/api/logs/biz/history?date={dates[0]}", "/api/logs/biz/search"):
        items = client.get(path, headers=headers).json()["data"]["items"]
        assert items and all(item.get("voice") is None for item in items)


def test_put_services_db_failure_rolls_back_registry_and_never_writes_mask(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client()
    app: Any = client.app
    db, registry = app.state.db, app.state.service_registry

    def _svc_payload(name: str, auth_header: dict[str, str]) -> dict[str, Any]:
        return {
            "items": [
                {
                    "service_id": "svc_http",
                    "name": name,
                    "driver": "http_json",
                    "enabled": True,
                    "params": {"endpoint": "http://127.0.0.1:9000/infer", "headers": auth_header},
                }
            ]
        }

    assert (
        client.put(
            "/api/streams/services", json=_svc_payload("HTTP1", {"Authorization": "Bearer real-token"})
        ).status_code
        == 200
    )

    orig_replace = db.replace_inference_services
    db.replace_inference_services = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("sqlite disk full"))
    try:
        with pytest.raises(RuntimeError, match="sqlite disk full"):
            client.put("/api/streams/services", json=_svc_payload("HTTP2", {"authorization": "***"}))
    finally:
        db.replace_inference_services = orig_replace

    svc = registry.get_service("svc_http")
    assert svc is not None and svc.name == "HTTP1"
    assert svc.params["headers"]["Authorization"] == "Bearer real-token"
    assert {s.service_id: s for s in db.list_inference_services()}["svc_http"].name == "HTTP1"


def test_metrics_prometheus_groups_by_metric_family(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    app: Any = client.app
    orig_mgr = app.state.pipeline_manager
    app.state.pipeline_manager = FakePipelineManager(
        [
            {"stream_id": "cam_1", "running": True, "processed_frames": 10, "avg_algo_ms": 2.0},
            {"stream_id": "cam_2", "running": False, "processed_frames": 20, "avg_algo_ms": 4.0},
        ]
    )
    try:
        lines = client.get("/api/metrics").text.strip().splitlines()
    finally:
        app.state.pipeline_manager = orig_mgr

    idx_proc_type = lines.index("# TYPE cv_stream_processed_frames_total counter")
    idx_err_help = lines.index("# HELP cv_stream_algo_errors_total Algorithm inference errors per stream.")
    assert lines[idx_proc_type + 1 : idx_err_help] == [
        'cv_stream_processed_frames_total{stream_id="cam_1"} 10',
        'cv_stream_processed_frames_total{stream_id="cam_2"} 20',
    ]


def test_sse_subscriber_cleanup_on_close(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    before = routes_logs._active_sse_subscribers
    with client.stream("GET", "/api/logs/biz/stream?replay=0") as resp:
        assert resp.status_code == 200
        next(resp.iter_lines())
    assert routes_logs._active_sse_subscribers == before


def test_config_ssrf_non_canonical_ips_and_bounds() -> None:
    for bad_url in (
        "http://2852039166/latest/meta-data/",
        "http://0xa9fea9fe/latest/meta-data/",
        "http://0251.0376.0251.0376/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[2002:a9fe:a9fe::]/latest/meta-data/",
    ):
        with pytest.raises(ValueError):
            validate_http_url(bad_url)

    with pytest.raises(ValueError):
        validate_rtsp_url("rtsp://2852039166:554/stream")

    assert validate_http_url("http://192.168.1.50:9000/infer") == "http://192.168.1.50:9000/infer"
    assert validate_rtsp_url("rtsp://camera.local:554/live") == "rtsp://camera.local:554/live"
    StreamItemConfig(stream_id="cam_ok", name="OK", rtsp_url="rtsp://127.0.0.1:8554/live")

    for cls, kw in (
        (BizLogConfig, {"memory_buffer_size": 0}),
        (BizLogConfig, {"retention_days": 0}),
        (DevLogConfig, {"retention_days": 0}),
        (AiLogConfig, {"breadcrumb_limit": 0}),
        (AiLogConfig, {"retention_days": 0}),
        (ServerConfig, {"port": 0}),
        (ServerConfig, {"port": 65536}),
    ):
        with pytest.raises(ValidationError):
            cls(**kw)  # type: ignore[arg-type]


def test_http_client_cb_no_overflow_and_skips_jpeg_when_open() -> None:
    client = HttpInferenceClient(
        {
            "endpoint": "http://127.0.0.1:9000/infer",
            "circuit_breaker_threshold": 2,
            "circuit_breaker_cooldown_sec": 1.0,
            "circuit_breaker_max_cooldown_sec": 30.0,
        }
    )
    try:
        for _ in range(2000):
            client._record_failure()
        assert client._cb_open_until > 0

        packet = make_frame_packet("cam_1", width=16, height=16)
        with patch("cv_stream_base.inference.http_client.cv2.imencode") as mock_imencode:
            with pytest.raises(RuntimeError, match="circuit breaker open"):
                client.process(packet)
            mock_imencode.assert_not_called()
    finally:
        client.close()
