from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

import cv2
import numpy as np
from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.ingest.models import FramePacket
from cv_stream_base.core.pipeline.models import AlgoAlert, AlgoResult, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleContext, RuleSpec
from cv_stream_base.rules.state_machine import (
    RuleStateSnapshot,
    StateMachineSpec,
    StateNodeSpec,
    StateTransitionSpec,
)

# =====================================================================
# 1. 多工位四摄像头全串联联合状态机（cam_01 -> cam_02 -> cam_03 -> cam_04）
# =====================================================================

DEMO_LINE_RELAY_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec("S1", "api.fsm.relay_s1", "start"),
        StateNodeSpec("S2", "api.fsm.relay_s2", "normal"),
        StateNodeSpec("S3", "api.fsm.relay_s3", "normal"),
        StateNodeSpec("S4", "api.fsm.relay_s4", "normal"),
        StateNodeSpec("DONE", "api.fsm.relay_done", "end"),
        StateNodeSpec("F1", "api.fsm.relay_fault", "error"),
    ),
    transitions=(
        StateTransitionSpec("S1", "S2", "api.fsm.relay_edge_s1_s2", "forward"),
        StateTransitionSpec("S2", "S3", "api.fsm.relay_edge_s2_s3", "forward"),
        StateTransitionSpec("S3", "S4", "api.fsm.relay_edge_s3_s4", "forward"),
        StateTransitionSpec("S4", "DONE", "api.fsm.relay_edge_pass", "branch"),
        StateTransitionSpec("S4", "F1", "api.fsm.relay_edge_reject", "branch"),
        StateTransitionSpec("F1", "S1", "api.fsm.relay_edge_reset", "rollback"),
    ),
)


class DemoLineRelayParams(BaseModel):
    """四摄像头全串联接力联合状态机 Demo 参数（支持 json + image 混合流）。"""

    min_stage_sec: float = Field(
        default=1.5,
        ge=0.0,
        le=60.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_line_relay_min_sec_title",
            "api.rule.demo_line_relay_min_sec_desc",
        ),
    )
    stage_timeout_sec: float = Field(
        default=20.0,
        ge=1.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_line_relay_timeout_title",
            "api.rule.demo_line_relay_timeout_desc",
        ),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra(
            "api.rule.voice_enabled_title",
            "api.rule.voice_enabled_desc",
        ),
    )


def _cam_safety_ok(snap: FrameInferenceSnapshot | None) -> bool:
    if snap is None or snap.result.extra.get("has_alert"):
        return False
    return bool(snap.result.detections)


def _cam_surface_ok(snap: FrameInferenceSnapshot | None) -> bool:
    if snap is None:
        return False
    return not bool(snap.result.extra.get("has_defect", False))


def _cam_sop_ok(snap: FrameInferenceSnapshot | None) -> bool:
    if snap is None:
        return False
    step = str(snap.result.extra.get("sop_step") or "")
    if step in {"step_c", "step_d", "step_e"}:
        return True
    return any(d.state in {"step_c", "step_d", "step_e"} for d in snap.result.detections)


def _cam_qc_state(snap: FrameInferenceSnapshot | None) -> str | None:
    if snap is None:
        return None
    qc = str(snap.result.extra.get("qc_state") or "")
    if qc in {"qc_pass", "qc_reject"}:
        return qc
    for d in snap.result.detections:
        if d.state in {"qc_pass", "qc_reject"}:
            return d.state
    return None


def _build_voice(enabled: bool, key: str, params: dict[str, Any], dedup: str, cooldown: float) -> VoicePayload | None:
    if not enabled:
        return None
    return VoicePayload(
        text_key=key,
        text_params=params,
        priority="high",
        dedup_key=dedup,
        cooldown_sec=max(5.0, cooldown),
    )


