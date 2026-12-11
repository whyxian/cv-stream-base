from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from pydantic import ValidationError

from cv_stream_base.config import (
    AiLogConfig,
    BizLogConfig,
    DevLogConfig,
    InferenceServiceConfig,
    LoggingConfig,
    MultiStreamRuleConfig,
)
from cv_stream_base.core.i18n import normalize_locale
from cv_stream_base.core.logging.hub import LogHub, _CompressingRotatingFileHandler
from cv_stream_base.core.logging.models import AiLogEvent, BizLogEntry
from cv_stream_base.core.logging.sanitizer import sanitize_text, sanitize_url, sanitize_value
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, Detection
from cv_stream_base.core.storage.database import AppDatabase
from cv_stream_base.rules.builtin_single import (
    ActionSequenceParams,
    ActionSequenceRule,
    ConsecutiveAlertRule,
    QcBranchFlowRule,
)
from cv_stream_base.rules.coordinator import RuleCoordinator
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleSpec


def _make_snapshot(
    stream_id: str = "cam_01",
    *,
    frame_id: int = 1,
    mono_ts: float = 10.0,
    wall_ts: float = 1700000010.0,
    detections: list[Detection] | None = None,
    rendered_image: np.ndarray | None = None,
) -> FrameInferenceSnapshot:
    return FrameInferenceSnapshot(
        stream_id=stream_id,
        stream_name=f"Name-{stream_id}",
        frame_id=frame_id,
        mono_ts=mono_ts,
        wall_ts=wall_ts,
        result=AlgoResult(
            detections=detections or [],
            rendered_image=rendered_image,
        ),
    )


def test_sanitizer_masks_at_in_password_empty_user_query_params_and_keys() -> None:
    assert sanitize_url("rtsp://admin:p@ss@w0rd@10.0.0.1:554/stream") == "rtsp://admin:***@10.0.0.1:554/stream"
    assert sanitize_url("rtsp://:secret@10.0.0.1/live") == "rtsp://:***@10.0.0.1/live"
    assert sanitize_url("rtsp://:p@ss@10.0.0.1/live") == "rtsp://:***@10.0.0.1/live"

    assert (
        sanitize_url("https://api.example.com/infer?token=abc123&foo=1&api_key=sk-999")
        == "https://api.example.com/infer?token=***&foo=1&api_key=***"
    )
    assert (
        sanitize_url("https://api.example.com/auth?refresh_token=rt_1&X-API-Key=k1")
        == "https://api.example.com/auth?refresh_token=***&X-API-Key=***"
    )

    tb_text = (
        'Traceback:\n  File "app.py", line 10\n'
        "RuntimeError: failed to connect rtsp://:p@ss@10.0.0.1/h264?token=secret_tok"
    )
    cleaned_tb = sanitize_text(tb_text)
    assert "p@ss" not in cleaned_tb
    assert "secret_tok" not in cleaned_tb
    assert "rtsp://:***@10.0.0.1/h264?token=***" in cleaned_tb

    payload = {
        "x-api-key": "k1",
        "X_API_KEY": "k2",
        "api-key": "k3",
        "refresh_token": "r1",
        "client_secret": "cs1",
        "private_key": "pk1",
        "Cookie": "sid=123",
        "Authorization": "Bearer xyz",
        "safe_count": 42,
    }
    sanitized = sanitize_value(payload)
    for k in (
        "x-api-key",
        "X_API_KEY",
        "api-key",
        "refresh_token",
        "client_secret",
        "private_key",
        "Cookie",
        "Authorization",
    ):
        assert sanitized[k] == "***"
    assert sanitized["safe_count"] == 42


