"""The brute-force check informs the dispatcher and never the model."""

import json

from conftest import BEST_F1, BEST_F2, SCHOOL_A, move
from skynet import optimality, report
from test_agent import READ, final, run, validate
from test_level2 import ready

SECOND_F2 = move("F2", "13:45", "14:45")


def test_confirms_the_best_plan_and_flags_a_worse_one(world):
    best = optimality.check((0, 375, 2), **world.inputs())
    assert best["checked"] and best["proposal_is_best"]
    assert best["combinations"] == 1849
    worse = optimality.check((0, 405, 2), **world.inputs())
    assert worse["proposal_is_best"] is False
    assert worse["best_objective"] == [0, 375, 2]


def test_says_not_checked_when_the_search_is_too_large(world):
    result = optimality.check((0, 375, 2), limit=100, **world.inputs())
    assert result == {"checked": False, "reason": "TOO_LARGE", "combinations": 1849}


def test_level_1_reports_a_missed_better_plan_without_telling_the_model(world):
    result, model = run(
        world, [READ, validate(world, BEST_F1, SECOND_F2), final("option-1")]
    )
    assert result["state"] == "completed"  # informs, does not block or replace
    assert result["result"]["options"][0]["objective"] == [0, 405, 2]
    assert result["result"]["optimality"]["proposal_is_best"] is False
    assert "best_objective" not in json.dumps(model.seen)


def test_level_2_report_shows_the_check(world):
    waiting = ready(world)
    assert waiting["result"]["optimality"]["proposal_is_best"] is True
    text = report.dispatcher_report(world.conn, SCHOOL_A, waiting["run_id"])
    assert "no better plan exists" in text
    assert "better plan exists**" not in text
