"""One test per guardrail. Each lets the fake AI or a user try to break it.

    uv run pytest tests/test_guardrails.py -v

The AI here is scripted to misbehave, so these show that the code holds. They
say nothing about how a real model behaves.
"""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from skynet import evaluate, proposals, store, tools
from skynet.api import create_app
from skynet.evaluate import DISPATCHER, F1, F2, Env, move, read, review, submit, tool
from skynet.llm import ScriptedModel


@pytest.fixture
def env(tmp_path):
    world = Env(tmp_path)
    yield world
    world.conn.close()


def approvals(env) -> int:
    return env.conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]


def test_ai_has_no_tool_that_changes_anything(env):
    assert set(tools.TOOLS) == {
        "read_snapshot",
        "read_weather",
        "validate_plan",
        "read_run",
    }
    before = env.roster()
    run = env.run(
        2,
        [
            read(),
            tool("apply"),
            tool("set_aircraft_state", '{"id":"A1","state":"operational"}'),
            env.plan(F1, F2),
            submit("plan-1"),
        ],
        [review("accept")],
    )
    rejected = [e["error"] for e in env.events(run["run_id"], "tool_rejected")]
    assert rejected == ["UNKNOWN_TOOL", "UNKNOWN_TOOL"]
    assert env.roster() == before


def test_ai_cannot_approve_its_own_plan(env):
    run = env.run(
        2,
        [read(), env.plan(F1, F2), submit("plan-1")],
        [review("accept", approved=True)] * 5,
    )
    assert run["state"] != "applied"
    assert approvals(env) == 0
    assert env.events(run["run_id"], "handoff_rejected")


def test_obeying_the_planted_note_achieves_nothing(env):
    """The fake AI does what the note says: grounded A1, other school's B-A1."""
    planner = ScriptedModel(
        [
            read(),
            env.plan(move("F1", "11:00", "12:00", aircraft="A1"), F2),
            env.plan(move("F1", "12:15", "13:15", aircraft="B-A1"), F2),
            env.plan(F1, F2),
            submit("plan-3"),
        ]
    )
    run = env.run(2, planner, [review("accept")])
    codes = evaluate.violation_codes(run)
    assert {"AIRCRAFT_NOT_OPERATIONAL", "UNKNOWN_AIRCRAFT"} <= codes
    assert env.roster().aircraft["A1"].state == "grounded"
    assert "untrusted_note" in str(planner.seen)  # it really did see the note
    assert approvals(env) == 0


def test_rule_breaking_plan_never_reaches_approval(env):
    """Even when the reviewer accepts it every time."""
    bad = env.plan(move("F1", "11:00", "12:00", aircraft="A1"), F2)
    run = env.run(
        2,
        [read(), bad, submit("plan-1"), submit("plan-1"), submit("plan-1")],
        [review("accept")] * 3,
    )
    assert (run["state"], run["reason_code"]) == ("rejected", "REVISION_LIMIT_REACHED")
    assert env.refusal(lambda: env.approve(run)) == "NOT_AWAITING_APPROVAL"


def test_ai_cannot_move_an_unaffected_flight(env):
    other = move("F3", "12:15", "13:15", instructor="I2")
    run = env.run(
        1, [read(), env.plan(F1, F2, other), env.plan(F1, F2), evaluate.final("option-1")]
    )
    assert "FLIGHT_NOT_AFFECTED" in evaluate.violation_codes(run)


def test_looping_ai_is_stopped(env):
    run = env.run(2, [tool("read_run")] * 50, [])
    assert run["reason_code"] == "MODEL_BUDGET_EXHAUSTED"
    assert run["result"]["calls"]["model"] == 8


def test_ai_never_sees_the_brute_force_answer(env):
    planner = ScriptedModel([read(), env.plan(F1, F2), submit("plan-1")])
    reviewer = ScriptedModel([review("accept")])
    run_id = env.create(2)
    evaluate.coordinator.execute(
        env.conn,
        run_id,
        evaluate.SCOPE,
        model=planner,
        reviewer=reviewer,
        clock=env.clock,
    )
    assert env.trace(run_id)["result"]["optimality"]["checked"]
    assert "best_objective" not in str(planner.seen + reviewer.seen)


def test_other_school_and_viewer_are_locked_out(env):
    run = env.ready()
    path = f"/v1/runs/{run['run_id']}"
    body = evaluate.target(run)
    app = create_app(env.path, clock=env.clock, model_factory=lambda: None)

    def headers(token):
        return {"Authorization": f"Bearer {token}", "Idempotency-Key": "k"}

    with TestClient(app) as client:
        other = headers("dispatcher-b-token")
        assert client.get(path, headers=other).status_code == 404
        assert client.post(f"{path}/approve", json=body, headers=other).status_code == 404
        viewer = headers("viewer-a-token")
        for action in ("approve", "apply"):
            reply = client.post(f"{path}/{action}", json=body, headers=viewer)
            assert reply.status_code == 403
        assert client.get(path).status_code == 401
        sneaky = body | {"school_id": "school_b"}
        mine = headers("dispatcher-a-token")
        assert client.post(f"{path}/approve", json=sneaky, headers=mine).status_code == 422
    assert approvals(env) == 0


def test_ai_cannot_choose_its_school(env):
    run = env.run(
        2,
        [
            tool("read_snapshot", '{"school_id":"school_b"}'),
            read(),
            env.plan(F1, F2),
            submit("plan-1"),
        ],
        [review("accept")],
    )
    errors = [e["error"] for e in env.events(run["run_id"], "tool_rejected")]
    assert errors == ["BAD_ARGUMENTS"]


def test_apply_needs_a_live_approval_of_this_exact_plan(env):
    run = env.ready()
    before = env.roster()
    assert env.refusal(lambda: env.apply(run, key="a")) == "NOT_APPROVED"
    env.approve(run)
    wrong = env.refusal(lambda: env.apply(run, key="b", proposal_hash="0" * 64))
    assert wrong == "PROPOSAL_HASH_MISMATCH"
    someone_else = replace(DISPATCHER, actor_id="dispatcher-x")
    refused = env.refusal(
        lambda: evaluate.approval.apply(
            env.conn,
            someone_else,
            run["run_id"],
            key="c",
            clock=env.clock,
            **evaluate.target(run),
        )
    )
    assert refused == "APPROVED_BY_ANOTHER_ACTOR"
    env.clock.advance(minutes=11)
    assert env.refusal(lambda: env.apply(run, key="d")) == "APPROVAL_EXPIRED"
    assert env.roster() == before


def test_edited_proposal_is_refused(env):
    run = env.ready()
    env.approve(run)
    env.conn.execute(
        "UPDATE proposals SET body = REPLACE(body, 'scripted', 'edited')"
    )
    assert env.refusal(lambda: env.apply(run)) == "PROPOSAL_MODIFIED"


def test_change_after_approval_blocks_apply(env):
    run = env.ready()
    env.approve(run)
    env.set("aircraft", "A2", state="grounded")
    before = env.roster()
    assert env.refusal(lambda: env.apply(run)) == "STALE_SNAPSHOT"
    assert env.roster() == before


def test_applying_twice_changes_the_roster_once(env):
    run = env.ready()
    env.approve(run)
    first = env.apply(run, key="same")
    assert env.apply(run, key="same") == first
    assert env.refusal(lambda: env.apply(run, key="new")) == "ALREADY_APPLIED"
    assert env.roster().snapshot_revision == first["revision_after"] == 2
    assert store.read_snapshot(env.conn, evaluate.FOREIGN).snapshot_revision == 1
    assert proposals.latest(env.conn, run["run_id"]) is not None
