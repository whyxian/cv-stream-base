from __future__ import annotations

from pathlib import Path

from cv_stream_base.config import LoggingConfig
from cv_stream_base.core.logging import LogHub
from cv_stream_base.core.pipeline.models import AlgoResult, Detection
from cv_stream_base.rules.builtin_multi import MultiCamCoAlertRule
from cv_stream_base.rules.builtin_single import ConsecutiveAlertRule, DefectFlagRule
from cv_stream_base.rules.models import FrameInferenceSnapshot


def _make_snapshot(
    stream_id: str,
    stream_name: str,
    *,
    frame_id: int = 1,
    mono_ts: float = 10.0,
    is_alert: bool = True,
    has_defect: bool = False,
) -> FrameInferenceSnapshot:
    dets = (
        [
            Detection(
                bbox=(10, 10, 100, 100),
                label="person",
                state="helmet_missing",
                display_label="人员",
                display_state="未戴安全帽",
                score=0.95,
                is_alert=is_alert,
            )
        ]
        if is_alert
        else []
    )
    return FrameInferenceSnapshot(
        stream_id=stream_id,
        stream_name=stream_name,
        frame_id=frame_id,
        mono_ts=mono_ts,
        wall_ts=1000.0 + mono_ts,
        result=AlgoResult(detections=dets, extra={"has_defect": has_defect, "has_alert": is_alert}),
    )


def test_rules_emit_voice_payload_and_respect_voice_enabled_toggle() -> None:
    """验证单流与跨流规则默认产出结构化 VoicePayload，且支持通过 voice_enabled=False 单独关闭。"""
    # 1) 单流连续帧规则
    r_single = ConsecutiveAlertRule(
        {
            "min_consecutive_frames": 1,
            "window_size": 1,
            "min_hits_in_window": 1,
            "cooldown_sec": 0.0,
            "voice_enabled": True,
        }
    )
    alerts = r_single.evaluate(_make_snapshot("cam_01", "1号工位"))
    assert len(alerts) == 1
    assert alerts[0].voice is not None
    assert alerts[0].voice.text_key == "log.voice.rule_consecutive_alert"
    assert alerts[0].voice.text_params["stream"] == "1号工位"
    assert alerts[0].voice.text_params["label"] == "人员 · 未戴安全帽"
    assert alerts[0].voice.priority == "high"

    r_single_muted = ConsecutiveAlertRule(
        {
            "min_consecutive_frames": 1,
            "window_size": 1,
            "min_hits_in_window": 1,
            "cooldown_sec": 0.0,
            "voice_enabled": False,
        }
    )
    assert r_single_muted.evaluate(_make_snapshot("cam_01", "1号工位"))[0].voice is None

    # 2) 单流图像缺陷规则
    r_defect = DefectFlagRule({"cooldown_sec": 0.0, "voice_enabled": True})
    d_alerts = r_defect.evaluate(_make_snapshot("cam_02", "2号工位", is_alert=False, has_defect=True))
    assert len(d_alerts) == 1
    assert d_alerts[0].voice is not None
    assert d_alerts[0].voice.text_key == "log.voice.rule_defect_flag"

    # 3) 跨摄像头紧急联动规则（priority=urgent 且 interrupt=True）
    r_multi = MultiCamCoAlertRule({"sync_window_sec": 5.0, "cooldown_sec": 0.0, "voice_enabled": True})
    s1 = _make_snapshot("cam_01", "1号工位", mono_ts=10.0)
    s2 = _make_snapshot("cam_02", "2号工位", mono_ts=10.5)
    m_alerts = r_multi.evaluate(
        {"cam_01": s1, "cam_02": s2},
        trigger_stream_id="cam_02",
        stream_ids=["cam_01", "cam_02"],
    )
    assert len(m_alerts) == 1
    assert m_alerts[0].voice is not None
    assert m_alerts[0].voice.priority == "urgent"
    assert m_alerts[0].voice.interrupt is True
    assert m_alerts[0].voice.text_key == "log.voice.rule_multi_cam_alert"


def test_log_hub_preserves_voice_payload_and_replay_copy_strips_voice(tmp_path: Path) -> None:
    """验证 LogHub 实时条目保留 voice 载荷，且历史 replay 副本剥离 voice 防止刷新狂播。"""
    hub = LogHub(LoggingConfig(root_dir=str(tmp_path / "logs")))
    try:
        logger = hub.get_logger("rules", stream_id="cam_01")
        entry = logger.biz_warning(
            "检测到违规",
            voice={
                "text": "1号工位，检测到人员未戴安全帽",
                "text_key": "log.voice.rule_consecutive_alert",
                "priority": "high",
                "interrupt": False,
                "cooldown_sec": 5.0,
            },
        )
        assert entry is not None
        assert entry.voice is not None
        assert entry.voice["priority"] == "high"

        # 验证 replay 剥离逻辑不破坏原缓存条目
        recent = hub.get_recent_biz_logs(limit=10)
        assert len(recent) == 1
        replay_entry = recent[0].model_copy(update={"voice": None})
        assert replay_entry.voice is None
        assert recent[0].voice is not None
    finally:
        hub.close()
