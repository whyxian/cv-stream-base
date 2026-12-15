from __future__ import annotations

import asyncio
import gzip
import json
import queue
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cv_stream_base.api import register_exception_handlers
from cv_stream_base.api.routes_logs import router as logs_router
from cv_stream_base.core.logging import BizLogEntry, ErrorCode, LogHub
from cv_stream_base.core.logging.hub import _CompressingRotatingFileHandler
from cv_stream_base.core.storage import AppDatabase


def test_incident_filtering_skips_normal_biz_error_and_allows_system_fault(
    tmp_path: Path, make_hub: Callable[..., LogHub]
) -> None:
    hub = make_hub(enable_incidents=True)
    hub.emit_biz("ERROR", "rule_engine", "检测到未佩戴安全帽告警", stream_id="cam_01")
    hub.flush()

    today = datetime.now().strftime("%Y-%m-%d")
    assert len((tmp_path / "logs" / "ai" / f"{today}.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    assert list((tmp_path / "logs" / "ai" / "incidents").glob("*.json")) == []

    hub.emit_biz("ERROR", "pipeline_watchdog", "推流进程意外退出", stream_id="cam_01", is_system_fault=True)
    hub.emit_biz("ERROR", "rtsp_ingest", "RTSP 超时", stream_id="cam_02", code=ErrorCode.RTSP_READ_TIMEOUT)
    hub.emit_biz("ERROR", "algo_client", "推理反序列化失败", stream_id="cam_03", exc=RuntimeError("bad json"))
    hub.flush()

    assert len(list((tmp_path / "logs" / "ai" / "incidents").glob("*.json"))) == 3


def test_multi_generation_gzip_rollover_respects_backup_count(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    handler = _CompressingRotatingFileHandler(str(log_path), max_bytes=32, backup_count=3, compress=True)
    try:
        for gen in range(1, 6):
            log_path.write_text(f"generation-{gen}-payload", encoding="utf-8")
            handler.doRollover()

        for i in (1, 2, 3):
            assert (tmp_path / f"app.log.{i}.gz").exists()
        assert not (tmp_path / "app.log.4.gz").exists()
        assert not (tmp_path / "app.log.1").exists()

        for i, expected_gen in ((1, 5), (2, 4), (3, 3)):
            with gzip.open(tmp_path / f"app.log.{i}.gz", "rt", encoding="utf-8") as fh:
                assert fh.read() == f"generation-{expected_gen}-payload"
    finally:
        handler.close()


def test_query_biz_history_and_route_reject_path_traversal(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db("app.db")
    hub = make_hub(db=db, write_sqlite=True)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(logs_router)
    app.state.log_hub, app.state.db = hub, db

    for bad_date in ("../2026-01-01", "../../etc/passwd", "2026-13-01", "2026-01-1", "2026/01/01"):
        with pytest.raises(ValueError):
            hub.query_biz_history(bad_date)

    with TestClient(app) as client:
        assert client.get("/api/logs/biz/history", params={"date": "../../etc/passwd"}).status_code == 400
        assert client.get("/api/logs/biz/history", params={"date": "2026-99-99"}).status_code == 400


def test_loghub_resilience_lifecycle_and_record_event(
    make_db: Callable[..., AppDatabase], make_hub: Callable[..., LogHub]
) -> None:
    db = make_db("events.db")
    hub = make_hub(db=db, write_sqlite=True)
    assert hub.is_writer_alive() is True

    hub.register_stream("cam_tmp", name="临时工位", metrics_provider=lambda: {"fps": 10})
    hub.add_breadcrumb("ingest", "started", stream_id="cam_tmp")
    assert len(hub.get_breadcrumbs("cam_tmp")) == 1
    hub.unregister_stream("cam_tmp")
    assert hub.get_breadcrumbs("cam_tmp") == []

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
    register_exception_handlers(app)
    app.include_router(logs_router)
    app.state.log_hub, app.state.db = hub, db
    with TestClient(app) as client:
        res = client.get("/api/logs/biz/events", params={"stream_id": "cam_01", "task_id": "task_42"})
        assert res.status_code == 200
        items = res.json()["data"]["items"]
        assert len(items) == 1 and items[0]["summary"] == "人员进入危险区" and items[0]["detail"] == {"zone": "A1"}

    small_q: queue.Queue[tuple[str, object] | None] = queue.Queue(maxsize=1)
    small_q.put_nowait(("noop", None))
    orig_q = hub._write_queue
    hub._write_queue = small_q  # type: ignore[assignment]
    try:
        hub._enqueue(("noop2", None))
        assert hub.dropped_count == 1
    finally:
        hub._write_queue = orig_q

    hub.get_logger("mod_leak_check").dev_info("hello")
    hub.flush()
    hub.close()
    assert hub.is_writer_alive() is False


def test_sse_replay_strips_voice_and_deduplicates_overlap(make_hub: Callable[..., LogHub]) -> None:
    from fastapi import Request

    from cv_stream_base.api.routes_logs import stream_biz_logs

    hub = make_hub()
    buffered = hub.emit_biz("WARNING", "rules", "历史告警", stream_id="cam_01", voice={"text": "请佩戴安全帽"})
    assert buffered is not None

    app = FastAPI()
    app.include_router(logs_router)
    app.state.log_hub = hub

    def _parse_sse(raw: str | bytes | memoryview, out: list[dict[str, object]]) -> None:
        text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
        for line in text.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))

    async def _run_sse(entry: BizLogEntry) -> list[dict[str, object]]:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/logs/biz/stream",
            "query_string": b"replay=10",
            "headers": [],
            "app": app,
        }
        done_event = asyncio.Event()

        async def _receive() -> dict[str, object]:
            await done_event.wait()
            return {"type": "http.disconnect"}

        resp = await stream_biz_logs(Request(scope, receive=_receive), stream_id=None, replay=10)
        assert len(hub._sse_subscribers) == 1
        _, sub_q = hub._sse_subscribers[0]

        chunks: list[dict[str, object]] = []
        gen = resp.body_iterator
        _parse_sse(await anext(gen), chunks)  # type: ignore[arg-type]

        sub_q.put_nowait(entry)
        assert (
            hub.emit_biz("WARNING", "rules", "实时告警", stream_id="cam_01", voice={"text": "实时语音播报"}) is not None
        )
        await asyncio.sleep(0)

        try:
            async for raw in gen:  # type: ignore[union-attr]
                _parse_sse(raw, chunks)
                if len(chunks) >= 2:
                    break
        finally:
            done_event.set()
        await asyncio.get_running_loop().shutdown_asyncgens()
        return chunks

    received = asyncio.run(_run_sse(buffered))
    assert len(received) == 2
    assert received[0]["id"] == buffered.id and received[0]["voice"] is None
    assert received[1]["message"] == "实时告警" and received[1]["voice"] == {"text": "实时语音播报"}


def test_wal_concurrent_read_write_prune_and_health_check(make_db: Callable[..., AppDatabase]) -> None:
    db = make_db("wal_test.db")
    assert db.health_check() is True

    old_iso = (datetime.now() - timedelta(days=20)).astimezone().isoformat(timespec="milliseconds")
    recent_iso = datetime.now().astimezone().isoformat(timespec="milliseconds")
    with db._lock:
        for eid, ts, summary in (("evt_old", old_iso, "expired"), ("evt_new", recent_iso, "fresh")):
            db._conn.execute(
                "INSERT INTO events (id, ts, stream_id, event_type, level, summary) VALUES (?, ?, ?, ?, ?, ?)",
                (eid, ts, "cam_01", "test", "INFO", summary),
            )
        db._conn.commit()

    cutoff_iso = (datetime.now() - timedelta(days=10)).astimezone().isoformat(timespec="milliseconds")
    assert db.prune_events_before(cutoff_iso) == 1
    assert [e["id"] for e in db.query_events(stream_id="cam_01")] == ["evt_new"]

    errors: list[BaseException] = []

    def _writer() -> None:
        try:
            for i in range(40):
                db.insert_event(stream_id="cam_concurrent", event_type="heartbeat", level="INFO", summary=f"write-{i}")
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
    db.close()
    assert db.health_check() is False
