"""Dispatcher approval and atomic apply. No model is involved anywhere here.

Callers must already have checked the role and that the run is in scope.
"""

import json
import sqlite3
from datetime import datetime, timedelta

from skynet import proposals, rules, runs, store
from skynet.budget import Budget, Stop
from skynet.clock import Clock
from skynet.db import transaction
from skynet.identity import Identity
from skynet.tools import DbWeatherSource, ToolRunner, WeatherSource

APPLY_SECONDS = 5


class Refused(Exception):
    """A safe, stable refusal. `status` is the HTTP status."""

    def __init__(self, status: int, code: str, *, stale: bool = False):
        super().__init__(code)
        self.status = status
        self.code = code
        self.stale = stale  # the run can never be applied; mark it


def approve(
    conn: sqlite3.Connection,
    who: Identity,
    run_id: str,
    *,
    proposal_hash: str,
    expected_snapshot_revision: int,
    decision: str,
    clock: Clock,
    key: str | None = None,
) -> dict:
    payload = {
        "run_id": run_id,
        "proposal_hash": proposal_hash,
        "expected_snapshot_revision": expected_snapshot_revision,
        "decision": decision,
    }
    owner = _owner(who, "approve", key) if key else None
    if owner and (done := _reserve(conn, owner, payload)):
        return done

    try:
        with transaction(conn, write=True):
            run = _level_2_run(conn, who, run_id)
            if run["state"] != "awaiting_approval":
                raise Refused(409, "NOT_AWAITING_APPROVAL")
            proposal = _checked_proposal(
                conn, run_id, proposal_hash, expected_snapshot_revision
            )
            snapshot = store.read_snapshot(conn, who.scope)
            if snapshot.snapshot_revision != proposal.snapshot_revision:
                raise Refused(409, "STALE_SNAPSHOT", stale=True)

            now = clock.now()
            ttl = timedelta(minutes=store.read_policy(conn).approval_ttl_minutes)
            existing = _approval(conn, run_id)
            if (
                decision == "approve"
                and existing
                and existing["actor_id"] == who.actor_id
                and now < datetime.fromisoformat(existing["expires_at"])
            ):
                outcome = _approval_view(existing)  # same approval, same expiry
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO approvals VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        proposal.proposal_id,
                        proposal_hash,
                        who.actor_id,
                        decision,
                        proposal.snapshot_revision,
                        proposal.policy_revision,
                        proposal.weather_version,
                        json.dumps(proposal.evidence_refs),
                        now.isoformat(),
                        (now + ttl).isoformat(),
                    ),
                )
                outcome = _approval_view(_approval(conn, run_id))
                if decision == "reject":
                    runs.set_state(
                        conn, run_id, "rejected", "finished", "DISPATCHER_REJECTED"
                    )
                else:
                    runs.set_state(conn, run_id, "awaiting_approval", "approved")
                _audit(conn, run_id, now, who, "approval", **outcome)
            if owner:
                _record(conn, owner, outcome)
            return outcome
    except Refused as refused:
        _after_refusal(conn, who, run_id, clock, "approve", refused)
        raise


