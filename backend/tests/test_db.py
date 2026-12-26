"""Tests for dual SQLite / Postgres DB helpers and placeholder translation."""

from unittest.mock import MagicMock

from app.db import (
    Database,
    _PostgresConnectionAdapter,
    _qmark_to_percent,
    normalize_postgres_url,
)


def test_normalize_postgres_url_upgrades_legacy_scheme():
    assert (
        normalize_postgres_url("postgres://u:p@host.neon.tech/db?sslmode=require")
        == "postgresql://u:p@host.neon.tech/db?sslmode=require"
    )
    assert (
        normalize_postgres_url("  postgresql://u:p@host/db  ")
        == "postgresql://u:p@host/db"
    )


def test_qmark_to_percent_ignores_quoted_literals_and_escapes_percent():
    sql = "SELECT * FROM shipments WHERE awb LIKE '%DLV%' AND reason_code = ? AND detail != '?'"
    assert (
        _qmark_to_percent(sql)
        == "SELECT * FROM shipments WHERE awb LIKE '%DLV%' AND reason_code = %s AND detail != '?'"
    )
    # Unquoted percent is escaped so psycopg won't treat it as a format token
    assert _qmark_to_percent("SELECT 100 % ?") == "SELECT 100 %% %s"


def test_postgres_adapter_executes_with_percent_placeholders():
    raw = MagicMock()
    adapter = _PostgresConnectionAdapter(raw)
    adapter.execute("SELECT * FROM shipments WHERE awb = ?", ("DLV1",))
    raw.execute.assert_called_once_with("SELECT * FROM shipments WHERE awb = %s", ("DLV1",))


def test_sqlite_fallback_when_database_url_empty():
    db = Database(":memory:", url="")
    assert db.backend == "sqlite"
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO pincode_cache (pincode, valid, serviceable, checked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (pincode) DO UPDATE SET valid = EXCLUDED.valid, serviceable = EXCLUDED.serviceable, checked_at = EXCLUDED.checked_at",
            ("400013", 1, 1, "2026-12-26T00:00:00Z"),
        )
        # Verify upsert update path works on both SQLite and Postgres syntax
        conn.execute(
            "INSERT INTO pincode_cache (pincode, valid, serviceable, checked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (pincode) DO UPDATE SET valid = EXCLUDED.valid, serviceable = EXCLUDED.serviceable, checked_at = EXCLUDED.checked_at",
            ("400013", 1, 0, "2026-12-26T00:01:00Z"),
        )
        row = conn.execute("SELECT serviceable FROM pincode_cache WHERE pincode = ?", ("400013",)).fetchone()
        assert row["serviceable"] == 0
