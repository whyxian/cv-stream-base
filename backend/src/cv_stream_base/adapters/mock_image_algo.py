from __future__ import annotations

from typing import Any

import cv2

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline import AlgoAlert, AlgoResult


class MockImageAlgorithmAdapter:
    """
    示例适配器（模式 B：算法直接返回处理后的图像）。
    模拟表面缺陷检测服务，直接产出已画好缺陷框的画面与告警信息。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = params or {}
        self._defect_interval = max(1, int(cfg.get("defect_interval_frames", 45)))

    def process(self, packet: FramePacket) -> AlgoResult:
        # 1) 拷贝原帧作为画布（避免原地污染上游共享帧），并绘制 ROI 质检区域框
        canvas = packet.image.copy()
        h, w = canvas.shape[:2]
        has_defect = packet.frame_id % self._defect_interval == 0

        roi = (int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8))
        roi_color = (40, 50, 235) if has_defect else (60, 200, 120)
        cv2.rectangle(canvas, (roi[0], roi[1]), (roi[2], roi[3]), roi_color, 2)

        # 2) 命中模拟缺陷周期时在画布上直接标注红框与文字，并透传 rendered_image 给下游推流器
        alerts: list[AlgoAlert] = []
        if has_defect:
            dx1, dy1 = int(w * 0.42), int(h * 0.42)
            dx2, dy2 = int(w * 0.58), int(h * 0.58)
            cv2.rectangle(canvas, (dx1, dy1), (dx2, dy2), (30, 30, 240), 3)
            cv2.putText(
                canvas,
                "DEFECT DETECTED",
                (dx1, max(48, dy1 - 10)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (30, 30, 240),
                2,
                cv2.LINE_AA,
            )
            alerts.append(
                AlgoAlert(
                    message_key="log.biz.algo_surface_defect",
                    level="WARNING",
                    detail={"defect_box": [dx1, dy1, dx2, dy2]},
                )
            )

        return AlgoResult(rendered_image=canvas, alerts=alerts)

    def close(self) -> None:
        return None
