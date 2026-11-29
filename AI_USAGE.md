# AI usage

## Summary

I built this with Claude Code. It wrote the source code, tests, scenario runner,
CI workflow and documents, and it ran the tests. I set the direction, asked for
things to be verified and questioned the results. I am responsible for every
claim in this repository.

## Tools and models

- Claude Code (desktop app), model Claude Sonnet 5.5. No other AI coding or
  writing tool was used.
- Models the service itself runs with: Gemini models on Google AI Studio and
  `openai/gpt-oss-120b` on Groq (see `EVALUATION.md`).

## What the assistant did

- Drafted the design and wrote the source code, tests, scenario runner and CI.
- Built the brute-force check, the inspector page, the varied situations, the
  guardrail tests and the prompt changes, after I asked for or agreed to them.
- Ran the tests and the evaluation runs.

## My decisions and why

- **Level 2 first, and a free model API.** I chose the order of work, and asked
  for explanations so I could understand what was built.
- **Brute force as an extra check beside the agent.** The agent may miss a better
  plan. The check warns the dispatcher and does not replace the agent's plan.
- **Test the guardrails.** I did not want to assume they held because a prompt
  said so, so I asked for tests that try to break them.
- **A page showing what the backend and the model do.** I wanted to see the
  system's behaviour, not guess it.
- **Test beyond the supplied case.** One scenario was not enough, so I asked for
  variations of it: 14 situations, the supplied one and 13 changed ones.
- **Repeat the runs.** One run proves little, so the situations were repeated:
  three runs each with the current prompts (42 runs), after one earlier run with
  the previous prompts.
- **Try to improve the prompts.** After the first results I agreed to a prompt
  change asking both roles to challenge dropped flights, and a re-run to see if
  it helped.

## What I checked and what I learned

- **"Could F2 stay on time and F1 move to 13:30 instead?"** I asked this to test
  the plan. The rule checker rejected it: F1 would be 150 minutes late and the
  limit is 90. The only valid plan that keeps F2 on time defers F1.
- **A valid plan is not always the best one.** Brute force flagged weaker plans
  that the reviewer model had accepted. It is skipped for larger problems.
- **One run is not enough to trust.** Over 42 runs: 23 correct, 4 valid but not
  best, 15 unfinished, none breaking a rule. The prompt change gave no overall
  gain on its first run, so I do not claim it as an improvement.

## Bugs the assistant found in its own work

- **Re-planning a deferred flight would crash.** The rule checker assumed every
  flight had an original start time. Fixed with a `NO_ORIGINAL_TIME` violation
  and a test.
- **Reviewer calls would likely fail on real providers.** The adapter sent an
  empty `tools` list. The field is now omitted, with a test.
- **Live model failures.** Real runs showed providers rejecting tool calls with a
  missing field, which no scripted test had shown. See `EVALUATION.md`.
- **Gemini tool calls.** Gemini rejected the second request because the adapter
  dropped its `thought_signature`. It is now returned, with a test.

## Sample prompts

1. "okay tell me i have got a like a whole plan of what is happening and all
   tell me where we can make ourself better than other ppl"
2. "okay right now we will work on building it , firstly planning what are the
   things we need to plan upoun brfore movin g forward like api and everything"

## Effort

My end-semester examinations were running during the 48-hour window, so I had to
balance this project with exam preparation. Within that window I gave it about 7
to 8 hours or slightly more.

Unfinished work is listed in `README.md` and `EVALUATION.md`.
