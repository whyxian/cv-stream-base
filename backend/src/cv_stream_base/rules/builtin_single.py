from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, Detection, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.state_machine import (
    RuleStateSnapshot,
    StateMachineSpec,
    StateNodeSpec,
    StateTransitionSpec,
)
from cv_stream_base.rules.temporal import SlidingWindowCounter


class ConsecutiveAlertParams(BaseModel):
    """单流连续 N 帧防抖告警规则参数。"""

    min_consecutive_frames: int = Field(
        default=3,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra("api.rule.consecutive_min_title", "api.rule.consecutive_min_desc"),
    )
    window_size: int = Field(
        default=5,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra("api.rule.window_size_title", "api.rule.window_size_desc"),
    )
    min_hits_in_window: int = Field(
        default=3,
        ge=1,
        le=300,
        json_schema_extra=i18n_field_extra("api.rule.window_hits_title", "api.rule.window_hits_desc"),
    )
    target_label: str = Field(
        default="",
        json_schema_extra=i18n_field_extra("api.rule.target_label_title", "api.rule.target_label_desc"),
    )
    cooldown_sec: float = Field(
        default=10.0,
        ge=0.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra("api.rule.cooldown_title", "api.rule.cooldown_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )

    @model_validator(mode="after")
    def _validate_window_bounds(self) -> ConsecutiveAlertParams:
        if self.min_hits_in_window > self.window_size:
            raise ValueError("min_hits_in_window must be <= window_size")
        if self.min_consecutive_frames > self.window_size:
            raise ValueError("min_consecutive_frames must be <= window_size")
        return self


class ConsecutiveAlertRule:
    """
    单流连续 N 帧 / 滑窗防抖告警规则：
    只有当单路流在连续 N 帧（或最近 M 帧中命中 K 帧）均检测到异常框时才触发告警，
    有效过滤工业场景中模型单帧误检带来的闪烁与误报。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = ConsecutiveAlertParams.model_validate(params or {})
        self._target_label = cfg.target_label.strip()
        self._min_consecutive = cfg.min_consecutive_frames
        self._voice_enabled = cfg.voice_enabled
        self._cooldown_sec = cfg.cooldown_sec
        self._counter = SlidingWindowCounter(
            min_consecutive=cfg.min_consecutive_frames,
            window_size=cfg.window_size,
            min_hits_in_window=cfg.min_hits_in_window,
            cooldown_sec=cfg.cooldown_sec,
        )

    def _find_matching_detection(self, detections: list[Detection]) -> Detection | None:
        for det in detections:
            if self._target_label:
                # 同时兼容按原始目标类别 det.label 或原始目标状态 det.state 匹配（如 "helmet_missing"）
                if det.label == self._target_label or det.state == self._target_label:
                    return det
            elif det.is_alert:
                return det
        return None

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        # 1) 在当前帧检测框中匹配目标告警框，更新时序滑窗与连续帧计数
        matched = self._find_matching_detection(snapshot.result.detections)
        if not self._counter.record(matched is not None, now_mono=snapshot.mono_ts) or matched is None:
            return []

        # 2) 命中防抖阈值且不在冷却期：生成结构化 message_key 告警与可选语音播报指令
        voice = (
            VoicePayload(
                text_key="log.voice.rule_consecutive_alert",
                text_params={
                    "stream": snapshot.stream_name or snapshot.stream_id,
                    "label": matched.display_text,
                },
                priority="high",
                dedup_key=f"{snapshot.stream_id}:consecutive:{matched.label}:{matched.state or ''}",
                cooldown_sec=max(3.0, self._cooldown_sec),
            )
            if self._voice_enabled
            else None
        )
        frames = (
            self._counter.consecutive_hits
            if self._counter.consecutive_hits >= self._min_consecutive
            else self._counter.window_hits
        )
        return [
            AlgoAlert(
                message_key="log.biz.rule_consecutive_alert",
                message_params={
                    "label": matched.display_text,
                    "frames": frames,
                    "confidence": f"{matched.score:.0%}",
                },
                level="WARNING",
                detail={
                    "rule": "consecutive_alert",
                    "bbox": matched.bbox,
                    "score": matched.score,
                    "label": matched.display_text,
                    "raw_label": matched.label,
                    "raw_state": matched.state,
                    "consecutive_hits": self._counter.consecutive_hits,
                    "window_hits": self._counter.window_hits,
                },
                voice=voice,
            )
        ]

    def reset(self) -> None:
        self._counter.reset()


class DefectFlagParams(BaseModel):
    """返回图像模式下的缺陷标记后处理规则参数。"""

    cooldown_sec: float = Field(
        default=5.0,
        ge=0.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra("api.rule.cooldown_title", "api.rule.cooldown_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class DefectFlagRule:
    """
    配合返回图像模式（如 mock_image / http_image）的后处理规则：
    读取推理结果 `extra["has_defect"]` 并在冷却窗口控制下发出业务告警。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = DefectFlagParams.model_validate(params or {})
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._last_trigger_mono = -1e18

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        has_defect = bool(snapshot.result.extra.get("has_defect", False))
        if not has_defect:
            return []
        if (snapshot.mono_ts - self._last_trigger_mono) < self._cooldown_sec:
            return []
        self._last_trigger_mono = snapshot.mono_ts
        voice = (
            VoicePayload(
                text_key="log.voice.rule_defect_flag",
                text_params={"stream": snapshot.stream_name or snapshot.stream_id},
                priority="normal",
                dedup_key=f"{snapshot.stream_id}:defect_flag",
                cooldown_sec=max(3.0, self._cooldown_sec),
            )
            if self._voice_enabled
            else None
        )
        return [
            AlgoAlert(
                message_key="log.biz.algo_surface_defect",
                level="WARNING",
                detail={
                    "rule": "defect_flag",
                    "defect_box": snapshot.result.extra.get("defect_box"),
                },
                voice=voice,
            )
        ]

    def reset(self) -> None:
        self._last_trigger_mono = -1e18


# 标准 5 步线性动作流状态机声明（A -> B -> C -> D -> E），供前端零硬编码自动渲染
ACTION_SEQUENCE_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec(id="A", label_key="api.fsm.step_a", kind="start"),
        StateNodeSpec(id="B", label_key="api.fsm.step_b", kind="normal"),
        StateNodeSpec(id="C", label_key="api.fsm.step_c", kind="normal"),
        StateNodeSpec(id="D", label_key="api.fsm.step_d", kind="normal"),
        StateNodeSpec(id="E", label_key="api.fsm.step_e", kind="end"),
    ),
)

