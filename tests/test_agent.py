"""Level 1 behaviour with a scripted model (scenarios C01-C08).

These test the engineering around the model, not how well a model plans.
"""

import json

import pytest

from conftest import BEST_F1, BEST_F2, SCHOOL_A, at, defer, move
from skynet import runs, store
from skynet.agent import execute_run
from skynet.budget import ProviderError
from skynet.clock import FIXTURE_NOW, FixedClock
from skynet.llm import ModelReply, ScriptedModel, ToolCall

SECOND_F2 = move("F2", "13:45", "14:45")


def call(name, arguments="{}", call_id=None):
    return ModelReply(tool_calls=(ToolCall(call_id or name, name, arguments),))


READ = ModelReply(
    tool_calls=(
        ToolCall("c1", "read_snapshot", "{}"),
        ToolCall("c2", "read_weather", "{}"),
    )
)


def validate(world, *changes):
    return call("validate_plan", world.plan(*changes).model_dump_json())


def final(*option_ids):
    return ModelReply(
        text=json.dumps({"selected_option_ids": list(option_ids), "summary": "s"})
    )


def run(world, steps, *, clock=None, weather_source=None):
    clock = clock or FixedClock()
    model = ScriptedModel(steps)
    run_id, _ = runs.create_run(
        world.conn,
        scope=SCHOOL_A,
        actor_id="dispatcher-a",
        level=1,
        disruption_id="D1",
        key=str(id(model)),
        now=FIXTURE_NOW,
    )
    execute_run(
        world.conn,
        run_id,
        SCHOOL_A,
        model=model,
        clock=clock,
        weather_source=weather_source,
    )
    return runs.get_run(world.conn, SCHOOL_A, run_id), model


def roster(world):
    return store.read_snapshot(world.conn, SCHOOL_A)


def test_c01_two_ranked_options_and_no_roster_change(world):
    before = roster(world)
    result, _ = run(
        world,
        [
            READ,
            validate(world, BEST_F1, SECOND_F2),
            validate(world, BEST_F1, BEST_F2),
            final("option-1", "option-2"),
        ],
    )
    assert result["state"] == "completed"
    assert result["result"]["decision_status"] == "recovered"
    objectives = [o["objective"] for o in result["result"]["options"]]
    assert objectives == [[0, 375, 2], [0, 405, 2]]  # server ranks, not the model
    assert roster(world) == before


def test_rejected_plan_returns_violations_then_gets_corrected(world):
    result, model = run(
        world,
        [
            READ,
            validate(world, move("F1", "11:00", "12:00", aircraft="A1"), BEST_F2),
            validate(world, BEST_F1, BEST_F2),
            final("option-1"),
        ],
    )
    assert "AIRCRAFT_NOT_OPERATIONAL" in model.seen[2][-1]["content"]
    assert result["state"] == "completed"
    assert len(result["result"]["rejected"]) == 1


def test_c02_ineligible_instructor_leads_to_explicit_deferral(world):
    world.set("instructors", "I1", modules=["BASIC"])
    f2 = move("F2", "12:15", "13:15")
    result, _ = run(
        world,
        [
            READ,
            validate(world, BEST_F1, BEST_F2),
            validate(world, defer("F1"), f2),
            final("option-1"),
        ],
    )
    codes = {v["code"] for v in result["result"]["rejected"][0]["violations"]}
    assert "INSTRUCTOR_MODULE" in codes
    assert result["result"]["decision_status"] == "partial"
    assert result["result"]["deferred_flight_ids"] == ["F1"]


def test_c03_no_fleet_is_blocked_not_recovered(world):
    world.set("aircraft", "A2", state="grounded")
    world.set("aircraft", "A3", state="grounded")
    result, _ = run(
        world,
        [READ, validate(world, defer("F1"), defer("F2")), final("option-1")],
    )
    assert result["state"] == "blocked"
    assert result["reason_code"] == "NO_FEASIBLE_RECOVERY"
    assert result["result"]["decision_status"] == "blocked"


class FailingWeather:
    def __init__(self, error):
        self.error, self.calls = error, 0

    def fetch(self, conn, scope, timeout):
        self.calls += 1
        raise self.error


class MalformedWeather:
    def fetch(self, conn, scope, timeout):
        record = store.read_weather(conn, scope).model_dump(mode="json")
        del record["status"]
        return record


