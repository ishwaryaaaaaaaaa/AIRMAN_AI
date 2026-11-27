"""Level 2 contracts: immutable proposals and typed review handoffs.

Canonicalisation for proposal_hash: the full proposal (the hash is not a field),
changes sorted by flight_id, times in +05:30, evidence_refs sorted, then JSON
with sorted keys and no spaces, UTF-8, SHA-256.
"""

import json
import sqlite3
from datetime import datetime
from typing import Literal

from pydantic import Field

from skynet.clock import IST
from skynet.models import FlightChange, PlanInput, Policy, Record, Snapshot
from skynet.runs import canonical_hash


class Proposal(Record):
    proposal_id: str
    version: int
    run_id: str
    school_id: str
    base_id: str
    snapshot_revision: int
    policy_revision: int
    weather_evidence_id: str
    weather_version: int
    changes: tuple[FlightChange, ...]
    evidence_refs: tuple[str, ...]
    objective: tuple[int, int, int] | None  # None when the plan is invalid
    decision_summary: str

    def hash(self) -> str:
        return canonical_hash(self.model_dump(mode="json"))

    def plan(self) -> PlanInput:
        return PlanInput(
            snapshot_revision=self.snapshot_revision,
            policy_revision=self.policy_revision,
            weather_evidence_id=self.weather_evidence_id,
            weather_version=self.weather_version,
            changes=self.changes,
        )


class Issue(Record):
    code: str = Field(min_length=1)
    entity_ids: tuple[str, ...] = Field(min_length=1)
    evidence_refs: tuple[str, ...] = ()
    requested_change: str = Field(min_length=1)


class Review(Record):
    """Reviewer to coordinator. The first six fields must echo the request."""

    run_id: str
    proposal_id: str
    proposal_hash: str
    snapshot_revision: int
    school_id: str
    base_id: str
    decision: Literal["accept", "revise", "reject"]
    evidence_refs: tuple[str, ...] = Field(min_length=1)
    issues: tuple[Issue, ...] = ()
    summary: str = ""


def evidence_refs(
    plan: PlanInput, snapshot: Snapshot, policy: Policy, disruption
) -> tuple[str, ...]:
    """ID@version of every record the plan depends on. Built by the server."""
    refs = {
        f"{disruption.id}@{disruption.version}",
        f"{policy.policy_id}@{policy.version}",
        f"{plan.weather_evidence_id}@{plan.weather_version}",
    }
    for change in plan.changes:
        flight = snapshot.flights.get(change.flight_id)
        records = [
            flight,
            snapshot.aircraft.get(change.aircraft_id),
            snapshot.instructors.get(change.instructor_id),
            snapshot.students.get(flight.student_id) if flight else None,
        ]
        refs.update(f"{r.id}@{r.version}" for r in records if r)
    return tuple(sorted(refs))


def canonical_changes(plan: PlanInput) -> tuple[FlightChange, ...]:
    def local(change: FlightChange) -> FlightChange:
        times = {
            name: getattr(change, name).astimezone(IST)
            for name in ("start", "end")
            if getattr(change, name)
        }
        return change.model_copy(update=times)

    return tuple(sorted(map(local, plan.changes), key=lambda c: c.flight_id))


def save(conn: sqlite3.Connection, proposal: Proposal, check, at: datetime) -> str:
    digest = proposal.hash()
    conn.execute(
        "INSERT INTO proposals VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            proposal.proposal_id,
            proposal.run_id,
            proposal.version,
            digest,
            proposal.model_dump_json(),
            check.model_dump_json(),
            at.isoformat(),
        ),
    )
    return digest


def latest(conn: sqlite3.Connection, run_id: str) -> tuple[Proposal, str] | None:
    """The newest proposal and the hash recorded when it was created."""
    row = conn.execute(
        "SELECT hash, body FROM proposals WHERE run_id = ? "
        "ORDER BY version DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    return Proposal.model_validate_json(row["body"]), row["hash"]


def add_handoff(
    conn: sqlite3.Connection,
    run_id: str,
    at: datetime,
    sender: str,
    receiver: str,
    body: dict,
) -> None:
    conn.execute(
        "INSERT INTO handoffs (run_id, at, sender, receiver, body) "
        "VALUES (?, ?, ?, ?, ?)",
        (run_id, at.isoformat(), sender, receiver, json.dumps(body)),
    )


def history(conn: sqlite3.Connection, run_id: str) -> dict:
    """Everything a scoped reader may see. Check run ownership before calling."""
    versions = conn.execute(
        "SELECT hash, body, validation, created_at FROM proposals "
        "WHERE run_id = ? ORDER BY version",
        (run_id,),
    ).fetchall()
    handoffs = conn.execute(
        "SELECT at, sender, receiver, body FROM handoffs "
        "WHERE run_id = ? ORDER BY seq",
        (run_id,),
    ).fetchall()
    approval = conn.execute(
        "SELECT * FROM approvals WHERE run_id = ?", (run_id,)
    ).fetchone()
    return {
        "proposals": [
            {
                "proposal_hash": row["hash"],
                "created_at": row["created_at"],
                **json.loads(row["body"]),
                "violations": json.loads(row["validation"])["violations"],
            }
            for row in versions
        ],
        "handoffs": [
            {
                "at": row["at"],
                "from": row["sender"],
                "to": row["receiver"],
                "message": json.loads(row["body"]),
            }
            for row in handoffs
        ],
        "approval": dict(approval) if approval else None,
    }
