"""Answer key: try every allowed combination and rank the valid ones.

For tests and evaluation only. Never import this from the skynet package; the
agent must not see it. It relies on rules.validate, so it finds the best plan
under the checker but does not prove the checker itself is right.
"""

from datetime import timedelta
from itertools import product

from skynet import rules
from skynet.models import FlightChange, PlanInput


def _options(flight, snapshot, policy):
    yield FlightChange(flight_id=flight.id, status="deferred", reason="no capacity")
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


def all_valid_plans(*, snapshot, policy, weather, affected, now):
    """Return (objective_tuple, plan) pairs, best first."""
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
        if result.valid:
            found.append((result.objective.as_tuple(), plan))
    return sorted(found, key=lambda pair: pair[0])
