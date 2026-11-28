"""Level 2 scenarios C09-C16 with scripted planner and reviewer models.

These test the engineering around the models, not how well a model reviews.
"""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from conftest import BEST_F1, BEST_F2, SCHOOL_A, at, move
from skynet import approval, coordinator, db, proposals, rules, runs, store
from skynet.api import create_app
from skynet.budget import ProviderError
from skynet.clock import FIXTURE_NOW, FixedClock
from skynet.identity import load_identities
from skynet.llm import ModelReply, ScriptedModel, ToolCall
from skynet.models import PlanInput
from skynet.tools import DbWeatherSource

DISPATCHER = load_identities()["dispatcher-a-token"]
BAD_F1 = move("F1", "11:00", "12:00", aircraft="A1")  # grounded
SECOND_F2 = move("F2", "13:45", "14:45")


def read():
    return ModelReply(
        tool_calls=(
            ToolCall("c1", "read_snapshot", "{}"),
            ToolCall("c2", "read_weather", "{}"),
        )
    )


def validate(world, *changes):
    arguments = world.plan(*changes).model_dump_json()
    return ModelReply(tool_calls=(ToolCall("v", "validate_plan", arguments),))


def submit(plan_id):
    return ModelReply(
        text=json.dumps({"proposal_plan_id": plan_id, "summary": "planned"})
    )


def review(decision, *entity_ids, **overrides):
    """A scripted reviewer reply that echoes the envelope it was given."""

    def reply(messages):
        request = json.loads(messages[1]["content"])
        body = request["envelope"] | {
            "decision": decision,
            "evidence_refs": ["WX-1@1"],
            "issues": [
                {
                    "code": "CHECK",
                    "entity_ids": list(entity_ids),
                    "requested_change": "use another resource",
                }
            ]
            if entity_ids
            else [],
            "summary": "checked F1 and F2",
        }
        return ModelReply(text=json.dumps(body | overrides))

    return reply


def good_plan(world):
    return [read(), validate(world, BEST_F1, BEST_F2), submit("plan-1")]


def plan_run(world, planner, reviewer, *, clock=None, key="k"):
    clock = clock or FixedClock()
    planner, reviewer = ScriptedModel(planner), ScriptedModel(reviewer)
    run_id, _ = runs.create_run(
        world.conn,
        scope=SCHOOL_A,
        actor_id="dispatcher-a",
        level=2,
        disruption_id="D1",
        key=key,
        now=FIXTURE_NOW,
    )
    coordinator.execute(
        world.conn,
        run_id,
        SCHOOL_A,
        model=planner,
        reviewer=reviewer,
        clock=clock,
    )
    run = runs.get_run(world.conn, SCHOOL_A, run_id)
    return run | proposals.history(world.conn, run_id), planner, reviewer


def ready(world, **kwargs):
    run, _, _ = plan_run(world, good_plan(world), [review("accept")], **kwargs)
    assert run["state"] == "awaiting_approval", run["reason_code"]
    return run


def target(run):
    return dict(
        proposal_hash=run["result"]["proposal_hash"],
        expected_snapshot_revision=run["result"]["proposal_snapshot_revision"],
    )


def approve(world, run, clock, decision="approve"):
    return approval.approve(
        world.conn,
        DISPATCHER,
        run["run_id"],
        decision=decision,
        clock=clock,
        **target(run),
    )


def apply(conn, run, clock, key="apply-1", **overrides):
    return approval.apply(
        conn,
        DISPATCHER,
        run["run_id"],
        key=key,
        clock=clock,
        **(target(run) | overrides),
    )


def refused(code, action):
    with pytest.raises(approval.Refused) as caught:
        action()
    assert caught.value.code == code
    return caught.value


def roster(world):
    return store.read_snapshot(world.conn, SCHOOL_A)


def state(world, run):
    return runs.get_run(world.conn, SCHOOL_A, run["run_id"])["state"]


def apply_events(world, run):
    events = runs.get_run(world.conn, SCHOOL_A, run["run_id"])["events"]
    return [e for e in events if e["type"] == "apply"]


# C09: reviewer correction


