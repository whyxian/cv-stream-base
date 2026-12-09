from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, Detection, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot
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
        if not self._counter.record(matched is not None, now_mono=snapshot.mono_ts):
            return []

        assert matched is not None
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
