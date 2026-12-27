from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.state_machine import RuleStateSnapshot, StateMachineSpec, StateNodeSpec, StateTransitionSpec
from cv_stream_base.rules.temporal import SlidingWindowCounter

_COOLDOWN_ARGS = ("api.rule.cooldown_title", "api.rule.cooldown_desc")
_VOICE_ARGS = ("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc")


def _f(
    default: Any,
    title_key: str,
    desc_key: str,
    *,
    ge: float | None = None,
    le: float | None = None,
) -> Any:
    return Field(default=default, json_schema_extra=i18n_field_extra(title_key, desc_key), ge=ge, le=le)


def _voice(
    enabled: bool,
    key: str,
    params: dict[str, Any],
    dedup: str,
    cooldown: float,
    priority: Literal["low", "normal", "high"] = "high",
) -> VoicePayload | None:
    if not enabled:
        return None
    return VoicePayload(text_key=key, text_params=params, priority=priority, dedup_key=dedup, cooldown_sec=cooldown)


def _warn(
    msg_key: str,
    rule: str,
    msg_params: dict[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
    voice: VoicePayload | None = None,
    outcome: Literal["compliant", "non_compliant"] | None = "non_compliant",
) -> list[AlgoAlert]:
    return [
        AlgoAlert(
            message_key=msg_key,
            message_params=msg_params or {},
            level="WARNING",
            detail={"rule": rule, **(detail or {})},
            voice=voice,
            outcome=outcome,
        )
    ]


class _VoiceParamsBase(BaseModel):
    voice_enabled: bool = _f(True, *_VOICE_ARGS)


class ConsecutiveAlertParams(_VoiceParamsBase):
    """单流连续 N 帧防抖告警规则参数。"""

    min_consecutive_frames: int = _f(3, "api.rule.consecutive_min_title", "api.rule.consecutive_min_desc", ge=1, le=300)
    window_size: int = _f(5, "api.rule.window_size_title", "api.rule.window_size_desc", ge=1, le=300)
    min_hits_in_window: int = _f(3, "api.rule.window_hits_title", "api.rule.window_hits_desc", ge=1, le=300)
    target_label: str = _f("", "api.rule.target_label_title", "api.rule.target_label_desc")
    cooldown_sec: float = _f(10.0, *_COOLDOWN_ARGS, ge=0.0, le=3600.0)

    @model_validator(mode="after")
    def _validate_window_bounds(self) -> ConsecutiveAlertParams:
        if self.min_hits_in_window > self.window_size or self.min_consecutive_frames > self.window_size:
            raise ValueError("min_hits_in_window and min_consecutive_frames must be <= window_size")
        return self


class ConsecutiveAlertRule:
    """单流连续 N 帧 / 滑窗防抖告警规则，过滤单帧误检闪烁。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = ConsecutiveAlertParams.model_validate(params or {})
        self._target_label = cfg.target_label.strip()
        self._min_consecutive = cfg.min_consecutive_frames
        self._voice_enabled, self._cooldown_sec = cfg.voice_enabled, cfg.cooldown_sec
        self._counter = SlidingWindowCounter(
            min_consecutive=cfg.min_consecutive_frames,
            window_size=cfg.window_size,
            min_hits_in_window=cfg.min_hits_in_window,
            cooldown_sec=cfg.cooldown_sec,
        )

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        tgt = self._target_label
        matched = next(
            (d for d in snapshot.result.detections if ((d.label == tgt or d.state == tgt) if tgt else d.is_alert)), None
        )
        if not self._counter.record(matched is not None, now_mono=snapshot.mono_ts) or matched is None:
            return []
        consec = self._counter.consecutive_hits
        frames = consec if consec >= self._min_consecutive else self._counter.window_hits
        voice = _voice(
            self._voice_enabled,
            "log.voice.rule_consecutive_alert",
            {"stream": snapshot.stream_name or snapshot.stream_id, "label": matched.display_text},
            f"{snapshot.stream_id}:consecutive:{matched.label}:{matched.state or ''}",
            max(3.0, self._cooldown_sec),
        )
        detail = {
            "bbox": matched.bbox,
            "score": matched.score,
            "label": matched.display_text,
            "raw_label": matched.label,
            "raw_state": matched.state,
            "consecutive_hits": consec,
            "window_hits": self._counter.window_hits,
        }
        return _warn(
            "log.biz.rule_consecutive_alert",
            "consecutive_alert",
            {"label": matched.display_text, "frames": frames, "confidence": f"{matched.score:.0%}"},
            detail,
            voice,
        )

    def reset(self) -> None:
        self._counter.reset()


class DefectFlagParams(_VoiceParamsBase):
    """返回图像模式下的缺陷标记后处理规则参数。"""

    cooldown_sec: float = _f(5.0, *_COOLDOWN_ARGS, ge=0.0, le=3600.0)


class DefectFlagRule:
    """配合图像模式读取 `extra["has_defect"]` 并在冷却窗口内发出业务告警。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DefectFlagParams.model_validate(params or {})
        self._cooldown_sec, self._voice_enabled = cfg.cooldown_sec, cfg.voice_enabled
        self._last_trigger_mono = -1e18

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        if (
            not bool(snapshot.result.extra.get("has_defect", False))
            or (snapshot.mono_ts - self._last_trigger_mono) < self._cooldown_sec
        ):
            return []
        self._last_trigger_mono = snapshot.mono_ts
        voice = _voice(
            self._voice_enabled,
            "log.voice.rule_defect_flag",
            {"stream": snapshot.stream_name or snapshot.stream_id},
            f"{snapshot.stream_id}:defect_flag",
            max(3.0, self._cooldown_sec),
            "normal",
        )
        return _warn(
            "log.biz.algo_surface_defect",
            "defect_flag",
            detail={"defect_box": snapshot.result.extra.get("defect_box")},
            voice=voice,
        )

    def reset(self) -> None:
        self._last_trigger_mono = -1e18


class _BaseStateMachineRule:
    """单流状态机规则共享基类：统一管理进入时刻、步进索引、轮次计数与快照发射。"""

    _rule_name: str
    _rule_label_key: str

    def __init__(self, voice_enabled: bool) -> None:
        self._voice_enabled = voice_enabled
        self._step_index = 0
        self._entered_mono: float | None = None
        self._entered_wall: float | None = None
        self._cycle_count = 0
        self._last_snapshot: RuleStateSnapshot | None = None

    def _step_timing(self, snapshot: FrameInferenceSnapshot) -> tuple[bool, float]:
        if self._entered_mono is None:
            self._entered_mono = snapshot.mono_ts
            self._entered_wall = snapshot.wall_ts
            return True, 0.0
        return False, max(0.0, snapshot.mono_ts - self._entered_mono)

    def _touch_entry(self, snapshot: FrameInferenceSnapshot) -> None:
        self._entered_mono = snapshot.mono_ts
        self._entered_wall = snapshot.wall_ts

    def _emit_snapshot(
        self,
        snapshot: FrameInferenceSnapshot,
        current_state: str,
        visited_states: list[str],
        status: Literal["active", "completed", "fault"],
    ) -> None:
        entered = self._entered_wall if self._entered_wall is not None else snapshot.wall_ts
        self._last_snapshot = RuleStateSnapshot(
            scope="single",
            owner_id=snapshot.stream_id,
            rule_name=self._rule_name,
            rule_label_key=self._rule_label_key,
            stream_ids=[snapshot.stream_id],
            current_state=current_state,
            visited_states=visited_states,
            status=status,
            entered_at=entered,
            updated_at=snapshot.wall_ts,
            cycle_count=self._cycle_count,
        )

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._last_snapshot

    def _step_warn(
        self,
        snapshot: FrameInferenceSnapshot,
        msg_key: str,
        msg_params: dict[str, Any],
        detail: dict[str, Any],
        voice_key: str,
        dedup_key: str,
        cooldown: float,
        extra_vparams: dict[str, Any] | None = None,
    ) -> list[AlgoAlert]:
        vp = {"stream": snapshot.stream_name or snapshot.stream_id, **(extra_vparams or {})}
        voice = _voice(self._voice_enabled, voice_key, vp, dedup_key, cooldown)
        return _warn(msg_key, self._rule_name, msg_params, detail, voice)

    def reset(self) -> None:
        self._step_index = 0
        self._cycle_count = 0
        self._entered_mono = None
        self._entered_wall = None
        self._last_snapshot = None


_ACTION_STEP_IDS: tuple[str, ...] = ("A", "B", "C", "D", "E")
ACTION_SEQUENCE_STATE_MACHINE = StateMachineSpec(
    nodes=tuple(
        StateNodeSpec(sid, f"api.fsm.step_{sid.lower()}", "start" if i == 0 else "end" if i == 4 else "normal")
        for i, sid in enumerate(_ACTION_STEP_IDS)
    ),
)


class ActionSequenceParams(_VoiceParamsBase):
    """标准动作流状态机后处理规则参数（A -> B -> C -> D -> E）。"""

    step_labels: str = _f(
        "step_a,step_b,step_c,step_d,step_e", "api.rule.step_labels_title", "api.rule.step_labels_desc"
    )
    step_timeout_sec: float = _f(15.0, "api.rule.step_timeout_title", "api.rule.step_timeout_desc", ge=1.0, le=3600.0)
    demo_step_interval_sec: float = _f(
        0.0, "api.rule.demo_interval_title", "api.rule.demo_interval_desc", ge=0.0, le=60.0
    )

    @field_validator("step_labels")
    @classmethod
    def _validate_step_labels(cls, value: str) -> str:
        labels = [s.strip() for s in value.split(",") if s.strip()]
        if len(labels) != len(_ACTION_STEP_IDS):
            raise ValueError(f"step_labels must contain {len(_ACTION_STEP_IDS)} non-empty labels")
        if len(set(labels)) != len(labels):
            raise ValueError("step_labels must not contain duplicate labels")
        return ",".join(labels)


class ActionSequenceRule(_BaseStateMachineRule):
    """内置 5 步线性动作流状态机规则（A -> B -> C -> D -> E）。"""

    _rule_name = "action_sequence"
    _rule_label_key = "api.rule.action_sequence_label"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = ActionSequenceParams.model_validate(params or {})
        super().__init__(cfg.voice_enabled)
        parsed = [s.strip() for s in cfg.step_labels.split(",") if s.strip()]
        self._step_labels = tuple(
            parsed[i] if i < len(parsed) else f"step_{s.lower()}" for i, s in enumerate(_ACTION_STEP_IDS)
        )
        self._step_timeout_sec = cfg.step_timeout_sec
        self._demo_step_interval_sec = cfg.demo_step_interval_sec
        self._timeout_alerted = False
        self._status: Literal["idle", "active", "completed", "fault"] = "idle"

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        alerts: list[AlgoAlert] = []
        is_first, elapsed = self._step_timing(snapshot)
        if is_first:
            self._status = "active"
        expected = self._step_labels[(self._step_index + 1) % len(_ACTION_STEP_IDS)]
        label_hit = any(d.label == expected or d.state == expected for d in snapshot.result.detections)
        demo_hit = 0 < self._demo_step_interval_sec <= elapsed

        if label_hit or demo_hit:
            if self._step_index == len(_ACTION_STEP_IDS) - 1:
                self._cycle_count += 1
                self._step_index = 0
                self._status = "active"
            else:
                self._step_index += 1
                self._status = "completed" if self._step_index == len(_ACTION_STEP_IDS) - 1 else "active"
                if self._status == "completed":
                    alerts = [
                        AlgoAlert(
                            message_key="log.biz.rule_action_cycle_ok",
                            message_params={"cycle": self._cycle_count + 1},
                            level="INFO",
                            detail={"rule": self._rule_name, "state": "E", "cycle_count": self._cycle_count + 1},
                            outcome="compliant",
                        )
                    ]
            self._touch_entry(snapshot)
            self._timeout_alerted = False
        elif self._status != "completed" and elapsed >= self._step_timeout_sec and not self._timeout_alerted:
            self._timeout_alerted = True
            self._status = "fault"
            sid = _ACTION_STEP_IDS[self._step_index]
            alerts = self._step_warn(
                snapshot,
                "log.biz.rule_step_timeout",
                {"step": sid, "seconds": f"{elapsed:.1f}"},
                {"step_id": sid, "elapsed_sec": round(elapsed, 2), "timeout_sec": self._step_timeout_sec},
                "log.voice.rule_step_timeout",
                f"{snapshot.stream_id}:action_seq:timeout:{sid}",
                max(5.0, self._step_timeout_sec),
                {"step": sid},
            )

        if self._status == "fault":
            st: Literal["active", "completed", "fault"] = "fault"
        elif self._status == "completed":
            st = "completed"
        else:
            st = "active"
        self._emit_snapshot(
            snapshot, _ACTION_STEP_IDS[self._step_index], list(_ACTION_STEP_IDS[: self._step_index + 1]), st
        )
        return alerts

    def reset(self) -> None:
        super().reset()
        self._timeout_alerted = False
        self._status = "idle"


QC_BRANCH_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec("A", "api.fsm.qc_load", "start"),
        StateNodeSpec("B", "api.fsm.qc_inspect", "normal"),
        StateNodeSpec("C1", "api.fsm.qc_pack", "normal"),
        StateNodeSpec("C2", "api.fsm.qc_rework", "normal"),
        StateNodeSpec("D1", "api.fsm.qc_dispatch", "end"),
        StateNodeSpec("D2", "api.fsm.qc_reject", "error"),
    ),
    transitions=(
        StateTransitionSpec("A", "B", None, "forward"),
        StateTransitionSpec("B", "C1", "api.fsm.edge_pass", "branch"),
        StateTransitionSpec("B", "C2", "api.fsm.edge_defect", "branch"),
        StateTransitionSpec("C1", "D1", None, "forward"),
        StateTransitionSpec("C2", "B", "api.fsm.edge_recheck", "rollback"),
        StateTransitionSpec("C2", "D2", "api.fsm.edge_scrap", "branch"),
    ),
)
_QC_DEMO_SCENARIOS: tuple[tuple[str, ...], ...] = (
    ("A", "B", "C1", "D1"),
    ("A", "B", "C2", "B", "C1", "D1"),
    ("A", "B", "C2", "D2"),
)


