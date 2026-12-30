from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from typing import Any

import cv2
from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.ingest import FramePacket
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.inference.base import DisplaySpec, InferenceSpec

# =====================================================================
# 1. JSON 检测框 + ROI 电子围栏 + 连续帧防抖（A工位-主视角）
# =====================================================================

SAFETY_FENCE_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "person": DisplaySpec(labels={"zh-CN": "人员", "en-US": "Person"}),
    "helmet_missing": DisplaySpec(
        labels={"zh-CN": "未戴安全帽", "en-US": "Helmet Missing"},
        color="#ff4136",
    ),
    "fence_intrusion": DisplaySpec(
        labels={"zh-CN": "闯入警戒区", "en-US": "Fence Intrusion"},
        color="#ff851b",
    ),
    "normal_operation": DisplaySpec(
        labels={"zh-CN": "规范作业", "en-US": "Normal Operation"},
        color="#3d8b68",
    ),
}


class DemoSafetyFenceParams(BaseModel):
    """安全围栏与安全帽示例驱动参数。"""

    alert_every_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_safety_alert_title",
            "api.inference.demo_safety_alert_desc",
        ),
    )
    alert_burst_frames: int = Field(
        default=6,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_safety_burst_title",
            "api.inference.demo_safety_burst_desc",
        ),
    )


class DemoSafetyFenceDetector:
    """
    Demo 1（json 模式 + PolygonLayer 电子围栏 + 连续帧防抖）：
    周期性输出连续异常帧（未戴安全帽 / 闯入警戒区），并在 `extra["polygons"]` 下发归一化多边形。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoSafetyFenceParams.model_validate(params or {})
        self._alert_every = cfg.alert_every_frames
        self._alert_burst = cfg.alert_burst_frames

    def process(self, packet: FramePacket) -> AlgoResult:
        h, w = packet.height, packet.width
        phase = (packet.frame_id % 120) / 120.0 * 2.0 * math.pi
        # 横向幅度 0.36，使目标中心在归一化 0.14..0.86 间往返，真实穿过警戒区多边形
        cx = int(w * (0.5 + 0.36 * math.cos(phase)))
        cy = int(h * (0.52 + 0.14 * math.sin(phase)))
        bw, bh = int(w * 0.16), int(h * 0.28)
        x1, y1 = max(8, cx - bw // 2), max(40, cy - bh // 2)
        x2, y2 = min(w - 8, x1 + bw), min(h - 8, y1 + bh)

        offset = packet.frame_id % self._alert_every
        cycle = packet.frame_id // self._alert_every
        is_alert = packet.frame_id > 0 and offset < self._alert_burst
        state = ("helmet_missing" if cycle % 2 == 0 else "fence_intrusion") if is_alert else "normal_operation"

        det = Detection(
            bbox=(x1, y1, x2, y2),
            label="person",
            state=state,
            score=0.94 if is_alert else 0.91,
            is_alert=is_alert,
        )
        # 归一化作业警戒区多边形，供内置 PolygonLayer 自动渲染并在异常时红/绿切色
        fence_poly: dict[str, Any] = {
            "points": [[0.22, 0.28], [0.78, 0.28], [0.84, 0.86], [0.16, 0.86]],
            "label": "作业警戒区" if not is_alert else "警戒区异常",
            "alert": is_alert,
            "fill_alpha": 0.16 if not is_alert else 0.24,
            "thickness": 2,
        }
        return AlgoResult(
            detections=[det],
            extra={
                "has_alert": is_alert,
                "label": det.label,
                "state": state,
                "score": det.score,
                "frame_size": [w, h],
                "polygons": [fence_poly],
                "demo_badge": "DEMO · JSON + ROI",
            },
        )

    def close(self) -> None:
        return None


# =====================================================================
# 2. 标注图直出（image 模式）+ 缺陷冷却告警（A工位-侧视角）
# =====================================================================


class DemoSurfaceDefectParams(BaseModel):
    """表面缺陷标注图直出示例驱动参数。"""

    defect_interval_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_defect_interval_title",
            "api.inference.demo_defect_interval_desc",
        ),
    )


class DemoSurfaceDefectDetector:
    """
    Demo 2（image 标注图直出模式）：
    直接拷贝原帧并在画布上绘制 ROI 质检区域与模拟缺陷红框，通过 `extra["has_defect"]` 传递给规则层。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoSurfaceDefectParams.model_validate(params or {})
        self._defect_interval = cfg.defect_interval_frames

    def process(self, packet: FramePacket) -> AlgoResult:
        canvas = packet.image.copy()
        h, w = canvas.shape[:2]
        # 与 cam_01 相同步的缺陷窗口，便于演示同工位双机位协同告警
        offset = packet.frame_id % self._defect_interval
        has_defect = packet.frame_id > 0 and offset < 5

        roi = (int(w * 0.18), int(h * 0.2), int(w * 0.82), int(h * 0.82))
        roi_color = (40, 50, 235) if has_defect else (60, 200, 120)
        cv2.rectangle(canvas, (roi[0], roi[1]), (roi[2], roi[3]), roi_color, 2)

        extra: dict[str, Any] = {
            "has_defect": has_defect,
            "has_alert": has_defect,
            "demo_badge": "DEMO · IMAGE",
        }
        if has_defect:
            dx1, dy1 = int(w * 0.40), int(h * 0.40)
            dx2, dy2 = int(w * 0.60), int(h * 0.60)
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


