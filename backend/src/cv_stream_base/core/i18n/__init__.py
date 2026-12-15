from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path
from typing import Any

SUPPORTED_LOCALES: tuple[str, ...] = ("zh-CN", "en-US")
DEFAULT_LOCALE: str = "zh-CN"

_LOCALE_DIR = Path(__file__).resolve().parent / "locales"
_LOCALE_LOCK = threading.RLock()
_default_locale: str = DEFAULT_LOCALE
_SIMPLE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)}")


def _load_catalogs() -> dict[str, dict[str, str]]:
    """启动时一次性将所有受支持语言的 JSON 词条加载到只读内存字典，保证运行期零磁盘 IO 与线程安全。"""
    catalogs: dict[str, dict[str, str]] = {}
    for locale in SUPPORTED_LOCALES:
        path = _LOCALE_DIR / f"{locale}.json"
        if path.exists():
            catalogs[locale] = json.loads(path.read_text(encoding="utf-8"))
        else:
            catalogs[locale] = {}
    return catalogs


CATALOGS: dict[str, dict[str, str]] = _load_catalogs()


def normalize_locale(raw: str | None, *, fallback: str | None = None) -> str:
    """
    将任意语言标识（支持标准 HTTP Accept-Language 头、简写 zh/en 或完整 BCP-47 标签）
    规范化为受支持的 locale；无法匹配时安全回退到 fallback 或全局默认语言。
    """
    target_fallback: str = (
        fallback if (fallback is not None and fallback in SUPPORTED_LOCALES) else get_default_locale()
    )
    if not raw or not raw.strip():
        return target_fallback

    # 1) 解析 Accept-Language 列表并按权重 q 降序排列（如 "en-US,en;q=0.9,zh-CN;q=0.8"）
    candidates: list[tuple[float, int, str]] = []
    for idx, part in enumerate(raw.split(",")):
        token = part.strip()
        if not token:
            continue
        pieces = [p.strip() for p in token.split(";")]
        lang_tag = pieces[0].replace("_", "-").lower()
        weight = 1.0
        rejected = False
        for meta in pieces[1:]:
            if meta.lower().startswith("q="):
                try:
                    weight = float(meta[2:])
                except ValueError:
                    rejected = True
                    break
                if not math.isfinite(weight) or weight <= 0.0:
                    rejected = True
                    break
        if rejected:
            continue
        candidates.append((weight, -idx, lang_tag))

    candidates.sort(reverse=True)

    # 2) 按权重依次匹配：先精确匹配完整标签，再按主语言前缀（zh / en）兜底匹配
    for _, _, tag in candidates:
        for supported in SUPPORTED_LOCALES:
            if tag == supported.lower():
                return supported
        prefix = tag.split("-", 1)[0]
        if prefix == "zh":
            return "zh-CN"
        if prefix == "en":
            return "en-US"

    return target_fallback


def set_default_locale(locale: str | None) -> str:
    """设置后端全局默认语言（由启动配置 settings.yaml 或环境变量 CV_LOCALE 初始化）。"""
    global _default_locale
    normalized = normalize_locale(locale, fallback=DEFAULT_LOCALE)
    with _LOCALE_LOCK:
        _default_locale = normalized
    return normalized


def get_default_locale() -> str:
    """获取当前后端全局默认语言，供无 HTTP 请求上下文的后台线程使用。"""
    with _LOCALE_LOCK:
        return _default_locale


def t(key: str, *, locale: str | None = None, **params: Any) -> str:
    """
    后端核心翻译函数。
    查表优先级：指定 locale -> 全局默认 locale -> zh-CN -> 原始 key；
    仅对词库中存在的受信任模板执行安全 `{param}` 替换（禁止属性/索引遍历及宽度 DoS），未命中 key 原样返回。
    """
    active_locale = normalize_locale(locale) if locale else get_default_locale()
    template = (
        CATALOGS.get(active_locale, {}).get(key)
        or CATALOGS.get(get_default_locale(), {}).get(key)
        or CATALOGS.get(DEFAULT_LOCALE, {}).get(key)
    )
    if template is None:
        return key
    if not params:
        return template
    try:
        return _SIMPLE_PLACEHOLDER_RE.sub(
            lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0),
            template,
        )
    except Exception:
        return template


def i18n_field_extra(title_key: str, description_key: str) -> dict[str, Any]:
    """
    构造供 Pydantic `Field(json_schema_extra=...)` 使用的多语言元信息字典。
    显式返回 `dict[str, Any]`，避免 PyCharm / Pyright 因 dict 不变性对字面量字典报重载不匹配警告。
    """
    return {
        "title_key": title_key,
        "description_key": description_key,
    }


def localize_params_schema(params_model: Any, *, locale: str | None = None) -> dict[str, Any]:
    """生成 Pydantic 参数模型的 JSON Schema，并将多语言词条键原地替换为目标语言文本。"""
    schema: dict[str, Any] = params_model.model_json_schema()
    props = schema.get("properties")
    if isinstance(props, dict):
        for prop in props.values():
            if not isinstance(prop, dict):
                continue
            # 将 json_schema_extra 中的词条键替换为当前语言的 title / description，并清理内部键
            title_key = prop.pop("title_key", None)
            desc_key = prop.pop("description_key", None)
            if isinstance(title_key, str):
                prop["title"] = t(title_key, locale=locale)
            if isinstance(desc_key, str):
                prop["description"] = t(desc_key, locale=locale)
    return schema


__all__ = [
    "CATALOGS",
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "get_default_locale",
    "i18n_field_extra",
    "localize_params_schema",
    "normalize_locale",
    "set_default_locale",
    "t",
]
