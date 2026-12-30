from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from cv_stream_base.api import ApiCode


def test_api_envelope_and_global_exception_handlers(make_client: Callable[..., TestClient]) -> None:
    """验证统一 {code, message, data} 响应信封与全局异常处理器（401/404/409/422/500）。"""
    client = make_client(api_token="secret-key")
    app: Any = client.app
    headers = {"X-API-Key": "secret-key"}

    # 1) 401 鉴权失败返回 AUTH_UNAUTHORIZED
    unauth = client.get("/api/streams")
    assert unauth.status_code == 401
    assert unauth.json() == {"code": ApiCode.AUTH_UNAUTHORIZED, "message": "Invalid or missing API token", "data": None}

    # 2) 404 摄像头不存在与未知路由兜底
    missing_stream = client.get("/api/streams/not_found_cam", headers={**headers, "Accept-Language": "en-US"})
    assert missing_stream.status_code == 404
    assert missing_stream.json()["code"] == ApiCode.STREAM_NOT_FOUND
    assert missing_stream.json()["data"] is None

    unknown_route = client.get("/api/nonexistent/route", headers=headers)
    assert unknown_route.status_code == 404
    assert unknown_route.json()["code"] == ApiCode.RESOURCE_NOT_FOUND
    assert unknown_route.json()["data"] is None

    # 3) 409 新增重复 stream_id 返回 STREAM_ALREADY_EXISTS
    payload = {
        "stream_id": "cam_env_01",
        "name": "Envelope Cam",
        "rtsp_url": "rtsp://127.0.0.1:8554/live/env",
        "enabled": False,
        "inference_service_id": "svc_mock_json",
    }
    created = client.post("/api/streams", json=payload, headers=headers)
    assert created.status_code == 200
    assert created.json()["code"] == ApiCode.OK
    assert created.json()["data"]["status"] == "created"

    dup = client.post("/api/streams", json=payload, headers=headers)
    assert dup.status_code == 409
    assert dup.json()["code"] == ApiCode.STREAM_ALREADY_EXISTS
    assert dup.json()["data"] is None

    # 4) 422 请求体校验失败返回 VALIDATION_ERROR 与 data.errors
    bad_req = client.post("/api/streams", json={"stream_id": "bad id!"}, headers=headers)
    assert bad_req.status_code == 422
    bad_body = bad_req.json()
    assert bad_body["code"] == ApiCode.VALIDATION_ERROR
    assert isinstance(bad_body["data"]["errors"], list) and len(bad_body["data"]["errors"]) > 0

    # 5) 500 未捕获异常脱敏落盘 LogHub，仅向客户端返回 E-SYS-001 与 trace_id
    @app.get("/api/test-boom")
    def _boom() -> None:
        raise RuntimeError("boom with rtsp://admin:secret_pw@10.0.0.1/cam")

    err_client = TestClient(app, raise_server_exceptions=False)
    boom_res = err_client.get("/api/test-boom", headers={"Accept-Language": "zh-CN"})
    assert boom_res.status_code == 500
    boom_body = boom_res.json()
    assert boom_body["code"] == ApiCode.INTERNAL_ERROR
    assert "secret_pw" not in boom_body["message"]
    trace_id = boom_body["data"]["trace_id"]
    assert isinstance(trace_id, str) and len(trace_id) == 12
    assert trace_id in boom_body["message"]

    app.state.log_hub.flush()
    recent = app.state.log_hub.get_recent_biz_logs(limit=20)
    assert any(entry.error_code == ApiCode.INTERNAL_ERROR and trace_id in entry.message for entry in recent)


def test_stream_summary_includes_active_rules_voice_flags(make_client: Callable[..., TestClient]) -> None:
    """验证 /api/streams 返回 active_rules 明细，准确区分单流规则是否开启后端 voice_enabled。"""
    client = make_client()
    payload = {
        "stream_id": "cam_voice_rules",
        "name": "Voice Rules Cam",
        "rtsp_url": "rtsp://127.0.0.1:8554/live/voice",
        "enabled": False,
        "inference_service_id": "svc_mock_json",
        "rules": [
            {"rule": "consecutive_alert", "enabled": True, "params": {"voice_enabled": False}},
            {"rule": "action_sequence", "enabled": True, "params": {"voice_enabled": True}},
            {"rule": "qc_branch_flow", "enabled": False, "params": {"voice_enabled": True}},
        ],
    }
    res = client.post("/api/streams", json=payload)
    assert res.status_code == 200

    items = client.get("/api/streams").json()["data"]["items"]
    target = next(item for item in items if item["stream_id"] == "cam_voice_rules")
    assert target["rules_count"] == 2
    assert target["active_rules"] == [
        {"rule": "consecutive_alert", "voice_enabled": False},
        {"rule": "action_sequence", "voice_enabled": True},
    ]
