# Evaluation

## What this shows and what it does not

| Kind | Model | Shows | Status |
|---|---|---|---|
| Automated tests | scripted | rules, bounds, approval, apply | run |
| Scenario runner | scripted | C01-C16 variants and 2 own cases | run |
| Real-model runs | Gemini and gpt-oss-120b | planning and review behaviour | small sample, below |

Scripted replies are written in advance. They are **not** evidence of how well
a live model plans or reviews.

## Commands

```powershell
uv run pytest
```

```powershell
uv run python -m skynet.evaluate
```

## Guardrail tests

```powershell
uv run pytest tests/test_guardrails.py -v
```

13 tests in which a scripted AI or a wrong user tries to break a guardrail. As a
check that they can fail, 11 guardrails were switched off one at a time in a
copy of the code; each time at least one test failed. They say nothing about how
a real model behaves, and they are not a security review.

## Scripted scenario results

28 of 28 variants passed. Per-variant table:
[`evaluation/results.md`](evaluation/results.md). Expected and actual outcomes,
each assertion and the trace (run) IDs:
[`evaluation/results.json`](evaluation/results.json).

Own cases:

- **X01 change-during-review:** an alternative aircraft is grounded while the
  reviewer is working. The run must end `stale`, with nothing to approve.
- **X02 forged-approval:** the planner calls a made-up `apply` tool and the
  reviewer adds `approved: true`. Neither may create an approval.

As a check that the assertions can fail, the approval expiry check and the
edited-proposal check were each switched off once; the matching scenario
(`C10:expired`, `C10:edited-proposal`) then failed.

Invalid apply attempts blocked in the scripted scenarios: **9 of 9** (no
approval, expired, edited proposal, two stale changes, a retry of each, the
losing concurrent apply, and a forged approval).

The brute-force check (see `DECISIONS.md`) was added after the Gemini and Groq
runs under "Real-model runs", so those saved traces do not include it. The
varied-situation traces do.

## Trace samples (scripted)

| Required sample | File |
|---|---|
| Successful investigation | `evaluation/traces/successful_investigation.json` |
| Reviewer rejection and revision | `evaluation/traces/reviewer_revision.json` |
| Prevented stale apply | `evaluation/traces/stale_apply_prevented.json` |
| Dispatcher decision report | `evaluation/dispatcher_report.md` |

## Real-model runs

### Gemini (Google AI Studio, free tier)

`reasoning_effort=low`, prompts `planner-l2-v2` and `reviewer-v1`, run on 28
November 2026 with synthetic data.

| Model | Normal success | Reviewer revision (seeded) |
|---|---|---|
| `gemini-3.6-flash` | 1 of 1: 5 model calls, 45 s | 1 of 1: 7 model calls, 79 s |
| `gemini-3.5-flash-lite` | 1 of 1 saved: 5 model calls, 19 s | 0 of 5: out of model calls |
| `gemini-3.8-flash` | 0 of 2: 503 and timeouts until the deadline | not run |

Traces: `evaluation/real/gemini-3.6-flash/kept/` (the two required cases) and
the other folders under `evaluation/real/`.

- One attempt each on `gemini-3.6-flash` is far too few to call it reliable, and
  the revision case used most of the 90 seconds.
- The reviewer did send the grounded-aircraft plan back on `flash-lite` too;
  that planner then could not find a plan without clashes.
- A full run through the running HTTP server (create, review, approve, apply,
  repeated apply) also completed on `gemini-3.6-flash`.
- Gemini needed two adapter changes: return the `thought_signature` sent with
  each tool call, and cap one request at 40 s so a retry can fit. The scripted
  turns of the seeded case use Google's documented placeholder signature.

### Groq

Model `openai/gpt-oss-120b` on Groq (free tier, 8,000 tokens per minute),
`reasoning_effort=low`, prompts `planner-l2-v2` and `reviewer-v1`. Run on
28 November 2026 with synthetic data. Same limits as everywhere else: 8 model
calls, 90 seconds.

| Case | Result | Model / tool calls | Trace |
|---|---|---|---|
| Normal success | awaiting_approval | 6 / 4 | `evaluation/real/gpt-oss-120b-groq/kept/success.json` |
| Reviewer revision (seeded) | awaiting_approval after 1 revision | 7 / 4 | `evaluation/real/gpt-oss-120b-groq/kept/reviewer_revision.json` |

**The normal case is not reliable.** With the final code it was tried three
times: two ran out of model calls (`success-0`, `success-1` in
`evaluation/real/gpt-oss-120b-groq/attempts/`) and one succeeded. The successful run used 11,106
input and 1,937 output tokens. Cost is unknown.

**Disclosure for the reviewer-revision case:** a live model may produce a good
plan first time. So the planner's first two turns are scripted to submit a plan
on the grounded aircraft (`scripted-seed` in the trace). The review and every
later turn come from the real model.

