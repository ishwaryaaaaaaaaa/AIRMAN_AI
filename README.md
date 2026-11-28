# Skynet disruption recovery

A recovery service for training flights disrupted by a grounded aircraft. **The
AI proposes, code checks, a human approves.** All data is synthetic; the rules
are exercise rules only.

Level 1 is one planning agent. Level 2 adds a reviewer agent, dispatcher
approval and a safe apply. See [DECISIONS.md](DECISIONS.md),
[EVALUATION.md](EVALUATION.md) and [AI_USAGE.md](AI_USAGE.md).

## Key decisions

| Decision | Reason | Cost |
|---|---|---|
| Plain Python orchestrator, no agent framework | Every step and limit is visible and testable | Would need more structure for a larger flow |
| SQLite | No setup, real transactions | One writer at a time, one host |
| Rules in code, not in prompts | A prompt can be ignored | Rules must be kept up to date in code |
| AI gets read-only tools | It cannot change, approve or apply anything | Handing in an answer needs a separate submit step |
| Hashed, immutable proposals | Approval covers exactly one plan | Any change needs a new run |
| Recheck everything at apply | Data may change after approval | A stale plan is refused, even if still workable |
| Brute-force "is this the best?" check | Exact and simple at two flights; tells the dispatcher when a better plan exists | Grows exponentially, skipped above 20,000 combinations |
| Brute-force result hidden from the AI | The agents must do the planning themselves | The AI does not learn when it did poorly |
| Free, OpenAI-compatible model endpoint | No spend; provider can be swapped | Quota limits and timeouts |

The scoring order is: fewer deferred flights, then lower priority-weighted delay,
then fewer substitutions.

## Tests and results

```powershell
uv run pytest
```

122 tests, no network or key needed:

| File | Tests | Covers |
|---|---|---|
| `test_rules.py` | 31 | Operating rules and objective |
| `test_level2.py` | 34 | Planner, reviewer, approval, apply |
| `test_agent.py` | 16 | Level 1 loop, tools, budgets, retries |
| `test_api.py` | 13 | HTTP API and access control |
| `test_guardrails.py` | 13 | A scripted AI or wrong user tries to break a rule |
| `test_store.py` | 5 | Seeding, scope, revisions |
| `test_optimality.py` | 4 | Brute-force check |
| `test_scenarios_rules.py` | 3 | Rule outcomes for scenario variants |
| `test_inspector.py` | 3 | Inspector page recording |

| Other check | Result |
|---|---|
| Scripted scenarios C01-C16 plus two of our own (`uv run python -m skynet.evaluate`) | 28 of 28 variants |
| Guardrails switched off one at a time in a copy | 11 of 11 caught by a test |
| Required real-model cases (`gemini-3.6-flash`) | Passed, one attempt each |
| 14 varied situations (`gemini-3.5-flash-lite`, Level 2) | See below |

Scripted tests show that the code works, not how well a model plans.

| 14 situations, one run each | Prompts `planner-l2-v2` / `reviewer-v1` | `v3` / `v2` (current code) |
|---|---|---|
| Best plan or correctly blocked | 9 | 9 |
| Valid but not best | 4 | 2 |
| Did not finish | 1 | 3 |

The newer prompts gave no overall gain on that first run. The required
real-model cases and the Level 1 / Level 2 comparison were recorded with
`v2` / `v1`.

**Three runs per case with the current prompts (42 runs): 23 correct, 4 valid
but not best, 15 did not finish.** No run ended with a rule-breaking plan. Only
3 of the 14 cases were correct all three times. Per-case table in
[EVALUATION.md](EVALUATION.md).

## Known limitations

- The model can submit a valid plan that is not the best. The brute-force check
  warns the dispatcher but does not block or replace the plan, and it is skipped
  for larger problems (three affected flights in these tests).
- The reviewer model never sent a plan back in the three runs of the 14
  situations (24 reviews), including every weaker plan.
- Runs can end without a plan: 8 model calls, 90 seconds, provider errors.
- The model is not reliable: about 55% correct over 42 runs of the varied
  situations. Testing is still small and uses small free models.
- Delay is counted only for flights that fly, so the stated scoring can prefer
  dropping a high priority flight over flying it late.
- One disruption type (grounded aircraft) on a small roster. Several disruptions
  at once, or one after another, have not been tested.
- Demo tokens instead of real authentication, no limit on runs per user, no
  tamper-evident audit log.
- Demo video: not done.

## Run

```powershell
uv sync
```

```powershell
uv run python -m skynet.cli seed
```

## Scenarios and reports

```powershell
uv run python -m skynet.evaluate
```

Writes `evaluation/`. To list the 14 situations with their correct answers:

```powershell
uv run python -m skynet.cases
```

Add `--real` to run the configured model on them.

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