class _BaseMultiFsmRule:
    """多摄像头联合状态机共享基类：统一管理节点迁移、驻留计时与快照发射。"""

    _rule_name: str
    _rule_label_key: str
    _start_state: str
    _terminal_states: frozenset[str]

    def __init__(self, min_stage_sec: float, stage_timeout_sec: float, voice_enabled: bool) -> None:
        self._min_stage_sec = min_stage_sec
        self._stage_timeout_sec = stage_timeout_sec
        self._voice_enabled = voice_enabled
        self._state = self._start_state
        self._visited: list[str] = [self._start_state]
        self._status: Literal["idle", "active", "completed", "fault"] = "active"
        self._cycle_count = 0
        self._entered_mono: float | None = None
        self._entered_wall: float | None = None
        self._last_snapshot: RuleStateSnapshot | None = None

    def _ensure_entered(self, mono_ts: float, wall_ts: float) -> float:
        if self._entered_mono is None:
            self._entered_mono = mono_ts
            self._entered_wall = wall_ts
        return max(0.0, mono_ts - self._entered_mono)

    def _transition(
        self,
        target: str,
        mono_ts: float,
        wall_ts: float,
        status: Literal["active", "completed", "fault"],
    ) -> None:
        self._state = target
        if target not in self._visited:
            self._visited.append(target)
        self._status = status
        self._entered_mono = mono_ts
        self._entered_wall = wall_ts

    def _reset_cycle(self, mono_ts: float, wall_ts: float) -> None:
        self._state = self._start_state
        self._visited = [self._start_state]
        self._status = "active"
        self._entered_mono = mono_ts
        self._entered_wall = wall_ts

    def _emit_snapshot(self, stream_ids: list[str], wall_ts: float) -> None:
        self._last_snapshot = RuleStateSnapshot(
            scope="multi",
            owner_id="",  # 由 RuleCoordinator 按实际 rule_id 自动回填
            rule_name=self._rule_name,
            rule_label_key=self._rule_label_key,
            stream_ids=list(stream_ids),
            current_state=self._state,
            visited_states=list(self._visited),
            status=self._status,
            entered_at=self._entered_wall if self._entered_wall is not None else wall_ts,
            updated_at=wall_ts,
            cycle_count=self._cycle_count,
        )

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._last_snapshot

    def reset(self) -> None:
        self._state = self._start_state
        self._visited = [self._start_state]
        self._status = "active"
        self._cycle_count = 0
        self._entered_mono = None
        self._entered_wall = None
        self._last_snapshot = None


