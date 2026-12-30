from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

demos = pytest.importorskip("cv_stream_base.demos")

from cv_stream_base.config import AppSettings, LoggingConfig, MultiStreamRuleConfig, StorageConfig  # noqa: E402
from cv_stream_base.core.ingest import FramePacket  # noqa: E402
from cv_stream_base.core.pipeline.models import AlgoResult, Detection  # noqa: E402
from cv_stream_base.core.storage import AppDatabase  # noqa: E402
from cv_stream_base.main import create_app  # noqa: E402
from cv_stream_base.rules import RuleCoordinator, RuleStateHub  # noqa: E402
from cv_stream_base.rules.builtin_single import ActionSequenceRule, QcBranchFlowRule  # noqa: E402
from cv_stream_base.rules.models import FrameInferenceSnapshot  # noqa: E402


def _make_packet(frame_id: int) -> FramePacket:
    image = np.zeros((360, 640, 3), dtype=np.uint8)
    return FramePacket(
        image=image,
        stream_id="cam_test",
        frame_id=frame_id,
        capture_ts=100.0 + frame_id * 0.1,
        original_size=(640, 360),
    )


def test_demo_safety_fence_and_surface_defect_drivers() -> None:
    safety = demos.DemoSafetyFenceDetector({"alert_every_frames": 10, "alert_burst_frames": 3})
    normal_res = safety.process(_make_packet(5))
    alert_res = safety.process(_make_packet(10))
    assert not normal_res.extra["has_alert"]
    assert alert_res.extra["has_alert"]
    assert alert_res.extra["polygons"][0]["alert"] is True
    assert alert_res.extra["demo_badge"] == "DEMO · JSON + ROI"

    defect = demos.DemoSurfaceDefectDetector({"defect_interval_frames": 10})
    d_res = defect.process(_make_packet(10))
    assert d_res.rendered_image is not None
    assert d_res.extra["has_defect"] is True
    assert "defect_box" in d_res.extra


def test_demo_sop_action_drives_action_sequence_rule() -> None:
    detector = demos.DemoSopActionDetector({"frames_per_step": 1, "stall_every_cycles": 2})
    rule = ActionSequenceRule({"step_timeout_sec": 1.0, "demo_step_interval_sec": 0.0})
    outcomes: list[str] = []
    for fid in range(1, 30):
        res = detector.process(_make_packet(fid))
        snap = FrameInferenceSnapshot(
            stream_id="cam_03",
            stream_name="B工位",
            frame_id=fid,
            mono_ts=100.0 + fid * 0.4,
            wall_ts=100.0 + fid * 0.4,
            result=res,
        )
        outcomes.extend(alert.outcome for alert in rule.evaluate(snap) if alert.outcome is not None)
    assert "compliant" in outcomes
    assert "non_compliant" in outcomes


def test_demo_qc_inspect_with_branch_flow_rule() -> None:
    detector = demos.DemoQcInspectDetector({"cycle_frames": 6})
    states = {detector.process(_make_packet(fid)).extra["qc_state"] for fid in (0, 6, 12)}
    assert states == {"qc_pass", "qc_rework", "qc_reject"}

    rule = QcBranchFlowRule({"demo_step_interval_sec": 0.5})
    res = detector.process(_make_packet(0))
    snap = FrameInferenceSnapshot(
        stream_id="cam_04",
        stream_name="C工位",
        frame_id=0,
        mono_ts=1.0,
        wall_ts=1.0,
        result=res,
    )
    assert isinstance(rule.evaluate(snap), list)


def test_demo_watermark_layer_is_stateless_and_guarded() -> None:
    layer = demos.DemoWatermarkLayer()
    pkt = _make_packet(1)
    canvas = np.zeros((240, 320, 3), dtype=np.uint8)
    layer.draw(canvas, pkt, AlgoResult(extra={}))
    assert int(canvas.sum()) == 0

    layer.draw(canvas, pkt, AlgoResult(extra={"demo_badge": "DEMO · TEST"}))
    assert int(canvas.sum()) > 0


def test_seed_demo_data_is_idempotent_and_aggregates_multi_cam_station(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "demo_seed.db")
    try:
        first = demos.seed_demo_data_if_needed(db, days=7)
        assert first["shifts_seeded"] == 3
        assert first["events_seeded"] > 0

        today = datetime.now().astimezone().date()
        start_date = (today - timedelta(days=10)).isoformat()
        end_date = today.isoformat()
        summary = db.query_stats_summary(start_date=start_date, end_date=end_date)
        station_ids = {row["station_id"] for row in summary["stations"]}
        assert {"station_A", "station_B", "station_C"}.issubset(station_ids)

        cam_events = db.query_stats_events(start_date=start_date, end_date=end_date, station_id="station_A", limit=200)
        streams_in_a = {item["stream_id"] for item in cam_events}
        assert {"cam_01", "cam_02"}.issubset(streams_in_a)

        second = demos.seed_demo_data_if_needed(db, days=7)
        assert second == {"shifts_seeded": 0, "events_seeded": 0}
    finally:
        db.close()


