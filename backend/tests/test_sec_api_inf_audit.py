from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cv_stream_base.api import routes_logs, routes_streams
from cv_stream_base.config import (
    AppSettings,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    MultiStreamRuleConfig,
    ReconnectConfig,
    RuleBindingConfig,
    ServerConfig,
    StorageConfig,
    StreamItemConfig,
    load_settings,
    validate_rtsp_url,
)
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.inference import HttpInferenceClient, HttpInferenceParams, InferenceServiceRegistry
from cv_stream_base.inference.registry import _ManagedService, _retire_service
from cv_stream_base.main import create_app


def _make_settings(tmp_path: Path, *, api_token: str = "") -> AppSettings:
    return AppSettings(
        server=ServerConfig(cors_origins=["*"], api_token=api_token),
        storage=StorageConfig(db_path=str(tmp_path / "test.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs"), dev=DevLogConfig(console_enabled=False)),
        streams=[],
    )


def _dummy_packet(stream_id: str = "cam_01", frame_id: int = 1) -> FramePacket:
    img = np.zeros((32, 32, 3), dtype=np.uint8)
    return FramePacket(image=img, stream_id=stream_id, frame_id=frame_id, capture_ts=1.0)


# ---- 1. config.py 测试 ----


def test_load_settings_applies_env_overrides_without_yaml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 模拟磁盘上不存在默认 settings.yaml（仅让 settings.yaml 路径返回 False）
    orig_exists = Path.exists

    def _fake_exists(self: Path) -> bool:
        if self.name == "settings.yaml":
            return False
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", _fake_exists)
    monkeypatch.delenv("CV_API_TOKEN", raising=False)
    monkeypatch.setenv("CV_SERVER_API_TOKEN", "alias-token-123")
    monkeypatch.setenv("CV_MEDIAMTX_RTSP_PUBLISH_BASE", "rtsp://mediamtx:8554")
    monkeypatch.setenv("CV_MEDIAMTX_WEBRTC_PUBLIC_BASE", "http://edge:8889")
    monkeypatch.setenv("CV_MEDIAMTX_HLS_PUBLIC_BASE", "http://edge:8888")
    monkeypatch.setenv("CV_MEDIAMTX_RTSP_PUBLIC_BASE", "rtsp://edge:8554")
    monkeypatch.setenv("CV_STORAGE_DB_PATH", str(tmp_path / "override.db"))
    monkeypatch.setenv("CV_LOG_ROOT_DIR", str(tmp_path / "override_logs"))
    monkeypatch.setenv("CV_LOCALE", "en-US")

    settings = load_settings()
    assert settings.server.api_token == "alias-token-123"
    assert settings.mediamtx.rtsp_publish_base == "rtsp://mediamtx:8554"
    assert settings.mediamtx.webrtc_public_base == "http://edge:8889"
    assert settings.mediamtx.hls_public_base == "http://edge:8888"
    assert settings.mediamtx.rtsp_public_base == "rtsp://edge:8554"
    assert settings.storage.db_path == str(tmp_path / "override.db")
    assert settings.logging.root_dir == str(tmp_path / "override_logs")
    assert settings.locale == "en-US"

    # CV_API_TOKEN 优先级高于别名 CV_SERVER_API_TOKEN
    monkeypatch.setenv("CV_API_TOKEN", "primary-token-456")
    settings2 = load_settings()
    assert settings2.server.api_token == "primary-token-456"


