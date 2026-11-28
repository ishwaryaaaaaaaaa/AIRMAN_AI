# Dispatcher report: run-7b241e0a0f1a4248ab0f3f9ea5762937

Synthetic data and exercise rules only. Nothing has been changed yet.

## Proposed changes

| Flight | Now | Proposed |
|---|---|---|
| F1 | 11:00-12:00, A1, I1 | 12:15-13:15, A2, I1 |
| F2 | 12:15-13:15, A1, I1 | 13:30-14:30, A2, I1 |

Deferred flights: 0. Priority-weighted delay: 375. Substitutions: 2.
Proposal versions: 2. Search was not exhaustive (2 plans checked).

## Unresolved risks

- All recovered flights depend on aircraft A2. Losing it breaks the whole plan.
- All recovered flights depend on instructor I1. Losing it breaks the whole plan.
- Weather evidence expires for apply at 10:40.
- The grounded aircraft has no release; do not plan on its return.

## Model opinions (not verified facts)

- Planner: scripted
- Reviewer: scripted review

## To approve

- Proposal hash: `7dd6c05d6d44cf17e5da3fdde100f28a0838fb0c2e31259a4ef733112cd57813`
- Expected snapshot revision: 1
- Evidence: A2@1, D1@1, EXERCISE-OPS-1@1, F1@1, F2@1, I1@1, S1@1, S2@1, WX-1@1
- Approval lasts 10 minutes and only the approving dispatcher can apply it.
- Apply before 10:40 IST, or the weather evidence is too old.
- All rules run again at apply. Any roster or evidence change blocks it.
