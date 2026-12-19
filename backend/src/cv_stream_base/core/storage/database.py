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
                    message_params TEXT, error_code TEXT, hint TEXT, repeat_count INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            # 2.1) 兼容升级旧版 SQLite 数据库：若缺失国际化结构化字段则自动补列，零数据迁移成本
            existing_cols = {row["name"] for row in cur.execute("PRAGMA table_info(biz_logs)").fetchall()}
            for col in ("message_key", "message_params"):
                if col not in existing_cols:
                    cur.execute(f"ALTER TABLE biz_logs ADD COLUMN {col} TEXT")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, ts TEXT NOT NULL, stream_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    level TEXT NOT NULL, summary TEXT NOT NULL, task_id TEXT, image_path TEXT, detail_json TEXT
                )
                """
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
            ):
                cur.execute(idx_sql)
            self._conn.commit()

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
            self._conn.execute(
                """
                INSERT OR REPLACE INTO biz_logs (
                    id, ts, date_str, level, stream_id, stream_name,
                    message, message_key, message_params, error_code, hint, repeat_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            ("stream_id = ?", stream_id),
            ("level = ?", level.upper() if level else None),
            ("error_code = ?", error_code),
        ):
            if val:
                clauses.append(expr)
                params.append(val)
        if keyword:
            escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(
                "(message LIKE ? ESCAPE '\\' OR COALESCE(error_code, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(stream_name, '') LIKE ? ESCAPE '\\')"
            )
            like = f"%{escaped}%"
            params.extend([like, like, like])

        # 2) 先按时间倒序截断最新 limit 条，再在内存中反转为正序，既保证性能又符合日志从旧到新的阅读习惯
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT id, ts, level, stream_id, stream_name, message, "  # noqa: S608 - WHERE 子句仅拼接固定条件模板，条件值全参数化
            "message_key, message_params, error_code, hint, repeat_count "
            f"FROM biz_logs {where} ORDER BY ts DESC LIMIT ?"
        )
        rows = self._get_read_conn().execute(sql, [*params, limit]).fetchall()
        entries: list[BizLogEntry] = []
        for row in reversed(rows):
            data = _row_to_dict(row)
            data["message_params"] = _parse_json_dict(data.get("message_params"))
            entries.append(BizLogEntry(**data))
        return entries

    def prune_biz_logs_before(self, cutoff_date_str: str) -> int:
        return self._prune_before("biz_logs", "date_str", cutoff_date_str)

    # ---- 业务事件记录（供工序违规、安全区闯入、间隙检测 task_id 等扩展） ----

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
    ) -> str:
        event_id = uuid.uuid4().hex[:16]
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (id, ts, stream_id, event_type, level, summary, task_id, image_path, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    _now_iso(),
                    stream_id,
                    event_type,
                    level.upper(),
                    summary,
                    task_id,
                    image_path,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )
            self._conn.commit()
        return event_id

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
