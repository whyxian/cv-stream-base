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
        station_id="station_A",
        shifts=[
            ShiftSlot(shift_id="day", name="白班", start_time="08:00", end_time="20:00"),
            ShiftSlot(shift_id="night", name="夜班", start_time="20:00", end_time="08:00"),
        ],
    ),
    StationShiftsConfig(
        station_id="station_B",
        shifts=[
            ShiftSlot(shift_id="morning", name="早班", start_time="06:00", end_time="14:00"),
            ShiftSlot(shift_id="afternoon", name="中班", start_time="14:00", end_time="22:00"),
            ShiftSlot(shift_id="night", name="晚班", start_time="22:00", end_time="06:00"),
        ],
    ),
]

_DEMO_SOURCES: tuple[dict[str, object], ...] = (
    {
        "station_id": "station_A",
        "stream_id": "cam_01",
        "base_compliance": 0.90,
        "daily_range": (6, 10),
        "compliant": ("A工位主视角：作业人员在警戒区内规范作业", "A工位主视角：连续周期未见安全帽违规"),
        "non_compliant": (
            ("连续 3 帧确认异常：人员 · 未戴安全帽", "helmet_missing"),
            ("连续 3 帧确认异常：人员 · 闯入警戒区", "fence_intrusion"),
        ),
        "hours": (1, 3, 9, 11, 14, 17, 21, 23),
        "event_type": "consecutive_alert",
    },
    {
        "station_id": "station_A",
        "stream_id": "cam_02",
        "base_compliance": 0.86,
        "daily_range": (5, 9),
        "compliant": ("A工位侧视角：表面检测合格放行", "A工位侧视角：ROI 区域无缺陷异常"),
        "non_compliant": (
            ("检测到表面裂纹缺陷", "surface_crack"),
            ("同工位双视角协同告警：cam_01 + cam_02 同步异常", "multi_cam_co_alert"),
        ),
        "hours": (2, 4, 8, 10, 15, 18, 20, 22),
        "event_type": "defect_flag",
    },
    {
        "station_id": "station_B",
        "stream_id": "cam_03",
        "base_compliance": 0.88,
        "daily_range": (7, 11),
        "compliant": ("完成标准动作流（A → E），记为合规操作", "按序完成上料至下料全流程，记为合规操作"),
        "non_compliant": (
            ("步骤 C 停留超时（超过 8.0 秒）", "step_timeout"),
            ("检测到 SOP 节拍异常停滞", "sop_stall"),
        ),
        "hours": (0, 7, 9, 12, 15, 17, 19, 23),
        "event_type": "action_sequence",
    },
    {
        "station_id": "station_C",
        "stream_id": "cam_04",
        "base_compliance": 0.92,
        "daily_range": (6, 10),
        "compliant": ("质检通过并放行至出料通道（D1）", "返工复检合格并放行至出料通道（D1）"),
        "non_compliant": (
            ("质检不良品已分流至剔除通道（D2）", "qc_reject"),
            ("连续返工未通过，触发人工复核告警", "rework_fail"),
        ),
        "hours": (8, 10, 12, 14, 16, 18, 20),
        "event_type": "qc_branch_flow",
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
    幂等播种 Demo 默认班次与近 N 天历史统计数据：
    - 仅在 `shift_configs` 仅剩 `_default` 时写入 `station_A`（两班倒含跨午夜）与 `station_B`（三班倒）；
    - 仅在 `events` 尚无任何 `outcome IS NOT NULL` 统计行时播种模拟历史数据；
    - 所有模拟事件均携带 `detail.demo_seed = true` 方便后续一键清理。
    """
    result = {"shifts_seeded": 0, "events_seeded": 0}
    existing_shifts = db.list_shift_configs()
    if len(existing_shifts) == 1 and existing_shifts[0].station_id == DEFAULT_STATION_KEY:
        db.replace_shift_configs(_DEMO_SHIFT_CONFIGS)
        result["shifts_seeded"] = len(_DEMO_SHIFT_CONFIGS)

    if _has_existing_stats_events(db):
        return result

    rng = random.Random(20261227)  # noqa: S311 - 仅用于生成可复现的演示统计数据，非安全用途
    now = datetime.now().astimezone()
    today_date = now.date()
    inserted = 0

    for day_offset in range(max(1, days) - 1, -1, -1):
        day = today_date - timedelta(days=day_offset)
        dip = -0.09 if day_offset in (4, 9) else (0.02 if day_offset % 3 == 0 else 0.0)
        for src in _DEMO_SOURCES:
            low, high = src["daily_range"]  # type: ignore[misc]
            count = rng.randint(int(low), int(high))
            base = float(src["base_compliance"])  # type: ignore[arg-type]
            comp_prob = max(0.65, min(0.98, base + dip + rng.uniform(-0.04, 0.03)))
            hours: tuple[int, ...] = src["hours"]  # type: ignore[assignment]
            ok_msgs: tuple[str, ...] = src["compliant"]  # type: ignore[assignment]
            bad_msgs: tuple[tuple[str, str], ...] = src["non_compliant"]  # type: ignore[assignment]
            station_id = str(src["station_id"])
            stream_id = str(src["stream_id"])
            ev_type = str(src["event_type"])

            for idx in range(count):
                hour = rng.choice(hours)
                event_dt = datetime(
                    day.year,
                    day.month,
                    day.day,
                    hour,
                    rng.randint(0, 59),
                    rng.randint(0, 59),
                    tzinfo=now.tzinfo,
                )
                if event_dt > now:
                    event_dt = now - timedelta(minutes=rng.randint(5, 180))

                if rng.random() < comp_prob:
                    summary = rng.choice(ok_msgs)
                    outcome = "compliant"
                    level = "INFO"
                    code = "ok"
                    event_type = f"{ev_type}_ok"
                else:
                    summary, code = rng.choice(bad_msgs)
                    outcome = "non_compliant"
                    level = "WARNING"
                    event_type = ev_type

                db.insert_event(
                    stream_id=stream_id,
                    event_type=event_type,
                    level=level,
                    summary=summary,
                    task_id=f"T{day.strftime('%m%d')}-{station_id[-1]}{stream_id[-1]}{idx:02d}",
                    detail={"demo_seed": True, "reason_code": code, "camera_id": stream_id},
                    station_id=station_id,
                    outcome=outcome,
                    event_dt=event_dt,
                )
                inserted += 1

    result["events_seeded"] = inserted
    return result
