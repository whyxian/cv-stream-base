from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import numpy as np

from cv_stream_base.core.ingest.models import FramePacket


@dataclass(slots=True)
class Detection:
    """JSON 模式算法返回的单条目标检测框信息。"""

    bbox: tuple[int, int, int, int]  # 检测框坐标 (x1, y1, x2, y2)
    label: str
    score: float
    is_alert: bool = False
    color: tuple[int, int, int] | None = None  # 自定义边框颜色（BGR）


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
