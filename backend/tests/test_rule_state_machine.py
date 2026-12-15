from __future__ import annotations

from collections.abc import Callable

from conftest import make_snapshot
from fastapi.testclient import TestClient

from cv_stream_base.rules import (
    ACTION_SEQUENCE_STATE_MACHINE,
    QC_BRANCH_STATE_MACHINE,
    ActionSequenceRule,
    QcBranchFlowRule,
    RuleStateHub,
    StateMachineSpec,
    StateNodeSpec,
    StateTransitionSpec,
)


def test_state_machine_spec_linear_and_branch_localization() -> None:
    linear_zh = ACTION_SEQUENCE_STATE_MACHINE.localize("zh-CN")
    linear_en = ACTION_SEQUENCE_STATE_MACHINE.localize("en-US")
    assert linear_zh["is_linear"] is True and len(linear_zh["nodes"]) == 5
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

    assert rule.evaluate(make_snapshot(frame_id=1, mono_ts=10.0)) == []
    snap = rule.get_state_snapshot()
    assert snap is not None and snap.current_state == "A" and snap.visited_states == ["A"] and snap.status == "active"

    alerts = rule.evaluate(make_snapshot(frame_id=2, mono_ts=16.0))
    assert len(alerts) == 1 and alerts[0].message_key == "log.biz.rule_step_timeout"
    voice = alerts[0].voice
    assert voice is not None and voice.text_key == "log.voice.rule_step_timeout"
    snap = rule.get_state_snapshot()
    assert snap is not None and snap.status == "fault"

    for idx, (lbl, expected_state) in enumerate(
        [("step_b", "B"), ("step_c", "C"), ("step_d", "D"), ("step_e", "E")], start=3
    ):
        rule.evaluate(make_snapshot(frame_id=idx, mono_ts=20.0 + idx, label=lbl))
        cur = rule.get_state_snapshot()
        assert cur is not None and cur.current_state == expected_state

    end_snap = rule.get_state_snapshot()
    assert end_snap is not None and end_snap.status == "completed"

    rule.evaluate(make_snapshot(frame_id=10, mono_ts=30.0, label="step_a"))
    next_cycle = rule.get_state_snapshot()
    assert next_cycle is not None and next_cycle.current_state == "A" and next_cycle.cycle_count == 1


def test_rule_state_hub_dedup_and_api_endpoint(make_client: Callable[..., TestClient]) -> None:
    hub = RuleStateHub()
    rule = ActionSequenceRule({"demo_step_interval_sec": 0.0})
    rule.evaluate(make_snapshot(frame_id=1, mono_ts=10.0))
    snap1 = rule.get_state_snapshot()
    assert snap1 is not None and hub.publish(snap1) is True

    rule.evaluate(make_snapshot(frame_id=2, mono_ts=11.0))
    snap2 = rule.get_state_snapshot()
    assert snap2 is not None and hub.publish(snap2) is False

    rule.evaluate(make_snapshot(frame_id=3, mono_ts=12.0, label="step_b"))
    snap3 = rule.get_state_snapshot()
    assert snap3 is not None and hub.publish(snap3) is True
    assert len(hub.list_snapshots(stream_id="cam_01")) == 1

    rule_b = ActionSequenceRule({"demo_step_interval_sec": 0.0})
    rule_b.evaluate(make_snapshot(frame_id=3, mono_ts=12.0))
    snap_b = rule_b.get_state_snapshot()
    assert snap_b is not None
    snap_b.binding_index = 1
    assert hub.publish(snap_b) is True
    all_cam1 = hub.list_snapshots(stream_id="cam_01")
    assert len(all_cam1) == 2
    assert {s["state_key"] for s in all_cam1} == {"single:cam_01:action_sequence:0", "single:cam_01:action_sequence:1"}

    hub.clear_owner("single", "cam_01")
    assert hub.list_snapshots() == []

    client = make_client()
    meta_resp = client.get("/api/streams/meta")
    assert meta_resp.status_code == 200 and meta_resp.json()["code"] == "OK"
    action_rule = next(r for r in meta_resp.json()["data"]["single_rules"] if r["name"] == "action_sequence")
    assert action_rule["state_machine"]["is_linear"] is True and len(action_rule["state_machine"]["nodes"]) == 5

    states_resp = client.get("/api/streams/rules/states")
    assert states_resp.status_code == 200 and states_resp.json()["data"] == {"items": []}

    dup_resp = client.post(
        "/api/streams",
        json={
            "stream_id": "cam_dup",
            "name": "重复规则测试",
            "rtsp_url": "rtsp://127.0.0.1:8554/dup",
            "enabled": False,
            "inference_service_id": "svc_mock_json",
            "rules": [{"rule": "action_sequence", "enabled": True, "params": {}}] * 2,
        },
    )
    assert dup_resp.status_code == 400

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
        alerts = rule.evaluate(make_snapshot(frame_id=step + 1, mono_ts=10.0 + step * 1.1))
        scrap_alerts += sum(1 for a in alerts if a.message_key == "log.biz.rule_qc_scrap")
        snap = rule.get_state_snapshot()
        assert snap is not None
        seen_states.append(snap.current_state)

    assert {"A", "B", "C1", "C2", "D1", "D2"}.issubset(set(seen_states))
    assert scrap_alerts >= 1