_ACTION_STEP_IDS: tuple[str, ...] = ("A", "B", "C", "D", "E")


class ActionSequenceParams(BaseModel):
    """标准动作流状态机后处理规则参数（A -> B -> C -> D -> E）。"""

    step_labels: str = Field(
        default="step_a,step_b,step_c,step_d,step_e",
        json_schema_extra=i18n_field_extra("api.rule.step_labels_title", "api.rule.step_labels_desc"),
    )
    step_timeout_sec: float = Field(
        default=15.0,
        ge=1.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra("api.rule.step_timeout_title", "api.rule.step_timeout_desc"),
    )
    demo_step_interval_sec: float = Field(
        default=3.0,
        ge=0.0,
        le=60.0,
        json_schema_extra=i18n_field_extra("api.rule.demo_interval_title", "api.rule.demo_interval_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )

    @field_validator("step_labels")
    @classmethod
    def _validate_step_labels(cls, value: str) -> str:
        labels = [s.strip() for s in value.split(",") if s.strip()]
        if len(labels) != len(_ACTION_STEP_IDS):
            raise ValueError(
                f"step_labels must contain exactly {len(_ACTION_STEP_IDS)} non-empty comma-separated labels"
            )
        if len(set(labels)) != len(labels):
            raise ValueError("step_labels must not contain duplicate labels")
        return ",".join(labels)


class ActionSequenceRule:
    """
    内置 5 步线性动作流状态机规则（模板示例）：
    - 生产接入时，按检测框原始 label/state 依次匹配 step_labels（A -> B -> C -> D -> E）推进状态；
    - 现场演示或无动作模型时，可将 demo_step_interval_sec 设为 > 0 按时间周期自动演进，直观验证前端状态机。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = ActionSequenceParams.model_validate(params or {})
        parsed_labels = [s.strip() for s in cfg.step_labels.split(",") if s.strip()]
        self._step_labels: tuple[str, ...] = tuple(
            parsed_labels[i] if i < len(parsed_labels) else f"step_{sid.lower()}"
            for i, sid in enumerate(_ACTION_STEP_IDS)
        )
        self._step_timeout_sec = cfg.step_timeout_sec
        self._demo_step_interval_sec = cfg.demo_step_interval_sec
        self._voice_enabled = cfg.voice_enabled

        self._step_index = 0
        self._entered_mono: float | None = None
        self._entered_wall: float | None = None
        self._timeout_alerted = False
        self._cycle_count = 0
        self._status: str = "idle"
        self._last_snapshot: RuleStateSnapshot | None = None

    def _detect_step_hit(self, detections: list[Detection], target_index: int) -> bool:
        expected = self._step_labels[target_index]
        return any(det.label == expected or det.state == expected for det in detections)

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        alerts: list[AlgoAlert] = []
        now_mono = snapshot.mono_ts
        now_wall = snapshot.wall_ts

        # 1) 首帧初始化进入起始步骤 A
        if self._entered_mono is None:
            self._entered_mono = now_mono
            self._entered_wall = now_wall
            self._status = "active"

        elapsed = max(0.0, now_mono - self._entered_mono)
        next_index = (self._step_index + 1) % len(_ACTION_STEP_IDS)

        # 2) 优先按算法检测标签推进；若开启演示步进且达到间隔，则自动推进下一步
        label_hit = self._detect_step_hit(snapshot.result.detections, next_index)
        demo_hit = self._demo_step_interval_sec > 0 and elapsed >= self._demo_step_interval_sec

        if label_hit or demo_hit:
            if self._step_index == len(_ACTION_STEP_IDS) - 1:
                # 完成一个完整 A -> E 周期，回到步骤 A 开始下一轮
                self._cycle_count += 1
                self._step_index = 0
                self._status = "active"
            else:
                self._step_index += 1
                self._status = "completed" if self._step_index == len(_ACTION_STEP_IDS) - 1 else "active"
            self._entered_mono = now_mono
            self._entered_wall = now_wall
            self._timeout_alerted = False
        elif self._status != "completed" and elapsed >= self._step_timeout_sec and not self._timeout_alerted:
            # 3) 当前步骤停留超时：标红状态并触发业务告警与可选语音提示
            self._timeout_alerted = True
            self._status = "fault"
            step_id = _ACTION_STEP_IDS[self._step_index]
            voice = (
                VoicePayload(
                    text_key="log.voice.rule_step_timeout",
                    text_params={
                        "stream": snapshot.stream_name or snapshot.stream_id,
                        "step": step_id,
                    },
                    priority="high",
                    dedup_key=f"{snapshot.stream_id}:action_seq:timeout:{step_id}",
                    cooldown_sec=max(5.0, self._step_timeout_sec),
                )
                if self._voice_enabled
                else None
            )
            alerts.append(
                AlgoAlert(
                    message_key="log.biz.rule_step_timeout",
                    message_params={
                        "step": step_id,
                        "seconds": f"{elapsed:.1f}",
                    },
                    level="WARNING",
                    detail={
                        "rule": "action_sequence",
                        "step_id": step_id,
                        "elapsed_sec": round(elapsed, 2),
                        "timeout_sec": self._step_timeout_sec,
                    },
                    voice=voice,
                )
            )

        current_id = _ACTION_STEP_IDS[self._step_index]
        visited = list(_ACTION_STEP_IDS[: self._step_index + 1])
        status_literal = (
            "fault" if self._status == "fault" else "completed" if self._status == "completed" else "active"
        )
        self._last_snapshot = RuleStateSnapshot(
            scope="single",
            owner_id=snapshot.stream_id,
            rule_name="action_sequence",
            rule_label_key="api.rule.action_sequence_label",
            stream_ids=[snapshot.stream_id],
            current_state=current_id,
            visited_states=visited,
            status=status_literal,
            entered_at=self._entered_wall if self._entered_wall is not None else now_wall,
            updated_at=now_wall,
            cycle_count=self._cycle_count,
        )
        return alerts

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._last_snapshot

    def reset(self) -> None:
        self._step_index = 0
        self._entered_mono = None
        self._entered_wall = None
        self._timeout_alerted = False
        self._cycle_count = 0
        self._status = "idle"
        self._last_snapshot = None


# 复杂分支 + 异常返工回退状态机（6 节点 / 2 分支 / 1 回退弧线），用于验证前端 DAG 布局与多状态机切换
QC_BRANCH_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec(id="A", label_key="api.fsm.qc_load", kind="start"),
        StateNodeSpec(id="B", label_key="api.fsm.qc_inspect", kind="normal"),
        StateNodeSpec(id="C1", label_key="api.fsm.qc_pack", kind="normal"),
        StateNodeSpec(id="C2", label_key="api.fsm.qc_rework", kind="normal"),
        StateNodeSpec(id="D1", label_key="api.fsm.qc_dispatch", kind="end"),
        StateNodeSpec(id="D2", label_key="api.fsm.qc_reject", kind="error"),
    ),
    transitions=(
        StateTransitionSpec(from_id="A", to_id="B", kind="forward"),
        StateTransitionSpec(from_id="B", to_id="C1", label_key="api.fsm.edge_pass", kind="branch"),
        StateTransitionSpec(from_id="B", to_id="C2", label_key="api.fsm.edge_defect", kind="branch"),
        StateTransitionSpec(from_id="C1", to_id="D1", kind="forward"),
        StateTransitionSpec(from_id="C2", to_id="B", label_key="api.fsm.edge_recheck", kind="rollback"),
        StateTransitionSpec(from_id="C2", to_id="D2", label_key="api.fsm.edge_scrap", kind="branch"),
    ),
)

# 演示模式下的三条典型工业轨迹：直通合格 / 返工复检回退后合格 / 不可修复剔除报废
_QC_DEMO_SCENARIOS: tuple[tuple[str, ...], ...] = (
    ("A", "B", "C1", "D1"),
    ("A", "B", "C2", "B", "C1", "D1"),
    ("A", "B", "C2", "D2"),
)


class QcBranchFlowParams(BaseModel):
    """质检分流与返工状态机参数（含条件分支与回退弧线）。"""

    demo_step_interval_sec: float = Field(
        default=2.5,
        ge=0.5,
        le=60.0,
        json_schema_extra=i18n_field_extra("api.rule.qc_demo_interval_title", "api.rule.qc_demo_interval_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class QcBranchFlowRule:
    """
    复杂分支与返工回退状态机测试规则（同时兼容 json / image 模式）：
    循环演进三条质检路径（直通合格、返工回退 B 复检、不良品剔除 D2 并触发异常告警），
    方便验证前端 DAG 分层布局、回退虚线弧、已走路径高亮及同流多状态机切换。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = QcBranchFlowParams.model_validate(params or {})
        self._step_interval = cfg.demo_step_interval_sec
        self._voice_enabled = cfg.voice_enabled

        self._scenario_idx = 0
        self._step_idx = 0
        self._entered_mono: float | None = None
        self._entered_wall: float | None = None
        self._cycle_count = 0
        self._last_snapshot: RuleStateSnapshot | None = None

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        alerts: list[AlgoAlert] = []
        now_mono = snapshot.mono_ts
        now_wall = snapshot.wall_ts

        if self._entered_mono is None:
            self._entered_mono = now_mono
            self._entered_wall = now_wall

        scenario = _QC_DEMO_SCENARIOS[self._scenario_idx]
        elapsed = max(0.0, now_mono - self._entered_mono)

        if elapsed >= self._step_interval:
            if self._step_idx >= len(scenario) - 1:
                # 当前轨迹结束，轮次 +1 并切换到下一条分支/回退演示轨迹
                self._cycle_count += 1
                self._scenario_idx = (self._scenario_idx + 1) % len(_QC_DEMO_SCENARIOS)
                self._step_idx = 0
                scenario = _QC_DEMO_SCENARIOS[self._scenario_idx]
            else:
                self._step_idx += 1
            self._entered_mono = now_mono
            self._entered_wall = now_wall

            # 进入 D2（不良品剔除）时产生业务告警与可选语音播报
            if scenario[self._step_idx] == "D2":
                voice = (
                    VoicePayload(
                        text_key="log.voice.rule_qc_scrap",
                        text_params={"stream": snapshot.stream_name or snapshot.stream_id},
                        priority="high",
                        dedup_key=f"{snapshot.stream_id}:qc_branch:scrap",
                        cooldown_sec=max(5.0, self._step_interval * 2),
                    )
                    if self._voice_enabled
                    else None
                )
                alerts.append(
                    AlgoAlert(
                        message_key="log.biz.rule_qc_scrap",
                        message_params={"cycle": self._cycle_count + 1},
                        level="WARNING",
                        detail={
                            "rule": "qc_branch_flow",
                            "state": "D2",
                            "cycle_count": self._cycle_count + 1,
                        },
                        voice=voice,
                    )
                )

        current_state = scenario[self._step_idx]
        visited = list(scenario[: self._step_idx + 1])
        status = "fault" if current_state == "D2" else "completed" if current_state == "D1" else "active"
        self._last_snapshot = RuleStateSnapshot(
            scope="single",
            owner_id=snapshot.stream_id,
            rule_name="qc_branch_flow",
            rule_label_key="api.rule.qc_branch_flow_label",
            stream_ids=[snapshot.stream_id],
            current_state=current_state,
            visited_states=visited,
            status=status,
            entered_at=self._entered_wall if self._entered_wall is not None else now_wall,
            updated_at=now_wall,
            cycle_count=self._cycle_count,
        )
        return alerts

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._last_snapshot

    def reset(self) -> None:
        self._scenario_idx = 0
        self._step_idx = 0
        self._entered_mono = None
        self._entered_wall = None
        self._cycle_count = 0
        self._last_snapshot = None
