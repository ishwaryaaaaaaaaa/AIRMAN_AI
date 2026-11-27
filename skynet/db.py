"""SQLite connection and transaction handling."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS scopes (
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    snapshot_revision INTEGER NOT NULL,
    policy_revision INTEGER NOT NULL,
    PRIMARY KEY (school_id, base_id)
);
CREATE TABLE IF NOT EXISTS records (
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (school_id, base_id, kind, id)
);
CREATE TABLE IF NOT EXISTS policy (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    level INTEGER NOT NULL,
    disruption_id TEXT NOT NULL,
    state TEXT NOT NULL,
    step TEXT NOT NULL,
    reason_code TEXT,
    result TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    at TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
    actor_id TEXT NOT NULL,
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (actor_id, school_id, base_id, operation, key)
);
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    hash TEXT NOT NULL,
    body TEXT NOT NULL,
    validation TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (run_id, version)
);
CREATE TABLE IF NOT EXISTS handoffs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    at TEXT NOT NULL,
    sender TEXT NOT NULL,
    receiver TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    run_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    proposal_hash TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    snapshot_revision INTEGER NOT NULL,
    policy_revision INTEGER NOT NULL,
    weather_version INTEGER NOT NULL,
    evidence_refs TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
-- One applied recovery per disruption, enforced by the database.
CREATE TABLE IF NOT EXISTS applied (
    school_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    disruption_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY (school_id, base_id, disruption_id)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    # isolation_level=None: transactions are opened explicitly below.
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, *, write: bool = False) -> Iterator[None]:
    """All-or-nothing block.

    Writers use BEGIN IMMEDIATE, which takes the database write lock before the
    first read, so two writers (apply, maintenance) cannot both act on the same
    snapshot revision, even from different processes.
    """
    conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
