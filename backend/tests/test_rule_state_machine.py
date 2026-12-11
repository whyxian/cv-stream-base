from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cv_stream_base.config import AppSettings
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.main import create_app
from cv_stream_base.rules import (
    ACTION_SEQUENCE_STATE_MACHINE,
    QC_BRANCH_STATE_MACHINE,
    ActionSequenceRule,
    FrameInferenceSnapshot,
    QcBranchFlowRule,
    RuleStateHub,
    StateMachineSpec,
    StateNodeSpec,
    StateTransitionSpec,
)


def _make_snapshot(
    *,
    stream_id: str = "cam_01",
    frame_id: int = 1,
    mono_ts: float = 100.0,
    wall_ts: float = 1700000000.0,
    label: str | None = None,
) -> FrameInferenceSnapshot:
    dets = [Detection(bbox=(10, 10, 100, 100), label=label, score=0.95)] if label else []
    return FrameInferenceSnapshot(
        stream_id=stream_id,
        stream_name="工位1",
        frame_id=frame_id,
        mono_ts=mono_ts,
        wall_ts=wall_ts,
        result=AlgoResult(detections=dets),
    )


def test_state_machine_spec_linear_and_branch_localization() -> None:
    linear_zh = ACTION_SEQUENCE_STATE_MACHINE.localize("zh-CN")
    linear_en = ACTION_SEQUENCE_STATE_MACHINE.localize("en-US")
    assert linear_zh["is_linear"] is True
    assert len(linear_zh["nodes"]) == 5
    assert [(e["from_id"], e["to_id"]) for e in linear_zh["transitions"]] == [
        ("A", "B"),
        ("B", "C"),
        ("C", "D"),
        ("D", "E"),
    ]
    assert linear_zh["nodes"][0]["label"] != linear_en["nodes"][0]["label"]

    branch_spec = StateMachineSpec(
        nodes=(
            StateNodeSpec(id="A", label_key="api.fsm.step_a", kind="start"),
            StateNodeSpec(id="B", label_key="api.fsm.step_b"),
            StateNodeSpec(id="C1", label_key="api.fsm.step_c"),
            StateNodeSpec(id="C2", label_key="api.fsm.step_d"),
            StateNodeSpec(id="E", label_key="api.fsm.step_e", kind="end"),
        ),
        transitions=(
            StateTransitionSpec(from_id="A", to_id="B", kind="forward"),
            StateTransitionSpec(from_id="B", to_id="C1", kind="branch"),
            StateTransitionSpec(from_id="B", to_id="C2", kind="branch"),
            StateTransitionSpec(from_id="C1", to_id="E", kind="forward"),
            StateTransitionSpec(from_id="C2", to_id="B", kind="rollback"),
        ),
    )
    assert branch_spec.is_linear() is False
    localized = branch_spec.localize("zh-CN")
    assert localized["is_linear"] is False
    assert any(e["kind"] == "rollback" for e in localized["transitions"])


def test_action_sequence_rule_progression_timeout_and_cycle_count() -> None:
    rule = ActionSequenceRule(
        {
            "step_labels": "step_a,step_b,step_c,step_d,step_e",
            "step_timeout_sec": 5.0,
            "demo_step_interval_sec": 0.0,
            "voice_enabled": True,
        }
    )

    # 1) 首帧进入 A，未检测到下一步时停留在 A
    alerts = rule.evaluate(_make_snapshot(frame_id=1, mono_ts=10.0))
    assert alerts == []
    snap = rule.get_state_snapshot()
    assert snap is not None
    assert snap.current_state == "A"
    assert snap.visited_states == ["A"]
    assert snap.status == "active"

    # 2) 在 A 停留超过 step_timeout_sec -> 标红 fault 并产出带语音的告警
    alerts = rule.evaluate(_make_snapshot(frame_id=2, mono_ts=16.0))
    assert len(alerts) == 1
    assert alerts[0].message_key == "log.biz.rule_step_timeout"
    assert alerts[0].voice is not None
    assert alerts[0].voice.text_key == "log.voice.rule_step_timeout"
    snap = rule.get_state_snapshot()
    assert snap is not None and snap.status == "fault"

    # 3) 依次检测到 step_b -> step_c -> step_d -> step_e -> step_a 完成一个周期
    for idx, (lbl, expected_state) in enumerate(
        [("step_b", "B"), ("step_c", "C"), ("step_d", "D"), ("step_e", "E")],
        start=3,
    ):
        rule.evaluate(_make_snapshot(frame_id=idx, mono_ts=20.0 + idx, label=lbl))
        cur = rule.get_state_snapshot()
        assert cur is not None
        assert cur.current_state == expected_state

    end_snap = rule.get_state_snapshot()
    assert end_snap is not None and end_snap.status == "completed"

    rule.evaluate(_make_snapshot(frame_id=10, mono_ts=30.0, label="step_a"))
    next_cycle = rule.get_state_snapshot()
    assert next_cycle is not None
    assert next_cycle.current_state == "A"
    assert next_cycle.cycle_count == 1