class DemoLineRelayFsmRule(_BaseMultiFsmRule):
    """
    四摄像头跨工位全串联联合状态机（json + image 混合）：
    - S1（A主·安全准入）：cam_01（json）正常作业无告警；
    - S2（A侧·表面复核）：cam_02（image）无表面缺陷标记；
    - S3（B工位·SOP装配）：cam_03（json）推进至步骤 C/D/E；
    - S4（C工位·终检放行）：cam_04（json）检出 qc_pass -> DONE（compliant）或 qc_reject -> F1（non_compliant）。
    """

    _rule_name = "demo_line_relay_fsm"
    _rule_label_key = "api.rule.demo_line_relay_label"
    _start_state = "S1"
    _terminal_states = frozenset({"DONE", "F1"})

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoLineRelayParams.model_validate(params or {})
        super().__init__(cfg.min_stage_sec, cfg.stage_timeout_sec, cfg.voice_enabled)

    def _fault(self, stage: str, elapsed: float, *, reason: str = "timeout") -> list[AlgoAlert]:
        voice = _build_voice(
            self._voice_enabled,
            "log.voice.demo_line_relay_fault",
            {"stage": stage},
            f"demo_line_relay:{stage}:{reason}",
            self._min_stage_sec,
        )
        return [
            AlgoAlert(
                message_key="log.biz.demo_line_relay_fault",
                message_params={"stage": stage, "seconds": f"{elapsed:.1f}"},
                level="WARNING",
                detail={
                    "rule": self._rule_name,
                    "state": "F1",
                    "stage": stage,
                    "reason": reason,
                    "elapsed_sec": round(elapsed, 2),
                },
                voice=voice,
                outcome="non_compliant",
            )
        ]

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        if len(stream_ids) < 4:
            return []
        trig = snapshots.get(trigger_stream_id)
        if trig is None:
            return []
        mono_ts, wall_ts = trig.mono_ts, trig.wall_ts
        elapsed = self._ensure_entered(mono_ts, wall_ts)
        alerts: list[AlgoAlert] = []

        if self._state in self._terminal_states:
            if elapsed >= self._min_stage_sec:
                self._reset_cycle(mono_ts, wall_ts)
        elif self._state == "S1":
            if elapsed >= self._min_stage_sec and _cam_safety_ok(snapshots.get(stream_ids[0])):
                self._transition("S2", mono_ts, wall_ts, "active")
            elif elapsed >= self._stage_timeout_sec:
                self._transition("F1", mono_ts, wall_ts, "fault")
                alerts = self._fault("S1", elapsed)
        elif self._state == "S2":
            if elapsed >= self._min_stage_sec and _cam_surface_ok(snapshots.get(stream_ids[1])):
                self._transition("S3", mono_ts, wall_ts, "active")
            elif elapsed >= self._stage_timeout_sec:
                self._transition("F1", mono_ts, wall_ts, "fault")
                alerts = self._fault("S2", elapsed)
        elif self._state == "S3":
            if elapsed >= self._min_stage_sec and _cam_sop_ok(snapshots.get(stream_ids[2])):
                self._transition("S4", mono_ts, wall_ts, "active")
            elif elapsed >= self._stage_timeout_sec:
                self._transition("F1", mono_ts, wall_ts, "fault")
                alerts = self._fault("S3", elapsed)
        elif self._state == "S4":
            qc = _cam_qc_state(snapshots.get(stream_ids[3]))
            if elapsed >= self._min_stage_sec and qc == "qc_pass":
                self._cycle_count += 1
                self._transition("DONE", mono_ts, wall_ts, "completed")
                alerts = [
                    AlgoAlert(
                        message_key="log.biz.demo_line_relay_done",
                        message_params={"cycle": self._cycle_count},
                        level="INFO",
                        detail={"rule": self._rule_name, "state": "DONE", "cycle_count": self._cycle_count},
                        outcome="compliant",
                    )
                ]
            elif elapsed >= self._min_stage_sec and qc == "qc_reject":
                self._transition("F1", mono_ts, wall_ts, "fault")
                alerts = self._fault("S4", elapsed, reason="qc_reject")
            elif elapsed >= self._stage_timeout_sec:
                self._transition("F1", mono_ts, wall_ts, "fault")
                alerts = self._fault("S4", elapsed, reason="timeout")

        self._emit_snapshot(stream_ids, wall_ts)
        return alerts


# =====================================================================
# 2. 单工位多摄像头联合状态机（station_A：cam_01 主视角 + cam_02 侧视角）
# =====================================================================

DEMO_STATION_DUAL_CAM_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec("D1", "api.fsm.dual_d1", "start"),
        StateNodeSpec("D2", "api.fsm.dual_d2", "normal"),
        StateNodeSpec("D_OK", "api.fsm.dual_ok", "end"),
        StateNodeSpec("D_HOLD", "api.fsm.dual_hold", "error"),
    ),
    transitions=(
        StateTransitionSpec("D1", "D2", "api.fsm.dual_edge_entry", "forward"),
        StateTransitionSpec("D2", "D_OK", "api.fsm.dual_edge_pass", "branch"),
        StateTransitionSpec("D2", "D_HOLD", "api.fsm.dual_edge_hold", "branch"),
        StateTransitionSpec("D_HOLD", "D1", "api.fsm.relay_edge_reset", "rollback"),
    ),
)


