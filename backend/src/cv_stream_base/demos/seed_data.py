from __future__ import annotations

import random
from datetime import datetime, timedelta

from cv_stream_base.core.storage.database import AppDatabase
from cv_stream_base.core.storage.shifts import DEFAULT_STATION_KEY, ShiftSlot, StationShiftsConfig

_DEMO_SHIFT_CONFIGS: list[StationShiftsConfig] = [
    StationShiftsConfig(
        station_id=DEFAULT_STATION_KEY,
        shifts=[ShiftSlot(shift_id="all_day", name="全天", start_time="00:00", end_time="24:00")],
    ),
    StationShiftsConfig(
        station_id="PACK_S1_INFEED",
        shifts=[
            ShiftSlot(shift_id="day", name="白班", start_time="08:00", end_time="20:00"),
            ShiftSlot(shift_id="night", name="夜班", start_time="20:00", end_time="08:00"),
        ],
    ),
    StationShiftsConfig(
        station_id="PACK_S2_TORQUE",
        shifts=[
            ShiftSlot(shift_id="morning", name="早班", start_time="06:00", end_time="14:00"),
            ShiftSlot(shift_id="afternoon", name="中班", start_time="14:00", end_time="22:00"),
            ShiftSlot(shift_id="night", name="晚班", start_time="22:00", end_time="06:00"),
        ],
    ),
]

_DEMO_SOURCES: tuple[dict[str, object], ...] = (
    {
        "station_id": "PACK_S1_INFEED",
        "stream_id": "cam_01",
        "base_compliance": 0.91,
        "daily_range": (6, 10),
        "compliant": ("S1 上料主视角：高压区作业员劳保规范", "S1 上料主视角：连续周期无闯入告警"),
        "non_compliant": (
            ("连续 3 帧确认异常：作业员 · 未戴绝缘帽", "helmet_missing"),
            ("轨迹越线闯入高压禁区", "pack_zone_crossing"),
        ),
        "hours": (1, 3, 9, 11, 14, 17, 21, 23),
        "event_type": "consecutive_alert",
    },
    {
        "station_id": "PACK_S1_INFEED",
        "stream_id": "cam_02",
        "base_compliance": 0.87,
        "daily_range": (5, 9),
        "compliant": ("S1 焊缝侧视角：激光焊缝检测合格", "S1 双视角状态机复核放行"),
        "non_compliant": (
            ("激光焊缝检出气孔缺陷（image 模式标注）", "cell_weld_defect"),
            ("S1 双视角协同拦截：cam_01 + cam_02 同步异常", "pack_station_dual_fsm"),
        ),
        "hours": (2, 4, 8, 10, 15, 18, 20, 22),
        "event_type": "defect_flag",
    },
    {
        "station_id": "PACK_S2_TORQUE",
        "stream_id": "cam_03",
        "base_compliance": 0.89,
        "daily_range": (7, 11),
        "compliant": ("S2 模组紧固完成 5 步标准 SOP，记为合规", "S2 终拧扭矩复核达标放行"),
        "non_compliant": (
            ("SOP 步骤 C（螺栓初拧）超时停滞", "step_timeout"),
            ("模组装配节拍异常拦截", "sop_stall"),
        ),
        "hours": (0, 7, 9, 12, 15, 17, 19, 23),
        "event_type": "action_sequence",
    },
    {
        "station_id": "PACK_S3_EOL",
        "stream_id": "cam_04",
        "base_compliance": 0.93,
        "daily_range": (6, 10),
        "compliant": ("S3 EOL 终检合格直通放行", "S3 返工复检通过并放行"),
        "non_compliant": (
            ("EOL 终检判定不良品并剔除", "eol_reject"),
            ("连续返工未通过，触发人工复核", "rework_hold"),
        ),
        "hours": (8, 10, 12, 14, 16, 18, 20),
        "event_type": "qc_branch_flow",
    },
    {
        "station_id": "PACK_S4_HV_BAY",
        "stream_id": "cam_05",
        "base_compliance": 0.90,
        "daily_range": (4, 8),
        "compliant": ("S4 高压作业区 VLM 复核未见违规", "S4 绝缘防护抽检合格"),
        "non_compliant": (
            ("二阶段 VLM 时序复核确认异常（3 帧打包）", "pack_temporal_vlm_verify"),
            ("高压区违规停留触发异步复核拦截", "hv_bay_violation"),
        ),
        "hours": (8, 11, 13, 16, 19, 22),
        "event_type": "pack_temporal_vlm_verify",
    },
    {
        "station_id": "PACK_S5_STEREO",
        "stream_id": "cam_06",
        "base_compliance": 0.88,
        "daily_range": (4, 7),
        "compliant": ("S5 双目复核台左/右视角联合校验合格", "S5 同期帧比对无结构异常"),
        "non_compliant": (("二阶段双视角 VLM 联合复核确认异常（cam_06 + cam_07）", "pack_dual_view_vlm_verify"),),
        "hours": (9, 12, 15, 18, 21),
        "event_type": "pack_dual_view_vlm_verify",
    },
    {
        "station_id": "PACK_S5_STEREO",
        "stream_id": "cam_07",
        "base_compliance": 0.92,
        "daily_range": (3, 6),
        "compliant": ("S5 双目右视角常规巡检合格",),
        "non_compliant": (("S5 右视角异常检出并触发联合复核", "stereo_right_alert"),),
        "hours": (10, 14, 17, 20),
        "event_type": "consecutive_alert",
    },
    {
        "station_id": "PACK_S6_AGV",
        "stream_id": "cam_08",
        "base_compliance": 0.94,
        "daily_range": (4, 7),
        "compliant": ("S6 AGV 通道畅通无越线闯入",),
        "non_compliant": (("AGV 通道多帧轨迹越线告警", "pack_zone_crossing"),),
        "hours": (8, 11, 15, 19),
        "event_type": "pack_zone_crossing",
    },
    {
        "station_id": "PACK_S7_OUTBOUND",
        "stream_id": "cam_09",
        "base_compliance": 0.95,
        "daily_range": (5, 8),
        "compliant": ("S7 总装整线接力完成，电池包合规出库",),
        "non_compliant": (("整线接力在终检收口阶段异常拦截", "pack_line_relay_fsm"),),
        "hours": (9, 13, 16, 20, 22),
        "event_type": "pack_line_relay_fsm",
    },
)


