from __future__ import annotations

import re
from typing import Any

# 匹配 rtsp://user:pass@host、rtsp://:pass@host 或密码中含 @ 的凭据片段
# 仅遮蔽密码段（保留协议、用户名与主机 IP），兼顾安全性与现场排障可读性
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]*:)([^\s/?#]+)(@[^/\s?#]+)")
# 匹配 URL 查询参数中的敏感凭据（如 ?token=... / &api_key=...）
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|api[-_]?key|x[-_]api[-_]key|secret|client_secret|private_key|password|passwd|pwd)=)([^&\s#]+)",
    re.IGNORECASE,
)
# 匹配 Authorization: Bearer <secret> / Basic <b64> 凭据（含引号或等号分隔场景）
_AUTH_HEADER_RE = re.compile(
    r"(\bAuthorization['\"]?\s*[:=]\s*['\"]?(?:Bearer|Basic)\s+)([^\s'\",;]+)",
    re.IGNORECASE,
)
# 匹配独立出现的 Bearer <secret> 令牌
_BEARER_TOKEN_RE = re.compile(r"\b(Bearer\s+)([^\s'\",;]+)", re.IGNORECASE)
_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "token",
        "api_key",
        "apikey",
        "api-key",
        "x_api_key",
        "x-api-key",
        "authorization",
        "access_token",
        "refresh_token",
        "client_secret",
        "private_key",
        "cookie",
        "set_cookie",
        "set-cookie",
    }
)
_SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "auth",
    "cookie",
    "session",
    "api_key",
    "apikey",
    "private_key",
    "access_token",
    "refresh_token",
)


def _is_sensitive_key(key: str) -> bool:
    lower_key = key.lower()
    norm_key = lower_key.replace("-", "_")
    if lower_key in _SENSITIVE_KEYS or norm_key in _SENSITIVE_KEYS:
        return True
    return any(sub in norm_key for sub in _SENSITIVE_KEY_SUBSTRINGS)


def sanitize_url(url: str) -> str:
    """将 URL 中的密码及敏感查询参数脱敏（例如 rtsp://admin:secret@10.0.0.1/stream?token=xyz -> rtsp://admin:***@10.0.0.1/stream?token=***）。"""
    masked = _URL_CRED_RE.sub(r"\1***\3", url)
    return _URL_QUERY_SECRET_RE.sub(r"\1***", masked)


def sanitize_text(text: str) -> str:
    """对任意错误消息或异常堆栈文本执行 URL 凭据、查询参数与 Authorization Bearer/Basic 令牌脱敏。"""
    masked = sanitize_url(text)
    masked = _AUTH_HEADER_RE.sub(r"\1***", masked)
    return _BEARER_TOKEN_RE.sub(r"\1***", masked)


def sanitize_value(value: Any, *, key_hint: str | None = None) -> Any:
    """递归脱敏上下文中的密码、Token 和 URL 凭据，确保日志落盘与喂给 AI 时安全无泄漏。"""
    # 1) 命中敏感字段名时整值掩码，避免 Token/密码明文进入日志
    if key_hint and _is_sensitive_key(key_hint):
        return "***"

    # 2) 字符串直接做文本脱敏；容器类型递归处理（tuple 统一转 list 便于 JSON 序列化）
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {str(k): sanitize_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_value(item) for item in value]

    # 3) 基础标量原样保留；其他自定义对象转为脱敏后的 repr，防止 JSON 序列化异常或隐式泄漏 URL
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return sanitize_text(repr(value))


__all__ = [
    "sanitize_text",
    "sanitize_url",
    "sanitize_value",
]
