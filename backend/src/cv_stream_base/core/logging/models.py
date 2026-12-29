from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BizLogEntry(BaseModel):
    """第一层（L1 现场业务日志）结构，同时用于 SSE 实时推送、内存缓冲、JSONL 与 SQLite 双写。"""

    id: str
    ts: str
    level: Literal["INFO", "WARNING", "ERROR"]
    stream_id: str | None = None
    stream_name: str | None = None
    message: str
    message_key: str | None = None
    message_params: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    hint: str | None = None
    repeat_count: int = 1
    voice: dict[str, Any] | None = None
    rule_id: str | None = None
    rule_name: str | None = None
    rule_scope: Literal["single", "multi"] | None = None
    related_stream_ids: list[str] = Field(default_factory=list)

    def matches_stream(self, stream_id: str) -> bool:
        """判断该日志是否归属指定摄像头（包含跨摄像头联合规则关联的画面）。"""
        return self.stream_id == stream_id or stream_id in self.related_stream_ids


class Breadcrumb(BaseModel):
    """关键操作轨迹节点（面包屑），用于在故障发生时回溯此前最近的状态流转。"""

    ts: str
    module: str
    event: str
    detail: dict[str, Any] = Field(default_factory=dict)


class SourceLocation(BaseModel):
    """日志触发点的源码行号锚点，便于开发与 AI 快速定位异常代码位置。"""

    file: str
    function: str
    line: int


class ExceptionDetail(BaseModel):
    type: str
    message: str
    traceback: str


class AiLogEvent(BaseModel):
    """第三层（L3 AI 诊断日志）全量上下文事件，聚合指标快照、面包屑轨迹与异常堆栈。"""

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
    is_system_fault: bool = False
