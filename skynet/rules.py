"""Deterministic operating rules. No model output can override these.

All limits come from the policy record, never from constants here.
"""

from collections.abc import Collection
from datetime import datetime, timedelta
from itertools import combinations

from skynet.models import (
    Code,
    Flight,
    FlightChange,
    Objective,
    PlanInput,
    Policy,
    Scope,
    Snapshot,
    ValidationResult,
    Violation,
    Weather,
)

MINUTE = timedelta(minutes=1)


class _Report:
    def __init__(self) -> None:
        self.violations: list[Violation] = []

    def add(self, code: Code, message: str, *entity_ids: str) -> None:
        self.violations.append(
            Violation(code=code, entity_ids=entity_ids, message=message)
        )


def validate(
    plan: PlanInput,
    *,
    snapshot: Snapshot,
    policy: Policy,
    weather: Weather | None,
    affected: Collection[str],
    now: datetime,
) -> ValidationResult:
    report = _Report()
    _check_revisions(report, plan, snapshot, weather)
    _check_weather_current(report, policy, snapshot.scope, weather, now)
    changes = _check_change_set(report, plan, snapshot, affected)

    # The final roster is the current one with the proposed changes merged in.
    roster = dict(snapshot.flights)
    for flight_id, change in changes.items():
        original = snapshot.flights[flight_id]
        if change.status == "deferred":
            _check_deferred(report, change)
            roster[flight_id] = original.model_copy(
                update=dict(
                    status="deferred",
                    start=None,
                    end=None,
                    aircraft_id=None,
                    instructor_id=None,
                )
            )
            continue
        missing = [
            name
            for name in ("start", "end", "aircraft_id", "instructor_id")
            if getattr(change, name) is None
        ]
        if missing:
            report.add(Code.MISSING_FIELD, f"missing {', '.join(missing)}", flight_id)
            continue
        if original.start is None or original.end is None:
            report.add(
                Code.NO_ORIGINAL_TIME,
                "flight is already deferred, so its delay cannot be checked",
                flight_id,
            )
            continue
        roster[flight_id] = original.model_copy(
            update=dict(
                status="scheduled",
                start=change.start,
                end=change.end,
                aircraft_id=change.aircraft_id,
                instructor_id=change.instructor_id,
            )
        )
        _check_timing(report, policy, original, roster[flight_id])
        _check_resources(report, policy, snapshot, roster[flight_id])
        _check_weather_covers(report, weather, roster[flight_id])

    moved = {
        fid
        for fid, c in changes.items()
        if c.status == "scheduled" and roster[fid] is not snapshot.flights[fid]
    }
    _check_conflicts(report, policy, roster, moved)
    _check_instructor_minutes(report, snapshot, roster, moved)

    valid = not report.violations
    return ValidationResult(
        valid=valid,
        violations=tuple(report.violations),
        objective=_objective(snapshot, roster, affected) if valid else None,
        snapshot_revision=snapshot.snapshot_revision,
    )


def _check_revisions(report, plan, snapshot, weather) -> None:
    if plan.snapshot_revision != snapshot.snapshot_revision:
        report.add(
            Code.STALE_SNAPSHOT,
            f"plan uses revision {plan.snapshot_revision}, "
            f"current is {snapshot.snapshot_revision}",
        )
    if plan.policy_revision != snapshot.policy_revision:
        report.add(Code.STALE_POLICY, "policy revision changed")
    if weather and (plan.weather_evidence_id, plan.weather_version) != (
        weather.evidence_id,
        weather.version,
    ):
        report.add(
            Code.STALE_WEATHER_EVIDENCE,
            "plan cites different weather evidence than the current record",
            weather.evidence_id,
        )


def weather_problems(
    policy: Policy, scope: Scope, weather: Weather | None, now: datetime
) -> tuple[Violation, ...]:
    """Reasons this evidence cannot be treated as current clear weather."""
    report = _Report()
    _check_weather_current(report, policy, scope, weather, now)
    return tuple(report.violations)


