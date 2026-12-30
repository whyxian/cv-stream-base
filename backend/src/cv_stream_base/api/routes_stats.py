from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from cv_stream_base.api.deps import verify_api_token
from cv_stream_base.api.responses import ApiCode, ApiError
from cv_stream_base.core.storage import StationShiftsConfig

router = APIRouter(prefix="/api/stats", tags=["stats"])
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ShiftConfigsUpdateRequest(BaseModel):
    items: list[StationShiftsConfig] = Field(min_length=1, max_length=200)


class StatsItemsResponse(BaseModel):
    items: list[dict[str, Any]]


def _validate_date(value: str, param_name: str) -> str:
    cleaned = value.strip()
    if not _DATE_RE.match(cleaned):
        raise ApiError(400, ApiCode.BAD_REQUEST, f"Invalid {param_name} '{value}': expected YYYY-MM-DD")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, f"Invalid {param_name} '{value}': expected YYYY-MM-DD") from exc
    return cleaned


def _resolve_date_range(start_date: str | None, end_date: str | None) -> tuple[str, str]:
    today = datetime.now().astimezone().date()
    default_start = (today - timedelta(days=6)).isoformat()
    default_end = today.isoformat()
    s = _validate_date(start_date, "start_date") if start_date else default_start
    e = _validate_date(end_date, "end_date") if end_date else default_end
    if s > e:
        raise ApiError(400, ApiCode.BAD_REQUEST, "start_date must be <= end_date")
    return s, e


def _csv_safe(value: Any) -> str:
    """防御 Excel/WPS CSV 公式注入：对以 = / + / - / @ 开头的字符串前置单引号。"""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


@router.get("/shifts", response_model=StatsItemsResponse, dependencies=[Depends(verify_api_token)])
def list_shift_configs(request: Request) -> dict[str, Any]:
    """返回全局默认班次与各工位专属班次配置列表。"""
    db = request.app.state.db
    return {"items": [cfg.model_dump() for cfg in db.list_shift_configs()]}


@router.put("/shifts", response_model=StatsItemsResponse, dependencies=[Depends(verify_api_token)])
def update_shift_configs(payload: ShiftConfigsUpdateRequest, request: Request) -> dict[str, Any]:
    """全量保存默认班次与工位专属班次（新事件立即按新班次打标，历史事件冻结不变）。"""
    db = request.app.state.db
    try:
        saved = db.replace_shift_configs(payload.items)
    except ValueError as exc:
        raise ApiError(400, ApiCode.BAD_REQUEST, str(exc)) from exc
    return {"items": [cfg.model_dump() for cfg in saved]}


@router.get("/summary", dependencies=[Depends(verify_api_token)])
def get_stats_summary(
    request: Request,
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    station_id: str | None = Query(default=None),
    shift_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """按日期范围、工位与班次返回 KPI 汇总、按日/班次趋势与工位明细表。"""
    s, e = _resolve_date_range(start_date, end_date)
    db = request.app.state.db
    data = db.query_stats_summary(
        start_date=s,
        end_date=e,
        station_id=station_id.strip() if station_id else None,
        shift_id=shift_id.strip() if shift_id else None,
    )
    return {"start_date": s, "end_date": e, **data}


@router.get("/events", response_model=StatsItemsResponse, dependencies=[Depends(verify_api_token)])
def list_stats_events(
    request: Request,
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    station_id: str | None = Query(default=None),
    shift_id: str | None = Query(default=None),
    outcome: Literal["compliant", "non_compliant"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """下钻查询指定筛选条件下的合规/不合规明细事件记录。"""
    s, e = _resolve_date_range(start_date, end_date)
    db = request.app.state.db
    items = db.query_stats_events(
        start_date=s,
        end_date=e,
        station_id=station_id.strip() if station_id else None,
        shift_id=shift_id.strip() if shift_id else None,
        outcome=outcome,
        limit=limit,
    )
    return {"items": items}


@router.get("/events/{event_id}/snapshot", dependencies=[Depends(verify_api_token)])
def get_event_snapshot(event_id: str, request: Request) -> FileResponse:
    """读取指定事件的告警抓拍图（严格校验路径落在 alert_snapshots_dir 内以防路径穿越）。"""
    db = request.app.state.db
    cfg = request.app.state.settings
    event = db.get_event_by_id(event_id)
    if event is None or not event.get("image_path"):
        raise ApiError(404, ApiCode.RESOURCE_NOT_FOUND, "Event snapshot not found")

    base_dir = Path(cfg.storage.alert_snapshots_dir).resolve()
    target = Path(str(event["image_path"])).resolve()
    if not target.is_file() or not target.is_relative_to(base_dir):
        raise ApiError(404, ApiCode.RESOURCE_NOT_FOUND, "Event snapshot file not available")
    return FileResponse(path=target, media_type="image/jpeg")


@router.get("/export.csv", dependencies=[Depends(verify_api_token)])
def export_stats_csv(
    request: Request,
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    station_id: str | None = Query(default=None),
    shift_id: str | None = Query(default=None),
    outcome: Literal["compliant", "non_compliant"] | None = Query(default=None),
) -> StreamingResponse:
    """按筛选条件导出 UTF-8 BOM CSV 明细表（Excel 打开无中文乱码）。"""
    s, e = _resolve_date_range(start_date, end_date)
    db = request.app.state.db
    items = db.query_stats_events(
        start_date=s,
        end_date=e,
        station_id=station_id.strip() if station_id else None,
        shift_id=shift_id.strip() if shift_id else None,
        outcome=outcome,
        limit=10000,
        include_snapshot_check=False,
    )

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "biz_date",
            "shift_id",
            "shift_name",
            "station_id",
            "stream_id",
            "outcome",
            "event_type",
            "level",
            "summary",
            "ts",
        ]
    )
    for item in items:
        writer.writerow(
            [
                _csv_safe(item.get("biz_date")),
                _csv_safe(item.get("shift_id")),
                _csv_safe(item.get("shift_name")),
                _csv_safe(item.get("station_id") or item.get("stream_id")),
                _csv_safe(item.get("stream_id")),
                _csv_safe(item.get("outcome")),
                _csv_safe(item.get("event_type")),
                _csv_safe(item.get("level")),
                _csv_safe(item.get("summary")),
                _csv_safe(item.get("ts")),
            ]
        )

    filename = f"station_stats_{s}_{e}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
