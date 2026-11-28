"""Developer commands.

    python -m skynet.cli seed            reload fixtures (reset is the same)
    python -m skynet.cli serve           start the API
    python -m skynet.cli run [--level 2] one run with the real model
    python -m skynet.cli report RUN_ID   dispatcher decision report
"""

import argparse
import json
import sys
import uuid

from skynet import coordinator, db, proposals, report, runs, store
from skynet.clock import ScenarioClock, SystemClock
from skynet.identity import load_identities
from skynet.llm import load_env_file, model_from_env


def main() -> None:
    parser = argparse.ArgumentParser(prog="skynet")
    parser.add_argument("command", choices=["seed", "reset", "serve", "run", "report"])
    parser.add_argument("run_id", nargs="?", help="for the report command")
    parser.add_argument("--db", default="skynet.db")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--level", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--real-time",
        action="store_true",
        help="use the system clock instead of the fixture time",
    )
    args = parser.parse_args()
    load_env_file(store.DATA_DIR.parent / ".env")
    # The fixtures are dated, so local demos start at the fixture time.
    clock = SystemClock() if args.real_time else ScenarioClock()

    if args.command == "serve":
        import uvicorn

        from skynet.api import create_app

        uvicorn.run(create_app(args.db, clock=clock), port=args.port)
        return

    conn = db.connect(args.db)
    try:
        if args.command in ("seed", "reset"):
            store.seed(conn)
            print(f"{args.command}: fixtures loaded into {args.db}")
            return

        if args.command == "report":
            who = load_identities()["dispatcher-a-token"]
            if not args.run_id:
                sys.exit("usage: python -m skynet.cli report RUN_ID")
            try:
                print(report.dispatcher_report(conn, who.scope, args.run_id))
            except LookupError as error:
                sys.exit(str(error))
            return

        model = model_from_env()
        if model is None:
            sys.exit(
                "NOT RUN: set SKYNET_MODEL_NAME and SKYNET_MODEL_API_KEY "
                "in .env or your shell (see .env.example)."
            )
        who = load_identities()["dispatcher-a-token"]
        run_id, _ = runs.create_run(
            conn,
            scope=who.scope,
            actor_id=who.actor_id,
            level=args.level,
            disruption_id="D1",
            key=uuid.uuid4().hex,
            now=clock.now(),
        )
        coordinator.execute(conn, run_id, who.scope, model=model, clock=clock)
        run = runs.get_run(conn, who.scope, run_id)
        print(json.dumps(run | proposals.history(conn, run_id), indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
