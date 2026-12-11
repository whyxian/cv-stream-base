from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.api import routes_logs
from cv_stream_base.config import (
    AiLogConfig,
    AppSettings,
    BizLogConfig,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    ServerConfig,
    StorageConfig,
    StreamItemConfig,
    validate_http_url,
    validate_rtsp_url,
)
from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.inference.http_client import HttpInferenceClient
from cv_stream_base.inference.registry import (
    InferenceServiceRegistry,
    _is_sensitive_header,
    _restore_masked_headers,
)
from cv_stream_base.main import create_app


def _make_settings(tmp_path: Path, *, api_token: str = "") -> AppSettings:
    return AppSettings(
        server=ServerConfig(api_token=api_token),
        storage=StorageConfig(db_path=str(tmp_path / "test.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
    )


def test_i18n_blocks_format_injection_and_width_dos() -> None:
    malicious_key = "{x.__class__.__init__.__globals__} {y:100000000}"
    assert t(malicious_key, x="ok", y=1) == malicious_key
    assert t("missing.{a}", a="injected") == "missing.{a}"

    # 受信任词条仍正常替换并保留缺失占位符
    rendered = t("log.biz.rtsp_reconnecting", locale="en-US", name="Cam01")
    assert "Cam01" in rendered
    assert "{attempt}" in rendered


def test_registry_acquire_runtime_releases_locks_before_yield_and_deprecations() -> None:
    class DummyClient:
        def process(self, packet: FramePacket) -> AlgoResult:
            return AlgoResult()

        def close(self) -> None:
            return None

    registry = InferenceServiceRegistry(driver_factories={"dummy": lambda _params: DummyClient()})
    registry.configure([InferenceServiceConfig(service_id="svc1", name="S1", driver="dummy", enabled=True)])

    # 1) 未命中 / 已存在服务在 yield 期间均不得持有 registry._lock 或 entry.lock
    with registry.acquire_runtime("missing") as (client, _):
        assert client is None
        assert registry._lock.acquire(blocking=False)
        registry._lock.release()

    with registry.acquire_runtime("svc1") as (client, _):
        assert client is not None
        assert registry._lock.acquire(blocking=False)
        registry._lock.release()
        entry = registry._services["svc1"]
        assert entry.lock.acquire(blocking=False)
        entry.lock.release()

    # 2) 已退役条目在 yield 期间同样不得持有锁
    entry = registry._services["svc1"]
    entry.retired = True
    with registry.acquire_runtime("svc1") as (client, _):
        assert client is None
        assert registry._lock.acquire(blocking=False)
        registry._lock.release()
        assert entry.lock.acquire(blocking=False)
        entry.lock.release()

    # 3) get_client / get_runtime 触发 DeprecationWarning
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        registry.get_client("svc1")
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

    class DummyClient:
        def __init__(self, params: dict[str, Any]) -> None:
            if params.get("fail"):
                raise RuntimeError("driver init boom")
            self.params = params

        def process(self, packet: FramePacket) -> AlgoResult:
            return AlgoResult()

        def close(self) -> None:
            return None

    registry = InferenceServiceRegistry(driver_factories={"dummy": DummyClient})
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a",
                name="OriginalA",
                driver="dummy",
                params={"headers": {"Authorization": "Bearer real-secret", "Cookie": "sid=abc"}},
            ),
            InferenceServiceConfig(service_id="svc_b", name="OriginalB", driver="dummy", params={}),
        ]
    )

    # 大小写不同也能还原掩码密钥
    old_entry = registry._services["svc_a"]
    restored = _restore_masked_headers(
        InferenceServiceConfig(
            service_id="svc_a",
            name="UpdatedA",
            driver="dummy",
            params={"headers": {"authorization": "***", "cookie": "***"}},
        ),
        old_entry,
    )
    assert restored.params["headers"] == {"authorization": "Bearer real-secret", "cookie": "sid=abc"}

    # preview_configure 还原掩码且不修改运行态
    previewed = registry.preview_configure(
        [
            InferenceServiceConfig(
                service_id="svc_a",
                name="PreviewA",
                driver="dummy",
                params={"headers": {"authorization": "***"}},
            )
        ]
    )
    assert previewed[0].params["headers"]["authorization"] == "Bearer real-secret"
    assert registry.get_service("svc_a") is not None
    assert registry.get_service("svc_a").name == "OriginalA"  # type: ignore[union-attr]

    # 部分实例化失败时，未重建的 svc_a.config.name 不得被原地修改
    with pytest.raises(RuntimeError, match="driver init boom"):
        registry.configure(
            [
                InferenceServiceConfig(
                    service_id="svc_a",
                    name="MutatedA",
                    driver="dummy",
                    params={"headers": {"Authorization": "***", "Cookie": "***"}},
                ),
                InferenceServiceConfig(service_id="svc_b", name="BrokenB", driver="dummy", params={"fail": True}),
            ]
        )
    svc_a = registry.get_service("svc_a")
    assert svc_a is not None
    assert svc_a.name == "OriginalA"


