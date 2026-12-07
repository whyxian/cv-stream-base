from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from cv_stream_base.core.i18n import t


class ErrorCode(StrEnum):
    """
    统一结构化错误码（格式：E-<模块>-<序号>）。
    同时服务于三处：现场前端排障提示、SQLite 按错误码检索、AI Incident 快照文件命名。
    """

    # RTSP 拉流相关错误码
    RTSP_CONNECT_FAILED = "E-RTSP-001"
    RTSP_READ_TIMEOUT = "E-RTSP-002"
    RTSP_DECODE_ERROR = "E-RTSP-003"
    RTSP_RETRY_EXHAUSTED = "E-RTSP-004"

    # 算法适配器相关错误码
    ALGO_TIMEOUT = "E-ALGO-001"
    ALGO_HTTP_ERROR = "E-ALGO-002"
    ALGO_INVALID_RESPONSE = "E-ALGO-003"
    ALGO_RUNTIME_ERROR = "E-ALGO-004"

    # 视频推流相关错误码
    PUSH_FFMPEG_MISSING = "E-PUSH-001"
    PUSH_PROCESS_CRASHED = "E-PUSH-002"
    PUSH_PIPE_BROKEN = "E-PUSH-003"

    # 管线与系统通用错误码
    PIPE_INIT_ERROR = "E-PIPE-001"
    SYS_UNEXPECTED = "E-SYS-001"


@dataclass(frozen=True)
class ErrorMeta:
    code: ErrorCode
    summary_key: str
    hint_key: str

    @property
    def summary_zh(self) -> str:
        return t(self.summary_key, locale="zh-CN")

    @property
    def it_hint_zh(self) -> str:
        return t(self.hint_key, locale="zh-CN")


def _error_code_slug(code: ErrorCode) -> str:
    """将标准错误码（如 E-RTSP-001）规范为统一小写下划线片段（e_rtsp_001）。"""
    return code.value.lower().replace("-", "_")


def error_summary_key(code: ErrorCode) -> str:
    return f"log.err.{_error_code_slug(code)}_summary"


def error_hint_key(code: ErrorCode) -> str:
    return f"log.err.{_error_code_slug(code)}_hint"


ERROR_CATALOG: dict[ErrorCode, ErrorMeta] = {
    code: ErrorMeta(
        code=code,
        summary_key=error_summary_key(code),
        hint_key=error_hint_key(code),
    )
    for code in ErrorCode
}


def _coerce_error_code(code: ErrorCode | str | None) -> ErrorCode | None:
    if code is None:
        return None
    try:
        return code if isinstance(code, ErrorCode) else ErrorCode(code)
    except ValueError:
        return None


def get_error_summary(code: ErrorCode | str | None, *, locale: str | None = None) -> str | None:
    """根据错误码查询指定语言的简要故障摘要；允许传入字符串并容忍未知错误码。"""
    enum_code = _coerce_error_code(code)
    if enum_code is None:
        return None
    meta = ERROR_CATALOG.get(enum_code)
    return t(meta.summary_key, locale=locale) if meta else None


def get_error_hint(code: ErrorCode | str | None, *, locale: str | None = None) -> str | None:
    """根据错误码查询指定语言的面向现场/IT 的排查建议；允许传入字符串并容忍未知错误码。"""
    enum_code = _coerce_error_code(code)
    if enum_code is None:
        return None
    meta = ERROR_CATALOG.get(enum_code)
    return t(meta.hint_key, locale=locale) if meta else None
