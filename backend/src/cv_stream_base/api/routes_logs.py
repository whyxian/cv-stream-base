from __future__ import annotations

import asyncio
import contextlib
import json
import re
import threading
import weakref
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from cv_stream_base.api.deps import verify_api_token, verify_api_token_sse
from cv_stream_base.api.responses import ApiCode, ApiError
from cv_stream_base.core.logging import LogHub

if TYPE_CHECKING:
    from cv_stream_base.core.logging.models import BizLogEntry
    from cv_stream_base.core.storage import AppDatabase
    from cv_stream_base.rules.state_machine import RuleStateEvent, RuleStateHub

router = APIRouter(prefix="/api/logs/biz", tags=["biz-logs"])

_MAX_SSE_SUBSCRIBERS = 64
_sse_lock = threading.Lock()
_active_sse_subscribers = 0
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _dump_without_voice(entry: BizLogEntry) -> dict[str, Any]:
    """历史/查询接口统一剥离 voice 播报载荷，确保仅实时 SSE 触发语音播报。"""
    cleaned = entry.model_copy(update={"voice": None}) if entry.voice else entry
    return cleaned.model_dump()


@router.get("/stream", dependencies=[Depends(verify_api_token_sse)])
async def stream_biz_logs(
    request: Request,
    stream_id: str | None = Query(default=None, description="Optional stream_id filter"),
    replay: int = Query(default=100, ge=0, le=500, description="Number of buffered entries to replay on connect"),
) -> StreamingResponse:
    """
    现场业务日志实时 SSE（Server-Sent Events）推送流。
    前端建立连接时会自动补发最近内存缓存，防止刷新页面后日志框白屏。
    """
    global _active_sse_subscribers
    with _sse_lock:
        if _active_sse_subscribers >= _MAX_SSE_SUBSCRIBERS:
            raise ApiError(503, ApiCode.SSE_SUBSCRIBER_LIMIT, "Too many concurrent SSE subscribers")
        _active_sse_subscribers += 1

    # 1) 先注册当前事件循环的日志与状态机订阅队列，再执行历史/快照补发，避免建连期间漏消息
    log_hub: LogHub = request.app.state.log_hub
    rule_state_hub: RuleStateHub | None = getattr(request.app.state, "rule_state_hub", None)
    loop = asyncio.get_running_loop()
    sub_queue: asyncio.Queue[Any]
    state_queue: asyncio.Queue[RuleStateEvent] | None = None
    try:
        sub_queue = log_hub.subscribe_biz_logs(loop)
    except Exception:
        with _sse_lock:
            _active_sse_subscribers = max(0, _active_sse_subscribers - 1)
        raise

    try:
        state_queue = rule_state_hub.subscribe(loop) if rule_state_hub is not None else None
    except Exception:
        log_hub.unsubscribe_biz_logs(sub_queue)
        with _sse_lock:
            _active_sse_subscribers = max(0, _active_sse_subscribers - 1)
        raise

    cleaned_up = False

    def _cleanup_subscription() -> None:
        nonlocal cleaned_up
        global _active_sse_subscribers
        if cleaned_up:
            return
        cleaned_up = True
        log_hub.unsubscribe_biz_logs(sub_queue)
        if rule_state_hub is not None and state_queue is not None:
            rule_state_hub.unsubscribe(state_queue)
        with _sse_lock:
            _active_sse_subscribers = max(0, _active_sse_subscribers - 1)

    async def event_generator() -> AsyncGenerator[str, None]:
        log_task: asyncio.Task[Any] | None = None
        state_task: asyncio.Task[Any] | None = None
        try:
            replayed_ids: set[str] = set()
            # 2) 建连补发最近内存缓冲日志（剥离 voice 防止刷新重播）以及当前全量状态机快照
            if replay > 0:
                recent = log_hub.get_recent_biz_logs(stream_id=stream_id, limit=replay)
                for entry in recent:
                    replayed_ids.add(entry.id)
                    replay_entry = entry.model_copy(update={"voice": None}) if entry.voice else entry
                    yield f"id: {replay_entry.id}\nevent: biz_log\ndata: {replay_entry.model_dump_json()}\n\n"

            if rule_state_hub is not None:
                initial_states = rule_state_hub.list_snapshots(stream_id=stream_id)
                yield f"event: rule_state_snapshot\ndata: {json.dumps(initial_states, ensure_ascii=False)}\n\n"

            # 3) 多路复用同一条 SSE 长连接：并行监听业务日志与后处理状态机变更，每 15 秒发送保活心跳
            while True:
                if await request.is_disconnected():
                    break
                if log_task is None:
                    active_log_task = asyncio.create_task(sub_queue.get())
                    log_task = active_log_task
                else:
                    active_log_task = log_task
                wait_tasks: list[asyncio.Task[Any]] = [active_log_task]
                if state_queue is not None:
                    next_state_task = asyncio.create_task(state_queue.get()) if state_task is None else state_task
                    state_task = next_state_task
                    active_state_task: asyncio.Task[Any] | None = next_state_task
                    wait_tasks.append(next_state_task)
                else:
                    active_state_task = None

                done, _ = await asyncio.wait(wait_tasks, timeout=15.0, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    yield ": keepalive\n\n"
                    continue

                if active_log_task in done:
                    entry = active_log_task.result()
                    log_task = None
                    if entry.id in replayed_ids:
                        replayed_ids.discard(entry.id)
                    elif not stream_id or entry.matches_stream(stream_id):
                        yield f"id: {entry.id}\nevent: biz_log\ndata: {entry.model_dump_json()}\n\n"

                if active_state_task is not None and active_state_task in done:
                    state_event: RuleStateEvent = active_state_task.result()
                    state_task = None
                    if state_event.event_type == "rule_state" and isinstance(state_event.payload, dict):
                        if (
                            stream_id
                            and state_event.payload.get("owner_id") != stream_id
                            and stream_id not in (state_event.payload.get("stream_ids") or [])
                        ):
                            continue
                        yield f"event: rule_state\ndata: {json.dumps(state_event.payload, ensure_ascii=False)}\n\n"
                    elif state_event.event_type == "rule_state_snapshot":
                        items = (
                            rule_state_hub.list_snapshots(stream_id=stream_id)
                            if rule_state_hub is not None
                            else state_event.payload
                        )
                        yield f"event: rule_state_snapshot\ndata: {json.dumps(items, ensure_ascii=False)}\n\n"
        finally:
            # 4) 连接断开或异常退出时取消并等待挂起任务、退订并释放并发配额，防止泄漏
            for task in (log_task, state_task):
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            _cleanup_subscription()

    # 关闭 Nginx/代理层响应缓冲（X-Accel-Buffering: no），确保每条日志实时送达浏览器
    response = StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    weakref.finalize(response, _cleanup_subscription)
    return response


class LogItemsResponse(BaseModel):
    items: list[dict[str, Any]]


class LogDatesResponse(BaseModel):
    dates: list[str]


class LogHistoryResponse(BaseModel):
    date: str
    items: list[dict[str, Any]]


@router.get("/recent", response_model=LogItemsResponse, dependencies=[Depends(verify_api_token)])
def get_recent_biz_logs(
    request: Request,
    stream_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    log_hub: LogHub = request.app.state.log_hub
    entries = log_hub.get_recent_biz_logs(stream_id=stream_id, limit=limit)
    return {"items": [_dump_without_voice(e) for e in entries]}


@router.get("/dates", response_model=LogDatesResponse, dependencies=[Depends(verify_api_token)])
def list_biz_log_dates(request: Request) -> dict[str, Any]:
    log_hub: LogHub = request.app.state.log_hub
    return {"dates": log_hub.list_biz_log_dates()}


@router.get("/history", response_model=LogHistoryResponse, dependencies=[Depends(verify_api_token)])
def query_biz_log_history(
    request: Request,
    date: str = Query(..., description="Query date in YYYY-MM-DD format"),
    stream_id: str | None = Query(default=None),
    level: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    log_hub: LogHub = request.app.state.log_hub
    try:
        entries = log_hub.query_biz_history(
            date,
            stream_id=stream_id,
            level=level,
            keyword=keyword,
            limit=limit,
        )
    except ValueError as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc
    return {"date": date, "items": [_dump_without_voice(e) for e in entries]}


@router.get("/events", response_model=LogItemsResponse, dependencies=[Depends(verify_api_token)])
def list_biz_events(
    request: Request,
    stream_id: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    task_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
) -> dict[str, Any]:
    """查询 SQLite 中持久化的业务告警/质检事件。"""
    db: AppDatabase = request.app.state.db
    items = db.query_events(
        stream_id=stream_id,
        event_type=event_type,
        task_id=task_id,
        limit=limit,
    )
    return {"items": items}


@router.get("/search", response_model=LogItemsResponse, dependencies=[Depends(verify_api_token)])
def search_biz_logs(
    request: Request,
    start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="Start date (YYYY-MM-DD)"),
    end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="End date (YYYY-MM-DD)"),
    stream_id: str | None = Query(default=None),
    level: str | None = Query(default=None),
    error_code: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    """跨多天联合检索现场业务日志（开启 SQLite 双写时毫秒级响应）。"""
    log_hub: LogHub = request.app.state.log_hub
    entries = log_hub.search_biz_logs(
        start_date=start_date,
        end_date=end_date,
        stream_id=stream_id,
        level=level,
        error_code=error_code,
        keyword=keyword,
        limit=limit,
    )
    return {"items": [_dump_without_voice(e) for e in entries]}


@router.get("/download", dependencies=[Depends(verify_api_token)])
def download_biz_log_file(
    request: Request,
    date: str = Query(..., description="Download date in YYYY-MM-DD format"),
) -> FileResponse:
    if not _DATE_RE.match(date):
        raise ApiError(400, ApiCode.BAD_REQUEST, "Invalid date format, expected YYYY-MM-DD")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, "Invalid date value, expected YYYY-MM-DD") from exc

    log_hub: LogHub = request.app.state.log_hub
    path = log_hub.get_biz_log_file_path(date)
    if path is None:
        raise ApiError(404, ApiCode.RESOURCE_NOT_FOUND, f"Biz log file not found for date: {date}")
    return FileResponse(
        path=path,
        media_type="text/plain; charset=utf-8",
        filename=f"biz-log-{date}.log",
    )