def test_auth_non_ascii_token_query_param_restriction_and_meta_protection(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, api_token="top-secret"), auto_start_streams=False)
    with TestClient(app) as client:
        # /api/streams/meta 受鉴权保护
        assert client.get("/api/streams/meta").status_code == 401
        assert client.get("/api/streams/meta", headers={"X-API-Key": "top-secret"}).status_code == 200

        # 标准接口拒绝 ?token= 查询参数
        assert client.get("/api/streams?token=top-secret").status_code == 401
        assert client.get("/api/logs/biz/recent?token=top-secret").status_code == 401

        # SSE 接口仍支持 ?token=，且非 ASCII token 返回 401 而非 500 TypeError
        assert client.get("/api/logs/biz/stream?token=中文密钥&replay=0").status_code == 401
        with client.stream("GET", "/api/logs/biz/stream?token=top-secret&replay=0") as sse:
            assert sse.status_code == 200
            next(sse.iter_lines())

    # 服务端配置含非 ASCII api_token 时，ASCII 请求头也返回 401 而非 500 TypeError
    app_non_ascii = create_app(_make_settings(tmp_path / "na", api_token="中文密钥"), auto_start_streams=False)
    with TestClient(app_non_ascii) as client_na:
        assert client_na.get("/api/streams", headers={"X-API-Key": "wrong"}).status_code == 401


def test_export_unmasked_audit_and_voice_stripping_on_history_endpoints(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, api_token="tok"), auto_start_streams=False)
    headers = {"X-API-Key": "tok"}
    with TestClient(app) as client:
        # 1) sanitize_password=false 记录 biz_warning 审计日志
        export_res = client.get("/api/streams/export?sanitize_password=false", headers=headers)
        assert export_res.status_code == 200
        app.state.log_hub.flush()

        # 2) 写入带 voice 载荷的业务日志，验证 recent/history/search 均剥离 voice
        app.state.log_hub.get_logger("rules", stream_id="cam_01").biz_warning(
            "Alert with voice",
            voice={"text": "hello", "priority": "high"},
            deduplicate=False,
        )
        app.state.log_hub.flush()

        recent = client.get("/api/logs/biz/recent", headers=headers).json()["items"]
        assert any("unmasked RTSP credentials" in item["message"] for item in recent)
        assert all(item.get("voice") is None for item in recent)

        dates = client.get("/api/logs/biz/dates", headers=headers).json()["dates"]
        assert dates
        history = client.get(f"/api/logs/biz/history?date={dates[0]}", headers=headers).json()["items"]
        assert history
        assert all(item.get("voice") is None for item in history)

        searched = client.get("/api/logs/biz/search", headers=headers).json()["items"]
        assert searched
        assert all(item.get("voice") is None for item in searched)