def test_demo_line_relay_fsm_via_coordinator() -> None:
    hub = RuleStateHub()
    coordinator = RuleCoordinator(
        multi_rule_specs=demos.DEMO_MULTI_RULE_SPECS,
        rule_state_hub=hub,
    )
    coordinator.configure(
        [
            MultiStreamRuleConfig(
                rule_id="line_relay_01",
                name="4-Cam Line Relay",
                rule="demo_line_relay_fsm",
                stream_ids=["cam_01", "cam_02", "cam_03", "cam_04"],
                enabled=True,
                params={"min_stage_sec": 0.5, "stage_timeout_sec": 5.0, "voice_enabled": False},
            )
        ]
    )

    def _snap(sid: str, ts: float, *, extra: dict[str, object], det_state: str) -> FrameInferenceSnapshot:
        return FrameInferenceSnapshot(
            stream_id=sid,
            stream_name=sid,
            frame_id=int(ts * 10),
            mono_ts=ts,
            wall_ts=ts,
            result=AlgoResult(
                detections=[Detection(bbox=(0, 0, 10, 10), label="obj", state=det_state, score=0.95)],
                extra=dict(extra),
            ),
        )

    # S1(cam_01) -> S2(cam_02) -> S3(cam_03) -> S4(cam_04) -> DONE (compliant)
    coordinator.publish(_snap("cam_01", 1.0, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_01", 1.6, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_02", 2.2, extra={"has_defect": False}, det_state="normal"))
    coordinator.publish(_snap("cam_03", 2.8, extra={"sop_step": "step_c"}, det_state="step_c"))
    alerts_done = coordinator.publish(_snap("cam_04", 3.4, extra={"qc_state": "qc_pass"}, det_state="qc_pass"))
    assert [a.outcome for a in alerts_done] == ["compliant"]

    snaps = hub.list_snapshots()
    assert len(snaps) == 1
    assert snaps[0]["scope"] == "multi"
    assert snaps[0]["owner_id"] == "line_relay_01"
    assert snaps[0]["current_state"] == "DONE"

    # Reset cycle -> S1 -> S2 -> S3 -> S4 -> F1 (non_compliant)
    coordinator.publish(_snap("cam_01", 4.1, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_01", 4.7, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_02", 5.3, extra={"has_defect": False}, det_state="normal"))
    coordinator.publish(_snap("cam_03", 5.9, extra={"sop_step": "step_d"}, det_state="step_d"))
    alerts_fault = coordinator.publish(_snap("cam_04", 6.5, extra={"qc_state": "qc_reject"}, det_state="qc_reject"))
    assert [a.outcome for a in alerts_fault] == ["non_compliant"]
    assert hub.list_snapshots()[0]["current_state"] == "F1"


