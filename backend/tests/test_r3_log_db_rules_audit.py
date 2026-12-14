from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import make_service_cfg, make_snapshot, make_stream_cfg
from pydantic import ValidationError

from cv_stream_base.config import MultiStreamRuleConfig
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.logging.sanitizer import sanitize_text, sanitize_value
from cv_stream_base.core.pipeline.models import AlgoAlert
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.rules import BUILTIN_MULTI_RULE_SPECS, RuleCoordinator
from cv_stream_base.rules.builtin_single import ActionSequenceParams, ActionSequenceRule, ConsecutiveAlertParams
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleSpec
from cv_stream_base.rules.state_machine import (
    RuleStateHub,
    RuleStateSnapshot,
    StateMachineSpec,
    StateNodeSpec,
    StateTransitionSpec,
)


def test_sanitizer_redacts_expanded_keys_and_auth_headers() -> None:
    payload = {
        "api_token": "tok_123",
        "auth_token": "tok_456",
        "bearer_token": "tok_789",
        "proxy_authorization": "Basic dXNlcjpwYXNz",
        "session_cookie": "sid=abc",
        "safe_field": "camera-01",
    }
    cleaned = sanitize_value(payload)
    for k in ("api_token", "auth_token", "bearer_token", "proxy_authorization", "session_cookie"):
        assert cleaned[k] == "***"
    assert cleaned["safe_field"] == "camera-01"

    tb = (
        "HTTPError: 401 Unauthorized\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret\n"
        "Proxy-Authorization: Basic dXNlcjpwYXNz\n"
        "Header={'Authorization': 'Bearer inline_tok'}\n"
        "Bearer standalone_tok\nBasic configuration failed"
    )
    sanitized = sanitize_text(tb)
    for secret in ("eyJhbGciOiJIUzI1NiJ9.secret", "dXNlcjpwYXNz", "inline_tok", "standalone_tok"):
        assert secret not in sanitized
    assert "Authorization: Bearer ***" in sanitized
    assert "Proxy-Authorization: Basic ***" in sanitized
    assert "Basic configuration failed" in sanitized


def test_hub_dedup_includes_level_and_utc_ts_and_jsonl_fallback(make_hub: Callable[..., LogHub]) -> None:
    hub = make_hub(dedup_window_sec=60.0)
    w = hub.emit_biz("WARNING", "rules", "检测异常", stream_id="cam_01", code=ErrorCode.ALGO_TIMEOUT)
    e = hub.emit_biz("ERROR", "rules", "检测异常", stream_id="cam_01", code=ErrorCode.ALGO_TIMEOUT)
    assert w is not None and e is not None and e.level == "ERROR"
    assert datetime.fromisoformat(e.ts).utcoffset() == timedelta(0)

    (hub.biz_dir / "README.log").write_text("ignore", encoding="utf-8")
    (hub.biz_dir / "corrupt.jsonl").write_text("{bad", encoding="utf-8")
    (hub.biz_dir / "2026-99-99.log").write_text("invalid-date", encoding="utf-8")
    assert all(len(d) == 10 and d != "2026-99-99" for d in hub.list_biz_log_dates())

    hub.emit_biz("ERROR", "rules", "目标错误", stream_id="cam_01", code=ErrorCode.RTSP_READ_TIMEOUT, deduplicate=False)
    for i in range(5):
        hub.emit_biz("INFO", "rules", f"普通消息 {i}", stream_id="cam_01", deduplicate=False)
    hub.flush()

    matched = hub.search_biz_logs(error_code=str(ErrorCode.RTSP_READ_TIMEOUT), limit=1)
    assert len(matched) == 1 and matched[0].error_code == str(ErrorCode.RTSP_READ_TIMEOUT)

    old_file = hub.biz_dir / f"{(datetime.now(UTC) - timedelta(days=30)).strftime('%Y-%m-%d')}.log"
    old_file.write_text("old", encoding="utf-8")
    hub.cleanup_expired_logs()
    assert not old_file.exists()

    hub.close()
    assert hub._writer_exited.is_set()


