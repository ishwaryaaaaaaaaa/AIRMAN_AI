"""Local learning tool: watch everything the backend does for one run.

    python -m skynet.inspector        then open http://127.0.0.1:8765

Not part of the service. It records by wrapping functions only while one of its
own actions runs, uses its own temporary database, and listens on this computer
only. API keys are never recorded: only messages and replies are seen.
"""

import json
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from skynet import (
    approval,
    cases,
    coordinator,
    db,
    evaluate,
    optimality,
    proposals,
    report,
    rules,
    runs,
    store,
    tools,
)
from skynet.clock import ScenarioClock
from skynet.llm import ModelReply, ScriptedModel, load_env_file, model_from_env
from skynet.models import FlightChange, PlanInput

SCOPE = evaluate.SCOPE
PAGE = Path(__file__).with_name("inspector.html")

SCENARIOS = {
    "good": "Good plan first time",
    "mistake": "AI makes a mistake, then fixes it",
    "forbidden": "AI tries to apply the change itself",
    "poorer": "AI hands in a valid but poorer plan",
}

# Which rule codes belong to which check, for a readable pass/fail list.
CHECKS = {
    "Data versions are current": ("STALE_",),
    "Weather is present, clear, recent and covers the flights": ("WEATHER_",),
    "Every affected flight listed once, no others": (
        "UNKNOWN_FLIGHT",
        "DUPLICATE_FLIGHT",
        "FLIGHT_NOT_AFFECTED",
        "MISSING_AFFECTED_FLIGHT",
    ),
    "Deferrals are explicit and complete": ("DEFERRED_", "MISSING_FIELD"),
    "Timing: not early, within delay limit, right slot, same length": (
        "NO_ORIGINAL_TIME",
        "EARLY_START",
        "DELAY_TOO_LONG",
        "BAD_TIME_SLOT",
        "DURATION_CHANGED",
    ),
    "Aircraft exists, is operational and supports the module": (
        "UNKNOWN_AIRCRAFT",
        "AIRCRAFT_NOT_OPERATIONAL",
        "AIRCRAFT_MODULE",
    ),
    "Instructor and student are qualified": (
        "UNKNOWN_INSTRUCTOR",
        "UNKNOWN_STUDENT",
        "INSTRUCTOR_MODULE",
        "STUDENT_PREREQUISITE",
    ),
    "Everyone is available for the whole flight": ("OUTSIDE_AVAILABILITY",),
    "No clashes, including gaps between flights": (
        "AIRCRAFT_CONFLICT",
        "INSTRUCTOR_CONFLICT",
        "STUDENT_CONFLICT",
    ),
    "Instructor daily flying minutes": ("INSTRUCTOR_MINUTES",),
}


class Log:
    """The timeline shown on the page."""

    def __init__(self):
        self.entries: list[dict] = []
        self._start = time.monotonic()
        self._lock = threading.Lock()

    def add(self, kind: str, title: str, data=None, ok: bool | None = None):
        # Round trip: later changes to the live objects must not alter history.
        data = json.loads(json.dumps(data, default=str))
        with self._lock:
            self.entries.append(
                {
                    "n": len(self.entries) + 1,
                    "seconds": round(time.monotonic() - self._start, 2),
                    "kind": kind,
                    "title": title,
                    "data": data,
                    "ok": ok,
                }
            )


def _clean(messages: list[dict]) -> list[dict]:
    """Drop opaque provider signatures; they are noise, not content."""
    out = json.loads(json.dumps(messages))
    for message in out:
        for call in message.get("tool_calls") or []:
            call.pop("extra_content", None)
    return out


