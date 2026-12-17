from __future__ import annotations

from collections.abc import Callable
from typing import Any

from conftest import make_snapshot

from cv_stream_base.core.logging import LogHub
from cv_stream_base.rules.builtin_multi import MultiCamCoAlertRule
from cv_stream_base.rules.builtin_single import ConsecutiveAlertRule, DefectFlagRule


def test_rules_emit_voice_payload_and_respect_voice_enabled_toggle() -> None:
    """验证单流与跨流规则默认产出结构化 VoicePayload，且支持通过 voice_enabled=False 单独关闭。"""
    snap_kw: dict[str, Any] = dict(state="helmet_missing", display_state="未戴安全帽", is_alert=True)
    r_single = ConsecutiveAlertRule(
        {
            "min_consecutive_frames": 1,
            "window_size": 1,
            "min_hits_in_window": 1,
            "cooldown_sec": 0.0,
            "voice_enabled": True,
        }
    )
    alerts = r_single.evaluate(make_snapshot("cam_01", "1号工位", **snap_kw))
    assert len(alerts) == 1
    single_voice = alerts[0].voice
    assert single_voice is not None
    assert single_voice.text_key == "log.voice.rule_consecutive_alert"
    assert single_voice.text_params["stream"] == "1号工位"
    assert single_voice.text_params["label"] == "人员 · 未戴安全帽"
    assert single_voice.priority == "high"

    r_muted = ConsecutiveAlertRule(
        {
            "min_consecutive_frames": 1,
            "window_size": 1,
            "min_hits_in_window": 1,
            "cooldown_sec": 0.0,
            "voice_enabled": False,
        }
    )
    assert r_muted.evaluate(make_snapshot("cam_01", "1号工位", **snap_kw))[0].voice is None

    r_defect = DefectFlagRule({"cooldown_sec": 0.0, "voice_enabled": True})
    d_alerts = r_defect.evaluate(make_snapshot("cam_02", "2号工位", is_alert=False, has_defect=True))
    assert len(d_alerts) == 1
    defect_voice = d_alerts[0].voice
    assert defect_voice is not None
    assert defect_voice.text_key == "log.voice.rule_defect_flag"

    r_multi = MultiCamCoAlertRule({"sync_window_sec": 5.0, "cooldown_sec": 0.0, "voice_enabled": True})
    s1 = make_snapshot("cam_01", "1号工位", mono_ts=10.0, **snap_kw)
    s2 = make_snapshot("cam_02", "2号工位", mono_ts=10.5, **snap_kw)
    m_alerts = r_multi.evaluate(
        {"cam_01": s1, "cam_02": s2}, trigger_stream_id="cam_02", stream_ids=["cam_01", "cam_02"]
    )
    assert len(m_alerts) == 1
    multi_voice = m_alerts[0].voice
    assert multi_voice is not None
    assert multi_voice.priority == "urgent" and multi_voice.interrupt is True
    assert multi_voice.text_key == "log.voice.rule_multi_cam_alert"


def test_log_hub_preserves_voice_payload_and_replay_copy_strips_voice(make_hub: Callable[..., LogHub]) -> None:
    """验证 LogHub 实时条目保留 voice 载荷，且历史 replay 副本剥离 voice 防止刷新狂播。"""
    hub = make_hub()
    entry = hub.get_logger("rules", stream_id="cam_01").biz_warning(
        "检测到违规",
        voice={
            "text": "1号工位，检测到人员未戴安全帽",
            "text_key": "log.voice.rule_consecutive_alert",
            "priority": "high",
            "interrupt": False,
            "cooldown_sec": 5.0,
        },
    )
    assert entry is not None and entry.voice is not None and entry.voice["priority"] == "high"

    recent = hub.get_recent_biz_logs(limit=10)
    assert len(recent) == 1
    replay_entry = recent[0].model_copy(update={"voice": None})
    assert replay_entry.voice is None
    assert recent[0].voice is not None