def _check_weather_current(report, policy, scope, weather, now) -> None:
    # Checked even for all-deferred plans: unknown evidence blocks readiness.
    if weather is None:
        report.add(Code.WEATHER_UNKNOWN, "no usable weather evidence")
        return
    wid = weather.evidence_id
    if (weather.school_id, weather.base_id) != (scope.school_id, scope.base_id):
        report.add(Code.WEATHER_SCOPE, "weather belongs to another scope", wid)
    if weather.status != "clear":
        report.add(Code.WEATHER_NOT_CLEAR, f"status is {weather.status!r}", wid)
    age = now - weather.observed_at
    if age < timedelta(0) or age > policy.weather_max_age_minutes * MINUTE:
        report.add(
            Code.WEATHER_STALE,
            f"observed {age // MINUTE} minutes ago, limit is "
            f"{policy.weather_max_age_minutes}",
            wid,
        )


def _check_change_set(report, plan, snapshot, affected) -> dict[str, FlightChange]:
    changes: dict[str, FlightChange] = {}
    seen: set[str] = set()
    for change in plan.changes:
        fid = change.flight_id
        if fid in seen:
            report.add(Code.DUPLICATE_FLIGHT, "flight listed twice", fid)
            continue
        seen.add(fid)
        if fid not in snapshot.flights:
            report.add(Code.UNKNOWN_FLIGHT, "no such flight in scope", fid)
        elif fid not in affected:
            report.add(Code.FLIGHT_NOT_AFFECTED, "flight may not be changed", fid)
        else:
            changes[fid] = change
    for fid in sorted(set(affected) - seen):
        report.add(
            Code.MISSING_AFFECTED_FLIGHT,
            "affected flight must be rescheduled or explicitly deferred",
            fid,
        )
    return changes


def _check_deferred(report, change: FlightChange) -> None:
    if not change.reason.strip():
        report.add(
            Code.DEFERRED_WITHOUT_REASON, "deferral needs a reason", change.flight_id
        )
    if any((change.start, change.end, change.aircraft_id, change.instructor_id)):
        report.add(
            Code.DEFERRED_HAS_RESERVATION,
            "deferred flight must not hold time or resources",
            change.flight_id,
        )


def _check_timing(report, policy: Policy, old: Flight, new: Flight) -> None:
    delay = new.start - old.start
    if delay < timedelta(0):
        report.add(Code.EARLY_START, "starts before its original time", new.id)
    if delay > policy.max_delay_minutes * MINUTE:
        report.add(
            Code.DELAY_TOO_LONG,
            f"delayed {delay // MINUTE} min, limit {policy.max_delay_minutes}",
            new.id,
        )
    if delay % (policy.slot_increment_minutes * MINUTE):
        report.add(
            Code.BAD_TIME_SLOT,
            f"delay must be a multiple of {policy.slot_increment_minutes} min",
            new.id,
        )
    if new.end - new.start != old.end - old.start:
        report.add(Code.DURATION_CHANGED, "duration must stay the same", new.id)


