from __future__ import annotations

from pathlib import Path

import numpy as np

from cv_stream_base.config import LoggingConfig
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import MockJsonDetector
from cv_stream_base.rules import (
    BUILTIN_MULTI_RULE_SPECS,
    ConsecutiveAlertRule,
    FrameInferenceSnapshot,
    MultiStreamRuleConfig,
    RuleCoordinator,
    SlidingWindowCounter,
)


def test_sliding_window_counter_consecutive_and_cooldown() -> None:
    counter = SlidingWindowCounter(
        min_consecutive=3,
        window_size=5,
        min_hits_in_window=3,
        cooldown_sec=10.0,
    )
    # 1) 单帧与双帧抖动不应触发告警
    assert counter.record(True, now_mono=1.0) is False
    assert counter.record(True, now_mono=1.1) is False
    assert counter.record(False, now_mono=1.2) is False

    # 2) 滑窗内（最近 5 帧）第 3 次命中触发告警
    assert counter.record(True, now_mono=1.3) is True
    # 3) 冷却期内持续命中不重复触发
    assert counter.record(True, now_mono=2.0) is False
    assert counter.record(True, now_mono=5.0) is False
    # 4) 冷却期过后再次触发
    assert counter.record(True, now_mono=12.0) is True


def test_consecutive_alert_rule_with_mock_json_detector() -> None:
    detector = MockJsonDetector({"alert_every_frames": 10, "alert_burst_frames": 4})
    rule = ConsecutiveAlertRule(
        {
            "min_consecutive_frames": 3,
            "window_size": 5,
            "min_hits_in_window": 3,
            "cooldown_sec": 5.0,
        }
    )
    frame = np.zeros((240, 320, 3), dtype=np.uint8)

    triggered_frames: list[int] = []
    for fid in range(10, 15):
        pkt = FramePacket(image=frame, stream_id="cam_01", frame_id=fid, capture_ts=float(fid))
        res = detector.process(pkt)
        # 推理器本身不直接发业务告警
        assert res.alerts == []
        snap = FrameInferenceSnapshot(
            stream_id="cam_01",
            stream_name="1号工位",
            frame_id=fid,
            mono_ts=100.0 + fid * 0.1,
            wall_ts=1000.0 + fid,
            result=res,
        )
        alerts = rule.evaluate(snap)
        if alerts:
            assert alerts[0].message_key == "log.biz.rule_consecutive_alert"
            triggered_frames.append(fid)

    # 第 10、11 帧未达连续 3 帧，第 12 帧首次触发，第 13 帧在冷却期内被抑制
    assert triggered_frames == [12]


def test_rule_coordinator_cross_camera_sync_and_event_persistence(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "rules.db")
    hub = LogHub(LoggingConfig(root_dir=str(tmp_path / "logs")), db=db)
    coordinator = RuleCoordinator(
        multi_rule_specs=BUILTIN_MULTI_RULE_SPECS,
        log_hub=hub,
        db=db,
    )
    coordinator.configure(
        [
            MultiStreamRuleConfig(
                rule_id="co_01",
                name="双摄协同异常",
                rule="multi_cam_co_alert",
                stream_ids=["cam_01", "cam_02"],
                enabled=True,
                params={"sync_window_sec": 2.0, "cooldown_sec": 10.0},
            )
        ]
    )

    alert_res = AlgoResult(
        detections=[Detection(bbox=(10, 10, 80, 80), label="No Helmet", score=0.95, is_alert=True)]
    )
    ok_res = AlgoResult(
        detections=[Detection(bbox=(10, 10, 80, 80), label="Normal", score=0.92, is_alert=False)]
    )

    # 1) 仅 cam_01 异常，cam_02 尚未上报 -> 不触发
    assert (
        coordinator.publish(
            FrameInferenceSnapshot("cam_01", "1号工位", 1, mono_ts=10.0, wall_ts=100.0, result=alert_res)
        )
        == []
    )

    # 2) cam_02 正常 -> 不触发
    assert (
        coordinator.publish(
            FrameInferenceSnapshot("cam_02", "2号工位", 1, mono_ts=10.5, wall_ts=100.5, result=ok_res)
        )
        == []
    )

    # 3) cam_02 也异常，但距离 cam_01 超过 sync_window_sec (2.0s) -> 不触发
    assert (
        coordinator.publish(
            FrameInferenceSnapshot("cam_02", "2号工位", 2, mono_ts=13.0, wall_ts=103.0, result=alert_res)
        )
        == []
    )

    # 4) cam_01 在时间窗内更新为异常 -> 立即触发跨流联合告警并落盘 events 表
    emitted = coordinator.publish(
        FrameInferenceSnapshot("cam_01", "1号工位", 2, mono_ts=13.5, wall_ts=103.5, result=alert_res)
    )
    assert len(emitted) == 1
    assert emitted[0].message_key == "log.biz.rule_multi_cam_alert"
    assert emitted[0].level == "ERROR"

    events = db.query_events(event_type="multi_rule:multi_cam_co_alert")
    assert len(events) == 1

    hub.flush()
    hub.close()
    db.close()


def test_multi_stream_rules_sqlite_persistence_and_hot_reload_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from cv_stream_base.config import AppSettings, StorageConfig
    from cv_stream_base.main import create_app

    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "multi_rules.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
        streams=[],
        multi_stream_rules=[
            MultiStreamRuleConfig(
                rule_id="co_init",
                name="初始联动规则",
                rule="multi_cam_co_alert",
                stream_ids=["cam_01", "cam_02"],
                enabled=True,
                params={"sync_window_sec": 3.0, "cooldown_sec": 15.0},
            )
        ],
    )
    app = create_app(settings, auto_start_streams=False)
    with TestClient(app) as client:
        # 1) 启动时应自动从 settings.yaml 播种到 SQLite 并可读出
        r1 = client.get("/api/streams/rules/multi")
        assert r1.status_code == 200
        assert len(r1.json()["items"]) == 1
        assert r1.json()["items"][0]["rule_id"] == "co_init"

        # 2) 通过 PUT 热更新并落盘 SQLite（含禁用态规则保留）
        r2 = client.put(
            "/api/streams/rules/multi",
            json={
                "items": [
                    {
                        "rule_id": "co_01",
                        "name": "1-2号联动",
                        "rule": "multi_cam_co_alert",
                        "stream_ids": ["cam_01", "cam_02"],
                        "enabled": True,
                        "params": {"sync_window_sec": 2.5, "cooldown_sec": 10.0},
                    },
                    {
                        "rule_id": "co_02",
                        "name": "备用联动（禁用）",
                        "rule": "multi_cam_co_alert",
                        "stream_ids": ["cam_01", "cam_03"],
                        "enabled": False,
                        "params": {"sync_window_sec": 4.0, "cooldown_sec": 20.0},
                    },
                ]
            },
        )
        assert r2.status_code == 200
        assert len(r2.json()["items"]) == 2
        assert len(app.state.db.list_multi_rules()) == 2

        # 3) 校验输出模式不兼容的推理服务 + 规则组合会被后端 400 拦截
        bad_res = client.post(
            "/api/streams",
            headers={"Accept-Language": "zh-CN"},
            json={
                "stream_id": "cam_bad",
                "name": "不兼容测试流",
                "rtsp_url": "rtsp://127.0.0.1:8554/mock/synthetic_1",
                "enabled": False,
                "inference_service_id": "svc_mock_image",
                "rules": [{"rule": "consecutive_alert", "enabled": True, "params": {}}],
            },
        )
        assert bad_res.status_code == 400
        assert "不兼容" in bad_res.json()["detail"]
