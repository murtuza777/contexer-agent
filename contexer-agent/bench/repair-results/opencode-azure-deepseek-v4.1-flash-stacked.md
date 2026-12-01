# Repair suite, bugs stacked: OpenCode on Azure DeepSeek V4.1 Flash, 2026-12-01 and 02

The question: does Contexer help a cheap open model, and which part of it? One seeded bug at a time
could not answer it: this model fixed 46 of 46 on its first turn
([that run](opencode-azure-deepseek-v4.1-flash.md)). Here up to 6 of an app's bugs are in the app at
once (`--stack 6`): 46 bugs become 16 cases over 7 apps, and a case counts as fixed only when the
whole contract passes.

Coding agent in every run: OpenCode on `azure/DeepSeek-V4.1-Flash-1017`. Every run is scored the same
way, by the app's contract replayed by code at the end.

## The goal alone against Contexer with rules, three repeats

```bash
contexer bench --suite repair --agent opencode --model azure/DeepSeek-V4.1-Flash-1017 --stack 6 --repeats 3 --arm goal
contexer bench --suite repair --agent opencode --model azure/DeepSeek-V4.1-Flash-1017 --stack 6 --repeats 3 --arm rules
```

| Arm | What the model gets | Cases | Fixed | First try | After a repair | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| `goal` | One turn, told the goal in a sentence. No checks, no Contexer | 48 | 42 (88%, 95% interval 75% to 94%) | 42 | 0 | 68.6 |
| `rules` | The approved checks in the instruction, up to 2 repair rounds decided by rules. No model for Contexer | 48 | 48 (100%, 95% interval 93% to 100%) | 47 | 1 | 48.5 |

`--compare` puts the difference at 12 points, 95% interval +3 to +25.

What `goal` missed, by case:

| Case | Missed |
| --- | --- |
| bookings, 4 bugs (`books-wrong-slot+cancel-wrong-slot+double-booking+name-not-required`) | 3 of 3 |
| members, 4 bugs (`blank-project-added+count-not-pluralised+no-auth-guard+sign-out-keeps-session`) | 2 of 3 |
| guestbook-next, 4 bugs (`latest-replaces-all+list-not-refreshed+message-not-required+name-dropped`) | 1 of 3 (ended `needs_human`) |

The one repair in `rules` was on that same bookings case: the first turn left a check failing, the
browser's evidence went back into the same session, and the second turn fixed it.

## All four arms, one run each

`--stack 6`, no repeats, 16 cases each:

| Arm | Fixed | First try | After a repair | Minutes | Tokens of Contexer's agents |
| --- | --- | --- | --- | --- | --- |
| `goal` | 13 | 13 | 0 | 26.3 | none |
| `alone` (one turn, shown the checks) | 15 | 15 | 0 | 13.0 | none |
| `rules` | 16 | 16 | 0 | 12.1 | none |
| `agents` (Planner, Triage, Diagnoser, review on DeepSeek too) | 16 | 16 | 0 | 29.8 | 585,237 in (434,176 cached), 33,383 out |

In the `goal` run two 4- and 5-bug cases failed their checks (shop, todo) and one single-bug case
(shop `search-case-sensitive`) ran into the 900 second limit. These are different cases from the
three in the repeats above: over the four `goal` runs, 9 of 64 were missed, in 6 different cases.
With the checks and repair rounds, 0 of 64.

## Repair-only, the loop from a failing start

`--repair-only --sample 10 --arm agents`, one bug at a time, Contexer's agents on DeepSeek. The first
turn is told only to read, so every bug is still there when the loop starts.

| Bugs | Fixed | After one repair | Minutes | Tokens of Contexer's agents |
| --- | --- | --- | --- | --- |
| 10 | 10 | 10 | 16.2 | 406,678 in (284,416 cached), 27,010 out |

## What this shows and does not show

- **Being shown the checks is what helped this model.** Told only the goal it left a case broken in
  about one run in seven. Shown what will be checked, it missed 2 of 80 on the first turn
  (`alone` and `rules` together), and the repair round fixed the one it was given.
- **The repair loop was needed once in 64 cases** when it was allowed to run, and worked that time.
  Repair-only shows it works when it is needed (10 of 10). How often a cheap model needs it on real
  work is not measured here.
- **Contexer's agents added nothing measurable on these cases, and cost time and tokens.** `rules`
  and `agents` both fixed 16 of 16; `agents` took 2.5 times as long. On this suite the rules are
  enough.
- **`alone` against `rules` is not settled**: 15 and 16 of 16, one run.
- The 95% intervals treat a repeat of a case as independent of the first. It is not: one bookings
  case gave 3 of the 6 misses. By case, `goal` missed 3 of 16 at least once and `rules` none.
- The checks are the scoring. An arm shown the checks is shown what it will be marked on; `goal` is
  marked on checks it never saw. That is the product's claim (agree the checks first, then hold the
  agent to them), but it is not the same as "the code is better".
- The apps are a few files each and the bugs are seeded. One coding model, one deployment, two days.
  OpenCode reports no tokens or cost for the coding agent, so the cost of a fix is not known.
- Not in these numbers: an earlier repair-only sample and one stack-3 run lost cases to an error of
  the harness, two runs sharing OpenCode's default port (`REL-12`, fixed). The repair-only sample was run again and is the one above; the stack-3 run
  was not, and is not reported.
