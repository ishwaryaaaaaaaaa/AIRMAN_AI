"""What the answer key says is possible in the data-level scenarios.

These test the rule checker, not the agent. They are not scenario results.
"""

from oracle import all_valid_plans


def objectives(world):
    return [objective for objective, _ in all_valid_plans(**world.inputs())]


def test_base_case_has_recoveries_ranked(world):
    found = objectives(world)
    assert found[0] == (0, 375, 2)
    recoveries = [o for o in found if o[0] == 0]
    assert recoveries == [(0, 375, 2), (0, 405, 2), (0, 450, 2)]


def test_instructor_losing_nav_forces_one_deferral(world):
    world.set("instructors", "I1", modules=["BASIC"])
    assert objectives(world)[0] == (1, 0, 1)


def test_no_fleet_leaves_only_full_deferral(world):
    world.set("aircraft", "A2", state="grounded")
    world.set("aircraft", "A3", state="grounded")
    assert objectives(world) == [(2, 0, 0)]
