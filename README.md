# ✈️ Skynet disruption recovery

**An aircraft is grounded. Two training flights need a new plan.**

> **The AI proposes. Code checks. A human approves.**

🎬 **Demo video:** [Google Drive folder](https://drive.google.com/drive/folders/1ig5q0XPQdWF_sd66Y1H-pgKDfnK8SLIy?usp=drive_link) (1-minute live demo and system walkthrough)

📄 [Design decisions](DECISIONS.md) · 📊 [Evaluation](EVALUATION.md) · 🤖 [AI usage](AI_USAGE.md)

All data is synthetic. The operating rules are exercise rules, not aviation
regulation.

| ✅ 122 tests | ✅ 28 / 28 scripted scenario variants | 🟡 23 / 42 real-model runs correct | 🛡️ 0 runs ended with a rule-breaking plan |
|:---:|:---:|:---:|:---:|

---

## 1. The problem

At 10:30, aircraft **A1** is grounded (disruption `D1`).

| Flight | Planned | Module | Priority | Needs |
|---|---|---|---|---|
| **F1** | 11:00–12:00 on A1 | NAV | 3 (higher) | a new plan |
| **F2** | 12:15–13:15 on A1 | BASIC | 2 | a new plan |

**Best recovery for this case:**

| Flight | New time | Aircraft | Instructor | Delay |
|---|---|---|---|---|
| F1 | 12:15–13:15 | A2 | I1 | 75 min |
| F2 | 13:30–14:30 | A2 | I1 | 75 min |

Score `(0, 375, 2)`: 0 flights dropped, 375 priority-weighted delay minutes
(75×3 + 75×2), 2 aircraft swaps. Lower is better, compared left to right.

---

## 2. How it works

```mermaid
flowchart TD
    D([🛬 Disruption: A1 grounded]) --> P[🧠 Planner AI<br/>read-only tools]
    P --> V{📏 Rule checker<br/>plain code}
    V --> R[🔍 Reviewer AI<br/>no tools]
    R -->|send back, max 2 times| P
    R -->|accept| G{🚧 Final gate<br/>fresh weather, all rules}
    G -->|passes| B[🧮 Brute-force check<br/>is there a better plan?]
    B --> H([👤 Dispatcher approves<br/>one exact plan])
    H --> A{🔒 Apply<br/>re-read and re-check}
    A -->|nothing changed| OK([✅ Applied])
    A -->|something changed| ST([⛔ Stale, refused])
    G -->|fails| X([⛔ Nothing to approve])
```

- **Level 1:** the planner and the rule checker. It recommends and changes nothing.
- **Level 2:** adds the reviewer, human approval and a safe apply.

### Who is allowed to do what

| Part | Type | Can | Cannot |
|---|---|---|---|
| Planner | AI | read data, check plans, submit one | approve, apply, change data |
| Reviewer | AI | accept or send back | use tools, override rules |
| Coordinator | code | route messages, enforce limits | approve |
| Rule checker | code | accept a plan or list violations | be overridden |
| Dispatcher | human | approve and apply | waive a rule |

### Hard limits per run

| Model calls | Tool calls | Time | Revisions | Retries per operation |
|:---:|:---:|:---:|:---:|:---:|
| 8 | 20 | 90 s | 2 | 2 |

---

## 3. Safety

| Risk | Protection |
|---|---|
| AI ignores a rule | Rules are code, not prompt text |
| AI tries to change the roster | It only gets read-only tools |
| Reviewer accepts a broken plan | The code gate overrides it |
| Plan is edited after approval | Approval is bound to the plan's SHA-256 hash |
| Data changes after approval | Apply rechecks everything and returns `409 stale` |
| Same request sent twice | Idempotency keys replay the first outcome |
| Two applies at once | One database transaction; only one can win |
| Hostile text in a maintenance note | Passed only as `untrusted_note` data |

---

## 4. Why brute force?

A plan can obey every rule and still not be the best. After the agent finishes,
plain code tries **every combination** (1,849 for the base case) and tells the
dispatcher if a better plan exists.

- It **warns only**. It never replaces the agent's plan.
- The AI never sees it, so the agent still does the planning.
- It grows exponentially, so it is skipped above 20,000 combinations.

| Option | Why not chosen |
|---|---|
| Greedy | An early choice can block a later flight, so it cannot show a plan is best |
| Backtracking, branch and bound | Exact, but more code for no visible gain at 2 flights |
| CP-SAT or ILP | Scales better, but adds a dependency and a second copy of the rules |
| Local search | Cannot show that a plan is best |
| **Brute force** ✅ | Exact, short, reuses the rule checker; small cases only |

---

## 5. Results

### Code (scripted AI, no key needed)

| Check | Result |
|---|---|
| Automated tests (`uv run pytest`) | **122 passed** |
| Scenarios C01–C16 plus two of our own | **28 of 28 variants** |
| Guardrails switched off one at a time in a copy | **11 of 11** caught by a test |
| Invalid apply attempts blocked | **9 of 9** |

Scripted tests show that the code works, **not** how well a model plans.

### Real models

| Check | Result |
|---|---|
| Normal success and seeded reviewer revision, `gemini-3.6-flash` | Passed, one attempt each |
| 14 situations × 3 runs, `gemini-3.5-flash-lite`, Level 2 | See chart |

```mermaid
pie showData title 42 real-model runs
    "Best plan or correctly blocked" : 23
    "Valid but not best" : 4
    "Did not finish" : 15
```

The 14 situations are the supplied case and 13 variations of it. Only 3 of the
14 were correct all three times.

### Level 1 versus Level 2 (4 variants, one run each)

| Measure | Level 1 | Level 2 |
|---|---|---|
| Correct best outcome | 4 / 4 | 3 / 4 |
| Model calls | 26 | 25 |
| Elapsed seconds | 105 | 136 |

Level 2 did **not** give better plans in this small sample. What it adds is
control: a second check, a named human approval and a safe apply.

---

## 6. Known limitations

- ⚠️ **The model is not reliable:** about 55% correct over the 42 runs.
- ⚠️ **The reviewer is weak at judging quality:** it accepted all 24 plans it
  reviewed in those runs, including the weaker ones.
- The brute-force check flagged 3 of the 4 weaker plans; the fourth was too large
  to check.
- Runs can end without a plan (8 model calls, 90 seconds, provider errors).
- Delay counts only for flights that fly, so the stated scoring can prefer
  dropping a higher priority flight over flying it late.
- One disruption type (grounded aircraft) on a small roster. Several disruptions
  at once, or one after another, have not been tested.
- Demo tokens instead of real authentication, no limit on runs per user, no
  tamper-evident audit log.
- Testing is small and uses small free models.

---

## 7. Quick start

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

```powershell
uv run python -m skynet.cli seed
```

```powershell
uv run pytest
```

```powershell
uv run python -m skynet.evaluate
```

The last command writes the reports to `evaluation/`.

### See it in a browser (optional)

```powershell
uv run python -m skynet.inspector
```

Open `http://127.0.0.1:8765`. It shows what goes into each agent and what comes
out, with approve and apply buttons. It offers scripted scenarios (no key
needed) and, if `.env` is set, the real model. It is a local learning tool, not
part of the service: temporary database, this computer only, no login.

### Use a real model

Copy `.env.example` to `.env` (ignored by git) and fill it in. Then:

```powershell
uv run python -m skynet.cli run --level 2
```

Without a key the command reports `NOT RUN`.

### Other commands

| Command | What it does |
|---|---|
| `uv run python -m skynet.cases` | Lists the 14 situations and their answers (`--real` runs the model) |
| `uv run python -m skynet.cli report RUN_ID` | Dispatcher report for a run awaiting approval |
| `uv run python -m skynet.cli serve` | Starts the API |

---

## 8. API

Interactive docs: `http://127.0.0.1:8000/docs`. Tokens are the synthetic ones in
`data/identities.json`.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/runs` | Start a Level 1 or 2 run |
| GET | `/v1/runs/{id}` | State, proposals, reviews, evidence |
| POST | `/v1/runs/{id}/approve` | Approve or reject one exact proposal |
| POST | `/v1/runs/{id}/apply` | Apply it to the local roster |
| GET | `/health` | Liveness |

<details>
<summary><b>Example requests</b></summary>

Start a run:

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs -H "Authorization: Bearer dispatcher-a-token" -H "Idempotency-Key: demo-1" -H "Content-Type: application/json" -d '{\"level\":2,\"disruption_id\":\"D1\"}'
```

Read it until the state is `awaiting_approval`. Copy `result.proposal_hash` and
`result.proposal_snapshot_revision` into these (replace `RUN_ID` and `HASH`):

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs/RUN_ID/approve -H "Authorization: Bearer dispatcher-a-token" -H "Content-Type: application/json" -d '{\"proposal_hash\":\"HASH\",\"expected_snapshot_revision\":1}'
```

```powershell
curl.exe -X POST http://127.0.0.1:8000/v1/runs/RUN_ID/apply -H "Authorization: Bearer dispatcher-a-token" -H "Idempotency-Key: apply-1" -H "Content-Type: application/json" -d '{\"proposal_hash\":\"HASH\",\"expected_snapshot_revision\":1}'
```

Add `"decision":"reject"` to the approve body to reject instead.

</details>

<details>
<summary><b>Level 1 behaviour</b></summary>

- **Clock:** the CLI and server start at the fixture time (1 Dec 2026 10:30 IST)
  and run at real speed. `--real-time` uses the system clock, which is what a
  production service would do.
- **Run states:** `completed` is added for a successful Level 1 run, which never
  awaits approval.
- **Budgets:** every model attempt and every requested tool call counts,
  including rejected ones. The server's final recheck is bound by the deadline
  but is not counted as an agent tool call.
- **Restart:** unfinished runs are marked `failed` / `INTERRUPTED_BY_RESTART`.
  This assumes one server process per database.
- **Timeouts:** the model HTTP timeout applies per network phase; a reply that
  arrives after the planning deadline is discarded.

</details>

<details>
<summary><b>Level 2 behaviour</b></summary>

- **Roles:** planner and reviewer have separate prompts and separate
  conversations. The coordinator is plain code.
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

</details>

---

## 9. Tech and layout

**Python 3.12 · FastAPI · Pydantic · SQLite · uv · pytest.** The orchestrator is
plain Python with no agent framework, so every step and limit is visible and
testable.

| File | Role |
|---|---|
| `skynet/agent.py` | Level 1 loop, prompt and final recheck |
| `skynet/coordinator.py` | Level 2 planner, reviewer and gate |
| `skynet/rules.py` | Operating rules and scoring |
| `skynet/tools.py` | The four read-only tools |
| `skynet/proposals.py` | Proposal and review contracts |
| `skynet/approval.py` | Approval and atomic apply |
| `skynet/optimality.py` | Brute-force check |
| `skynet/budget.py` | Shared limits and retries |
| `skynet/llm.py` | Scripted and OpenAI-compatible model adapters |
| `skynet/api.py`, `skynet/runs.py` | HTTP API and durable run state |
| `skynet/store.py` | Scoped reads, seeding, maintenance writer |
| `skynet/evaluate.py`, `skynet/report.py` | Scenario runner and reports |
| `skynet/cases.py` | The 14 situations |
| `data/` | Supplied fixtures, byte-identical to `data/manifest.json` |
