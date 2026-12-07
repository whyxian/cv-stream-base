from __future__ import annotations

import re
from typing import Any

# 匹配 rtsp://user:pass@host 或 http(s)://user:pass@host 中的密码片段
# 仅遮蔽密码段（保留协议、用户名与主机 IP），兼顾安全性与现场排障可读性
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)([^@\s]+)(@)")
_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "token",
        "api_key",
        "apikey",
        "authorization",
        "access_token",
    }
)


def sanitize_url(url: str) -> str:
    """将 URL 中的密码脱敏（例如 rtsp://admin:secret@10.0.0.1/stream -> rtsp://admin:***@10.0.0.1/stream）。"""
    return _URL_CRED_RE.sub(r"\1***\3", url)


def sanitize_value(value: Any, *, key_hint: str | None = None) -> Any:
    """递归脱敏上下文中的密码、Token 和 URL 凭据，确保日志落盘与喂给 AI 时安全无泄漏。"""
    # 1) 命中敏感字段名时整值掩码，避免 Token/密码明文进入日志
    if key_hint and key_hint.lower() in _SENSITIVE_KEYS:
        return "***"

    # 2) 字符串直接做 URL 凭据脱敏；容器类型递归处理（tuple 统一转 list 便于 JSON 序列化）
    if isinstance(value, str):
        return sanitize_url(value)
    if isinstance(value, dict):
        return {str(k): sanitize_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_value(item) for item in value]

    # 3) 基础标量原样保留；其他自定义对象转为脱敏后的 repr，防止 JSON 序列化异常或隐式泄漏 URL
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return sanitize_url(repr(value))
