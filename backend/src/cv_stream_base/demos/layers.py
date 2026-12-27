from __future__ import annotations

import cv2
import numpy as np

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult


class DemoWatermarkLayer:
    """
    无状态自定义叠加层参考（遵循 OverlayLayer 协议）：
    仅在 `result.extra["demo_badge"]` 存在时于画面右下角绘制简洁角标，
    演示如何通过 `create_app(extra_overlay_layers=[...])` 无侵入扩展渲染管线。
    """

    def draw(
        self,
        canvas: np.ndarray,
        packet: FramePacket,
        result: AlgoResult,
        *,
        stream_name: str = "",
    ) -> None:
        raw = result.extra.get("demo_badge")
        if not isinstance(raw, str):
            return
        text = raw.strip()
        if not text:
            return
        h, w = canvas.shape[:2]
        if h < 48 or w < 160:
            return

        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.52
        thickness = 1
        (tw, th), baseline = cv2.getTextSize(text, font, scale, thickness)
        pad_x, pad_y = 10, 6
        x2, y2 = w - 12, h - 12
        x1, y1 = max(0, x2 - tw - pad_x * 2), max(0, y2 - th - baseline - pad_y * 2)

        roi = canvas[y1:y2, x1:x2]
        if roi.size > 0:
            overlay = roi.copy()
            cv2.rectangle(overlay, (0, 0), (roi.shape[1] - 1, roi.shape[0] - 1), (18, 22, 28), -1)
            cv2.addWeighted(overlay, 0.72, roi, 0.28, 0, roi)
            cv2.rectangle(canvas, (x1, y1), (x2, y2), (90, 175, 130), 1)
            cv2.putText(
                canvas,
                text,
                (x1 + pad_x, y2 - pad_y - baseline + 1),
                font,
                scale,
                (230, 240, 236),
                thickness,
                cv2.LINE_AA,
            )
