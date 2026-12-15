from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.storage import AppDatabase


def test_biz_log_sqlite_dual_write_toggle_and_events(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db()
    hub_on = make_hub(subdir="logs_on", db=db, write_sqlite=True)
    hub_on.get_logger("rtsp_ingest", stream_id="cam_01").biz_error(
        "1号工位断流测试", code=ErrorCode.RTSP_CONNECT_FAILED
    )
    hub_on.flush()

    today = datetime.now().strftime("%Y-%m-%d")
    found = hub_on.search_biz_logs(start_date=today, end_date=today, stream_id="cam_01", error_code="E-RTSP-001")
    assert len(found) == 1 and found[0].message == "1号工位断流测试"
    assert db.prune_biz_logs_before((datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")) == 1

    hub_off = make_hub(subdir="logs_off", db=db, write_sqlite=False)
    hub_off.get_logger("rtsp_ingest", stream_id="cam_02").biz_warning("仅写文件不写库测试", code=ErrorCode.ALGO_TIMEOUT)
    hub_off.flush()
    assert db.query_biz_logs(stream_id="cam_02") == []

    eid = db.insert_event(
        stream_id="cam_03",
        event_type="gap_inspection",
        level="WARNING",
        summary="间隙超标 1.8mm",
        task_id="task_9981",
        image_path="data/inspections/task_9981.jpg",
        detail={"gap_mm": 1.8},
    )
    assert eid
    events = db.query_events(task_id="task_9981")
    assert len(events) == 1
    assert events[0]["image_path"] == "data/inspections/task_9981.jpg"
    assert events[0]["detail"]["gap_mm"] == 1.8


def test_stream_full_config_crud_password_preservation_and_meta(make_client: Callable[..., TestClient]) -> None:
    client = make_client(write_sqlite=True)
    app: Any = client.app

    meta = client.get("/api/streams/meta").json()["data"]
    driver_names = {i["name"] for i in meta["inference_drivers"]}
    assert {"mock_json", "mock_image", "http_json", "http_image"}.issubset(driver_names)
    http_meta = next(i for i in meta["inference_drivers"] if i["name"] == "http_json")
    assert "endpoint" in http_meta["params_schema"]["properties"]
    assert "consecutive_alert" in {r["name"] for r in meta["single_rules"]}

    payload = {
        "stream_id": "cam_10",
        "name": "10号工位-包装工序",
        "rtsp_url": "rtsp://admin:TopSecret88@192.168.1.99:554/stream1",
        "enabled": False,
        "target_fps": 10.0,
        "width": 1280,
        "height": 720,
        "aspect_mode": "letterbox",
        "transport": "tcp",
        "inference_service_id": "svc_mock_json",
        "rules": [
            {"rule": "consecutive_alert", "enabled": True, "params": {"min_consecutive_frames": 4, "cooldown_sec": 8.0}}
        ],
    }
    create_res = client.post("/api/streams", json=payload)
    assert create_res.status_code == 200
    assert create_res.json()["data"]["item"]["rtsp_url"] == "rtsp://admin:***@192.168.1.99:554/stream1"

    cfg_res = client.get("/api/streams/cam_10/config")
    assert cfg_res.status_code == 200
    cfg_data = cfg_res.json()["data"]
    assert cfg_data["rtsp_url"] == "rtsp://admin:***@192.168.1.99:554/stream1"

    cfg_data["target_fps"] = 15.0
    assert client.put("/api/streams/cam_10", json=cfg_data).status_code == 200
    stored = app.state.db.get_stream("cam_10")
    assert stored is not None
    assert stored.rtsp_url == "rtsp://admin:TopSecret88@192.168.1.99:554/stream1"
    assert stored.target_fps == 15.0

    exported = client.get("/api/streams/export").json()["data"]["items"]
    assert len(exported) == 1
    assert client.delete("/api/streams/cam_10").status_code == 200
    assert client.get("/api/streams").json()["data"]["items"] == []

    imp_res = client.post("/api/streams/import", json={"items": exported, "replace": True})
    assert imp_res.status_code == 200 and imp_res.json()["data"]["imported"] == 1

    app.state.log_hub.flush()
    search_res = client.get("/api/logs/biz/search?keyword=cam_10")
    assert search_res.status_code == 200 and len(search_res.json()["data"]["items"]) >= 3
