from __future__ import annotations

from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from cv_stream_base.config import (
    AppSettings,
    InferenceServiceConfig,
    LoggingConfig,
    StorageConfig,
)
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.inference import (
    BUILTIN_INFERENCE_CLIENTS,
    BUILTIN_INFERENCE_SPECS,
    InferenceServiceRegistry,
)
from cv_stream_base.main import create_app


def test_inference_service_registry_zero_restart_hot_swap() -> None:
    """验证 ManagedInferenceProxy 在服务参数热更新后下一帧即命中新实例，无需重建管线。"""
    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS,
        driver_specs=BUILTIN_INFERENCE_SPECS,
    )
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a1",
                name="动作识别 A1",
                driver="mock_json",
                enabled=True,
                params={"alert_every_frames": 100, "alert_burst_frames": 1},
            )
        ]
    )
    proxy = registry.get_proxy("svc_a1")
    frame = np.zeros((120, 160, 3), dtype=np.uint8)

    # 1) 旧参数下第 10 帧不告警
    r1 = proxy.process(FramePacket(image=frame, stream_id="cam_01", frame_id=10, capture_ts=1.0))
    assert r1.detections[0].is_alert is False

    # 2) 热更新服务参数后，同一个 proxy 对象下一帧立即生效（第 10 帧变为告警）
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a1",
                name="动作识别 A1",
                driver="mock_json",
                enabled=True,
                params={"alert_every_frames": 10, "alert_burst_frames": 2},
            )
        ]
    )
    r2 = proxy.process(FramePacket(image=frame, stream_id="cam_01", frame_id=10, capture_ts=2.0))
    assert r2.detections[0].is_alert is True
    registry.close()


def test_inference_services_api_persistence_and_reference_guards(tmp_path: Path) -> None:
    """验证推理服务 SQLite 持久化、新增 A1/A2 独立节点、删除引用拦截与模式变更冲突拦截。"""
    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "svc.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
        streams=[],
    )
    app = create_app(settings, auto_start_streams=False)
    with TestClient(app) as client:
        # 1) 初始应自动播种 svc_mock_json 与 svc_mock_image
        res = client.get("/api/streams/services")
        assert res.status_code == 200
        ids = {s["service_id"] for s in res.json()["items"]}
        assert {"svc_mock_json", "svc_mock_image"}.issubset(ids)

        # 2) 新增 A1 与 A2 两套独立 HTTP 推理服务并持久化
        put_res = client.put(
            "/api/streams/services",
            json={
                "items": [
                    {
                        "service_id": "svc_action_a1",
                        "name": "动作识别节点 A1",
                        "driver": "http_json",
                        "enabled": True,
                        "params": {"endpoint": "http://192.168.1.10:9001/infer"},
                    },
                    {
                        "service_id": "svc_action_a2",
                        "name": "动作识别节点 A2",
                        "driver": "http_json",
                        "enabled": True,
                        "params": {"endpoint": "http://192.168.1.11:9001/infer"},
                    },
                ]
            },
        )
        assert put_res.status_code == 200
        assert len(app.state.db.list_inference_services()) == 2

        # 3) 绑定 cam_01 到 svc_action_a1 并挂载 JSON 规则 consecutive_alert
        c_res = client.post(
            "/api/streams",
            json={
                "stream_id": "cam_01",
                "name": "1号工位",
                "rtsp_url": "rtsp://127.0.0.1:8554/mock/synthetic_1",
                "enabled": False,
                "inference_service_id": "svc_action_a1",
                "rules": [{"rule": "consecutive_alert", "enabled": True, "params": {}}],
            },
        )
        assert c_res.status_code == 200

        # 4) 尝试删除正被 cam_01 引用的 svc_action_a1 -> 应被 400 拦截
        del_res = client.put(
            "/api/streams/services",
            headers={"Accept-Language": "zh-CN"},
            json={
                "items": [
                    {
                        "service_id": "svc_action_a2",
                        "name": "动作识别节点 A2",
                        "driver": "http_json",
                        "enabled": True,
                        "params": {"endpoint": "http://192.168.1.11:9001/infer"},
                    }
                ]
            },
        )
        assert del_res.status_code == 400
        assert "cam_01" in del_res.json()["detail"]

        # 5) 尝试把 svc_action_a1 从 http_json 改为 http_image -> 与 cam_01 的 consecutive_alert 冲突，应被 400 拦截
        mode_res = client.put(
            "/api/streams/services",
            headers={"Accept-Language": "zh-CN"},
            json={
                "items": [
                    {
                        "service_id": "svc_action_a1",
                        "name": "动作识别节点 A1",
                        "driver": "http_image",
                        "enabled": True,
                        "params": {"endpoint": "http://192.168.1.10:9001/infer"},
                    },
                    {
                        "service_id": "svc_action_a2",
                        "name": "动作识别节点 A2",
                        "driver": "http_json",
                        "enabled": True,
                        "params": {"endpoint": "http://192.168.1.11:9001/infer"},
                    },
                ]
            },
        )
        assert mode_res.status_code == 400
        assert "cam_01" in mode_res.json()["detail"]