class DemoStationDualCamParams(BaseModel):
    """单工位双视角联合状态机 Demo 参数。"""

    min_stage_sec: float = Field(
        default=1.5,
        ge=0.0,
        le=60.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_line_relay_min_sec_title",
            "api.rule.demo_line_relay_min_sec_desc",
        ),
    )
    stage_timeout_sec: float = Field(
        default=15.0,
        ge=1.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_line_relay_timeout_title",
            "api.rule.demo_line_relay_timeout_desc",
        ),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra(
            "api.rule.voice_enabled_title",
            "api.rule.voice_enabled_desc",
        ),
    )


class DemoStationDualCamFsmRule(_BaseMultiFsmRule):
    """
    单工位多摄像头联合状态机参考示例（同一工位 station_A：cam_01 + cam_02）：
    演示同一工位可同时挂载“同步异常告警”与“双视角流程状态机”多个独立规则。
    """

    _rule_name = "demo_station_dual_cam_fsm"
    _rule_label_key = "api.rule.demo_dual_cam_label"
    _start_state = "D1"
    _terminal_states = frozenset({"D_OK", "D_HOLD"})

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoStationDualCamParams.model_validate(params or {})
        super().__init__(cfg.min_stage_sec, cfg.stage_timeout_sec, cfg.voice_enabled)

    def _hold_alert(self, elapsed: float, *, reason: str) -> list[AlgoAlert]:
        voice = _build_voice(
            self._voice_enabled,
            "log.voice.demo_dual_cam_hold",
            {},
            f"demo_dual_cam:{reason}",
            self._min_stage_sec,
        )
        return [
            AlgoAlert(
                message_key="log.biz.demo_dual_cam_hold",
                message_params={"reason": reason, "seconds": f"{elapsed:.1f}"},
                level="WARNING",
                detail={"rule": self._rule_name, "state": "D_HOLD", "reason": reason, "elapsed_sec": round(elapsed, 2)},
                voice=voice,
                outcome="non_compliant",
            )
        ]

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        if len(stream_ids) < 2:
            return []
        trig = snapshots.get(trigger_stream_id)
        if trig is None:
            return []
        mono_ts, wall_ts = trig.mono_ts, trig.wall_ts
        elapsed = self._ensure_entered(mono_ts, wall_ts)
        alerts: list[AlgoAlert] = []

        if self._state in self._terminal_states:
            if elapsed >= self._min_stage_sec:
                self._reset_cycle(mono_ts, wall_ts)
        elif self._state == "D1":
            if elapsed >= self._min_stage_sec and _cam_safety_ok(snapshots.get(stream_ids[0])):
                self._transition("D2", mono_ts, wall_ts, "active")
            elif elapsed >= self._stage_timeout_sec:
                self._transition("D_HOLD", mono_ts, wall_ts, "fault")
                alerts = self._hold_alert(elapsed, reason="timeout")
        elif self._state == "D2":
            main_snap = snapshots.get(stream_ids[0])
            side_snap = snapshots.get(stream_ids[1])
            has_defect = bool(side_snap and side_snap.result.extra.get("has_defect"))
            has_safety_alert = bool(main_snap and main_snap.result.extra.get("has_alert"))
            if elapsed >= self._min_stage_sec and (has_defect or has_safety_alert):
                reason = "surface_defect" if has_defect else "safety_alert"
                self._transition("D_HOLD", mono_ts, wall_ts, "fault")
                alerts = self._hold_alert(elapsed, reason=reason)
            elif elapsed >= self._min_stage_sec and side_snap is not None and _cam_safety_ok(main_snap):
                self._cycle_count += 1
                self._transition("D_OK", mono_ts, wall_ts, "completed")
                alerts = [
                    AlgoAlert(
                        message_key="log.biz.demo_dual_cam_ok",
                        message_params={"cycle": self._cycle_count},
                        level="INFO",
                        detail={"rule": self._rule_name, "state": "D_OK", "cycle_count": self._cycle_count},
                        outcome="compliant",
                    )
                ]
            elif elapsed >= self._stage_timeout_sec:
                self._transition("D_HOLD", mono_ts, wall_ts, "fault")
                alerts = self._hold_alert(elapsed, reason="timeout")

        self._emit_snapshot(stream_ids, wall_ts)
        return alerts


