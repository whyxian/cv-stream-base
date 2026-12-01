from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from cv_stream_base.config import AiLogConfig, BizLogConfig, DevLogConfig, LoggingConfig
from cv_stream_base.core.logging import ErrorCode, LogHub, sanitize_url, sanitize_value


def test_sanitizer_masks_rtsp_and_secrets() -> None:
    url = "rtsp://admin:SuperSecret99@192.168.1.50:554/stream1"
    assert sanitize_url(url) == "rtsp://admin:***@192.168.1.50:554/stream1"

    sanitized = sanitize_value({"rtsp_url": url, "api_key": "sk-12345", "nested": {"password": "abc"}})
    assert sanitized["rtsp_url"] == "rtsp://admin:***@192.168.1.50:554/stream1"
    assert sanitized["api_key"] == "***"
    assert sanitized["nested"]["password"] == "***"


def test_three_tier_fanout_and_incident_snapshot(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(retention_days=15, dedup_window_sec=0.0),
        dev=DevLogConfig(
            level="DEBUG",
            enable_app_log=True,
            enable_error_log=True,
            enable_module_logs=True,
            console_enabled=False,
        ),
        ai=AiLogConfig(enable_incidents=True, incident_min_level="ERROR"),
    )
    hub = LogHub(cfg)
    try:
        hub.register_stream(
            "cam_01",
            name="1号工位",
            metrics_provider=lambda: {"src_fps": 25.0, "out_fps": 12.0},
        )
        log = hub.get_logger("rtsp_ingest", stream_id="cam_01")
        log.breadcrumb("connecting", url="rtsp://admin:pass123@10.0.0.1/live")
        log.breadcrumb("timeout", elapsed=5.0)
        log.biz_error(
            "1号工位摄像头连接中断，正在重试",
            code=ErrorCode.RTSP_READ_TIMEOUT,
            dev_msg="Read timeout on rtsp://admin:pass123@10.0.0.1/live",
            context={"rtsp_url": "rtsp://admin:pass123@10.0.0.1/live", "attempt": 2},
            exc=TimeoutError("read timed out"),
        )
        hub.flush()

        today = datetime.now().strftime("%Y-%m-%d")
        # 第一层：校验业务日志落盘与脱敏
        biz_log = (tmp_path / "logs" / "biz" / f"{today}.log").read_text(encoding="utf-8")
        assert "1号工位" in biz_log
        assert "E-RTSP-002" in biz_log
        assert "pass123" not in biz_log

        history = hub.query_biz_history(today, stream_id="cam_01", level="ERROR")
        assert len(history) == 1
        assert history[0].error_code == "E-RTSP-002"

        # 第二层：校验开发日志（总表 + 异常表 + 模块分表）
        app_log = (tmp_path / "logs" / "dev" / "app.log").read_text(encoding="utf-8")
        err_log = (tmp_path / "logs" / "dev" / "error.log").read_text(encoding="utf-8")
        mod_log = (tmp_path / "logs" / "dev" / "modules" / "rtsp_ingest.log").read_text(encoding="utf-8")
        assert "E-RTSP-002" in app_log
        assert "E-RTSP-002" in err_log
        assert "E-RTSP-002" in mod_log
        assert "pass123" not in app_log

        # 第三层：校验 AI JSONL 与 Incident 故障快照包
        ai_lines = (tmp_path / "logs" / "ai" / f"{today}.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(ai_lines) == 1
        ai_evt = json.loads(ai_lines[0])
        assert ai_evt["error_code"] == "E-RTSP-002"
        assert ai_evt["metrics_snapshot"]["src_fps"] == 25.0
        assert len(ai_evt["recent_breadcrumbs"]) == 2
        assert ai_evt["context"]["rtsp_url"] == "rtsp://admin:***@10.0.0.1/live"
        assert ai_evt["exception"]["type"] == "TimeoutError"

        incidents = list((tmp_path / "logs" / "ai" / "incidents").glob("*.json"))
        assert len(incidents) == 1
        inc_data = json.loads(incidents[0].read_text(encoding="utf-8"))
        assert inc_data["error_code"] == "E-RTSP-002"
    finally:
        hub.close()


def test_dev_log_switches_and_biz_retention_cleanup(tmp_path: Path) -> None:
    logs_root = tmp_path / "logs"
    old_biz_dir = logs_root / "biz"
    old_biz_dir.mkdir(parents=True, exist_ok=True)
    old_date = (datetime.now() - timedelta(days=20)).strftime("%Y-%m-%d")
    recent_date = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    old_file = old_biz_dir / f"{old_date}.log"
    recent_file = old_biz_dir / f"{recent_date}.log"
    old_file.write_text("expired", encoding="utf-8")
    recent_file.write_text("keep", encoding="utf-8")

    cfg = LoggingConfig(
        root_dir=str(logs_root),
        biz=BizLogConfig(retention_days=15, dedup_window_sec=60.0),
        dev=DevLogConfig(
            enable_app_log=False,
            enable_error_log=True,
            enable_module_logs=False,
            console_enabled=False,
        ),
    )
    hub = LogHub(cfg)
    try:
        assert not old_file.exists()
        assert recent_file.exists()

        log = hub.get_logger("custom_mod", stream_id="cam_02")
        first = log.biz_warning("重复告警测试", code=ErrorCode.ALGO_TIMEOUT)
        second = log.biz_warning("重复告警测试", code=ErrorCode.ALGO_TIMEOUT)
        assert first is not None
        assert second is None  # 在 60s 去重窗口内被自动折叠

        assert not (logs_root / "dev" / "app.log").exists()
        assert not (logs_root / "dev" / "modules" / "custom_mod.log").exists()
    finally:
        hub.close()


def test_incident_cooldown_and_async_dev_handle_caching(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(dedup_window_sec=0.0),
        dev=DevLogConfig(level="INFO", console_enabled=False),
        ai=AiLogConfig(
            enable_incidents=True,
            incident_min_level="ERROR",
            incident_cooldown_sec=60.0,
        ),
    )
    hub = LogHub(cfg)
    try:
        log1 = hub.get_logger("algo_client", stream_id="cam_01")
        log2 = hub.get_logger("algo_client", stream_id="cam_02")

        # 低于 INFO 的 DEBUG 应直接短路，不产生开发日志
        log1.dev_debug("不应落盘的调试日志", secret="123456")

        # 同一流+同一错误码在 60s 冷却期内连续触发 5 次，只应生成 1 份 Incident 快照，但 AI JSONL 全量保留
        for i in range(5):
            log1.biz_error(f"算法接口异常 #{i}", code=ErrorCode.ALGO_HTTP_ERROR)

        # 不同流（cam_02）同错误码不受 cam_01 冷却影响，应独立生成 1 份快照
        log2.biz_error("2号工位算法接口异常", code=ErrorCode.ALGO_HTTP_ERROR)

        hub.flush()

        today = datetime.now().strftime("%Y-%m-%d")
        app_log = (tmp_path / "logs" / "dev" / "app.log").read_text(encoding="utf-8")
        assert "不应落盘的调试日志" not in app_log
        assert "算法接口异常 #4" in app_log

        ai_lines = (tmp_path / "logs" / "ai" / f"{today}.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(ai_lines) == 6

        incidents = list((tmp_path / "logs" / "ai" / "incidents").glob("*.json"))
        assert len(incidents) == 2
    finally:
        hub.close()
