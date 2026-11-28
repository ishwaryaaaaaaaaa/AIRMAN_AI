"""The four read-only tools.

Scope and run identity are injected by the server, never taken from the model.
There is no approve, apply, reset or maintenance tool.
"""

import json
import sqlite3
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from skynet import optimality, rules, runs, store
from skynet.budget import Budget, ProviderError, Stop
from skynet.models import PlanInput, Scope, ValidationResult, Weather


class WeatherSource(Protocol):
    def fetch(
        self, conn: sqlite3.Connection, scope: Scope, timeout: float
    ) -> object: ...


class DbWeatherSource:
    """Local adapter over the fixtures. Tests substitute failing sources."""

    def fetch(self, conn, scope, timeout) -> object:
        weather = store.read_weather(conn, scope)
        if weather is None:
            raise ProviderError("http", 404)
        return weather.model_dump(mode="json")


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


TOOLS: dict[str, tuple[type[BaseModel], str]] = {
    "read_snapshot": (
        NoArguments,
        "Roster, resources, policy, disruption and revision identifiers for "
        "your school and base.",
    ),
    "read_weather": (NoArguments, "Current weather evidence with its version."),
    "validate_plan": (
        PlanInput,
        "Check proposed changes against every operating rule. Include every "
        "affected flight, scheduled or explicitly deferred, and the revisions "
        "you read. Times need an offset, e.g. 2026-12-01T12:15:00+05:30.",
    ),
    "read_run": (NoArguments, "This run's state and completed steps."),
}


def parameters(model: type[BaseModel]) -> dict:
    """The model's JSON schema without titles, to save tokens."""

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "title"}
        return [strip(v) for v in node] if isinstance(node, list) else node

    return strip(model.model_json_schema())


# The policy fields a planner needs; the checker always uses the full record.
PLANNING_POLICY = {
    "policy_id",
    "version",
    "max_delay_minutes",
    "slot_increment_minutes",
    "aircraft_buffer_minutes",
    "instructor_buffer_minutes",
    "student_buffer_minutes",
    "weather_max_age_minutes",
    "module_prerequisites",
}


def tool_specs() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters(model),
            },
        }
        for name, (model, description) in TOOLS.items()
    ]


