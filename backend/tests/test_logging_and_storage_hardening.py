from __future__ import annotations

import asyncio
import gzip
import json
import queue
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cv_stream_base.api.routes_logs import router as logs_router
from cv_stream_base.config import (
    AiLogConfig,
    BizLogConfig,
    DevLogConfig,
    LoggingConfig,
)
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.logging.hub import _CompressingRotatingFileHandler
from cv_stream_base.core.storage import AppDatabase


def test_incident_filtering_skips_normal_biz_error_and_allows_system_fault(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(dedup_window_sec=0.0, write_sqlite=False),
        dev=DevLogConfig(console_enabled=False),
        ai=AiLogConfig(
            enable_incidents=True,
            incident_min_level="ERROR",
            incident_cooldown_sec=0.0,
        ),
    )
    hub = LogHub(cfg)
    try:
        # 1) 普通业务规则 ERROR（无 error_code、无 exc、is_system_fault=False）：只写 AI NDJSON，不生成 Incident 快照
        hub.emit_biz(
            "ERROR",
            "rule_engine",
            "检测到未佩戴安全帽告警",
            stream_id="cam_01",
        )
        hub.flush()

        today = datetime.now().strftime("%Y-%m-%d")
        ai_lines = (tmp_path / "logs" / "ai" / f"{today}.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(ai_lines) == 1
        assert list((tmp_path / "logs" / "ai" / "incidents").glob("*.json")) == []

        # 2) 显式标记 is_system_fault=True 的 ERROR：必须生成 Incident 快照
        hub.emit_biz(
            "ERROR",
            "pipeline_watchdog",
            "推流进程意外退出",
            stream_id="cam_01",
            is_system_fault=True,
        )
        # 3) 携带 error_code 的 ERROR：必须生成 Incident 快照
        hub.emit_biz(
            "ERROR",
            "rtsp_ingest",
            "RTSP 超时",
            stream_id="cam_02",
            code=ErrorCode.RTSP_READ_TIMEOUT,
        )
        # 4) 携带 exception 的 ERROR：必须生成 Incident 快照
        hub.emit_biz(
            "ERROR",
            "algo_client",
            "推理反序列化失败",
            stream_id="cam_03",
            exc=RuntimeError("bad json"),
        )
        hub.flush()

        incidents = list((tmp_path / "logs" / "ai" / "incidents").glob("*.json"))
        assert len(incidents) == 3
    finally:
        hub.close()


def test_multi_generation_gzip_rollover_respects_backup_count(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    handler = _CompressingRotatingFileHandler(
        str(log_path),
        max_bytes=32,
        backup_count=3,
        compress=True,
    )
    try:
        for gen in range(1, 6):
            log_path.write_text(f"generation-{gen}-payload", encoding="utf-8")
            handler.doRollover()

        assert (tmp_path / "app.log.1.gz").exists()
        assert (tmp_path / "app.log.2.gz").exists()
        assert (tmp_path / "app.log.3.gz").exists()
        assert not (tmp_path / "app.log.4.gz").exists()
        assert not (tmp_path / "app.log.1").exists()

        with gzip.open(tmp_path / "app.log.1.gz", "rt", encoding="utf-8") as fh:
            assert fh.read() == "generation-5-payload"
        with gzip.open(tmp_path / "app.log.2.gz", "rt", encoding="utf-8") as fh:
            assert fh.read() == "generation-4-payload"
        with gzip.open(tmp_path / "app.log.3.gz", "rt", encoding="utf-8") as fh:
            assert fh.read() == "generation-3-payload"
    finally:
        handler.close()


def test_query_biz_history_and_route_reject_path_traversal(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(write_sqlite=True, dedup_window_sec=0.0),
        dev=DevLogConfig(console_enabled=False),
    )
    hub = LogHub(cfg, db=db)
    app = FastAPI()
    app.include_router(logs_router)
    app.state.log_hub = hub
    app.state.db = db

    try:
        for bad_date in ("../2026-01-01", "../../etc/passwd", "2026-13-01", "2026-01-1", "2026/01/01"):
            with pytest.raises(ValueError):
                hub.query_biz_history(bad_date)

        with TestClient(app) as client:
            res = client.get("/api/logs/biz/history", params={"date": "../../etc/passwd"})
            assert res.status_code == 400
            res_invalid = client.get("/api/logs/biz/history", params={"date": "2026-99-99"})
            assert res_invalid.status_code == 400
    finally:
        hub.close()
        db.close()


def test_loghub_resilience_lifecycle_and_record_event(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "events.db")
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(write_sqlite=True, dedup_window_sec=0.0),
        dev=DevLogConfig(console_enabled=False, enable_module_logs=True),
    )
    hub = LogHub(cfg, db=db)
    try:
        assert hub.is_writer_alive() is True

        # unregister_stream 应彻底清理关联状态
        hub.register_stream("cam_tmp", name="临时工位", metrics_provider=lambda: {"fps": 10})
        hub.add_breadcrumb("ingest", "started", stream_id="cam_tmp")
        assert len(hub.get_breadcrumbs("cam_tmp")) == 1
        hub.unregister_stream("cam_tmp")
        assert hub.get_breadcrumbs("cam_tmp") == []

        # record_event 异步写入 events 表并可通过 /api/logs/biz/events 查询
        hub.record_event(
            stream_id="cam_01",
            event_type="safety_intrusion",
            level="WARNING",
            summary="人员进入危险区",
            task_id="task_42",
            detail={"zone": "A1"},
        )
        hub.flush()

        app = FastAPI()
        app.include_router(logs_router)
        app.state.log_hub = hub
        app.state.db = db
        with TestClient(app) as client:
            res = client.get("/api/logs/biz/events", params={"stream_id": "cam_01", "task_id": "task_42"})
            assert res.status_code == 200
            items = res.json()["items"]
            assert len(items) == 1
            assert items[0]["summary"] == "人员进入危险区"
            assert items[0]["detail"] == {"zone": "A1"}

        # 验证队列满时记录 dropped_count
        small_q: queue.Queue[tuple[str, object] | None] = queue.Queue(maxsize=1)
        small_q.put_nowait(("noop", None))
        orig_q = hub._write_queue
        hub._write_queue = small_q  # type: ignore[assignment]
        try:
            hub._enqueue(("noop2", None))
            assert hub.dropped_count == 1
        finally:
            hub._write_queue = orig_q

        # 触发模块 logger 后关闭，验证 handler 被解绑
        hub.get_logger("mod_leak_check").dev_info("hello")
        hub.flush()
    finally:
        hub.close()
        db.close()

    assert hub.is_writer_alive() is False


def test_sse_replay_strips_voice_and_deduplicates_overlap(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        root_dir=str(tmp_path / "logs"),
        biz=BizLogConfig(write_sqlite=False, dedup_window_sec=0.0),
        dev=DevLogConfig(console_enabled=False),
    )
    hub = LogHub(cfg)
    try:
        # 1) 先写入一条带 voice 的历史日志到内存缓冲
        buffered = hub.emit_biz(
            "WARNING",
            "rules",
            "历史告警",
            stream_id="cam_01",
            voice={"text": "请佩戴安全帽"},
        )
        assert buffered is not None

        app = FastAPI()
        app.include_router(logs_router)
        app.state.log_hub = hub

        async def _run_sse() -> list[dict[str, object]]:
            from starlette.requests import Request

            scope = {
                "type": "http",
                "method": "GET",
                "path": "/api/logs/biz/stream",
                "query_string": b"replay=10",
                "headers": [],
                "app": app,
            }
            disconnect_calls = 0
            done_event = asyncio.Event()

            async def _receive() -> dict[str, object]:
                nonlocal disconnect_calls
                disconnect_calls += 1
                await done_event.wait()
                return {"type": "http.disconnect"}

            req = Request(scope, receive=_receive)
            # 直接调用路由拿到 StreamingResponse
            from cv_stream_base.api.routes_logs import stream_biz_logs

            resp = await stream_biz_logs(req, stream_id=None, replay=10)

            sub_loop = asyncio.get_running_loop()
            assert len(hub._sse_subscribers) == 1
            _, sub_q = hub._sse_subscribers[0]

            chunks: list[dict[str, object]] = []
            gen = resp.body_iterator

            # 先消费补发阶段的第一条（buffered），此时 event_generator 已记录 replayed_ids
            first_raw = await anext(gen)  # type: ignore[arg-type]
            first_text = first_raw if isinstance(first_raw, str) else first_raw.decode("utf-8")
            for line in first_text.splitlines():
                if line.startswith("data: "):
                    chunks.append(json.loads(line[6:]))

            # 模拟补发窗口竞态：把已补发的同一条日志再次塞进订阅队列，随后再发一条新实时日志
            sub_q.put_nowait(buffered)
            live_entry = hub.emit_biz(
                "WARNING",
                "rules",
                "实时告警",
                stream_id="cam_01",
                voice={"text": "实时语音播报"},
            )
            assert live_entry is not None
            await asyncio.sleep(0)

            try:
                async for raw in gen:  # type: ignore[union-attr]
                    text = raw if isinstance(raw, str) else raw.decode("utf-8")
                    for line in text.splitlines():
                        if line.startswith("data: "):
                            chunks.append(json.loads(line[6:]))
                    if len(chunks) >= 2:
                        break
            finally:
                done_event.set()
            await sub_loop.shutdown_asyncgens()
            return chunks

        received = asyncio.run(_run_sse())
        # 应只收到 2 条（1 条 replay + 1 条 live），重复入队的 buffered 被去重跳过
        assert len(received) == 2
        assert received[0]["id"] == buffered.id
        assert received[0]["voice"] is None  # replay 必须剥离 voice
        assert received[1]["message"] == "实时告警"
        assert received[1]["voice"] == {"text": "实时语音播报"}
    finally:
        hub.close()


def test_wal_concurrent_read_write_prune_and_health_check(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "wal_test.db")
    try:
        assert db.health_check() is True

        # 验证事件过期清理与 LogHub.cleanup_expired_logs 联动
        old_iso = (datetime.now() - timedelta(days=20)).astimezone().isoformat(timespec="milliseconds")
        recent_iso = datetime.now().astimezone().isoformat(timespec="milliseconds")
        with db._lock:
            db._conn.execute(
                """
                INSERT INTO events (id, ts, stream_id, event_type, level, summary)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("evt_old", old_iso, "cam_01", "test", "INFO", "expired"),
            )
            db._conn.execute(
                """
                INSERT INTO events (id, ts, stream_id, event_type, level, summary)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("evt_new", recent_iso, "cam_01", "test", "INFO", "fresh"),
            )
            db._conn.commit()

        cutoff_iso = (datetime.now() - timedelta(days=10)).astimezone().isoformat(timespec="milliseconds")
        deleted = db.prune_events_before(cutoff_iso)
        assert deleted == 1
        remaining = db.query_events(stream_id="cam_01")
        assert [e["id"] for e in remaining] == ["evt_new"]

        # 多线程并发读写 WAL 数据库
        errors: list[BaseException] = []

        def _writer() -> None:
            try:
                for i in range(40):
                    db.insert_event(
                        stream_id="cam_concurrent",
                        event_type="heartbeat",
                        level="INFO",
                        summary=f"write-{i}",
                    )
                    time.sleep(0.001)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        def _reader() -> None:
            try:
                for _ in range(40):
                    assert db.health_check() is True
                    db.query_events(stream_id="cam_concurrent", limit=10)
                    time.sleep(0.001)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=_writer)] + [threading.Thread(target=_reader) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert errors == []
        assert len(db.query_events(stream_id="cam_concurrent", limit=100)) == 40
    finally:
        db.close()

    assert db.health_check() is False
