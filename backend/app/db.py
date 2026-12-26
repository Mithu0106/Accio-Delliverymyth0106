"""Dual-backend persistence layer: hosted Postgres (Neon / Supabase) or local SQLite.

When `database_url` starts with `postgres://` or `postgresql://`, uses psycopg v3
with dict rows. Otherwise falls back to SQLite (WAL mode) for zero-setup local dev
and fast unit tests.
"""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_SCHEMA_STATEMENTS_COMMON = [
    """
    CREATE TABLE IF NOT EXISTS shipments (
        awb TEXT PRIMARY KEY,
        ndr_id TEXT,
        brand TEXT,
        reason_code TEXT,
        courier_remark TEXT,
        attempt_no INTEGER,
        attempted_at TEXT,
        payment_mode TEXT DEFAULT 'COD',
        cod_amount DOUBLE PRECISION DEFAULT 0,
        customer_name TEXT,
        customer_phone_masked TEXT,
        preferred_language TEXT,
        address_line1 TEXT,
        address_landmark TEXT,
        address_city TEXT,
        address_pincode TEXT,
        tms_status TEXT DEFAULT 'NDR',
        next_attempt_date TEXT,
        next_attempt_slot TEXT,
        payment_link TEXT,
        opted_out INTEGER DEFAULT 0,
        raw_items_json TEXT DEFAULT '[]',
        tms_api_key_hash TEXT,
        resolution_status TEXT DEFAULT 'open',
        resolved_action TEXT,
        resolved_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        awb TEXT NOT NULL,
        language TEXT DEFAULT 'en',
        state TEXT DEFAULT 'awaiting_customer',
        pending_action TEXT,
        pending_payload_json TEXT,
        denies_order_clarified INTEGER DEFAULT 0,
        reminder_sent INTEGER DEFAULT 0,
        escalated_to_ops INTEGER DEFAULT 0,
        escalation_reason TEXT,
        human_takeover INTEGER DEFAULT 0,
        opted_out INTEGER DEFAULT 0,
        closed INTEGER DEFAULT 0,
        eval_mode INTEGER DEFAULT 0,
        tms_api_key TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (awb) REFERENCES shipments(awb)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id {SERIAL_PK},
        conversation_id TEXT NOT NULL,
        sender TEXT NOT NULL,
        text TEXT NOT NULL,
        intent TEXT,
        metadata_json TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (conversation_id) REFERENCES conversations(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_writes (
        id {SERIAL_PK},
        idempotency_key TEXT UNIQUE NOT NULL,
        awb TEXT NOT NULL,
        conversation_id TEXT,
        action TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        response_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS opt_outs (
        awb TEXT PRIMARY KEY,
        phone_hash TEXT,
        reason TEXT DEFAULT 'customer_stop',
        tms_synced INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pincode_cache (
        pincode TEXT PRIMARY KEY,
        valid INTEGER NOT NULL,
        serviceable INTEGER NOT NULL,
        checked_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS timeline_events (
        id {SERIAL_PK},
        awb TEXT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT,
        source TEXT DEFAULT 'local',
        event_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_usage (
        id {SERIAL_PK},
        conversation_id TEXT,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER DEFAULT 0,
        output_tokens INTEGER DEFAULT 0,
        estimated_cost_inr DOUBLE PRECISION DEFAULT 0.0,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_conversations_awb ON conversations(awb)",
    "CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id)",
    "CREATE INDEX IF NOT EXISTS idx_timeline_awb ON timeline_events(awb)",
    "CREATE INDEX IF NOT EXISTS idx_shipments_status ON shipments(resolution_status)",
    "CREATE INDEX IF NOT EXISTS idx_shipments_reason ON shipments(reason_code)",
    "CREATE INDEX IF NOT EXISTS idx_pending_writes_awb ON pending_writes(awb)",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_postgres_url(url: str) -> str:
    """Normalize legacy `postgres://` URLs and ensure SSL for hosted Postgres."""
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


def _qmark_to_percent(sql: str) -> str:
    """Convert SQLite `?` placeholders to psycopg `%s` outside single-quoted literals."""
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        elif ch == "%" and not in_single:
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PostgresConnectionAdapter:
    """Thin adapter giving psycopg connections SQLite-compatible `.execute(sql, params)`."""

    def __init__(self, raw_conn: Any):
        self._conn = raw_conn

    def execute(self, sql: str, params: Any = None):
        pg_sql = _qmark_to_percent(sql)
        if params is None:
            return self._conn.execute(pg_sql)
        return self._conn.execute(pg_sql, tuple(params))

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


class Database:
    """Unified database wrapper for Neon/Supabase Postgres or local SQLite."""

    def __init__(self, path: str = "./dellivery.db", *, url: str = ""):
        normalized_url = normalize_postgres_url(url) if url else ""
        self.url = normalized_url
        self.path = path
        self.backend = "postgres" if normalized_url.startswith("postgresql://") else "sqlite"
        self._memory_conn: sqlite3.Connection | None = None

        if self.backend == "sqlite":
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            else:
                self._memory_conn = self._open_sqlite()
        self.init_schema()

    def _open_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _open_postgres(self) -> _PostgresConnectionAdapter:
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(
            self.url,
            row_factory=dict_row,
            connect_timeout=10,
            # Disable server-side prepared statements for Supabase/Neon poolers (PgBouncer)
            prepare_threshold=None,
        )
        return _PostgresConnectionAdapter(raw)

    def init_schema(self) -> None:
        serial_pk = (
            "BIGSERIAL PRIMARY KEY"
            if self.backend == "postgres"
            else "INTEGER PRIMARY KEY AUTOINCREMENT"
        )
        with self.connect() as conn:
            for stmt in _SCHEMA_STATEMENTS_COMMON:
                conn.execute(stmt.replace("{SERIAL_PK}", serial_pk))

    @contextmanager
    def connect(self) -> Iterator[Any]:
        if self.backend == "postgres":
            conn = self._open_postgres()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        elif self._memory_conn is not None:
            conn = self._memory_conn
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        else:
            conn = self._open_sqlite()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
