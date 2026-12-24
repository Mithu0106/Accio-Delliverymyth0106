"""SQLite persistence layer (WAL mode) for shipments, conversations, outbox, and safety state."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS shipments (
    awb TEXT PRIMARY KEY,
    ndr_id TEXT,
    brand TEXT,
    reason_code TEXT,
    courier_remark TEXT,
    attempt_no INTEGER,
    attempted_at TEXT,
    payment_mode TEXT DEFAULT 'COD',
    cod_amount REAL DEFAULT 0,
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
);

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
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    sender TEXT NOT NULL,  -- 'bot' | 'customer' | 'ops' | 'system'
    text TEXT NOT NULL,
    intent TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id)
);

CREATE TABLE IF NOT EXISTS pending_writes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT UNIQUE NOT NULL,
    awb TEXT NOT NULL,
    conversation_id TEXT,
    action TEXT NOT NULL,  -- 'reattempt' | 'address' | 'payment_mode' | 'rto' | 'opt_out'
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'succeeded' | 'failed' | 'verified'
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    response_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opt_outs (
    awb TEXT PRIMARY KEY,
    phone_hash TEXT,
    reason TEXT DEFAULT 'customer_stop',
    tms_synced INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pincode_cache (
    pincode TEXT PRIMARY KEY,
    valid INTEGER NOT NULL,
    serviceable INTEGER NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS timeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    awb TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT,
    source TEXT DEFAULT 'local',  -- 'tms' | 'local' | 'ops'
    event_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    estimated_cost_inr REAL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conversations_awb ON conversations(awb);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_timeline_awb ON timeline_events(awb);
CREATE INDEX IF NOT EXISTS idx_shipments_status ON shipments(resolution_status);
CREATE INDEX IF NOT EXISTS idx_shipments_reason ON shipments(reason_code);
CREATE INDEX IF NOT EXISTS idx_pending_writes_awb ON pending_writes(awb);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Database:
    """Thin SQLite wrapper configured with WAL mode and foreign keys."""

    def __init__(self, path: str = "./dellivery.db"):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # For ':memory:', hold one connection alive so tables persist across calls.
        self._memory_conn: sqlite3.Connection | None = None
        if path == ":memory:":
            self._memory_conn = self._open()
        self.init_schema()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if self._memory_conn is not None:
            conn = self._memory_conn
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        else:
            conn = self._open()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