# =====================================================================
# 3. 真实检测信号驱动线性 SOP 状态机（B工位-SOP装配）
# =====================================================================

SOP_ACTION_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "operator": DisplaySpec(labels={"zh-CN": "操作员", "en-US": "Operator"}),
    "step_a": DisplaySpec(labels={"zh-CN": "步骤A·上料", "en-US": "Step A · Load"}, color="#3d8b68"),
    "step_b": DisplaySpec(labels={"zh-CN": "步骤B·定位", "en-US": "Step B · Align"}, color="#2b95d6"),
    "step_c": DisplaySpec(labels={"zh-CN": "步骤C·锁紧", "en-US": "Step C · Tighten"}, color="#2b95d6"),
    "step_d": DisplaySpec(labels={"zh-CN": "步骤D·复核", "en-US": "Step D · Verify"}, color="#d9822b"),
    "step_e": DisplaySpec(labels={"zh-CN": "步骤E·下料", "en-US": "Step E · Unload"}, color="#3d8b68"),
    "stall": DisplaySpec(labels={"zh-CN": "操作停滞", "en-US": "Operation Stall"}, color="#ff4136"),
}

_SOP_STEPS: tuple[str, ...] = ("step_a", "step_b", "step_c", "step_d", "step_e")


class DemoSopActionParams(BaseModel):
    """线性 SOP 动作信号示例驱动参数。"""

    frames_per_step: int = Field(
        default=24,
        ge=1,
        le=600,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_sop_frames_title",
            "api.inference.demo_sop_frames_desc",
        ),
    )
    stall_every_cycles: int = Field(
        default=3,
        ge=0,
        le=50,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_sop_stall_title",
            "api.inference.demo_sop_stall_desc",
        ),
    )