def test_config_pydantic_bounds_and_ssrf_blocking() -> None:
    with pytest.raises(ValidationError):
        ReconnectConfig(base_delay_sec=0)
    with pytest.raises(ValidationError):
        ReconnectConfig(base_delay_sec=10.0, max_delay_sec=5.0)
    with pytest.raises(ValidationError):
        ReconnectConfig(backoff_factor=0.5)

    with pytest.raises(ValidationError):
        InferenceServiceConfig(service_id="bad id!", name="x", driver="mock_json")
    with pytest.raises(ValidationError):
        InferenceServiceConfig(service_id="a" * 65, name="x", driver="mock_json")
    with pytest.raises(ValidationError):
        MultiStreamRuleConfig(rule_id="bad/rule", name="x", rule="r", stream_ids=["cam_01"])
    with pytest.raises(ValidationError):
        MultiStreamRuleConfig(rule_id="rule_1", name="x", rule="r", stream_ids=[f"c{i}" for i in range(65)])
    with pytest.raises(ValidationError):
        StreamItemConfig(
            stream_id="cam_01",
            name="Cam",
            rtsp_url="rtsp://192.168.1.10:554/stream1",
            rules=[RuleBindingConfig(rule="r") for _ in range(33)],
        )

    # 阻断云元数据链路本地地址，保留 LAN / Docker / 回环地址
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

    with pytest.raises(ValidationError):
        HttpInferenceParams(endpoint="http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValidationError):
        HttpInferenceParams(endpoint="http://[fe80::1]:9000/infer")
    ok_http = HttpInferenceParams(
        endpoint="http://192.168.1.50:9000/infer",
        circuit_breaker_threshold=3,
        circuit_breaker_cooldown_sec=2.0,
        circuit_breaker_max_cooldown_sec=20.0,
    )
    assert ok_http.circuit_breaker_threshold == 3
    assert ok_http.circuit_breaker_cooldown_sec == 2.0
    assert ok_http.circuit_breaker_max_cooldown_sec == 20.0


# ---- 2. API 鉴权、校验、原子性、限流与日志路由测试 ----


def test_api_auth_protection_and_verify_endpoint(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, api_token="secret-tok"), auto_start_streams=False)
    with TestClient(app) as client:
        # /api/health 保持公开
        assert client.get("/api/health").status_code == 200

        # /api/auth/verify 校验 Token
        assert client.get("/api/auth/verify").status_code == 401
        verify_ok = client.get("/api/auth/verify", headers={"X-API-Key": "secret-tok"})
        assert verify_ok.status_code == 200
        assert verify_ok.json() == {"ok": True}

        # 受保护的读取与日志路由无 Token 返回 401
        protected_gets = [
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
        ]
        for path in protected_gets:
            assert client.get(path).status_code == 401, f"Expected 401 for {path}"

        # 带 Token 正常响应
        headers = {"Authorization": "Bearer secret-tok"}
        assert client.get("/api/metrics", headers=headers).status_code == 200
        assert client.get("/api/streams", headers=headers).status_code == 200
        assert client.get("/api/streams/services", headers=headers).status_code == 200
        assert client.get("/api/streams/rules/states", headers=headers).status_code == 200
        assert client.get("/api/streams/rules/multi", headers=headers).status_code == 200
        assert client.get("/api/logs/biz/recent", headers=headers).status_code == 200