def test_rule_state_hub_dedup_and_api_endpoint(tmp_path: Path) -> None:
    hub = RuleStateHub()
    rule = ActionSequenceRule({"demo_step_interval_sec": 0.0})
    rule.evaluate(_make_snapshot(frame_id=1, mono_ts=10.0))
    snap1 = rule.get_state_snapshot()
    assert snap1 is not None

    # 相同指纹只广播一次，状态变化后再次广播
    assert hub.publish(snap1) is True
    rule.evaluate(_make_snapshot(frame_id=2, mono_ts=11.0))
    snap2 = rule.get_state_snapshot()
    assert snap2 is not None
    assert hub.publish(snap2) is False

    rule.evaluate(_make_snapshot(frame_id=3, mono_ts=12.0, label="step_b"))
    snap3 = rule.get_state_snapshot()
    assert snap3 is not None
    assert hub.publish(snap3) is True
    assert len(hub.list_snapshots(stream_id="cam_01")) == 1

    # 同流绑定两条同名规则时，按 binding_index 独立保存互不覆盖
    rule_b = ActionSequenceRule({"demo_step_interval_sec": 0.0})
    rule_b.evaluate(_make_snapshot(frame_id=3, mono_ts=12.0))
    snap_b = rule_b.get_state_snapshot()
    assert snap_b is not None
    snap_b.binding_index = 1
    assert hub.publish(snap_b) is True
    all_cam1 = hub.list_snapshots(stream_id="cam_01")
    assert len(all_cam1) == 2
    assert {s["state_key"] for s in all_cam1} == {
        "single:cam_01:action_sequence:0",
        "single:cam_01:action_sequence:1",
    }

    hub.clear_owner("single", "cam_01")
    assert hub.list_snapshots() == []

    # 验证 /api/streams/meta 暴露 action_sequence 状态机拓扑及 /api/streams/rules/states 接口可用
    cfg = AppSettings()
    cfg.storage.db_path = str(tmp_path / "test.db")
    cfg.logging.root_dir = str(tmp_path / "logs")
    app = create_app(cfg, auto_start_streams=False)
    with TestClient(app) as client:
        meta_resp = client.get("/api/streams/meta")
        assert meta_resp.status_code == 200
        single_rules = meta_resp.json()["single_rules"]
        action_rule = next(r for r in single_rules if r["name"] == "action_sequence")
        assert action_rule["state_machine"]["is_linear"] is True
        assert len(action_rule["state_machine"]["nodes"]) == 5

        states_resp = client.get("/api/streams/rules/states")
        assert states_resp.status_code == 200
        assert states_resp.json() == {"items": []}

        # 验证同一摄像头重复绑定相同的单流规则会被后端校验拒绝（400）
        dup_resp = client.post(
            "/api/streams",
            json={
                "stream_id": "cam_dup",
                "name": "重复规则测试",
                "rtsp_url": "rtsp://127.0.0.1:8554/dup",
                "enabled": False,
                "inference_service_id": "svc_mock_json",
                "rules": [
                    {"rule": "action_sequence", "enabled": True, "params": {}},
                    {"rule": "action_sequence", "enabled": True, "params": {}},
                ],
            },
        )
        assert dup_resp.status_code == 400

        # 验证相同摄像头组合重复绑定同一跨摄像头联动规则会被后端校验拒绝（400）
        dup_multi_resp = client.put(
            "/api/streams/rules/multi",
            json={
                "items": [
                    {
                        "rule_id": "co_01",
                        "name": "联动1",
                        "rule": "multi_cam_co_alert",
                        "stream_ids": ["cam_01", "cam_02"],
                        "enabled": True,
                        "params": {},
                    },
                    {
                        "rule_id": "co_02",
                        "name": "联动2",
                        "rule": "multi_cam_co_alert",
                        "stream_ids": ["cam_02", "cam_01"],
                        "enabled": True,
                        "params": {},
                    },
                ]
            },
        )
        assert dup_multi_resp.status_code == 400


def test_qc_branch_flow_rule_cycles_through_pass_rollback_and_scrap() -> None:
    assert QC_BRANCH_STATE_MACHINE.is_linear() is False
    rule = QcBranchFlowRule({"demo_step_interval_sec": 1.0, "voice_enabled": True})

    seen_states: list[str] = []
    scrap_alerts = 0
    for step in range(15):
        alerts = rule.evaluate(_make_snapshot(frame_id=step + 1, mono_ts=10.0 + step * 1.1))
        scrap_alerts += sum(1 for a in alerts if a.message_key == "log.biz.rule_qc_scrap")
        snap = rule.get_state_snapshot()
        assert snap is not None
        seen_states.append(snap.current_state)

    # 覆盖直通(C1->D1)、返工回退(C2->B)与报废剔除(D2)全部分支节点
    assert {"A", "B", "C1", "C2", "D1", "D2"}.issubset(set(seen_states))
    assert scrap_alerts >= 1
