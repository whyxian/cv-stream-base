from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from cv_stream_base import demos
from cv_stream_base.config import AppSettings, LoggingConfig, StorageConfig, load_settings
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.demos import (
    CellLaserWeldDetector,
    DemoWatermarkLayer,
    EolVisionGateDetector,
    ModuleAssemblySopDetector,
    PackLineRelayFsmRule,
    PackPpeGuardDetector,
    PackStationDualFsmRule,
    PackZoneCrossingRule,
    seed_demo_data_if_needed,
)
from cv_stream_base.main import create_app
from cv_stream_base.rules import (
    ActionSequenceRule,
    FrameInferenceSnapshot,
    MultiStreamRuleConfig,
    RuleCoordinator,
    RuleStateHub,
)


def _pkt(frame_id: int, stream_id: str = "cam_01", size: tuple[int, int] = (540, 960)) -> FramePacket:
    return FramePacket(
        stream_id=stream_id,
        frame_id=frame_id,
        image=np.zeros((size[0], size[1], 3), dtype=np.uint8),
        capture_ts=1700000000.0 + frame_id,
    )


def test_ev_pack_ppe_and_weld_drivers() -> None:
    ppe = PackPpeGuardDetector({"alert_every_frames": 10, "alert_burst_frames": 3})
    alert_res = ppe.process(_pkt(1))
    assert alert_res.detections and alert_res.extra["has_alert"] is True
    assert alert_res.extra["roi_polygons"]
    normal_res = ppe.process(_pkt(5))
    assert normal_res.extra["has_alert"] is False

    weld = CellLaserWeldDetector({"defect_interval_frames": 10})
    defect_res = weld.process(_pkt(1, stream_id="cam_02"))
    assert defect_res.rendered_image is not None and defect_res.extra["has_defect"] is True
    clean_res = weld.process(_pkt(9, stream_id="cam_02"))
    assert clean_res.extra["has_defect"] is False


def test_module_sop_and_eol_gate_drivers_are_isolated_per_stream() -> None:
    sop_driver = ModuleAssemblySopDetector({"frames_per_step": 4, "stall_every_cycles": 0})
    sop_rule = ActionSequenceRule({"step_timeout_sec": 30.0, "demo_step_interval_sec": 0.0})
    seen_states: list[str] = []
    for fid in range(20):
        res = sop_driver.process(_pkt(fid, stream_id="cam_03"))
        snap = FrameInferenceSnapshot(
            stream_id="cam_03",
            stream_name="S2",
            frame_id=fid,
            mono_ts=10.0 + fid * 0.1,
            wall_ts=1700000000.0 + fid * 0.1,
            result=res,
        )
        sop_rule.evaluate(snap)
        rs = sop_rule.get_state_snapshot()
        if rs is not None:
            seen_states.append(rs.current_state)
    assert {"B", "C", "D", "E"}.intersection(seen_states)

    eol = EolVisionGateDetector({"cycle_frames": 8})
    labels_c4 = [eol.process(_pkt(i, stream_id="cam_04")).detections[0].label for i in range(24)]
    assert set(labels_c4) == {"eol_pass", "eol_rework", "eol_reject"}
    # 不同 stream_id 状态隔离，独立从 eol_pass 起步
    assert eol.process(_pkt(0, stream_id="cam_09")).detections[0].label == "eol_pass"


def test_demo_watermark_layer_is_stateless_and_guarded() -> None:
    layer = DemoWatermarkLayer()
    pkt = _pkt(1, size=(360, 640))
    canvas = pkt.image.copy()
    layer.draw(canvas, pkt, AlgoResult(extra={"demo_badge": "PACK · HV GUARD"}), stream_name="S1")
    assert int(canvas.sum()) > 0
    small = np.zeros((32, 80, 3), dtype=np.uint8)
    layer.draw(small, pkt, AlgoResult(extra={"demo_badge": "SKIP"}), stream_name="S1")
    assert int(small.sum()) == 0


def test_seed_demo_data_covers_seven_stations_and_is_idempotent(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "seed.db")
    try:
        first = seed_demo_data_if_needed(db, days=7)
        assert first["shifts_seeded"] == 3
        assert first["events_seeded"] > 0

        second = seed_demo_data_if_needed(db, days=7)
        assert second == {"shifts_seeded": 0, "events_seeded": 0}

        summary = db.query_stats_summary(start_date="2020-01-01", end_date="2099-12-31")
        stations = set(summary["available_stations"])
        assert {
            "PACK_S1_INFEED",
            "PACK_S2_TORQUE",
            "PACK_S3_EOL",
            "PACK_S4_HV_BAY",
            "PACK_S5_STEREO",
            "PACK_S6_AGV",
            "PACK_S7_OUTBOUND",
        }.issubset(stations)
    finally:
        db.close()


