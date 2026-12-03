# Field test: a feature on a real app with an open model, 2026-12-02

The question: does Contexer do what it claims on a real project when both the coding agent and
Contexer's own agents run on a cheap open model, or do the benchmark numbers flatter it?

- **Project.** HealthCare.Ai: Vite and React, a Cloudflare Worker (Hono, D1), sign-in, about 250
  unit tests. A fresh clone, set up the way a new user would.
- **Coding agent.** OpenCode 1.4.3 on Azure `DeepSeek-V4.1-Flash-1017`.
- **Contexer's agents.** The same model. Contexer at `main` of 2026-12-01 (after 0.8.0).
- **Goal.** One feature around the app's assistant: a section "Early signs to raise with your
  doctor", worked out by fixed rules from the values read from the patient's uploaded reports,
  with four exact sentences, a new endpoint, the same signs in the record the assistant answers
  from, and unit tests.
- **Data.** `[app] reset` put two seeded lab reports on the test account before every check.

## What happened

| | Run 1: the goal, `--yes --pr` | Run 2: a contract written by hand |
| --- | --- | --- |
| Checks | 2, drafted by the Intent agent | 5, written after auditing run 1 |
| Coding turns | 1 (11m 39s) | 1, stopped at the 15 minute limit |
| Contexer said | Succeeded, 2 of 2 proven | Succeeded, 5 of 5 proven |
| Wall time | 19m 17s | 30m 53s |
| Held-out result | The goal was met. 17 of 23 browser checks and 50 of 80 unit tests passed; every miss was a case the goal did not spell out | The three faults under check were fixed. `npm test` failed: 1 of 250 |

Run 1 in one line: **the build was right and the proof was hollow.** Run 2: **the checks held the
model to the contract, and the run still said more than it knew.**

## What the model built (run 1)

Met, checked by held-out tests the coding agent never saw: the four sentences character for
character, the report line and date, the note once, both empty states, the newest report winning
for a test of one name, the endpoint refusing a visitor (401) and another patient's id (403),
report text shown as text (no script runs), `npm run check` passing.

Wrong, and unsafe in a health record. None of it was in the goal's wording:

- Units are not read: HbA1c 43 mmol/mol is shown as "HbA1c of 43 % is in the range doctors use for
  diabetes", and LDL 4.5 mmol/L (high) gives nothing.
- A name is matched by a part of it: VLDL cholesterol and an LDL particle number become "LDL
  cholesterol ... is high".
- One test under two names ("HbA1c", "Hemoglobin A1c") is two tests, so an old value shows beside a
  new one.
- "<5.7" is read as 5.7 and "6,1" as 61.
- A failed load shows "Nothing in your reports stands out."

Security, by review and by request: no way to read another patient's signs, no injection into the
page or the database, the same consent as the rest of the record. The query has no limit, and
report values with no printed range now reach the assistant's prompt.

## What Contexer got wrong

Found by reading the runs' own records. Each is a ticket.

1. **The contract did not cover the goal** (`AGT-5`). The Intent agent listed 13 behaviours and
   drafted 2 checks: a heading and a note are visible, and a `data-testid` exists. It turned the
   goal's sentences into templates because it is never told what data the test account has, and
   `--yes` took its own weaker reading. Nothing in code compares the goal with the checks.
   `contexer contract draft` on the same goal, once on `gpt-5.4` and once on DeepSeek, gave 8 and 9
   checks that contradict each other (the diabetes sentence and the prediabetes one, the empty
   message and the note, all on one page). So this is not the cheap model's weakness alone.
2. **A run said "Succeeded" with a failing unit test** (`REL-15`). In run 2 the coding turn was
   stopped at its time limit, and the review's `npm run test` timed out at 180 s (it takes 157 s on
   this machine with nothing else running). Neither was said beyond one word.
3. **The coding agent read `.env` and a tool's dump was pushed** (`SEC-11`). It ran `cat .env`,
   signed in with the test account through a Playwright MCP from the user's own OpenCode config,
   and the hand-over committed three page dumps of the signed-in app to a public branch. Seeded
   data only, and removed since.
4. **The hand-over said "proved all 6 checks"** while 3 earlier checks were failing, and the pull
   request could not be opened because the base branch was only local, which was found after 19
   minutes (`REL-14`).
5. **The Planner used its 12 steps and handed in nothing**: 192,274 input tokens for no brief
   (`AGT-6`).
6. A check could not upload a file, and every check of a run started from the same data, so two
   states of one page could not both be checked (`DX-6`, `DX-7`, built the next day).
7. A model's review note never starts a repair, even when it is right (in run 2 the reviewer named
   two real faults, one of them a name the goal listed): `AGT-7`, built the next day, below. Not
   built yet: `contract draft` and `run` draft checks in two different ways.

## What worked

- Sign-in, the reset before every check and the replay of 9 to 14 checks ran with no false
  failure.
- The replay of earlier contracts caught a real regression by itself: with the second seed, the
  first build logged a React error (two list items with one key) and the old contract's
  `no_errors` failed before the change and passed after it.
- The checks written by hand were enough to make the model fix what they named, in one turn.
- The review on DeepSeek found real faults in both runs and ran the project's tests when they
  finished in time.
- Reading the run folder was enough to find every cause above.

