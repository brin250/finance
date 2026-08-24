"""SQLite storage layer: schema, connection handling and small query helpers."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

DEFAULT_DB_PATH = os.environ.get(
    "FINANCE_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "finance.db")
)

_local = threading.local()

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL UNIQUE,
    kind          TEXT    NOT NULL DEFAULT 'brokerage',  -- cash | brokerage | retirement | crypto
    currency      TEXT    NOT NULL DEFAULT 'USD',
    institution   TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- One row per (account, symbol). Cash is modelled as a holding with
-- asset_class='cash' so that every balance in the app is a holding and
-- deposits/transfers/buys are all just holding movements.
CREATE TABLE IF NOT EXISTS holdings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    symbol        TEXT    NOT NULL,
    name          TEXT    NOT NULL DEFAULT '',
    asset_class   TEXT    NOT NULL DEFAULT 'stock',      -- cash | stock | etf | crypto | manual
    quantity      REAL    NOT NULL DEFAULT 0,
    cost_basis    REAL    NOT NULL DEFAULT 0,            -- total money paid, in account currency
    manual_price  REAL,                                  -- used when asset_class='manual'
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT    NOT NULL DEFAULT (datetime('now')),
    kind            TEXT    NOT NULL,   -- deposit|withdraw|transfer|buy|sell|dca|adjust
    account_id      INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    to_account_id   INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    symbol          TEXT    NOT NULL DEFAULT '',
    quantity        REAL    NOT NULL DEFAULT 0,
    price           REAL    NOT NULL DEFAULT 0,
    amount          REAL    NOT NULL DEFAULT 0,          -- signed cash impact of the leg
    note            TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tx_ts ON transactions(ts DESC);
CREATE INDEX IF NOT EXISTS idx_tx_account ON transactions(account_id);

CREATE TABLE IF NOT EXISTS price_cache (
    symbol        TEXT PRIMARY KEY,
    price         REAL NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'USD',
    prev_close    REAL,
    name          TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    as_of         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dca_plans (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL DEFAULT 'Monthly DCA',
    day_of_month  INTEGER NOT NULL DEFAULT 1,
    enabled       INTEGER NOT NULL DEFAULT 1,
    funding_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- A fixed, editable amount of money routed each month to one account, and
-- optionally to one specific asset inside that account.
CREATE TABLE IF NOT EXISTS dca_allocations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id       INTEGER NOT NULL REFERENCES dca_plans(id) ON DELETE CASCADE,
    account_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    symbol        TEXT    NOT NULL DEFAULT 'USD',  -- 'USD' => leave as cash in the account
    asset_class   TEXT    NOT NULL DEFAULT 'stock',
    amount        REAL    NOT NULL DEFAULT 0,
    enabled       INTEGER NOT NULL DEFAULT 1
);

-- One row per plan per calendar month, so a run is idempotent.
CREATE TABLE IF NOT EXISTS dca_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id       INTEGER NOT NULL REFERENCES dca_plans(id) ON DELETE CASCADE,
    period        TEXT    NOT NULL,     -- YYYY-MM
    executed_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    total_amount  REAL    NOT NULL DEFAULT 0,
    detail        TEXT    NOT NULL DEFAULT '',
    UNIQUE (plan_id, period)
);

-- Daily snapshots of total net worth, for the dashboard trend line.
CREATE TABLE IF NOT EXISTS networth_history (
    day           TEXT PRIMARY KEY,     -- YYYY-MM-DD
    total         REAL NOT NULL,
    recorded_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    """Return a thread-local connection, creating the schema on first use."""
    db_path = path or DEFAULT_DB_PATH
    cached = getattr(_local, "conn", None)
    if cached is not None and getattr(_local, "path", None) == db_path:
        return cached
    if db_path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.commit()
    _local.conn = conn
    _local.path = db_path
    return conn


def reset_connection() -> None:
    """Drop the thread-local handle (used by tests between cases)."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.path = None


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block inside a transaction, rolling back on error."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def query(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, tuple(args)).fetchall()


def one(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> sqlite3.Row | None:
    return conn.execute(sql, tuple(args)).fetchone()


def execute(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> sqlite3.Cursor:
    return conn.execute(sql, tuple(args))