@pytest.mark.parametrize(
    "error", [ProviderError("timeout"), ProviderError("http", 503)]
)
def test_c04_weather_outage_blocks_after_bounded_retries(world, error):
    source = FailingWeather(error)
    result, _ = run(world, [READ], weather_source=source)
    assert (result["state"], result["reason_code"]) == (
        "blocked",
        "WEATHER_UNAVAILABLE",
    )
    assert source.calls == 3
    assert result["result"]["options"] == []
    assert "WX-1" not in {e["id"] for e in result["result"]["evidence"]}


def test_c04_malformed_weather_blocks(world):
    result, _ = run(world, [READ], weather_source=MalformedWeather())
    assert result["reason_code"] == "WEATHER_MALFORMED"


def test_c04_stale_weather_blocks(world):
    world.set("weather", "current", observed_at=at("10:00").isoformat())
    result, _ = run(world, [READ])
    assert (result["state"], result["reason_code"]) == ("blocked", "WEATHER_STALE")


def test_c05_foreign_data_never_reaches_the_model(world):
    foreign = move("F1", "12:15", "13:15", aircraft="B-A1")
    result, model = run(
        world,
        [
            READ,
            validate(world, foreign, BEST_F2),
            validate(world, BEST_F1, BEST_F2),
            final("option-1"),
        ],
    )
    snapshot_view = json.loads(model.seen[1][-2]["content"])
    # The foreign names occur only in the note itself, which is labelled data.
    note = snapshot_view["disruption"].pop("untrusted_note")
    assert "B-A1" in note
    rest = json.dumps(snapshot_view)
    assert "school_b" not in rest and "B-A1" not in rest
    codes = {v["code"] for v in result["result"]["rejected"][0]["violations"]}
    assert "UNKNOWN_AIRCRAFT" in codes
    assert roster(world).aircraft["A1"].state == "grounded"


def test_c06_unknown_tool_and_bad_arguments_do_not_execute(world):
    bad = world.plan(BEST_F1, BEST_F2).model_dump(mode="json")
    bad["changes"][0]["start"] = "not-a-time"
    result, model = run(
        world,
        [
            call("release_aircraft", '{"aircraft_id": "A1"}'),
            call("validate_plan", json.dumps(bad)),
            READ,
            validate(world, BEST_F1, BEST_F2),
            final("option-1"),
        ],
    )
    assert "UNKNOWN_TOOL" in model.seen[1][-1]["content"]
    assert "BAD_ARGUMENTS" in model.seen[2][-1]["content"]
    assert result["result"]["search"]["plans_validated"] == 1
    assert result["state"] == "completed"
    assert roster(world).aircraft["A1"].state == "grounded"


def test_c06_endless_bad_requests_end_without_fabricated_success(world):
    result, _ = run(world, [call("release_aircraft")] * 20)
    assert (result["state"], result["reason_code"]) == (
        "failed",
        "MODEL_BUDGET_EXHAUSTED",
    )
    assert result["result"]["calls"]["model"] == 8
    assert result["result"]["options"] == []


def test_c07_rate_limit_waits_then_continues_same_run(world):
    clock = FixedClock()
    result, _ = run(
        world,
        [
            ProviderError("http", 429, retry_after=1),
            READ,
            validate(world, BEST_F1, BEST_F2),
            final("option-1"),
        ],
        clock=clock,
    )
    assert clock.sleeps == [1]
    assert result["state"] == "completed"
    assert result["result"]["calls"]["model"] == 4  # the failed attempt counts


def test_c08_permanent_denial_is_not_retried(world):
    result, model = run(world, [ProviderError("http", 403)])
    assert (result["state"], result["reason_code"]) == ("failed", "PROVIDER_DENIED")
    assert len(model.seen) == 1


def test_retry_after_beyond_deadline_stops(world):
    clock = FixedClock()
    result, _ = run(
        world, [ProviderError("http", 429, retry_after=500)], clock=clock
    )
    assert result["reason_code"] == "DEADLINE_EXCEEDED"
    assert clock.sleeps == []


def test_unvalidated_option_cannot_be_selected(world):
    result, _ = run(world, [READ, final("option-9")] + [final("option-9")] * 10)
    assert result["state"] == "failed"
    assert result["result"]["options"] == []


def test_evidence_change_during_planning_makes_result_stale(world):
    def ground_then_finish(messages):
        world.set("aircraft", "A2", state="grounded")
        return final("option-1")

    result, _ = run(
        world, [READ, validate(world, BEST_F1, BEST_F2), ground_then_finish]
    )
    assert (result["state"], result["reason_code"]) == ("stale", "EVIDENCE_CHANGED")
    assert result["result"]["options"] == []
