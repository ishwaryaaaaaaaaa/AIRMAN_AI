# Design decisions

All data is synthetic and the operating rules are exercise rules, not aviation
regulation.

## Workflow

```mermaid
flowchart TD
    D[Dispatcher: POST /v1/runs] --> P[Planner model + read-only tools]
    P --> V[Rule checker]
    V -->|Level 1| G1[Server ranks and rechecks] --> C[completed or blocked]
    V -->|Level 2: server builds and hashes proposal| R[Reviewer model]
    R -->|revise or reject, at most 2 times| P
    R -->|accept, and no violations| G2[Gate: fresh weather, all rules]
    G2 --> W[awaiting_approval]
    W --> A[Dispatcher approves hash + revision]
    A --> X[Apply: re-read, re-check, one transaction]
    X --> OK[applied]
    X --> S[stale: 409]
```

The planner and reviewer can say what they like; only code changes state.

## Orchestrator: plain Python, no agent framework

The flow is one loop with fixed limits. Writing it directly keeps every
transition, budget charge and handoff visible and testable, and leaves one
dependency fewer to explain. A framework would help if the graph grew many
branches or needed distributed workers; neither applies here.

## Roles and authority

| Part | Gets | Can do | Cannot do |
|---|---|---|---|
| Planner (model) | Tool results for its scope | Read, check plans, submit one | Approve, apply, change data |
| Reviewer (model) | One typed review input | Accept or send back | Use tools, override rules |
| Coordinator (code) | Run state | Route, bound, persist | Approve |
| Rule checker (code) | Roster, policy, weather | Accept or list violations | Be overridden |
| Dispatcher (person) | Run, proposal, report | Approve and apply one hash | Waive a rule |

## Tool contracts

| Tool | Input | Output |
|---|---|---|
| `read_snapshot` | none | scoped roster, policy, disruption, revisions |
| `read_weather` | none | evidence ID, version, observed time, interval, status |
| `validate_plan` | `PlanInput` | `valid`, violations, objective, revision |
| `read_run` | none | this run's state and steps |
| `submit_selection` (L1) | option IDs, summary | hands in the answer |
| `submit_proposal` (L2) | plan ID, summary | sends a plan to review |

The two submit tools change no data. They exist because the live model tried to
hand in JSON answers as tool calls, which the provider rejected.

Scope and run ID are injected by the server. Names and arguments are checked
before anything runs. The maintenance note reaches the model only as
`untrusted_note`. Schemas are in `skynet/models.py` and `skynet/tools.py`.

## Handoff and proposal contracts

- **Proposal** (`skynet/proposals.py`): ID, version, run, school, base,
  revisions, weather evidence, changes, evidence refs (`ID@version`),
  objective, summary. Built by the server from a plan it already holds, so the
  model cannot invent evidence or objective values.
- **Canonical hash:** SHA-256 of that object as JSON with sorted keys, no
  spaces, UTF-8; changes sorted by flight ID; times in +05:30.
- **Review:** echoes `run_id, proposal_id, proposal_hash, snapshot_revision,
  school_id, base_id`, then `decision`, `evidence_refs` and `issues`. A wrong
  echo, unknown ID, missing citation or extra field (such as `approved`) is
  rejected before routing.
- **Revision request:** envelope, reviewer issues and validator findings.

Each role has its own conversation. The reviewer never sees the planner's chat.

## Prompts

The exact text is the source of truth, with a version recorded on every model
call:

| Version | Where |
|---|---|
| `planner-l1-v2` | `SYSTEM_PROMPT` in `skynet/agent.py` |
| `planner-l2-v3` | `PLANNER_PROMPT` in `skynet/coordinator.py` |
| `reviewer-v2` | `REVIEWER_PROMPT` in `skynet/coordinator.py` |

`v3` and `v2` ask both roles to challenge deferrals. They gave no overall gain
on their first run but remain in the code. The required real-model cases and the
Level 1 / Level 2 comparison were recorded with the earlier `planner-l2-v2` and
`reviewer-v1`. Results before and after are in `EVALUATION.md`.

## Model choice

