from __future__ import annotations

import contextlib
import json
import uuid
from enum import StrEnum
from typing import Any, Generic, TypeVar

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from cv_stream_base.core.i18n import normalize_locale, t
from cv_stream_base.core.logging import ErrorCode

T = TypeVar("T")


class ApiCode(StrEnum):
    """统一 REST API 语义业务码（成功固定为 OK，失败对应稳定可编程错误码）。"""

    OK = "OK"
    AUTH_UNAUTHORIZED = "AUTH_UNAUTHORIZED"
    BAD_REQUEST = "BAD_REQUEST"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    STREAM_NOT_FOUND = "STREAM_NOT_FOUND"
    STREAM_ALREADY_EXISTS = "STREAM_ALREADY_EXISTS"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    CONFLICT = "CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    SSE_SUBSCRIBER_LIMIT = "SSE_SUBSCRIBER_LIMIT"
    INTERNAL_ERROR = ErrorCode.SYS_UNEXPECTED.value


class ApiResponse(BaseModel, Generic[T]):
    """统一 JSON 响应信封模型。"""

    code: str = ApiCode.OK
    message: str = "ok"
    data: T | None = None


class ApiError(Exception):
    """受控业务异常：由全局异常处理器统一序列化为 `{code, message, data}` 响应。"""

    def __init__(
        self,
        status_code: int,
        code: ApiCode | str,
        message: str,
        *,
        data: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = str(code)
        self.message = message
        self.data = data


def api_ok(data: Any = None, *, message: str = "ok") -> dict[str, Any]:
    """构造成功响应信封。"""
    return {
        "code": ApiCode.OK.value,
        "message": message,
        "data": data,
    }


def api_error_response(
    status_code: int,
    code: ApiCode | str,
    message: str,
    *,
    data: Any = None,
) -> JSONResponse:
    """构造失败响应 JSONResponse（保留真实 HTTP 状态码）。"""
    return JSONResponse(
        status_code=status_code,
        content={
            "code": str(code),
            "message": message,
            "data": data,
        },
    )


def _status_to_api_code(status_code: int) -> ApiCode:
    mapping: dict[int, ApiCode] = {
        400: ApiCode.BAD_REQUEST,
        401: ApiCode.AUTH_UNAUTHORIZED,
        404: ApiCode.RESOURCE_NOT_FOUND,
        405: ApiCode.METHOD_NOT_ALLOWED,
        409: ApiCode.CONFLICT,
        422: ApiCode.VALIDATION_ERROR,
        429: ApiCode.RATE_LIMITED,
        503: ApiCode.SERVICE_UNAVAILABLE,
    }
    if status_code in mapping:
        return mapping[status_code]
    return ApiCode.INTERNAL_ERROR if status_code >= 500 else ApiCode.BAD_REQUEST


def _request_locale(request: Request) -> str:
    lang = request.query_params.get("lang")
    if lang:
        return normalize_locale(lang)
    return normalize_locale(request.headers.get("accept-language"))


def register_exception_handlers(app: FastAPI) -> None:
    """注册全站统一异常处理器：覆盖受控业务异常、HTTP 异常、参数校验失败与 500 兜底脱敏落盘。"""

    @app.exception_handler(ApiError)
    async def _handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return api_error_response(exc.status_code, exc.code, exc.message, data=exc.data)

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        message = detail if isinstance(detail, str) else json.dumps(jsonable_encoder(detail), ensure_ascii=False)
        return api_error_response(exc.status_code, _status_to_api_code(exc.status_code), message)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        locale = _request_locale(request)
        errors = jsonable_encoder(exc.errors())
        parts = [
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
            for err in errors[:5]
            if isinstance(err, dict)
        ]
        summary = "; ".join(parts) if parts else t("api.error.validation_failed", locale=locale)
        return api_error_response(422, ApiCode.VALIDATION_ERROR, summary, data={"errors": errors})

    @app.exception_handler(Exception)
    async def _handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        # 1) 生成唯一追踪号，脱敏写入 LogHub 系统故障日志，禁止向客户端暴露原始异常堆栈
        trace_id = uuid.uuid4().hex[:12]
        locale = _request_locale(request)
        log_hub = getattr(request.app.state, "log_hub", None)
        if log_hub is not None:
            with contextlib.suppress(Exception):
                log_hub.emit_biz(
                    "ERROR",
                    "api_server",
                    message_key="api.error.internal_server_error",
                    message_params={"trace_id": trace_id},
                    code=ErrorCode.SYS_UNEXPECTED,
                    dev_msg=f"Unhandled API exception on {request.method} {request.url.path}",
                    context={
                        "trace_id": trace_id,
                        "method": request.method,
                        "path": request.url.path,
                    },
                    exc=exc,
                    trace_id=trace_id,
                    deduplicate=False,
                    is_system_fault=True,
                )
        # 2) 返回统一错误信封与本地化兜底提示
        return api_error_response(
            500,
            ApiCode.INTERNAL_ERROR,
            t("api.error.internal_server_error", locale=locale, trace_id=trace_id),
            data={"trace_id": trace_id},
        )


__all__ = [
    "ApiCode",
    "ApiError",
    "ApiResponse",
    "api_error_response",
    "api_ok",
    "register_exception_handlers",
]
