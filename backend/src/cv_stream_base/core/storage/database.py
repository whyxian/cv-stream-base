from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cv_stream_base.config import InferenceServiceConfig, MultiStreamRuleConfig, StreamItemConfig
from cv_stream_base.core.logging.models import BizLogEntry


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class AppDatabase:
    """
    基于 Python 标准库 sqlite3（WAL 模式）的轻量级本地数据库。

    存储职责划分：
      - streams  表：动态摄像头全量配置（支持前端热增删改查与原子落盘）。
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
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _get_read_conn(self) -> sqlite3.Connection:
        """获取当前线程专属的只读 WAL 连接，支持多读与单写并发不互相阻塞。"""
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10.0,
        )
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
            dead_tids = [k for k in self._read_conns if k not in alive_tids]
            for k in dead_tids:
                dead_conn = self._read_conns.pop(k)
                with contextlib.suppress(Exception):
                    dead_conn.close()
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

            # 2) 初始化三张核心表及联合索引（配置热更新、跨天业务日志双写查询、业务告警事件归档）
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS inference_services (
                    service_id  TEXT PRIMARY KEY,
                    name        TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    updated_at  TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS streams (
                    stream_id   TEXT PRIMARY KEY,
                    name        TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    updated_at  TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS multi_stream_rules (
                    rule_id     TEXT PRIMARY KEY,
                    name        TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    updated_at  TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS biz_logs (
                    id             TEXT PRIMARY KEY,
                    ts             TEXT NOT NULL,
                    date_str       TEXT NOT NULL,
                    level          TEXT NOT NULL,
                    stream_id      TEXT,
                    stream_name    TEXT,
                    message        TEXT NOT NULL,
                    message_key    TEXT,
                    message_params TEXT,
                    error_code     TEXT,
                    hint           TEXT,
                    repeat_count   INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            # 2.1) 兼容升级旧版 SQLite 数据库：若缺失国际化结构化字段则自动补列，零数据迁移成本
            existing_cols = {row["name"] for row in cur.execute("PRAGMA table_info(biz_logs)").fetchall()}
            if "message_key" not in existing_cols:
                cur.execute("ALTER TABLE biz_logs ADD COLUMN message_key TEXT")
            if "message_params" not in existing_cols:
                cur.execute("ALTER TABLE biz_logs ADD COLUMN message_params TEXT")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_biz_logs_date_stream ON biz_logs (date_str, stream_id, level)")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_biz_logs_date_stream_ts ON biz_logs (date_str, stream_id, ts DESC)"
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_biz_logs_error_code ON biz_logs (error_code)")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id          TEXT PRIMARY KEY,
                    ts          TEXT NOT NULL,
                    stream_id   TEXT NOT NULL,
                    event_type  TEXT NOT NULL,
                    level       TEXT NOT NULL,
                    summary     TEXT NOT NULL,
                    task_id     TEXT,
                    image_path  TEXT,
                    detail_json TEXT
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_events_ts_stream ON events (ts, stream_id, event_type)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_events_stream_ts ON events (stream_id, ts DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events (event_type, ts DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_events_task_id ON events (task_id)")
            self._conn.commit()

    # ---- 摄像头动态配置 CRUD ----

    def seed_streams_if_empty(self, defaults: list[StreamItemConfig]) -> int:
        """首次启动且数据库无摄像头记录时，从 settings.yaml 导入初始配置。"""
        with self._lock, self._conn:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM streams").fetchone()
            if row and int(row["cnt"]) > 0:
                return 0
            now = _now_iso()
            for item in defaults:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO streams (stream_id, name, config_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.stream_id, item.name, item.model_dump_json(), now),
                )
            return len(defaults)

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
        rows = self._get_read_conn().execute("SELECT config_json FROM streams ORDER BY stream_id ASC").fetchall()
        return [self._parse_stream_config(row["config_json"]) for row in rows]

    def get_stream(self, stream_id: str) -> StreamItemConfig | None:
        row = (
            self._get_read_conn()
            .execute(
                "SELECT config_json FROM streams WHERE stream_id = ?",
                (stream_id,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return self._parse_stream_config(row["config_json"])

    def upsert_stream(self, item: StreamItemConfig) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO streams (stream_id, name, config_json, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (item.stream_id, item.name, item.model_dump_json(), _now_iso()),
            )
            self._conn.commit()

    def delete_stream(self, stream_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM streams WHERE stream_id = ?",
                (stream_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ---- 推理服务实例 CRUD ----

    def seed_inference_services_if_empty(self, defaults: list[InferenceServiceConfig]) -> int:
        """首次启动且数据库无推理服务记录时，从 settings.yaml 导入初始服务配置。"""
        with self._lock, self._conn:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM inference_services").fetchone()
            if row and int(row["cnt"]) > 0:
                return 0
            now = _now_iso()
            for item in defaults:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO inference_services (service_id, name, config_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.service_id, item.name, item.model_dump_json(), now),
                )
            return len(defaults)

    def list_inference_services(self) -> list[InferenceServiceConfig]:
        rows = (
            self._get_read_conn()
            .execute("SELECT config_json FROM inference_services ORDER BY service_id ASC")
            .fetchall()
        )
        return [InferenceServiceConfig.model_validate_json(row["config_json"]) for row in rows]

    def replace_inference_services(self, items: list[InferenceServiceConfig]) -> None:
        """以事务方式原子替换全部推理服务配置。"""
        now = _now_iso()
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM inference_services")
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO inference_services (service_id, name, config_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.service_id, item.name, item.model_dump_json(), now),
                )

    # ---- 跨摄像头联合规则 CRUD ----

    def seed_multi_rules_if_empty(self, defaults: list[MultiStreamRuleConfig]) -> int:
        """首次启动且数据库无跨摄像头规则记录时，从 settings.yaml 导入初始配置。"""
        with self._lock, self._conn:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM multi_stream_rules").fetchone()
            if row and int(row["cnt"]) > 0:
                return 0
            now = _now_iso()
            for item in defaults:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO multi_stream_rules (rule_id, name, config_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.rule_id, item.name, item.model_dump_json(), now),
                )
            return len(defaults)

    def list_multi_rules(self) -> list[MultiStreamRuleConfig]:
        rows = (
            self._get_read_conn().execute("SELECT config_json FROM multi_stream_rules ORDER BY rule_id ASC").fetchall()
        )
        return [MultiStreamRuleConfig.model_validate_json(row["config_json"]) for row in rows]

    def replace_multi_rules(self, items: list[MultiStreamRuleConfig]) -> None:
        """以事务方式原子替换全部跨摄像头联合规则。"""
        now = _now_iso()
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM multi_stream_rules")
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO multi_stream_rules (rule_id, name, config_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.rule_id, item.name, item.model_dump_json(), now),
                )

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
        if start_date:
            clauses.append("date_str >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date_str <= ?")
            params.append(end_date)
        if stream_id:
            clauses.append("stream_id = ?")
            params.append(stream_id)
        if level:
            clauses.append("level = ?")
            params.append(level.upper())
        if error_code:
            clauses.append("error_code = ?")
            params.append(error_code)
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
        sql = f"""
            SELECT id, ts, level, stream_id, stream_name, message,
                   message_key, message_params, error_code, hint, repeat_count
            FROM biz_logs
            {where}
            ORDER BY ts DESC
            LIMIT ?
        """
        params.append(limit)
        rows = self._get_read_conn().execute(sql, params).fetchall()

        entries: list[BizLogEntry] = []
        for row in reversed(rows):
            data = dict(row)
            raw_params = data.get("message_params")
            if isinstance(raw_params, str) and raw_params:
                try:
                    data["message_params"] = json.loads(raw_params)
                except json.JSONDecodeError:
                    data["message_params"] = {}
            else:
                data["message_params"] = {}
            entries.append(BizLogEntry(**data))
        return entries

    def prune_biz_logs_before(self, cutoff_date_str: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM biz_logs WHERE date_str < ?",
                (cutoff_date_str,),
            )
            self._conn.commit()
            return cur.rowcount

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
                """
                INSERT INTO events (
                    id, ts, stream_id, event_type, level, summary, task_id, image_path, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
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
        clauses: list[str] = []
        params: list[Any] = []
        if stream_id:
            clauses.append("stream_id = ?")
            params.append(stream_id)
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM events {where} ORDER BY ts DESC LIMIT ?"
        params.append(limit)
        rows = self._get_read_conn().execute(sql, params).fetchall()

        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw_detail = item.pop("detail_json", None)
            if raw_detail:
                try:
                    item["detail"] = json.loads(raw_detail)
                except json.JSONDecodeError:
                    item["detail"] = {}
            else:
                item["detail"] = {}
            items.append(item)
        return items

    def prune_events_before(self, cutoff_iso: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM events WHERE ts < ?",
                (cutoff_iso,),
            )
            self._conn.commit()
            return cur.rowcount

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
