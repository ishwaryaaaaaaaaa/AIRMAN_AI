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