def test_demo_station_dual_cam_fsm_via_coordinator() -> None:
    hub = RuleStateHub()
    coordinator = RuleCoordinator(
        multi_rule_specs=demos.DEMO_MULTI_RULE_SPECS,
        rule_state_hub=hub,
    )
    coordinator.configure(
        [
            MultiStreamRuleConfig(
                rule_id="station_a_dual_fsm",
                name="Station A Dual Cam FSM",
                rule="demo_station_dual_cam_fsm",
                stream_ids=["cam_01", "cam_02"],
                enabled=True,
                params={"min_stage_sec": 0.5, "stage_timeout_sec": 5.0, "voice_enabled": False},
            )
        ]
    )

    def _snap(sid: str, ts: float, *, extra: dict[str, object], det_state: str) -> FrameInferenceSnapshot:
        return FrameInferenceSnapshot(
            stream_id=sid,
            stream_name=sid,
            frame_id=int(ts * 10),
            mono_ts=ts,
            wall_ts=ts,
            result=AlgoResult(
                detections=[Detection(bbox=(0, 0, 10, 10), label="obj", state=det_state, score=0.95)],
                extra=dict(extra),
            ),
        )

    # D1 -> D2 -> D_OK (compliant)
    coordinator.publish(_snap("cam_01", 1.0, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_01", 1.6, extra={"has_alert": False}, det_state="normal_operation"))
    alerts_ok = coordinator.publish(_snap("cam_02", 2.2, extra={"has_defect": False}, det_state="normal"))
    assert [a.outcome for a in alerts_ok] == ["compliant"]
    assert hub.list_snapshots()[0]["current_state"] == "D_OK"

    # Reset -> D1 -> D2 -> D_HOLD (non_compliant)
    coordinator.publish(_snap("cam_01", 2.9, extra={"has_alert": False}, det_state="normal_operation"))
    coordinator.publish(_snap("cam_01", 3.5, extra={"has_alert": False}, det_state="normal_operation"))
    alerts_hold = coordinator.publish(_snap("cam_02", 4.1, extra={"has_defect": True}, det_state="defect"))
    assert [a.outcome for a in alerts_hold] == ["non_compliant"]
    assert hub.list_snapshots()[0]["current_state"] == "D_HOLD"


def test_demo_roi_trajectory_multi_frame_history_rule() -> None:
    def _snap(fid: int, ts: float, cx_px: int, score: float = 0.92) -> FrameInferenceSnapshot:
        return FrameInferenceSnapshot(
            stream_id="cam_01",
            stream_name="A工位-主视角",
            frame_id=fid,
            mono_ts=ts,
            wall_ts=ts,
            result=AlgoResult(
                detections=[
                    Detection(
                        bbox=(cx_px - 20, 300, cx_px + 20, 420),
                        label="person",
                        state="normal_operation",
                        score=score,
                    )
                ],
                extra={"frame_size": [1000, 720]},
            ),
        )

    # 1) 区外 -> 区内（高置信度）：确认触发 non_compliant 且包含轨迹统计字段
    rule_enter = demos.DemoRoiTrajectoryRule(
        {"history_frames": 10, "min_inside_frames": 3, "min_avg_score": 0.85, "cooldown_sec": 5.0}
    )
    alerts: list[object] = []
    for i, cx in enumerate([80, 100, 120, 320, 360, 400]):
        alerts.extend(rule_enter.evaluate(_snap(i, 10.0 + i * 0.2, cx, score=0.92)))
    assert len(alerts) == 1
    alert = alerts[0]
    assert getattr(alert, "outcome", None) == "non_compliant"
    detail = getattr(alert, "detail", {})
    assert detail["direction"] == "enter"
    assert detail["history_len"] == 6
    assert detail["displacement"] > 0.2
    assert detail["avg_score"] >= 0.85

    # 2) 区内 -> 区外（反向离开）：不触发越线闯入告警
    rule_leave = demos.DemoRoiTrajectoryRule(
        {"history_frames": 10, "min_inside_frames": 3, "min_avg_score": 0.85, "cooldown_sec": 5.0}
    )
    leave_alerts: list[object] = []
    for i, cx in enumerate([420, 380, 340, 120, 100, 80]):
        leave_alerts.extend(rule_leave.evaluate(_snap(i, 20.0 + i * 0.2, cx, score=0.95)))
    assert leave_alerts == []

    # 3) 低置信度闪烁低于 min_avg_score：不触发告警
    rule_low = demos.DemoRoiTrajectoryRule(
        {"history_frames": 10, "min_inside_frames": 3, "min_avg_score": 0.85, "cooldown_sec": 5.0}
    )
    low_alerts: list[object] = []
    for i, cx in enumerate([80, 100, 120, 320, 360, 400]):
        low_alerts.extend(rule_low.evaluate(_snap(i, 30.0 + i * 0.2, cx, score=0.60)))
    assert low_alerts == []


def test_create_app_enable_demos_toggle(tmp_path: Path) -> None:
    def _make_settings(name: str) -> AppSettings:
        return AppSettings(
            storage=StorageConfig(db_path=str(tmp_path / f"{name}.db")),
            logging=LoggingConfig(root_dir=str(tmp_path / f"logs_{name}")),
        )

    app_off = create_app(_make_settings("off"), auto_start_streams=False, enable_demos=False)
    with TestClient(app_off) as client:
        data = client.get("/api/streams/meta").json()["data"]
        drivers = {item["name"] for item in data["inference_drivers"]}
        single_rules = {item["name"] for item in data["single_rules"]}
        multi_rules = {item["name"] for item in data["multi_rules"]}
        assert not any(name.startswith("demo_") for name in drivers)
        assert "demo_roi_trajectory" not in single_rules
        assert "demo_line_relay_fsm" not in multi_rules
        assert "demo_station_dual_cam_fsm" not in multi_rules

    app_on = create_app(_make_settings("on"), auto_start_streams=False, enable_demos=True)
    with TestClient(app_on) as client:
        data = client.get("/api/streams/meta").json()["data"]
        drivers = {item["name"] for item in data["inference_drivers"]}
        single_rules = {item["name"] for item in data["single_rules"]}
        multi_map = {item["name"]: item for item in data["multi_rules"]}
        assert {
            "demo_safety_fence",
            "demo_surface_defect",
            "demo_sop_action",
            "demo_qc_inspect",
        }.issubset(drivers)
        assert "demo_roi_trajectory" in single_rules
        assert "demo_line_relay_fsm" in multi_map
        assert "demo_station_dual_cam_fsm" in multi_map
        assert multi_map["demo_line_relay_fsm"]["state_machine"] is not None
        assert multi_map["demo_station_dual_cam_fsm"]["state_machine"] is not None


def test_lifespan_shutdown_runs_flush_and_db_close_on_stop_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cv_stream_base.core.logging import LogHub
    from cv_stream_base.core.pipeline import PipelineManager
    from cv_stream_base.inference import InferenceServiceRegistry

    calls: list[str] = []
    orig_flush = LogHub.flush
    orig_log_close = LogHub.close
    orig_db_close = AppDatabase.close

    def _boom_stop_all(self: PipelineManager) -> None:
        calls.append("stop_all")
        raise RuntimeError("stop_all boom")

    def _boom_registry_close(self: InferenceServiceRegistry) -> None:
        calls.append("registry_close")
        raise RuntimeError("registry close boom")

    def _tracked_flush(self: LogHub, timeout: float = 5.0) -> bool:
        calls.append("log_flush")
        return orig_flush(self, timeout=timeout)

    def _tracked_log_close(self: LogHub) -> None:
        calls.append("log_close")
        orig_log_close(self)

    def _tracked_db_close(self: AppDatabase) -> None:
        calls.append("db_close")
        orig_db_close(self)

    monkeypatch.setattr(PipelineManager, "stop_all", _boom_stop_all)
    monkeypatch.setattr(InferenceServiceRegistry, "close", _boom_registry_close)
    monkeypatch.setattr(LogHub, "flush", _tracked_flush)
    monkeypatch.setattr(LogHub, "close", _tracked_log_close)
    monkeypatch.setattr(AppDatabase, "close", _tracked_db_close)

    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "shutdown.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs_shutdown")),
    )
    app = create_app(settings, auto_start_streams=False, enable_demos=False)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

    assert calls == ["stop_all", "registry_close", "log_flush", "log_close", "db_close"]


