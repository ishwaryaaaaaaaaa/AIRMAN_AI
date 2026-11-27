"""Fixture seeding and scoped reads.

Every read takes a Scope that the caller derived from a verified identity.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

from skynet.db import transaction
from skynet.models import (
    Aircraft,
    Disruption,
    Flight,
    Instructor,
    Policy,
    Scope,
    Snapshot,
    Student,
    Weather,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

ROSTER_KINDS = {
    "aircraft": Aircraft,
    "instructors": Instructor,
    "students": Student,
    "flights": Flight,
}


def _load(name: str, data_dir: Path) -> Any:
    return json.loads((data_dir / name).read_text(encoding="utf-8"))


def _put(conn, scope: Scope, kind: str, key: str, version: int, body: dict) -> None:
    conn.execute(
        "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?)",
        (scope.school_id, scope.base_id, kind, key, version, json.dumps(body)),
    )


def seed(conn: sqlite3.Connection, data_dir: Path = DATA_DIR) -> None:
    """Reset the database to the fixtures. Development command, never a tool."""
    snapshot = _load("snapshot.json", data_dir)
    weather = _load("weather.json", data_dir)
    disruption = _load("disruption.json", data_dir)
    policy = Policy.model_validate(_load("policies.json", data_dir))

    with transaction(conn, write=True):
        for table in (
            "records",
            "scopes",
            "policy",
            "runs",
            "run_events",
            "idempotency",
            "proposals",
            "handoffs",
            "approvals",
            "applied",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("INSERT INTO policy VALUES (1, ?)", (policy.model_dump_json(),))

        # The foreign school is stored under its own scope so isolation is real.
        for block in (snapshot, snapshot["foreign_scope"]):
            scope = Scope(school_id=block["school_id"], base_id=block["base_id"])
            conn.execute(
                "INSERT INTO scopes VALUES (?, ?, ?, ?)",
                (
                    scope.school_id,
                    scope.base_id,
                    snapshot["snapshot_revision"],
                    snapshot["policy_revision"],
                ),
            )
            for kind in ROSTER_KINDS:
                for item in block.get(kind, []):
                    _put(conn, scope, kind, item["id"], item["version"], item)

        for kind, key, item in (
            ("weather", "current", weather),
            ("disruption", disruption["id"], disruption),
        ):
            scope = Scope(school_id=item["school_id"], base_id=item["base_id"])
            _put(conn, scope, kind, key, item["version"], item)


def read_policy(conn: sqlite3.Connection) -> Policy:
    row = conn.execute("SELECT body FROM policy").fetchone()
    if row is None:
        raise LookupError("database is not seeded")
    return Policy.model_validate_json(row["body"])


def _rows(conn, scope: Scope, kind: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, body FROM records "
        "WHERE school_id = ? AND base_id = ? AND kind = ? ORDER BY id",
        (scope.school_id, scope.base_id, kind),
    ).fetchall()


def read_snapshot(conn: sqlite3.Connection, scope: Scope) -> Snapshot:
    """Consistent view of one scope. Call inside a transaction to compose it."""
    if not conn.in_transaction:
        with transaction(conn):
            return read_snapshot(conn, scope)

    meta = conn.execute(
        "SELECT * FROM scopes WHERE school_id = ? AND base_id = ?",
        (scope.school_id, scope.base_id),
    ).fetchone()
    if meta is None:
        raise LookupError("unknown scope")
    collections = {
        kind: {
            row["id"]: model.model_validate_json(row["body"])
            for row in _rows(conn, scope, kind)
        }
        for kind, model in ROSTER_KINDS.items()
    }
    return Snapshot(
        scope=scope,
        snapshot_revision=meta["snapshot_revision"],
        policy_revision=meta["policy_revision"],
        **collections,
    )


def read_weather(conn: sqlite3.Connection, scope: Scope) -> Weather | None:
    rows = _rows(conn, scope, "weather")
    return Weather.model_validate_json(rows[0]["body"]) if rows else None


def read_disruption(
    conn: sqlite3.Connection, scope: Scope, disruption_id: str
) -> Disruption | None:
    for row in _rows(conn, scope, "disruption"):
        if row["id"] == disruption_id:
            return Disruption.model_validate_json(row["body"])
    return None


def write_flight(
    conn: sqlite3.Connection, scope: Scope, flight_id: str, fields: dict
) -> None:
    """Used by apply, inside its write transaction."""
    where = (scope.school_id, scope.base_id, "flights", flight_id)
    row = conn.execute(
        "SELECT version, body FROM records "
        "WHERE school_id = ? AND base_id = ? AND kind = ? AND id = ?",
        where,
    ).fetchone()
    version = row["version"] + 1
    body = json.dumps(json.loads(row["body"]) | fields | {"version": version})
    Flight.model_validate_json(body)
    conn.execute(
        "UPDATE records SET version = ?, body = ? "
        "WHERE school_id = ? AND base_id = ? AND kind = ? AND id = ?",
        (version, body, *where),
    )


def bump_revision(conn: sqlite3.Connection, scope: Scope) -> int:
    """Every roster or evidence writer calls this inside its write transaction."""
    where = (scope.school_id, scope.base_id)
    conn.execute(
        "UPDATE scopes SET snapshot_revision = snapshot_revision + 1 "
        "WHERE school_id = ? AND base_id = ?",
        where,
    )
    return conn.execute(
        "SELECT snapshot_revision FROM scopes WHERE school_id = ? AND base_id = ?",
        where,
    ).fetchone()[0]


def update_record(
    conn: sqlite3.Connection, scope: Scope, kind: str, key: str, **fields: Any
) -> int:
    """Maintenance/evidence writer for tests and dev. Not available to agents.

    Bumps the record version and the scoped snapshot revision together, using
    the same write lock that apply will use. Returns the new revision.
    """
    where = (scope.school_id, scope.base_id, kind, key)
    with transaction(conn, write=True):
        row = conn.execute(
            "SELECT version, body FROM records "
            "WHERE school_id = ? AND base_id = ? AND kind = ? AND id = ?",
            where,
        ).fetchone()
        if row is None:
            raise LookupError(f"no {kind} record {key} in scope")
        version = row["version"] + 1
        body = json.loads(row["body"]) | fields | {"version": version}
        model = (ROSTER_KINDS | {"weather": Weather}).get(kind)
        if model:
            model.model_validate_json(json.dumps(body))
        conn.execute(
            "UPDATE records SET version = ?, body = ? "
            "WHERE school_id = ? AND base_id = ? AND kind = ? AND id = ?",
            (version, json.dumps(body), *where),
        )
        return bump_revision(conn, scope)
