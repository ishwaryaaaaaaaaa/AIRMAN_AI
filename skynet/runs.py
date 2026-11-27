"""Durable run state, events and idempotent creation."""

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime

from skynet.db import transaction
from skynet.models import Scope


class IdempotencyConflict(Exception):
    """The key was already used with a different payload."""


def canonical_hash(value: object) -> str:
    """SHA-256 of JSON with sorted keys, no spaces, UTF-8."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _request_hash(level: int, disruption_id: str) -> str:
    return canonical_hash({"level": level, "disruption_id": disruption_id})


def reject_changed_payload(
    conn: sqlite3.Connection,
    *,
    scope: Scope,
    actor_id: str,
    level: int,
    disruption_id: str,
    key: str,
) -> None:
    """A reused key is a conflict even if the new payload is otherwise invalid."""
    row = conn.execute(
        "SELECT request_hash FROM idempotency WHERE actor_id = ? AND school_id = ? "
        "AND base_id = ? AND operation = 'create_run' AND key = ?",
        (actor_id, scope.school_id, scope.base_id, key),
    ).fetchone()
    if row and row["request_hash"] != _request_hash(level, disruption_id):
        raise IdempotencyConflict


def create_run(
    conn: sqlite3.Connection,
    *,
    scope: Scope,
    actor_id: str,
    level: int,
    disruption_id: str,
    key: str,
    now: datetime,
) -> tuple[str, bool]:
    """Return (run_id, created). The key and the run are saved together."""
    request_hash = _request_hash(level, disruption_id)
    owner = (actor_id, scope.school_id, scope.base_id, "create_run", key)
    with transaction(conn, write=True):
        row = conn.execute(
            "SELECT request_hash, response FROM idempotency WHERE actor_id = ? "
            "AND school_id = ? AND base_id = ? AND operation = ? AND key = ?",
            owner,
        ).fetchone()
        if row:
            if row["request_hash"] != request_hash:
                raise IdempotencyConflict
            return json.loads(row["response"])["run_id"], False
        run_id = f"run-{uuid.uuid4().hex}"
        conn.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, 'queued', 'queued', "
            "NULL, NULL, ?)",
            (
                run_id,
                scope.school_id,
                scope.base_id,
                actor_id,
                level,
                disruption_id,
                now.isoformat(),
            ),
        )
        conn.execute(
            "INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*owner, request_hash, json.dumps({"run_id": run_id})),
        )
    return run_id, True


def set_state(
    conn: sqlite3.Connection,
    run_id: str,
    state: str,
    step: str,
    reason_code: str | None = None,
    result: dict | None = None,
) -> None:
    conn.execute(
        "UPDATE runs SET state = ?, step = ?, reason_code = ?, "
        "result = COALESCE(?, result) WHERE run_id = ?",
        (state, step, reason_code, json.dumps(result) if result else None, run_id),
    )


def add_event(
    conn: sqlite3.Connection, run_id: str, at: datetime, kind: str, /, **fields
) -> None:
    conn.execute(
        "INSERT INTO run_events (run_id, at, body) VALUES (?, ?, ?)",
        (run_id, at.isoformat(), json.dumps({"type": kind, **fields})),
    )


def get_run(conn: sqlite3.Connection, scope: Scope, run_id: str) -> dict | None:
    """None for unknown and foreign runs alike, so IDs cannot be probed."""
    row = conn.execute(
        "SELECT * FROM runs WHERE run_id = ? AND school_id = ? AND base_id = ?",
        (run_id, scope.school_id, scope.base_id),
    ).fetchone()
    if row is None:
        return None
    events = conn.execute(
        "SELECT at, body FROM run_events WHERE run_id = ? ORDER BY seq", (run_id,)
    ).fetchall()
    run = dict(row)
    run["result"] = json.loads(row["result"]) if row["result"] else None
    run["events"] = [{"at": e["at"], **json.loads(e["body"])} for e in events]
    return run


def fail_interrupted(conn: sqlite3.Connection) -> int:
    """On startup, unfinished runs fail explicitly. Nothing is resumed or applied.

    Assumes one server process per database.
    """
    return conn.execute(
        "UPDATE runs SET state = 'failed', reason_code = 'INTERRUPTED_BY_RESTART' "
        "WHERE state IN ('queued', 'running')"
    ).rowcount