def apply(
    conn: sqlite3.Connection,
    who: Identity,
    run_id: str,
    *,
    proposal_hash: str,
    expected_snapshot_revision: int,
    key: str,
    clock: Clock,
    weather_source: WeatherSource | None = None,
) -> dict:
    payload = {
        "run_id": run_id,
        "proposal_hash": proposal_hash,
        "expected_snapshot_revision": expected_snapshot_revision,
    }
    owner = _owner(who, "apply", key)
    # A committed apply is answered from its record before any revision check.
    if done := _reserve(conn, owner, payload):
        return done

    try:
        run = _level_2_run(conn, who, run_id)
        _require_approval(conn, who, run, proposal_hash, clock)

        # Dependencies are read before the write lock, within a short budget.
        policy = store.read_policy(conn)
        budget = Budget(policy, clock, seconds=APPLY_SECONDS)
        fetcher = ToolRunner(
            conn,
            who.scope,
            run_id,
            run["disruption_id"],
            budget,
            weather_source or DbWeatherSource(),
            lambda kind, **fields: _audit(
                conn, run_id, clock.now(), who, kind, **fields
            ),
        )
        try:
            weather = fetcher.fetch_weather(charge=budget.check_deadline)
        except Stop as stop:
            if stop.code in ("WEATHER_STALE", "WEATHER_NOT_CLEAR"):
                raise Refused(409, stop.code, stale=True) from stop
            raise Refused(503, stop.code) from stop

        with transaction(conn, write=True):
            # Everything is checked again while holding the database write lock.
            if done := _recorded(conn, owner):
                return done
            run = _level_2_run(conn, who, run_id)
            approval = _require_approval(conn, who, run, proposal_hash, clock)
            proposal = _checked_proposal(
                conn, run_id, proposal_hash, expected_snapshot_revision
            )
            snapshot = store.read_snapshot(conn, who.scope)
            if snapshot.snapshot_revision != approval["snapshot_revision"]:
                raise Refused(409, "STALE_SNAPSHOT", stale=True)
            if snapshot.policy_revision != approval["policy_revision"]:
                raise Refused(409, "STALE_POLICY", stale=True)
            if weather.version != approval["weather_version"]:
                raise Refused(409, "STALE_WEATHER_EVIDENCE", stale=True)
            disruption = store.read_disruption(conn, who.scope, run["disruption_id"])
            check = rules.validate(
                proposal.plan(),
                snapshot=snapshot,
                policy=store.read_policy(conn),
                weather=weather,
                affected=disruption.affected_flight_ids,
                now=clock.now(),
            )
            if not check.valid:
                raise Refused(409, check.violations[0].code.value, stale=True)
            if budget.remaining() <= 0:
                raise Refused(503, "DEADLINE_EXCEEDED")

            outcome = _write_roster(conn, who, run, proposal, proposal_hash)
            _record(conn, owner, outcome)
            runs.set_state(conn, run_id, "applied", "finished")
            _audit(conn, run_id, clock.now(), who, "apply", **outcome)
        return outcome
    except Refused as refused:
        _after_refusal(conn, who, run_id, clock, "apply", refused)
        raise


def _write_roster(conn, who, run, proposal, proposal_hash) -> dict:
    scope = who.scope
    try:
        conn.execute(
            "INSERT INTO applied VALUES (?, ?, ?, ?)",
            (scope.school_id, scope.base_id, run["disruption_id"], run["run_id"]),
        )
    except sqlite3.IntegrityError as error:
        raise Refused(409, "DISRUPTION_ALREADY_RECOVERED", stale=True) from error
    for change in proposal.changes:
        fields = change.model_dump(mode="json", exclude={"flight_id", "reason"})
        store.write_flight(conn, scope, change.flight_id, fields)
    after = store.bump_revision(conn, scope)
    return {
        "status": "applied",
        "run_id": run["run_id"],
        "proposal_id": proposal.proposal_id,
        "proposal_hash": proposal_hash,
        "revision_before": proposal.snapshot_revision,
        "revision_after": after,
        "changed_flight_ids": [c.flight_id for c in proposal.changes],
    }


def _level_2_run(conn, who: Identity, run_id: str) -> dict:
    run = runs.get_run(conn, who.scope, run_id)
    if run is None:
        raise Refused(404, "NOT_FOUND")
    if run["level"] != 2:
        raise Refused(409, "LEVEL_1_IS_READ_ONLY")
    return run


def _checked_proposal(conn, run_id, proposal_hash, expected_revision):
    found = proposals.latest(conn, run_id)
    if found is None:
        raise Refused(409, "NO_PROPOSAL")
    proposal, recorded_hash = found
    # Recomputed, so an edited stored proposal can never be used.
    if proposal.hash() != recorded_hash:
        raise Refused(409, "PROPOSAL_MODIFIED", stale=True)
    if proposal_hash != recorded_hash:
        raise Refused(409, "PROPOSAL_HASH_MISMATCH")
    if expected_revision != proposal.snapshot_revision:
        raise Refused(409, "SNAPSHOT_REVISION_MISMATCH")
    return proposal