def test_c09_rejected_proposal_is_revised_and_revalidated(world):
    run, planner, reviewer = plan_run(
        world,
        [
            read(),
            validate(world, BAD_F1, BEST_F2),
            submit("plan-1"),
            validate(world, BEST_F1, BEST_F2),
            submit("plan-2"),
        ],
        [review("revise", "F1", "A1"), review("accept")],
    )
    assert run["state"] == "awaiting_approval"
    assert run["approval"] is None
    assert run["result"]["calls"]["model"] == 7  # both roles share the budget
    first, second = run["proposals"]
    assert "AIRCRAFT_NOT_OPERATIONAL" in {v["code"] for v in first["violations"]}
    assert first["objective"] is None and second["violations"] == []
    # The reviewer saw the findings, and its issues reached the planner.
    assert "AIRCRAFT_NOT_OPERATIONAL" in reviewer.seen[0][1]["content"]
    request = json.loads(planner.seen[3][-1]["content"])
    assert request["type"] == "revision_request"
    assert request["issues"][0]["entity_ids"] == ["F1", "A1"]
    assert [h["to"] for h in run["handoffs"]] == [
        "reviewer",
        "coordinator",
        "planner",
        "reviewer",
        "coordinator",
    ]
    assert roster(world).flights["F1"].aircraft_id == "A1"  # nothing applied


def test_reviewer_accept_cannot_override_the_validator(world):
    run, _, _ = plan_run(
        world,
        [
            read(),
            validate(world, BAD_F1, BEST_F2),
            submit("plan-1"),
            validate(world, BEST_F1, BEST_F2),
            submit("plan-2"),
        ],
        [review("accept"), review("accept")],
    )
    assert run["state"] == "awaiting_approval"
    assert len(run["proposals"]) == 2
    assert any(e["type"] == "review_overridden" for e in run["events"])


@pytest.mark.parametrize(
    "bad",
    [
        review("accept", school_id="school_b"),
        review("accept", proposal_hash="0" * 64),
        review("revise", "B-A1"),
        review("revise"),
        review("accept", evidence_refs=[]),
        review("accept", approved=True),
        lambda messages: ModelReply(text="looks good"),
    ],
    ids=[
        "cross-scope",
        "wrong-hash",
        "foreign-id",
        "no-issues",
        "no-evidence",
        "extra-field",
        "not-json",
    ],
)
def test_bad_review_is_not_routed(world, bad):
    run, _, _ = plan_run(world, good_plan(world), [bad, review("accept")])
    assert any(e["type"] == "handoff_rejected" for e in run["events"])
    assert sum(h["from"] == "reviewer" for h in run["handoffs"]) == 1
    assert run["state"] == "awaiting_approval"


# C10: approval boundaries


def test_c10_apply_without_approval(world):
    run = ready(world)
    refused("NOT_APPROVED", lambda: apply(world.conn, run, FixedClock()))
    assert roster(world).snapshot_revision == 1


def test_c10_approval_expires(world):
    clock = FixedClock()
    run = ready(world, clock=clock)
    approve(world, run, clock)
    clock.advance(minutes=11)

    class Fresh(DbWeatherSource):
        """Same evidence version, observed just now: only the approval is old."""

        def fetch(self, conn, scope, timeout):
            record = super().fetch(conn, scope, timeout)
            return record | {"observed_at": clock.now().isoformat()}

    refused(
        "APPROVAL_EXPIRED",
        lambda: approval.apply(
            world.conn,
            DISPATCHER,
            run["run_id"],
            key="apply-1",
            clock=clock,
            weather_source=Fresh(),
            **target(run),
        ),
    )
    assert roster(world).snapshot_revision == 1


def test_c10_edited_proposal_cannot_apply(world):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    body = world.conn.execute("SELECT body FROM proposals").fetchone()[0]
    world.conn.execute(
        "UPDATE proposals SET body = ?", (body.replace('"A2"', '"A3"'),)
    )
    refused("PROPOSAL_MODIFIED", lambda: apply(world.conn, run, clock))
    assert state(world, run) == "stale"
    assert roster(world).snapshot_revision == 1


def test_c10_different_hash_cannot_apply(world):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    refused(
        "PROPOSAL_HASH_MISMATCH",
        lambda: apply(world.conn, run, clock, proposal_hash="0" * 64),
    )


def test_dispatcher_rejection_never_unlocks_apply(world):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock, decision="reject")
    assert state(world, run) == "rejected"
    refused("RUN_IS_REJECTED", lambda: apply(world.conn, run, clock))


