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


def test_display_map_translates_label_and_state_across_shared_driver_nodes() -> None:
    """验证驱动级 DISPLAY_MAP 同时翻译 Detection.label 与 state，支持中英切换，且同驱动 A1/A2 节点天然共享。"""
    from cv_stream_base.core.i18n import set_default_locale
    from cv_stream_base.inference import (
        BUILTIN_INFERENCE_CLIENTS,
        BUILTIN_INFERENCE_SPECS,
        InferenceServiceRegistry,
    )
    from cv_stream_base.rules.builtin_single import ConsecutiveAlertRule
    from cv_stream_base.rules.models import FrameInferenceSnapshot

    registry = InferenceServiceRegistry(
        driver_factories=BUILTIN_INFERENCE_CLIENTS,
        driver_specs=BUILTIN_INFERENCE_SPECS,
    )
    registry.configure(
        [
            InferenceServiceConfig(
                service_id="svc_a1",
                name="节点 A1",
                driver="mock_json",
                enabled=True,
                params={"alert_every_frames": 10, "alert_burst_frames": 5},
            ),
            InferenceServiceConfig(
                service_id="svc_a2",
                name="节点 A2",
                driver="mock_json",
                enabled=True,
                params={"alert_every_frames": 10, "alert_burst_frames": 5},
            ),
        ]
    )

    proxy_a1 = registry.get_proxy("svc_a1")
    proxy_a2 = registry.get_proxy("svc_a2")
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    packet = FramePacket(
        image=frame,
        stream_id="cam_01",
        frame_id=10,
        capture_ts=1.0,
    )

    try:
        # 1) 中文环境下：A1 与 A2 均自动填充 display_label="人员"、display_state="未戴安全帽" 与红色状态框 BGR(54, 65, 255)
        set_default_locale("zh-CN")
        res_a1 = proxy_a1.process(packet)
        res_a2 = proxy_a2.process(packet)
        for res in (res_a1, res_a2):
            det = res.detections[0]
            assert det.label == "person"
            assert det.state == "helmet_missing"
            assert det.display_label == "人员"
            assert det.display_state == "未戴安全帽"
            assert det.display_text == "人员 · 未戴安全帽"
            assert det.color == (54, 65, 255)

        # 2) 规则引擎按原始机器码 state="helmet_missing" 匹配，发出告警文案使用翻译后的 display_text
        rule = ConsecutiveAlertRule(
            {
                "min_consecutive_frames": 1,
                "window_size": 1,
                "min_hits_in_window": 1,
                "target_label": "helmet_missing",
                "cooldown_sec": 0.0,
            }
        )
        alerts = rule.evaluate(
            FrameInferenceSnapshot(
                stream_id="cam_01",
                stream_name="1号工位",
                frame_id=10,
                mono_ts=1.0,
                wall_ts=1.0,
                result=res_a1,
            )
        )
        assert len(alerts) == 1
        assert alerts[0].message_params["label"] == "人员 · 未戴安全帽"
        assert alerts[0].detail["raw_label"] == "person"
        assert alerts[0].detail["raw_state"] == "helmet_missing"

        # 3) 切换为英文环境后，无需改任何字典即输出英文展示文案
        set_default_locale("en-US")
        res_en = proxy_a1.process(packet)
        assert res_en.detections[0].display_text == "Person · Helmet Missing"
    finally:
        set_default_locale("zh-CN")
        registry.close()


def test_frame_renderer_supports_composable_custom_overlay_layers() -> None:
    """验证 FrameRenderer 图层化架构：默认 BBoxLayer + 自定义 OverlayLayer 可无缝组合绘制。"""
    from cv_stream_base.core.pipeline.models import AlgoResult, Detection
    from cv_stream_base.core.pipeline.renderer import BBoxLayer, FrameRenderer, HudLayer

    called: list[str] = []

    class CustomMarkerLayer:
        def draw(
            self,
            canvas: np.ndarray,
            packet: FramePacket,
            result: AlgoResult,
            *,
            stream_name: str = "",
        ) -> None:
            called.append(f"{stream_name}:{packet.frame_id}")
            canvas[10:20, 10:20] = (0, 255, 255)

    renderer = FrameRenderer(layers=[BBoxLayer(), CustomMarkerLayer(), HudLayer()])
    frame = np.zeros((180, 320, 3), dtype=np.uint8)
    packet = FramePacket(
        image=frame,
        stream_id="cam_01",
        frame_id=7,
        capture_ts=1.0,
    )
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
    assert called == ["1号工位:7"]
    assert out.shape == frame.shape
    # 验证原始帧未被原地污染
    assert int(frame.sum()) == 0
    assert int(out.sum()) > 0
