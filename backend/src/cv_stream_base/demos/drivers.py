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
# 1. 高压区劳保与电子围栏监测（JSON + ROI + 连续帧防抖 / 越线轨迹 / VLM 初筛）
# =====================================================================

PACK_PPE_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "person": DisplaySpec(labels={"zh-CN": "作业员", "en-US": "Operator"}),
    "helmet_missing": DisplaySpec(
        labels={"zh-CN": "未戴绝缘帽", "en-US": "Insulated Helmet Missing"},
        color="#ff4136",
    ),
    "hv_zone_intrusion": DisplaySpec(
        labels={"zh-CN": "闯入高压禁区", "en-US": "HV Zone Intrusion"},
        color="#ff4136",
    ),
    "normal_operation": DisplaySpec(
        labels={"zh-CN": "规范作业", "en-US": "Compliant"},
        color="#2ecc40",
    ),
}


class PackPpeGuardParams(BaseModel):
    """新能源电池包高压区劳保与围栏监测参数。"""

    alert_every_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra=i18n_field_extra("api.inference.mock_json_alert_title", "api.inference.mock_json_alert_desc"),
    )
    alert_burst_frames: int = Field(
        default=6,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra("api.inference.mock_json_burst_title", "api.inference.mock_json_burst_desc"),
    )


