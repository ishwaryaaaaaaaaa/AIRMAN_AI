"""A short decision report for the dispatcher, built only from stored facts."""

import sqlite3

from skynet import proposals, runs, store
from skynet.models import Scope


def dispatcher_report(conn: sqlite3.Connection, scope: Scope, run_id: str) -> str:
    """Call before apply: 'before' values come from the current roster."""
    run = runs.get_run(conn, scope, run_id)
    if run is None:
        raise LookupError("no such run")
    history = proposals.history(conn, run_id)
    if run["state"] != "awaiting_approval" or not history["proposals"]:
        return (
            f"# Dispatcher report: {run_id}\n\n"
            f"Nothing to approve. State: {run['state']}"
            f" ({run['reason_code'] or 'no reason code'}).\n"
        )
    result, proposal = run["result"], history["proposals"][-1]
    snapshot = store.read_snapshot(conn, scope)
    policy = store.read_policy(conn)

    lines = [
        f"# Dispatcher report: {run_id}",
        "",
        "Synthetic data and exercise rules only. Nothing has been changed yet.",
        "",
        "## Proposed changes",
        "",
        "| Flight | Now | Proposed |",
        "|---|---|---|",
    ]
    for change in proposal["changes"]:
        flight = snapshot.flights[change["flight_id"]]
        before = (
            f"{_time(flight.start)}-{_time(flight.end)}, "
            f"{flight.aircraft_id}, {flight.instructor_id}"
        )
        after = (
            f"DEFERRED: {change['reason']}"
            if change["status"] == "deferred"
            else f"{change['start'][11:16]}-{change['end'][11:16]}, "
            f"{change['aircraft_id']}, {change['instructor_id']}"
        )
        lines.append(f"| {flight.id} | {before} | {after} |")

    deferred, delay, substitutions = proposal["objective"]
    review = next(
        (h["message"] for h in reversed(history["handoffs"]) if h["from"] == "reviewer"),
        {},
    )
    lines += [
        "",
        f"Deferred flights: {deferred}. Priority-weighted delay: {delay}. "
        f"Substitutions: {substitutions}.",
        f"Proposal versions: {len(history['proposals'])}. "
        f"Search was not exhaustive ({result['search']['plans_validated']} plans checked).",
        _best_line(result.get("optimality")),
        "",
        "## Unresolved risks",
        "",
    ]
    lines += [f"- {risk}" for risk in _risks(proposal, result)]
    lines += [
        "",
        "## Model opinions (not verified facts)",
        "",
        f"- Planner: {_one_line(proposal['decision_summary'])}",
        f"- Reviewer: {_one_line(review.get('summary', ''))}",
        "",
        "## To approve",
        "",
        f"- Proposal hash: `{proposal['proposal_hash']}`",
        f"- Expected snapshot revision: {proposal['snapshot_revision']}",
        f"- Evidence: {', '.join(proposal['evidence_refs'])}",
        f"- Approval lasts {policy.approval_ttl_minutes} minutes and only the "
        "approving dispatcher can apply it.",
        f"- Apply before {_time_of(result['apply_before'])} IST, or the weather "
        "evidence is too old.",
        "- All rules run again at apply. Any roster or evidence change blocks it.",
        "",
    ]
    return "\n".join(lines)


def _risks(proposal: dict, result: dict) -> list[str]:
    scheduled = [c for c in proposal["changes"] if c["status"] == "scheduled"]
    risks = []
    for field, label in (("aircraft_id", "aircraft"), ("instructor_id", "instructor")):
        used = {c[field] for c in scheduled}
        if len(scheduled) > 1 and len(used) == 1:
            risks.append(
                f"All recovered flights depend on {label} {used.pop()}. "
                "Losing it breaks the whole plan."
            )
    for change in proposal["changes"]:
        if change["status"] == "deferred":
            risks.append(f"{change['flight_id']} is not recovered.")
    risks.append(
        f"Weather evidence expires for apply at {_time_of(result['apply_before'])}."
    )
    risks.append("The grounded aircraft has no release; do not plan on its return.")
    return risks


def _best_line(found: dict | None) -> str:
    if not found or not found["checked"]:
        return "Brute-force check: not checked, so a better plan may exist."
    tried = f"{found['combinations']:,} combinations tried"
    if found["proposal_is_best"]:
        return f"Brute-force check: no better plan exists under the rules ({tried})."
    best = tuple(found["best_objective"])
    return (
        f"Brute-force check: **a better plan exists**, scoring {best} "
        f"(deferred, weighted delay, substitutions; {tried})."
    )


def _time(value) -> str:
    return value.strftime("%H:%M") if value else "-"


def _time_of(iso: str) -> str:
    return iso[11:16]


def _one_line(text: str) -> str:
    return " ".join(text.split())[:300] or "(none)"
