"""HTTP API."""

import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from skynet import approval, coordinator, db, proposals, runs, store
from skynet.clock import Clock, SystemClock
from skynet.identity import Identity, load_identities
from skynet.llm import ModelAdapter, model_from_env
from skynet.tools import WeatherSource


class Body(BaseModel):
    # Unknown fields such as school_id or approved=true are rejected.
    model_config = ConfigDict(extra="forbid", strict=True)


class RunRequest(Body):
    level: Literal[1, 2]
    disruption_id: str


class ApplyRequest(Body):
    proposal_hash: str
    expected_snapshot_revision: int


class ApproveRequest(ApplyRequest):
    decision: Literal["approve", "reject"] = "approve"


def create_app(
    db_path: str | Path,
    *,
    clock: Clock | None = None,
    model_factory: Callable[[], ModelAdapter | None] = model_from_env,
    reviewer_factory: Callable[[], ModelAdapter | None] | None = None,
    weather_source: WeatherSource | None = None,
) -> FastAPI:
    clock = clock or SystemClock()
    identities = load_identities()

    @asynccontextmanager
    async def lifespan(app):
        conn = db.connect(db_path)
        try:
            runs.fail_interrupted(conn)
        finally:
            conn.close()
        yield

    app = FastAPI(title="Skynet recovery", lifespan=lifespan)

    def identity(authorization: str = Header(default="")) -> Identity:
        scheme, _, token = authorization.partition(" ")
        found = identities.get(token) if scheme.lower() == "bearer" else None
        if found is None:
            raise HTTPException(401, "invalid or missing token")
        return found

    def dispatcher(who: Identity = Depends(identity)) -> Identity:
        if who.role != "dispatcher":
            raise HTTPException(403, "role may only read")
        return who

    def background(run_id: str, who: Identity) -> None:
        conn = db.connect(db_path)
        try:
            coordinator.execute(
                conn,
                run_id,
                who.scope,
                model=model_factory(),
                reviewer=reviewer_factory() if reviewer_factory else None,
                clock=clock,
                weather_source=weather_source,
            )
        finally:
            conn.close()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/v1/runs", status_code=202)
    def start_run(
        body: RunRequest,
        tasks: BackgroundTasks,
        who: Identity = Depends(dispatcher),
        idempotency_key: str = Header(min_length=1, max_length=200),
    ):
        conn = db.connect(db_path)
        try:
            runs.reject_changed_payload(
                conn,
                scope=who.scope,
                actor_id=who.actor_id,
                level=body.level,
                disruption_id=body.disruption_id,
                key=idempotency_key,
            )
            if not store.read_disruption(conn, who.scope, body.disruption_id):
                raise HTTPException(404, "not found")
            run_id, created = runs.create_run(
                conn,
                scope=who.scope,
                actor_id=who.actor_id,
                level=body.level,
                disruption_id=body.disruption_id,
                key=idempotency_key,
                now=clock.now(),
            )
        except runs.IdempotencyConflict:
            raise HTTPException(409, "idempotency key reused with another payload")
        finally:
            conn.close()
        if created:
            tasks.add_task(background, run_id, who)
        return {"run_id": run_id}

    @app.get("/v1/runs/{run_id}")
    def read_run(run_id: str, who: Identity = Depends(identity)):
        conn = db.connect(db_path)
        try:
            run = runs.get_run(conn, who.scope, run_id)
            if run is None:
                raise HTTPException(404, "not found")
            return run | proposals.history(conn, run_id)
        finally:
            conn.close()

    def decide(operation, run_id, who, **arguments):
        conn = db.connect(db_path)
        try:
            return operation(conn, who, run_id, clock=clock, **arguments)
        except approval.Refused as refused:
            raise HTTPException(refused.status, {"code": refused.code})
        except runs.IdempotencyConflict:
            raise HTTPException(409, {"code": "IDEMPOTENCY_KEY_REUSED"})
        except sqlite3.OperationalError:  # e.g. write lock not obtained in time
            raise HTTPException(503, {"code": "DATABASE_BUSY"})
        finally:
            conn.close()

    @app.post("/v1/runs/{run_id}/approve")
    def approve_run(
        run_id: str,
        body: ApproveRequest,
        who: Identity = Depends(dispatcher),
        idempotency_key: str | None = Header(default=None, max_length=200),
    ):
        return decide(
            approval.approve,
            run_id,
            who,
            key=idempotency_key,
            **body.model_dump(),
        )

    @app.post("/v1/runs/{run_id}/apply")
    def apply_run(
        run_id: str,
        body: ApplyRequest,
        who: Identity = Depends(dispatcher),
        idempotency_key: str = Header(min_length=1, max_length=200),
    ):
        return decide(
            approval.apply,
            run_id,
            who,
            key=idempotency_key,
            weather_source=weather_source,
            **body.model_dump(),
        )

    return app
