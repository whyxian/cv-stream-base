from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, Detection, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot
from cv_stream_base.rules.state_machine import RuleStateSnapshot, StateMachineSpec, StateNodeSpec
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


class ConsecutiveAlertRule:
    """
    单流连续 N 帧 / 滑窗防抖告警规则：
    只有当单路流在连续 N 帧（或最近 M 帧中命中 K 帧）均检测到异常框时才触发告警，
    有效过滤工业场景中模型单帧误检带来的闪烁与误报。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = ConsecutiveAlertParams.model_validate(params or {})
        self._target_label = cfg.target_label.strip()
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
        return [
            AlgoAlert(
                message_key="log.biz.rule_consecutive_alert",
                message_params={
                    "label": matched.display_text,
                    "frames": self._counter.consecutive_hits or self._counter.window_hits,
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
        self._entered_mono = 0.0
        self._entered_wall = 0.0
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
        if self._entered_mono <= 0.0:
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
        elif elapsed >= self._step_timeout_sec and not self._timeout_alerted:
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
            entered_at=self._entered_wall,
            updated_at=now_wall,
            cycle_count=self._cycle_count,
        )
        return alerts

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._last_snapshot

    def reset(self) -> None:
        self._step_index = 0
        self._entered_mono = 0.0
        self._entered_wall = 0.0
        self._timeout_alerted = False
        self._cycle_count = 0
        self._status = "idle"
        self._last_snapshot = None
