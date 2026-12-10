from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from cv_stream_base.core.logging import LogHub

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase

router = APIRouter(prefix="/api/logs/biz", tags=["biz-logs"])


@router.get("/stream")
async def stream_biz_logs(
    request: Request,
    stream_id: str | None = Query(default=None, description="Optional stream_id filter"),
    replay: int = Query(default=100, ge=0, le=500, description="Number of buffered entries to replay on connect"),
) -> StreamingResponse:
    """
    现场业务日志实时 SSE（Server-Sent Events）推送流。
    前端建立连接时会自动补发最近内存缓存，防止刷新页面后日志框白屏。
    """
    # 1) 先注册当前事件循环的异步订阅队列，再执行历史补发，避免补发期间漏掉新产生的实时日志
    log_hub: LogHub = request.app.state.log_hub
    loop = asyncio.get_running_loop()
    sub_queue = log_hub.subscribe_biz_logs(loop)

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            replayed_ids: set[str] = set()
            # 2) 建连补发最近内存缓冲日志，避免前端刷新或重连后日志面板空白；
            #    补发条目主动剥离 voice 字段，防止页面刷新时把历史告警一口气播报出来
            if replay > 0:
                recent = log_hub.get_recent_biz_logs(stream_id=stream_id, limit=replay)
                for entry in recent:
                    replayed_ids.add(entry.id)
                    replay_entry = entry.model_copy(update={"voice": None}) if entry.voice else entry
                    yield f"id: {replay_entry.id}\nevent: biz_log\ndata: {replay_entry.model_dump_json()}\n\n"

            # 3) 持续推送增量日志；每 15 秒发送一次 SSE 注释心跳，防止 Nginx/代理空闲断连
            while True:
                if await request.is_disconnected():
                    break
                try:
                    entry = await asyncio.wait_for(sub_queue.get(), timeout=15.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue

                if entry.id in replayed_ids:
                    replayed_ids.discard(entry.id)
                    continue
                if stream_id and entry.stream_id != stream_id:
                    continue
                yield f"id: {entry.id}\nevent: biz_log\ndata: {entry.model_dump_json()}\n\n"
        finally:
            # 4) 连接断开或异常退出时务必退订，防止残留队列泄漏内存
            log_hub.unsubscribe_biz_logs(sub_queue)

    # 关闭 Nginx/代理层响应缓冲（X-Accel-Buffering: no），确保每条日志实时送达浏览器
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/recent")
def get_recent_biz_logs(
    request: Request,
    stream_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    log_hub: LogHub = request.app.state.log_hub
    entries = log_hub.get_recent_biz_logs(stream_id=stream_id, limit=limit)
    return {"items": [e.model_dump() for e in entries]}


@router.get("/dates")
def list_biz_log_dates(request: Request) -> dict[str, Any]:
    log_hub: LogHub = request.app.state.log_hub
    return {"dates": log_hub.list_biz_log_dates()}


@router.get("/history")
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
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"date": date, "items": [e.model_dump() for e in entries]}


@router.get("/events")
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


@router.get("/search")
def search_biz_logs(
    request: Request,
    start_date: str | None = Query(default=None, description="Start date (YYYY-MM-DD)"),
    end_date: str | None = Query(default=None, description="End date (YYYY-MM-DD)"),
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
    return {"items": [e.model_dump() for e in entries]}


@router.get("/download")
def download_biz_log_file(
    request: Request,
    date: str = Query(..., description="Download date in YYYY-MM-DD format"),
) -> FileResponse:
    log_hub: LogHub = request.app.state.log_hub
    path = log_hub.get_biz_log_file_path(date)
    if path is None:
        raise HTTPException(status_code=404, detail=f"Biz log file not found for date: {date}")
    return FileResponse(
        path=path,
        media_type="text/plain; charset=utf-8",
        filename=f"biz-log-{date}.log",
    )