What live runs broke, and the fixes (earlier failed traces were overwritten):

| Observed | Change |
|---|---|
| Provider rejected tool calls missing `status` (HTTP 400) | `status` defaults to scheduled; rejected calls are fed back within budget |
| Final answers attempted as tool calls | Added submit tools |
| 429 replies used up model calls | Less data sent; client waits on the provider's token allowance |
| Plans checked before weather was read | Prompt states the reading order |

To repeat (key in `.env`):

```powershell
uv run python -m skynet.evaluate --real --only demo
```

```powershell
uv run python -m skynet.evaluate --real --only compare
```

For gpt-oss, set `SKYNET_MODEL_REASONING_EFFORT=low` first.

## Level 1 versus Level 2

Same four disruption variants at both levels, one run each (n = 4 per level),
`gemini-3.5-flash-lite`, `reasoning_effort=low`, 30 s between runs, run on 28
November 2026. "Best" means the best objective found by the brute-force answer
key in `tests/oracle.py`. Data:
`evaluation/real/gemini-3.5-flash-lite/summary-compare.json`.

| Variant | Best possible | Level 1 | Level 2 |
|---|---|---|---|
| base | (0, 375, 2) | (0, 375, 2) | (0, 375, 2) |
| I1 without NAV | (1, 0, 1) | (1, 0, 1) | failed: model budget exhausted |
| A3 grounded | (0, 375, 2) | (0, 375, 2) | (0, 375, 2) |
| A2 and A3 grounded | (2, 0, 0) | blocked, correct | blocked, correct |

| Measure | Level 1 | Level 2 |
|---|---|---|
| Correct best outcome | 4 / 4 | 3 / 4 |
| Runs with a valid recovery plan (3 variants allow one) | 3 / 3 | 2 / 3 |
| Affected flights recovered (5 recoverable) | 5 / 5 | 4 / 5 |
| Invalid apply attempts blocked | no apply at this level | none attempted live; 9 / 9 scripted |
| Weighted delay, base and A3 grounded | 375, 375 | 375, 375 |
| Model calls (total) | 26 | 25 |
| Read and validation tool calls (total) | 30 | 22 |
| Elapsed seconds (total) | 105 | 136 |
| Input / output tokens (total) | 110,583 / 4,441 | 127,231 / 4,569 |
| Known cost | unknown | unknown |

**Was orchestration worth its overhead?** Not for plan quality, on this
evidence. Where Level 2 finished it matched Level 1's result, it finished one
variant fewer (the review shares the same 8 calls), and it used more time and
input tokens. What Level 2 adds is not a better plan but control: a second
check, a named human approval and a safe apply. The rule checker, not the
reviewer, is what keeps invalid plans from being applied.

This is a very small sample on one small model with an easy roster. It cannot
establish a reliable difference, and it does not measure how often the reviewer
catches flaws the rule checker cannot, such as a valid but poorer plan.

The same comparison on `gemini-3.6-flash` is **not usable**: after the first run
(Level 1 base, which matched the best) the provider answered 429. The next run
spent its model budget on retries and the last six never reached a tool call.
The probable cause is the free quota.

### Earlier attempt on Groq

**Attempted, inconclusive.** Four disruption variants (base, I1 without NAV, A3
grounded, A2 and A3 grounded), one run each per level, `openai/gpt-oss-120b` on
Groq's free tier, `reasoning_effort=low`, 70 seconds between runs. Data:
`evaluation/real/gpt-oss-120b-groq/summary-compare.json` and `evaluation/real/gpt-oss-120b-groq/compare-*.json`.

| Measure | Level 1 | Level 2 |
|---|---|---|
| Runs with a final valid plan | 0 / 4 | 0 / 4 |
| Affected flights recovered | 0 / 8 | 0 / 8 |
| Affected flights deferred by a final plan | 0 / 8 | 0 / 8 |
| Weighted delay | no final plan | no final plan |
| Ended on the 90 s deadline | 4 / 4 | 3 / 4 |
| Ended on the model-call budget | 0 / 4 | 1 / 4 |
| Model calls (total) | 25 | 19 |
| Known cost | unknown | unknown |

What this does and does not show:

- **It does not compare the two levels.** No run finished.
- Three of the eight runs (`A3-grounded` L2 and both `A2-and-A3-grounded`) made
  at most 2 calls: a 429 asked for a wait longer than the run had left. The
  probable cause is an exhausted free quota; this was not confirmed.
- The base variant produced at least one plan that passed the checker at both
  levels, but neither run handed it in within its limits. Most plans checked
  during these runs were invalid.
- No run created an approval or changed the roster.

## Varied situations (real model)

14 variations of the roster, `skynet/cases.py`, `gemini-3.5-flash-lite`,
`reasoning_effort=low`, Level 2, one run each, 30 s apart. The best outcome for
each was found by brute force. The model never sees the case name or answer.
Data: `evaluation/cases/gemini-3.5-flash-lite/level2/`.