class PackPpeGuardDetector:
    """
    动力电池包产线高压区安全监测驱动（JSON 检测框模式）：
    周期性输出规范作业/违规检测框、归一化警戒区多边形与平滑移动轨迹，
    可同时服务于单帧连续防抖、多帧越线轨迹（`pack_zone_crossing`）及二阶段 VLM 异步复核初筛。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self._cfg = PackPpeGuardParams.model_validate(params or {})

    def process(self, packet: FramePacket) -> AlgoResult:
        h, w = packet.image.shape[:2]
        fid = packet.frame_id
        phase = fid % self._cfg.alert_every_frames
        is_alert = phase < self._cfg.alert_burst_frames

        # 归一化高压警戒区多边形
        zone_poly = [(0.16, 0.22), (0.84, 0.22), (0.84, 0.86), (0.16, 0.86)]
        # 周期性模拟目标从区外滑入区内的轨迹
        t_ratio = min(1.0, phase / max(1, self._cfg.alert_burst_frames + 8)) if is_alert else 0.0
        cx_ratio = 0.08 + 0.36 * t_ratio if is_alert else 0.35 + 0.14 * math.sin(fid / 12.0)
        cy_ratio = 0.56 + 0.04 * math.cos(fid / 9.0)

        box_w = max(48, int(w * 0.16))
        box_h = max(72, int(h * 0.36))
        x1 = max(4, min(w - box_w - 4, int(w * cx_ratio - box_w / 2)))
        y1 = max(4, min(h - box_h - 4, int(h * cy_ratio - box_h / 2)))
        x2, y2 = x1 + box_w, y1 + box_h

        state = (
            "hv_zone_intrusion"
            if (is_alert and phase % 2 == 1)
            else ("helmet_missing" if is_alert else "normal_operation")
        )
        score = 0.94 if is_alert else 0.89
        return AlgoResult(
            detections=[Detection(label="person", state=state, score=score, bbox=(x1, y1, x2, y2))],
            extra={
                "has_alert": is_alert,
                "roi_polygons": [
                    {
                        "label": "HV-ZONE",
                        "points": zone_poly,
                        "color": "#ff4136" if is_alert else "#3d8b68",
                    }
                ],
                "demo_badge": "PACK · HV GUARD",
            },
        )

    def close(self) -> None:
        return None


# =====================================================================
# 2. 电芯激光焊缝缺陷检测（标注图直出 image 模式）
# =====================================================================


class CellLaserWeldParams(BaseModel):
    """电芯激光焊缝视觉检测参数（image 模式）。"""

    defect_interval_frames: int = Field(
        default=60,
        ge=1,
        le=3600,
        json_schema_extra=i18n_field_extra(
            "api.inference.mock_image_defect_title", "api.inference.mock_image_defect_desc"
        ),
    )


class CellLaserWeldDetector:
    """
    模拟直接返回已渲染标注图（`image` 输出模式）的焊缝检测服务：
    每周期触发一次焊缝虚焊/气孔缺陷高亮框并写入 `extra["has_defect"]`。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self._cfg = CellLaserWeldParams.model_validate(params or {})

    def process(self, packet: FramePacket) -> AlgoResult:
        canvas = packet.image.copy()
        h, w = canvas.shape[:2]
        phase = packet.frame_id % self._cfg.defect_interval_frames
        has_defect = phase < 8

        # 绘制焊缝检测基准框
        rx1, ry1 = int(w * 0.14), int(h * 0.24)
        rx2, ry2 = int(w * 0.86), int(h * 0.78)
        base_color = (54, 65, 255) if has_defect else (104, 139, 61)
        cv2.rectangle(canvas, (rx1, ry1), (rx2, ry2), base_color, 2)
        cv2.putText(
            canvas,
            "LASER WELD: DEFECT" if has_defect else "LASER WELD: PASS",
            (rx1, max(24, ry1 - 10)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            base_color,
            2,
            cv2.LINE_AA,
        )

        defect_box: tuple[int, int, int, int] | None = None
        if has_defect:
            dx1, dy1 = int(w * 0.42), int(h * 0.40)
            dx2, dy2 = int(w * 0.62), int(h * 0.62)
            defect_box = (dx1, dy1, dx2, dy2)
            cv2.rectangle(canvas, (dx1, dy1), (dx2, dy2), (54, 65, 255), 3)
            cv2.putText(
                canvas,
                "POROSITY 0.96",
                (dx1, max(20, dy1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (54, 65, 255),
                2,
                cv2.LINE_AA,
            )

        return AlgoResult(
            rendered_image=canvas,
            extra={
                "has_defect": has_defect,
                "has_alert": has_defect,
                "defect_box": defect_box,
                "demo_badge": "WELD · IMG MODE",
            },
        )

    def close(self) -> None:
        return None


# =====================================================================
# 3. 模组紧固 SOP 5 步动作流（线程安全按 stream_id 隔离，驱动线性 FSM）
# =====================================================================

MODULE_SOP_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "step_a": DisplaySpec(labels={"zh-CN": "上料定位", "en-US": "Seat Module"}, color="#3d8b68"),
    "step_b": DisplaySpec(labels={"zh-CN": "端板预压", "en-US": "End-Plate Clamp"}, color="#3d8b68"),
    "step_c": DisplaySpec(labels={"zh-CN": "螺栓初拧", "en-US": "Pre-Torque"}, color="#3d8b68"),
    "step_d": DisplaySpec(labels={"zh-CN": "终拧复核", "en-US": "Final Torque"}, color="#3d8b68"),
    "step_e": DisplaySpec(labels={"zh-CN": "下线扫码", "en-US": "Scan & Release"}, color="#3d8b68"),
}

_SOP_STEPS = ("step_a", "step_b", "step_c", "step_d", "step_e")


class ModuleAssemblySopParams(BaseModel):
    """模组紧固 SOP 动作流驱动参数。"""

    frames_per_step: int = Field(default=24, ge=4, le=300)
    stall_every_cycles: int = Field(default=3, ge=0, le=50)


class ModuleAssemblySopDetector:
    """按 stream_id 线程安全维护独立周期状态，周期输出 step_a ~ step_e 动作标签。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self._cfg = ModuleAssemblySopParams.model_validate(params or {})
        self._lock = threading.Lock()
        self._states: dict[str, tuple[int, int]] = {}  # stream_id -> (tick, cycle)

    def process(self, packet: FramePacket) -> AlgoResult:
        with self._lock:
            tick, cycle = self._states.get(packet.stream_id, (0, 0))
            step_idx = min(len(_SOP_STEPS) - 1, tick // self._cfg.frames_per_step)
            is_stall = (
                self._cfg.stall_every_cycles > 0
                and (cycle + 1) % self._cfg.stall_every_cycles == 0
                and step_idx == 2
                and (tick % self._cfg.frames_per_step) >= self._cfg.frames_per_step // 2
            )
            step_label = _SOP_STEPS[step_idx]
            next_tick = tick if is_stall else tick + 1
            if next_tick >= len(_SOP_STEPS) * self._cfg.frames_per_step:
                next_tick = 0
                cycle += 1
            self._states[packet.stream_id] = (next_tick, cycle)

        h, w = packet.image.shape[:2]
        return AlgoResult(
            detections=[
                Detection(
                    label=step_label,
                    score=0.93,
                    bbox=(int(w * 0.24), int(h * 0.22), int(w * 0.76), int(h * 0.78)),
                )
            ],
            extra={"sop_step": step_label, "has_alert": is_stall, "demo_badge": "MOD · SOP FSM"},
        )

    def close(self) -> None:
        return None


# =====================================================================
# 4. EOL 终检分流视觉检测（驱动分支 DAG 状态机）
# =====================================================================

EOL_GATE_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "eol_pass": DisplaySpec(labels={"zh-CN": "EOL 合格", "en-US": "EOL Pass"}, color="#2ecc40"),
    "eol_rework": DisplaySpec(labels={"zh-CN": "待返工复检", "en-US": "Rework"}, color="#d4a017"),
    "eol_reject": DisplaySpec(labels={"zh-CN": "不良剔除", "en-US": "Reject"}, color="#ff4136"),
}


class EolVisionGateParams(BaseModel):
    """EOL 终检分流视觉驱动参数。"""

    cycle_frames: int = Field(default=48, ge=8, le=600)


class EolVisionGateDetector:
    """按 stream_id 隔离周期状态，输出合格/返工/剔除视觉信号供 EOL 分支 DAG 状态机消费。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self._cfg = EolVisionGateParams.model_validate(params or {})
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def process(self, packet: FramePacket) -> AlgoResult:
        with self._lock:
            n = self._counts.get(packet.stream_id, 0)
            self._counts[packet.stream_id] = n + 1

        bucket = (n // self._cfg.cycle_frames) % 3
        label = ("eol_pass", "eol_rework", "eol_reject")[bucket]
        h, w = packet.image.shape[:2]
        return AlgoResult(
            detections=[
                Detection(
                    label=label,
                    score=0.95 if label == "eol_reject" else 0.91,
                    bbox=(int(w * 0.22), int(h * 0.20), int(w * 0.78), int(h * 0.80)),
                )
            ],
            extra={"qc_status": label, "has_alert": label == "eol_reject", "demo_badge": "EOL · QC DAG"},
        )

    def close(self) -> None:
        return None


# =====================================================================
# 5. 二阶段多模态复核模型（2.0 BatchInferenceClient，支持多帧 & 多视角）
# =====================================================================

VLM_VERIFY_DISPLAY_MAP: dict[str, DisplaySpec] = {
    "vlm_confirmed": DisplaySpec(labels={"zh-CN": "VLM 复核确认异常", "en-US": "VLM Confirmed"}, color="#ff4136"),
    "vlm_cleared": DisplaySpec(labels={"zh-CN": "VLM 复核放行", "en-US": "VLM Cleared"}, color="#2ecc40"),
}


class VlmAnomalyVerifyParams(BaseModel):
    """二阶段多帧/多视角复核模型参数（演示 BatchInferenceClient 契约）。"""

    min_batch_size: int = Field(default=2, ge=1, le=16)
    confirm_score: float = Field(default=0.94, ge=0.1, le=1.0)


class VlmAnomalyVerifyDetector:
    """
    二阶段 VLM/多模态复核客户端（同时实现 `process()` 与 `process_batch()`）：
    生产环境下可直接替换为 Qwen-VL / VideoMAE / 细粒度分类 / OCR 等重型复核节点。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = VlmAnomalyVerifyParams.model_validate(params or {})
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
                    label="vlm_confirmed" if verified else "vlm_cleared",
                    score=self._confirm_score if verified else 0.32,
                    bbox=(16, 16, 180, 140),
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
    "pack_ppe_guard": InferenceSpec(
        name="pack_ppe_guard",
        label_key="api.inference.pack_ppe_label",
        description_key="api.inference.pack_ppe_desc",
        params_model=PackPpeGuardParams,
        factory=lambda params: PackPpeGuardDetector(params),
        output_mode="json",
        display_map=PACK_PPE_DISPLAY_MAP,
    ),
    "cell_laser_weld": InferenceSpec(
        name="cell_laser_weld",
        label_key="api.inference.cell_weld_label",
        description_key="api.inference.cell_weld_desc",
        params_model=CellLaserWeldParams,
        factory=lambda params: CellLaserWeldDetector(params),
        output_mode="image",
    ),
    "module_assembly_sop": InferenceSpec(
        name="module_assembly_sop",
        label_key="api.inference.module_sop_label",
        description_key="api.inference.module_sop_desc",
        params_model=ModuleAssemblySopParams,
        factory=lambda params: ModuleAssemblySopDetector(params),
        output_mode="json",
        display_map=MODULE_SOP_DISPLAY_MAP,
    ),
    "eol_vision_gate": InferenceSpec(
        name="eol_vision_gate",
        label_key="api.inference.eol_gate_label",
        description_key="api.inference.eol_gate_desc",
        params_model=EolVisionGateParams,
        factory=lambda params: EolVisionGateDetector(params),
        output_mode="json",
        display_map=EOL_GATE_DISPLAY_MAP,
    ),
    "vlm_anomaly_verify": InferenceSpec(
        name="vlm_anomaly_verify",
        label_key="api.inference.vlm_verify_label",
        description_key="api.inference.vlm_verify_desc",
        params_model=VlmAnomalyVerifyParams,
        factory=lambda params: VlmAnomalyVerifyDetector(params),
        output_mode="json",
        display_map=VLM_VERIFY_DISPLAY_MAP,
    ),
}
