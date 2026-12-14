from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from conftest import FailingRule, make_service_cfg, make_snapshot
from pydantic import ValidationError

from cv_stream_base.config import MultiStreamRuleConfig
from cv_stream_base.core.i18n import normalize_locale
from cv_stream_base.core.logging.hub import LogHub, _CompressingRotatingFileHandler
from cv_stream_base.core.logging.models import AiLogEvent, BizLogEntry
from cv_stream_base.core.logging.sanitizer import sanitize_text, sanitize_url, sanitize_value
from cv_stream_base.core.pipeline.models import AlgoAlert, Detection
from cv_stream_base.core.storage.database import AppDatabase
from cv_stream_base.rules.builtin_single import (
    ActionSequenceParams,
    ActionSequenceRule,
    ConsecutiveAlertRule,
    QcBranchFlowRule,
)
from cv_stream_base.rules.coordinator import RuleCoordinator
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleSpec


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
    assert "p@ss" not in cleaned_tb and "secret_tok" not in cleaned_tb
    assert "rtsp://:***@10.0.0.1/h264?token=***" in cleaned_tb

    secret_keys = (
        "x-api-key",
        "X_API_KEY",
        "api-key",
        "refresh_token",
        "client_secret",
        "private_key",
        "Cookie",
        "Authorization",
    )
    payload = {k: f"val_{i}" for i, k in enumerate(secret_keys)} | {"safe_count": 42}
    sanitized = sanitize_value(payload)
    assert all(sanitized[k] == "***" for k in secret_keys)
    assert sanitized["safe_count"] == 42