class QcBranchFlowParams(_VoiceParamsBase):
    """质检分流与返工状态机参数（含条件分支与回退弧线）。"""

    demo_step_interval_sec: float = _f(
        2.5, "api.rule.qc_demo_interval_title", "api.rule.qc_demo_interval_desc", ge=0.5, le=60.0
    )


class QcBranchFlowRule(_BaseStateMachineRule):
    """复杂分支与返工回退状态机测试规则（同时兼容 json / image 模式）。"""

    _rule_name = "qc_branch_flow"
    _rule_label_key = "api.rule.qc_branch_flow_label"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = QcBranchFlowParams.model_validate(params or {})
        super().__init__(cfg.voice_enabled)
        self._step_interval = cfg.demo_step_interval_sec
        self._scenario_idx = 0

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        alerts: list[AlgoAlert] = []
        _, elapsed = self._step_timing(snapshot)
        scenario = _QC_DEMO_SCENARIOS[self._scenario_idx]

        if elapsed >= self._step_interval:
            if self._step_index >= len(scenario) - 1:
                self._cycle_count += 1
                self._scenario_idx = (self._scenario_idx + 1) % len(_QC_DEMO_SCENARIOS)
                self._step_index = 0
                scenario = _QC_DEMO_SCENARIOS[self._scenario_idx]
            else:
                self._step_index += 1
            self._touch_entry(snapshot)
            if scenario[self._step_index] == "D2":
                alerts = self._step_warn(
                    snapshot,
                    "log.biz.rule_qc_scrap",
                    {"cycle": self._cycle_count + 1},
                    {"state": "D2", "cycle_count": self._cycle_count + 1},
                    "log.voice.rule_qc_scrap",
                    f"{snapshot.stream_id}:qc_branch:scrap",
                    max(5.0, self._step_interval * 2),
                )
            elif scenario[self._step_index] == "D1":
                alerts = [
                    AlgoAlert(
                        message_key="log.biz.rule_qc_pass",
                        message_params={"cycle": self._cycle_count + 1},
                        level="INFO",
                        detail={"rule": self._rule_name, "state": "D1", "cycle_count": self._cycle_count + 1},
                        outcome="compliant",
                    )
                ]

        cur = scenario[self._step_index]
        if cur == "D2":
            st: Literal["active", "completed", "fault"] = "fault"
        elif cur == "D1":
            st = "completed"
        else:
            st = "active"
        self._emit_snapshot(snapshot, cur, list(scenario[: self._step_index + 1]), st)
        return alerts

    def reset(self) -> None:
        super().reset()
        self._scenario_idx = 0