class RecordingModel:
    """Passes calls through and records what was sent and what came back."""

    def __init__(self, inner, log: Log, sent: dict):
        self.inner = inner
        self.log = log
        self.sent = sent  # role -> number of messages already shown
        self.name = inner.name

    def complete(self, messages, specs, timeout):
        reviewer = messages[0]["content"] == coordinator.REVIEWER_PROMPT
        role = "reviewer" if reviewer else "planner"
        seen = self.sent.get(role, 0)
        if seen > len(messages) or (reviewer and len(messages) == 2):
            seen = 0  # the reviewer starts a new conversation each time
        self.sent[role] = len(messages)
        offered = [s["function"]["name"] for s in specs]
        self.log.add(
            "to_llm",
            f"Sent to {role} AI ({self.name}): {len(messages) - seen} new message(s)",
            {
                "new_messages": _clean(messages[seen:]),
                "tools_offered": offered,
                "everything_sent": _clean(messages),
                "tool_definitions": specs,
            },
        )
        try:
            reply = self.inner.complete(messages, specs, timeout)
        except Exception as error:
            self.log.add("from_llm", f"{role} AI call failed: {error}", ok=False)
            raise
        names = ", ".join(c.name for c in reply.tool_calls)
        self.log.add(
            "from_llm",
            f"{role} AI asks to call: {names}" if names else f"{role} AI replied in text",
            {
                "text": reply.text,
                "tool_calls": [
                    {"name": c.name, "arguments": _parse(c.arguments)}
                    for c in reply.tool_calls
                ],
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
            },
        )
        return reply