def test_loghub_sanitizes_tracebacks_escapes_log_injection_and_relativizes_source(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(write_jsonl=True, write_sqlite=False),
        dev=DevLogConfig(console_enabled=False, enable_module_logs=False),
        ai=AiLogConfig(enable_incidents=False),
    )
    hub = LogHub(cfg)
    try:
        hub.register_stream("cam_inj", name="Line1\nFAKE_LOG_LINE\r\n")
        logger = hub.get_logger("test_mod", stream_id="cam_inj")
        try:
            raise RuntimeError("connect failed for rtsp://admin:p@ss@10.0.0.5/live?token=tok_123")
        except RuntimeError as exc:
            logger.biz_error("Bad\nmsg\r\ninjection", exc=exc)

        assert hub.flush(timeout=3.0) is True

        # 1) 验证 L1 明文日志转义了换行符，防止日志注入
        biz_files = list((tmp_path / "logs" / "biz").glob("*.log"))
        assert len(biz_files) == 1
        biz_text = biz_files[0].read_text(encoding="utf-8")
        assert biz_text.count("\n") == 1
        assert "\\n" in biz_text
        assert "FAKE_LOG_LINE" in biz_text

        # 2) 验证 L2 error.log 脱敏了异常堆栈中的凭据
        err_log = (tmp_path / "logs" / "dev" / "error.log").read_text(encoding="utf-8")
        assert "p@ss" not in err_log
        assert "tok_123" not in err_log
        assert "rtsp://admin:***@10.0.0.5/live?token=***" in err_log

        # 3) 验证 L3 AI 事件脱敏了 traceback 且 SourceLocation.file 为相对路径
        ai_files = list((tmp_path / "logs" / "ai").glob("*.jsonl"))
        assert len(ai_files) == 1
        ai_event = AiLogEvent.model_validate_json(ai_files[0].read_text(encoding="utf-8").strip())
        assert ai_event.exception is not None
        assert "p@ss" not in ai_event.exception.traceback
        assert "tok_123" not in ai_event.exception.traceback
        assert ai_event.source is not None
        assert not Path(ai_event.source.file).is_absolute()
    finally:
        hub.close()


def test_loghub_dedup_before_l2_l3_and_preserves_repeat_count_on_prune(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(dedup_window_sec=10.0, write_jsonl=True, write_sqlite=False),
        dev=DevLogConfig(console_enabled=False, enable_module_logs=False),
        ai=AiLogConfig(enable_incidents=False),
    )
    hub = LogHub(cfg)
    try:
        # 1) 连续发送 5 条相同告警，仅第 1 条应进入 L2/L3 与 L1
        for _ in range(5):
            hub.emit_biz("WARNING", "mod_a", "dup_err", stream_id="cam_1", code="E100")
        assert hub.flush(timeout=3.0) is True

        ai_lines = list((tmp_path / "logs" / "ai").glob("*.jsonl"))[0].read_text(encoding="utf-8").strip().splitlines()
        assert len(ai_lines) == 1

        # 2) 模拟窗口过期且触发 _last_dedup_prune 清理：repeat_count 仍应保留为 5
        with hub._lock:
            hub._last_dedup_prune = time.monotonic() - 120.0
            key = ("cam_1", "WARNING", "E100", "dup_err")
            ts, cnt = hub._dedup_state[key]
            hub._dedup_state[key] = (ts - 20.0, cnt)

        entry = hub.emit_biz("WARNING", "mod_a", "dup_err", stream_id="cam_1", code="E100")
        assert entry is not None
        assert entry.repeat_count == 5
    finally:
        hub.close()


def test_loghub_query_history_limit_midnight_skew_flush_close_and_rollover(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(write_jsonl=True, write_sqlite=False),
        dev=DevLogConfig(console_enabled=False, enable_module_logs=False, retention_days=365),
        ai=AiLogConfig(enable_incidents=False),
    )
    hub = LogHub(cfg)
    try:
        # 1) backupCount 应受上限约束，不直接等于 retention_days=365
        for h in hub._dev_root_logger.handlers:
            if isinstance(h, _CompressingRotatingFileHandler):
                assert h.backupCount <= 30

        # 2) 验证按 entry.ts 转换后的本地日历日期归档（防止跨午夜写错文件）
        old_entry = BizLogEntry(
            id="old1",
            ts="2025-01-01T23:59:59.900+00:00",
            level="INFO",
            stream_id="cam_1",
            message="midnight-entry",
        )
        expected_day = datetime.fromisoformat(old_entry.ts).astimezone().strftime("%Y-%m-%d")
        hub._enqueue(("biz", old_entry))
        assert hub.flush(timeout=3.0) is True
        assert (tmp_path / "logs" / "biz" / f"{expected_day}.jsonl").exists()

        # 3) 验证 query_biz_history 流式有界返回最新 limit 条
        for i in range(10):
            hub._enqueue(
                (
                    "biz",
                    BizLogEntry(
                        id=f"id_{i}",
                        ts=f"2025-01-02T10:00:0{i}.000+00:00",
                        level="INFO",
                        stream_id="cam_1",
                        message=f"msg_{i}",
                    ),
                )
            )
        assert hub.flush(timeout=3.0) is True
        limited = hub.query_biz_history("2025-01-02", limit=3)
        assert [e.id for e in limited] == ["id_7", "id_8", "id_9"]
        assert hub.query_biz_history("2025-01-02", limit=0) == []
    finally:
        hub.close()

    # 4) close() 后 _enqueue() 应立即短路且 flush() 返回 False
    assert hub.flush(timeout=0.5) is False
    hub._enqueue(("biz", BizLogEntry(id="after", ts="2025-01-02T10:00:00.000+00:00", level="INFO", message="x")))
    assert hub._write_queue.empty()


