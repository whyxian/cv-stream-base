from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Query, Request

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


def verify_api_token(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    token: str | None = Query(default=None),
) -> None:
    """可选 API 鉴权依赖：仅当 ServerConfig.api_token 非空时启用校验（支持 X-API-Key / Bearer / ?token=）。"""
    settings = getattr(request.app.state, "settings", None)
    expected = getattr(getattr(settings, "server", None), "api_token", "") if settings is not None else ""
    if not expected:
        return

    candidate = x_api_key
    if not candidate and authorization and authorization.lower().startswith("bearer "):
        candidate = authorization[7:].strip()
    if not candidate and token:
        candidate = token

    if not candidate or not hmac.compare_digest(candidate, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing API token")
