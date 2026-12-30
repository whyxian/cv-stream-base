from __future__ import annotations

import asyncio
import contextlib
import gzip
import inspect
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import traceback
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

from cv_stream_base.config import LoggingConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.logging.error_codes import ErrorCode, get_error_hint
from cv_stream_base.core.logging.models import (
    AiLogEvent,
    BizLogEntry,
    Breadcrumb,
    ExceptionDetail,
    SourceLocation,
)
from cv_stream_base.core.logging.sanitizer import sanitize_text, sanitize_value

if TYPE_CHECKING:
    from cv_stream_base.core.storage import AppDatabase

_LEVEL_MAP = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}
_BIZ_LEVEL_KEYS = {
    "INFO": "log.fmt.level_info",
    "WARNING": "log.fmt.level_warning",
    "ERROR": "log.fmt.level_error",
}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_MAX_DEV_BACKUP_COUNT = 30
_MAX_DAILY_LOG_BYTES = 200 * 1024 * 1024  # 单日单个 L1/L3 日志文件上限 200MB
_MAX_INCIDENT_FILES = 500  # AI Incident 快照目录最多保留 500 个文件


def _validate_date_str(date_str: str) -> None:
    if not _DATE_RE.match(date_str):
        raise ValueError(f"Invalid date format: {date_str!r}, expected YYYY-MM-DD")
    datetime.strptime(date_str, "%Y-%m-%d")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _local_day_from_iso(iso_ts: str, fallback: str) -> str:
    """将 UTC ISO 时间戳转换为本地日历日期（YYYY-MM-DD），确保按天切分文件与本地运维习惯一致。"""
    try:
        return datetime.fromisoformat(iso_ts).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return iso_ts[:10] if len(iso_ts) >= 10 else fallback


def _safe_filename_part(value: str | None) -> str:
    if not value:
        return "global"
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in value)[:48]


def _escape_log_line(text: str) -> str:
    """转义换行与回车符，防止攻击者通过日志消息或流名称伪造多行日志（Log Injection）。"""
    return text.replace("\r", "\\r").replace("\n", "\\n")


def _relative_source_path(filename: str) -> str:
    """将绝对源码路径裁剪为包相对路径，避免在 AI 诊断日志中暴露宿主机目录结构。"""
    try:
        resolved = Path(filename).resolve()
    except OSError:
        return Path(filename).name
    for base in (_PACKAGE_ROOT.parent, _PACKAGE_ROOT.parent.parent):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return resolved.name


def _capture_caller_location(skip_frames: int = 2) -> SourceLocation | None:
    """回溯调用栈捕获业务调用方的源码文件、函数与行号，作为 AI 排障锚点。"""
    frame = inspect.currentframe()
    try:
        cur = frame
        for _ in range(skip_frames):
            if cur is None:
                return None
            cur = cur.f_back
        if cur is None:
            return None
        return SourceLocation(
            file=_relative_source_path(cur.f_code.co_filename),
            function=cur.f_code.co_name,
            line=cur.f_lineno,
        )
    finally:
        # 显式释放帧对象引用，防止 Python 栈帧循环引用导致内存泄漏
        del frame


def _flush_items(items: Iterable[Any]) -> None:
    for item in list(items):
        with contextlib.suppress(OSError):
            item.flush()


