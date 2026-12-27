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
class VoicePayload:
    """由规则引擎生成的结构化语音播报指令（纯数据协议，与具体客户端播放引擎解耦）。"""

    text: str = ""  # 默认播报文本（第三方客户端可直接读取）
    text_key: str | None = None  # 可选 i18n 词条键（供双语客户端按当前语言实时翻译播报）
    text_params: dict[str, Any] = field(default_factory=dict)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    interrupt: bool = False  # True 时允许打断当前正在播报的低优先级语音
    dedup_key: str | None = None  # 同类播报去重键（如 "cam_01:helmet_missing"）
    cooldown_sec: float = 5.0  # 客户端侧建议防轰炸冷却秒数
    audio_url: str | None = None  # 预留：未来服务端统一 TTS 音频流或预录音频地址

    def to_dict(self, *, fallback_text: str = "") -> dict[str, Any]:
        return {
            "text": self.text or fallback_text,
            "text_key": self.text_key,
            "text_params": dict(self.text_params),
            "priority": self.priority,
            "interrupt": self.interrupt,
            "dedup_key": self.dedup_key,
            "cooldown_sec": self.cooldown_sec,
            "audio_url": self.audio_url,
        }


@dataclass(slots=True)
class AlgoAlert:
    """算法或规则触发的业务告警，会自动推送到现场人员的实时日志框并可选触发客户端语音播报。"""

    message: str = ""
    level: Literal["INFO", "WARNING", "ERROR"] = "WARNING"
    detail: dict[str, Any] = field(default_factory=dict)
    message_key: str | None = None
    message_params: dict[str, Any] = field(default_factory=dict)
    voice: VoicePayload | None = None
    outcome: Literal["compliant", "non_compliant"] | None = None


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