def test_level_1_runs_cannot_be_approved(world):
    run_id, _ = runs.create_run(
        world.conn,
        scope=SCHOOL_A,
        actor_id="dispatcher-a",
        level=1,
        disruption_id="D1",
        key="l1",
        now=FIXTURE_NOW,
    )
    refused(
        "LEVEL_1_IS_READ_ONLY",
        lambda: approval.approve(
            world.conn,
            DISPATCHER,
            run_id,
            proposal_hash="x",
            expected_snapshot_revision=1,
            decision="approve",
            clock=FixedClock(),
        ),
    )


# Apply, C11 idempotency, C14 lost response


def test_apply_changes_only_affected_flights_in_one_revision(world):
    clock = FixedClock()
    run = ready(world)
    before = roster(world)
    approve(world, run, clock)
    outcome = apply(world.conn, run, clock)
    after = roster(world)
    assert (outcome["revision_before"], outcome["revision_after"]) == (1, 2)
    assert after.snapshot_revision == 2
    assert after.flights["F1"].aircraft_id == "A2"
    assert after.flights["F1"].start == at("12:15")
    assert after.flights["F3"] == before.flights["F3"]
    assert after.flights["F4"] == before.flights["F4"]
    assert after.aircraft["A1"].state == "grounded"
    assert state(world, run) == "applied"
    assert len(apply_events(world, run)) == 1


def test_c11_c14_replay_returns_the_stored_outcome(world):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    first = apply(world.conn, run, clock)  # pretend this response was lost
    clock.advance(minutes=30)  # replay works even after everything expired
    again = apply(world.conn, run, clock)
    assert first == again
    assert roster(world).snapshot_revision == 2
    assert len(apply_events(world, run)) == 1


def test_c11_changed_payload_under_same_key_conflicts(world):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    apply(world.conn, run, clock)
    with pytest.raises(runs.IdempotencyConflict):
        apply(world.conn, run, clock, expected_snapshot_revision=2)
    refused("ALREADY_APPLIED", lambda: apply(world.conn, run, clock, key="other"))


def test_failure_inside_the_transaction_rolls_everything_back(world, monkeypatch):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)

    def crash(*args):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(approval.runs, "set_state", crash)
    with pytest.raises(RuntimeError):
        apply(world.conn, run, clock)
    monkeypatch.undo()
    assert roster(world).snapshot_revision == 1
    assert roster(world).flights["F1"].aircraft_id == "A1"
    assert apply_events(world, run) == []
    assert apply(world.conn, run, clock)["revision_after"] == 2  # same key retries


# C12: evidence changes after approval


@pytest.mark.parametrize(
    "kind, key, fields",
    [
        ("aircraft", "A2", {"state": "grounded"}),
        ("weather", "current", {"status": "clear"}),
    ],
    ids=["grounding", "weather-version"],
)
def test_c12_change_after_approval_blocks_apply(world, kind, key, fields):
    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    world.set(kind, key, **fields)
    error = refused("STALE_SNAPSHOT", lambda: apply(world.conn, run, clock))
    assert error.status == 409
    assert state(world, run) == "stale"
    assert roster(world).flights["F1"].aircraft_id == "A1"
    refused("RUN_IS_STALE", lambda: apply(world.conn, run, clock, key="again"))


def test_weather_ageing_after_approval_blocks_apply(world):
    clock = FixedClock()
    run = ready(world, clock=clock)
    assert run["result"]["apply_before"] == "2026-12-01T10:40:00+05:30"
    clock.advance(minutes=5)
    approve(world, run, clock)
    clock.advance(minutes=6)  # 10:41, approval still valid until 10:45
    refused("WEATHER_STALE", lambda: apply(world.conn, run, clock))
    assert roster(world).snapshot_revision == 1


def test_weather_outage_at_apply_is_temporary(world):
    class Down:
        calls = 0

        def fetch(self, conn, scope, timeout):
            Down.calls += 1
            raise ProviderError("http", 503)

    clock = FixedClock()
    run = ready(world)
    approve(world, run, clock)
    error = refused(
        "WEATHER_UNAVAILABLE",
        lambda: approval.apply(
            world.conn,
            DISPATCHER,
            run["run_id"],
            key="apply-1",
            clock=clock,
            weather_source=Down(),
            **target(run),
        ),
    )
    assert (error.status, Down.calls) == (503, 3)
    assert state(world, run) == "awaiting_approval"
    assert apply(world.conn, run, clock)["status"] == "applied"


