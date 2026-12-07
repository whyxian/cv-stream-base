from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import numpy as np


class AspectMode(StrEnum):
    """画面缩放时的长宽比适配策略。"""

    KEEP = "keep"  # 等比缩放至不超过目标尺寸，不拉伸不补边
    STRETCH = "stretch"  # 直接拉伸填满目标尺寸
    LETTERBOX = "letterbox"  # 等比缩放并四周补黑边（最常用于检测模型）
    CENTER_CROP = "center_crop"  # 等比放大覆盖目标尺寸后居中裁剪


class StreamState(StrEnum):
    """RTSP 拉流状态机：IDLE -> CONNECTING -> RUNNING <-> RECONNECTING -> ERROR / STOPPED。"""

    IDLE = "IDLE"
    CONNECTING = "CONNECTING"
    RUNNING = "RUNNING"
    RECONNECTING = "RECONNECTING"
    ERROR = "ERROR"
    STOPPED = "STOPPED"


@dataclass(slots=True)
class FramePacket:
    """携带追踪与时间元数据的单帧解码画面封装对象。"""

    image: np.ndarray
    stream_id: str
    frame_id: int
    capture_ts: float
    src_fps: float = 0.0
    original_size: tuple[int, int] = (0, 0)  # 原始尺寸 (宽, 高)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def width(self) -> int:
        return int(self.image.shape[1])


@dataclass
class IngestMetrics:
    """单路 RTSP 拉流运行指标（用于监控面板、心跳摘要与异常诊断快照）。"""

    stream_id: str
    state: StreamState = StreamState.IDLE
    src_fps: float = 0.0  # 源流实际解码帧率
    out_fps: float = 0.0  # 节流后输出给下游的帧率
    total_decoded_frames: int = 0
    total_emitted_frames: int = 0
    dropped_frames: int = 0  # 单槽位覆盖导致的未消费丢帧数
    reconnect_count: int = 0
    last_frame_ts: float | None = None
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stream_id": self.stream_id,
            "state": self.state.value,
            "src_fps": round(self.src_fps, 2),
            "out_fps": round(self.out_fps, 2),
            "total_decoded_frames": self.total_decoded_frames,
            "total_emitted_frames": self.total_emitted_frames,
            "dropped_frames": self.dropped_frames,
            "reconnect_count": self.reconnect_count,
            "last_frame_ts": self.last_frame_ts,
            "last_error": self.last_error,
        }