DEMO_MULTI_RULE_SPECS: dict[str, RuleSpec] = {
    "demo_line_relay_fsm": RuleSpec(
        name="demo_line_relay_fsm",
        scope="multi",
        label_key="api.rule.demo_line_relay_label",
        description_key="api.rule.demo_line_relay_desc",
        params_model=DemoLineRelayParams,
        factory=lambda params: DemoLineRelayFsmRule(params),
        supported_modes=("json", "image"),
        state_machine=DEMO_LINE_RELAY_STATE_MACHINE,
    ),
    "demo_station_dual_cam_fsm": RuleSpec(
        name="demo_station_dual_cam_fsm",
        scope="multi",
        label_key="api.rule.demo_dual_cam_label",
        description_key="api.rule.demo_dual_cam_desc",
        params_model=DemoStationDualCamParams,
        factory=lambda params: DemoStationDualCamFsmRule(params),
        supported_modes=("json", "image"),
        state_machine=DEMO_STATION_DUAL_CAM_STATE_MACHINE,
    ),
}


# =====================================================================
# 3. 单流多帧历史轨迹分析参考（越线方向 + 多帧平均置信度平滑 + 位移计算）
# =====================================================================

_DEFAULT_ROI_NORM: tuple[tuple[float, float], ...] = (
    (0.22, 0.28),
    (0.78, 0.28),
    (0.84, 0.86),
    (0.16, 0.86),
)


@dataclass(frozen=True, slots=True)
class _TrackFrameRecord:
    """单帧轻量轨迹快照：严禁存储 packet.image 或 rendered_image，避免多帧历史缓存导致 OOM。"""

    frame_id: int
    mono_ts: float
    cx: float
    cy: float
    in_roi: bool
    score: float


class DemoRoiTrajectoryParams(BaseModel):
    """多帧历史轨迹越线与置信度平滑 Demo 参数。"""

    history_frames: int = Field(
        default=15,
        ge=4,
        le=120,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_roi_traj_history_title",
            "api.rule.demo_roi_traj_history_desc",
        ),
    )
    min_inside_frames: int = Field(
        default=3,
        ge=1,
        le=30,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_roi_traj_inside_title",
            "api.rule.demo_roi_traj_inside_desc",
        ),
    )
    min_avg_score: float = Field(
        default=0.80,
        ge=0.0,
        le=1.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.demo_roi_traj_score_title",
            "api.rule.demo_roi_traj_score_desc",
        ),
    )
    cooldown_sec: float = Field(
        default=12.0,
        ge=0.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra(
            "api.rule.cooldown_title",
            "api.rule.cooldown_desc",
        ),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra(
            "api.rule.voice_enabled_title",
            "api.rule.voice_enabled_desc",
        ),
    )


def _extract_roi_polygon(extra: dict[str, Any]) -> np.ndarray:
    raw_polys = extra.get("polygons")
    if isinstance(raw_polys, list) and raw_polys and isinstance(raw_polys[0], dict):
        pts = raw_polys[0].get("points")
        if isinstance(pts, list) and len(pts) >= 3:
            coords = [(float(p[0]), float(p[1])) for p in pts if isinstance(p, (list, tuple)) and len(p) == 2]
            if len(coords) >= 3:
                max_val = max(max(x, y) for x, y in coords)
                if max_val > 1.05:
                    size = extra.get("frame_size")
                    fw = (
                        float(size[0])
                        if isinstance(size, (list, tuple)) and len(size) == 2 and float(size[0]) > 0
                        else 1280.0
                    )
                    fh = (
                        float(size[1])
                        if isinstance(size, (list, tuple)) and len(size) == 2 and float(size[1]) > 0
                        else 720.0
                    )
                    coords = [(x / fw, y / fh) for x, y in coords]
                return np.array(coords, dtype=np.float32)
    return np.array(_DEFAULT_ROI_NORM, dtype=np.float32)