def test_put_stream_revalidates_path_stream_id_and_metrics_escapes_newline(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:
        # 路径中的非法 stream_id 不得绕过 Pydantic 正则校验
        bad = client.put(
            "/api/streams/bad%20id!",
            json={
                "stream_id": "valid_id",
                "name": "Cam",
                "rtsp_url": "rtsp://127.0.0.1:8554/cam1",
                "enabled": False,
            },
        )
        assert bad.status_code == 422

        # 验证 /api/metrics 对 Prometheus 标签值中的 \、"、\n 进行转义
        class _FakeManager:
            def list_streams(self) -> list[dict[str, Any]]:
                return [{"stream_id": 'cam\\1"\ninject', "running": False, "processed_frames": 7, "avg_algo_ms": 1.5}]

            def get_pipeline(self, stream_id: str) -> None:
                return None

        orig_mgr = app.state.pipeline_manager
        app.state.pipeline_manager = _FakeManager()
        try:
            metrics_text = client.get("/api/metrics").text
            assert r'stream_id="cam\\1\"\ninject"' in metrics_text
        finally:
            app.state.pipeline_manager = orig_mgr


def test_put_services_and_rules_atomic_db_rollback(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:
        db = app.state.db
        before_services = db.list_inference_services()
        assert len(before_services) >= 1

        orig_configure = app.state.service_registry.configure

        def _boom_services(*args: Any, **kwargs: Any) -> Any:
            raise ValueError("simulated registry failure")

        app.state.service_registry.configure = _boom_services
        try:
            res = client.put(
                "/api/streams/services",
                json={
                    "items": [
                        {
                            "service_id": "svc_new",
                            "name": "New",
                            "driver": "mock_json",
                            "enabled": True,
                            "params": {},
                        }
                    ]
                },
            )
            assert res.status_code == 400
            assert db.list_inference_services() == before_services
        finally:
            app.state.service_registry.configure = orig_configure

        # 测试 /rules/multi 同样在 configure 失败时回滚数据库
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

        def _boom_rules(*args: Any, **kwargs: Any) -> Any:
            raise ValueError("simulated coordinator failure")

        app.state.rule_coordinator.configure = _boom_rules
        try:
            res2 = client.put(
                "/api/streams/rules/multi",
                json={
                    "items": [
                        {
                            "rule_id": "rule_new",
                            "name": "New",
                            "rule": "multi_cam_co_alert",
                            "stream_ids": ["cam_01", "cam_02"],
                            "enabled": True,
                            "params": {},
                        }
                    ]
                },
            )
            assert res2.status_code == 400
            assert db.list_multi_rules() == before_rules
        finally:
            app.state.rule_coordinator.configure = orig_coord_cfg


def test_probe_stream_id_forwarding_and_concurrency_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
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

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.pipeline_manager, "probe_rtsp", _fake_probe)
        res = client.post(
            "/api/streams/probe",
            json={"rtsp_url": "rtsp://127.0.0.1:8554/cam1", "stream_id": "cam_01"},
        )
        assert res.status_code == 200
        assert captured["stream_id"] == "cam_01"

        # 占满 8 个信号量槽位，第 9 个并发请求应立即返回 429
        monkeypatch.setattr(routes_streams, "_probe_semaphore", threading.BoundedSemaphore(1))
        assert routes_streams._probe_semaphore.acquire(blocking=False)
        try:
            busy = client.post(
                "/api/streams/probe",
                json={"rtsp_url": "rtsp://127.0.0.1:8554/cam1"},
            )
            assert busy.status_code == 429
        finally:
            routes_streams._probe_semaphore.release()


def test_logs_routes_date_validation_and_sse_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), auto_start_streams=False)
    with TestClient(app) as client:
        # /download 对非法日期格式返回 400，合法但不存在的日期返回 404
        assert client.get("/api/logs/biz/download?date=bad-date").status_code == 400
        assert client.get("/api/logs/biz/download?date=2026-99-99").status_code == 400
        assert client.get("/api/logs/biz/download?date=2026-01-01").status_code == 404

        # /search 校验 start_date / end_date 格式
        assert client.get("/api/logs/biz/search?start_date=bad").status_code == 422
        assert client.get("/api/logs/biz/search?end_date=2026/01/01").status_code == 422

        # SSE 并发上限返回 503
        monkeypatch.setattr(routes_logs, "_active_sse_subscribers", routes_logs._MAX_SSE_SUBSCRIBERS)
        sse_res = client.get("/api/logs/biz/stream")
        assert sse_res.status_code == 503


# ---- 3. inference/registry.py 测试 ----