def _check_resources(report, policy: Policy, snapshot: Snapshot, flight: Flight) -> None:
    aircraft = snapshot.aircraft.get(flight.aircraft_id)
    instructor = snapshot.instructors.get(flight.instructor_id)
    student = snapshot.students.get(flight.student_id)

    if aircraft is None:
        report.add(
            Code.UNKNOWN_AIRCRAFT, "not in scope", flight.id, flight.aircraft_id
        )
    else:
        # Only "operational" is usable; estimated repair times are never read.
        if aircraft.state != "operational":
            report.add(
                Code.AIRCRAFT_NOT_OPERATIONAL,
                f"aircraft is {aircraft.state}",
                flight.id,
                aircraft.id,
            )
        if flight.module not in aircraft.modules:
            report.add(
                Code.AIRCRAFT_MODULE,
                f"does not support {flight.module}",
                flight.id,
                aircraft.id,
            )

    if instructor is None:
        report.add(
            Code.UNKNOWN_INSTRUCTOR, "not in scope", flight.id, flight.instructor_id
        )
    elif flight.module not in instructor.modules:
        report.add(
            Code.INSTRUCTOR_MODULE,
            f"not qualified for {flight.module}",
            flight.id,
            instructor.id,
        )

    required = policy.module_prerequisites.get(flight.module)
    if student is None:
        report.add(Code.UNKNOWN_STUDENT, "not in scope", flight.id, flight.student_id)
    elif required is None or not set(required) <= set(student.completed_prerequisites):
        report.add(
            Code.STUDENT_PREREQUISITE,
            f"prerequisites for {flight.module} not met or unknown",
            flight.id,
            student.id,
        )

    for resource in (aircraft, instructor, student):
        if resource is None:
            continue
        start, end = resource.available_from, resource.available_to
        if start is None or end is None or flight.start < start or flight.end > end:
            report.add(
                Code.OUTSIDE_AVAILABILITY,
                f"{resource.id} is not available for the whole flight",
                flight.id,
                resource.id,
            )


def _check_weather_covers(report, weather: Weather | None, flight: Flight) -> None:
    if weather and (
        flight.start < weather.valid_from or flight.end > weather.valid_to
    ):
        report.add(
            Code.WEATHER_NOT_COVERING,
            "weather validity does not cover the whole flight",
            flight.id,
            weather.evidence_id,
        )


def _check_conflicts(report, policy: Policy, roster, moved: set[str]) -> None:
    resources = (
        ("aircraft_id", Code.AIRCRAFT_CONFLICT, policy.aircraft_buffer_minutes),
        ("instructor_id", Code.INSTRUCTOR_CONFLICT, policy.instructor_buffer_minutes),
        ("student_id", Code.STUDENT_CONFLICT, policy.student_buffer_minutes),
    )
    active = [f for f in roster.values() if f.status == "scheduled"]
    for a, b in combinations(active, 2):
        if not {a.id, b.id} & moved:
            continue
        for field, code, buffer_minutes in resources:
            shared = getattr(a, field)
            if shared != getattr(b, field):
                continue
            # Half-open intervals: touching is fine when the buffer is zero.
            gap = buffer_minutes * MINUTE
            if a.start < b.end + gap and b.start < a.end + gap:
                report.add(
                    code,
                    f"{shared} needs {buffer_minutes} min between flights",
                    a.id,
                    b.id,
                    shared,
                )


def _check_instructor_minutes(report, snapshot, roster, moved: set[str]) -> None:
    for instructor_id in sorted({roster[f].instructor_id for f in moved}):
        instructor = snapshot.instructors.get(instructor_id)
        if instructor is None:
            continue
        flown = sum(
            (f.end - f.start) // MINUTE
            for f in roster.values()
            if f.status == "scheduled" and f.instructor_id == instructor_id
        )
        total = instructor.previous_flight_minutes + flown
        if total > instructor.max_daily_flight_minutes:
            report.add(
                Code.INSTRUCTOR_MINUTES,
                f"{total} min exceeds {instructor.max_daily_flight_minutes}",
                instructor_id,
            )


def _objective(snapshot: Snapshot, roster, affected) -> Objective:
    deferred = delay = substitutions = 0
    for fid in affected:
        old, new = snapshot.flights[fid], roster[fid]
        if new.status == "deferred":
            deferred += 1
            continue
        delay += old.priority * ((new.start - old.start) // MINUTE)
        substitutions += old.aircraft_id != new.aircraft_id
        substitutions += old.instructor_id != new.instructor_id
    return Objective(
        deferred_count=deferred,
        weighted_delay_minutes=delay,
        substitutions=substitutions,
    )