def _norm_center(bbox: tuple[int, int, int, int], extra: dict[str, Any]) -> tuple[float, float]:
    x1, y1, x2, y2 = bbox
    raw_cx = (x1 + x2) / 2.0
    raw_cy = (y1 + y2) / 2.0
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.0:
        return raw_cx, raw_cy
    size = extra.get("frame_size")
    if isinstance(size, (list, tuple)) and len(size) == 2 and float(size[0]) > 0 and float(size[1]) > 0:
        return raw_cx / float(size[0]), raw_cy / float(size[1])
    return raw_cx / 1280.0, raw_cy / 720.0


class DemoRoiTrajectoryRule:
    """
    单流多帧历史轨迹分析参考实现（StreamRule）：
    缓存最近 N 帧的轻量结构化记录（归一化中心、ROI 归属、置信度），联合判断：
      1) 历史前半段存在至少 min_inside_frames 帧位于警戒区外；
      2) 最近连续 min_inside_frames 帧均已进入警戒区内（区外 -> 区内越线闯入，而非区内 -> 区外离开）；
      3) 最近进入帧的平均置信度达到 min_avg_score（抗单帧低置信度误检闪烁）。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoRoiTrajectoryParams.model_validate(params or {})
        self._history_len = cfg.history_frames
        self._min_inside = min(cfg.min_inside_frames, max(1, cfg.history_frames // 2))
        self._min_avg_score = cfg.min_avg_score
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._history: deque[_TrackFrameRecord] = deque(maxlen=self._history_len)
        self._last_trigger_mono = -1e18

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        detections = snapshot.result.detections
        if not detections:
            # 空帧直接清空历史轨迹，避免长时间无人后新目标进来误拼成“越线闯入”
            self._history.clear()
            return []
        if self._history and (snapshot.mono_ts - self._history[-1].mono_ts) > 10.0:
            self._history.clear()
        target = max(detections, key=lambda d: d.score)
        cx, cy = _norm_center(target.bbox, snapshot.result.extra)
        roi = _extract_roi_polygon(snapshot.result.extra)
        in_roi = cv2.pointPolygonTest(roi, (float(cx), float(cy)), False) >= 0

        self._history.append(
            _TrackFrameRecord(
                frame_id=snapshot.frame_id,
                mono_ts=snapshot.mono_ts,
                cx=cx,
                cy=cy,
                in_roi=in_roi,
                score=float(target.score),
            )
        )
        need = self._min_inside
        if len(self._history) < need * 2:
            return []

        hist = list(self._history)
        recent = hist[-need:]
        earlier = hist[:-need]
        if not all(rec.in_roi for rec in recent):
            return []
        outside_count = sum(1 for rec in earlier if not rec.in_roi)
        if outside_count < need:
            return []

        avg_score = sum(rec.score for rec in recent) / len(recent)
        if avg_score < self._min_avg_score:
            return []
        if (snapshot.mono_ts - self._last_trigger_mono) < self._cooldown_sec:
            return []

        self._last_trigger_mono = snapshot.mono_ts
        first = hist[0]
        displacement = math.hypot(recent[-1].cx - first.cx, recent[-1].cy - first.cy)
        voice = _build_voice(
            self._voice_enabled,
            "log.voice.demo_roi_trajectory_intrusion",
            {"stream": snapshot.stream_name or snapshot.stream_id},
            f"{snapshot.stream_id}:roi_trajectory:enter",
            max(3.0, self._cooldown_sec),
        )
        return [
            AlgoAlert(
                message_key="log.biz.demo_roi_trajectory_intrusion",
                message_params={
                    "frames": len(hist),
                    "confidence": f"{avg_score:.0%}",
                    "displacement": f"{displacement:.2f}",
                },
                level="WARNING",
                detail={
                    "rule": "demo_roi_trajectory",
                    "direction": "enter",
                    "history_len": len(hist),
                    "outside_frames": outside_count,
                    "inside_frames": len(recent),
                    "avg_score": round(avg_score, 4),
                    "displacement": round(displacement, 4),
                },
                voice=voice,
                outcome="non_compliant",
            )
        ]

    def reset(self) -> None:
        self._history.clear()
        self._last_trigger_mono = -1e18


class DemoMultiViewVerifyParams(BaseModel):
    """跨摄像头多视角同步打包二次复核规则参数。"""

    verify_service_id: str = Field(default="svc_demo_verify", min_length=1, max_length=64)
    sync_window_sec: float = Field(default=3.0, gt=0.0, le=60.0)
    cooldown_sec: float = Field(default=5.0, ge=0.0, le=3600.0)
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class DemoMultiViewVerifyRule:
    """
    演示「多摄像头同步帧凑齐 -> 异步送二阶段联合复核 -> 产出跨流告警」：
    声明 `requires_frame = True`，RuleCoordinator 会自动为其保留各路最新原始帧引用。
    """

    requires_frame = True

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoMultiViewVerifyParams.model_validate(params or {})
        self._verify_service_id = cfg.verify_service_id
        self._sync_window_sec = cfg.sync_window_sec
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._ctx: RuleContext | None = None
        self._last_submit_mono = -1e18

    def bind_context(self, ctx: RuleContext) -> None:
        self._ctx = ctx

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        if self._ctx is None:
            return []
        trigger_snap = snapshots.get(trigger_stream_id)
        if trigger_snap is None or not trigger_snap.result.detections:
            return []
        if (trigger_snap.mono_ts - self._last_submit_mono) < self._cooldown_sec:
            return []

        ready_packets: list[FramePacket] = []
        for sid in stream_ids:
            snap = snapshots.get(sid)
            if snap is None or snap.frame is None:
                return []
            if abs(trigger_snap.mono_ts - snap.mono_ts) > self._sync_window_sec:
                return []
            ready_packets.append(
                FramePacket(
                    stream_id=snap.stream_id,
                    frame_id=snap.frame_id,
                    image=snap.frame,
                    capture_ts=snap.wall_ts,
                    extra={"capture_mono_ts": snap.mono_ts},
                )
            )
        if len(ready_packets) < 2:
            return []

        self._last_submit_mono = trigger_snap.mono_ts
        verify_service_id = self._verify_service_id
        voice_enabled = self._voice_enabled
        cooldown = max(3.0, self._cooldown_sec)
        dedup = f"demo_multiview:{','.join(sorted(stream_ids))}"

        def _on_verified(res: AlgoResult) -> list[AlgoAlert] | None:
            if not bool(res.extra.get("verified", False)):
                return None
            batch_size = int(res.extra.get("batch_size", len(ready_packets)))
            voice = _build_voice(
                voice_enabled,
                "log.voice.demo_cascade_multiview_confirmed",
                {"count": batch_size},
                dedup,
                cooldown,
            )
            return [
                AlgoAlert(
                    message_key="log.biz.demo_cascade_multiview_confirmed",
                    message_params={"count": batch_size, "service": verify_service_id},
                    level="WARNING",
                    detail={
                        "rule": "demo_multiview_verify",
                        "verify_service_id": verify_service_id,
                        "batch_size": batch_size,
                        "stream_ids": list(res.extra.get("stream_ids", stream_ids)),
                    },
                    voice=voice,
                    outcome="non_compliant",
                )
            ]

        self._ctx.submit_inference(
            service_id=verify_service_id,
            packets=ready_packets,
            on_result=_on_verified,
            dedup_key=dedup,
        )
        return []

    def reset(self) -> None:
        self._last_submit_mono = -1e18


class DemoTemporalCascadeParams(BaseModel):
    """单流多帧时序打包异步复核规则参数。"""

    verify_service_id: str = Field(default="svc_demo_verify", min_length=1, max_length=64)
    window_frames: int = Field(default=3, ge=2, le=12)
    cooldown_sec: float = Field(default=5.0, ge=0.0, le=3600.0)
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class DemoTemporalCascadeRule:
    """
    演示「一阶段轻量初筛命中 -> 攒齐最近 N 帧 -> 异步提交二阶段时序模型复核 -> 产出终判告警」。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DemoTemporalCascadeParams.model_validate(params or {})
        self._verify_service_id = cfg.verify_service_id
        self._window_frames = cfg.window_frames
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._buffer: deque[FramePacket] = deque(maxlen=cfg.window_frames)
        self._ctx: RuleContext | None = None
        self._last_submit_mono = -1e18

    def bind_context(self, ctx: RuleContext) -> None:
        self._ctx = ctx

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        if snapshot.frame is not None:
            self._buffer.append(
                FramePacket(
                    stream_id=snapshot.stream_id,
                    frame_id=snapshot.frame_id,
                    image=snapshot.frame,
                    capture_ts=snapshot.wall_ts,
                    extra={"capture_mono_ts": snapshot.mono_ts},
                )
            )
        if self._ctx is None or len(self._buffer) < self._window_frames:
            return []
        if not snapshot.result.detections:
            return []
        if (snapshot.mono_ts - self._last_submit_mono) < self._cooldown_sec:
            return []

        packets = list(self._buffer)
        self._last_submit_mono = snapshot.mono_ts
        verify_service_id = self._verify_service_id
        stream_label = snapshot.stream_name or snapshot.stream_id
        voice_enabled = self._voice_enabled
        cooldown = max(3.0, self._cooldown_sec)
        dedup = f"{snapshot.stream_id}:demo_temporal_cascade"

        def _on_verified(res: AlgoResult) -> list[AlgoAlert] | None:
            if not bool(res.extra.get("verified", False)):
                return None
            batch_size = int(res.extra.get("batch_size", len(packets)))
            voice = _build_voice(
                voice_enabled,
                "log.voice.demo_cascade_temporal_confirmed",
                {"stream": stream_label, "frames": batch_size},
                dedup,
                cooldown,
            )
            return [
                AlgoAlert(
                    message_key="log.biz.demo_cascade_temporal_confirmed",
                    message_params={"frames": batch_size, "service": verify_service_id},
                    level="WARNING",
                    detail={
                        "rule": "demo_temporal_cascade",
                        "verify_service_id": verify_service_id,
                        "batch_size": batch_size,
                        "frame_ids": [p.frame_id for p in packets],
                    },
                    voice=voice,
                    outcome="non_compliant",
                )
            ]

        self._ctx.submit_inference(
            service_id=verify_service_id,
            packets=packets,
            on_result=_on_verified,
            dedup_key=dedup,
        )
        return []

    def reset(self) -> None:
        self._buffer.clear()
        self._last_submit_mono = -1e18


