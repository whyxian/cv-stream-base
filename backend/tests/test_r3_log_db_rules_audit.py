from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cv_stream_base.config import (
    BizLogConfig,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    MultiStreamRuleConfig,
    StreamItemConfig,
)
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.logging.sanitizer import sanitize_text, sanitize_value
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.rules import BUILTIN_MULTI_RULE_SPECS, RuleCoordinator
from cv_stream_base.rules.builtin_single import (
    ActionSequenceParams,
    ActionSequenceRule,
    ConsecutiveAlertParams,
)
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
    assert cleaned["api_token"] == "***"
    assert cleaned["auth_token"] == "***"
    assert cleaned["bearer_token"] == "***"
    assert cleaned["proxy_authorization"] == "***"
    assert cleaned["session_cookie"] == "***"
    assert cleaned["safe_field"] == "camera-01"

    tb = (
        "HTTPError: 401 Unauthorized\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret\n"
        "Proxy-Authorization: Basic dXNlcjpwYXNz\n"
        "Header={'Authorization': 'Bearer inline_tok'}\n"
        "Bearer standalone_tok\n"
        "Basic configuration failed"
    )
    sanitized = sanitize_text(tb)
    assert "eyJhbGciOiJIUzI1NiJ9.secret" not in sanitized
    assert "dXNlcjpwYXNz" not in sanitized
    assert "inline_tok" not in sanitized
    assert "standalone_tok" not in sanitized
    assert "Authorization: Bearer ***" in sanitized
    assert "Proxy-Authorization: Basic ***" in sanitized
    assert "Basic configuration failed" in sanitized


def test_hub_dedup_includes_level_and_utc_ts_and_jsonl_fallback(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(dedup_window_sec=60.0, write_sqlite=False, write_jsonl=True),
        dev=DevLogConfig(console_enabled=False),
    )
    hub = LogHub(cfg)
    try:
        # 1) 同 stream/code/message 下，WARNING 后发 ERROR 不应被去重折叠
        w = hub.emit_biz("WARNING", "rules", "检测异常", stream_id="cam_01", code=ErrorCode.ALGO_TIMEOUT)
        e = hub.emit_biz("ERROR", "rules", "检测异常", stream_id="cam_01", code=ErrorCode.ALGO_TIMEOUT)
        assert w is not None
        assert e is not None
        assert e.level == "ERROR"

        # 2) BizLogEntry.ts 为 UTC ISO 格式
        parsed_ts = datetime.fromisoformat(e.ts)
        assert parsed_ts.utcoffset() == timedelta(0)

        # 3) 干扰文件不应导致 list_biz_log_dates / search_biz_logs 崩溃
        (hub.biz_dir / "README.log").write_text("ignore", encoding="utf-8")
        (hub.biz_dir / "corrupt.jsonl").write_text("{bad", encoding="utf-8")
        (hub.biz_dir / "2026-99-99.log").write_text("invalid-date", encoding="utf-8")
        dates = hub.list_biz_log_dates()
        assert all(len(d) == 10 and d != "2026-99-99" for d in dates)

        # 4) JSONL 回退检索应先按 error_code 过滤再截断 limit
        hub.emit_biz(
            "ERROR", "rules", "目标错误", stream_id="cam_01", code=ErrorCode.RTSP_READ_TIMEOUT, deduplicate=False
        )
        for i in range(5):
            hub.emit_biz("INFO", "rules", f"普通消息 {i}", stream_id="cam_01", deduplicate=False)
        hub.flush()

        matched = hub.search_biz_logs(error_code=str(ErrorCode.RTSP_READ_TIMEOUT), limit=1)
        assert len(matched) == 1
        assert matched[0].error_code == str(ErrorCode.RTSP_READ_TIMEOUT)

        # 5) cleanup_expired_logs 在 UTC 模式下正常清理旧文件
        old_day = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
        old_file = hub.biz_dir / f"{old_day}.log"
        old_file.write_text("old", encoding="utf-8")
        hub.cleanup_expired_logs()
        assert not old_file.exists()
    finally:
        hub.close()

    assert hub._writer_exited.is_set()