def test_loghub_sanitizes_tracebacks_escapes_log_injection_and_relativizes_source(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    hub = make_hub(enable_module_logs=False)
    hub.register_stream("cam_inj", name="Line1\nFAKE_LOG_LINE\r\n")
    logger = hub.get_logger("test_mod", stream_id="cam_inj")
    try:
        raise RuntimeError("connect failed for rtsp://admin:p@ss@10.0.0.5/live?token=tok_123")
    except RuntimeError as exc:
        logger.biz_error("Bad\nmsg\r\ninjection", exc=exc)
    assert hub.flush(timeout=3.0) is True

    biz_files = list((tmp_path / "logs" / "biz").glob("*.log"))
    assert len(biz_files) == 1
    biz_text = biz_files[0].read_text(encoding="utf-8")
    assert biz_text.count("\n") == 1 and "\\n" in biz_text and "FAKE_LOG_LINE" in biz_text

    err_log = (tmp_path / "logs" / "dev" / "error.log").read_text(encoding="utf-8")
    assert "p@ss" not in err_log and "tok_123" not in err_log
    assert "rtsp://admin:***@10.0.0.5/live?token=***" in err_log

    ai_files = list((tmp_path / "logs" / "ai").glob("*.jsonl"))
    assert len(ai_files) == 1
    ai_event = AiLogEvent.model_validate_json(ai_files[0].read_text(encoding="utf-8").strip())
    assert ai_event.exception is not None
    assert "p@ss" not in ai_event.exception.traceback and "tok_123" not in ai_event.exception.traceback
    assert ai_event.source is not None and not Path(ai_event.source.file).is_absolute()


def test_loghub_dedup_before_l2_l3_and_preserves_repeat_count_on_prune(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    hub = make_hub(dedup_window_sec=10.0, enable_module_logs=False)
    for _ in range(5):
        hub.emit_biz("WARNING", "mod_a", "dup_err", stream_id="cam_1", code="E100")
    assert hub.flush(timeout=3.0) is True
    assert (
        len(list((tmp_path / "logs" / "ai").glob("*.jsonl"))[0].read_text(encoding="utf-8").strip().splitlines()) == 1
    )

    with hub._lock:
        hub._last_dedup_prune = time.monotonic() - 120.0
        key = ("cam_1", "WARNING", "E100", "dup_err")
        ts, cnt = hub._dedup_state[key]
        hub._dedup_state[key] = (ts - 20.0, cnt)

    entry = hub.emit_biz("WARNING", "mod_a", "dup_err", stream_id="cam_1", code="E100")
    assert entry is not None and entry.repeat_count == 5


def test_loghub_query_history_limit_midnight_skew_flush_close_and_rollover(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    hub = make_hub(enable_module_logs=False, dev_retention_days=365)
    for h in hub._dev_root_logger.handlers:
        if isinstance(h, _CompressingRotatingFileHandler):
            assert h.backupCount <= 30

    old_entry = BizLogEntry(
        id="old1", ts="2025-01-01T23:59:59.900+00:00", level="INFO", stream_id="cam_1", message="midnight-entry"
    )
    expected_day = datetime.fromisoformat(old_entry.ts).astimezone().strftime("%Y-%m-%d")
    hub._enqueue(("biz", old_entry))
    assert hub.flush(timeout=3.0) is True
    assert (tmp_path / "logs" / "biz" / f"{expected_day}.jsonl").exists()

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
    assert [e.id for e in hub.query_biz_history("2025-01-02", limit=3)] == ["id_7", "id_8", "id_9"]
    assert hub.query_biz_history("2025-01-02", limit=0) == []

    hub.close()
    assert hub.flush(timeout=0.5) is False
    hub._enqueue(("biz", BizLogEntry(id="after", ts="2025-01-02T10:00:00.000+00:00", level="INFO", message="x")))
    assert hub._write_queue.empty()


def test_compressing_rotating_handler_handles_oserror_gracefully(tmp_path: Path) -> None:
    handler = _CompressingRotatingFileHandler(str(tmp_path / "app.log"), max_bytes=32, backup_count=3, compress=True)
    try:
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello world " * 5, None, None)
        with patch("cv_stream_base.core.logging.hub.gzip.open", side_effect=OSError("disk full")):
            handler.emit(record)
            handler.doRollover()
        assert not list(tmp_path.glob("*.gz.tmp"))
    finally:
        handler.close()


def test_database_utc_thread_cleanup_atomic_replace_and_like_escape(make_db: Callable[..., AppDatabase]) -> None:
    db = make_db()
    db.insert_event(stream_id="s1", event_type="test", level="WARNING", summary="utc check")
    events = db.query_events(stream_id="s1")
    assert len(events) == 1 and events[0]["ts"].endswith("+00:00")

    for _ in range(12):
        th = threading.Thread(target=db.health_check)
        th.start()
        th.join()
    db.health_check()
    assert len(db._read_conns) <= 2

    svc1 = make_service_cfg("svc_1", name="Svc 1")
    db.replace_inference_services([svc1])
    with pytest.raises(sqlite3.IntegrityError):
        db.replace_inference_services([svc1, svc1])
    assert [s.service_id for s in db.list_inference_services()] == ["svc_1"]

    rule1 = MultiStreamRuleConfig(rule_id="mr_1", name="Rule 1", rule="multi_sync", stream_ids=["s1", "s2"])
    db.replace_multi_rules([rule1])
    with pytest.raises(sqlite3.IntegrityError):
        db.replace_multi_rules([rule1, rule1])
    assert [r.rule_id for r in db.list_multi_rules()] == ["mr_1"]

    db.insert_biz_log(
        BizLogEntry(id="b1", ts="2026-01-01T00:00:00+00:00", level="INFO", message="100% pass_ok \\path"), "2026-01-01"
    )
    db.insert_biz_log(
        BizLogEntry(id="b2", ts="2026-01-01T00:00:01+00:00", level="INFO", message="1000 passXok other"), "2026-01-01"
    )
    for kw in ("100%", "pass_ok", "\\path"):
        assert [e.id for e in db.query_biz_logs(keyword=kw)] == ["b1"]

    db.close()
    assert len(db._read_conns) == 0


def test_coordinator_strips_rendered_image_skips_empty_and_isolates_rule_errors() -> None:
    class _OkRule:
        def evaluate(self, latest: dict[str, FrameInferenceSnapshot], **_kwargs: object) -> list[AlgoAlert]:
            assert latest["cam_01"].result.rendered_image is None
            return [AlgoAlert(message="ok-alert", level="WARNING")]

    def _spec(name: str, factory: object) -> RuleSpec:
        return RuleSpec(
            name=name,
            scope="multi",
            label_key="api.rule.multi_sync_label",
            description_key="api.rule.multi_sync_desc",
            params_model=ActionSequenceParams,
            factory=factory,  # type: ignore[arg-type]
        )

    coord = RuleCoordinator(
        multi_rule_specs={
            "fail_rule": _spec("fail_rule", lambda _p: FailingRule()),
            "ok_rule": _spec("ok_rule", lambda _p: _OkRule()),
        }
    )
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    snap = make_snapshot("cam_01", "Name-cam_01", rendered_image=img)
    assert coord.publish(snap) == [] and coord._latest == {}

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
    rule = ConsecutiveAlertRule(
        {"min_consecutive_frames": 3, "window_size": 5, "min_hits_in_window": 3, "cooldown_sec": 0.0}
    )
    det = Detection(label="person", state="helmet_missing", score=0.95, bbox=[0, 0, 10, 10], is_alert=True)
    assert rule.evaluate(make_snapshot(mono_ts=1.0, detections=[det])) == []
    assert rule.evaluate(make_snapshot(mono_ts=2.0, detections=[det])) == []
    assert rule.evaluate(make_snapshot(mono_ts=3.0, detections=[])) == []
    alerts = rule.evaluate(make_snapshot(mono_ts=4.0, detections=[det]))
    assert len(alerts) == 1 and alerts[0].message_params["frames"] == 3

    for bad_labels in ("a,b,c", "a,b,c,d,e,f"):
        with pytest.raises(ValidationError):
            ActionSequenceParams(step_labels=bad_labels)
    assert ActionSequenceParams(step_labels=" s1 , s2 , s3 , s4 , s5 ").step_labels == "s1,s2,s3,s4,s5"

    seq_rule = ActionSequenceRule({"demo_step_interval_sec": 2.0})
    seq_rule.evaluate(make_snapshot(mono_ts=0.0))
    assert seq_rule._entered_mono == 0.0
    seq_rule.evaluate(make_snapshot(mono_ts=0.0))
    assert seq_rule._step_index == 0

    qc_rule = QcBranchFlowRule({"demo_step_interval_sec": 2.0})
    qc_rule.evaluate(make_snapshot(mono_ts=0.0))
    assert qc_rule._entered_mono == 0.0
    qc_rule.evaluate(make_snapshot(mono_ts=0.0))
    assert qc_rule._step_index == 0


def test_normalize_locale_rejects_invalid_q_values() -> None:
    for header in ("en-US;q=0", "en-US;q=-0.5", "en-US;q=nan, zh-CN;q=0.5", "en-US;q=inf, zh-CN;q=0.5"):
        assert normalize_locale(header, fallback="zh-CN") == "zh-CN"
    assert normalize_locale("en-US;Q=0.9, zh-CN;Q=0.5", fallback="zh-CN") == "en-US"
