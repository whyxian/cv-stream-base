from __future__ import annotations

import contextlib
import json
import re
import uuid
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from cv_stream_base.core.i18n import normalize_locale, t
from cv_stream_base.core.logging import ErrorCode

REQUEST_ID_HEADER = "X-Request-Id"
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ApiCode(StrEnum):
    """统一 REST API 失败语义错误码（2xx 成功返回裸 JSON，仅 4xx/5xx 返回错误信封）。"""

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


class ApiErrorBody(BaseModel):
    """统一 4xx/5xx 错误响应信封模型。"""

    code: str
    message: str
    trace_id: str | None = None
    data: Any = None


class ApiError(Exception):
    """受控业务异常：由全局异常处理器统一序列化为 `{code, message, trace_id, data}` 响应。"""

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


def _sanitize_request_id(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    return cleaned if _SAFE_REQUEST_ID_RE.match(cleaned) else None


def _get_or_create_request_id(request: Request) -> str:
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    incoming = _sanitize_request_id(request.headers.get(REQUEST_ID_HEADER))
    request_id = incoming or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    return request_id


def api_error_response(
    status_code: int,
    code: ApiCode | str,
    message: str,
    *,
    data: Any = None,
    trace_id: str | None = None,
) -> JSONResponse:
    """构造统一 4xx/5xx 错误 JSONResponse（保留真实 HTTP 状态码并回写 X-Request-Id）。"""
    headers = {REQUEST_ID_HEADER: trace_id} if trace_id else None
    return JSONResponse(
        status_code=status_code,
        content={
            "code": str(code),
            "message": message,
            "trace_id": trace_id,
            "data": data,
        },
        headers=headers,
    )


def register_request_id_middleware(app: FastAPI) -> None:
    """注册全链路 X-Request-Id 中间件：校验/透传客户端请求 ID 或自动生成并回写响应头。"""

    @app.middleware("http")
    async def _attach_request_id(request: Request, call_next: Any) -> Response:
        request_id = _get_or_create_request_id(request)
        response: Response = await call_next(request)
        response.headers.setdefault(REQUEST_ID_HEADER, request_id)
        return response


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
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        trace_id = _get_or_create_request_id(request)
        return api_error_response(exc.status_code, exc.code, exc.message, data=exc.data, trace_id=trace_id)

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        trace_id = _get_or_create_request_id(request)
        detail = exc.detail
        message = detail if isinstance(detail, str) else json.dumps(jsonable_encoder(detail), ensure_ascii=False)
        return api_error_response(exc.status_code, _status_to_api_code(exc.status_code), message, trace_id=trace_id)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        trace_id = _get_or_create_request_id(request)
        locale = _request_locale(request)
        errors = jsonable_encoder(exc.errors())
        parts = [
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
            for err in errors[:5]
            if isinstance(err, dict)
        ]
        summary = "; ".join(parts) if parts else t("api.error.validation_failed", locale=locale)
        return api_error_response(
            422,
            ApiCode.VALIDATION_ERROR,
            summary,
            data={"errors": errors},
            trace_id=trace_id,
        )

    @app.exception_handler(Exception)
    async def _handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        # 1) 复用全链路 X-Request-Id 作为追踪号，脱敏写入 LogHub，禁止向客户端暴露原始堆栈
        trace_id = _get_or_create_request_id(request)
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
        # 2) 返回统一错误信封（顶层 trace_id + X-Request-Id 响应头）
        return api_error_response(
            500,
            ApiCode.INTERNAL_ERROR,
            t("api.error.internal_server_error", locale=locale, trace_id=trace_id),
            data={"trace_id": trace_id},
            trace_id=trace_id,
        )


__all__ = [
    "REQUEST_ID_HEADER",
    "ApiCode",
    "ApiError",
    "ApiErrorBody",
    "api_error_response",
    "register_exception_handlers",
    "register_request_id_middleware",
]
