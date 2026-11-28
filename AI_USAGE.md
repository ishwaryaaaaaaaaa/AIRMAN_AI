# AI usage

## Tools and models

- Claude Code (desktop app), model Claude Sonnet 5.5.
- Add any other tool you used: **TODO (candidate)**
- Models the service itself was run with: Gemini models on Google AI Studio and
  `openai/gpt-oss-120b` on Groq (see `EVALUATION.md`).

## Assisted areas

Heavily assisted. The assistant drafted the design, wrote the source code,
tests, scenario runner, CI workflow and these documents, and ran the tests. It
also built the brute-force check, the inspector page, the varied situations and
the guardrail tests, after the candidate asked for them. The candidate chose the
order of work, asked for the design to be explained, and is responsible for
every claim.

Candidate's own changes and checks: **TODO (candidate)**

## Two representative prompts

1. "okay tell me i have got a like a whole plan of what is happening and all
   tell me where we can make ourself better than other ppl"
2. "okay right now we will work on building it , firstly planning what are the
   things we need to plan upoun brfore movin g forward like api and everything"

## Output that was checked and corrected

- **Re-planning a deferred flight would crash.** The first rule checker assumed
  every flight had an original start time. Editor type warnings showed it could
  be empty. A `NO_ORIGINAL_TIME` violation and a test were added.
- **Reviewer calls would likely fail on real providers.** The reviewer has no
  tools, and the adapter sent an empty `tools` list. The field is now omitted
  and a test covers it. Later live reviewer calls worked.
- **Live model failures.** Real runs showed provider-side rejection of tool
  calls with a missing field, which no scripted test had shown. See the table
  in `EVALUATION.md`.
- **Gemini tool calls.** Gemini rejected the second request because the adapter
  dropped its `thought_signature`. It is now returned, with a test.

All were found by the assistant while checking its own work. Independent
verification by the candidate: **TODO (candidate)** (for example, run the apply
flow by hand, then ground A2 and confirm the apply is refused).

## Effort

Actual hours: **TODO (candidate)**

Unfinished work is listed in `README.md` and `EVALUATION.md`.
