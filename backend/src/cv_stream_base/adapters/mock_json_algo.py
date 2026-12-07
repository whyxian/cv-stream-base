from __future__ import annotations

import math
from typing import Any

from cv_stream_base.core.i18n import t
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline import AlgoAlert, AlgoResult, Detection


class MockJsonAlgorithmAdapter:
    """
    示例适配器（模式 A：返回 JSON 检测结果）。
    模拟 YOLO 动作识别接口返回检测框列表与周期性业务告警。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = params or {}
        self._alert_every = max(1, int(cfg.get("alert_every_frames", 60)))

    def process(self, packet: FramePacket) -> AlgoResult:
        # 1) 根据帧号计算平滑椭圆轨迹检测框，便于肉眼验证叠加渲染、跳帧与端到端延迟
        h, w = packet.height, packet.width
        phase = (packet.frame_id % 120) / 120.0 * 2.0 * math.pi
        cx = int(w * (0.5 + 0.22 * math.cos(phase)))
        cy = int(h * (0.5 + 0.16 * math.sin(phase)))
        bw, bh = int(w * 0.16), int(h * 0.28)
        x1, y1 = max(8, cx - bw // 2), max(40, cy - bh // 2)
        x2, y2 = min(w - 8, x1 + bw), min(h - 8, y1 + bh)

        # 2) 按固定帧间隔周期性触发模拟告警：画面叠加标签跟随后端部署语言，告警日志携带结构化 message_key 供前端实时切语言
        is_alert = packet.frame_id % self._alert_every == 0
        det = Detection(
            bbox=(x1, y1, x2, y2),
            label=t("api.overlay.helmet_missing") if is_alert else t("api.overlay.normal_operation"),
            score=0.94 if is_alert else 0.91,
            is_alert=is_alert,
        )

        alerts: list[AlgoAlert] = []
        if is_alert:
            alerts.append(
                AlgoAlert(
                    message_key="log.biz.algo_helmet_missing",
                    message_params={"confidence": f"{det.score:.0%}"},
                    level="WARNING",
                    detail={"bbox": det.bbox, "score": det.score, "label": det.label},
                )
            )

        return AlgoResult(detections=[det], alerts=alerts)

    def close(self) -> None:
        return None