Any OpenAI-compatible endpoint with tool calling, set by three `SKYNET_*`
variables. The best result so far is `gemini-3.6-flash` (both required cases
passed, one attempt each). The varied situations used `gemini-3.5-flash-lite`
because of free quota; it was correct in 23 of 42 runs (`EVALUATION.md`). Earlier real runs used `openai/gpt-oss-120b` on Groq's free tier. It plans
and reviews usefully but often runs short of the 8-call budget under the free
token limit (see `EVALUATION.md`), so a paid or higher-limit model would be
needed for dependable use. The adapter waits for the provider's token allowance
when it is advertised, to avoid spending calls on 429 replies. Both roles
use the same model with different prompts. The adapter ignores
`OPENAI_API_KEY` so nothing is spent by accident.

## Rules, ranking and bounds

- The checker reads every limit from the policy record.
- Ranking is the tuple (deferred, priority-weighted delay, substitutions),
  computed by the server, never by the model.
- One shared budget per run: 8 model calls, 20 tool calls, 90 s, 2 revisions,
  2 retries per operation. Only 429, 503 and timeouts are retried, honouring
  `Retry-After`.
- Tests use the brute-force search below as an answer key. Agents
  never see it.

## Brute-force "is this the best?" check

After the agent has finished and its plan has passed the final recheck, the
server tries every combination (`skynet/optimality.py`) and records in the
result whether a better plan exists. The dispatcher report shows it.

- **Informs only.** No model or tool receives it; it does not replace, reorder
  or block the agent's plan, so the agent still does the planning.
- **Same rules.** It calls the same checker, so there is no second copy of the
  rules to drift apart. "Best" means best under that checker and objective.
- **Bounded.** Two affected flights are 1,849 combinations (about 0.2 s on the
  development laptop). It grows exponentially, so above 20,000 combinations the
  result says `checked: false` instead of guessing.
- **Not counted** against the agent's model or tool budgets.
- **At scale** a constraint solver such as OR-Tools CP-SAT would replace it,
  tested against the rule checker. Not built here: a full roster optimiser is
  outside the task.

Why brute force was chosen for this size:

| Option | Why not chosen |
|---|---|
| Greedy | Fast, but an early choice can block a later flight, so it cannot show a plan is best |
| Backtracking, branch and bound | Can also be exact, but more code to get right for no visible gain at 2 flights |
| CP-SAT or ILP | Can also be exact and scales better, but adds a dependency and a second copy of the rules |
| Local search | Cannot show that a plan is best |
| **Brute force (chosen)** | Exact, short, easy to explain, reuses the rule checker; only suits small cases |

## Persistence and concurrency

SQLite in WAL mode with `synchronous=FULL`.

- Writers (apply and the maintenance writer) use `BEGIN IMMEDIATE`, taking the
  database write lock before reading. This works across processes.
- Weather is fetched before the lock, so no external call holds it. Revisions
  are compared again inside the transaction.
- Roster rows, snapshot revision, idempotency outcome, run state and apply
  audit commit together.
- A table keyed by school, base and disruption allows one applied recovery.
- Idempotency keys are scoped to actor, school, base, operation and key. The
  key is bound to its payload on first use; a committed outcome is replayed
  before any revision check.
- On restart, queued and running runs are marked failed. Runs awaiting approval
  keep their proposal and approval. Nothing is resumed or applied automatically.

## Tradeoffs

| Choice | Gain | Cost |
|---|---|---|
| SQLite | No setup, real transactions | One writer at a time, one host |
| Fail interrupted runs instead of resuming | Simple and safe | Planning work is repeated |
| Planner submits a plan ID | Model cannot alter a checked plan | One extra model turn |
| Planner may submit an invalid plan | Reviewer sees and explains the flaw | Uses budget |
| `reject` from the reviewer also allows revision | A strict wording does not end the run | `reject` is not final |
| Only the approver can apply | Clear accountability | No hand-over to a colleague |
| Fixed 90 s deadline | Predictable | Slow or rate-limited models fail |

## Implemented, and still needed for production

Implemented: everything above, with the tests and scripted scenarios.

Not implemented:

- Real authentication. Tokens are the synthetic ones from the exercise kit.
- A job queue and several server processes (restart handling assumes one).
- Resuming a partly planned run.
- Tamper-evident audit storage, retention and metrics.
- Rate-limit-aware scheduling and cost tracking (cost is reported as unknown).
- A strict whole-request timeout; the HTTP timeout applies per network phase.
- Releasing a grounded aircraft, or a second recovery after one is applied.
- Per-school policies and schema migrations.
- A live weather source; the fixture observation expires for apply at 10:40.
