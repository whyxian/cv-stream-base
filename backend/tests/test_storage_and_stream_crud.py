from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from cv_stream_base.config import (
    AppSettings,
    BizLogConfig,
    DevLogConfig,
    LoggingConfig,
    StorageConfig,
)
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.main import create_app


def test_biz_log_sqlite_dual_write_toggle_and_events(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "test.db")
    try:
        # 1. 开启 write_sqlite=True：L1 业务日志同步落盘并写入 SQLite
        cfg_on = LoggingConfig(
            root_dir=str(tmp_path / "logs_on"),
            biz=BizLogConfig(write_sqlite=True, dedup_window_sec=0.0, retention_days=15),
            dev=DevLogConfig(console_enabled=False),
        )
        hub_on = LogHub(cfg_on, db=db)
        try:
            log = hub_on.get_logger("rtsp_ingest", stream_id="cam_01")
            log.biz_error("1号工位断流测试", code=ErrorCode.RTSP_CONNECT_FAILED)
            hub_on.flush()

            today = datetime.now().strftime("%Y-%m-%d")
            found = hub_on.search_biz_logs(
                start_date=today,
                end_date=today,
                stream_id="cam_01",
                error_code="E-RTSP-001",
            )
            assert len(found) == 1
            assert found[0].message == "1号工位断流测试"

            # 测试过期清理：保留期前的数据应被清除
            tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
            deleted = db.prune_biz_logs_before(tomorrow)
            assert deleted == 1
        finally:
            hub_on.close()

        # 2. 关闭 write_sqlite=False：不写入 SQLite 表，仅落本地文件
        cfg_off = LoggingConfig(
            root_dir=str(tmp_path / "logs_off"),
            biz=BizLogConfig(write_sqlite=False, dedup_window_sec=0.0),
            dev=DevLogConfig(console_enabled=False),
        )
        hub_off = LogHub(cfg_off, db=db)
        try:
            log = hub_off.get_logger("rtsp_ingest", stream_id="cam_02")
            log.biz_warning("仅写文件不写库测试", code=ErrorCode.ALGO_TIMEOUT)
            hub_off.flush()
            assert db.query_biz_logs(stream_id="cam_02") == []
        finally:
            hub_off.close()

        # 3. 校验通用业务事件表（如间隙检测 task_id 与结果图路径）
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
    finally:
        db.close()


def test_stream_full_config_crud_password_preservation_and_meta(tmp_path: Path) -> None:
    settings = AppSettings(
        storage=StorageConfig(db_path=str(tmp_path / "streams.db")),
        logging=LoggingConfig(
            root_dir=str(tmp_path / "logs"),
            biz=BizLogConfig(write_sqlite=True, dedup_window_sec=0.0),
            dev=DevLogConfig(console_enabled=False),
        ),
        streams=[],
    )
    app = create_app(settings, auto_start_streams=False)

    with TestClient(app) as client:
        # 1. 元信息接口应返回内置推理客户端、单流/跨流规则及 JSON Schema
        meta = client.get("/api/streams/meta").json()
        inference_names = {i["name"] for i in meta["inferences"]}
        assert {"mock_json", "mock_image", "http_json", "http_image"}.issubset(inference_names)
        http_meta = next(i for i in meta["inferences"] if i["name"] == "http_json")
        assert "endpoint" in http_meta["params_schema"]["properties"]
        assert "consecutive_alert" in {r["name"] for r in meta["single_rules"]}

        # 2. 新增一路禁用态摄像头（避免测试期间真实连 RTSP）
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
            "inference": "http_json",
            "inference_params": {
                "endpoint": "http://127.0.0.1:9001/yolo",
                "timeout_sec": 2.5,
                "jpeg_quality": 90,
            },
            "rules": [
                {
                    "rule": "consecutive_alert",
                    "enabled": True,
                    "params": {"min_consecutive_frames": 4, "cooldown_sec": 8.0},
                }
            ],
        }
        create_res = client.post("/api/streams", json=payload)
        assert create_res.status_code == 200
        assert create_res.json()["item"]["rtsp_url"] == "rtsp://admin:***@192.168.1.99:554/stream1"

        # 3. 获取单路配置时密码应已脱敏
        cfg_res = client.get("/api/streams/cam_10/config")
        assert cfg_res.status_code == 200
        cfg_data = cfg_res.json()
        assert cfg_data["rtsp_url"] == "rtsp://admin:***@192.168.1.99:554/stream1"

        # 4. 用脱敏地址修改其他字段（如帧率）后，后端应自动保留原真实密码
        cfg_data["target_fps"] = 15.0
        upd_res = client.put("/api/streams/cam_10", json=cfg_data)
        assert upd_res.status_code == 200
        stored = app.state.db.get_stream("cam_10")
        assert stored is not None
        assert stored.rtsp_url == "rtsp://admin:TopSecret88@192.168.1.99:554/stream1"
        assert stored.target_fps == 15.0

        # 5. 导出 & 删除 & 重新导入
        exported = client.get("/api/streams/export").json()["items"]
        assert len(exported) == 1

        del_res = client.delete("/api/streams/cam_10")
        assert del_res.status_code == 200
        assert client.get("/api/streams").json()["items"] == []

        imp_res = client.post("/api/streams/import", json={"items": exported, "replace": True})
        assert imp_res.status_code == 200
        assert imp_res.json()["imported"] == 1

        # 6. 校验跨天 SQLite 业务日志检索接口（新增/更新/删除均写入了 L1 业务日志）
        app.state.log_hub.flush()
        search_res = client.get("/api/logs/biz/search?keyword=cam_10")
        assert search_res.status_code == 200
        assert len(search_res.json()["items"]) >= 3
