from datetime import datetime

import pytest

from skynet import db, rules, store
from skynet.clock import FIXTURE_NOW, IST
from skynet.models import FlightChange, PlanInput, Scope

SCHOOL_A = Scope(school_id="school_a", base_id="base_1")


def at(hhmm: str) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 12, 1, hour, minute, tzinfo=IST)


def move(flight_id, start, end, aircraft="A2", instructor="I1") -> FlightChange:
    return FlightChange(
        flight_id=flight_id,
        status="scheduled",
        start=at(start),
        end=at(end),
        aircraft_id=aircraft,
        instructor_id=instructor,
    )


def defer(flight_id, reason="no capacity") -> FlightChange:
    return FlightChange(flight_id=flight_id, status="deferred", reason=reason)


BEST_F1 = move("F1", "12:15", "13:15")
BEST_F2 = move("F2", "13:30", "14:30")


class World:
    """A seeded database plus shortcuts for reading and validating."""

    def __init__(self, conn):
        self.conn = conn

    def inputs(self, now=FIXTURE_NOW) -> dict:
        return dict(
            snapshot=store.read_snapshot(self.conn, SCHOOL_A),
            policy=store.read_policy(self.conn),
            weather=store.read_weather(self.conn, SCHOOL_A),
            affected=store.read_disruption(
                self.conn, SCHOOL_A, "D1"
            ).affected_flight_ids,
            now=now,
        )

    def plan(self, *changes, **overrides) -> PlanInput:
        inputs = self.inputs()
        fields = dict(
            snapshot_revision=inputs["snapshot"].snapshot_revision,
            policy_revision=inputs["snapshot"].policy_revision,
            weather_evidence_id=inputs["weather"].evidence_id,
            weather_version=inputs["weather"].version,
            changes=changes,
        )
        return PlanInput(**(fields | overrides))

    def check(self, *changes, now=FIXTURE_NOW):
        return rules.validate(self.plan(*changes), **self.inputs(now))

    def codes(self, *changes, now=FIXTURE_NOW) -> set[str]:
        return {v.code.value for v in self.check(*changes, now=now).violations}

    def set(self, kind, key, **fields) -> int:
        return store.update_record(self.conn, SCHOOL_A, kind, key, **fields)


@pytest.fixture
def world(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    store.seed(conn)
    yield World(conn)
    conn.close()