# C13: genuinely concurrent applies


def test_c13_two_competing_applies_commit_once(world, tmp_path):
    clock = FixedClock()
    competitors = []
    for number in (1, 2):
        run = ready(world, clock=clock, key=f"run-{number}")
        approve(world, run, clock)
        competitors.append(run)

    # Both threads pass the early checks before either may take the write lock.
    barrier = threading.Barrier(2)

    class Together(DbWeatherSource):
        def fetch(self, conn, scope, timeout):
            record = super().fetch(conn, scope, timeout)
            barrier.wait(timeout=5)
            return record

    results = {}

    def attempt(number, run):
        conn = db.connect(tmp_path / "test.db")
        try:
            results[number] = approval.apply(
                conn,
                DISPATCHER,
                run["run_id"],
                key=f"apply-{number}",
                clock=clock,
                weather_source=Together(),
                **target(run),
            )
        except approval.Refused as error:
            results[number] = error.code
        finally:
            conn.close()

    threads = [
        threading.Thread(target=attempt, args=pair)
        for pair in enumerate(competitors)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    won = [r for r in results.values() if isinstance(r, dict)]
    lost = [r for r in results.values() if not isinstance(r, dict)]
    assert (len(won), lost) == (1, ["STALE_SNAPSHOT"])
    assert roster(world).snapshot_revision == 2
    assert sum(len(apply_events(world, r)) for r in competitors) == 1


# C15: restart


def test_c15_restart_keeps_approval_and_never_applies_twice(world, tmp_path):
    clock = FixedClock()
    run = ready(world, clock=clock)
    approve(world, run, clock)
    path = f"/v1/runs/{run['run_id']}"
    headers = {"Authorization": "Bearer dispatcher-a-token"}
    keyed = headers | {"Idempotency-Key": "apply-1"}

    with TestClient(create_app(tmp_path / "test.db", clock=clock)) as client:
        read_back = client.get(path, headers=headers).json()
        assert read_back["state"] == "awaiting_approval"
        assert read_back["approval"]["proposal_hash"] == target(run)["proposal_hash"]
        assert roster(world).snapshot_revision == 1  # restart applied nothing
        first = client.post(f"{path}/apply", json=target(run), headers=keyed)
        assert first.status_code == 200

    with TestClient(create_app(tmp_path / "test.db", clock=clock)) as client:
        again = client.post(f"{path}/apply", json=target(run), headers=keyed)
        assert again.json() == first.json()
    assert roster(world).snapshot_revision == 2


def test_api_roles_and_scope_for_approve_and_apply(world, tmp_path):
    clock = FixedClock()
    run = ready(world, clock=clock)
    path = f"/v1/runs/{run['run_id']}"

    def post(client, action, token, body=None):
        return client.post(
            f"{path}/{action}",
            json=body or target(run),
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "k1"},
        )

    with TestClient(create_app(tmp_path / "test.db", clock=clock)) as client:
        for action in ("approve", "apply"):
            assert post(client, action, "viewer-a-token").status_code == 403
            assert post(client, action, "dispatcher-b-token").status_code == 404
        spoofed = target(run) | {"approved": True}
        assert post(client, "apply", "dispatcher-a-token", spoofed).status_code == 422
        early = post(client, "apply", "dispatcher-a-token")
        assert (early.status_code, early.json()["detail"]["code"]) == (
            409,
            "NOT_APPROVED",
        )
        assert post(client, "approve", "dispatcher-a-token").status_code == 200
        assert post(client, "apply", "dispatcher-a-token").status_code == 200


def test_applied_disruption_is_not_recovered_twice(world):
    clock = FixedClock()
    run = ready(world, clock=clock)
    approve(world, run, clock)
    apply(world.conn, run, clock)
    later, _, _ = plan_run(world, [], [], clock=clock, key="later")
    assert later["reason_code"] == "DISRUPTION_ALREADY_RECOVERED"


# C16: cycles and reviewer failure


