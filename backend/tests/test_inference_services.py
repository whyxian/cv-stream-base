from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from conftest import make_frame_packet, make_service_cfg, make_snapshot
from fastapi.testclient import TestClient

from cv_stream_base.core.i18n import set_default_locale
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.core.pipeline.renderer import BBoxLayer, FrameRenderer, HudLayer
from cv_stream_base.inference import BUILTIN_INFERENCE_CLIENTS, BUILTIN_INFERENCE_SPECS, InferenceServiceRegistry
from cv_stream_base.rules.builtin_single import ConsecutiveAlertRule


def test_inference_service_registry_zero_restart_hot_swap() -> None:
    """验证 ManagedInferenceProxy 在服务参数热更新后下一帧即命中新实例，无需重建管线。"""
    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS, driver_specs=BUILTIN_INFERENCE_SPECS
    )
    registry.configure(
        [make_service_cfg("svc_a1", name="动作识别 A1", params={"alert_every_frames": 100, "alert_burst_frames": 1})]
    )
    proxy = registry.get_proxy("svc_a1")

    assert proxy.process(make_frame_packet(frame_id=10, width=160, height=120)).detections[0].is_alert is False

    registry.configure(
        [make_service_cfg("svc_a1", name="动作识别 A1", params={"alert_every_frames": 10, "alert_burst_frames": 2})]
    )
    assert (
        proxy.process(make_frame_packet(frame_id=10, width=160, height=120, capture_ts=2.0)).detections[0].is_alert
        is True
    )
    registry.close()


def _svc_item(sid: str, name: str, driver: str, endpoint: str) -> dict[str, Any]:
    return {"service_id": sid, "name": name, "driver": driver, "enabled": True, "params": {"endpoint": endpoint}}


def test_inference_services_api_persistence_and_reference_guards(make_client: Callable[..., TestClient]) -> None:
    """验证推理服务 SQLite 持久化、新增 A1/A2 独立节点、删除引用拦截与模式变更冲突拦截。"""
    client = make_client(db_name="svc.db")
    res = client.get("/api/streams/services")
    assert res.status_code == 200 and res.json()["code"] == "OK"
    assert {"svc_mock_json", "svc_mock_image"}.issubset({s["service_id"] for s in res.json()["data"]["items"]})

    svc_a1 = _svc_item("svc_action_a1", "动作识别节点 A1", "http_json", "http://192.168.1.10:9001/infer")
    svc_a2 = _svc_item("svc_action_a2", "动作识别节点 A2", "http_json", "http://192.168.1.11:9001/infer")
    assert client.put("/api/streams/services", json={"items": [svc_a1, svc_a2]}).status_code == 200
    assert len(client.app.state.db.list_inference_services()) == 2  # type: ignore[union-attr]

    assert (
        client.post(
            "/api/streams",
            json={
                "stream_id": "cam_01",
                "name": "1号工位",
                "rtsp_url": "rtsp://127.0.0.1:8554/mock/synthetic_1",
                "enabled": False,
                "inference_service_id": "svc_action_a1",
                "rules": [{"rule": "consecutive_alert", "enabled": True, "params": {}}],
            },
        ).status_code
        == 200
    )

    del_res = client.put("/api/streams/services", headers={"Accept-Language": "zh-CN"}, json={"items": [svc_a2]})
    assert (
        del_res.status_code == 400 and del_res.json()["code"] == "BAD_REQUEST" and "cam_01" in del_res.json()["message"]
    )

    svc_a1_img = _svc_item("svc_action_a1", "动作识别节点 A1", "http_image", "http://192.168.1.10:9001/infer")
    mode_res = client.put(
        "/api/streams/services", headers={"Accept-Language": "zh-CN"}, json={"items": [svc_a1_img, svc_a2]}
    )
    assert (
        mode_res.status_code == 400
        and mode_res.json()["code"] == "BAD_REQUEST"
        and "cam_01" in mode_res.json()["message"]
    )


def test_display_map_translates_label_and_state_across_shared_driver_nodes() -> None:
    """验证驱动级 DISPLAY_MAP 同时翻译 Detection.label 与 state，支持中英切换，且同驱动 A1/A2 节点天然共享。"""
    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS, driver_specs=BUILTIN_INFERENCE_SPECS
    )
    params = {"alert_every_frames": 10, "alert_burst_frames": 5}
    registry.configure(
        [
            make_service_cfg("svc_a1", name="节点 A1", params=params),
            make_service_cfg("svc_a2", name="节点 A2", params=params),
        ]
    )

    proxy_a1, proxy_a2 = registry.get_proxy("svc_a1"), registry.get_proxy("svc_a2")
    packet = make_frame_packet("cam_01", frame_id=10, width=320, height=180)

    try:
        set_default_locale("zh-CN")
        res_a1, res_a2 = proxy_a1.process(packet), proxy_a2.process(packet)
        for res in (res_a1, res_a2):
            det = res.detections[0]
            assert det.label == "person" and det.state == "helmet_missing"
            assert det.display_label == "人员" and det.display_state == "未戴安全帽"
            assert det.display_text == "人员 · 未戴安全帽" and det.color == (54, 65, 255)

        rule = ConsecutiveAlertRule(
            {
                "min_consecutive_frames": 1,
                "window_size": 1,
                "min_hits_in_window": 1,
                "target_label": "helmet_missing",
                "cooldown_sec": 0.0,
            }
        )
        snap = make_snapshot("cam_01", "1号工位", frame_id=10, mono_ts=1.0, wall_ts=1.0, result=res_a1)
        alerts = rule.evaluate(snap)
        assert len(alerts) == 1
        assert alerts[0].message_params["label"] == "人员 · 未戴安全帽"
        assert alerts[0].detail["raw_label"] == "person" and alerts[0].detail["raw_state"] == "helmet_missing"

        set_default_locale("en-US")
        assert proxy_a1.process(packet).detections[0].display_text == "Person · Helmet Missing"
    finally:
        set_default_locale("zh-CN")
        registry.close()


def test_frame_renderer_supports_composable_custom_overlay_layers() -> None:
    """验证 FrameRenderer 图层化架构：默认 BBoxLayer + 自定义 OverlayLayer 可无缝组合绘制。"""
    called: list[str] = []

    class CustomMarkerLayer:
        def draw(self, canvas: np.ndarray, packet: FramePacket, result: AlgoResult, *, stream_name: str = "") -> None:
            called.append(f"{stream_name}:{packet.frame_id}")
            canvas[10:20, 10:20] = (0, 255, 255)

    renderer = FrameRenderer(layers=[BBoxLayer(), CustomMarkerLayer(), HudLayer()])
    packet = make_frame_packet("cam_01", frame_id=7, width=320, height=180)
    result = AlgoResult(
        detections=[
            Detection(
                bbox=(30, 40, 120, 140),
                label="person",
                state="helmet_missing",
                display_label="人员",
                display_state="未戴安全帽",
                score=0.95,
                is_alert=True,
            )
        ]
    )

    out = renderer.render(packet, result, stream_name="1号工位")
    assert called == ["1号工位:7"] and out.shape == packet.image.shape
    assert int(packet.image.sum()) == 0 and int(out.sum()) > 0
