from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic import BaseModel

from cv_stream_base.config import MultiStreamRuleConfig, RuleBindingConfig
from cv_stream_base.core.i18n import localize_params_schema, t
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult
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
    frame: Any = None  # 可选只读原始帧引用（零拷贝），供时序/多视角/二次复核规则按需读取


def _clone_packet_image(packet: FramePacket) -> FramePacket:
    """跨线程移交后台异步推理前复制图像缓冲，避免主线程/OpenCV 原地绘制造成数据竞争。"""
    img = packet.image
    copy_fn = getattr(img, "copy", None)
    if callable(copy_fn):
        return replace(packet, image=copy_fn())
    return packet


class RuleContext:
    """注入给后处理规则的运行时上下文（提供非阻塞异步二次推理派发能力）。"""

    def __init__(
        self,
        submit_fn: Callable[
            [str, list[FramePacket], Callable[[AlgoResult], list[AlgoAlert] | None], str | None],
            bool,
        ],
    ) -> None:
        self._submit_fn = submit_fn

    def submit_inference(
        self,
        *,
        service_id: str,
        packets: FramePacket | Sequence[FramePacket],
        on_result: Callable[[AlgoResult], list[AlgoAlert] | None],
        dedup_key: str | None = None,
    ) -> bool:
        """非阻塞提交单帧/多帧/多视角二次推理任务；自动隔离图像缓冲副本。"""
        raw_list = [packets] if isinstance(packets, FramePacket) else list(packets)
        if not raw_list:
            return False
        cloned = [_clone_packet_image(pkt) for pkt in raw_list]
        return self._submit_fn(service_id, cloned, on_result, dedup_key)


__all__ = [
    "FrameInferenceSnapshot",
    "MultiStreamRuleConfig",
    "RuleBindingConfig",
    "RuleContext",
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
        schema = localize_params_schema(self.params_model, locale=locale)
        return {
            "name": self.name,
            "scope": self.scope,
            "label": t(self.label_key, locale=locale),
            "description": t(self.description_key, locale=locale),
            "supported_modes": list(self.supported_modes),
            "params_schema": schema,
            "state_machine": self.state_machine.localize(locale) if self.state_machine else None,
        }
