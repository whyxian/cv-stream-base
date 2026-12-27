from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot, RuleSpec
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
