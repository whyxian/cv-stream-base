from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from cv_stream_base.config import MultiStreamRuleConfig, RuleBindingConfig
from cv_stream_base.core.i18n import t
from cv_stream_base.core.pipeline.models import AlgoResult
from cv_stream_base.rules.state_machine import StateMachineSpec


@dataclass(slots=True)
class FrameInferenceSnapshot:
    """单帧推理结果快照，作为输入传递给单流规则链与跨摄像头规则协调器。"""

    stream_id: str
    stream_name: str
    frame_id: int
    mono_ts: float  # 单调时钟时间戳（用于防系统校时跳变的时间窗口对齐）
    wall_ts: float  # 墙上时钟时间戳（用于事件记录与日志展示）
    result: AlgoResult


__all__ = [
    "FrameInferenceSnapshot",
    "MultiStreamRuleConfig",
    "RuleBindingConfig",
    "RuleSpec",
]


@dataclass(frozen=True)
class RuleSpec:
    """规则元信息：同时服务于后端参数强校验、输出模式兼容性校验与前端动态 Schema 表单生成。"""

    name: str
    scope: Literal["single", "multi"]
    label_key: str
    description_key: str
    params_model: type[BaseModel]
    factory: Callable[[dict[str, Any]], Any]
    supported_modes: tuple[Literal["json", "image"], ...] = ("json", "image")
    state_machine: StateMachineSpec | None = None

    def localize_meta(self, locale: str | None = None) -> dict[str, Any]:
        """按请求语言输出本地化规则描述、JSON Schema 与可选状态机拓扑。"""
        schema = self.params_model.model_json_schema()
        props = schema.get("properties")
        if isinstance(props, dict):
            for prop in props.values():
                if not isinstance(prop, dict):
                    continue
                title_key = prop.pop("title_key", None)
                desc_key = prop.pop("description_key", None)
                if isinstance(title_key, str):
                    prop["title"] = t(title_key, locale=locale)
                if isinstance(desc_key, str):
                    prop["description"] = t(desc_key, locale=locale)
        return {
            "name": self.name,
            "scope": self.scope,
            "label": t(self.label_key, locale=locale),
            "description": t(self.description_key, locale=locale),
            "supported_modes": list(self.supported_modes),
            "params_schema": schema,
            "state_machine": self.state_machine.localize(locale) if self.state_machine else None,
        }