def test_put_services_db_failure_rolls_back_registry_and_never_writes_mask(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:
        db = app.state.db
        registry = app.state.service_registry

        # 先配置带敏感请求头的服务
        first_put = client.put(
            "/api/streams/services",
            json={
                "items": [
                    {
                        "service_id": "svc_http",
                        "name": "HTTP1",
                        "driver": "http_json",
                        "enabled": True,
                        "params": {
                            "endpoint": "http://127.0.0.1:9000/infer",
                            "headers": {"Authorization": "Bearer real-token"},
                        },
                    }
                ]
            },
        )
        assert first_put.status_code == 200

        # 模拟 DB 写入失败，携带 "***" 更新名称
        orig_replace = db.replace_inference_services

        def _boom_db(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sqlite disk full")

        db.replace_inference_services = _boom_db
        try:
            with pytest.raises(RuntimeError, match="sqlite disk full"):
                client.put(
                    "/api/streams/services",
                    json={
                        "items": [
                            {
                                "service_id": "svc_http",
                                "name": "HTTP2",
                                "driver": "http_json",
                                "enabled": True,
                                "params": {
                                    "endpoint": "http://127.0.0.1:9000/infer",
                                    "headers": {"authorization": "***"},
                                },
                            }
                        ]
                    },
                )
        finally:
            db.replace_inference_services = orig_replace

        # 内存与 DB 保持一致（均回滚为 HTTP1 与真实密钥）
        svc = registry.get_service("svc_http")
        assert svc is not None
        assert svc.name == "HTTP1"
        assert svc.params["headers"]["Authorization"] == "Bearer real-token"
        db_services = {s.service_id: s for s in db.list_inference_services()}
        assert db_services["svc_http"].name == "HTTP1"


def test_metrics_prometheus_groups_by_metric_family(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:

        class _FakeManager:
            def list_streams(self) -> list[dict[str, Any]]:
                return [
                    {"stream_id": "cam_1", "running": True, "processed_frames": 10, "avg_algo_ms": 2.0},
                    {"stream_id": "cam_2", "running": False, "processed_frames": 20, "avg_algo_ms": 4.0},
                ]

            def get_pipeline(self, stream_id: str) -> None:
                return None

        orig_mgr = app.state.pipeline_manager
        app.state.pipeline_manager = _FakeManager()
        try:
            lines = client.get("/api/metrics").text.strip().splitlines()
        finally:
            app.state.pipeline_manager = orig_mgr

        idx_proc_type = lines.index("# TYPE cv_stream_processed_frames_total counter")
        idx_err_help = lines.index("# HELP cv_stream_algo_errors_total Algorithm inference errors per stream.")
        proc_block = lines[idx_proc_type + 1 : idx_err_help]
        assert proc_block == [
            'cv_stream_processed_frames_total{stream_id="cam_1"} 10',
            'cv_stream_processed_frames_total{stream_id="cam_2"} 20',
        ]


def test_sse_subscriber_cleanup_on_close(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:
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

    # 正常内网地址与域名仍允许
    assert validate_http_url("http://192.168.1.50:9000/infer") == "http://192.168.1.50:9000/infer"
    assert validate_rtsp_url("rtsp://camera.local:554/live") == "rtsp://camera.local:554/live"
    StreamItemConfig(stream_id="cam_ok", name="OK", rtsp_url="rtsp://127.0.0.1:8554/live")

    with pytest.raises(ValidationError):
        BizLogConfig(memory_buffer_size=0)
    with pytest.raises(ValidationError):
        BizLogConfig(retention_days=0)
    with pytest.raises(ValidationError):
        DevLogConfig(retention_days=0)
    with pytest.raises(ValidationError):
        AiLogConfig(breadcrumb_limit=0)
    with pytest.raises(ValidationError):
        AiLogConfig(retention_days=0)
    with pytest.raises(ValidationError):
        ServerConfig(port=0)
    with pytest.raises(ValidationError):
        ServerConfig(port=65536)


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
        # 连续 2000 次失败不得触发 OverflowError
        for _ in range(2000):
            client._record_failure()
        assert client._cb_open_until > 0

        packet = FramePacket(
            stream_id="cam_1",
            frame_id=1,
            capture_ts=1.0,
            image=np.zeros((16, 16, 3), dtype=np.uint8),
        )
        with patch("cv_stream_base.inference.http_client.cv2.imencode") as mock_imencode:
            with pytest.raises(RuntimeError, match="circuit breaker open"):
                client.process(packet)
            mock_imencode.assert_not_called()
    finally:
        client.close()
