from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import numpy as np

from cv_stream_base.core.ingest.models import FramePacket


@dataclass(slots=True)
class Detection:
    """JSON 模式算法返回的单条目标检测框信息。"""

    bbox: tuple[int, int, int, int]  # 检测框坐标 (x1, y1, x2, y2)
    label: str  # 标准字段 1：原始目标类别码（如 "person"），供规则引擎稳定匹配
    score: float
    is_alert: bool = False
    color: tuple[int, int, int] | None = None  # 自定义边框颜色（BGR）
    state: str | None = None  # 标准字段 2：原始目标状态/属性码（如 "helmet_missing"）
    display_label: str | None = None  # 翻译后的目标类别（由 ManagedInferenceProxy 自动填充）
    display_state: str | None = None  # 翻译后的目标状态（由 ManagedInferenceProxy 自动填充）

    @property
    def resolved_label(self) -> str:
        return self.display_label or self.label

    @property
    def resolved_state(self) -> str | None:
        return self.display_state or self.state

    @property
    def display_text(self) -> str:
        """用于画框与业务告警的组合展示文案：有状态时拼为 '人员 · 未戴安全帽'，无状态时为 '人员'。"""
        if self.resolved_state:
            return f"{self.resolved_label} · {self.resolved_state}"
        return self.resolved_label


@dataclass(slots=True)
class AlgoAlert:
    """算法触发的业务告警，会自动推送到现场人员的实时日志框。"""

    message: str = ""
    level: Literal["INFO", "WARNING", "ERROR"] = "WARNING"
    detail: dict[str, Any] = field(default_factory=dict)
    message_key: str | None = None
    message_params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AlgoResult:
    """
    统一算法输出结构，同时兼容两种返回模式：
      - JSON 模式：填充 `detections`，由内置 FrameRenderer 自动画框与中文标签。
      - 图片模式：直接填充 `rendered_image`，跳过画框直接透传推流。
    """

    detections: list[Detection] = field(default_factory=list)
    rendered_image: np.ndarray | None = None
    alerts: list[AlgoAlert] = field(default_factory=list)
    inference_ms: float = 0.0  # <= 0 时由 StreamPipeline 自动填充端到端推理耗时
    extra: dict[str, Any] = field(default_factory=dict)


class AlgorithmAdapter(Protocol):
    """具体业务算法适配器需实现的统一协议接口（由管线单线程串行调用）。"""

    def process(self, packet: FramePacket) -> AlgoResult: ...

    def close(self) -> None: ...
