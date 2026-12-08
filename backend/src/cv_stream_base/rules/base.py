from __future__ import annotations

from typing import Protocol

from cv_stream_base.core.pipeline.models import AlgoAlert
from cv_stream_base.rules.models import FrameInferenceSnapshot


class StreamRule(Protocol):
    """单路视频流后处理规则协议（有状态，可维护前后 N 帧滑窗、越线追踪、停留计时等）。"""

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]: ...

    def reset(self) -> None: ...


class MultiStreamRule(Protocol):
    """跨摄像头联合判定规则协议（接收所有参与流的最新推理快照，做时间对齐与多视角联合判断）。"""

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]: ...

    def reset(self) -> None: ...