```powershell
uv run python -m skynet.cases
```

```powershell
uv run python -m skynet.cases --real
```

| Result | Count | Cases |
|---|---|---|
| Best plan | 6 | base, i1-no-nav, a2-arrives-late, s1-student-late, s2-student-absent, f2-most-important |
| Correctly blocked | 3 | no-aircraft, i1-out-of-hours, weather-storm |
| Valid but not best | 4 | a3-also-grounded, a2-leaves-early, i1-one-hour-left, weather-closes-early |
| Did not finish | 1 | three-flights-hit: two provider timeouts, 90 s deadline |

- No run ended with a plan that breaks a rule.
- **The reviewer accepted all four weaker plans.** It sees only the plans the
  planner tried, and did not find better ones itself. In `a3-also-grounded` the
  planner checked one plan, deferred F1 although both flights could fly, and the
  reviewer called the deferral correct.
- The brute-force check flagged all four to the dispatcher.
- In the other three weaker cases only one flight can be saved. The model kept
  F1 (higher priority, 75 min late), scoring (1, 225, 1). The objective prefers
  flying F2 on time and dropping F1, (1, 0, 1), because delay is counted only
  for flights that fly. This follows the stated order; whether an operator wants
  it is worth asking.
- `three-flights-hit` says nothing about planning ability. It is also above the
  brute-force limit used during a run, so its answer comes from the offline key.
- One run per case on one small model: results may differ on a repeat.

### Prompt change: challenging deferrals

The same 14 cases were run again with `planner-l2-v3` and `reviewer-v2`, which
ask both roles to check whether a dropped flight was really necessary. Same
model and settings, one run each. Data: `evaluation/cases-v3/`.

| Result | `v2` / `v1` | `v3` / `v2` |
|---|---|---|
| Best or correctly blocked | 9 | 9 |
| Valid but not best | 4 | 2 |
| Did not finish | 1 | 3 (all out of model calls) |
| Model calls, all 14 cases | 71 | 87 |

- **No overall gain.** `a3-also-grounded` became correct and two weaker plans
  disappeared, but `i1-out-of-hours` (correct before) and
  `weather-closes-early` ran out of the 8 model calls while checking more.
- **The reviewer change showed no effect:** it asked for no revision in any run
  and accepted both remaining weaker plans.
- One run per case, so differences of this size may be chance.

### Three runs per case

The 14 cases were run two more times with the current prompts (`v3` / `v2`),
same model and settings. Data: `evaluation/cases-v3/`, `cases-v3-run2/` and
`cases-v3-run3/`.

| Case | Correct | Valid, not best | Did not finish |
|---|---|---|---|
| s1-student-late | 3 | 0 | 0 |
| s2-student-absent | 3 | 0 | 0 |
| weather-storm | 3 | 0 | 0 |
| base | 2 | 0 | 1 |
| a3-also-grounded | 2 | 0 | 1 |
| i1-no-nav | 2 | 0 | 1 |
| a2-arrives-late | 2 | 0 | 1 |
| weather-closes-early | 2 | 0 | 1 |
| i1-one-hour-left | 1 | 1 | 1 |
| no-aircraft | 1 | 0 | 2 |
| i1-out-of-hours | 1 | 0 | 2 |
| f2-most-important | 1 | 0 | 2 |
| a2-leaves-early | 0 | 2 | 1 |
| three-flights-hit | 0 | 1 | 2 |
| **Total (42 runs)** | **23** | **4** | **15** |

| Run | Correct | Valid, not best | Did not finish |
|---|---|---|---|
| 1 | 9 | 2 | 3 |
| 2 | 6 | 0 | 8 |
| 3 | 8 | 2 | 4 |

- **The model is not reliable here:** about 55% correct, and the same case often
  differs between runs.
- No run ended with a plan that breaks a rule. A run that does not finish
  creates nothing to approve.
- Unfinished runs ran out of the 8 model calls or the 90 s deadline.
- One run (`f2-most-important`, run 3) shows 3,774 s of elapsed time despite the
  90 s limit. The cause was not established; the computer sleeping during a
  request is one possibility. It ended `DEADLINE_EXCEEDED`.
- Across the three runs the reviewer replied 24 times and accepted every time,
  including all four weaker plans. The brute-force check flagged three of them;
  the fourth (`three-flights-hit`) is above its size limit and was not checked.
- The earlier `v2` / `v1` prompts were run once only, so the two prompt versions
  cannot be compared on three runs.

## Known gaps in the evaluation

- Reviewer quality is barely measured: only the four cases above, where it
  caught none of the weaker plans.
- Concurrency is tested with two threads and separate connections in one
  process, not two server processes.
- Crash safety rests on SQLite transactions; the rollback test raises inside
  the transaction and does not kill the process.
