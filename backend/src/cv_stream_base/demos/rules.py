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


def _build_voice(enabled: bool, key: str, params: dict[str, Any], dedup: str, cooldown: float) -> VoicePayload | None:
    if not enabled:
        return None
    return VoicePayload(
        text_key=key,
        text_params=params,
        priority="high",
        dedup_key=dedup,
        cooldown_sec=cooldown,
    )


def _has_fault(snapshot: FrameInferenceSnapshot) -> bool:
    if bool(snapshot.result.extra.get("has_alert") or snapshot.result.extra.get("has_defect")):
        return True
    return any(
        d.state in ("helmet_missing", "hv_zone_intrusion") or d.label == "eol_reject"
        for d in snapshot.result.detections
    )


def _extract_roi_polygon(snapshot: FrameInferenceSnapshot) -> np.ndarray | None:
    polys = snapshot.result.extra.get("roi_polygons")
    if not isinstance(polys, list) or not polys:
        return None
    first = polys[0]
    raw_pts = first.get("points") if isinstance(first, dict) else None
    if not isinstance(raw_pts, list) or len(raw_pts) < 3:
        return None
    pts = [(float(p[0]), float(p[1])) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(pts) < 3:
        return None
    max_coord = max(max(abs(x), abs(y)) for x, y in pts)
    if max_coord > 1.05 and snapshot.frame is not None and hasattr(snapshot.frame, "shape"):
        h, w = snapshot.frame.shape[:2]
        if w > 0 and h > 0:
            pts = [(x / float(w), y / float(h)) for x, y in pts]
    return np.array(pts, dtype=np.float32)


def _is_point_inside(poly: np.ndarray, cx: float, cy: float) -> bool:
    return cv2.pointPolygonTest(poly, (float(cx), float(cy)), False) >= 0


# =====================================================================
# 1. 单流规则：高压区多帧历史轨迹越线与置信度平滑（pack_zone_crossing）
# =====================================================================


@dataclass(frozen=True, slots=True)
class _TrackSample:
    mono_ts: float
    cx: float
    cy: float
    score: float
    inside: bool


class PackZoneCrossingParams(BaseModel):
    """高压禁区多帧历史轨迹越线规则参数。"""

    history_frames: int = Field(
        default=12,
        ge=4,
        le=60,
        json_schema_extra=i18n_field_extra("api.rule.pack_traj_history_title", "api.rule.pack_traj_history_desc"),
    )
    confirm_inside_frames: int = Field(
        default=3,
        ge=1,
        le=15,
        json_schema_extra=i18n_field_extra("api.rule.pack_traj_inside_title", "api.rule.pack_traj_inside_desc"),
    )
    min_avg_score: float = Field(
        default=0.75,
        ge=0.1,
        le=1.0,
        json_schema_extra=i18n_field_extra("api.rule.pack_traj_score_title", "api.rule.pack_traj_score_desc"),
    )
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


class PackZoneCrossingRule:
    """缓存最近 N 帧轻量化目标质心轨迹，确认「区外 -> 区内」越线方向与多帧平均置信度。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = PackZoneCrossingParams.model_validate(params or {})
        self._history: deque[_TrackSample] = deque(maxlen=cfg.history_frames)
        self._confirm_inside = cfg.confirm_inside_frames
        self._min_avg_score = cfg.min_avg_score
        self._cooldown_sec = cfg.cooldown_sec
        self._voice_enabled = cfg.voice_enabled
        self._last_trigger_mono = -1e18

    def evaluate(self, snapshot: FrameInferenceSnapshot) -> list[AlgoAlert]:
        if not snapshot.result.detections:
            self._history.clear()
            return []
        if self._history and (snapshot.mono_ts - self._history[-1].mono_ts) > 10.0:
            self._history.clear()

        poly = _extract_roi_polygon(snapshot)
        if poly is None:
            return []
        det = max(snapshot.result.detections, key=lambda d: d.score)
        x1, y1, x2, y2 = det.bbox
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if snapshot.frame is not None and hasattr(snapshot.frame, "shape"):
            h, w = snapshot.frame.shape[:2]
            if w > 0 and h > 0 and max(abs(cx), abs(cy)) > 1.05:
                cx, cy = cx / float(w), cy / float(h)

        self._history.append(_TrackSample(snapshot.mono_ts, cx, cy, det.score, _is_point_inside(poly, cx, cy)))
        if len(self._history) < self._confirm_inside + 1:
            return []
        hist = list(self._history)
        recent = hist[-self._confirm_inside :]
        prior = hist[: -self._confirm_inside]
        if not all(s.inside for s in recent):
            return []
        outside_count = sum(1 for s in prior if not s.inside)
        if outside_count < 1:
            return []
        avg_score = sum(s.score for s in recent) / len(recent)
        if avg_score < self._min_avg_score:
            return []
        if (snapshot.mono_ts - self._last_trigger_mono) < self._cooldown_sec:
            return []

        self._last_trigger_mono = snapshot.mono_ts
        displacement = math.hypot(recent[-1].cx - prior[0].cx, recent[-1].cy - prior[0].cy)
        voice = _build_voice(
            self._voice_enabled,
            "log.voice.pack_zone_crossing",
            {"stream": snapshot.stream_name or snapshot.stream_id},
            f"{snapshot.stream_id}:pack_zone_crossing",
            max(3.0, self._cooldown_sec),
        )
        return [
            AlgoAlert(
                message_key="log.biz.pack_zone_crossing",
                message_params={
                    "frames": len(hist),
                    "confidence": f"{avg_score:.0%}",
                    "displacement": f"{displacement:.2f}",
                },
                level="WARNING",
                detail={
                    "rule": "pack_zone_crossing",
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


# =====================================================================
# 2. 单流规则（2.0）：多帧时序异步 VLM 复核（pack_temporal_vlm_verify）
# =====================================================================


class PackTemporalVlmVerifyParams(BaseModel):
    """单流多帧时序异步 VLM 二次复核规则参数。"""

    verify_service_id: str = Field(default="svc_vlm_anomaly_verify", min_length=1, max_length=64)
    window_frames: int = Field(default=3, ge=2, le=12)
    cooldown_sec: float = Field(default=6.0, ge=0.0, le=3600.0)
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class PackTemporalVlmVerifyRule:
    """一阶段初筛命中异常后攒齐最近 N 帧，异步提交二阶段 VLM 复核服务，不阻塞实时推流。"""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = PackTemporalVlmVerifyParams.model_validate(params or {})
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
        dedup = f"{snapshot.stream_id}:pack_temporal_vlm_verify"

        def _on_verified(res: AlgoResult) -> list[AlgoAlert] | None:
            if not bool(res.extra.get("verified", False)):
                return None
            batch_size = int(res.extra.get("batch_size", len(packets)))
            voice = _build_voice(
                voice_enabled,
                "log.voice.pack_temporal_vlm_confirmed",
                {"stream": stream_label, "frames": batch_size},
                dedup,
                cooldown,
            )
            return [
                AlgoAlert(
                    message_key="log.biz.pack_temporal_vlm_confirmed",
                    message_params={"frames": batch_size, "service": verify_service_id},
                    level="WARNING",
                    detail={
                        "rule": "pack_temporal_vlm_verify",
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


# =====================================================================
# 3. 跨流规则基类与两大状态机（同工位双视角 & 整线五路串联接力）
# =====================================================================

PACK_LINE_RELAY_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec("S1", "api.fsm.pack_s1", "start"),
        StateNodeSpec("S2", "api.fsm.pack_s2", "normal"),
        StateNodeSpec("S3", "api.fsm.pack_s3", "normal"),
        StateNodeSpec("S4", "api.fsm.pack_s4", "normal"),
        StateNodeSpec("DONE", "api.fsm.pack_done", "end"),
        StateNodeSpec("F1", "api.fsm.pack_fault", "error"),
    ),
    transitions=(
        StateTransitionSpec("S1", "S2", "api.fsm.pack_edge_s1_s2"),
        StateTransitionSpec("S2", "S3", "api.fsm.pack_edge_s2_s3"),
        StateTransitionSpec("S3", "S4", "api.fsm.pack_edge_s3_s4"),
        StateTransitionSpec("S4", "DONE", "api.fsm.pack_edge_pass"),
        StateTransitionSpec("S1", "F1", "api.fsm.pack_edge_reject", kind="branch"),
        StateTransitionSpec("S2", "F1", "api.fsm.pack_edge_reject", kind="branch"),
        StateTransitionSpec("S3", "F1", "api.fsm.pack_edge_reject", kind="branch"),
        StateTransitionSpec("S4", "F1", "api.fsm.pack_edge_reject", kind="branch"),
        StateTransitionSpec("DONE", "S1", "api.fsm.pack_edge_reset", kind="rollback"),
        StateTransitionSpec("F1", "S1", "api.fsm.pack_edge_reset", kind="rollback"),
    ),
)

PACK_STATION_DUAL_STATE_MACHINE = StateMachineSpec(
    nodes=(
        StateNodeSpec("D1", "api.fsm.pack_dual_d1", "start"),
        StateNodeSpec("D2", "api.fsm.pack_dual_d2", "normal"),
        StateNodeSpec("D_OK", "api.fsm.pack_dual_ok", "end"),
        StateNodeSpec("D_HOLD", "api.fsm.pack_dual_hold", "error"),
    ),
    transitions=(
        StateTransitionSpec("D1", "D2", "api.fsm.pack_dual_entry"),
        StateTransitionSpec("D2", "D_OK", "api.fsm.pack_dual_pass"),
        StateTransitionSpec("D1", "D_HOLD", "api.fsm.pack_dual_edge_hold", kind="branch"),
        StateTransitionSpec("D2", "D_HOLD", "api.fsm.pack_dual_edge_hold", kind="branch"),
        StateTransitionSpec("D_OK", "D1", "api.fsm.pack_edge_reset", kind="rollback"),
        StateTransitionSpec("D_HOLD", "D1", "api.fsm.pack_edge_reset", kind="rollback"),
    ),
)


class PackStageFsmParams(BaseModel):
    """跨摄像头工位接力状态机通用参数。"""

    min_stage_sec: float = Field(
        default=1.5,
        ge=0.2,
        le=30.0,
        json_schema_extra=i18n_field_extra("api.rule.pack_relay_min_sec_title", "api.rule.pack_relay_min_sec_desc"),
    )
    stage_timeout_sec: float = Field(
        default=12.0,
        ge=1.0,
        le=300.0,
        json_schema_extra=i18n_field_extra("api.rule.pack_relay_timeout_title", "api.rule.pack_relay_timeout_desc"),
    )
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class _BasePackMultiFsmRule:
    rule_name: str
    label_key: str
    initial_state: str
    fault_state: str
    done_state: str
    stage_order: tuple[str, ...]

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = PackStageFsmParams.model_validate(params or {})
        self._min_stage_sec = cfg.min_stage_sec
        self._stage_timeout_sec = cfg.stage_timeout_sec
        self._voice_enabled = cfg.voice_enabled
        self._state = self.initial_state
        self._visited: list[str] = [self.initial_state]
        self._entered_mono = 0.0
        self._entered_wall = 0.0
        self._cycle_count = 0
        self._snapshot: RuleStateSnapshot | None = None

    def get_state_snapshot(self) -> RuleStateSnapshot | None:
        return self._snapshot

    def _emit_snapshot(self, stream_ids: list[str], wall_ts: float, detail_key: str = "") -> None:
        status: Literal["idle", "active", "completed", "fault"] = "active"
        if self._state == self.done_state:
            status = "completed"
        elif self._state == self.fault_state:
            status = "fault"
        self._snapshot = RuleStateSnapshot(
            scope="multi",
            owner_id="",
            rule_name=self.rule_name,
            rule_label_key=self.label_key,
            stream_ids=list(stream_ids),
            current_state=self._state,
            visited_states=list(self._visited),
            status=status,
            entered_at=self._entered_wall or wall_ts,
            updated_at=wall_ts,
            cycle_count=self._cycle_count,
            detail="",
            detail_key=detail_key or None,
        )

    def _transition(self, target: str, mono_ts: float, wall_ts: float) -> None:
        self._state = target
        if target == self.initial_state:
            self._visited = [target]
        elif target not in self._visited:
            self._visited.append(target)
        self._entered_mono = mono_ts
        self._entered_wall = wall_ts

    def reset(self) -> None:
        self._state = self.initial_state
        self._visited = [self.initial_state]
        self._entered_mono = 0.0
        self._entered_wall = 0.0
        self._cycle_count = 0
        self._snapshot = None


class PackLineRelayFsmRule(_BasePackMultiFsmRule):
    """跨工位整线接力状态机（S1 安全准入 -> S2 激光焊缝 -> S3 模组 SOP -> S4 EOL 终检 -> DONE/F1）。"""

    rule_name = "pack_line_relay_fsm"
    label_key = "api.rule.pack_line_relay_label"
    initial_state = "S1"
    fault_state = "F1"
    done_state = "DONE"
    stage_order = ("S1", "S2", "S3", "S4")

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        trig = snapshots.get(trigger_stream_id)
        if trig is None or not stream_ids:
            return []
        mono_ts, wall_ts = trig.mono_ts, trig.wall_ts
        if self._entered_mono <= 0.0:
            self._entered_mono, self._entered_wall = mono_ts, wall_ts
        dwell = max(0.0, mono_ts - self._entered_mono)
        alerts: list[AlgoAlert] = []

        if self._state in (self.done_state, self.fault_state):
            if dwell >= self._min_stage_sec:
                self._transition(self.initial_state, mono_ts, wall_ts)
            self._emit_snapshot(stream_ids, wall_ts)
            return alerts

        idx = self.stage_order.index(self._state)
        stage_cam = stream_ids[min(idx, len(stream_ids) - 1)]
        stage_snap = snapshots.get(stage_cam)

        if (stage_snap is not None and _has_fault(stage_snap)) or dwell >= self._stage_timeout_sec:
            failed_stage = self._state
            self._transition(self.fault_state, mono_ts, wall_ts)
            voice = _build_voice(
                self._voice_enabled,
                "log.voice.pack_line_relay_fault",
                {"stage": failed_stage},
                f"pack_line_relay:{failed_stage}",
                5.0,
            )
            alerts.append(
                AlgoAlert(
                    message_key="log.biz.pack_line_relay_fault",
                    message_params={"stage": failed_stage, "seconds": f"{dwell:.1f}"},
                    level="WARNING",
                    detail={"rule": self.rule_name, "stage": failed_stage, "dwell_sec": round(dwell, 2)},
                    voice=voice,
                    outcome="non_compliant",
                )
            )
        elif stage_snap is not None and dwell >= self._min_stage_sec:
            if idx < len(self.stage_order) - 1:
                self._transition(self.stage_order[idx + 1], mono_ts, wall_ts)
            else:
                self._cycle_count += 1
                self._transition(self.done_state, mono_ts, wall_ts)
                alerts.append(
                    AlgoAlert(
                        message_key="log.biz.pack_line_relay_done",
                        message_params={"cycle": self._cycle_count},
                        level="INFO",
                        detail={"rule": self.rule_name, "cycle": self._cycle_count},
                        outcome="compliant",
                    )
                )

        self._emit_snapshot(stream_ids, wall_ts)
        return alerts


class PackStationDualFsmRule(_BasePackMultiFsmRule):
    """同工位双视角质检状态机（主视角安全准入 -> 侧视角焊缝复核 -> 放行/拦截）。"""

    rule_name = "pack_station_dual_fsm"
    label_key = "api.rule.pack_dual_fsm_label"
    initial_state = "D1"
    fault_state = "D_HOLD"
    done_state = "D_OK"
    stage_order = ("D1", "D2")

    def evaluate(
        self,
        snapshots: dict[str, FrameInferenceSnapshot],
        *,
        trigger_stream_id: str,
        stream_ids: list[str],
    ) -> list[AlgoAlert]:
        trig = snapshots.get(trigger_stream_id)
        if trig is None or len(stream_ids) < 2:
            return []
        mono_ts, wall_ts = trig.mono_ts, trig.wall_ts
        if self._entered_mono <= 0.0:
            self._entered_mono, self._entered_wall = mono_ts, wall_ts
        dwell = max(0.0, mono_ts - self._entered_mono)
        alerts: list[AlgoAlert] = []

        if self._state in (self.done_state, self.fault_state):
            if dwell >= self._min_stage_sec:
                self._transition(self.initial_state, mono_ts, wall_ts)
            self._emit_snapshot(stream_ids, wall_ts)
            return alerts

        stage_cam = stream_ids[0] if self._state == "D1" else stream_ids[1]
        stage_snap = snapshots.get(stage_cam)
        if (stage_snap is not None and _has_fault(stage_snap)) or dwell >= self._stage_timeout_sec:
            reason = "timeout" if dwell >= self._stage_timeout_sec else "defect_or_alert"
            self._transition(self.fault_state, mono_ts, wall_ts)
            voice = _build_voice(
                self._voice_enabled,
                "log.voice.pack_dual_fsm_hold",
                {},
                "pack_station_dual_fsm:hold",
                5.0,
            )
            alerts.append(
                AlgoAlert(
                    message_key="log.biz.pack_dual_fsm_hold",
                    message_params={"reason": reason, "seconds": f"{dwell:.1f}"},
                    level="WARNING",
                    detail={"rule": self.rule_name, "reason": reason, "dwell_sec": round(dwell, 2)},
                    voice=voice,
                    outcome="non_compliant",
                )
            )
        elif stage_snap is not None and dwell >= self._min_stage_sec:
            if self._state == "D1":
                self._transition("D2", mono_ts, wall_ts)
            else:
                self._cycle_count += 1
                self._transition(self.done_state, mono_ts, wall_ts)
                alerts.append(
                    AlgoAlert(
                        message_key="log.biz.pack_dual_fsm_ok",
                        message_params={"cycle": self._cycle_count},
                        level="INFO",
                        detail={"rule": self.rule_name, "cycle": self._cycle_count},
                        outcome="compliant",
                    )
                )

        self._emit_snapshot(stream_ids, wall_ts)
        return alerts


# =====================================================================
# 4. 跨流规则（2.0）：双目同步帧异步 VLM 联合复核（pack_dual_view_vlm_verify）
# =====================================================================


class PackDualViewVlmVerifyParams(BaseModel):
    """双目同步帧异步联合 VLM 复核规则参数。"""

    verify_service_id: str = Field(default="svc_vlm_anomaly_verify", min_length=1, max_length=64)
    sync_window_sec: float = Field(default=3.0, gt=0.0, le=60.0)
    cooldown_sec: float = Field(default=6.0, ge=0.0, le=3600.0)
    voice_enabled: bool = Field(
        default=True,
        json_schema_extra=i18n_field_extra("api.rule.voice_enabled_title", "api.rule.voice_enabled_desc"),
    )


class PackDualViewVlmVerifyRule:
    """
    声明 `requires_frame = True`，RuleCoordinator 会为其保留各路最新原始帧引用。
    当参与摄像头在时间窗内凑齐同期帧且触发异常信号时，异步批量送入 VLM 服务联合复核。
    """

    requires_frame = True

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        cfg = PackDualViewVlmVerifyParams.model_validate(params or {})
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
        trig = snapshots.get(trigger_stream_id)
        if trig is None or not trig.result.detections:
            return []
        if (trig.mono_ts - self._last_submit_mono) < self._cooldown_sec:
            return []

        ready_packets: list[FramePacket] = []
        for sid in stream_ids:
            snap = snapshots.get(sid)
            if snap is None or snap.frame is None:
                return []
            if abs(trig.mono_ts - snap.mono_ts) > self._sync_window_sec:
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

        self._last_submit_mono = trig.mono_ts
        verify_service_id = self._verify_service_id
        voice_enabled = self._voice_enabled
        cooldown = max(3.0, self._cooldown_sec)
        dedup = f"pack_dual_vlm:{','.join(sorted(stream_ids))}"

        def _on_verified(res: AlgoResult) -> list[AlgoAlert] | None:
            if not bool(res.extra.get("verified", False)):
                return None
            batch_size = int(res.extra.get("batch_size", len(ready_packets)))
            voice = _build_voice(
                voice_enabled,
                "log.voice.pack_dual_vlm_confirmed",
                {"count": batch_size},
                dedup,
                cooldown,
            )
            return [
                AlgoAlert(
                    message_key="log.biz.pack_dual_vlm_confirmed",
                    message_params={"count": batch_size, "service": verify_service_id},
                    level="WARNING",
                    detail={
                        "rule": "pack_dual_view_vlm_verify",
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


DEMO_SINGLE_RULE_SPECS: dict[str, RuleSpec] = {
    "pack_zone_crossing": RuleSpec(
        name="pack_zone_crossing",
        scope="single",
        label_key="api.rule.pack_zone_crossing_label",
        description_key="api.rule.pack_zone_crossing_desc",
        params_model=PackZoneCrossingParams,
        factory=lambda params: PackZoneCrossingRule(params),
        supported_modes=("json",),
    ),
    "pack_temporal_vlm_verify": RuleSpec(
        name="pack_temporal_vlm_verify",
        scope="single",
        label_key="api.rule.pack_temporal_vlm_label",
        description_key="api.rule.pack_temporal_vlm_desc",
        params_model=PackTemporalVlmVerifyParams,
        factory=lambda params: PackTemporalVlmVerifyRule(params),
        supported_modes=("json", "image"),
    ),
}

DEMO_MULTI_RULE_SPECS: dict[str, RuleSpec] = {
    "pack_line_relay_fsm": RuleSpec(
        name="pack_line_relay_fsm",
        scope="multi",
        label_key="api.rule.pack_line_relay_label",
        description_key="api.rule.pack_line_relay_desc",
        params_model=PackStageFsmParams,
        factory=lambda params: PackLineRelayFsmRule(params),
        supported_modes=("json", "image"),
        state_machine=PACK_LINE_RELAY_STATE_MACHINE,
    ),
    "pack_station_dual_fsm": RuleSpec(
        name="pack_station_dual_fsm",
        scope="multi",
        label_key="api.rule.pack_dual_fsm_label",
        description_key="api.rule.pack_dual_fsm_desc",
        params_model=PackStageFsmParams,
        factory=lambda params: PackStationDualFsmRule(params),
        supported_modes=("json", "image"),
        state_machine=PACK_STATION_DUAL_STATE_MACHINE,
    ),
    "pack_dual_view_vlm_verify": RuleSpec(
        name="pack_dual_view_vlm_verify",
        scope="multi",
        label_key="api.rule.pack_dual_vlm_label",
        description_key="api.rule.pack_dual_vlm_desc",
        params_model=PackDualViewVlmVerifyParams,
        factory=lambda params: PackDualViewVlmVerifyRule(params),
        supported_modes=("json", "image"),
    ),
}