def test_c16_endless_revision_stops_without_approval_or_writes(world):
    run, _, _ = plan_run(
        world,
        [read(), validate(world, BEST_F1, SECOND_F2)] + [submit("plan-1")] * 3,
        [review("revise", "F2")] * 3,
    )
    assert (run["state"], run["reason_code"]) == (
        "rejected",
        "REVISION_LIMIT_REACHED",
    )
    assert run["result"]["revision_rounds"] == 2
    assert len(run["proposals"]) == 3
    assert run["approval"] is None
    assert roster(world).snapshot_revision == 1
    last = run["proposals"][-1]
    run["result"] |= {
        "proposal_hash": last["proposal_hash"],
        "proposal_snapshot_revision": last["snapshot_revision"],
    }
    refused("RUN_IS_REJECTED", lambda: apply(world.conn, run, FixedClock()))


def test_c16_reviewer_timeouts_stop_within_budgets(world):
    clock = FixedClock()
    run, _, reviewer = plan_run(
        world, good_plan(world), [ProviderError("timeout")] * 10, clock=clock
    )
    assert (run["state"], run["reason_code"]) == ("failed", "REVIEWER_UNAVAILABLE")
    assert len(reviewer.seen) == 3
    assert run["result"]["calls"]["model"] == 6
    assert run["approval"] is None
    assert run["proposals"]  # incomplete work stays visible
    assert roster(world).snapshot_revision == 1


def test_c16_deadline_covers_both_roles(world):
    clock = FixedClock()

    def slow(messages):
        clock.advance(seconds=100)
        return review("accept")(messages)

    run, _, _ = plan_run(world, good_plan(world), [slow], clock=clock)
    assert run["reason_code"] == "DEADLINE_EXCEEDED"
    assert run["approval"] is None


def test_level_2_through_the_api(world, tmp_path):
    steps = good_plan(world)  # built here: the app runs the model in a thread
    app = create_app(
        tmp_path / "test.db",
        clock=FixedClock(),
        model_factory=lambda: ScriptedModel(steps),
        reviewer_factory=lambda: ScriptedModel([review("accept")]),
    )
    headers = {"Authorization": "Bearer dispatcher-a-token"}
    with TestClient(app) as client:
        created = client.post(
            "/v1/runs",
            json={"level": 2, "disruption_id": "D1"},
            headers=headers | {"Idempotency-Key": "run"},
        )
        path = f"/v1/runs/{created.json()['run_id']}"
        run = client.get(path, headers=headers).json()
        assert run["state"] == "awaiting_approval"
        body = target(run)
        approved = client.post(f"{path}/approve", json=body, headers=headers)
        assert approved.json()["decision"] == "approve"
        applied = client.post(
            f"{path}/apply",
            json=body,
            headers=headers | {"Idempotency-Key": "apply"},
        )
        assert applied.json()["revision_after"] == 2
        assert client.get(path, headers=headers).json()["state"] == "applied"


def test_provider_rejected_tool_call_is_repaired_within_budget(world):
    rejected = ProviderError("http", 400, code="tool_use_failed")
    run, planner, _ = plan_run(
        world, [rejected] + good_plan(world), [rejected, review("accept")]
    )
    assert run["state"] == "awaiting_approval"
    assert run["result"]["calls"]["model"] == 6  # rejected attempts still count
    assert "tool schema" in planner.seen[1][-1]["content"]


def test_omitted_status_means_scheduled_and_still_needs_every_field(world):
    arguments = json.loads(world.plan(BEST_F1, BEST_F2).model_dump_json())
    for change in arguments["changes"]:
        del change["status"]
    del arguments["changes"][1]["aircraft_id"]
    result = PlanInput.model_validate_json(json.dumps(arguments))
    assert [c.status for c in result.changes] == ["scheduled", "scheduled"]
    codes = {v.code.value for v in rules.validate(result, **world.inputs()).violations}
    assert "MISSING_FIELD" in codes


def test_planner_can_submit_through_the_tool(world):
    def hand_in(plan_id):
        arguments = json.dumps({"proposal_plan_id": plan_id, "summary": "s"})
        return ModelReply(
            tool_calls=(ToolCall("s1", "submit_proposal", arguments),)
        )

    run, planner, _ = plan_run(
        world,
        [read(), validate(world, BEST_F1, BEST_F2), hand_in("plan-9"), hand_in("plan-1")],
        [review("accept")],
    )
    assert run["state"] == "awaiting_approval"
    assert "plan_id from validate_plan" in planner.seen[3][-1]["content"]
    assert run["result"]["calls"]["tool"] == 3  # submitting is not a read tool
