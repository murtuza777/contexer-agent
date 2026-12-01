# Repair suite: OpenCode on Azure DeepSeek V4.1 Flash, 2026-12-01

`contexer bench --suite repair --agent opencode --model azure/DeepSeek-V4.1-Flash-1017`, all 7 apps, 46 bugs, 33 minutes.

Coding agent: opencode (azure/DeepSeek-V4.1-Flash-1017). Contexer's own agents: model 'gpt-5.4'. Up to 2 repair round(s) per bug.
The default run of the suite: no Planner brief, the review on. Not `--repair-only`: the first turn may fix the bug.

| Bugs | Fixed | First try | After a repair | Attempts | Minutes | Agent cost |
| --- | --- | --- | --- | --- | --- | --- |
| 46 | 46 | 46 | 0 | 46 | 33.2 | not reported |

Rates: seeded bugs fixed 46/46, 100% (95% interval 92% to 100%).

Contexer's own agents read 223,473 input tokens in total (4,858 per bug), 161,536 of them from the
provider's cache (72%), and wrote 3,523. The coding agent's tokens and cost are not reported: the
OpenCode adapter does not report them, and the deployment has no price in its record.

Not fixed: none.

## What this does and does not show

- **A cheap coding model driven by Contexer fixed every seeded bug**, as `gpt-5.4` did on 2026-11-18
  ([that run](opencode-azure-gpt-5.4.md)), in a similar time.
- **It does not show that Contexer helped.** Every bug was fixed on the first coding turn, so no
  repair turn, no Triage decision and no Diagnoser was ever needed. The model would very likely
  have scored the same alone. These bugs are small, and a model this capable fixes them in one turn.
- **So the comparison of arms (`--arm alone`, `rules`, `agents`, `ladder`) was not run on this
  model.** All four would score 46 of 46 and tell nothing apart. It needs a model weak enough to
  miss some on the first turn, or harder tasks than this suite has. `EVAL-2` stays open for that.
- One run, no repeats.

Later, with several bugs in an app at once, the arms were run on this model:
[the stacked results](opencode-azure-deepseek-v4.1-flash-stacked.md).