def test_registry_header_masking_preservation_cleanup_and_idempotent_retire() -> None:
    created_clients: list[Any] = []

    class _DummyClient:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.close_calls = 0
            created_clients.append(self)

        def process(self, packet: FramePacket) -> Any:
            return None

        def close(self) -> None:
            self.close_calls += 1

    registry = InferenceServiceRegistry(driver_factories={"dummy": _DummyClient})
    cfg = InferenceServiceConfig(
        service_id="svc_1",
        name="Svc1",
        driver="dummy",
        enabled=True,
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
    listed = registry.list_services()
    headers = listed[0]["params"]["headers"]
    assert headers["Authorization"] == "***"
    assert headers["X-API-Key"] == "***"
    assert headers["X-Auth-Token"] == "***"
    assert headers["X-Service-Secret"] == "***"
    assert headers["X-Custom-Header"] == "plain-value"

    # 回传掩码 "***" 应保留原真实密钥并复用原客户端（不重建）
    masked_update = cfg.model_copy(update={"params": {"headers": headers}})
    resolved = registry.configure([masked_update])
    assert resolved[0].params["headers"]["Authorization"] == "Bearer super-secret"
    assert len(created_clients) == 1

    # _retire_service 幂等，不重复调用 close()
    entry = _ManagedService(config=cfg, output_mode="json", client=created_clients[0], display_map={})
    _retire_service(entry)
    _retire_service(entry)
    assert created_clients[0].close_calls == 1

    # 部分实例化失败时，已创建的新客户端必须被关闭
    def _flaky_factory(params: dict[str, Any]) -> _DummyClient:
        if params.get("fail"):
            raise RuntimeError("boom")
        return _DummyClient(params)

    reg2 = InferenceServiceRegistry(driver_factories={"flaky": _flaky_factory})
    with pytest.raises(RuntimeError, match="boom"):
        reg2.configure(
            [
                InferenceServiceConfig(service_id="ok_svc", name="OK", driver="flaky", params={"fail": False}),
                InferenceServiceConfig(service_id="bad_svc", name="Bad", driver="flaky", params={"fail": True}),
            ]
        )
    assert created_clients[-1].close_calls == 1
    reg2.close()
    registry.close()


# ---- 4. inference/http_client.py 测试 ----


def test_http_client_streaming_limit_trust_env_malformed_json_and_half_open_cb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) 验证 trust_env=False
    client = HttpInferenceClient({"endpoint": "http://127.0.0.1:9999/infer"})
    try:
        assert client._client.trust_env is False
    finally:
        client.close()

    # 2) 验证流式响应超过 10MB 时立即中止并抛出 ValueError
    class _BigStreamResp:
        headers: dict[str, str] = {}

        def __enter__(self) -> _BigStreamResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self) -> Any:
            yield b"x" * (6 * 1024 * 1024)
            yield b"y" * (5 * 1024 * 1024)

    c_oom = HttpInferenceClient({"endpoint": "http://127.0.0.1:9999/infer", "circuit_breaker_threshold": 5})
    monkeypatch.setattr(c_oom._client, "stream", lambda *a, **kw: _BigStreamResp())
    with pytest.raises(ValueError, match="10MB"):
        c_oom.process(_dummy_packet())
    c_oom.close()

    # 3) 验证畸形 JSON（非 dict/list 或缺 bbox）干净抛出 ValueError
    for bad_body in (
        b'{"detections": "not-a-list"}',
        b'{"detections": ["not-a-dict"]}',
        b'{"detections": [{"label": "person"}]}',
        b'{"alerts": ["not-a-dict"]}',
    ):

        class _JsonStreamResp:
            headers: dict[str, str] = {}

            def __init__(self, body: bytes) -> None:
                self._body = body

            def __enter__(self) -> _JsonStreamResp:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def raise_for_status(self) -> None:
                return None

            def iter_bytes(self) -> Any:
                yield self._body

        c_bad = HttpInferenceClient({"endpoint": "http://127.0.0.1:9999/infer"})
        monkeypatch.setattr(c_bad._client, "stream", lambda *a, _b=bad_body, **kw: _JsonStreamResp(_b))
        with pytest.raises(ValueError):
            c_bad.process(_dummy_packet())
        c_bad.close()

    # 4) 验证单探针半开熔断器：冷却期过后仅允许 1 个线程探针，其余并发线程快速失败
    c_cb = HttpInferenceClient(
        {
            "endpoint": "http://127.0.0.1:9999/infer",
            "circuit_breaker_threshold": 1,
            "circuit_breaker_cooldown_sec": 0.5,
        }
    )
    # 触发一次失败打开熔断器，并将打开截止时间设为已过期，进入半开状态
    c_cb._record_failure()
    c_cb._cb_open_until = time.monotonic() - 0.1

    probe_entered = threading.Event()
    release_probe = threading.Event()

    class _SlowProbeResp:
        headers: dict[str, str] = {}

        def __enter__(self) -> _SlowProbeResp:
            probe_entered.set()
            release_probe.wait(timeout=2.0)
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self) -> Any:
            yield b'{"detections": [], "alerts": []}'

    monkeypatch.setattr(c_cb._client, "stream", lambda *a, **kw: _SlowProbeResp())

    probe_results: list[Any] = []

    def _run_probe() -> None:
        probe_results.append(c_cb.process(_dummy_packet()))

    t = threading.Thread(target=_run_probe)
    t.start()
    assert probe_entered.wait(timeout=2.0)

    # 探针在途期间，第二个线程必须立即快速失败
    with pytest.raises(RuntimeError, match="half-open probe in progress"):
        c_cb.process(_dummy_packet())

    release_probe.set()
    t.join(timeout=2.0)
    assert len(probe_results) == 1
    assert c_cb._consecutive_failures == 0
    c_cb.close()
    assert isinstance(cv2.imencode(".jpg", _dummy_packet().image)[1], np.ndarray)
    assert httpx.Client is not None
