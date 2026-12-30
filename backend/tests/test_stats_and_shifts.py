from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import make_frame_packet, make_stream_cfg
from fastapi.testclient import TestClient

from cv_stream_base.config import MediaMtxConfig
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline import AlgoAlert, AlgoResult, StreamPipeline
from cv_stream_base.core.storage import (
    DEFAULT_STATION_KEY,
    AppDatabase,
    ShiftSlot,
    StationShiftsConfig,
    resolve_shift_for_timestamp,
)


def test_shift_config_validation_and_overnight_resolution() -> None:
    # 1) 拒绝重叠班次
    with pytest.raises(ValueError, match="Overlapping shifts"):
        StationShiftsConfig(
            station_id="st_1",
            shifts=[
                ShiftSlot(shift_id="day", name="Day", start_time="08:00", end_time="20:00"),
                ShiftSlot(shift_id="night", name="Night", start_time="19:00", end_time="07:00"),
            ],
        )

    # 2) 合法早晚班（含跨午夜 20:00~08:00）
    cfg = StationShiftsConfig(
        station_id="st_1",
        shifts=[
            ShiftSlot(shift_id="day", name="早班", start_time="08:00", end_time="20:00"),
            ShiftSlot(shift_id="night", name="晚班", start_time="20:00", end_time="08:00"),
        ],
    )
    dt_day = datetime(2026, 12, 27, 10, 30).astimezone()
    assert resolve_shift_for_timestamp(dt_day, cfg.shifts) == ("2026-12-27", "day", "早班")

    dt_late = datetime(2026, 12, 27, 23, 15).astimezone()
    assert resolve_shift_for_timestamp(dt_late, cfg.shifts) == ("2026-12-27", "night", "晚班")

    # 凌晨 02:10 应归属到前一天晚班
    dt_early = datetime(2026, 12, 28, 2, 10).astimezone()
    assert resolve_shift_for_timestamp(dt_early, cfg.shifts) == ("2026-12-27", "night", "晚班")


def test_event_shift_snapshot_immutability_and_default_inheritance(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "stats.db")
    try:
        # 初始默认班次应为 _default（00:00~24:00）
        cfgs = db.list_shift_configs()
        assert len(cfgs) == 1 and cfgs[0].station_id == DEFAULT_STATION_KEY

        t1 = datetime(2026, 12, 27, 9, 0).astimezone()
        db.insert_event(
            stream_id="cam_a",
            station_id="station_A",
            outcome="compliant",
            event_type="action_sequence",
            level="INFO",
            summary="cycle ok",
            event_dt=t1,
        )

        # 修改 station_A 专属班次为早/晚班，历史事件快照必须保持冻结不变
        db.replace_shift_configs(
            [
                StationShiftsConfig(
                    station_id="station_A",
                    shifts=[
                        ShiftSlot(shift_id="day", name="早班", start_time="08:00", end_time="20:00"),
                        ShiftSlot(shift_id="night", name="晚班", start_time="20:00", end_time="08:00"),
                    ],
                )
            ]
        )

        # 新事件按新班次打标（凌晨归前一日晚班）
        t2 = datetime(2026, 12, 28, 2, 0).astimezone()
        db.insert_event(
            stream_id="cam_b",
            station_id="station_A",
            outcome="non_compliant",
            event_type="defect_flag",
            level="WARNING",
            summary="defect",
            event_dt=t2,
        )

        events = db.query_stats_events(start_date="2026-12-27", end_date="2026-12-27", station_id="station_A")
        assert len(events) == 2
        by_type = {ev["event_type"]: ev for ev in events}
        assert by_type["action_sequence"]["shift_id"] == "all_day"
        assert by_type["defect_flag"]["shift_id"] == "night"
        assert by_type["defect_flag"]["biz_date"] == "2026-12-27"
    finally:
        db.close()


