from __future__ import annotations

from fastapi import Header, Query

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