def test_pack_line_relay_and_dual_view_fsm_via_coordinator() -> None:
    hub = RuleStateHub()
    coord = RuleCoordinator(
        multi_rule_specs=demos.DEMO_MULTI_RULE_SPECS,
        rule_state_hub=hub,
    )
    coord.configure(
        [
            MultiStreamRuleConfig(
                rule_id="pack_line_relay",
                name="Pack Line Relay",
                rule="pack_line_relay_fsm",
                stream_ids=["cam_01", "cam_02", "cam_03", "cam_04", "cam_09"],
                enabled=True,
                params={"min_stage_sec": 0.5, "stage_timeout_sec": 10.0, "voice_enabled": False},
            ),
            MultiStreamRuleConfig(
                rule_id="s1_dual_fsm",
                name="S1 Dual FSM",
                rule="pack_station_dual_fsm",
                stream_ids=["cam_01", "cam_02"],
                enabled=True,
                params={"min_stage_sec": 0.5, "stage_timeout_sec": 10.0, "voice_enabled": False},
            ),
        ]
    )
    assert isinstance(coord._rules["pack_line_relay"].instance, PackLineRelayFsmRule)
    assert isinstance(coord._rules["s1_dual_fsm"].instance, PackStationDualFsmRule)

    for idx, (sid, mono) in enumerate(
        [
            ("cam_01", 1.0),
            ("cam_02", 1.6),
            ("cam_02", 2.2),
            ("cam_03", 2.2),
            ("cam_04", 2.8),
            ("cam_09", 3.4),
        ]
    ):
        coord.publish(
            FrameInferenceSnapshot(
                stream_id=sid,
                stream_name=sid,
                frame_id=idx + 1,
                mono_ts=mono,
                wall_ts=1700000000.0 + mono,
                result=AlgoResult(),
            )
        )
    snaps = {s["owner_id"]: s for s in hub.list_snapshots()}
    assert snaps["pack_line_relay"]["current_state"] == "DONE"
    assert snaps["s1_dual_fsm"]["current_state"] == "D_OK"


def test_pack_zone_crossing_multi_frame_history_rule() -> None:
    rule = PackZoneCrossingRule(
        {
            "history_frames": 8,
            "confirm_inside_frames": 3,
            "min_avg_score": 0.75,
            "cooldown_sec": 2.0,
            "voice_enabled": False,
        }
    )
    poly = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]

    def _snap(fid: int, mono: float, cx: float, score: float = 0.9) -> FrameInferenceSnapshot:
        return FrameInferenceSnapshot(
            stream_id="cam_01",
            stream_name="S1",
            frame_id=fid,
            mono_ts=mono,
            wall_ts=1700000000.0 + mono,
            result=AlgoResult(
                detections=[Detection(label="person", score=score, bbox=(int(cx - 20), 180, int(cx + 20), 300))],
                extra={"roi_polygons": [{"label": "HV-ZONE", "points": poly}]},
            ),
            frame=np.zeros((540, 960, 3), dtype=np.uint8),
        )

    alerts = []
    for i, cx in enumerate([80, 100, 120, 360, 420, 480]):
        alerts.extend(rule.evaluate(_snap(i, 10.0 + i * 0.2, cx)))
    assert len(alerts) == 1
    assert alerts[0].message_key == "log.biz.pack_zone_crossing"
    assert alerts[0].outcome == "non_compliant"


def test_create_app_enable_demos_toggle_and_9_cam_settings(tmp_path: Path) -> None:
    base_cfg = load_settings()
    assert len(base_cfg.streams) == 9
    assert len(base_cfg.inference_services) == 5
    assert len(base_cfg.multi_stream_rules) == 4

    app_off = create_app(
        AppSettings(
            storage=StorageConfig(db_path=str(tmp_path / "off.db")),
            logging=LoggingConfig(root_dir=str(tmp_path / "logs_off")),
        ),
        auto_start_streams=False,
        enable_demos=False,
    )
    with TestClient(app_off) as client:
        data = client.get("/api/streams/meta").json()
        drivers = {item["name"] for item in data["inference_drivers"]}
        assert "pack_ppe_guard" not in drivers
        assert "vlm_anomaly_verify" not in drivers

    app_on = create_app(
        AppSettings(
            storage=StorageConfig(db_path=str(tmp_path / "on.db")),
            logging=LoggingConfig(root_dir=str(tmp_path / "logs_on")),
        ),
        auto_start_streams=False,
        enable_demos=True,
    )
    with TestClient(app_on) as client:
        data = client.get("/api/streams/meta").json()
        drivers = {item["name"] for item in data["inference_drivers"]}
        single_rules = {item["name"] for item in data["single_rules"]}
        multi_map = {item["name"]: item for item in data["multi_rules"]}
        assert {
            "pack_ppe_guard",
            "cell_laser_weld",
            "module_assembly_sop",
            "eol_vision_gate",
            "vlm_anomaly_verify",
        }.issubset(drivers)
        assert {"pack_zone_crossing", "pack_temporal_vlm_verify"}.issubset(single_rules)
        assert {"pack_line_relay_fsm", "pack_station_dual_fsm", "pack_dual_view_vlm_verify"}.issubset(multi_map)


def test_default_settings_with_demos_disabled_starts_cleanly(tmp_path: Path) -> None:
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

    seed_called = False

    def _boom_seed(_db: AppDatabase) -> dict[str, int]:
        nonlocal seed_called
        seed_called = True
        raise RuntimeError("demo seed failed")

    monkeypatch.setattr(demos, "load_demo_bundle", lambda: demos.DemoBundle(seed_on_startup=_boom_seed))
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


def test_http_server_example_accepts_image_field() -> None:
    example_path = Path(__file__).resolve().parents[1] / "src" / "cv_stream_base" / "demos" / "http_server_example.py"
    tree = ast.parse(example_path.read_text(encoding="utf-8"))
    found: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in ("infer_json", "infer_image"):
            found[node.name] = [arg.arg for arg in node.args.args]
    assert found == {"infer_json": ["image"], "infer_image": ["image"]}