def test_pipeline_persists_compliant_info_event_with_station_id(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    db = AppDatabase(tmp_path / "pipe_stats.db")
    hub = make_hub(db=db)

    class _CompliantClient:
        def process(self, packet: Any) -> AlgoResult:
            _ = packet
            return AlgoResult(
                alerts=[
                    AlgoAlert(
                        message="cycle done",
                        level="INFO",
                        outcome="compliant",
                        detail={"rule": "action_sequence"},
                    )
                ]
            )

        def close(self) -> None:
            return None

    cfg = make_stream_cfg("cam_s1", publish_enabled=False).model_copy(update={"station_id": "station_line_1"})
    pipe = StreamPipeline(
        cfg,
        inference_client=_CompliantClient(),
        mediamtx=MediaMtxConfig(),
        ffmpeg_bin="ffmpeg",
        log_hub=hub,
        db=db,
    )
    try:
        pkt = make_frame_packet("cam_s1", frame_id=1, width=64, height=64)
        assert pipe._process_packet(pkt, pipe._run_generation, pipe._stop_event) is True
        assert hub.flush(timeout=5.0)
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        summary = db.query_stats_summary(start_date=today, end_date=today, station_id="station_line_1")
        assert summary["kpi"]["compliant"] == 1
        assert summary["kpi"]["non_compliant"] == 0
        assert summary["kpi"]["compliance_rate"] == 100.0
    finally:
        hub.close()
        db.close()


def test_stats_api_shifts_summary_events_and_csv_export(make_client: Callable[..., TestClient]) -> None:
    client = make_client()
    app: Any = client.app
    db: AppDatabase = app.state.db

    # 1) GET/PUT 班次配置
    get_res = client.get("/api/stats/shifts")
    assert get_res.status_code == 200
    assert get_res.json()["data"]["items"][0]["station_id"] == DEFAULT_STATION_KEY

    put_res = client.put(
        "/api/stats/shifts",
        json={
            "items": [
                {
                    "station_id": DEFAULT_STATION_KEY,
                    "shifts": [{"shift_id": "all_day", "name": "全天", "start_time": "00:00", "end_time": "24:00"}],
                },
                {
                    "station_id": "st_01",
                    "shifts": [
                        {"shift_id": "day", "name": "早班", "start_time": "08:00", "end_time": "20:00"},
                        {"shift_id": "night", "name": "晚班", "start_time": "20:00", "end_time": "08:00"},
                    ],
                },
            ]
        },
    )
    assert put_res.status_code == 200

    # 2) 写入测试事件（包含公式前缀字符检验 CSV 转义）
    db.insert_event(
        stream_id="cam_01",
        station_id="st_01",
        outcome="compliant",
        event_type="action_sequence",
        level="INFO",
        summary="=CMD|ok",
        event_dt=datetime(2026, 12, 27, 10, 0).astimezone(),
    )
    db.insert_event(
        stream_id="cam_02",
        station_id="st_01",
        outcome="non_compliant",
        event_type="defect_flag",
        level="WARNING",
        summary="crack",
        event_dt=datetime(2026, 12, 27, 11, 0).astimezone(),
    )

    # 3) 汇总、下钻与工位-班次联动筛选
    summary_res = client.get("/api/stats/summary?start_date=2026-12-27&end_date=2026-12-27&station_id=st_01")
    assert summary_res.status_code == 200
    data = summary_res.json()["data"]
    assert data["kpi"] == {"compliant": 1, "non_compliant": 1, "total": 2, "compliance_rate": 50.0}
    assert len(data["stations"]) == 1 and data["stations"][0]["station_id"] == "st_01"
    assert {s["shift_id"] for s in data["available_shifts"]} == {"day", "night"}

    default_station_res = client.get("/api/stats/summary?start_date=2026-12-27&end_date=2026-12-27&station_id=st_other")
    assert {s["shift_id"] for s in default_station_res.json()["data"]["available_shifts"]} == {"all_day"}

    all_stations_res = client.get("/api/stats/summary?start_date=2026-12-27&end_date=2026-12-27")
    assert {s["shift_id"] for s in all_stations_res.json()["data"]["available_shifts"]} == {"all_day", "day", "night"}

    events_res = client.get("/api/stats/events?start_date=2026-12-27&end_date=2026-12-27&outcome=non_compliant")
    assert events_res.status_code == 200
    ev_items = events_res.json()["data"]["items"]
    assert len(ev_items) == 1
    assert "image_path" not in ev_items[0]

    # 4) CSV 导出包含 UTF-8 BOM 与公式注入防护
    csv_res = client.get("/api/stats/export.csv?start_date=2026-12-27&end_date=2026-12-27&station_id=st_01")
    assert csv_res.status_code == 200
    body = csv_res.content.decode("utf-8")
    assert body.startswith("\ufeff")
    assert "'=CMD|ok" in body


def test_validate_image_dimensions_fails_closed_on_decompression_bomb(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image

    from cv_stream_base.inference.http_client import _validate_image_dimensions

    def _boom_open(*_args: object, **_kwargs: object) -> object:
        raise Image.DecompressionBombError("bomb!")

    monkeypatch.setattr(Image, "open", _boom_open)
    with pytest.raises(ValueError, match="decompression bomb"):
        _validate_image_dimensions(b"fake-bytes")
