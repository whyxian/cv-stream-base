from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TypeVar

from cv_stream_base.config import InferenceServiceConfig, MultiStreamRuleConfig, StreamItemConfig
from cv_stream_base.core.logging.models import BizLogEntry
from cv_stream_base.core.storage.shifts import (
    DEFAULT_STATION_KEY,
    ShiftSlot,
    StationShiftsConfig,
    default_shift_config,
    resolve_shift_for_timestamp,
)

_T = TypeVar("_T")


class _NamedConfig(Protocol):
    name: str

    def model_dump_json(self) -> str: ...


_CONFIG_TABLES = (
    ("inference_services", "service_id"),
    ("streams", "stream_id"),
    ("multi_stream_rules", "rule_id"),
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str) and raw:
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    return {}


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, str) and raw:
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(item) for item in parsed if item]
    return []


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {k: row[k] for k in keys}


class AppDatabase:
    """
    基于 Python 标准库 sqlite3（WAL 模式）的轻量级本地数据库。

    存储职责划分：
      - streams / inference_services / multi_stream_rules：三一等实体热配置持久化。
      - biz_logs 表：第一层现场业务日志的可选双写表（支持跨多天联合检索）。
      - events   表：通用业务告警/质检事件表（支持按工位/任务号/时间段统计与回查）。
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 使用单写者连接 + 线程本地只读连接（WAL 并发读），写操作通过可重入锁串行化
        self._lock = threading.RLock()
        self._closed = False
        self._local = threading.local()
        self._read_conns: dict[int, sqlite3.Connection] = {}
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _get_read_conn(self) -> sqlite3.Connection:
        """获取当前线程专属的只读 WAL 连接，支持多读与单写并发不互相阻塞。"""
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        cached: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if cached is not None:
            return cached
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA query_only=ON;")
        tid = threading.get_ident()
        with self._lock:
            if self._closed:
                with contextlib.suppress(Exception):
                    conn.close()
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            # 清理已退出线程遗留的只读连接，防止短生命周期线程反复创建连接导致句柄泄漏
            old_conn = self._read_conns.pop(tid, None)
            if old_conn is not None:
                with contextlib.suppress(Exception):
                    old_conn.close()
            alive_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
            for k in [k for k in self._read_conns if k not in alive_tids]:
                with contextlib.suppress(Exception):
                    self._read_conns.pop(k).close()
            self._read_conns[tid] = conn
        self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            # 1) 开启 WAL 模式与忙等待超时：允许读查询与后台日志写入并发，避免工控机磁盘抖动触发 database is locked
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")

            # 2) 初始化三一等实体配置表、业务日志表与事件表及其联合索引
            for table, id_col in _CONFIG_TABLES:
                cur.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} "
                    f"({id_col} TEXT PRIMARY KEY, name TEXT NOT NULL, config_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS biz_logs (
                    id TEXT PRIMARY KEY, ts TEXT NOT NULL, date_str TEXT NOT NULL, level TEXT NOT NULL,
                    stream_id TEXT, stream_name TEXT, message TEXT NOT NULL, message_key TEXT,
                    message_params TEXT, error_code TEXT, hint TEXT, repeat_count INTEGER NOT NULL DEFAULT 1,
                    rule_id TEXT, rule_name TEXT, rule_scope TEXT, related_stream_ids TEXT
                )
                """
            )
            # 2.1) 兼容升级旧版 SQLite 数据库：若缺失国际化或规则来源字段则自动补列，零数据迁移成本
            existing_cols = {row["name"] for row in cur.execute("PRAGMA table_info(biz_logs)").fetchall()}
            for col in ("message_key", "message_params", "rule_id", "rule_name", "rule_scope", "related_stream_ids"):
                if col not in existing_cols:
                    cur.execute(f"ALTER TABLE biz_logs ADD COLUMN {col} TEXT")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, ts TEXT NOT NULL, stream_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    level TEXT NOT NULL, summary TEXT NOT NULL, task_id TEXT, image_path TEXT, detail_json TEXT,
                    station_id TEXT, outcome TEXT, biz_date TEXT, shift_id TEXT, shift_name TEXT
                )
                """
            )
            # 2.2) 兼容升级旧版 events 表：补充工位、合规结果与冻结班次快照字段
            event_cols = {row["name"] for row in cur.execute("PRAGMA table_info(events)").fetchall()}
            for col in ("station_id", "outcome", "biz_date", "shift_id", "shift_name"):
                if col not in event_cols:
                    cur.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS shift_configs (
                    station_id TEXT PRIMARY KEY, shifts_json TEXT NOT NULL, updated_at TEXT NOT NULL
                )
                """
            )
            shift_cnt = cur.execute("SELECT COUNT(*) AS cnt FROM shift_configs").fetchone()
            if not shift_cnt or int(shift_cnt["cnt"]) == 0:
                dflt = default_shift_config()
                cur.execute(
                    "INSERT INTO shift_configs (station_id, shifts_json, updated_at) VALUES (?, ?, ?)",
                    (
                        dflt.station_id,
                        json.dumps([s.model_dump() for s in dflt.shifts], ensure_ascii=False),
                        _now_iso(),
                    ),
                )

            for idx_sql in (
                "CREATE INDEX IF NOT EXISTS idx_biz_logs_ts ON biz_logs (ts DESC)",
                "CREATE INDEX IF NOT EXISTS idx_biz_logs_date_stream ON biz_logs (date_str, stream_id, level)",
                "CREATE INDEX IF NOT EXISTS idx_biz_logs_date_stream_ts ON biz_logs (date_str, stream_id, ts DESC)",
                "CREATE INDEX IF NOT EXISTS idx_biz_logs_error_code ON biz_logs (error_code)",
                "CREATE INDEX IF NOT EXISTS idx_events_ts_stream ON events (ts, stream_id, event_type)",
                "CREATE INDEX IF NOT EXISTS idx_events_stream_ts ON events (stream_id, ts DESC)",
                "CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events (event_type, ts DESC)",
                "CREATE INDEX IF NOT EXISTS idx_events_task_id ON events (task_id)",
                "CREATE INDEX IF NOT EXISTS idx_events_stats ON events (biz_date, station_id, shift_id, outcome)",
            ):
                cur.execute(idx_sql)
            self._conn.commit()
            self._shift_cache: dict[str, list[ShiftSlot]] = self._load_shift_cache_locked()

    # ---- 通用三一等实体配置 CRUD 辅助 ----

    def _insert_config_rows(self, table: str, id_col: str, items: Sequence[_NamedConfig], *, or_replace: bool) -> None:
        now = _now_iso()
        verb = "INSERT OR REPLACE" if or_replace else "INSERT"
        self._conn.executemany(
            f"{verb} INTO {table} ({id_col}, name, config_json, updated_at) VALUES (?, ?, ?, ?)",
            [(getattr(item, id_col), item.name, item.model_dump_json(), now) for item in items],
        )

    def _seed_if_empty(self, table: str, id_col: str, defaults: Sequence[_NamedConfig]) -> int:
        with self._lock, self._conn:
            row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()  # noqa: S608 - 内部固定表名
            if row and int(row["cnt"]) > 0:
                return 0
            self._insert_config_rows(table, id_col, defaults, or_replace=True)
            return len(defaults)

    def _replace_rows(self, table: str, id_col: str, items: Sequence[_NamedConfig]) -> None:
        with self._lock, self._conn:
            self._conn.execute(f"DELETE FROM {table}")  # noqa: S608 - 内部固定表名
            self._insert_config_rows(table, id_col, items, or_replace=False)

    def _list_configs(self, table: str, id_col: str, parser: Callable[[str], _T]) -> list[_T]:
        rows = self._get_read_conn().execute(f"SELECT config_json FROM {table} ORDER BY {id_col} ASC").fetchall()  # noqa: S608 - 内部固定表与主键名
        return [parser(row["config_json"]) for row in rows]

    def _prune_before(self, table: str, col: str, cutoff: str) -> int:
        with self._lock:
            cur = self._conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (cutoff,))  # noqa: S608 - 内部固定表与列名，值已参数化
            self._conn.commit()
            return cur.rowcount

    # ---- 摄像头动态配置 CRUD ----

    def seed_streams_if_empty(self, defaults: list[StreamItemConfig]) -> int:
        """首次启动且数据库无摄像头记录时，从 settings.yaml 导入初始配置。"""
        return self._seed_if_empty("streams", "stream_id", defaults)

    @staticmethod
    def _parse_stream_config(raw_json: str) -> StreamItemConfig:
        data = json.loads(raw_json)
        # 兼容升级本地已有 SQLite 卷中旧键名（inference/adapter -> inference_service_id）
        if "inference_service_id" not in data:
            legacy = data.pop("inference", None) or data.pop("adapter", None) or "mock_json"
            data.pop("inference_params", None)
            data.pop("adapter_params", None)
            data["inference_service_id"] = "svc_mock_image" if legacy == "mock_image" else "svc_mock_json"
        return StreamItemConfig.model_validate(data)

    def list_streams(self) -> list[StreamItemConfig]:
        return self._list_configs("streams", "stream_id", self._parse_stream_config)

    def get_stream(self, stream_id: str) -> StreamItemConfig | None:
        row = (
            self._get_read_conn()
            .execute("SELECT config_json FROM streams WHERE stream_id = ?", (stream_id,))
            .fetchone()
        )
        return self._parse_stream_config(row["config_json"]) if row is not None else None

    def upsert_stream(self, item: StreamItemConfig) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO streams (stream_id, name, config_json, updated_at) VALUES (?, ?, ?, ?)",
                (item.stream_id, item.name, item.model_dump_json(), _now_iso()),
            )
            self._conn.commit()

    def delete_stream(self, stream_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM streams WHERE stream_id = ?", (stream_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- 推理服务实例 CRUD ----

    def seed_inference_services_if_empty(self, defaults: list[InferenceServiceConfig]) -> int:
        """首次启动且数据库无推理服务记录时，从 settings.yaml 导入初始服务配置。"""
        return self._seed_if_empty("inference_services", "service_id", defaults)

    def list_inference_services(self) -> list[InferenceServiceConfig]:
        return self._list_configs("inference_services", "service_id", InferenceServiceConfig.model_validate_json)

    def replace_inference_services(self, items: list[InferenceServiceConfig]) -> None:
        """以事务方式原子替换全部推理服务配置。"""
        self._replace_rows("inference_services", "service_id", items)

    # ---- 跨摄像头联合规则 CRUD ----

    def seed_multi_rules_if_empty(self, defaults: list[MultiStreamRuleConfig]) -> int:
        """首次启动且数据库无跨摄像头规则记录时，从 settings.yaml 导入初始配置。"""
        return self._seed_if_empty("multi_stream_rules", "rule_id", defaults)

    def list_multi_rules(self) -> list[MultiStreamRuleConfig]:
        return self._list_configs("multi_stream_rules", "rule_id", MultiStreamRuleConfig.model_validate_json)

    def replace_multi_rules(self, items: list[MultiStreamRuleConfig]) -> None:
        """以事务方式原子替换全部跨摄像头联合规则。"""
        self._replace_rows("multi_stream_rules", "rule_id", items)

    # ---- L1 现场业务日志双写与跨天检索 ----

    def insert_biz_log(self, entry: BizLogEntry, date_str: str) -> None:
        with self._lock:
            params_json = json.dumps(entry.message_params, ensure_ascii=False) if entry.message_params else None
            related_json = (
                json.dumps(entry.related_stream_ids, ensure_ascii=False) if entry.related_stream_ids else None
            )
            self._conn.execute(
                """
                INSERT OR REPLACE INTO biz_logs (
                    id, ts, date_str, level, stream_id, stream_name,
                    message, message_key, message_params, error_code, hint, repeat_count,
                    rule_id, rule_name, rule_scope, related_stream_ids
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.ts,
                    date_str,
                    entry.level,
                    entry.stream_id,
                    entry.stream_name,
                    entry.message,
                    entry.message_key,
                    params_json,
                    entry.error_code,
                    entry.hint,
                    entry.repeat_count,
                    entry.rule_id,
                    entry.rule_name,
                    entry.rule_scope,
                    related_json,
                ),
            )
            self._conn.commit()

    def query_biz_logs(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        stream_id: str | None = None,
        level: str | None = None,
        error_code: str | None = None,
        keyword: str | None = None,
        limit: int = 500,
    ) -> list[BizLogEntry]:
        # 1) 动态拼接参数化条件，防止 SQL 注入并尽量命中 (date_str, stream_id, level) 联合索引
        clauses: list[str] = []
        params: list[Any] = []
        for expr, val in (
            ("date_str >= ?", start_date),
            ("date_str <= ?", end_date),
            ("level = ?", level.upper() if level else None),
            ("error_code = ?", error_code),
        ):
            if val:
                clauses.append(expr)
                params.append(val)
        if stream_id:
            esc_sid = stream_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("(stream_id = ? OR COALESCE(related_stream_ids, '') LIKE ? ESCAPE '\\')")
            params.extend([stream_id, f'%"{esc_sid}"%'])
        if keyword:
            escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(
                "(message LIKE ? ESCAPE '\\' OR COALESCE(error_code, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(stream_name, '') LIKE ? ESCAPE '\\' OR COALESCE(rule_name, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(rule_id, '') LIKE ? ESCAPE '\\')"
            )
            like = f"%{escaped}%"
            params.extend([like, like, like, like, like])

        # 2) 先按时间倒序截断最新 limit 条，再在内存中反转为正序，既保证性能又符合日志从旧到新的阅读习惯
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT id, ts, level, stream_id, stream_name, message, "  # noqa: S608 - WHERE 子句仅拼接固定条件模板，条件值全参数化
            "message_key, message_params, error_code, hint, repeat_count, "
            "rule_id, rule_name, rule_scope, related_stream_ids "
            f"FROM biz_logs {where} ORDER BY ts DESC LIMIT ?"
        )
        rows = self._get_read_conn().execute(sql, [*params, limit]).fetchall()
        entries: list[BizLogEntry] = []
        for row in reversed(rows):
            data = _row_to_dict(row)
            data["message_params"] = _parse_json_dict(data.get("message_params"))
            data["related_stream_ids"] = _parse_json_list(data.get("related_stream_ids"))
            entries.append(BizLogEntry(**data))
        return entries

    def prune_biz_logs_before(self, cutoff_date_str: str) -> int:
        return self._prune_before("biz_logs", "date_str", cutoff_date_str)

    # ---- 工位班次配置 CRUD 与内存快照缓存 ----

    def _load_shift_cache_locked(self) -> dict[str, list[ShiftSlot]]:
        rows = self._conn.execute("SELECT station_id, shifts_json FROM shift_configs").fetchall()
        cache: dict[str, list[ShiftSlot]] = {}
        for row in rows:
            try:
                raw_list = json.loads(row["shifts_json"])
                cfg = StationShiftsConfig(station_id=row["station_id"], shifts=raw_list)
                cache[cfg.station_id] = list(cfg.shifts)
            except Exception:  # noqa: S112 - 忽略损坏的班次行并回退默认班次配置，避免阻断数据库启动
                continue
        if DEFAULT_STATION_KEY not in cache:
            cache[DEFAULT_STATION_KEY] = list(default_shift_config().shifts)
        return cache

    def list_shift_configs(self) -> list[StationShiftsConfig]:
        rows = (
            self._get_read_conn()
            .execute(
                "SELECT station_id, shifts_json FROM shift_configs "
                "ORDER BY CASE WHEN station_id = ? THEN 0 ELSE 1 END, station_id ASC",
                (DEFAULT_STATION_KEY,),
            )
            .fetchall()
        )
        items: list[StationShiftsConfig] = []
        for row in rows:
            with contextlib.suppress(Exception):
                items.append(StationShiftsConfig(station_id=row["station_id"], shifts=json.loads(row["shifts_json"])))
        if not any(cfg.station_id == DEFAULT_STATION_KEY for cfg in items):
            items.insert(0, default_shift_config())
        return items

    def replace_shift_configs(self, configs: list[StationShiftsConfig]) -> list[StationShiftsConfig]:
        seen: set[str] = set()
        normalized: list[StationShiftsConfig] = []
        for cfg in configs:
            sid = cfg.station_id.strip()
            if not sid:
                raise ValueError("station_id cannot be empty")
            if sid in seen:
                raise ValueError(f"Duplicate shift config for station '{sid}'")
            seen.add(sid)
            normalized.append(cfg.model_copy(update={"station_id": sid}))
        if DEFAULT_STATION_KEY not in seen:
            normalized.insert(0, default_shift_config())

        now = _now_iso()
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM shift_configs")
            self._conn.executemany(
                "INSERT INTO shift_configs (station_id, shifts_json, updated_at) VALUES (?, ?, ?)",
                [
                    (cfg.station_id, json.dumps([s.model_dump() for s in cfg.shifts], ensure_ascii=False), now)
                    for cfg in normalized
                ],
            )
            self._shift_cache = {cfg.station_id: list(cfg.shifts) for cfg in normalized}
        return self.list_shift_configs()

    # ---- 业务事件记录（供工序违规、合规计数、抓拍取证与班次冻结快照） ----

    def insert_event(
        self,
        *,
        stream_id: str,
        event_type: str,
        level: str,
        summary: str,
        task_id: str | None = None,
        image_path: str | None = None,
        detail: dict[str, Any] | None = None,
        station_id: str | None = None,
        outcome: str | None = None,
        event_dt: datetime | None = None,
    ) -> str:
        event_id = uuid.uuid4().hex[:16]
        resolved_station = (station_id or "").strip() or stream_id
        dt_local = event_dt.astimezone() if event_dt is not None else datetime.now().astimezone()
        ts_iso = dt_local.astimezone(UTC).isoformat(timespec="milliseconds")
        with self._lock:
            shifts = self._shift_cache.get(resolved_station) or self._shift_cache.get(DEFAULT_STATION_KEY) or []
            biz_date, shift_id, shift_name = resolve_shift_for_timestamp(dt_local, shifts)
            self._conn.execute(
                "INSERT INTO events "
                "(id, ts, stream_id, event_type, level, summary, task_id, image_path, detail_json, "
                "station_id, outcome, biz_date, shift_id, shift_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    ts_iso,
                    stream_id,
                    event_type,
                    level.upper(),
                    summary,
                    task_id,
                    image_path,
                    json.dumps(detail or {}, ensure_ascii=False),
                    resolved_station,
                    outcome,
                    biz_date,
                    shift_id,
                    shift_name,
                ),
            )
            self._conn.commit()
        return event_id

    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None:
        row = self._get_read_conn().execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            return None
        item = _row_to_dict(row)
        item["detail"] = _parse_json_dict(item.pop("detail_json", None))
        return item

    def _build_stats_filter(
        self,
        *,
        start_date: str,
        end_date: str,
        station_id: str | None = None,
        shift_id: str | None = None,
        outcome: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["outcome IN ('compliant', 'non_compliant')", "biz_date >= ?", "biz_date <= ?"]
        params: list[Any] = [start_date, end_date]
        if station_id:
            clauses.append("station_id = ?")
            params.append(station_id)
        if shift_id:
            clauses.append("shift_id = ?")
            params.append(shift_id)
        if outcome in ("compliant", "non_compliant"):
            clauses.append("outcome = ?")
            params.append(outcome)
        return f"WHERE {' AND '.join(clauses)}", params

    def query_stats_summary(
        self,
        *,
        start_date: str,
        end_date: str,
        station_id: str | None = None,
        shift_id: str | None = None,
    ) -> dict[str, Any]:
        conn = self._get_read_conn()
        where, params = self._build_stats_filter(
            start_date=start_date,
            end_date=end_date,
            station_id=station_id,
            shift_id=shift_id,
        )

        # 1) 总体 KPI
        kpi_row = conn.execute(
            "SELECT "  # noqa: S608 - WHERE 子句仅拼接固定条件模板，条件值全参数化
            "SUM(CASE WHEN outcome = 'compliant' THEN 1 ELSE 0 END) AS compliant, "
            "SUM(CASE WHEN outcome = 'non_compliant' THEN 1 ELSE 0 END) AS non_compliant "
            f"FROM events {where}",
            params,
        ).fetchone()
        compliant = int(kpi_row["compliant"] or 0) if kpi_row else 0
        non_compliant = int(kpi_row["non_compliant"] or 0) if kpi_row else 0
        total = compliant + non_compliant
        rate = round(compliant / total * 100.0, 1) if total > 0 else 0.0

        # 2) 按日/班次趋势序列
        trend_rows = conn.execute(
            "SELECT biz_date, COALESCE(shift_id, 'unassigned') AS shift_id, "  # noqa: S608 - 条件全参数化
            "COALESCE(MAX(shift_name), '未分配') AS shift_name, "
            "SUM(CASE WHEN outcome = 'compliant' THEN 1 ELSE 0 END) AS compliant, "
            "SUM(CASE WHEN outcome = 'non_compliant' THEN 1 ELSE 0 END) AS non_compliant "
            f"FROM events {where} "
            "GROUP BY biz_date, shift_id "
            "ORDER BY biz_date ASC, shift_id ASC",
            params,
        ).fetchall()
        trend = [
            {
                "biz_date": str(r["biz_date"]),
                "shift_id": str(r["shift_id"]),
                "shift_name": str(r["shift_name"]),
                "compliant": int(r["compliant"] or 0),
                "non_compliant": int(r["non_compliant"] or 0),
                "total": int(r["compliant"] or 0) + int(r["non_compliant"] or 0),
            }
            for r in trend_rows
        ]

        # 3) 按工位汇总明细
        st_rows = conn.execute(
            "SELECT COALESCE(station_id, stream_id) AS station_id, "  # noqa: S608 - 条件全参数化
            "SUM(CASE WHEN outcome = 'compliant' THEN 1 ELSE 0 END) AS compliant, "
            "SUM(CASE WHEN outcome = 'non_compliant' THEN 1 ELSE 0 END) AS non_compliant "
            f"FROM events {where} "
            "GROUP BY COALESCE(station_id, stream_id) "
            "ORDER BY non_compliant DESC, station_id ASC",
            params,
        ).fetchall()
        stations: list[dict[str, Any]] = []
        for r in st_rows:
            c_cnt = int(r["compliant"] or 0)
            nc_cnt = int(r["non_compliant"] or 0)
            s_total = c_cnt + nc_cnt
            stations.append(
                {
                    "station_id": str(r["station_id"]),
                    "compliant": c_cnt,
                    "non_compliant": nc_cnt,
                    "total": s_total,
                    "compliance_rate": round(c_cnt / s_total * 100.0, 1) if s_total > 0 else 0.0,
                }
            )

        # 4) 可筛选工位与班次集合（合并配置与历史数据）
        station_set: set[str] = set()
        for r in conn.execute("SELECT DISTINCT COALESCE(station_id, stream_id) AS sid FROM events").fetchall():
            if r["sid"]:
                station_set.add(str(r["sid"]))
        for r in conn.execute("SELECT stream_id, config_json FROM streams").fetchall():
            cfg = _parse_json_dict(r["config_json"])
            sid = str(cfg.get("station_id") or "").strip() or str(r["stream_id"])
            if sid:
                station_set.add(sid)

        shift_map: dict[str, str] = {}
        all_shift_cfgs = self.list_shift_configs()
        if station_id:
            target_cfg = next(
                (cfg for cfg in all_shift_cfgs if cfg.station_id == station_id),
                next((cfg for cfg in all_shift_cfgs if cfg.station_id == DEFAULT_STATION_KEY), None),
            )
            if target_cfg is not None:
                for slot in target_cfg.shifts:
                    shift_map.setdefault(slot.shift_id, slot.name)
            ev_rows = conn.execute(
                "SELECT DISTINCT shift_id, shift_name FROM events "
                "WHERE shift_id IS NOT NULL AND COALESCE(station_id, stream_id) = ?",
                (station_id,),
            ).fetchall()
        else:
            for cfg in all_shift_cfgs:
                for slot in cfg.shifts:
                    shift_map.setdefault(slot.shift_id, slot.name)
            ev_rows = conn.execute(
                "SELECT DISTINCT shift_id, shift_name FROM events WHERE shift_id IS NOT NULL"
            ).fetchall()
        for r in ev_rows:
            shift_map.setdefault(str(r["shift_id"]), str(r["shift_name"] or r["shift_id"]))

        return {
            "kpi": {
                "compliant": compliant,
                "non_compliant": non_compliant,
                "total": total,
                "compliance_rate": rate,
            },
            "trend": trend,
            "stations": stations,
            "available_stations": sorted(station_set),
            "available_shifts": [{"shift_id": k, "shift_name": v} for k, v in sorted(shift_map.items())],
        }

    def query_stats_events(
        self,
        *,
        start_date: str,
        end_date: str,
        station_id: str | None = None,
        shift_id: str | None = None,
        outcome: str | None = None,
        limit: int = 200,
        include_snapshot_check: bool = True,
    ) -> list[dict[str, Any]]:
        where, params = self._build_stats_filter(
            start_date=start_date,
            end_date=end_date,
            station_id=station_id,
            shift_id=shift_id,
            outcome=outcome,
        )
        rows = (
            self._get_read_conn()
            .execute(f"SELECT * FROM events {where} ORDER BY ts DESC LIMIT ?", [*params, limit])  # noqa: S608 - 条件全参数化
            .fetchall()
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row)
            item["detail"] = _parse_json_dict(item.pop("detail_json", None))
            raw_path = item.pop("image_path", None)
            if include_snapshot_check:
                item["has_snapshot"] = bool(raw_path and Path(str(raw_path)).exists())
            else:
                item["has_snapshot"] = bool(raw_path)
            items.append(item)
        return items

    def query_events(
        self,
        *,
        stream_id: str | None = None,
        event_type: str | None = None,
        task_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = [
            c for c, v in (("stream_id = ?", stream_id), ("event_type = ?", event_type), ("task_id = ?", task_id)) if v
        ]
        params: list[Any] = [v for v in (stream_id, event_type, task_id) if v]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = (
            self._get_read_conn()
            .execute(f"SELECT * FROM events {where} ORDER BY ts DESC LIMIT ?", [*params, limit])  # noqa: S608 - WHERE 子句仅拼接固定条件模板，条件值全参数化
            .fetchall()
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row)
            item["detail"] = _parse_json_dict(item.pop("detail_json", None))
            items.append(item)
        return items

    def prune_events_before(self, cutoff_iso: str) -> int:
        return self._prune_before("events", "ts", cutoff_iso)

    def health_check(self) -> bool:
        """执行轻量级 SELECT 1 探活，验证数据库连接可用。"""
        try:
            row = self._get_read_conn().execute("SELECT 1").fetchone()
            return row is not None and int(row[0]) == 1
        except Exception:
            return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for rconn in self._read_conns.values():
                with contextlib.suppress(Exception):
                    rconn.close()
            self._read_conns.clear()
            self._local = threading.local()
            self._conn.close()
