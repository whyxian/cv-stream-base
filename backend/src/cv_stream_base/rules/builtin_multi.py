from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from cv_stream_base.core.i18n import i18n_field_extra
from cv_stream_base.core.pipeline.models import AlgoAlert, VoicePayload
from cv_stream_base.rules.models import FrameInferenceSnapshot


class MultiCamCoAlertParams(BaseModel):
    """跨摄像头协同告警规则参数。"""

    sync_window_sec: float = Field(
        default=3.0,
        ge=0.1,
        le=60.0,
        json_schema_extra=i18n_field_extra("api.rule.sync_window_title", "api.rule.sync_window_desc"),
    )
    cooldown_sec: float = Field(
        default=15.0,
        ge=0.0,
        le=3600.0,
        json_schema_extra=i18n_field_extra("api.rule.cooldown_title", "api.rule.cooldown_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


def _snapshot_has_alert(snapshot: FrameInferenceSnapshot) -> bool:
    """判定单帧推理快照是否存在异常信号（兼容 JSON 检测框 is_alert 与图像模式 extra.has_alert）。"""
    if any(det.is_alert for det in snapshot.result.detections):
        return True
    return bool(snapshot.result.extra.get("has_alert") or snapshot.result.extra.get("has_defect"))


class MultiCamCoAlertRule:
    """
    跨摄像头联合判定示例规则：
    当配置的多路摄像头在 `sync_window_sec` 时间对齐窗口内均检测到异常信号时，
    输出一条跨流联合违规告警，并按 `cooldown_sec` 防止重复刷屏。
    """

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = MultiCamCoAlertParams.model_validate(params or {})
        self._sync_window_sec = cfg.sync_window_sec
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._last_trigger_mono = -1e18

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        if len(set(stream_ids)) < 2:
            return []

        # 1) 检查所有参与摄像头是否均已有推理快照，缺失任一路则暂不触发
        participants: list[FrameInferenceSnapshot] = []
        for sid in stream_ids:
            snap = snapshots.get(sid)
            if snap is None:
                return []
            participants.append(snap)

        # 2) 时间窗对齐：确保各路最新帧时间戳之差在 sync_window_sec 内，避免用过期历史帧误判
        timestamps = [s.mono_ts for s in participants]
        now_mono = max(timestamps)
        if (now_mono - min(timestamps)) > self._sync_window_sec:
            return []

        # 3) 联合逻辑判定：所有参与摄像头同时处于异常态且冷却已过，才触发跨流告警
        if not all(_snapshot_has_alert(s) for s in participants):
            return []

        if (now_mono - self._last_trigger_mono) < self._cooldown_sec:
            return []

        self._last_trigger_mono = now_mono
        stream_names = " + ".join(s.stream_name or s.stream_id for s in participants)
        voice = (
            VoicePayload(
                text_key="log.voice.rule_multi_cam_alert",
                text_params={"streams": stream_names},
                priority="urgent",
                interrupt=True,
                dedup_key=f"multi_cam:{','.join(sorted(stream_ids))}",
                cooldown_sec=max(5.0, self._cooldown_sec),
            )
            if self._voice_enabled
            else None
        )
        return [
            AlgoAlert(
                message_key="log.biz.rule_multi_cam_alert",
                message_params={"streams": stream_names},
                level="ERROR",
                detail={
                    "rule": "multi_cam_co_alert",
                    "trigger_stream_id": trigger_stream_id,
                    "stream_ids": list(stream_ids),
                    "frame_ids": {s.stream_id: s.frame_id for s in participants},
                },
                voice=voice,
                outcome="non_compliant",
            )
        ]

    def reset(self) -> None:
        self._last_trigger_mono = -1e18
