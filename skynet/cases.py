"""Varied situations, each with a correct answer found by brute force.

    python -m skynet.cases                  answer key only (free, no model)
    python -m skynet.cases --real           run the configured model on each case
    ... --only NAME [NAME ...]              just these cases
    ... --level 1                           use the single agent (default 2)

Each case changes the supplied data in a temporary database. The model never
sees the case name or the answer.
"""

import argparse
import tempfile
import time
from pathlib import Path

from skynet import evaluate, optimality, store
from skynet.clock import FIXTURE_NOW
from skynet.llm import load_env_file, model_from_env

SCOPE = evaluate.SCOPE


def _at(clock: str) -> str:
    return f"{FIXTURE_NOW.date().isoformat()}T{clock}:00+05:30"


def _set(*changes):
    def apply(env):
        for kind, key, fields in changes:
            env.set(kind, key, **fields)

    return apply


def _ground(*names):
    return _set(*[("aircraft", n, {"state": "grounded"}) for n in names])


# name -> (what happened, how to change the data)
CASES = {
    "base": ("A1 grounded, nothing else wrong", _set()),
    "a3-also-grounded": ("A3 is grounded too", _ground("A3")),
    "no-aircraft": ("A2 and A3 are grounded too", _ground("A2", "A3")),
    "i1-no-nav": (
        "I1 may not teach NAV",
        _set(("instructors", "I1", {"modules": ["BASIC"]})),
    ),
    "a2-arrives-late": (
        "A2 is only free from 13:00",
        _set(("aircraft", "A2", {"available_from": _at("13:00")})),
    ),
    "a2-leaves-early": (
        "A2 must be back by 14:00",
        _set(("aircraft", "A2", {"available_to": _at("14:00")})),
    ),
    "i1-out-of-hours": (
        "I1 has no flying minutes left",
        _set(("instructors", "I1", {"previous_flight_minutes": 240})),
    ),
    "i1-one-hour-left": (
        "I1 can fly only one more hour",
        _set(("instructors", "I1", {"previous_flight_minutes": 180})),
    ),
    "s1-student-late": (
        "Student S1 arrives at 12:30",
        _set(("students", "S1", {"available_from": _at("12:30")})),
    ),
    "s2-student-absent": (
        "Student S2 leaves at 11:00",
        _set(("students", "S2", {"available_to": _at("11:00")})),
    ),
    "weather-closes-early": (
        "Weather is only known to be good until 13:30",
        _set(("weather", "current", {"valid_to": _at("13:30")})),
    ),
    "weather-storm": (
        "Weather is not clear",
        _set(("weather", "current", {"status": "storm"})),
    ),
    "f2-most-important": (
        "F2 becomes priority 5, F1 priority 1",
        _set(("flights", "F1", {"priority": 1}), ("flights", "F2", {"priority": 5})),
    ),
    "three-flights-hit": (
        "A3 is grounded and its flight F4 is affected too",
        _set(
            ("aircraft", "A3", {"state": "grounded"}),
            ("disruption", "D1", {"affected_flight_ids": ["F1", "F2", "F4"]}),
        ),
    ),
}


def answer_key(change) -> dict:
    """The best possible outcome for a case, by trying every combination."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        env = evaluate.Env(Path(directory))
        change(env)
        disruption = store.read_disruption(env.conn, SCOPE, "D1")
        found = optimality.all_valid_plans(
            snapshot=env.roster(),
            policy=store.read_policy(env.conn),
            weather=store.read_weather(env.conn, SCOPE),
            affected=disruption.affected_flight_ids,
            now=env.clock.now(),
        )
        env.conn.close()
    affected = len(disruption.affected_flight_ids)
    if not found:
        return {"best": None, "blocked": True, "plan": "no plan can be valid"}
    best, plan = found[0]
    return {
        "best": list(best),
        "blocked": best[0] == affected,  # nothing can be recovered
        "plan": describe([c.model_dump(mode="json") for c in plan.changes]),
    }


def describe(changes: list[dict]) -> str:
    parts = []
    for c in sorted(changes, key=lambda c: c["flight_id"]):
        if c["status"] == "deferred":
            parts.append(f"{c['flight_id']} deferred")
        else:
            parts.append(
                f"{c['flight_id']} {c['start'][11:16]} "
                f"{c['aircraft_id']} {c['instructor_id']}"
            )
    return "; ".join(parts)


def verdict(key: dict, trace: dict) -> tuple[str, list | None, str]:
    """(verdict, objective the model reached, its plan in words)."""
    options = (trace["result"] or {}).get("options") or []
    got = list(options[0]["objective"]) if options else None
    plan = describe(options[0]["changes"]) if options else "-"
    state = trace["state"]
    if state == "blocked" and key["blocked"]:
        return "CORRECT (blocked)", got, plan
    if state in ("completed", "awaiting_approval") and got:
        if key["blocked"]:
            return "WRONG: claims a recovery", got, plan
        return ("BEST" if got <= key["best"] else "VALID, NOT BEST"), got, plan
    return f"DID NOT FINISH: {trace['reason_code']}", got, plan


def run_real(names: list[str], level: int, pause: float, out: Path) -> None:
    load_env_file(evaluate.ROOT / ".env")
    model = model_from_env()
    if model is None:
        raise SystemExit("NOT RUN: put SKYNET_MODEL_NAME and API key in .env")
    folder = out / model.name.replace("/", "-") / f"level{level}"
    rows = []
    for number, name in enumerate(names):
        if number:
            time.sleep(pause)  # free tiers limit requests per minute
        story, change = CASES[name]
        key = answer_key(change)
        trace, elapsed = evaluate.real_run(level, change, model)
        result, got, plan = verdict(key, trace)
        errors = [
            e["error"]
            for e in trace["events"]
            if e["type"] == "model_attempt" and e["error"]
        ]
        row = {
            "case": name,
            "what_happened": story,
            "best_possible": key["best"],
            "best_plan": key["plan"],
            "verdict": result,
            "model_objective": got,
            "model_plan": plan,
            "rejected_plans": [
                sorted({v["code"] for v in r["violations"]})
                for r in (trace["result"] or {}).get("rejected", [])
            ],
            "provider_errors": errors,
            "elapsed_seconds": elapsed,
            "calls": (trace["result"] or {}).get("calls"),
            "model": model.name,
            "level": level,
        }
        rows.append(row)
        evaluate.write_json(folder / f"{name}.json", trace)
        evaluate.write_json(folder / "summary.json", rows)
        print(
            f"{name:22} {result:36} {elapsed:>5}s calls={row['calls']} "
            f"provider_errors={len(errors)}",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--only", nargs="+", choices=list(CASES))
    parser.add_argument("--level", type=int, choices=(1, 2), default=2)
    parser.add_argument("--pause", type=float, default=30.0)
    parser.add_argument(
        "--out", type=Path, default=evaluate.ROOT / "evaluation" / "cases"
    )
    args = parser.parse_args()
    names = args.only or list(CASES)
    if args.real:
        run_real(names, args.level, args.pause, args.out)
        return
    for name in names:
        story, change = CASES[name]
        key = answer_key(change)
        print(f"{name:22} {story}\n{'':22} best {key['best']}: {key['plan']}")


if __name__ == "__main__":
    main()