class DemoSopActionDetector:
    """
    Demo 3（真实检测信号驱动 ActionSequenceRule 线性 FSM）：
    按 `frames_per_step` 帧循环输出 step_a → step_e 信号，无需规则层开启虚假定时器；
    按 `stream_id` 隔离状态并加锁，避免多路共享同一推理服务实例时串台。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoSopActionParams.model_validate(params or {})
        self._frames_per_step = cfg.frames_per_step
        self._stall_every_cycles = cfg.stall_every_cycles
        self._stall_frames = cfg.frames_per_step * 5
        self._lock = threading.Lock()
        self._states: dict[str, dict[str, Any]] = {}

    def process(self, packet: FramePacket) -> AlgoResult:
        with self._lock:
            st = self._states.setdefault(
                packet.stream_id,
                {"step_idx": 0, "frame_in_step": 0, "cycle": 1, "stalled": False},
            )
            is_stall_cycle = self._stall_every_cycles > 0 and (st["cycle"] % self._stall_every_cycles == 0)
            if is_stall_cycle and st["step_idx"] == 2 and st["frame_in_step"] >= self._frames_per_step:
                st["stalled"] = True
                if st["frame_in_step"] >= self._stall_frames:
                    st["stalled"] = False
                    st["frame_in_step"] = 0
                    st["step_idx"] = 3
            elif st["frame_in_step"] >= self._frames_per_step:
                st["frame_in_step"] = 0
                st["step_idx"] += 1
                if st["step_idx"] >= len(_SOP_STEPS):
                    st["step_idx"] = 0
                    st["cycle"] += 1

            step_idx = int(st["step_idx"])
            stalled = bool(st["stalled"])
            step_label = _SOP_STEPS[step_idx]
            state = "stall" if stalled else step_label
            st["frame_in_step"] += 1

        h, w = packet.height, packet.width
        x1, y1 = int(w * (0.28 + 0.06 * step_idx)), int(h * 0.30)
        x2, y2 = min(w - 16, x1 + int(w * 0.22)), int(h * 0.72)
        det = Detection(
            bbox=(x1, y1, x2, y2),
            label="operator",
            state=state,
            score=0.92 if not stalled else 0.88,
            is_alert=stalled,
        )
        return AlgoResult(
            detections=[det],
            extra={
                "has_alert": stalled,
                "sop_step": step_label,
                "demo_badge": "DEMO · SOP FSM",
            },
        )

    def close(self) -> None:
        return None


# =====================================================================
# 4. 质检分流与返工 DAG 状态机示例（C工位-质检分流）
# =====================================================================

QC_INSPECT_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "workpiece": DisplaySpec(labels={"zh-CN": "工件", "en-US": "Workpiece"}),
    "qc_pass": DisplaySpec(labels={"zh-CN": "合格放行", "en-US": "QC Pass"}, color="#3d8b68"),
    "qc_rework": DisplaySpec(labels={"zh-CN": "待返工", "en-US": "Rework Needed"}, color="#d9822b"),
    "qc_reject": DisplaySpec(labels={"zh-CN": "不良剔除", "en-US": "Rejected"}, color="#ff4136"),
}


class DemoQcInspectParams(BaseModel):
    """质检分流示例驱动参数。"""

    cycle_frames: int = Field(
        default=48,
        ge=6,
        le=600,
        json_schema_extra=i18n_field_extra(
            "api.inference.demo_qc_cycle_title",
            "api.inference.demo_qc_cycle_desc",
        ),
    )


class DemoQcInspectDetector:
    """
    Demo 4（配合 QcBranchFlowRule 分支/回退 DAG 状态机）：
    循环输出工件检测框与合格/返工/不良状态，配合前端实时 DAG 流程图展示质检分流。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoQcInspectParams.model_validate(params or {})
        self._cycle_frames = cfg.cycle_frames

    def process(self, packet: FramePacket) -> AlgoResult:
        h, w = packet.height, packet.width
        bucket = (packet.frame_id // self._cycle_frames) % 3
        if bucket == 0:
            state, is_alert = "qc_pass", False
        elif bucket == 1:
            state, is_alert = "qc_rework", False
        else:
            state, is_alert = "qc_reject", True

        x1, y1 = int(w * 0.34), int(h * 0.28)
        x2, y2 = int(w * 0.66), int(h * 0.72)
        det = Detection(
            bbox=(x1, y1, x2, y2),
            label="workpiece",
            state=state,
            score=0.95 if not is_alert else 0.90,
            is_alert=is_alert,
        )
        return AlgoResult(
            detections=[det],
            extra={
                "has_alert": is_alert,
                "qc_state": state,
                "demo_badge": "DEMO · QC DAG",
            },
        )

    def close(self) -> None:
        return None


class DemoMultiFrameVerifyParams(BaseModel):
    """二阶段多帧/多视角复核参考客户端参数（演示 BatchInferenceClient 契约）。"""

    min_batch_size: int = Field(default=2, ge=1, le=16)
    confirm_score: float = Field(default=0.92, ge=0.1, le=1.0)


class DemoMultiFrameVerifyDetector:
    """
    演示二阶段复核算法客户端（同时支持单帧 `process()` 与多帧/多视角 `process_batch()`）：
    真实项目中可替换为 VideoMAE / Qwen-VL / OCR 等重型二阶段模型。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoMultiFrameVerifyParams.model_validate(params or {})
        self._min_batch_size = cfg.min_batch_size
        self._confirm_score = cfg.confirm_score

    def process(self, packet: FramePacket) -> AlgoResult:
        return self.process_batch([packet])

    def process_batch(self, packets: Sequence[FramePacket]) -> AlgoResult:
        if not packets:
            raise ValueError("packets must not be empty")
        stream_ids = list(dict.fromkeys(p.stream_id for p in packets))
        verified = len(packets) >= self._min_batch_size
        return AlgoResult(
            detections=[
                Detection(
                    label="verified_anomaly" if verified else "unconfirmed",
                    score=self._confirm_score if verified else 0.35,
                    bbox=(10, 10, 120, 120),
                )
            ],
            extra={
                "verified": verified,
                "batch_size": len(packets),
                "stream_ids": stream_ids,
                "frame_ids": [p.frame_id for p in packets],
            },
        )

    def close(self) -> None:
        return None


DEMO_INFERENCE_SPECS: dict[str, InferenceSpec] = {
    "demo_safety_fence": InferenceSpec(
        name="demo_safety_fence",
        label_key="api.inference.demo_safety_label",
        description_key="api.inference.demo_safety_desc",
        params_model=DemoSafetyFenceParams,
        factory=lambda params: DemoSafetyFenceDetector(params),
        output_mode="json",
        display_map=SAFETY_FENCE_DISPLAY_MAP,
    ),
    "demo_surface_defect": InferenceSpec(
        name="demo_surface_defect",
        label_key="api.inference.demo_defect_label",
        description_key="api.inference.demo_defect_desc",
        params_model=DemoSurfaceDefectParams,
        factory=lambda params: DemoSurfaceDefectDetector(params),
        output_mode="image",
    ),
    "demo_sop_action": InferenceSpec(
        name="demo_sop_action",
        label_key="api.inference.demo_sop_label",
        description_key="api.inference.demo_sop_desc",
        params_model=DemoSopActionParams,
        factory=lambda params: DemoSopActionDetector(params),
        output_mode="json",
        display_map=SOP_ACTION_DISPLAY_MAP,
    ),
    "demo_qc_inspect": InferenceSpec(
        name="demo_qc_inspect",
        label_key="api.inference.demo_qc_label",
        description_key="api.inference.demo_qc_desc",
        params_model=DemoQcInspectParams,
        factory=lambda params: DemoQcInspectDetector(params),
        output_mode="json",
        display_map=QC_INSPECT_DISPLAY_MAP,
    ),
    "demo_multiframe_verify": InferenceSpec(
        name="demo_multiframe_verify",
        label_key="api.inference.demo_multiframe_verify_label",
        description_key="api.inference.demo_multiframe_verify_desc",
        params_model=DemoMultiFrameVerifyParams,
        factory=lambda params: DemoMultiFrameVerifyDetector(params),
        output_mode="json",
    ),
}