## Where the time went

| Phase | Run 1 | Run 2 |
| --- | --- | --- |
| Start the app, draft or plan | 168 s | 63 s |
| Replay earlier checks before the turn | 85 s (7 checks) | 114 s (9 checks) |
| Coding turn | 699 s | 907 s (the limit) |
| Prove the checks | 107 s (9 checks) | 343 s (14 checks) |
| Review | 97 s | 424 s |

Run 2 was measured while other work used the machine. A check costs 12 to 25 s here, 4 s of it the
reset command. Contexer's agents read 394,000 tokens in run 1 and 249,000 in run 2, about 80% and
70% of it from the provider's cache; the Planner's share in run 1 bought nothing. OpenCode reports
no tokens for the coding agent.

## The same goal again, after the fixes

`AGT-5`, `AGT-6`, `SEC-11`, `REL-14` and `REL-15` were built the same day, and the goal of run 1
was run again from the same starting branch, same model, `--yes --pr`.

| | Run 1 | Run 3, after the fixes |
| --- | --- | --- |
| Checks drafted | 2, none with a sentence of the goal's rules | 6, with the three sentences the seed gives, the report line, and the older 6.8 % value absent |
| Said to be unchecked | nothing | 3 sentences, each with the reason (one starting state; a line the browser never shows) |
| Planner | 12 steps, no brief | handed in on its last step |
| Coding turn | 11m 39s | 5m 14s |
| The project's tests in the review | passed | passed, 60 s, kept in `run.json` |
| The coding agent read `.env` | yes | no |
| Commit message | "proved all 6 checks" | "proved 10 of 13 checks ...; 3 earlier checks were already failing" |
| Pull request | not opened (422) | opened as a draft: the review had a high note |
| Wall time | 19m 17s | 12m 08s |
| Held-out browser checks | 17 of 23 | 19 of 23 |

One run each, so the times and the held-out counts are not a comparison of quality: a second
build by the same model differs by itself. What the fixes changed is what Contexer says and checks.
The four held-out misses of run 3 are the same kind as before (units, VLDL read as LDL, "<5.7"):
the goal does not state them, so no check does. One drafted check has a description that says the
opposite of what it expects (it describes the diabetes sentence as shown and expects it absent);
the expectation is the right one.

## The two gaps in what a check can do, built the next day

`DX-7` (a check names the data it starts from) and `DX-6` (a check can upload a file) were built on
2026-12-03 and tried on this app with a contract written by hand: the Assistant page with the
seeded reports, the same page with none ("Nothing in your reports stands out."), and a report
uploaded through the Reports page and found in the list. 3 of 3 proven, 32 s.

Two faults showed on the way, both fixed the same day. A click on the button named "Upload"
pressed "Cancel upload", because a name is matched as a part and the first match is taken
(`REL-16`). And on a dev server that had not compiled yet, sign-in was judged failed a moment
before the browser reached the app (`REL-17`); the second replay passed.

## A note that a test proves, built and tried the next day

`AGT-7` lets a review note ask for a repair when a unit test written for it fails. It was tried on
this app on 2026-12-03, same models, and what the app showed changed the design twice.

| What was tried | What happened |
| --- | --- |
| The Reviewer is told in its prompt that a note with a test gets fixed | Two reviews of run 3's change, 12 steps each: 5 notes and 3 notes, no test. With 20 steps: one test |
| A call of its own (the Prover) is given run 2's review notes | 3 steps, 17,256 tokens, two tests. One failed on an assertion, one passed |
| A whole run of run 2's contract, from the same start | The review left 2 notes with 2 tests. One did not finish in 120 s. One failed and started a repair turn |
| That repair | The test was wrong. The turn broke a check and was undone; attempt 1 stood. 47m 20s, about 22 of them on the wrong test |
| A third call (the Referee) reads that test against the goal, without the note | Set aside, 3 times of 3, about 2,300 tokens a call |

The wrong test expected no sign for an eGFR of 52 in mL/min/1.73m2, the unit eGFR is printed in,
and quoted the goal's sentence about the units of HbA1c and LDL. The sentence is in the goal and
the test did fail, so code had nothing against it. The check that the page shows the eGFR sign is
what undid the repair. Without that check the run would have ended with a regression and a test
that pins it. So a failing test is now read once more, by a call that sees the goal and the test
and not the argument for it, and that can only say no.

The second test of that run, run by hand afterwards, passed: its note was wrong too, and a passing
test would have said so. It took 167 s on a laptop with 0.5 GB of memory free, where the same kind
of file takes 15 s when idle. The limit for one test file is 300 s now.

Not seen yet on a real app: a right test going through a repair and being kept. That path is
proven by scripted tests only.

## What this says about the benchmark

The published repair numbers (DeepSeek, stacked bugs: 42 of 48 told only the goal, 48 of 48 with
the checks) are real, and they measure one thing: a model given **good checks**. In the benchmark a
person wrote the checks. In this field test Contexer drafted them, and they were hollow. The
benchmark does not measure drafting on a real app, the project's own tests, or the hand-over, and
those are where this run failed. The claim that holds today: with checks a person has read, the
loop holds a cheap model to them. The claim that does not hold yet: `--yes` on a real app gives a
proof worth the word.