def test_lifespan_survives_demo_bundle_load_and_seed_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom_load() -> object:
        raise RuntimeError("demo bundle load failed")

    monkeypatch.setattr(demos, "load_demo_bundle", _boom_load)
    app_load_err = create_app(
        AppSettings(
            storage=StorageConfig(db_path=str(tmp_path / "load_err.db")),
            logging=LoggingConfig(root_dir=str(tmp_path / "logs_load_err")),
        ),
        auto_start_streams=False,
        enable_demos=True,
    )
    with TestClient(app_load_err) as client:
        assert client.get("/api/health").status_code == 200
        drivers = {item["name"] for item in client.get("/api/streams/meta").json()["data"]["inference_drivers"]}
        assert not any(name.startswith("demo_") for name in drivers)

    seed_called = False

    def _boom_seed(_db: AppDatabase) -> dict[str, int]:
        nonlocal seed_called
        seed_called = True
        raise RuntimeError("demo seed failed")

    monkeypatch.setattr(
        demos,
        "load_demo_bundle",
        lambda: demos.DemoBundle(seed_on_startup=_boom_seed),
    )
    app_seed_err = create_app(
        AppSettings(
            storage=StorageConfig(db_path=str(tmp_path / "seed_err.db")),
            logging=LoggingConfig(root_dir=str(tmp_path / "logs_seed_err")),
            streams=[],
        ),
        auto_start_streams=True,
        enable_demos=True,
    )
    with TestClient(app_seed_err) as client:
        assert seed_called is True
        assert client.get("/api/health").status_code == 200


def test_default_settings_with_demos_disabled_starts_cleanly(tmp_path: Path) -> None:
    from cv_stream_base.config import load_settings

    base_cfg = load_settings()
    cfg = base_cfg.model_copy(
        update={
            "storage": StorageConfig(db_path=str(tmp_path / "no_demo.db")),
            "logging": LoggingConfig(root_dir=str(tmp_path / "logs_no_demo")),
        }
    )
    app = create_app(cfg, auto_start_streams=False, enable_demos=False)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200


def test_http_server_example_accepts_image_field() -> None:
    import ast
    from pathlib import Path

    example_path = Path(demos.__file__).resolve().parent / "http_server_example.py"
    tree = ast.parse(example_path.read_text(encoding="utf-8"))
    upload_param_names = {
        func.name: [arg.arg for arg in func.args.args]
        for func in ast.walk(tree)
        if isinstance(func, ast.AsyncFunctionDef) and func.name in {"infer_json", "infer_image"}
    }
    assert upload_param_names == {"infer_json": ["image"], "infer_image": ["image"]}