DEMO_SINGLE_RULE_SPECS: dict[str, RuleSpec] = {
    "demo_roi_trajectory": RuleSpec(
        name="demo_roi_trajectory",
        scope="single",
        label_key="api.rule.demo_roi_trajectory_label",
        description_key="api.rule.demo_roi_trajectory_desc",
        params_model=DemoRoiTrajectoryParams,
        factory=lambda params: DemoRoiTrajectoryRule(params),
        supported_modes=("json",),
    ),
    "demo_temporal_cascade": RuleSpec(
        name="demo_temporal_cascade",
        scope="single",
        label_key="api.rule.demo_temporal_cascade_label",
        description_key="api.rule.demo_temporal_cascade_desc",
        params_model=DemoTemporalCascadeParams,
        factory=lambda params: DemoTemporalCascadeRule(params),
        supported_modes=("json", "image"),
    ),
}

DEMO_MULTI_RULE_SPECS["demo_multiview_verify"] = RuleSpec(
    name="demo_multiview_verify",
    scope="multi",
    label_key="api.rule.demo_multiview_verify_label",
    description_key="api.rule.demo_multiview_verify_desc",
    params_model=DemoMultiViewVerifyParams,
    factory=lambda params: DemoMultiViewVerifyRule(params),
    supported_modes=("json", "image"),
)
