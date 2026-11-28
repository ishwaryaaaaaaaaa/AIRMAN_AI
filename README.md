# Skynet disruption recovery

Work in progress. All data is synthetic; the rules are exercise rules only.

## Status

| Part | State |
|---|---|
| Data models, SQLite store, seed/reset | Done |
| Rule checker, ranking, tests | Done |
| Tools, scripted and real model adapters, Level 1 agent | Done (scripted tests only) |
| API: create, read, approve, apply, health | Done |
| Level 2: planner, reviewer, coordinator | Done (scripted tests only) |
| Approval, atomic apply, idempotency, restart | Done |
| Scenario runner, traces, dispatcher report, CI | Done (scripted) |
| Real-model runs | Required cases and comparison run (small sample); see EVALUATION.md |
| Demo video | Not done |

## Run

```powershell
uv sync
```

```powershell
uv run python -m skynet.cli seed
```

```powershell
uv run pytest
```

## Scenarios and reports

```powershell
uv run python -m skynet.evaluate
```

Writes `evaluation/`. See [EVALUATION.md](EVALUATION.md),
[DECISIONS.md](DECISIONS.md) and [AI_USAGE.md](AI_USAGE.md).

For a dispatcher report on a run that is awaiting approval (replace `RUN_ID`):

```powershell
uv run python -m skynet.cli report RUN_ID
```

## API

```powershell
uv run python -m skynet.cli serve
```

Interactive docs are at `http://127.0.0.1:8000/docs`. Tokens are the synthetic
ones in `data/identities.json`.

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs -H "Authorization: Bearer dispatcher-a-token" -H "Idempotency-Key: demo-1" -H "Content-Type: application/json" -d '{\"level\":1,\"disruption_id\":\"D1\"}'
```

### Level 2: plan, review, approve, apply

Start a run with `"level":2`, then read it until the state is
`awaiting_approval`. Copy `result.proposal_hash` and
`result.proposal_snapshot_revision` into these (replace `RUN_ID` and `HASH`):

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs/RUN_ID/approve -H "Authorization: Bearer dispatcher-a-token" -H "Content-Type: application/json" -d '{\"proposal_hash\":\"HASH\",\"expected_snapshot_revision\":1}'
```

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs/RUN_ID/apply -H "Authorization: Bearer dispatcher-a-token" -H "Idempotency-Key: apply-1" -H "Content-Type: application/json" -d '{\"proposal_hash\":\"HASH\",\"expected_snapshot_revision\":1}'
```

Add `"decision":"reject"` to the approve body to reject instead.

## Real model

Copy `.env.example` to `.env` (ignored by git) and fill it in, or set the same
variables in your shell. Then:

```powershell
uv run python -m skynet.cli run
```

```powershell
uv run python -m skynet.cli run --level 2
```

Without them the command reports NOT RUN, and API runs fail with
`MODEL_NOT_CONFIGURED`.

## Inspector (optional learning tool)

A local page that shows, in order, what is sent to the model, what it replies,
each tool call, each rule check, the handoffs, approval and apply.

```powershell
uv run python -m skynet.inspector
```

Open `http://127.0.0.1:8765`. It offers scripted stories (no key needed) and,
if `.env` is set, the real model. It is not part of the service: it uses its own
temporary database, records only while its own actions run, listens on this
computer only and has no login.

## Level 1 behaviour

- **Clock:** the CLI and server start at the fixture time (1 Dec 2026 10:30 IST)
  and run at real speed. `--real-time` uses the system clock, which is what a
  production service would do.
- **Run states:** `completed` is added for a successful Level 1 run, which never
  awaits approval.
- **Budgets:** every model attempt and every requested tool call counts, including
  rejected ones. The server's final recheck is bound by the deadline but is not
  counted as an agent tool call.
- **Restart:** unfinished runs are marked `failed` / `INTERRUPTED_BY_RESTART`.
  This assumes one server process per database.
- **Timeouts:** the model HTTP timeout applies per network phase; a reply that
  arrives after the planning deadline is discarded.

## Level 2 behaviour

- **Roles:** planner (has the read-only tools) and reviewer (no tools) have
  separate prompts and separate conversations. The coordinator is plain code.
- **Handoffs:** the reviewer must echo run, proposal ID and hash, revision,
  school and base, and cite known evidence. Anything else is not routed.
- **Reviewer limits:** `revise` and `reject` both send the proposal back, at most
  twice. An `accept` of a plan with rule violations is overridden.
- **Proposals:** immutable and versioned. The hash is SHA-256 of the proposal as
  JSON with sorted keys, changes sorted by flight, times in +05:30.
- **Approval:** bound to the actor, hash and revisions; expires after 10 minutes.
  The same dispatcher must apply. Approval is idempotent while it is valid.
- **Apply:** weather is re-read within 5 seconds, then all rules run again under
  the database write lock. Roster, revision, idempotency record and audit commit
  together or not at all. A stale proposal returns 409 and needs a new run.
- **Weather age:** the fixture observation (10:25) is too old after 10:40, even
  if an approval is still valid. The run result shows this as `apply_before`.
  Restart the server and reseed before a demo.
- **One recovery per disruption:** after an apply, new runs for it are blocked.

## Layout

- `skynet/agent.py`: Level 1 loop, prompt and final recheck
- `skynet/coordinator.py`: Level 2 planner, reviewer and gate
- `skynet/proposals.py`: proposal and review contracts
- `skynet/approval.py`: approval and atomic apply
- `skynet/tools.py`: the four read-only tools
- `skynet/llm.py`: scripted and OpenAI-compatible model adapters
- `skynet/budget.py`: shared limits and retries
- `skynet/api.py`, `skynet/runs.py`: HTTP API and durable run state
- `skynet/evaluate.py`, `skynet/report.py`: scenario runner and reports
- `skynet/rules.py`: deterministic operating rules and objective
- `skynet/store.py`: scoped reads, seeding, maintenance writer
- `skynet/optimality.py`: brute-force "is this the best?" check, shown to the
  dispatcher and hidden from agents
- `skynet/cases.py`: varied situations with brute-force answers (see
  EVALUATION.md)
- `data/`: supplied fixtures, byte-identical to `data/manifest.json`