def _parse(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def _checklist(result) -> list[dict]:
    rows = []
    for label, prefixes in CHECKS.items():
        found = [v for v in result.violations if v.code.value.startswith(prefixes)]
        rows.append(
            {
                "check": label,
                "problems": [f"{v.code.value}: {v.message}" for v in found],
            }
        )
    return rows


_PATCH_LOCK = threading.Lock()


@contextmanager
def recording(log: Log, step: str | None = None):
    """Wrap the interesting functions for one action, then put them back."""
    quiet = threading.local()
    now = {"step": step}  # why the checker is running, for the titles
    why = {
        "validating": "Rule checker (checking the submitted plan)",
        "reviewing": "Rule checker (rechecking a plan to show the reviewer)",
        "gate": "Rule checker (final check before asking the human)",
        "awaiting_approval": "Rule checker (checking again at apply)",
        "approved": "Rule checker (checking again at apply)",
    }
    originals = [
        (rules, "validate", rules.validate),
        (optimality, "check", optimality.check),
        (tools.ToolRunner, "run", tools.ToolRunner.run),
        (runs, "add_event", runs.add_event),
        (runs, "set_state", runs.set_state),
        (proposals, "add_handoff", proposals.add_handoff),
        (coordinator, "_check_review", coordinator._check_review),
    ]
    real = {name: function for _, name, function in originals}

    def validate(plan, **kwargs):
        result = real["validate"](plan, **kwargs)
        if not getattr(quiet, "on", False):
            codes = ", ".join(sorted({v.code.value for v in result.violations}))
            who = why.get(now["step"], "Rule checker")
            log.add(
                "code_check",
                f"{who}: plan passes" if result.valid else f"{who}: rejected ({codes})",
                {
                    "plan": plan.model_dump(mode="json"),
                    "checks": _checklist(result),
                    "score": result.objective.as_tuple() if result.objective else None,
                },
                ok=result.valid,
            )
        return result

    def check(proposed, **kwargs):
        quiet.on = True  # thousands of validations: show one summary instead
        try:
            found = real["check"](proposed, **kwargs)
        finally:
            quiet.on = False
        log.add(
            "code_check",
            f"Brute force: tried {found['combinations']:,} combinations",
            found,
            ok=found.get("proposal_is_best"),
        )
        return found

    def run_tool(self, name, arguments):
        log.add("tool", f"Server runs tool: {name}", {"arguments": _parse(arguments)})
        result = real["run"](self, name, arguments)
        log.add(
            "tool",
            f"Tool result sent back to the AI: {name}",
            result,
            ok=False if "error" in result else None,
        )
        return result

    def add_event(conn, run_id, at, kind, /, **fields):
        real["add_event"](conn, run_id, at, kind, **fields)
        hidden = {"actor_id", "school_id", "base_id"}
        data = {k: v for k, v in fields.items() if k not in hidden}
        log.add("event", f"Audit log: {kind}", data)

    def set_state(conn, run_id, state, step, reason_code=None, result=None):
        real["set_state"](conn, run_id, state, step, reason_code, result)
        now["step"] = step
        reason = f" ({reason_code})" if reason_code else ""
        log.add("state", f"Run is now: {state} / {step}{reason}", result)

    def add_handoff(conn, run_id, at, sender, receiver, body):
        real["add_handoff"](conn, run_id, at, sender, receiver, body)
        log.add("handoff", f"Handoff: {sender} to {receiver}", body)

    def check_review(text, envelope, refs, ids):
        review, problem = real["_check_review"](text, envelope, refs, ids)
        log.add(
            "code_check",
            "Code accepts the reviewer's reply format"
            if review
            else f"Code rejects the reviewer's reply: {problem}",
            {"reply": _parse(text), "expected_envelope": envelope},
            ok=review is not None,
        )
        return review, problem

    wrappers = {
        "validate": validate,
        "check": check,
        "run": run_tool,
        "add_event": add_event,
        "set_state": set_state,
        "add_handoff": add_handoff,
        "_check_review": check_review,
    }
    with _PATCH_LOCK:
        try:
            for owner, name, _ in originals:
                setattr(owner, name, wrappers[name])
            yield
        finally:
            for owner, name, function in originals:
                setattr(owner, name, function)


def _plan_call(conn, *changes):
    snapshot = store.read_snapshot(conn, SCOPE)
    weather = store.read_weather(conn, SCOPE)
    plan = PlanInput(
        snapshot_revision=snapshot.snapshot_revision,
        policy_revision=snapshot.policy_revision,
        weather_evidence_id=weather.evidence_id,
        weather_version=weather.version,
        changes=changes,
    )
    return evaluate.tool("validate_plan", plan.model_dump_json())


def _review(decision: str, *entity_ids: str):
    """Scripted reviewer that cites the weather evidence it was actually sent
    (a situation may have raised its version, so it is not always WX-1@1)."""
    plain = evaluate.review(decision, *entity_ids)

    def reply(messages):
        text = plain(messages).text
        body = json.loads(text)
        request = json.loads(messages[1]["content"])
        refs = [r for r in request["proposal"].get("evidence_refs", []) if r.startswith("WX-")]
        if refs:
            body["evidence_refs"] = refs[:1]
        return ModelReply(text=json.dumps(body))

    return reply


class _Setter:
    """Lets a case's data change run against the inspector's own database."""

    def __init__(self, conn):
        self.conn = conn

    def set(self, kind, key, **fields):
        return store.update_record(self.conn, SCOPE, kind, key, **fields)


_SOLVED: dict[str, dict] = {}
_SOLVE_LOCK = threading.Lock()


def solve(case: str) -> dict:
    """Answer key for a situation, found by trying every combination (cached)."""
    with _SOLVE_LOCK:
        if case in _SOLVED:
            return _SOLVED[case]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        env = evaluate.Env(Path(directory))
        cases.CASES[case][1](env)
        disruption = store.read_disruption(env.conn, SCOPE, "D1")
        found = optimality.all_valid_plans(
            snapshot=env.roster(),
            policy=store.read_policy(env.conn),
            weather=store.read_weather(env.conn, SCOPE),
            affected=disruption.affected_flight_ids,
            now=env.clock.now(),
        )
        affected = list(disruption.affected_flight_ids)
        env.conn.close()
    if found:
        best, plan = found[0]
        poorer = next((p for o, p in found if o > best), None)
        key = {
            "best": list(best),
            "blocked": best[0] == len(affected),
            "plan": cases.describe([c.model_dump(mode="json") for c in plan.changes]),
        }
    else:
        plan = poorer = None
        key = {"best": None, "blocked": True, "plan": "no plan can be valid"}
    solved = {"key": key, "best": plan, "poorer": poorer, "affected": affected}
    with _SOLVE_LOCK:
        _SOLVED[case] = solved
    return solved


def scripted_models(conn, level: int, scenario: str, solved: dict):
    """Fake AI replies written in advance, so every path can be shown for free.

    The "good" plan is the brute-force best for the chosen situation, so every
    situation has a correct scripted answer."""
    best = solved["best"]
    best_changes = (
        best.changes
        if best
        else tuple(
            FlightChange(flight_id=f, status="deferred", reason="no capacity")
            for f in solved["affected"]
        )
    )
    good = _plan_call(conn, *best_changes)
    bad = _plan_call(
        conn,
        *[evaluate.GROUNDED_F1 if c.flight_id == "F1" else c for c in best_changes],
    )
    poorer = _plan_call(conn, *(solved["poorer"] or best).changes) if best else good
    attempts = {
        "good": [good],
        "mistake": [bad, good],
        "forbidden": [evaluate.tool("apply"), good],
        "poorer": [poorer],
    }[scenario]
    if level == 1:
        steps = [evaluate.read(), *attempts, evaluate.final("option-1")]
        return ScriptedModel(steps), None
    if scenario == "mistake":  # let the reviewer be the one to send it back
        planner = [
            evaluate.read(),
            bad,
            evaluate.submit("plan-1"),
            good,
            evaluate.submit("plan-2"),
        ]
        reviewer = [_review("revise", "F1"), _review("accept")]
    else:
        planner = [evaluate.read(), *attempts, evaluate.submit("plan-1")]
        reviewer = [_review("accept")]
    return ScriptedModel(planner), ScriptedModel(reviewer)


class Session:
    """One run on a fresh temporary database."""

    def __init__(self, directory: Path, number: int, case: str = "base"):
        self.path = directory / f"inspect-{number}.db"
        self.clock = ScenarioClock()
        self.log = Log()
        self.running = True
        self.run_id: str | None = None
        self.proposal: dict | None = None
        self.case = case
        self.verdict: str | None = None
        conn = db.connect(self.path)
        try:
            store.seed(conn)
            cases.CASES[case][1](_Setter(conn))  # the situation's data change
            self.original = self.flights(conn)
        finally:
            conn.close()

    def flights(self, conn) -> list[dict]:
        snapshot = store.read_snapshot(conn, SCOPE)
        return [f.model_dump(mode="json") for f in snapshot.flights.values()]

    def work(self, level: int, brain: str, scenario: str, model):
        solved = solve(self.case)  # before recording, so its checks stay out of the log
        conn = db.connect(self.path)
        try:
            with recording(self.log):
                run_id, _ = runs.create_run(
                    conn,
                    scope=SCOPE,
                    actor_id=evaluate.DISPATCHER.actor_id,
                    level=level,
                    disruption_id="D1",
                    key="inspector",
                    now=self.clock.now(),
                )
                self.run_id = run_id
                disruption = store.read_disruption(conn, SCOPE, "D1")
                self.log.add(
                    "state",
                    f"Dispatcher starts a Level {level} run for disruption D1",
                    disruption.model_dump(mode="json"),
                )
                story = cases.CASES[self.case][0]
                self.log.add("state", f"Situation: {story}")
                if brain == "scripted":
                    planner, reviewer = scripted_models(conn, level, scenario, solved)
                else:
                    planner, reviewer = model, None
                sent: dict = {}
                coordinator.execute(
                    conn,
                    run_id,
                    SCOPE,
                    model=RecordingModel(planner, self.log, sent),
                    reviewer=RecordingModel(reviewer, self.log, sent)
                    if reviewer
                    else None,
                    clock=self.clock,
                )
            self.judge(conn)
        except Exception as error:
            self.log.add("state", f"Inspector error: {type(error).__name__}", ok=False)
        finally:
            conn.close()
            self.running = False

    def judge(self, conn) -> None:
        """Compare the outcome with the brute-force answer for this situation."""
        trace = runs.get_run(conn, SCOPE, self.run_id) | proposals.history(
            conn, self.run_id
        )
        self.verdict, _, _ = cases.verdict(solve(self.case)["key"], trace)
        self.log.add("state", f"Verdict against the answer key: {self.verdict}")

    def act(self, action: str) -> None:
        """The dispatcher's buttons, and one outside change."""
        conn = db.connect(self.path)
        try:
            with recording(self.log, step="approved"):
                if action == "ground_a2":
                    revision = store.update_record(
                        conn, SCOPE, "aircraft", "A2", state="grounded"
                    )
                    self.log.add(
                        "human",
                        f"Maintenance grounds A2. Roster revision is now {revision}",
                    )
                    return
                found = proposals.latest(conn, self.run_id)
                if found is None:
                    self.log.add("human", "There is no proposal to act on", ok=False)
                    return
                proposal, digest = found
                arguments = dict(
                    proposal_hash=digest,
                    expected_snapshot_revision=proposal.snapshot_revision,
                    clock=self.clock,
                )
                self.log.add("human", f"Dispatcher presses {action}", arguments | {"clock": None})
                try:
                    if action == "apply":
                        outcome = approval.apply(
                            conn,
                            evaluate.DISPATCHER,
                            self.run_id,
                            key="inspector-apply",
                            **arguments,
                        )
                    else:
                        outcome = approval.approve(
                            conn,
                            evaluate.DISPATCHER,
                            self.run_id,
                            decision=action,
                            **arguments,
                        )
                    self.log.add("human", f"{action}: done", outcome, ok=True)
                except approval.Refused as refused:
                    self.log.add(
                        "human",
                        f"{action} refused: {refused.code} (HTTP {refused.status})",
                        ok=False,
                    )
        finally:
            conn.close()

    def view(self, after: int) -> dict:
        conn = db.connect(self.path)
        try:
            run = runs.get_run(conn, SCOPE, self.run_id) if self.run_id else None
            text = None
            if run and not self.running and run["state"] == "awaiting_approval":
                text = report.dispatcher_report(conn, SCOPE, self.run_id)
            return {
                "running": self.running,
                "state": run["state"] if run else None,
                "level": run["level"] if run else None,
                "clock": self.clock.now().strftime("%H:%M:%S"),
                "entries": self.log.entries[after:],
                "original": self.original,
                "flights": self.flights(conn),
                "report": text,
                "case": {
                    "id": self.case,
                    "story": cases.CASES[self.case][0],
                    **solve(self.case)["key"],
                    "verdict": self.verdict,
                },
            }
        finally:
            conn.close()


class StartRequest(BaseModel):
    level: int = 2
    brain: str = "scripted"
    scenario: str = "good"
    case: str = "base"


class ActRequest(BaseModel):
    action: str


def create_app(directory: Path | None = None) -> FastAPI:
    directory = directory or Path(tempfile.mkdtemp(prefix="skynet-inspector-"))
    load_env_file(evaluate.ROOT / ".env")
    app = FastAPI(title="Skynet inspector", docs_url=None, openapi_url=None)
    # Refuse other host names, so a web page cannot reach this by DNS tricks.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )
    threading.Thread(
        target=lambda: [solve(name) for name in cases.CASES], daemon=True
    ).start()  # warm the answer keys so the first click is quick
    held: dict = {"session": None, "number": 0}
    board: dict = {"running": False, "rows": []}
    lock = threading.Lock()

    def own_page(marker: str | None):
        # A custom header cannot be sent cross-site without permission.
        if marker != "1":
            raise HTTPException(403, "use the inspector page")

    @app.get("/", response_class=HTMLResponse)
    def page():
        return PAGE.read_text(encoding="utf-8")

    @app.get("/api/options")
    def options():
        model = model_from_env()
        return {
            "scenarios": SCENARIOS,
            "cases": {name: story for name, (story, _) in cases.CASES.items()},
            "real_model": model.name if model else None,
        }

    @app.post("/api/start")
    def start(request: StartRequest, x_inspector: str | None = Header(None)):
        own_page(x_inspector)
        if (
            request.level not in (1, 2)
            or request.scenario not in SCENARIOS
            or request.case not in cases.CASES
        ):
            raise HTTPException(422, "unknown level or scenario")
        model = None
        if request.brain == "real":
            model = model_from_env()
            if model is None:
                raise HTTPException(409, "no real model configured in .env")
        elif request.brain != "scripted":
            raise HTTPException(422, "unknown brain")
        with lock:
            if held["session"] and held["session"].running:
                raise HTTPException(409, "a run is still going")
            held["number"] += 1
            session = held["session"] = Session(
                directory, held["number"], request.case
            )
        threading.Thread(
            target=session.work,
            args=(request.level, request.brain, request.scenario, model),
            daemon=True,
        ).start()
        return {"session": held["number"]}

    @app.post("/api/act")
    def act(request: ActRequest, x_inspector: str | None = Header(None)):
        own_page(x_inspector)
        if request.action not in ("approve", "reject", "apply", "ground_a2"):
            raise HTTPException(422, "unknown action")
        session = held["session"]
        if session is None or session.running:
            raise HTTPException(409, "no finished run")
        with lock:
            session.act(request.action)
        return {"ok": True}

    @app.post("/api/runall")
    def runall(request: StartRequest, x_inspector: str | None = Header(None)):
        """Run every situation one after another and fill the board."""
        own_page(x_inspector)
        if request.level not in (1, 2) or request.scenario not in SCENARIOS:
            raise HTTPException(422, "unknown level or scenario")
        model = None
        if request.brain == "real":
            model = model_from_env()
            if model is None:
                raise HTTPException(409, "no real model configured in .env")
        elif request.brain != "scripted":
            raise HTTPException(422, "unknown brain")
        with lock:
            if held["session"] and held["session"].running:
                raise HTTPException(409, "a run is still going")
            if board["running"]:
                raise HTTPException(409, "the board is already running")
            board.update(
                running=True,
                rows=[
                    {"case": n, "story": c[0], "state": "waiting"}
                    for n, c in cases.CASES.items()
                ],
            )
        threading.Thread(
            target=run_board, args=(request, model), daemon=True
        ).start()
        return {"ok": True}

    def run_board(request: StartRequest, model) -> None:
        try:
            for index, row in enumerate(board["rows"]):
                if index and request.brain == "real":
                    time.sleep(30)  # free tiers limit requests per minute
                row["state"] = "running"
                with lock:
                    held["number"] += 1
                    session = held["session"] = Session(
                        directory, held["number"], row["case"]
                    )
                session.work(request.level, request.brain, request.scenario, model)
                conn = db.connect(session.path)
                try:
                    run = runs.get_run(conn, SCOPE, session.run_id)
                finally:
                    conn.close()
                row.update(
                    state=run["state"] if run else "error",
                    reason=run["reason_code"] if run else None,
                    verdict=session.verdict,
                    best=solve(row["case"])["key"]["plan"],
                )
        finally:
            board["running"] = False

    @app.get("/api/board")
    def get_board():
        return board

    @app.get("/api/state")
    def state(after: int = 0):
        session = held["session"]
        if session is None:
            return {"session": 0}
        return {"session": held["number"]} | session.view(max(after, 0))

    return app


def main() -> None:
    import sys

    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765  # e.g. ... inspector 8791
    print(f"Open http://127.0.0.1:{port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
