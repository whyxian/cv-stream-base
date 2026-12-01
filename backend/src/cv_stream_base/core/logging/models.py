from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BizLogEntry(BaseModel):
    id: str
    ts: str
    level: Literal["INFO", "WARNING", "ERROR"]
    stream_id: str | None = None
    stream_name: str | None = None
    message: str
    error_code: str | None = None
    hint: str | None = None
    repeat_count: int = 1


class Breadcrumb(BaseModel):
    ts: str
    module: str
    event: str
    detail: dict[str, Any] = Field(default_factory=dict)


class SourceLocation(BaseModel):
    file: str
    function: str
    line: int


class ExceptionDetail(BaseModel):
    type: str
    message: str
    traceback: str


class AiLogEvent(BaseModel):
    event_id: str
    ts: str
    level: str
    module: str
    stream_id: str | None = None
    frame_id: int | None = None
    trace_id: str | None = None
    error_code: str | None = None
    message: str
    biz_message: str | None = None
    source: SourceLocation | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    metrics_snapshot: dict[str, Any] = Field(default_factory=dict)
    recent_breadcrumbs: list[Breadcrumb] = Field(default_factory=list)
    exception: ExceptionDetail | None = None
