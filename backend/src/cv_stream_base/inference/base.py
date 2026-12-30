from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from cv_stream_base.core.i18n import DEFAULT_LOCALE, get_default_locale, localize_params_schema, normalize_locale, t
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult


@dataclass(frozen=True, slots=True)
class DisplaySpec:
    """单条算法类别/状态码的多语言展示定义（内聚在对应 Client 模块中，一目了然）。"""

    labels: dict[str, str]  # 如 {"zh-CN": "未戴安全帽", "en-US": "Helmet Missing"}
    color: str | None = None  # 可选十六进制边框颜色（如 "#ff4136"）

    def resolve(self, locale: str | None = None) -> str:
        """按目标语言解析展示文案；缺省回退全局默认语言 -> zh-CN -> 首条可用文案。"""
        if not self.labels:
            return ""
        target = normalize_locale(locale) if locale else get_default_locale()
        if target in self.labels:
            return self.labels[target]
        if DEFAULT_LOCALE in self.labels:
            return self.labels[DEFAULT_LOCALE]
        return next(iter(self.labels.values()))


class InferenceClient(Protocol):
    """
    无状态单帧推理客户端协议：
    只负责将单帧 FramePacket 转换为原始推理输出（检测框 detections 或已标注图 rendered_image），
    不承担连续 N 帧防抖、跨摄像头协同等有状态业务后处理逻辑。
    """

    def process(self, packet: FramePacket) -> AlgoResult: ...

    def close(self) -> None: ...


class BatchInferenceClient(InferenceClient, Protocol):
    """可选扩展协议：支持多帧时序打包或多视角联合批量推理的客户端。"""

    def process_batch(self, packets: Sequence[FramePacket]) -> AlgoResult: ...


def invoke_client_batch(client: InferenceClient, packets: Sequence[FramePacket]) -> AlgoResult:
    """统一批量调用入口：客户端实现 `process_batch` 时优先调用，否则回退为调用最后一帧 `process()`。"""
    if not packets:
        raise ValueError("packets must not be empty")
    batch_fn = getattr(client, "process_batch", None)
    if callable(batch_fn):
        return batch_fn(packets)  # type: ignore[no-any-return]
    return client.process(packets[-1])


InferenceFactory = Callable[[dict[str, Any]], InferenceClient]


@dataclass(frozen=True)
class InferenceSpec:
    """推理客户端元信息：用于前端动态生成参数表单、能力兼容性校验、保存前强校验与驱动级多语言展示映射。"""

    name: str
    label_key: str
    description_key: str
    params_model: type[BaseModel]
    factory: InferenceFactory
    output_mode: Literal["json", "image"] = "json"
    display_map: dict[str, DisplaySpec] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return t(self.label_key)

    @property
    def description(self) -> str:
        return t(self.description_key)

    def localize_meta(self, locale: str | None = None) -> dict[str, Any]:
        """按请求语言生成前端动态表单所需的元数据与本地化 JSON Schema。"""
        schema = localize_params_schema(self.params_model, locale=locale)
        return {
            "name": self.name,
            "label": t(self.label_key, locale=locale),
            "description": t(self.description_key, locale=locale),
            "output_mode": self.output_mode,
            "params_schema": schema,
        }
