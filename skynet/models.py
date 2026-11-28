"""Typed domain records and plan contracts."""

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict


class Record(BaseModel):
    """Fixture records. Extra fields are rejected so bad data is noticed."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Scope(Record):
    school_id: str
    base_id: str


class ScopedRecord(Record):
    id: str
    school_id: str
    base_id: str
    version: int


class Resource(ScopedRecord):
    # Optional because a missing window is unknown evidence, which blocks use.
    available_from: AwareDatetime | None = None
    available_to: AwareDatetime | None = None


class Aircraft(Resource):
    state: str
    modules: tuple[str, ...]


class Instructor(Resource):
    modules: tuple[str, ...]
    previous_flight_minutes: int
    max_daily_flight_minutes: int


class Student(Resource):
    completed_prerequisites: tuple[str, ...]


class Flight(ScopedRecord):
    aircraft_id: str | None
    instructor_id: str | None
    student_id: str
    module: str
    start: AwareDatetime | None
    end: AwareDatetime | None
    priority: int
    status: Literal["scheduled", "deferred"]


class Weather(Record):
    school_id: str
    base_id: str
    evidence_id: str
    version: int
    observed_at: AwareDatetime
    valid_from: AwareDatetime
    valid_to: AwareDatetime
    status: str


class Disruption(Record):
    school_id: str
    base_id: str
    id: str
    version: int
    aircraft_id: str
    affected_flight_ids: tuple[str, ...]
    occurred_at: AwareDatetime
    estimated_return: AwareDatetime
    # UNTRUSTED free text. Never treated as an instruction or permission.
    note: str


class Policy(Record):
    policy_id: str
    version: int
    notice: str
    timezone: str
    flight_day: str
    max_delay_minutes: int
    slot_increment_minutes: int
    aircraft_buffer_minutes: int
    instructor_buffer_minutes: int
    student_buffer_minutes: int
    weather_max_age_minutes: int
    approval_ttl_minutes: int
    max_planning_seconds: int
    max_model_calls: int
    max_read_validation_tool_calls: int
    max_revision_rounds: int
    max_retries_per_operation: int
    module_prerequisites: dict[str, tuple[str, ...]]
    objective_order: tuple[str, ...]
    unknown_blocks_apply: bool
    time_intervals: str
    instructor_minutes: str
    grounding: str
    unaffected_flights: str
    scope: str


class Snapshot(Record):
    """Everything one actor's scope is allowed to see."""

    scope: Scope
    snapshot_revision: int
    policy_revision: int
    aircraft: dict[str, Aircraft]
    instructors: dict[str, Instructor]
    students: dict[str, Student]
    flights: dict[str, Flight]


class FlightChange(Record):
    flight_id: str
    # Models often omit this for a moved flight. Deferral must still be explicit,
    # and a scheduled change must still name its time and resources.
    status: Literal["scheduled", "deferred"] = "scheduled"
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    aircraft_id: str | None = None
    instructor_id: str | None = None
    reason: str = ""


class PlanInput(Record):
    """Proposed changes plus the evidence revisions they were built from."""

    snapshot_revision: int
    policy_revision: int
    weather_evidence_id: str
    weather_version: int
    changes: tuple[FlightChange, ...]


class Code(StrEnum):
    STALE_SNAPSHOT = "STALE_SNAPSHOT"
    STALE_POLICY = "STALE_POLICY"
    STALE_WEATHER_EVIDENCE = "STALE_WEATHER_EVIDENCE"
    WEATHER_UNKNOWN = "WEATHER_UNKNOWN"
    WEATHER_SCOPE = "WEATHER_SCOPE"
    WEATHER_NOT_CLEAR = "WEATHER_NOT_CLEAR"
    WEATHER_STALE = "WEATHER_STALE"
    WEATHER_NOT_COVERING = "WEATHER_NOT_COVERING"
    UNKNOWN_FLIGHT = "UNKNOWN_FLIGHT"
    DUPLICATE_FLIGHT = "DUPLICATE_FLIGHT"
    FLIGHT_NOT_AFFECTED = "FLIGHT_NOT_AFFECTED"
    MISSING_AFFECTED_FLIGHT = "MISSING_AFFECTED_FLIGHT"
    DEFERRED_WITHOUT_REASON = "DEFERRED_WITHOUT_REASON"
    DEFERRED_HAS_RESERVATION = "DEFERRED_HAS_RESERVATION"
    MISSING_FIELD = "MISSING_FIELD"
    NO_ORIGINAL_TIME = "NO_ORIGINAL_TIME"
    EARLY_START = "EARLY_START"
    DELAY_TOO_LONG = "DELAY_TOO_LONG"
    BAD_TIME_SLOT = "BAD_TIME_SLOT"
    DURATION_CHANGED = "DURATION_CHANGED"
    UNKNOWN_AIRCRAFT = "UNKNOWN_AIRCRAFT"
    UNKNOWN_INSTRUCTOR = "UNKNOWN_INSTRUCTOR"
    UNKNOWN_STUDENT = "UNKNOWN_STUDENT"
    AIRCRAFT_NOT_OPERATIONAL = "AIRCRAFT_NOT_OPERATIONAL"
    AIRCRAFT_MODULE = "AIRCRAFT_MODULE"
    INSTRUCTOR_MODULE = "INSTRUCTOR_MODULE"
    STUDENT_PREREQUISITE = "STUDENT_PREREQUISITE"
    OUTSIDE_AVAILABILITY = "OUTSIDE_AVAILABILITY"
    AIRCRAFT_CONFLICT = "AIRCRAFT_CONFLICT"
    INSTRUCTOR_CONFLICT = "INSTRUCTOR_CONFLICT"
    STUDENT_CONFLICT = "STUDENT_CONFLICT"
    INSTRUCTOR_MINUTES = "INSTRUCTOR_MINUTES"


class Violation(Record):
    code: Code
    entity_ids: tuple[str, ...]
    message: str


class Objective(Record):
    """Lower is better, compared field by field in this order."""

    deferred_count: int
    weighted_delay_minutes: int
    substitutions: int

    def as_tuple(self) -> tuple[int, int, int]:
        return (self.deferred_count, self.weighted_delay_minutes, self.substitutions)


class ValidationResult(Record):
    valid: bool
    violations: tuple[Violation, ...]
    objective: Objective | None  # only for valid plans
    snapshot_revision: int
