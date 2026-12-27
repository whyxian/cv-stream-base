from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, field_validator, model_validator

DEFAULT_STATION_KEY = "_default"
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_END_TIME_RE = re.compile(r"^(?:([01]\d|2[0-3]):([0-5]\d)|24:00)$")
_MINUTES_PER_DAY = 24 * 60


def parse_start_minutes(value: str) -> int:
    """将 'HH:MM'（00:00..23:59）转换为当天分钟数。"""
    match = _TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"Invalid start_time '{value}': expected HH:MM (00:00-23:59)")
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_end_minutes(value: str) -> int:
    """将 'HH:MM'（00:00..24:00）转换为当天分钟数。"""
    cleaned = value.strip()
    if cleaned == "24:00":
        return _MINUTES_PER_DAY
    match = _END_TIME_RE.match(cleaned)
    if not match:
        raise ValueError(f"Invalid end_time '{value}': expected HH:MM (00:01-24:00)")
    return int(match.group(1)) * 60 + int(match.group(2))


def _shift_intervals(start_min: int, end_min: int) -> list[tuple[int, int]]:
    """将班次（含跨午夜班次）拆解为 [0, 1440) 上的半开区间集合，用于重叠校验。"""
    if start_min < end_min:
        return [(start_min, end_min)]
    intervals: list[tuple[int, int]] = [(start_min, _MINUTES_PER_DAY)]
    if end_min > 0:
        intervals.append((0, end_min))
    return intervals


class ShiftSlot(BaseModel):
    """单个班次时段定义；支持跨午夜班次（如 20:00 -> 08:00）。"""

    shift_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    name: str = Field(min_length=1, max_length=64)
    start_time: str
    end_time: str

    @field_validator("start_time")
    @classmethod
    def _check_start(cls, value: str) -> str:
        parse_start_minutes(value)
        return value.strip()

    @field_validator("end_time")
    @classmethod
    def _check_end(cls, value: str) -> str:
        mins = parse_end_minutes(value)
        if mins == 0:
            raise ValueError("end_time cannot be 00:00; use 24:00 for end of day")
        return value.strip()

    @model_validator(mode="after")
    def _check_non_empty(self) -> ShiftSlot:
        start_min = parse_start_minutes(self.start_time)
        end_min = parse_end_minutes(self.end_time)
        if start_min == end_min:
            raise ValueError(f"Shift '{self.shift_id}' start_time and end_time cannot be equal")
        return self


class StationShiftsConfig(BaseModel):
    """某个工位（或 '_default' 默认配置）的班次列表；禁止 ID 重复或时间重叠。"""

    station_id: str = Field(min_length=1, max_length=64)
    shifts: list[ShiftSlot] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def _check_no_overlap(self) -> StationShiftsConfig:
        seen_ids: set[str] = set()
        spans: list[tuple[int, int, str]] = []
        for slot in self.shifts:
            if slot.shift_id in seen_ids:
                raise ValueError(f"Duplicate shift_id '{slot.shift_id}' in station '{self.station_id}'")
            seen_ids.add(slot.shift_id)
            s_min = parse_start_minutes(slot.start_time)
            e_min = parse_end_minutes(slot.end_time)
            for iv_start, iv_end in _shift_intervals(s_min, e_min):
                spans.append((iv_start, iv_end, slot.shift_id))

        spans.sort(key=lambda item: (item[0], item[1]))
        for idx in range(1, len(spans)):
            prev_s, prev_e, prev_id = spans[idx - 1]
            cur_s, _, cur_id = spans[idx]
            if cur_s < prev_e:
                raise ValueError(
                    f"Overlapping shifts '{prev_id}' and '{cur_id}' in station '{self.station_id}' "
                    f"(overlap starts at {cur_s // 60:02d}:{cur_s % 60:02d})"
                )
        return self


def default_shift_config() -> StationShiftsConfig:
    """初始化全局默认班次：00:00 ~ 24:00 全天班次。"""
    return StationShiftsConfig(
        station_id=DEFAULT_STATION_KEY,
        shifts=[
            ShiftSlot(
                shift_id="all_day",
                name="全天",
                start_time="00:00",
                end_time="24:00",
            )
        ],
    )


def resolve_shift_for_timestamp(dt_local: datetime, shifts: Sequence[ShiftSlot]) -> tuple[str, str, str]:
    """
    根据本地时间戳解析所属业务日与班次信息，返回 (biz_date, shift_id, shift_name)。
    跨午夜班次（如 20:00~08:00）的凌晨时段（00:00~07:59）统一归属到班次开始日（前一天）。
    """
    today = dt_local.strftime("%Y-%m-%d")
    minutes = dt_local.hour * 60 + dt_local.minute
    for slot in shifts:
        s_min = parse_start_minutes(slot.start_time)
        e_min = parse_end_minutes(slot.end_time)
        if s_min < e_min:
            if s_min <= minutes < e_min:
                return today, slot.shift_id, slot.name
        else:
            # 跨午夜班次
            if minutes >= s_min:
                return today, slot.shift_id, slot.name
            if minutes < e_min:
                prev_day = (dt_local - timedelta(days=1)).strftime("%Y-%m-%d")
                return prev_day, slot.shift_id, slot.name
    return today, "unassigned", "未分配"