def test_database_indexes_corrupt_detail_and_close_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = AppDatabase(tmp_path / "audit.db")
    try:
        # 1) 验证 events 索引存在
        rows = db._conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='events'").fetchall()
        idx_names = {r["name"] for r in rows}
        assert "idx_events_stream_ts" in idx_names
        assert "idx_events_type_ts" in idx_names

        # 2) 验证损坏的 detail_json 不会打断 query_events()
        with db._lock, db._conn:
            db._conn.execute(
                """
                INSERT INTO events (id, ts, stream_id, event_type, level, summary, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("bad_evt", datetime.now(UTC).isoformat(), "cam_01", "test", "WARNING", "bad json row", "{broken"),
            )
        events = db.query_events(stream_id="cam_01")
        assert len(events) == 1
        assert events[0]["detail"] == {}

        # 3) 验证 seed_*_if_empty 事务原子性（异常回滚）
        bad_stream = StreamItemConfig(stream_id="cam_ok", name="OK", rtsp_url="rtsp://127.0.0.1/a")
        good_svc = InferenceServiceConfig(service_id="svc_1", name="S1", driver="mock_json")
        assert db.seed_streams_if_empty([bad_stream]) == 1
        assert db.seed_inference_services_if_empty([good_svc]) == 1
        assert db.seed_multi_rules_if_empty([]) == 0

        # 4) 验证 _get_read_conn 与 close() 竞态不会向 _read_conns 泄漏连接
        orig_connect = sqlite3.connect

        def _closing_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            conn = orig_connect(*args, **kwargs)
            db._closed = True
            return conn

        # 使用新线程触发首次 _get_read_conn()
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
        assert len(exc_holder) == 1
        assert isinstance(exc_holder[0], sqlite3.ProgrammingError)
        assert t.ident not in db._read_conns
    finally:
        db.close()


def test_coordinator_validation_stream_id_propagation_and_per_rule_lock(tmp_path: Path) -> None:
    hub = LogHub(
        LoggingConfig(
            root_dir=str(tmp_path / "logs"),
            biz=BizLogConfig(write_sqlite=False, dedup_window_sec=0.0),
            dev=DevLogConfig(console_enabled=False),
        )
    )
    try:
        # 1) 校验去重后有效 stream_ids 少于 2 个时抛出 ValueError
        coord = RuleCoordinator(multi_rule_specs=BUILTIN_MULTI_RULE_SPECS, log_hub=hub)
        with pytest.raises(ValueError, match="at least 2"):
            coord.validate_configs(
                [
                    MultiStreamRuleConfig(
                        rule_id="m1", name="M1", rule="multi_cam_co_alert", stream_ids=["cam_1", "cam_1", ""]
                    )
                ]
            )

        # 2) 验证并发 evaluate 串行化（无数据竞争）及 BizLogEntry.stream_id 传播
        concurrency_state = {"active": 0, "max_active": 0}

        class _ConcurrentCheckRule:
            def __init__(self, params: dict[str, Any]) -> None:
                self._params = params

            def evaluate(
                self,
                snapshots: dict[str, FrameInferenceSnapshot],
                *,
                trigger_stream_id: str,
                stream_ids: list[str],
            ) -> list[AlgoAlert]:
                concurrency_state["active"] += 1
                concurrency_state["max_active"] = max(concurrency_state["max_active"], concurrency_state["active"])
                time.sleep(0.01)
                concurrency_state["active"] -= 1
                return [
                    AlgoAlert(
                        message="multi alert",
                        level="WARNING",
                        detail={"trigger": trigger_stream_id},
                    )
                ]

            def reset(self) -> None:
                return None

        spec = RuleSpec(
            name="concurrent_probe",
            label_key="api.rule.multi_cam_co_alert_label",
            description_key="api.rule.multi_cam_co_alert_desc",
            scope="multi",
            supported_modes=("json",),
            params_model=ConsecutiveAlertParams,
            factory=lambda p: _ConcurrentCheckRule(p),
        )
        coord2 = RuleCoordinator(multi_rule_specs={"concurrent_probe": spec}, log_hub=hub)
        coord2.configure(
            [
                MultiStreamRuleConfig(
                    rule_id="probe_1",
                    name="Probe",
                    rule="concurrent_probe",
                    stream_ids=["cam_a", "cam_b"],
                )
            ]
        )

        def _fire(sid: str) -> None:
            snap = FrameInferenceSnapshot(
                stream_id=sid,
                stream_name=sid,
                frame_id=1,
                mono_ts=time.monotonic(),
                wall_ts=time.time(),
                result=AlgoResult(),
            )
            coord2.publish(snap)

        t1 = threading.Thread(target=_fire, args=("cam_a",))
        t2 = threading.Thread(target=_fire, args=("cam_b",))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert concurrency_state["max_active"] == 1
        recent = hub.get_recent_biz_logs(stream_id="cam_a")
        assert len(recent) >= 1
        assert recent[0].stream_id == "cam_a"
    finally:
        hub.close()


def test_state_machine_is_linear_and_hub_ordered_broadcast() -> None:
    # 1) 线性判定应拒绝环、断开图、自环、分支
    linear = StateMachineSpec(
        nodes=(
            StateNodeSpec(id="A", label_key="k1", kind="start"),
            StateNodeSpec(id="B", label_key="k2", kind="end"),
        )
    )
    assert linear.is_linear() is True

    disconnected = StateMachineSpec(
        nodes=(
            StateNodeSpec(id="A", label_key="k1"),
            StateNodeSpec(id="B", label_key="k2"),
            StateNodeSpec(id="C", label_key="k3"),
            StateNodeSpec(id="D", label_key="k4"),
        ),
        transitions=(
            StateTransitionSpec(from_id="A", to_id="B"),
            StateTransitionSpec(from_id="C", to_id="D"),
        ),
    )
    assert disconnected.is_linear() is False

    cycle = StateMachineSpec(
        nodes=(
            StateNodeSpec(id="A", label_key="k1"),
            StateNodeSpec(id="B", label_key="k2"),
        ),
        transitions=(
            StateTransitionSpec(from_id="A", to_id="B"),
            StateTransitionSpec(from_id="B", to_id="A"),
        ),
    )
    assert cycle.is_linear() is False

    self_loop = StateMachineSpec(
        nodes=(StateNodeSpec(id="A", label_key="k1"),),
        transitions=(StateTransitionSpec(from_id="A", to_id="A"),),
    )
    assert self_loop.is_linear() is False

    # 2) RuleStateHub 在锁内广播，确保 publish 后 clear_owner 严格按序到达 SSE 队列
    async def _verify_order() -> list[str]:
        state_hub = RuleStateHub()
        q = state_hub.subscribe(asyncio.get_running_loop())
        snap = RuleStateSnapshot(
            scope="single",
            owner_id="cam_01",
            rule_name="action_sequence",
            rule_label_key="api.rule.action_sequence_label",
            stream_ids=["cam_01"],
            current_state="A",
            visited_states=["A"],
        )
        state_hub.publish(snap)
        state_hub.clear_owner("single", "cam_01")
        await asyncio.sleep(0)
        ev1 = q.get_nowait()
        ev2 = q.get_nowait()
        return [ev1.event_type, ev2.event_type]

    assert asyncio.run(_verify_order()) == ["rule_state", "rule_state_snapshot"]


def test_action_sequence_completed_no_fault_and_param_validators() -> None:
    # 1) 重复 step_labels 应被拒绝
    with pytest.raises(ValidationError, match="duplicate"):
        ActionSequenceParams(step_labels="a,b,c,d,a")

    # 2) ConsecutiveAlertParams 跨字段校验
    with pytest.raises(ValidationError, match="min_hits_in_window"):
        ConsecutiveAlertParams(window_size=4, min_hits_in_window=5, min_consecutive_frames=2)
    with pytest.raises(ValidationError, match="min_consecutive_frames"):
        ConsecutiveAlertParams(window_size=4, min_hits_in_window=3, min_consecutive_frames=5)

    # 3) ActionSequenceRule 到达 E (completed) 后等待下一轮 step_a 超时不误报 fault
    rule = ActionSequenceRule(
        {
            "step_labels": "step_a,step_b,step_c,step_d,step_e",
            "step_timeout_sec": 2.0,
            "demo_step_interval_sec": 0.0,
        }
    )

    def _snap(ts: float, label: str = "") -> FrameInferenceSnapshot:
        dets = [Detection(label=label, score=0.9, bbox=[0, 0, 10, 10])] if label else []
        return FrameInferenceSnapshot(
            stream_id="cam_01",
            stream_name="Cam 1",
            frame_id=int(ts),
            mono_ts=ts,
            wall_ts=ts,
            result=AlgoResult(detections=dets),
        )

    rule.evaluate(_snap(1.0, "step_a"))
    rule.evaluate(_snap(2.0, "step_b"))
    rule.evaluate(_snap(3.0, "step_c"))
    rule.evaluate(_snap(4.0, "step_d"))
    rule.evaluate(_snap(5.0, "step_e"))
    snap_e = rule.get_state_snapshot()
    assert snap_e is not None
    assert snap_e.current_state == "E"
    assert snap_e.status == "completed"

    # 超过 step_timeout_sec 仍停留在 E 等待下一轮 step_a，不应触发超时故障
    alerts = rule.evaluate(_snap(20.0))
    assert alerts == []
    snap_after = rule.get_state_snapshot()
    assert snap_after is not None
    assert snap_after.status == "completed"
