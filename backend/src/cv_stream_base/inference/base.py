from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult


class InferenceClient(Protocol):
    """
    无状态单帧推理客户端协议：
    只负责将单帧 FramePacket 转换为原始推理输出（检测框 detections 或已标注图 rendered_image），
    不承担连续 N 帧防抖、跨摄像头协同等有状态业务后处理逻辑。
    """

    def process(self, packet: FramePacket) -> AlgoResult: ...

    def close(self) -> None: ...


InferenceFactory = Callable[[dict[str, Any]], InferenceClient]


@dataclass(frozen=True)
class InferenceSpec:
    """推理客户端元信息：用于前端动态生成参数表单、能力兼容性校验与保存前 Pydantic 强校验。"""

    name: str
    label_key: str
    description_key: str
    params_model: type[BaseModel]
    factory: InferenceFactory
    output_mode: Literal["json", "image"] = "json"

    @property
    def label(self) -> str:
        return t(self.label_key)

    @property
    def description(self) -> str:
        return t(self.description_key)

    def localize_meta(self, locale: str | None = None) -> dict[str, Any]:
        """按请求语言生成前端动态表单所需的元数据与本地化 JSON Schema。"""
        schema = self.params_model.model_json_schema()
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
        return {
            "name": self.name,
            "label": t(self.label_key, locale=locale),
            "description": t(self.description_key, locale=locale),
            "output_mode": self.output_mode,
            "params_schema": schema,
        }