def test_database_indexes_corrupt_detail_and_close_race(
    make_db: Callable[..., AppDatabase], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_db("audit.db")
    rows = db._conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='events'").fetchall()
    idx_names = {r["name"] for r in rows}
    assert {"idx_events_stream_ts", "idx_events_type_ts"}.issubset(idx_names)

    with db._lock, db._conn:
        db._conn.execute(
            "INSERT INTO events (id, ts, stream_id, event_type, level, summary, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("bad_evt", datetime.now(UTC).isoformat(), "cam_01", "test", "WARNING", "bad json row", "{broken"),
        )
    events = db.query_events(stream_id="cam_01")
    assert len(events) == 1 and events[0]["detail"] == {}

    assert db.seed_streams_if_empty([make_stream_cfg("cam_ok", name="OK", rtsp_url="rtsp://127.0.0.1/a")]) == 1
    assert db.seed_inference_services_if_empty([make_service_cfg("svc_1", name="S1")]) == 1
    assert db.seed_multi_rules_if_empty([]) == 0

    orig_connect = sqlite3.connect

    def _closing_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = orig_connect(*args, **kwargs)
        db._closed = True
        return conn

    exc_holder: list[BaseException] = []
    monkeypatch.setattr(sqlite3, "connect", _closing_connect)

    def _worker() -> None:
        try:
            db._get_read_conn()
        except BaseException as exc:
            exc_holder.append(exc)

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=5.0)
    assert len(exc_holder) == 1 and isinstance(exc_holder[0], sqlite3.ProgrammingError)
    assert t.ident not in db._read_conns


def test_coordinator_validation_stream_id_propagation_and_per_rule_lock(make_hub: Callable[..., LogHub]) -> None:
    hub = make_hub()
    coord = RuleCoordinator(multi_rule_specs=BUILTIN_MULTI_RULE_SPECS, log_hub=hub)
    with pytest.raises(ValueError, match="at least 2"):
        coord.validate_configs(
            [
                MultiStreamRuleConfig(
                    rule_id="m1", name="M1", rule="multi_cam_co_alert", stream_ids=["cam_1", "cam_1", ""]
                )
            ]
        )

    concurrency_state = {"active": 0, "max_active": 0}

    class _ConcurrentCheckRule:
        def __init__(self, params: dict[str, Any]) -> None:
            self._params = params

        def evaluate(
            self, snapshots: dict[str, FrameInferenceSnapshot], *, trigger_stream_id: str, stream_ids: list[str]
        ) -> list[AlgoAlert]:
            concurrency_state["active"] += 1
            concurrency_state["max_active"] = max(concurrency_state["max_active"], concurrency_state["active"])
            time.sleep(0.01)
            concurrency_state["active"] -= 1
            return [AlgoAlert(message="multi alert", level="WARNING", detail={"trigger": trigger_stream_id})]

        def reset(self) -> None:
            return None

    spec = RuleSpec(
        name="concurrent_probe",
        label_key="api.rule.multi_cam_co_alert_label",
        description_key="api.rule.multi_cam_co_alert_desc",
        scope="multi",
        supported_modes=("json",),
        params_model=ConsecutiveAlertParams,
        factory=_ConcurrentCheckRule,
    )
    coord2 = RuleCoordinator(multi_rule_specs={"concurrent_probe": spec}, log_hub=hub)
    coord2.configure(
        [MultiStreamRuleConfig(rule_id="probe_1", name="Probe", rule="concurrent_probe", stream_ids=["cam_a", "cam_b"])]
    )

    threads = [
        threading.Thread(
            target=lambda sid=s: coord2.publish(make_snapshot(sid, sid, mono_ts=time.monotonic(), wall_ts=time.time()))
        )
        for s in ("cam_a", "cam_b")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert concurrency_state["max_active"] == 1
    recent = hub.get_recent_biz_logs(stream_id="cam_a")
    assert len(recent) >= 1 and recent[0].stream_id == "cam_a"


def test_state_machine_is_linear_and_hub_ordered_broadcast() -> None:
    nodes_ab = (StateNodeSpec(id="A", label_key="k1", kind="start"), StateNodeSpec(id="B", label_key="k2", kind="end"))
    assert StateMachineSpec(nodes=nodes_ab).is_linear() is True
    assert (
        StateMachineSpec(
            nodes=(
                StateNodeSpec(id="A", label_key="k1"),
                StateNodeSpec(id="B", label_key="k2"),
                StateNodeSpec(id="C", label_key="k3"),
                StateNodeSpec(id="D", label_key="k4"),
            ),
            transitions=(StateTransitionSpec(from_id="A", to_id="B"), StateTransitionSpec(from_id="C", to_id="D")),
        ).is_linear()
        is False
    )
    assert (
        StateMachineSpec(
            nodes=nodes_ab,
            transitions=(StateTransitionSpec(from_id="A", to_id="B"), StateTransitionSpec(from_id="B", to_id="A")),
        ).is_linear()
        is False
    )
    assert (
        StateMachineSpec(
            nodes=(StateNodeSpec(id="A", label_key="k1"),),
            transitions=(StateTransitionSpec(from_id="A", to_id="A"),),
        ).is_linear()
        is False
    )

    async def _verify_order() -> list[str]:
        state_hub = RuleStateHub()
        q = state_hub.subscribe(asyncio.get_running_loop())
        state_hub.publish(
            RuleStateSnapshot(
                scope="single",
                owner_id="cam_01",
                rule_name="action_sequence",
                rule_label_key="api.rule.action_sequence_label",
                stream_ids=["cam_01"],
                current_state="A",
                visited_states=["A"],
            )
        )
        state_hub.clear_owner("single", "cam_01")
        await asyncio.sleep(0)
        return [q.get_nowait().event_type, q.get_nowait().event_type]

    assert asyncio.run(_verify_order()) == ["rule_state", "rule_state_snapshot"]


def test_action_sequence_completed_no_fault_and_param_validators() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        ActionSequenceParams(step_labels="a,b,c,d,a")
    with pytest.raises(ValidationError, match="min_hits_in_window"):
        ConsecutiveAlertParams(window_size=4, min_hits_in_window=5, min_consecutive_frames=2)
    with pytest.raises(ValidationError, match="min_consecutive_frames"):
        ConsecutiveAlertParams(window_size=4, min_hits_in_window=3, min_consecutive_frames=5)

    rule = ActionSequenceRule(
        {"step_labels": "step_a,step_b,step_c,step_d,step_e", "step_timeout_sec": 2.0, "demo_step_interval_sec": 0.0}
    )
    for i, lbl in enumerate(("step_a", "step_b", "step_c", "step_d", "step_e"), start=1):
        rule.evaluate(make_snapshot(frame_id=i, mono_ts=float(i), wall_ts=float(i), label=lbl))
    snap_e = rule.get_state_snapshot()
    assert snap_e is not None and snap_e.current_state == "E" and snap_e.status == "completed"

    assert rule.evaluate(make_snapshot(frame_id=20, mono_ts=20.0, wall_ts=20.0)) == []
    snap_after = rule.get_state_snapshot()
    assert snap_after is not None and snap_after.status == "completed"
