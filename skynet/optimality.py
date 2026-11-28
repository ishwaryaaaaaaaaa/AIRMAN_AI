"""Brute-force check: is the agent's plan the best one the rules allow?

Runs on the server only after the agent has finished. Its result goes to the
dispatcher; no model or tool ever receives it, and it never replaces the
agent's plan. "Best" means best under rules.validate and the objective order.
"""

from collections.abc import Collection, Iterator
from datetime import datetime, timedelta
from itertools import product

from skynet import rules
from skynet.models import (
    Flight,
    FlightChange,
    PlanInput,
    Policy,
    Snapshot,
    Weather,
)

# The search grows exponentially with affected flights. Two flights need about
# 1,800 combinations; above this limit we say "not checked" instead of waiting.
MAX_COMBINATIONS = 20_000


def _options(
    flight: Flight, snapshot: Snapshot, policy: Policy
) -> Iterator[FlightChange]:
    yield FlightChange(flight_id=flight.id, status="deferred", reason="no capacity")
    if flight.start is None or flight.end is None:
        return
    step = policy.slot_increment_minutes
    for minutes, aircraft, instructor in product(
        range(0, policy.max_delay_minutes + 1, step),
        snapshot.aircraft,
        snapshot.instructors,
    ):
        shift = timedelta(minutes=minutes)
        yield FlightChange(
            flight_id=flight.id,
            status="scheduled",
            start=flight.start + shift,
            end=flight.end + shift,
            aircraft_id=aircraft,
            instructor_id=instructor,
        )


def combinations_needed(
    snapshot: Snapshot, policy: Policy, affected: Collection[str]
) -> int:
    slots = policy.max_delay_minutes // policy.slot_increment_minutes + 1
    per_flight = slots * len(snapshot.aircraft) * len(snapshot.instructors) + 1
    return per_flight ** len(affected)


def all_valid_plans(
    *,
    snapshot: Snapshot,
    policy: Policy,
    weather: Weather,
    affected: Collection[str],
    now: datetime,
) -> list[tuple[tuple[int, int, int], PlanInput]]:
    """Every valid plan as (objective, plan), best first."""
    found = []
    choices = [_options(snapshot.flights[f], snapshot, policy) for f in affected]
    for changes in product(*choices):
        plan = PlanInput(
            snapshot_revision=snapshot.snapshot_revision,
            policy_revision=snapshot.policy_revision,
            weather_evidence_id=weather.evidence_id,
            weather_version=weather.version,
            changes=changes,
        )
        result = rules.validate(
            plan,
            snapshot=snapshot,
            policy=policy,
            weather=weather,
            affected=affected,
            now=now,
        )
        if result.valid and result.objective:
            found.append((result.objective.as_tuple(), plan))
    return sorted(found, key=lambda pair: pair[0])


def check(
    proposed: tuple[int, int, int],
    *,
    snapshot: Snapshot,
    policy: Policy,
    weather: Weather,
    affected: Collection[str],
    now: datetime,
    limit: int = MAX_COMBINATIONS,
) -> dict:
    size = combinations_needed(snapshot, policy, affected)
    if size > limit:
        return {"checked": False, "reason": "TOO_LARGE", "combinations": size}
    found = all_valid_plans(
        snapshot=snapshot,
        policy=policy,
        weather=weather,
        affected=affected,
        now=now,
    )
    if not found:
        return {"checked": False, "reason": "NO_VALID_PLAN", "combinations": size}
    best = found[0][0]
    return {
        "checked": True,
        "combinations": size,
        "valid_plans": len(found),
        "best_objective": list(best),
        "proposed_objective": list(proposed),
        "proposal_is_best": tuple(proposed) <= best,
    }