class _CompressingRotatingFileHandler(RotatingFileHandler):
    """支持轮转后自动 gzip 压缩的日志滚动处理器。"""

    def __init__(self, filename: str, max_bytes: int, backup_count: int, compress: bool) -> None:
        self._compress = compress
        super().__init__(filename, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")

    def doRollover(self) -> None:
        try:
            # 1) 先由父类完成标准滚动重命名（原日志变为 .1，新建活跃文件）
            super().doRollover()
            if not self._compress or self.backupCount <= 0:
                return
            # 2) 按逆序将已有 .{i}.gz 依次顺移为 .{i+1}.gz，并删除超出 backupCount 的最旧归档
            oldest_gz = f"{self.baseFilename}.{self.backupCount}.gz"
            if os.path.exists(oldest_gz):
                os.remove(oldest_gz)
            for i in range(self.backupCount - 1, 0, -1):
                src, dst = f"{self.baseFilename}.{i}.gz", f"{self.baseFilename}.{i + 1}.gz"
                if os.path.exists(src):
                    os.replace(src, dst)
            # 3) 将刚滚动出来的 .1 归档先压缩到临时文件再原子替换，避免崩溃产生损坏的 .gz
            first_rotated = f"{self.baseFilename}.1"
            if os.path.exists(first_rotated):
                gz_path = f"{first_rotated}.gz"
                tmp_gz = f"{gz_path}.tmp"
                try:
                    with open(first_rotated, "rb") as f_in, gzip.open(tmp_gz, "wb") as f_out:
                        while chunk := f_in.read(65536):
                            f_out.write(chunk)
                    os.replace(tmp_gz, gz_path)
                    os.remove(first_rotated)
                except OSError:
                    with contextlib.suppress(OSError):
                        os.remove(tmp_gz)
                    raise
        except OSError:
            # 磁盘满或瞬态 IO 异常时不打断上层业务线程日志 emit
            return


class LogHub:
    """
    三层日志中枢：
      - 第一层（Biz 现场业务日志）：面向现场人员的中文运行日志、按天落盘、内存环形缓冲、去重防刷屏以及 SSE 实时推流。
      - 第二层（Dev 开发者日志）：标准滚动开发日志，支持 app.log / error.log / modules/*.log 可配置分流。
      - 第三层（AI 诊断日志）：面向 AI 排障的 NDJSON 全量上下文，严重故障时自动生成独立 Incident 快照包。
    """

    def __init__(
        self,
        config: LoggingConfig | None = None,
        *,
        db: AppDatabase | None = None,
        events_retention_days: int = 180,
    ) -> None:
        self.config = config or LoggingConfig()
        self._db = db
        self._events_retention_days = max(1, int(events_retention_days))
        self.root_dir = Path(self.config.root_dir)
        self.biz_dir = self.root_dir / "biz"
        self.dev_dir = self.root_dir / "dev"
        self.dev_modules_dir = self.dev_dir / "modules"
        self.ai_dir = self.root_dir / "ai"
        self.ai_incidents_dir = self.ai_dir / "incidents"
        self._ensure_dirs()

        # 运行时共享状态（_lock 仅保护轻量内存结构，绝不持锁执行磁盘/SQLite I/O）
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._stream_names: dict[str, str] = {}
        self._metrics_providers: dict[str, Callable[[], dict[str, Any]]] = {}
        self._breadcrumbs: dict[str, deque[Breadcrumb]] = {}

        # 第一层（业务日志）内存缓冲、去重状态与 SSE 订阅列表
        self._biz_buffer: deque[BizLogEntry] = deque(maxlen=self.config.biz.memory_buffer_size)
        self._dedup_state: dict[tuple[str | None, str, str | None, str], tuple[float, int]] = {}
        self._sse_subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[BizLogEntry]]] = []

        # 第二层（开发日志）根记录器与按模块处理器缓存
        self._dev_min_level = _LEVEL_MAP.get(self.config.dev.level, logging.INFO)
        self._dev_formatter = logging.Formatter(
            fmt="%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        self._dev_root_logger = self._setup_dev_root_logger()
        self._module_handlers: dict[str, logging.Handler] = {}
        self._module_loggers: dict[str, logging.Logger] = {}

        # 三层日志统一非阻塞异步落盘队列、当天文件句柄缓存与 Incident 冷却表
        self._daily_handles: dict[Path, TextIO] = {}
        self._daily_sizes: dict[Path, int] = {}
        self._daily_handles_day: str = ""
        self._max_daily_log_bytes: int = _MAX_DAILY_LOG_BYTES
        self._max_incident_files: int = _MAX_INCIDENT_FILES
        self._incident_last_written: dict[tuple[str | None, str | None], float] = {}
        self._last_dedup_prune: float = 0.0
        self._last_incident_prune: float = 0.0
        self._dropped_count: int = 0
        self._event_dropped_count: int = 0
        self._last_writer_err_ts: float = 0.0
        self._write_queue: queue.Queue[tuple[str, Any] | None] = queue.Queue(maxsize=4096)
        self._event_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=4096)
        self._last_cleanup_day: str = ""
        self._closed = False
        self._stop_event = threading.Event()
        self._writer_exited = threading.Event()
        self._writer_thread = threading.Thread(target=self._writer_loop, name="cv-log-writer", daemon=True)
        self._writer_thread.start()
        self.cleanup_expired_logs()

    def _ensure_dirs(self) -> None:
        for directory, enabled in (
            (self.biz_dir, True),
            (self.dev_dir, True),
            (self.dev_modules_dir, self.config.dev.enable_module_logs),
            (self.ai_dir, True),
            (self.ai_incidents_dir, self.config.ai.enable_incidents),
        ):
            if enabled:
                directory.mkdir(parents=True, exist_ok=True)

    def _attach_rotating_handler(self, logger: logging.Logger, path: Path, level: int) -> logging.Handler:
        handler = _CompressingRotatingFileHandler(
            str(path),
            max_bytes=max(1, self.config.dev.max_file_mb) * 1024 * 1024,
            backup_count=min(max(3, self.config.dev.retention_days), _MAX_DEV_BACKUP_COUNT),
            compress=self.config.dev.compress_rotated,
        )
        handler.setFormatter(self._dev_formatter)
        handler.setLevel(level)
        logger.addHandler(handler)
        return handler

    def _setup_dev_root_logger(self) -> logging.Logger:
        # 1) 以实例 id 隔离 logger 名称并关闭向全局 root 冒泡，避免多实例/测试间串写
        logger = logging.getLogger(f"cv_stream_base.dev.{id(self)}")
        logger.setLevel(self._dev_min_level)
        logger.propagate = False
        logger.handlers.clear()
        if not self.config.dev.enabled:
            return logger

        # 2) 按配置挂载全量 app.log、错误专用 error.log 以及可选控制台输出
        if self.config.dev.enable_app_log:
            self._attach_rotating_handler(logger, self.dev_dir / "app.log", self._dev_min_level)
        if self.config.dev.enable_error_log:
            self._attach_rotating_handler(logger, self.dev_dir / "error.log", logging.ERROR)
        if self.config.dev.console_enabled:
            console = logging.StreamHandler()
            console.setFormatter(self._dev_formatter)
            console.setLevel(self._dev_min_level)
            logger.addHandler(console)
        return logger

    def _get_module_logger(self, module: str) -> logging.Logger:
        # 子 logger 保持 propagate=True，使模块日志既写入 modules/<mod>.log，也汇总至 app.log / error.log
        safe_mod = _safe_filename_part(module)
        child = logging.getLogger(f"{self._dev_root_logger.name}.{safe_mod}")
        child.setLevel(self._dev_min_level)
        child.propagate = True

        if self.config.dev.enabled and self.config.dev.enable_module_logs:
            with self._io_lock:
                if safe_mod not in self._module_handlers:
                    self.dev_modules_dir.mkdir(parents=True, exist_ok=True)
                    handler = self._attach_rotating_handler(
                        child, self.dev_modules_dir / f"{safe_mod}.log", self._dev_min_level
                    )
                    self._module_handlers[safe_mod] = handler
                    self._module_loggers[safe_mod] = child
        return child

    # ---- 流注册与上下文采集 ----

    def register_stream(
        self,
        stream_id: str,
        *,
        name: str | None = None,
        metrics_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            if name:
                self._stream_names[stream_id] = name
            if metrics_provider:
                self._metrics_providers[stream_id] = metrics_provider

    def unregister_stream(self, stream_id: str) -> None:
        with self._lock:
            self._stream_names.pop(stream_id, None)
            self._breadcrumbs.pop(stream_id, None)
            self._metrics_providers.pop(stream_id, None)

    def add_breadcrumb(
        self,
        module: str,
        event: str,
        *,
        stream_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        key = stream_id or "__global__"
        crumb = Breadcrumb(ts=_now_iso(), module=module, event=event, detail=sanitize_value(detail or {}))
        with self._lock:
            buf = self._breadcrumbs.setdefault(key, deque(maxlen=self.config.ai.breadcrumb_limit))
            buf.append(crumb)

    def get_breadcrumbs(self, stream_id: str | None = None) -> list[Breadcrumb]:
        with self._lock:
            buf = self._breadcrumbs.get(stream_id or "__global__")
            return list(buf) if buf else []

    def _collect_metrics(self, stream_id: str | None) -> dict[str, Any]:
        with self._lock:
            provider = self._metrics_providers.get(stream_id) if stream_id else None
        if provider is None:
            return {}
        try:
            return sanitize_value(provider())
        except Exception as exc:  # pragma: no cover - defensive
            return {"metrics_error": repr(exc)}

    def get_logger(self, module: str, *, stream_id: str | None = None) -> ScopedLogger:
        return ScopedLogger(self, module=module, stream_id=stream_id)

    # ---- 日志发射入口 ----

    def emit_dev(
        self,
        level: str,
        module: str,
        message: str,
        *,
        stream_id: str | None = None,
        frame_id: int | None = None,
        trace_id: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        write_ai: bool | None = None,
        error_code: ErrorCode | str | None = None,
        source: SourceLocation | None = None,
        is_system_fault: bool = False,
    ) -> None:
        # 1) 快速短路：当日志级别低于阈值且无需写入 AI 层时，直接跳过脱敏与序列化开销
        lvl_name = level.upper()
        lvl_num = _LEVEL_MAP.get(lvl_name, logging.INFO)
        need_dev = self.config.dev.enabled and lvl_num >= self._dev_min_level
        should_write_ai = self.config.ai.enabled and (
            write_ai if write_ai is not None else (lvl_num >= logging.WARNING or exc is not None)
        )
        if not need_dev and not should_write_ai:
            return

        clean_ctx = sanitize_value(context or {})
        clean_msg = str(sanitize_value(message))

        # 2) 组装 L2 开发日志行并投递后台写队列（含轮转与 gzip 压缩），绝不阻塞视频主线程
        if need_dev:
            parts = [
                *(["stream=" + _escape_log_line(stream_id)] if stream_id else []),
                *([f"frame={frame_id}"] if frame_id is not None else []),
                *(["trace=" + _escape_log_line(trace_id)] if trace_id else []),
                *(["code=" + _escape_log_line(str(error_code))] if error_code else []),
            ]
            prefix = f"[{' '.join(parts)}] " if parts else ""
            ctx_suffix = f" | {json.dumps(clean_ctx, ensure_ascii=False)}" if clean_ctx else ""
            full_msg = f"{prefix}{_escape_log_line(clean_msg)}{ctx_suffix}"
            if exc is not None:
                tb = sanitize_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
                full_msg = f"{full_msg}\n{tb}"
            self._enqueue(("dev", (module, lvl_num, full_msg)))

        # 3) 按策略同步投递 L3 AI 诊断日志（默认 WARNING 及以上或携带异常时自动采集全量上下文）
        if should_write_ai:
            self._enqueue_ai_event(
                level=lvl_name,
                module=module,
                message=clean_msg,
                biz_message=None,
                stream_id=stream_id,
                frame_id=frame_id,
                trace_id=trace_id,
                error_code=str(error_code) if error_code else None,
                context=clean_ctx,
                exc=exc,
                source=source,
                is_system_fault=is_system_fault,
            )

    def emit_biz(
        self,
        level: Literal["INFO", "WARNING", "ERROR"],
        module: str,
        biz_msg: str = "",
        *,
        message_key: str | None = None,
        message_params: dict[str, Any] | None = None,
        stream_id: str | None = None,
        code: ErrorCode | str | None = None,
        hint: str | None = None,
        dev_msg: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        frame_id: int | None = None,
        trace_id: str | None = None,
        deduplicate: bool = True,
        source: SourceLocation | None = None,
        voice: dict[str, Any] | None = None,
        is_system_fault: bool = False,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: Literal["single", "multi"] | None = None,
        related_stream_ids: list[str] | None = None,
    ) -> BizLogEntry | None:
        # 1) 双轨国际化：若提供 message_key 则按后端默认语言渲染兜底文案，同时保留结构化键供前端实时切语言
        code_str = str(code) if code is not None else None
        resolved_hint = hint or get_error_hint(code)
        clean_params = sanitize_value(message_params or {}) if message_params else {}
        rendered_msg = biz_msg or (t(message_key, **clean_params) if message_key else "")
        clean_biz_msg = str(sanitize_value(rendered_msg))
        clean_related = [sid for sid in dict.fromkeys(related_stream_ids or ()) if sid]

        # 2) 先执行 L1 去重折叠：重复洪峰在序列化与入队 L2/L3 前直接短路，避免写队列被刷爆
        repeat_count = 1
        if self.config.biz.enabled and deduplicate and self.config.biz.dedup_window_sec > 0:
            dedup_msg = f"{rule_id}:{clean_biz_msg}" if rule_id else clean_biz_msg
            dedup_key = (stream_id, level, code_str, dedup_msg)
            now_mono = time.monotonic()
            with self._lock:
                prev = self._dedup_state.get(dedup_key)
                if prev is not None and (now_mono - prev[0]) < self.config.biz.dedup_window_sec:
                    self._dedup_state[dedup_key] = (prev[0], prev[1] + 1)
                    return None
                if prev is not None and prev[1] > 1:
                    repeat_count = prev[1]
                if now_mono - self._last_dedup_prune >= 60.0 or len(self._dedup_state) > 1000:
                    self._prune_dedup_state_locked(now_mono)
                self._dedup_state[dedup_key] = (now_mono, 1)

        clean_ctx = sanitize_value(context or {})

        # 3) 三层日志自动分流：同步写入 L2 开发日志与 L3 AI 诊断日志（write_ai=False 避免与下方重复）
        self.emit_dev(
            level=level,
            module=module,
            message=dev_msg or clean_biz_msg,
            stream_id=stream_id,
            frame_id=frame_id,
            trace_id=trace_id,
            context=clean_ctx,
            exc=exc,
            write_ai=False,
            error_code=code_str,
            source=source,
        )
        if self.config.ai.enabled:
            self._enqueue_ai_event(
                level=level,
                module=module,
                message=str(sanitize_value(dev_msg or clean_biz_msg)),
                biz_message=clean_biz_msg,
                stream_id=stream_id,
                frame_id=frame_id,
                trace_id=trace_id,
                error_code=code_str,
                context=clean_ctx,
                exc=exc,
                source=source,
                is_system_fault=is_system_fault,
            )

        if not self.config.biz.enabled:
            return None

        with self._lock:
            stream_name = self._stream_names.get(stream_id) if stream_id else None
            entry = BizLogEntry(
                id=uuid.uuid4().hex[:12],
                ts=_now_iso(),
                level=level,
                stream_id=stream_id,
                stream_name=stream_name,
                message=clean_biz_msg,
                message_key=message_key,
                message_params=clean_params,
                error_code=code_str,
                hint=resolved_hint,
                repeat_count=repeat_count,
                voice=sanitize_value(voice) if voice else None,
                rule_id=rule_id,
                rule_name=rule_name,
                rule_scope=rule_scope,
                related_stream_ids=clean_related,
            )
            # 4) 写入 L1 内存环形缓冲、跨线程广播至所有 SSE 订阅者，并异步落盘/入库
            self._biz_buffer.append(entry)
            subscribers = list(self._sse_subscribers)

        for loop, q in subscribers:
            if not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._push_to_sse_queue, q, entry)
        self._enqueue(("biz", entry))
        return entry

    @staticmethod
    def _push_to_sse_queue(q: asyncio.Queue[BizLogEntry], entry: BizLogEntry) -> None:
        # 订阅队列满时丢弃最旧一条，保证慢客户端不会反压拖垮后端或撑爆内存
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(entry)

    def _enqueue_ai_event(
        self,
        *,
        level: str,
        module: str,
        message: str,
        biz_message: str | None,
        stream_id: str | None,
        frame_id: int | None,
        trace_id: str | None,
        error_code: str | None,
        context: dict[str, Any],
        exc: BaseException | None,
        source: SourceLocation | None,
        is_system_fault: bool = False,
    ) -> None:
        exc_detail = (
            ExceptionDetail(
                type=type(exc).__name__,
                message=sanitize_text(str(exc)),
                traceback=sanitize_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))),
            )
            if exc is not None
            else None
        )
        event = AiLogEvent(
            event_id=uuid.uuid4().hex[:16],
            ts=_now_iso(),
            level=level,
            module=module,
            stream_id=stream_id,
            frame_id=frame_id,
            trace_id=trace_id,
            error_code=error_code,
            message=message,
            biz_message=biz_message,
            source=source,
            context=context,
            metrics_snapshot=self._collect_metrics(stream_id),
            recent_breadcrumbs=self.get_breadcrumbs(stream_id),
            exception=exc_detail,
            is_system_fault=is_system_fault,
        )
        self._enqueue(("ai", event))

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    @property
    def event_dropped_count(self) -> int:
        with self._lock:
            return self._event_dropped_count

    def is_writer_alive(self) -> bool:
        return self._writer_thread.is_alive()

    def record_event(
        self,
        *,
        stream_id: str,
        event_type: str,
        level: str,
        summary: str,
        task_id: str | None = None,
        image_path: str | None = None,
        detail: dict[str, Any] | None = None,
        station_id: str | None = None,
        outcome: str | None = None,
    ) -> None:
        """异步入队业务告警/质检事件到 SQLite events 表，不阻塞调用线程。"""
        if self._db is None or self._stop_event.is_set():
            return
        payload = {
            "stream_id": stream_id,
            "event_type": event_type,
            "level": level,
            "summary": summary,
            "task_id": task_id,
            "image_path": image_path,
            "detail": sanitize_value(detail) if detail is not None else None,
            "station_id": station_id,
            "outcome": outcome,
        }
        # 告警事件走独立高优队列，避免普通开发日志打满 4096 队列时静默丢弃业务告警
        try:
            self._event_queue.put_nowait(payload)
        except queue.Full:
            with self._lock:
                self._event_dropped_count += 1
                dropped = self._event_dropped_count
            now_mono = time.monotonic()
            if now_mono - self._last_writer_err_ts >= 10.0:
                self._last_writer_err_ts = now_mono
                print(f"[LogHub] alert event queue full (dropped={dropped})", file=sys.stderr)
            return
        with contextlib.suppress(queue.Full):
            self._write_queue.put_nowait(("event_wakeup", None))

    def _enqueue(self, item: tuple[str, Any]) -> None:
        if self._stop_event.is_set():
            return
        try:
            self._write_queue.put_nowait(item)
        except queue.Full:
            with self._lock:
                self._dropped_count += 1

    # ---- 后台异步落盘线程 ----

    def _get_daily_handle(self, path: Path, today: str) -> TextIO:
        """复用当天已打开的日志追加文件句柄，跨天自动关闭旧句柄并清理过期日志（需在 _io_lock 内调用）。"""
        if today != self._daily_handles_day:
            self._close_daily_handles_locked()
            self._daily_handles_day = today
        fh = self._daily_handles.get(path)
        if fh is None or fh.closed:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 行缓冲模式：既免去每条日志重复 open/close，又保证写入后立即可被 tail/查询读到
            fh = path.open("a", encoding="utf-8", buffering=1)
            self._daily_handles[path] = fh
            self._daily_sizes[path] = path.stat().st_size if path.exists() else 0
        return fh

    def _append_daily_line(self, path: Path, today: str, line: str) -> None:
        with self._io_lock:
            fh = self._get_daily_handle(path, today)
            current_size = self._daily_sizes.get(path, 0)
            if current_size >= self._max_daily_log_bytes:
                return
            fh.write(line)
            self._daily_sizes[path] = current_size + len(line.encode("utf-8"))

    def _close_daily_handles_locked(self) -> None:
        _flush_items(self._daily_handles.values())
        for fh in list(self._daily_handles.values()):
            with contextlib.suppress(OSError):
                fh.close()
        self._daily_handles.clear()
        self._daily_sizes.clear()

    def _close_daily_handles(self) -> None:
        with self._io_lock:
            self._close_daily_handles_locked()

    def _flush_all_handlers(self) -> None:
        with self._io_lock:
            _flush_items(self._daily_handles.values())
            _flush_items(self._dev_root_logger.handlers)
            _flush_items(self._module_handlers.values())

    def _dispatch_write(self, kind: str, payload: Any, today: str) -> None:
        with self._lock:
            if self._closed:
                return
        if kind == "event":
            if self._db is not None:
                self._db.insert_event(**payload)
            return

        if kind == "dev":
            module, lvl_num, full_msg = payload
            self._get_module_logger(module).log(lvl_num, full_msg)
        elif kind == "biz":
            self._write_biz_entry(payload, _local_day_from_iso(payload.ts, today))
        elif kind == "ai":
            self._write_ai_event(payload, _local_day_from_iso(payload.ts, today))

    def _drain_events(self) -> None:
        """优先排空高优先级业务告警事件队列并持久化到 SQLite events 表。"""
        while True:
            try:
                payload = self._event_queue.get_nowait()
            except queue.Empty:
                break
            try:
                with self._lock:
                    closed = self._closed
                if not closed and self._db is not None:
                    self._db.insert_event(**payload)
            except Exception as exc:  # pragma: no cover - 永不让单条告警落盘异常拖垮写线程
                now_mono = time.monotonic()
                if now_mono - self._last_writer_err_ts >= 10.0:
                    self._last_writer_err_ts = now_mono
                    print(f"[LogHub] event insert error: {exc!r}", file=sys.stderr)
            finally:
                self._event_queue.task_done()

    def _writer_loop(self) -> None:
        """单写者后台消费循环：串行处理三层日志落盘，彻底避免多线程文件竞争与主线程 I/O 阻塞。"""
        try:
            while not self._stop_event.is_set() or not self._write_queue.empty() or not self._event_queue.empty():
                self._drain_events()
                try:
                    item = self._write_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is None:
                    self._write_queue.task_done()
                    break
                kind, payload = item
                try:
                    if kind == "event_wakeup":
                        continue
                    # 1) 同步刷盘屏障：flush() 投递事件，写完队列中此前全部日志后唤醒调用方
                    if kind == "flush":
                        self._drain_events()
                        self._flush_all_handlers()
                        payload.set()
                        continue
                    # 2) 跨天检测：切换日期时关闭前一天复用句柄并触发过期日志清理
                    today = _today_str()
                    if today != self._last_cleanup_day:
                        self._last_cleanup_day = today
                        with self._lock:
                            if self._closed:
                                continue
                        with self._io_lock:
                            self._close_daily_handles_locked()
                            self._daily_handles_day = today
                        self.cleanup_expired_logs()
                    # 3) 按层级分发落盘
                    self._dispatch_write(kind, payload, today)
                except Exception as exc:  # pragma: no cover - 永不让后台落盘线程异常崩溃
                    now_mono = time.monotonic()
                    if now_mono - self._last_writer_err_ts >= 10.0:
                        self._last_writer_err_ts = now_mono
                        print(f"[LogHub] writer error ({kind}): {exc!r}", file=sys.stderr)
                finally:
                    self._write_queue.task_done()
        finally:
            self._drain_events()
            self._writer_exited.set()

    def _write_biz_entry(self, entry: BizLogEntry, today: str) -> None:
        # 1) 写入面向现场运维阅读的纯文本日志（按后端默认语言格式化并按天切分）
        level_key = _BIZ_LEVEL_KEYS.get(entry.level)
        level_label = t(level_key) if level_key else entry.level
        raw_stream = entry.stream_name or entry.stream_id
        stream_tag = f"[{_escape_log_line(raw_stream)}] " if entry.stream_id and raw_stream else ""
        code_tag = t("log.fmt.error_code_suffix", code=entry.error_code) if entry.error_code else ""
        hint_tag = t("log.fmt.hint_suffix", hint=_escape_log_line(entry.hint)) if entry.hint else ""
        repeat_tag = t("log.fmt.repeat_suffix", count=entry.repeat_count) if entry.repeat_count > 1 else ""
        line = f"[{entry.ts}] [{level_label}] {stream_tag}{_escape_log_line(entry.message)}{code_tag}{repeat_tag}{hint_tag}\n"
        self._append_daily_line(self.biz_dir / f"{today}.log", today, line)

        # 2) 可选写入结构化 JSONL 与双写 SQLite 索引表
        if self.config.biz.write_jsonl:
            self._append_daily_line(self.biz_dir / f"{today}.jsonl", today, entry.model_dump_json() + "\n")
        if self._db is not None and self.config.biz.write_sqlite:
            self._db.insert_biz_log(entry, today)

    def _prune_incident_files(self) -> None:
        if self._max_incident_files <= 0 or not self.ai_incidents_dir.exists():
            return
        files = sorted(self.ai_incidents_dir.glob("*.json"), key=lambda p: p.name)
        excess = len(files) - (self._max_incident_files - 1)
        if excess > 0:
            for stale in files[:excess]:
                with contextlib.suppress(OSError):
                    stale.unlink()

    def _write_ai_event(self, event: AiLogEvent, today: str) -> None:
        # 1) 始终追加到当日 AI 诊断 NDJSON 流水
        self._append_daily_line(self.ai_dir / f"{today}.jsonl", today, event.model_dump_json() + "\n")

        # 2) 仅在系统级故障（携带 error_code、exception 或显式标记 is_system_fault）且达到严重级别时生成 Incident 快照包
        has_fault = event.error_code is not None or event.exception is not None or event.is_system_fault
        if not (self.config.ai.enable_incidents and has_fault):
            return
        min_lvl = _LEVEL_MAP.get(self.config.ai.incident_min_level, logging.ERROR)
        if _LEVEL_MAP.get(event.level, logging.INFO) < min_lvl:
            return

        cooldown = self.config.ai.incident_cooldown_sec
        if cooldown > 0:
            key = (event.stream_id, event.error_code or event.module)
            now_mono = time.monotonic()
            with self._lock:
                if now_mono - self._last_incident_prune >= 60.0 or len(self._incident_last_written) > 1000:
                    self._prune_incident_map_locked(now_mono)
                last_ts = self._incident_last_written.get(key)
                if last_ts is not None and (now_mono - last_ts) < cooldown:
                    return
                self._incident_last_written[key] = now_mono

        self.ai_incidents_dir.mkdir(parents=True, exist_ok=True)
        self._prune_incident_files()
        ts_compact = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
        code_part = _safe_filename_part(event.error_code or "ERR")
        stream_part = _safe_filename_part(event.stream_id)
        incident_file = self.ai_incidents_dir / f"{ts_compact}_{code_part}_{stream_part}.json"
        incident_file.write_text(json.dumps(event.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 过期日志保留策略与自动清理 ----

    def _prune_dedup_state_locked(self, now_mono: float) -> None:
        window = self.config.biz.dedup_window_sec
        for k in [k for k, (ts, _) in self._dedup_state.items() if (now_mono - ts) >= window]:
            del self._dedup_state[k]
        self._last_dedup_prune = now_mono

    def _prune_incident_map_locked(self, now_mono: float) -> None:
        cooldown = self.config.ai.incident_cooldown_sec
        for k in [k for k, ts in self._incident_last_written.items() if (now_mono - ts) >= cooldown]:
            del self._incident_last_written[k]
        self._last_incident_prune = now_mono

    def cleanup_expired_logs(self) -> None:
        now = datetime.now().astimezone()
        biz_cutoff = now - timedelta(days=self.config.biz.retention_days)
        if self._db is not None and self.config.biz.write_sqlite:
            self._db.prune_biz_logs_before(biz_cutoff.strftime("%Y-%m-%d"))
        if self._db is not None:
            events_cutoff = datetime.now(UTC) - timedelta(days=self._events_retention_days)
            self._db.prune_events_before(events_cutoff.isoformat(timespec="milliseconds"))
        for directory, days in (
            (self.biz_dir, self.config.biz.retention_days),
            (self.ai_dir, self.config.ai.retention_days),
            (self.ai_incidents_dir, self.config.ai.retention_days),
            (self.dev_dir, self.config.dev.retention_days),
            (self.dev_modules_dir, self.config.dev.retention_days),
        ):
            self._prune_dir(directory, now - timedelta(days=days))
        now_mono = time.monotonic()
        with self._lock:
            self._prune_dedup_state_locked(now_mono)
            self._prune_incident_map_locked(now_mono)

    @staticmethod
    def _prune_dir(directory: Path, cutoff: datetime) -> None:
        if not directory.exists():
            return
        cutoff_ts = cutoff.timestamp()
        cutoff_day = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
        for path in directory.iterdir():
            if not path.is_file():
                continue
            # 跳过正在活跃写入的当前开发日志文件（无轮转后缀）
            if path.name in ("app.log", "error.log") or (path.parent.name == "modules" and path.suffix == ".log"):
                continue
            try:
                file_dt = datetime.strptime(path.stem[:10], "%Y-%m-%d").replace(tzinfo=cutoff.tzinfo)
                if file_dt < cutoff_day:
                    path.unlink(missing_ok=True)
                    continue
            except ValueError:
                pass
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < cutoff_ts:
                    path.unlink(missing_ok=True)

    # ---- 第一层业务日志：SSE 订阅与历史查询 ----

    def get_recent_biz_logs(self, *, stream_id: str | None = None, limit: int = 200) -> list[BizLogEntry]:
        with self._lock:
            items = list(self._biz_buffer)
        if stream_id:
            items = [e for e in items if e.matches_stream(stream_id)]
        return items[-limit:]

    def subscribe_biz_logs(self, loop: asyncio.AbstractEventLoop, *, maxsize: int = 256) -> asyncio.Queue[BizLogEntry]:
        q: asyncio.Queue[BizLogEntry] = asyncio.Queue(maxsize=maxsize)
        with self._lock:
            self._sse_subscribers.append((loop, q))
        return q

    def unsubscribe_biz_logs(self, q: asyncio.Queue[BizLogEntry]) -> None:
        with self._lock:
            self._sse_subscribers = [(lp, sub_q) for lp, sub_q in self._sse_subscribers if sub_q is not q]

    def list_biz_log_dates(self) -> list[str]:
        if not self.biz_dir.exists():
            return []
        dates: set[str] = set()
        for path in self.biz_dir.iterdir():
            if path.is_file() and path.suffix in (".log", ".jsonl") and _DATE_RE.match(path.stem):
                with contextlib.suppress(ValueError):
                    _validate_date_str(path.stem)
                    dates.add(path.stem)
        return sorted(dates, reverse=True)

    def query_biz_history(
        self,
        date_str: str,
        *,
        stream_id: str | None = None,
        level: str | None = None,
        error_code: str | None = None,
        keyword: str | None = None,
        limit: int = 500,
    ) -> list[BizLogEntry]:
        _validate_date_str(date_str)
        jsonl_path = self.biz_dir / f"{date_str}.jsonl"
        if limit <= 0 or not jsonl_path.exists():
            return []

        lvl_upper = level.upper() if level else None
        kw_lower = keyword.lower() if keyword else None
        results: deque[BizLogEntry] = deque(maxlen=limit)
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    entry = BizLogEntry.model_validate_json(raw_line)
                except Exception:  # noqa: S112 - 容忍单行损坏的 JSONL 记录并继续扫描后续日志
                    continue
                if (stream_id and not entry.matches_stream(stream_id)) or (lvl_upper and entry.level != lvl_upper):
                    continue
                if error_code and entry.error_code != error_code:
                    continue
                if (
                    kw_lower
                    and kw_lower
                    not in f"{entry.message} {entry.error_code or ''} {entry.stream_name or ''} {entry.rule_name or ''} {entry.rule_id or ''}".lower()
                ):
                    continue
                results.append(entry)
        return list(results)

    def search_biz_logs(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        stream_id: str | None = None,
        level: str | None = None,
        error_code: str | None = None,
        keyword: str | None = None,
        limit: int = 500,
    ) -> list[BizLogEntry]:
        """跨多天检索 L1 业务日志（开启 SQLite 双写时直查索引，否则回退扫描本地 JSONL）。"""
        if self._db is not None and self.config.biz.write_sqlite:
            return self._db.query_biz_logs(
                start_date=start_date,
                end_date=end_date,
                stream_id=stream_id,
                level=level,
                error_code=error_code,
                keyword=keyword,
                limit=limit,
            )

        results: list[BizLogEntry] = []
        for d in sorted(self.list_biz_log_dates()):
            if (start_date and d < start_date) or (end_date and d > end_date):
                continue
            results.extend(
                self.query_biz_history(
                    d, stream_id=stream_id, level=level, error_code=error_code, keyword=keyword, limit=limit
                )
            )
        return results[-limit:]

    def get_biz_log_file_path(self, date_str: str) -> Path | None:
        # 严格校验日期格式，防止路径穿越
        try:
            _validate_date_str(date_str)
        except ValueError:
            return None
        target = self.biz_dir / f"{date_str}.log"
        return target if target.exists() else None

    def flush(self, timeout: float = 5.0) -> bool:
        """向异步写队列投递屏障事件并阻塞等待，确保此前所有日志已落盘刷新。"""
        if not self._writer_thread.is_alive():
            return False
        done = threading.Event()
        try:
            self._write_queue.put(("flush", done), timeout=timeout)
        except queue.Full:
            return False
        return done.wait(timeout=timeout)

    @staticmethod
    def _close_logger_handlers(logger: logging.Logger, handlers: Iterable[logging.Handler]) -> None:
        for handler in list(handlers):
            logger.removeHandler(handler)
            with contextlib.suppress(Exception):
                handler.close()

    def close(self) -> None:
        """优雅停机：投递毒丸唤醒写线程排空队列，随后在持锁下关闭所有复用句柄与滚动处理器。"""
        self._stop_event.set()
        with contextlib.suppress(queue.Full):
            self._write_queue.put_nowait(None)
        self._writer_thread.join(timeout=5.0)
        with self._lock:
            self._closed = True
        with self._io_lock:
            self._close_daily_handles_locked()
            self._close_logger_handlers(self._dev_root_logger, self._dev_root_logger.handlers)
            for mod_key, handler in list(self._module_handlers.items()):
                child = self._module_loggers.get(mod_key)
                if child is not None:
                    self._close_logger_handlers(child, (handler,))
                else:
                    with contextlib.suppress(Exception):
                        handler.close()
            self._module_handlers.clear()
            self._module_loggers.clear()


class ScopedLogger:
    """绑定了模块名与可选 stream_id 的便捷日志记录器。"""

    def __init__(self, hub: LogHub, *, module: str, stream_id: str | None = None) -> None:
        self._hub = hub
        self._module = module
        self._stream_id = stream_id

    def bind(self, *, stream_id: str | None = None, module: str | None = None) -> ScopedLogger:
        return ScopedLogger(
            self._hub,
            module=module or self._module,
            stream_id=stream_id if stream_id is not None else self._stream_id,
        )

    def breadcrumb(self, event: str, **detail: Any) -> None:
        self._hub.add_breadcrumb(self._module, event, stream_id=self._stream_id, detail=detail)

    def _emit_dev(
        self,
        level: str,
        message: str,
        *,
        code: ErrorCode | str | None = None,
        exc: BaseException | None = None,
        write_ai: bool | None = None,
        capture_source: bool = False,
        context: dict[str, Any] | None = None,
    ) -> None:
        self._hub.emit_dev(
            level,
            self._module,
            message,
            stream_id=self._stream_id,
            error_code=code,
            context=context,
            exc=exc,
            write_ai=write_ai,
            source=_capture_caller_location(3) if capture_source else None,
        )

    def _emit_biz(
        self,
        level: Literal["INFO", "WARNING", "ERROR"],
        biz_msg: str = "",
        *,
        message_key: str | None = None,
        message_params: dict[str, Any] | None = None,
        code: ErrorCode | str | None = None,
        hint: str | None = None,
        dev_msg: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        deduplicate: bool = True,
        frame_id: int | None = None,
        trace_id: str | None = None,
        voice: dict[str, Any] | None = None,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: Literal["single", "multi"] | None = None,
        related_stream_ids: list[str] | None = None,
    ) -> BizLogEntry | None:
        return self._hub.emit_biz(
            level,
            self._module,
            biz_msg,
            message_key=message_key,
            message_params=message_params,
            stream_id=self._stream_id,
            code=code,
            hint=hint,
            dev_msg=dev_msg,
            context=context,
            exc=exc,
            deduplicate=deduplicate,
            frame_id=frame_id,
            trace_id=trace_id,
            source=_capture_caller_location(3),
            voice=voice,
            rule_id=rule_id,
            rule_name=rule_name,
            rule_scope=rule_scope,
            related_stream_ids=related_stream_ids,
        )

    def dev_debug(self, message: str, **context: Any) -> None:
        self._emit_dev("DEBUG", message, context=context)

    def dev_info(self, message: str, **context: Any) -> None:
        self._emit_dev("INFO", message, context=context)

    def dev_warning(self, message: str, *, exc: BaseException | None = None, **context: Any) -> None:
        self._emit_dev("WARNING", message, exc=exc, capture_source=True, context=context)

    def dev_error(
        self, message: str, *, code: ErrorCode | str | None = None, exc: BaseException | None = None, **context: Any
    ) -> None:
        self._emit_dev("ERROR", message, code=code, exc=exc, write_ai=True, capture_source=True, context=context)

    def biz_info(
        self,
        biz_msg: str = "",
        *,
        message_key: str | None = None,
        message_params: dict[str, Any] | None = None,
        code: ErrorCode | str | None = None,
        hint: str | None = None,
        dev_msg: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        deduplicate: bool = False,
        frame_id: int | None = None,
        trace_id: str | None = None,
        voice: dict[str, Any] | None = None,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: Literal["single", "multi"] | None = None,
        related_stream_ids: list[str] | None = None,
    ) -> BizLogEntry | None:
        return self._emit_biz(
            "INFO",
            biz_msg,
            message_key=message_key,
            message_params=message_params,
            code=code,
            hint=hint,
            dev_msg=dev_msg,
            context=context,
            exc=exc,
            deduplicate=deduplicate,
            frame_id=frame_id,
            trace_id=trace_id,
            voice=voice,
            rule_id=rule_id,
            rule_name=rule_name,
            rule_scope=rule_scope,
            related_stream_ids=related_stream_ids,
        )

    def biz_warning(
        self,
        biz_msg: str = "",
        *,
        message_key: str | None = None,
        message_params: dict[str, Any] | None = None,
        code: ErrorCode | str | None = None,
        hint: str | None = None,
        dev_msg: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        deduplicate: bool = True,
        frame_id: int | None = None,
        trace_id: str | None = None,
        voice: dict[str, Any] | None = None,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: Literal["single", "multi"] | None = None,
        related_stream_ids: list[str] | None = None,
    ) -> BizLogEntry | None:
        return self._emit_biz(
            "WARNING",
            biz_msg,
            message_key=message_key,
            message_params=message_params,
            code=code,
            hint=hint,
            dev_msg=dev_msg,
            context=context,
            exc=exc,
            deduplicate=deduplicate,
            frame_id=frame_id,
            trace_id=trace_id,
            voice=voice,
            rule_id=rule_id,
            rule_name=rule_name,
            rule_scope=rule_scope,
            related_stream_ids=related_stream_ids,
        )

    def biz_error(
        self,
        biz_msg: str = "",
        *,
        message_key: str | None = None,
        message_params: dict[str, Any] | None = None,
        code: ErrorCode | str | None = None,
        hint: str | None = None,
        dev_msg: str | None = None,
        context: dict[str, Any] | None = None,
        exc: BaseException | None = None,
        deduplicate: bool = True,
        frame_id: int | None = None,
        trace_id: str | None = None,
        voice: dict[str, Any] | None = None,
        rule_id: str | None = None,
        rule_name: str | None = None,
        rule_scope: Literal["single", "multi"] | None = None,
        related_stream_ids: list[str] | None = None,
    ) -> BizLogEntry | None:
        return self._emit_biz(
            "ERROR",
            biz_msg,
            message_key=message_key,
            message_params=message_params,
            code=code,
            hint=hint,
            dev_msg=dev_msg,
            context=context,
            exc=exc,
            deduplicate=deduplicate,
            frame_id=frame_id,
            trace_id=trace_id,
            voice=voice,
            rule_id=rule_id,
            rule_name=rule_name,
            rule_scope=rule_scope,
            related_stream_ids=related_stream_ids,
        )