def _has_existing_stats_events(db: AppDatabase) -> bool:
    row = (
        db._get_read_conn()
        .execute(  # noqa: SLF001 - Demo 播种器需快速探测是否存在历史统计行
            "SELECT 1 FROM events WHERE outcome IS NOT NULL LIMIT 1"
        )
        .fetchone()
    )
    return row is not None


def seed_demo_data_if_needed(db: AppDatabase, *, days: int = 14) -> dict[str, int]:
    """
    幂等播种动力电池包产线 Demo 默认班次与近 N 天历史统计数据：
    - 覆盖全部 7 大工位与 9 路摄像头；
    - 仅在 `shift_configs` 仅剩 `_default` 时写入两班倒/三班倒示例；
    - 仅在 `events` 尚无任何 `outcome IS NOT NULL` 行时播种模拟数据（标记 `detail.demo_seed=true`）。
    """
    result = {"shifts_seeded": 0, "events_seeded": 0}
    existing_shifts = db.list_shift_configs()
    if len(existing_shifts) == 1 and existing_shifts[0].station_id == DEFAULT_STATION_KEY:
        db.replace_shift_configs(_DEMO_SHIFT_CONFIGS)
        result["shifts_seeded"] = len(_DEMO_SHIFT_CONFIGS)

    if _has_existing_stats_events(db):
        return result

    rng = random.Random(20261231)  # noqa: S311 - 仅用于生成可复现的演示统计数据，非安全用途
    now = datetime.now().astimezone()
    today_date = now.date()
    inserted = 0

    for day_offset in range(max(1, days) - 1, -1, -1):
        day = today_date - timedelta(days=day_offset)
        trend_boost = 0.04 * (1.0 - day_offset / max(1, days))
        for src in _DEMO_SOURCES:
            station_id = str(src["station_id"])
            stream_id = str(src["stream_id"])
            low, high = src["daily_range"]  # type: ignore[misc]
            count = rng.randint(int(low), int(high))
            base_rate = float(src["base_compliance"])  # type: ignore[arg-type]
            hours: tuple[int, ...] = src["hours"]  # type: ignore[assignment]
            compliant_msgs: tuple[str, ...] = src["compliant"]  # type: ignore[assignment]
            non_compliant_msgs: tuple[tuple[str, str], ...] = src["non_compliant"]  # type: ignore[assignment]
            event_type = str(src["event_type"])

            for _ in range(count):
                hour = rng.choice(hours)
                minute = rng.randint(0, 59)
                second = rng.randint(0, 59)
                dt = datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=now.tzinfo)
                if dt > now:
                    continue
                is_compliant = rng.random() < min(0.98, base_rate + trend_boost)
                if is_compliant:
                    summary = rng.choice(compliant_msgs)
                    level = "INFO"
                    outcome = "compliant"
                    detail: dict[str, object] = {"demo_seed": True}
                else:
                    summary, reason = rng.choice(non_compliant_msgs)
                    level = "WARNING"
                    outcome = "non_compliant"
                    detail = {"demo_seed": True, "reason": reason}
                db.insert_event(
                    stream_id=stream_id,
                    event_type=event_type,
                    level=level,
                    summary=summary,
                    detail=detail,
                    station_id=station_id,
                    outcome=outcome,
                    event_dt=dt,
                )
                inserted += 1

    result["events_seeded"] = inserted
    return result
