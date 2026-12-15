from __future__ import annotations

from collections.abc import Callable

from conftest import make_frame_packet, make_snapshot
from fastapi.testclient import TestClient

from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.inference import MockJsonDetector
from cv_stream_base.rules import (
    BUILTIN_MULTI_RULE_SPECS,
    ConsecutiveAlertRule,
    MultiStreamRuleConfig,
    RuleCoordinator,
    SlidingWindowCounter,
)


def test_sliding_window_counter_consecutive_and_cooldown() -> None:
    counter = SlidingWindowCounter(min_consecutive=3, window_size=5, min_hits_in_window=3, cooldown_sec=10.0)
    assert counter.record(True, now_mono=1.0) is False
    assert counter.record(True, now_mono=1.1) is False
    assert counter.record(False, now_mono=1.2) is False
    assert counter.record(True, now_mono=1.3) is True
    assert counter.record(True, now_mono=2.0) is False
    assert counter.record(True, now_mono=5.0) is False
    assert counter.record(True, now_mono=12.0) is True


def test_consecutive_alert_rule_with_mock_json_detector() -> None:
    detector = MockJsonDetector({"alert_every_frames": 10, "alert_burst_frames": 4})
    rule = ConsecutiveAlertRule(
        {"min_consecutive_frames": 3, "window_size": 5, "min_hits_in_window": 3, "cooldown_sec": 5.0}
    )

    triggered_frames: list[int] = []
    for fid in range(10, 15):
        res = detector.process(make_frame_packet("cam_01", frame_id=fid, width=320, height=240, capture_ts=float(fid)))
        assert res.alerts == []
        snap = make_snapshot(
            "cam_01", "1号工位", frame_id=fid, mono_ts=100.0 + fid * 0.1, wall_ts=1000.0 + fid, result=res
        )
        alerts = rule.evaluate(snap)
        if alerts:
            assert alerts[0].message_key == "log.biz.rule_consecutive_alert"
            triggered_frames.append(fid)

    assert triggered_frames == [12]


def test_rule_coordinator_cross_camera_sync_and_event_persistence(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db("rules.db")
    hub = make_hub(db=db)
    coordinator = RuleCoordinator(multi_rule_specs=BUILTIN_MULTI_RULE_SPECS, log_hub=hub, db=db)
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

    alert_det = [Detection(bbox=(10, 10, 80, 80), label="No Helmet", score=0.95, is_alert=True)]
    ok_det = [Detection(bbox=(10, 10, 80, 80), label="Normal", score=0.92, is_alert=False)]

    assert coordinator.publish(make_snapshot("cam_01", "1号工位", frame_id=1, mono_ts=10.0, detections=alert_det)) == []
    assert coordinator.publish(make_snapshot("cam_02", "2号工位", frame_id=1, mono_ts=10.5, detections=ok_det)) == []
    assert coordinator.publish(make_snapshot("cam_02", "2号工位", frame_id=2, mono_ts=13.0, detections=alert_det)) == []

    emitted = coordinator.publish(make_snapshot("cam_01", "1号工位", frame_id=2, mono_ts=13.5, detections=alert_det))
    assert len(emitted) == 1
    assert emitted[0].message_key == "log.biz.rule_multi_cam_alert" and emitted[0].level == "ERROR"

    hub.flush()
    assert len(db.query_events(event_type="multi_rule:multi_cam_co_alert")) == 1
    assert isinstance(AlgoResult(detections=alert_det).detections, list)


def test_multi_stream_rules_sqlite_persistence_and_hot_reload_api(make_client: Callable[..., TestClient]) -> None:
    client = make_client(
        db_name="multi_rules.db",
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

    r1 = client.get("/api/streams/rules/multi")
    assert (
        r1.status_code == 200
        and r1.json()["code"] == "OK"
        and len(r1.json()["data"]["items"]) == 1
        and r1.json()["data"]["items"][0]["rule_id"] == "co_init"
    )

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
    assert r2.status_code == 200 and r2.json()["code"] == "OK" and len(r2.json()["data"]["items"]) == 2
    assert len(client.app.state.db.list_multi_rules()) == 2  # type: ignore[union-attr]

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
    assert (
        bad_res.status_code == 400 and bad_res.json()["code"] == "BAD_REQUEST" and "不兼容" in bad_res.json()["message"]
    )