class ToolRunner:
    def __init__(
        self,
        conn: sqlite3.Connection,
        scope: Scope,
        run_id: str,
        disruption_id: str,
        budget: Budget,
        weather_source: WeatherSource,
        log,
    ):
        self.conn = conn
        self.scope = scope
        self.run_id = run_id
        self.disruption_id = disruption_id
        self.budget = budget
        self.weather_source = weather_source
        self.log = log
        self.weather: Weather | None = None  # only what was fetched this run
        self.candidates: dict[str, dict] = {}  # valid plans, keyed by option id
        self.plans: dict[str, PlanInput] = {}  # every validated plan, by plan id
        self.expose_plan_ids = False  # Level 2 submits one of these
        self.rejected: list[dict] = []
        self.validations = 0

    def run(self, name: str, arguments: str) -> dict:
        """Validate the name and arguments, then execute. Never raises for them."""
        if name not in TOOLS:
            self.budget.use_tool_call()
            self.log("tool_rejected", tool=name[:80], error="UNKNOWN_TOOL")
            return {"error": "UNKNOWN_TOOL", "allowed": list(TOOLS)}
        try:
            parsed = TOOLS[name][0].model_validate_json(arguments)
        except ValidationError as error:
            self.budget.use_tool_call()
            details = [
                {"field": ".".join(map(str, e["loc"])), "problem": e["msg"]}
                for e in error.errors(include_url=False)[:10]
            ]
            self.log("tool_rejected", tool=name, error="BAD_ARGUMENTS")
            return {"error": "BAD_ARGUMENTS", "details": details}

        started = self.budget.clock.monotonic()
        if name == "read_weather":
            result = self._read_weather()
        else:
            self.budget.use_tool_call()
            if name == "read_snapshot":
                result = self._read_snapshot()
            elif name == "validate_plan":
                result = self._validate(parsed)
            else:
                result = self._read_run()
        self.log(
            "tool_call",
            tool=name,
            duration_ms=round((self.budget.clock.monotonic() - started) * 1000),
        )
        return result

    def fetch_weather(self, *, charge) -> Weather:
        """Fetch with retries and schema checks. Failure never keeps old data."""
        self.weather = None

        def attempt_log(attempt, error):
            self.log(
                "dependency_attempt",
                dependency="weather",
                attempt=attempt,
                error=str(error) if error else None,
            )

        try:
            raw = self.budget.with_retries(
                lambda timeout: self.weather_source.fetch(
                    self.conn, self.scope, timeout
                ),
                charge=charge,
                on_attempt=attempt_log,
            )
        except ProviderError as error:
            raise Stop("blocked", "WEATHER_UNAVAILABLE") from error
        try:
            weather = Weather.model_validate_json(json.dumps(raw))
        except (ValidationError, TypeError, ValueError) as error:
            raise Stop("blocked", "WEATHER_MALFORMED") from error

        problems = rules.weather_problems(
            self.budget.policy, self.scope, weather, self.budget.clock.now()
        )
        self.log(
            "evidence",
            evidence_id=weather.evidence_id,
            version=weather.version,
            problems=[p.code.value for p in problems],
        )
        if problems:
            raise Stop("blocked", problems[0].code.value)
        self.weather = weather
        return weather

    def _read_weather(self) -> dict:
        weather = self.fetch_weather(charge=self.budget.use_tool_call)
        return weather.model_dump(mode="json")

    def _read_snapshot(self) -> dict:
        snapshot = store.read_snapshot(self.conn, self.scope)
        policy = store.read_policy(self.conn)
        disruption = store.read_disruption(self.conn, self.scope, self.disruption_id)
        event = disruption.model_dump(mode="json")
        event["untrusted_note"] = event.pop("note")
        # Scope is stated once, not on every record.
        scoped = {"school_id", "base_id"}
        for key in scoped:
            del event[key]
        groups = ("aircraft", "instructors", "students", "flights")
        return {
            "snapshot": snapshot.model_dump(
                mode="json", exclude={g: {"__all__": scoped} for g in groups}
            ),
            "policy": policy.model_dump(mode="json", include=PLANNING_POLICY),
            "disruption": event,
        }

    def optimality(self, objective: tuple[int, int, int]) -> dict:
        """For the dispatcher only, after the agent has finished. Not a tool."""
        disruption = store.read_disruption(self.conn, self.scope, self.disruption_id)
        try:
            result = optimality.check(
                objective,
                snapshot=store.read_snapshot(self.conn, self.scope),
                policy=store.read_policy(self.conn),
                weather=self.weather,
                affected=disruption.affected_flight_ids,
                now=self.budget.clock.now(),
            )
        except Exception as error:  # informational: never fail the run over it
            result = {"checked": False, "reason": type(error).__name__}
        self.log("optimality_check", **result)
        return result

    def validate(self, plan: PlanInput) -> ValidationResult:
        disruption = store.read_disruption(self.conn, self.scope, self.disruption_id)
        return rules.validate(
            plan,
            snapshot=store.read_snapshot(self.conn, self.scope),
            policy=store.read_policy(self.conn),
            weather=self.weather,
            affected=disruption.affected_flight_ids,
            now=self.budget.clock.now(),
        )

    def _validate(self, plan: PlanInput) -> dict:
        self.validations += 1
        result = self.validate(plan)
        response = result.model_dump(mode="json")
        plan_id = f"plan-{self.validations}"
        self.plans[plan_id] = plan
        if self.expose_plan_ids:
            response["plan_id"] = plan_id
        changes =[c.model_dump(mode="json") for c in plan.changes]
        if result.valid:
            # The same schedule validated twice is one option, not two.
            key = sorted(
                (c.flight_id, c.status, c.start, c.aircraft_id, c.instructor_id)
                for c in plan.changes
            )
            option_id = next(
                (i for i, c in self.candidates.items() if c["key"] == key),
                f"option-{len(self.candidates) + 1}",
            )
            self.candidates[option_id] = {
                "key": key,
                "plan": plan,
                "objective": result.objective.as_tuple(),
            }
            response["option_id"] = option_id
        else:
            self.rejected.append(
                {"changes": changes, "violations": response["violations"]}
            )
        self.log(
            "validation",
            valid=result.valid,
            violations=[v.code.value for v in result.violations],
            snapshot_revision=result.snapshot_revision,
        )
        return response

    def _read_run(self) -> dict:
        run = runs.get_run(self.conn, self.scope, self.run_id)
        return {
            "state": run["state"],
            "step": run["step"],
            "events": [
                {"type": e["type"], **{k: e[k] for k in ("tool", "valid") if k in e}}
                for e in run["events"]
            ],
        }
