import pytest

from conftest import BEST_F1, BEST_F2, at, defer, move
from skynet import rules


def test_best_base_plan_is_valid(world):
    result = world.check(BEST_F1, BEST_F2)
    assert result.violations == ()
    assert result.objective.as_tuple() == (0, 375, 2)


@pytest.mark.parametrize(
    "f1, expected",
    [
        (move("F1", "12:15", "13:15", aircraft="A1"), "AIRCRAFT_NOT_OPERATIONAL"),
        (move("F1", "12:15", "13:15", aircraft="A3"), "AIRCRAFT_MODULE"),
        (move("F1", "12:15", "13:15", aircraft="B-A1"), "UNKNOWN_AIRCRAFT"),
        (move("F1", "12:15", "13:15", instructor="I9"), "UNKNOWN_INSTRUCTOR"),
        (move("F1", "12:00", "13:00"), "AIRCRAFT_CONFLICT"),  # buffer after F3
        (move("F1", "12:15", "13:15", instructor="I2"), "INSTRUCTOR_CONFLICT"),
        (move("F1", "10:45", "11:45"), "EARLY_START"),
        (move("F1", "12:45", "13:45"), "DELAY_TOO_LONG"),
        (move("F1", "12:20", "13:20"), "BAD_TIME_SLOT"),
        (move("F1", "12:15", "13:00"), "DURATION_CHANGED"),
    ],
)
def test_bad_f1_is_rejected(world, f1, expected):
    assert expected in world.codes(f1, BEST_F2)


@pytest.mark.parametrize(
    "changes, expected",
    [
        ((BEST_F1,), "MISSING_AFFECTED_FLIGHT"),
        ((BEST_F1, BEST_F2, BEST_F2), "DUPLICATE_FLIGHT"),
        ((BEST_F1, BEST_F2, defer("F9")), "UNKNOWN_FLIGHT"),
        ((BEST_F1, BEST_F2, defer("F3")), "FLIGHT_NOT_AFFECTED"),
        ((BEST_F1, defer("F2", reason=" ")), "DEFERRED_WITHOUT_REASON"),
        (
            (BEST_F1, BEST_F2.model_copy(update={"status": "deferred"})),
            "DEFERRED_HAS_RESERVATION",
        ),
        ((BEST_F1, BEST_F2.model_copy(update={"end": None})), "MISSING_FIELD"),
    ],
)
def test_change_set_rules(world, changes, expected):
    assert expected in world.codes(*changes)


def test_aircraft_buffer_boundary(world):
    # F1 ends 13:15, so F2 on the same aircraft may start at 13:30, not 13:15.
    assert "AIRCRAFT_CONFLICT" in world.codes(BEST_F1, move("F2", "13:15", "14:15"))
    assert world.check(BEST_F1, BEST_F2).valid


def test_instructor_minutes_include_previous_flying(world):
    assert world.check(BEST_F1, BEST_F2).valid  # exactly 240 of 240
    world.set("instructors", "I1", previous_flight_minutes=121)
    assert "INSTRUCTOR_MINUTES" in world.codes(BEST_F1, BEST_F2)


def test_missing_prerequisite_and_availability(world):
    world.set("students", "S1", completed_prerequisites=["BASIC_CLEARANCE"])
    world.set("students", "S2", available_to=at("14:00").isoformat())
    codes = world.codes(BEST_F1, BEST_F2)
    assert {"STUDENT_PREREQUISITE", "OUTSIDE_AVAILABILITY"} <= codes


def test_weather_age_limit_is_inclusive(world):
    assert world.check(BEST_F1, BEST_F2, now=at("10:40")).valid
    assert "WEATHER_STALE" in world.codes(BEST_F1, BEST_F2, now=at("10:41"))


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"status": "unknown"}, "WEATHER_NOT_CLEAR"),
        ({"observed_at": at("10:00").isoformat()}, "WEATHER_STALE"),
        ({"observed_at": at("10:45").isoformat()}, "WEATHER_STALE"),
        ({"valid_to": at("14:00").isoformat()}, "WEATHER_NOT_COVERING"),
    ],
)
def test_bad_weather_is_rejected(world, fields, expected):
    world.set("weather", "current", **fields)
    assert expected in world.codes(BEST_F1, BEST_F2)


def test_missing_weather_blocks_even_a_full_deferral(world):
    plan = world.plan(defer("F1"), defer("F2"))
    result = rules.validate(plan, **(world.inputs() | {"weather": None}))
    assert not result.valid
    assert {v.code.value for v in result.violations} == {"WEATHER_UNKNOWN"}


def test_plan_built_on_old_evidence_is_stale(world):
    plan = world.plan(BEST_F1, BEST_F2)
    world.set("aircraft", "A3", state="grounded")
    result = rules.validate(plan, **world.inputs())
    assert [v.code.value for v in result.violations] == ["STALE_SNAPSHOT"]


def test_new_weather_version_is_stale_even_if_still_clear(world):
    plan = world.plan(BEST_F1, BEST_F2)
    world.set("weather", "current", status="clear")
    codes = {v.code.value for v in rules.validate(plan, **world.inputs()).violations}
    assert "STALE_WEATHER_EVIDENCE" in codes


def test_already_deferred_flight_is_rejected_not_crashed(world):
    world.set(
        "flights",
        "F2",
        status="deferred",
        start=None,
        end=None,
        aircraft_id=None,
        instructor_id=None,
    )
    assert "NO_ORIGINAL_TIME" in world.codes(BEST_F1, BEST_F2)
    assert world.check(BEST_F1, defer("F2")).valid


def test_buffer_comes_from_policy(world):
    inputs = world.inputs()
    inputs["policy"] = inputs["policy"].model_copy(
        update={"aircraft_buffer_minutes": 30}
    )
    result = rules.validate(world.plan(BEST_F1, BEST_F2), **inputs)
    assert "AIRCRAFT_CONFLICT" in {v.code.value for v in result.violations}