def _approval(conn, run_id) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM approvals WHERE run_id = ?", (run_id,)
    ).fetchone()


def _require_approval(conn, who, run, proposal_hash, clock) -> sqlite3.Row:
    if run["state"] == "applied":
        raise Refused(409, "ALREADY_APPLIED")
    if run["state"] != "awaiting_approval":
        raise Refused(409, f"RUN_IS_{run['state'].upper()}")
    approval = _approval(conn, run["run_id"])
    if approval is None or approval["decision"] != "approve":
        raise Refused(409, "NOT_APPROVED")
    if approval["actor_id"] != who.actor_id:
        raise Refused(403, "APPROVED_BY_ANOTHER_ACTOR")
    if approval["proposal_hash"] != proposal_hash:
        raise Refused(409, "PROPOSAL_HASH_MISMATCH")
    if clock.now() >= datetime.fromisoformat(approval["expires_at"]):
        raise Refused(409, "APPROVAL_EXPIRED")
    return approval


def _approval_view(row: sqlite3.Row) -> dict:
    return {
        "decision": row["decision"],
        "run_id": row["run_id"],
        "proposal_id": row["proposal_id"],
        "proposal_hash": row["proposal_hash"],
        "snapshot_revision": row["snapshot_revision"],
        "approved_by": row["actor_id"],
        "approved_at": row["approved_at"],
        "expires_at": row["expires_at"],
    }


def _audit(conn, run_id, at, who: Identity, kind: str, /, **fields) -> None:
    runs.add_event(
        conn,
        run_id,
        at,
        kind,
        actor_id=who.actor_id,
        school_id=who.scope.school_id,
        base_id=who.scope.base_id,
        **({"step": kind} | fields),
    )


def _after_refusal(conn, who, run_id, clock, operation, refused: Refused) -> None:
    """Runs after the rollback. Only a run still waiting can become stale."""
    if refused.status == 404:
        return
    with transaction(conn, write=True):
        run = runs.get_run(conn, who.scope, run_id)
        if run is None:
            return
        if refused.stale and run["state"] == "awaiting_approval":
            runs.set_state(conn, run_id, "stale", "finished", refused.code)
        _audit(
            conn,
            run_id,
            clock.now(),
            who,
            f"{operation}_refused",
            reason_code=refused.code,
        )


def _owner(who: Identity, operation: str, key: str) -> tuple:
    return (who.actor_id, who.scope.school_id, who.scope.base_id, operation, key)


def _recorded(conn, owner) -> dict | None:
    row = conn.execute(
        "SELECT response FROM idempotency WHERE actor_id = ? AND school_id = ? "
        "AND base_id = ? AND operation = ? AND key = ?",
        owner,
    ).fetchone()
    return json.loads(row["response"]) if row else None


def _reserve(conn, owner, payload: dict) -> dict | None:
    """Bind the key to this payload. Return the outcome if it already succeeded."""
    request_hash = runs.canonical_hash(payload)
    with transaction(conn, write=True):
        row = conn.execute(
            "SELECT request_hash, response FROM idempotency WHERE actor_id = ? "
            "AND school_id = ? AND base_id = ? AND operation = ? AND key = ?",
            owner,
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?, 'null')",
                (*owner, request_hash),
            )
            return None
        if row["request_hash"] != request_hash:
            raise runs.IdempotencyConflict
        return json.loads(row["response"])


def _record(conn, owner, outcome: dict) -> None:
    conn.execute(
        "UPDATE idempotency SET response = ? WHERE actor_id = ? AND school_id = ? "
        "AND base_id = ? AND operation = ? AND key = ?",
        (json.dumps(outcome), *owner),
    )