def test_compressing_rotating_handler_handles_oserror_gracefully(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    handler = _CompressingRotatingFileHandler(str(log_path), max_bytes=32, backup_count=3, compress=True)
    try:
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello world " * 5, None, None)
        with patch("cv_stream_base.core.logging.hub.gzip.open", side_effect=OSError("disk full")):
            handler.emit(record)
            handler.doRollover()
        # 即使压缩失败，也未抛异常且未残留 .gz.tmp
        assert not list(tmp_path.glob("*.gz.tmp"))
    finally:
        handler.close()


def test_database_utc_thread_cleanup_atomic_replace_and_like_escape(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "test.db")
    try:
        # 1) UTC ISO 时间戳
        db.insert_event(stream_id="s1", event_type="test", level="WARNING", summary="utc check")
        events = db.query_events(stream_id="s1")
        assert len(events) == 1
        assert events[0]["ts"].endswith("+00:00")

        # 2) 短生命周期线程不泄漏 _read_conns
        def _worker() -> None:
            db.health_check()

        for _ in range(12):
            th = threading.Thread(target=_worker)
            th.start()
            th.join()
        # 触发一次主线程读以清理已退出线程
        db.health_check()
        assert len(db._read_conns) <= 2

        # 3) replace_inference_services 与 replace_multi_rules 事务回滚
        svc1 = InferenceServiceConfig(service_id="svc_1", name="Svc 1", driver="mock_json")
        db.replace_inference_services([svc1])
        with pytest.raises(sqlite3.IntegrityError):
            db.replace_inference_services([svc1, svc1])
        assert [s.service_id for s in db.list_inference_services()] == ["svc_1"]

        rule1 = MultiStreamRuleConfig(rule_id="mr_1", name="Rule 1", rule="multi_sync", stream_ids=["s1", "s2"])
        db.replace_multi_rules([rule1])
        with pytest.raises(sqlite3.IntegrityError):
            db.replace_multi_rules([rule1, rule1])
        assert [r.rule_id for r in db.list_multi_rules()] == ["mr_1"]

        # 4) query_biz_logs LIKE 转义 %, _, \
        db.insert_biz_log(
            BizLogEntry(id="b1", ts="2026-01-01T00:00:00+00:00", level="INFO", message="100% pass_ok \\path"),
            "2026-01-01",
        )
        db.insert_biz_log(
            BizLogEntry(id="b2", ts="2026-01-01T00:00:01+00:00", level="INFO", message="1000 passXok other"),
            "2026-01-01",
        )
        assert [e.id for e in db.query_biz_logs(keyword="100%")] == ["b1"]
        assert [e.id for e in db.query_biz_logs(keyword="pass_ok")] == ["b1"]
        assert [e.id for e in db.query_biz_logs(keyword="\\path")] == ["b1"]
    finally:
        db.close()
        assert len(db._read_conns) == 0


def test_coordinator_strips_rendered_image_skips_empty_and_isolates_rule_errors() -> None:
    class _FailingRule:
        def evaluate(self, *_args: object, **_kwargs: object) -> list[AlgoAlert]:
            raise RuntimeError("boom")

    class _OkRule:
        def evaluate(self, latest: dict[str, FrameInferenceSnapshot], **_kwargs: object) -> list[AlgoAlert]:
            # 确认存储的快照已剥离 rendered_image
            assert latest["cam_01"].result.rendered_image is None
            return [AlgoAlert(message="ok-alert", level="WARNING")]

    specs = {
        "fail_rule": RuleSpec(
            name="fail_rule",
            scope="multi",
            label_key="api.rule.multi_sync_label",
            description_key="api.rule.multi_sync_desc",
            params_model=ActionSequenceParams,
            factory=lambda _p: _FailingRule(),
        ),
        "ok_rule": RuleSpec(
            name="ok_rule",
            scope="multi",
            label_key="api.rule.multi_sync_label",
            description_key="api.rule.multi_sync_desc",
            params_model=ActionSequenceParams,
            factory=lambda _p: _OkRule(),
        ),
    }
    coord = RuleCoordinator(multi_rule_specs=specs)

    # 1) 无规则时不缓存快照
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    snap = _make_snapshot("cam_01", rendered_image=img)
    assert coord.publish(snap) == []
    assert coord._latest == {}

    # 2) 配置规则后，失败规则不影响成功规则，且调用方原 snapshot.result.rendered_image 未被篡改
    coord.configure(
        [
            MultiStreamRuleConfig(rule_id="r_fail", name="Fail", rule="fail_rule", stream_ids=["cam_01", "cam_02"]),
            MultiStreamRuleConfig(rule_id="r_ok", name="Ok", rule="ok_rule", stream_ids=["cam_01", "cam_02"]),
        ]
    )
    alerts = coord.publish(snap)
    assert [a.message for a in alerts] == ["ok-alert"]
    assert snap.result.rendered_image is img
    assert coord._latest["cam_01"].result.rendered_image is None


def test_builtin_single_rules_window_hits_zero_mono_ts_and_label_validation() -> None:
    # 1) ConsecutiveAlertRule 滑窗触发时应上报 window_hits 而非 consecutive_hits=1
    rule = ConsecutiveAlertRule(
        {"min_consecutive_frames": 3, "window_size": 5, "min_hits_in_window": 3, "cooldown_sec": 0.0}
    )
    det = Detection(label="person", state="helmet_missing", score=0.95, bbox=[0, 0, 10, 10], is_alert=True)
    assert rule.evaluate(_make_snapshot(mono_ts=1.0, detections=[det])) == []
    assert rule.evaluate(_make_snapshot(mono_ts=2.0, detections=[det])) == []
    assert rule.evaluate(_make_snapshot(mono_ts=3.0, detections=[])) == []
    alerts = rule.evaluate(_make_snapshot(mono_ts=4.0, detections=[det]))
    assert len(alerts) == 1
    assert alerts[0].message_params["frames"] == 3

    # 2) ActionSequenceParams 校验必须为 5 个非空标签
    with pytest.raises(ValidationError):
        ActionSequenceParams(step_labels="a,b,c")
    with pytest.raises(ValidationError):
        ActionSequenceParams(step_labels="a,b,c,d,e,f")
    valid = ActionSequenceParams(step_labels=" s1 , s2 , s3 , s4 , s5 ")
    assert valid.step_labels == "s1,s2,s3,s4,s5"

    # 3) mono_ts=0.0 时不应被误判为未初始化
    seq_rule = ActionSequenceRule({"demo_step_interval_sec": 2.0})
    seq_rule.evaluate(_make_snapshot(mono_ts=0.0))
    assert seq_rule._entered_mono == 0.0
    seq_rule.evaluate(_make_snapshot(mono_ts=0.0))
    assert seq_rule._step_index == 0

    qc_rule = QcBranchFlowRule({"demo_step_interval_sec": 2.0})
    qc_rule.evaluate(_make_snapshot(mono_ts=0.0))
    assert qc_rule._entered_mono == 0.0
    qc_rule.evaluate(_make_snapshot(mono_ts=0.0))
    assert qc_rule._step_idx == 0


def test_normalize_locale_rejects_invalid_q_values() -> None:
    assert normalize_locale("en-US;q=0", fallback="zh-CN") == "zh-CN"
    assert normalize_locale("en-US;q=-0.5", fallback="zh-CN") == "zh-CN"
    assert normalize_locale("en-US;q=nan, zh-CN;q=0.5", fallback="zh-CN") == "zh-CN"
    assert normalize_locale("en-US;q=inf, zh-CN;q=0.5", fallback="zh-CN") == "zh-CN"
    assert normalize_locale("en-US;Q=0.9, zh-CN;Q=0.5", fallback="zh-CN") == "en-US"
