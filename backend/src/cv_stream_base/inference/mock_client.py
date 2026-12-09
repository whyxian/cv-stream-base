from __future__ import annotations

import math
from typing import Any

import cv2

from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.inference.base import DisplaySpec

# 示例 JSON 检测客户端内聚多语言展示字典：打开本文件即可一目了然看到该算法的全部类别与状态翻译
MOCK_JSON_DISPLAY_MAP: dict[str, DisplaySpec] = {
    # 标准字段 1：目标类别（Detection.label）
    "person": DisplaySpec(
        labels={"zh-CN": "人员", "en-US": "Person"},
    ),
    # 标准字段 2：目标状态（Detection.state）
    "helmet_missing": DisplaySpec(
        labels={"zh-CN": "未戴安全帽", "en-US": "Helmet Missing"},
        color="#ff4136",
    ),
    "normal_operation": DisplaySpec(
        labels={"zh-CN": "规范作业", "en-US": "Normal Operation"},
        color="#3d8b68",
    ),
}


class MockJsonDetector:
    """
    示例推理客户端（JSON 检测框模式）：
    只负责模拟 YOLO 输出单帧检测框（不直接产出业务告警，交由下游 rules/ 后处理规则层判定）。
    每隔 `alert_every_frames` 帧会连续输出 `alert_burst_frames` 帧异常框，便于真实联调连续 N 帧防抖规则。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = params or {}
        self._alert_every = max(1, int(cfg.get("alert_every_frames", 60)))
        self._alert_burst = max(1, int(cfg.get("alert_burst_frames", 5)))

    def process(self, packet: FramePacket) -> AlgoResult:
        # 1) 根据帧号计算平滑椭圆轨迹检测框，便于肉眼验证叠加渲染、跳帧与端到端延迟
        h, w = packet.height, packet.width
        phase = (packet.frame_id % 120) / 120.0 * 2.0 * math.pi
        cx = int(w * (0.5 + 0.22 * math.cos(phase)))
        cy = int(h * (0.5 + 0.16 * math.sin(phase)))
        bw, bh = int(w * 0.16), int(h * 0.28)
        x1, y1 = max(8, cx - bw // 2), max(40, cy - bh // 2)
        x2, y2 = min(w - 8, x1 + bw), min(h - 8, y1 + bh)

        # 2) 按周期输出连续若干帧 is_alert=True 检测框（纯机器码，展示翻译由 Proxy 按 MOCK_JSON_DISPLAY_MAP 统一完成）
        offset = packet.frame_id % self._alert_every
        is_alert = packet.frame_id > 0 and offset < self._alert_burst
        state = "helmet_missing" if is_alert else "normal_operation"
        det = Detection(
            bbox=(x1, y1, x2, y2),
            label="person",
            state=state,
            score=0.94 if is_alert else 0.91,
            is_alert=is_alert,
        )

        return AlgoResult(
            detections=[det],
            extra={"has_alert": is_alert, "label": det.label, "state": state, "score": det.score},
        )

    def close(self) -> None:
        return None


class MockImageDetector:
    """
    示例推理客户端（返回标注图像模式）：
    模拟缺陷检测服务直接产出画好缺陷框的画面，并通过 `extra["has_defect"]` 将结构化信号传递给规则层。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = params or {}
        self._defect_interval = max(1, int(cfg.get("defect_interval_frames", 45)))

    def process(self, packet: FramePacket) -> AlgoResult:
        # 1) 拷贝原帧作为画布（避免原地污染上游共享帧），并绘制 ROI 质检区域框
        canvas = packet.image.copy()
        h, w = canvas.shape[:2]
        has_defect = packet.frame_id > 0 and (packet.frame_id % self._defect_interval == 0)

        roi = (int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8))
        roi_color = (40, 50, 235) if has_defect else (60, 200, 120)
        cv2.rectangle(canvas, (roi[0], roi[1]), (roi[2], roi[3]), roi_color, 2)

        # 2) 命中模拟缺陷周期时在画布上直接标注红框与文字，并透传结构化标记给规则层判断是否告警
        extra: dict[str, Any] = {"has_defect": has_defect, "has_alert": has_defect}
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
            extra["defect_box"] = [dx1, dy1, dx2, dy2]

        return AlgoResult(rendered_image=canvas, extra=extra)

    def close(self) -> None:
        return None
