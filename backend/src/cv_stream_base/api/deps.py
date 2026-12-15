from __future__ import annotations

import hmac

from fastapi import Header, Query, Request

from cv_stream_base.api.responses import ApiCode, ApiError
from cv_stream_base.core.i18n import normalize_locale


def get_locale(
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    lang: str | None = Query(default=None, description="Optional locale override (e.g. zh-CN, en-US)"),
) -> str:
    """FastAPI 请求级语言解析依赖：优先读取查询参数 lang，其次解析 Accept-Language 请求头。"""
    # 1) 允许通过 ?lang=en-US 显式覆盖（便于浏览器直接调试或下载链接指定语言）
    if lang:
        return normalize_locale(lang)
    # 2) 默认从浏览器/前端 SDK 自动携带的 Accept-Language 请求头中提取语言
    return normalize_locale(accept_language)


def _check_api_token(
    request: Request,
    *,
    x_api_key: str | None,
    authorization: str | None,
    query_token: str | None = None,
) -> None:
    """校验 API Token（使用 UTF-8 字节定长比较，防止非 ASCII 字符触发 TypeError）。"""
    settings = getattr(request.app.state, "settings", None)
    expected = getattr(getattr(settings, "server", None), "api_token", "") if settings is not None else ""
    if not expected:
        return

    candidate = x_api_key
    if not candidate and authorization and authorization.lower().startswith("bearer "):
        candidate = authorization[7:].strip()
    if not candidate and query_token:
        candidate = query_token

    if not candidate or not hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8")):
        raise ApiError(401, ApiCode.AUTH_UNAUTHORIZED, "Invalid or missing API token")


def verify_api_token(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    """标准 API 鉴权依赖：仅接受 X-API-Key 或 Authorization: Bearer 请求头。"""
    _check_api_token(request, x_api_key=x_api_key, authorization=authorization)


def verify_api_token_sse(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    token: str | None = Query(default=None),
) -> None:
    """SSE 专用鉴权依赖：兼容浏览器 EventSource 无法自定义请求头的限制，额外允许 ?token= 查询参数。"""
    _check_api_token(request, x_api_key=x_api_key, authorization=authorization, query_token=token)
