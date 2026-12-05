# Contexer: the whole thing in one read

This guide is for someone who has never seen Contexer. It says what it is,
who it is for, how to use it, how it works inside, how it is built and
tested, and where it is weak. Read parts 1 to 4 to use it. Read parts 5 to 9
to understand or change it. Part 10 is a checklist for a friend who is
trying it for you.

Written for version 0.9.1 (2026-12-05). Every
claim about what was measured links to where the number comes from. Where
something has not been tried, it says so.

## Contents

1. [What Contexer is](#1-what-contexer-is)
2. [Who it is for, and when to use which part](#2-who-it-is-for-and-when-to-use-which-part)
3. [Use it: from install to a proven change](#3-use-it-from-install-to-a-proven-change)
4. [Use it inside your coding agent (MCP and the stop hook)](#4-use-it-inside-your-coding-agent-mcp-and-the-stop-hook)
5. [How it works](#5-how-it-works)
6. [System design](#6-system-design)
7. [The access prober](#7-the-access-prober)
8. [Models: large, small, and Azure](#8-models-large-small-and-azure)
9. [Developing Contexer](#9-developing-contexer)
10. [What to try, and what to report](#10-what-to-try-and-what-to-report)
11. [Known gaps](#11-known-gaps)
12. [Words used here](#12-words-used-here)

---

## 1. What Contexer is

A coding agent (Claude Code, Codex, OpenCode, Cursor) writes code and then
says "done". Often it is not done: the button is there and does nothing, a
count is wrong, an old feature broke. The agent cannot be trusted to judge
its own work, and reading every diff yourself does not scale.

**Contexer is the part that checks.** It does not write application code.
It does four things:

1. **Turns what you want into checks.** "Users can add a task and the count
   goes up" becomes steps a browser can run and things that must then be
   true. You read and approve them.
2. **Runs the checks in a real browser** (Chromium, through Playwright)
   against your running app.
3. **Tells the coding agent exactly what failed**: the step, what was
   expected, what the browser saw, the errors on the page. This is the
   repair prompt.
4. **Keeps going until the checks pass or a limit is reached**, undoing an
   attempt that made things worse, and leaves evidence (a report, a pull
   request) a person can read.

One rule holds everywhere, and the rest of the design follows from it:

> **A check counts only when code replayed it.** No model's opinion, and no
> agent's "it works", ever counts as a pass.

Contexer has agents of its own (they read your goal, explore the app, look
for causes, review the diff). They suggest. Code decides.

### What it is not

- Not a coding agent. It never edits your application code.
- Not a unit-test framework. It tests the running app the way a user would.
- Not for mobile or desktop apps: web apps, in Chromium, only.
- Not a visual-design checker.

---

## 2. Who it is for, and when to use which part

| You are | You want | Use |
| --- | --- | --- |
| Someone who just had an agent build a feature | To know if it really works, without clicking through it | `contexer test "what it should do"` |
| Working inside Claude Code, Codex or OpenCode | The agent to check itself before it says "done" | `contexer init --agent NAME` (MCP server and stop hook) |
| Handing a whole task to an agent | It built, proven, with a pull request at the end | `contexer run "GOAL" --pr` |
| A team with a repository | Nothing merged that breaks an approved behaviour | `contexer init --ci` (the merge gate) |
| Taking work from GitHub issues | Label an issue, approve the checks, get a pull request | `contexer init --issues` |

The three ways of using it, from least to most automatic:

```text
1. You drive.        contexer test  -> fix prompt -> you paste it into your agent -> contexer test --again
2. The agent asks.   your agent calls Contexer over MCP; a stop hook refuses "done" while a check fails
3. Contexer drives.  contexer run: it calls the agent, proves, repairs, undoes, opens the pull request
```

---

## 3. Use it: from install to a proven change

### 3.1 Install

You need Python 3.11 or newer and git. Node.js only if your app needs it.

```bash
uv tool install contexer-agent      # or: pipx install contexer-agent
contexer --version
```

The package is `contexer-agent`; the command is `contexer`. (`pip install
contexer` is somebody else's project.) Windows install problems are covered
in [try-it.md](try-it.md).

### 3.2 See it catch a bug, with no key

```bash
contexer demo
```

This makes a folder `contexer-demo/` with a small todo app that has a bug
left in, and runs its 7 approved checks. You should see
`FAIL: 6 verified, 1 refuted` with `expected "1 left"`, `actual "2 left"`.
No model was used. The first run offers to download Chromium (about 150 MB).

### 3.3 Give it a model

```bash
contexer setup     # choose a provider, paste your key, pick a model; it is tested live
contexer doctor    # everything Contexer needs, with the fix for anything missing
```

Sixteen providers are supported (`contexer models --providers`), among them
Anthropic, OpenAI, Azure and OpenRouter (which has free models). Keys can
also come from the environment or the project's `.env`.

**Two models, or one.** Contexer calls a model for its own work (drafting
the checks, the Tester, the Reviewer), and the coding agent has a model of
its own. Setup asks for the first and then for the agent. To have one model
do both:

- **No API key, Claude Code signed in:** `contexer setup --provider
  claude-code`. Every call Contexer makes is one `claude -p` with its tools
  off, in an empty folder, on the login `claude` already has. Contexer
  reads no credential. Each call starts a process, so a step takes a few
  seconds longer than over an API, the calls count against the same plan
  as your coding, and a dollar limit needs prices in `[agents]`.
- **One API key:** choose OpenCode as the coding agent. Setup gives it the
  same provider and model it proved for Contexer. A run does the same when
  no coding model is saved or named: OpenCode builds on Contexer's own
  provider and model (`azure/<deployment>`, `openrouter/...`). The run's
  header and `contexer doctor` show the model and where it came from. When
  OpenCode has no such provider (a local Ollama, your own gateway) and you
  named no model, the run is refused before anything is drafted, with what
  to set. OpenCode's own free models are used only when you name one: they
  answer nothing when a program calls them.

Inside a coding agent (section 4) Contexer's MCP tools call no model at
all: they replay checks and report. They cannot borrow the agent's model
for drafting, because Claude Code does not offer that part of MCP
(sampling).

### 3.4 Test an app: `contexer test`

```bash
cd contexer-demo
contexer test "Users can add tasks and complete them, and the remaining count stays correct"
```

What happens:

1. **Intent.** It writes down what it understood. If your sentence can be
   read two ways it asks; `--yes` takes the likeliest reading and tells you.
2. **Explore.** A tester agent uses the app in Chromium.
3. **Replay.** Each thing the tester found is run again by code, in a fresh
   browser. Only what replays is reported.
4. **Challenge.** A second agent sets aside "bugs" that were the tester's
   own mistake. It can only remove findings, never add.
5. **Diagnose.** For confirmed bugs it reads your code and writes a **fix
   prompt** that names the likely cause.

You get: confirmed bugs with steps, what works, questions your sentence did
not settle, and the fix prompt. Paste the prompt into your coding agent,
then:

```bash
contexer test --again     # replays the saved checks, no model
```

| Exit code | Meaning |
| --- | --- |
| 0 | No confirmed bugs, and at least something was checked |
| 1 | Confirmed bugs |
| 2 | Could not test (nothing was checked, a model failed, a budget ran out) |
| 3 | Error (the app did not start, sign-in failed) |

Useful options: `--correct "deleting should ask first"` (fix its
understanding), `--save` (keep the checks as a draft contract), `--steps N`
and `--max-tokens N` (limit the spend).

### 3.5 Have an agent build something: `contexer run`

```bash
contexer run "Deleting a task asks for confirmation first" --pr
```

1. It drafts the checks and shows them. **You approve.** This is the moment
   that matters: the checks are the definition of done. A check has to
   observe in the app what its description says: one that only loads a
   page under "the credentials are rotated" is taken out and listed under
   "Not checked: nothing in the app shows this". When no check is left
   that tests the goal (it is about git history, a rotated key, CI
   configuration, a deployment), the run stops here and nothing is built.
2. A plan is written for the coding agent, from your code.
3. The coding agent builds (`--agent claude-code`, `codex` or `opencode`).
4. Contexer starts the app and proves every check, plus the checks of
   every contract approved before (so old features are guarded).
5. If something fails, the agent gets the repair prompt and tries again
   (2 repair rounds by default). An attempt that scores worse than an
   earlier one is undone.
6. When all pass, the diff is reviewed once (advice, shown to you).
7. With `--pr`: a branch, a commit and a pull request with the evidence.

You can stop it with Ctrl+C (your files are put back) and continue with
`contexer run --resume RUN`. `contexer restore` puts back any snapshot.

Limits you set: `--rounds`, `--max-usd` (one budget for everything),
`--budget` (the coding agent), and per-agent models and step caps in
`contexer.toml`.

### 3.6 Your own app

```bash
cd your-app
contexer init        # detects how the app starts, prepares .contexer/
contexer doctor
```

Contexer starts the app itself: static files, Vite, Next.js and others from
`package.json`, or the command you give. Settings live in `contexer.toml`:

```toml
[app]
start = "npm run dev -- --port {port}"   # default: detected
port = 5173                              # default: a free port
host = "localhost"                       # default: 127.0.0.1
reset = "npm run db:reset"               # run before every check

[auth]                                   # how to sign in with a test account
url = "/login"
steps = [
  { action = "fill", target = { label = "Email" }, value = "${CONTEXER_TEST_EMAIL}" },
  { action = "fill", target = { label = "Password" }, value = "${CONTEXER_TEST_PASSWORD}" },
  { action = "click", target = { role = "button", name = "Sign in" } },
]
expect = [{ kind = "url", contains = "/dashboard" }]
```

A section or a key Contexer does not know is an error, not a line that is
passed over: `contexer doctor` and every command that reads the file name it
and the nearest name there is (`[app] rest is not a setting; did you mean
reset?`). A misspelt `reset` would otherwise never run, and a misspelt `[auth]`
would run every check signed out.

Save the file as UTF-8; a byte-order mark at its start is fine. Windows
PowerShell 5.1's `>` writes UTF-16, which is refused with a sentence that says
so: write the file from an editor, or with `Set-Content -Encoding utf8`.

Five things real projects ran into (all found by running Contexer on a real
app, [HealthCare.Ai](https://github.com/murtuza777/HealthCare.Ai)):

- **The app accepts sign-in from one address only.** Set `[app] host` and
  `port` to the address the app expects.
- **Checks share the app's data.** One check adds an item, the next one
  counts items and is off by one. `[app] reset` puts the data back before
  each check. When the command names a file in the project (a seed file),
  the agent that drafts the checks is shown it, so a check can expect the
  exact text the seeded data gives.
- **One page, two states.** A list when the account has records, a sentence
  when it has none: one reset cannot show both. Name the other data under
  `[app.data]` (`no-reports = "npm run db:empty"`), and a check that says
  `"data": "no-reports"` starts from that command instead of the reset.
- **Commit `contexer.toml`** next to the contracts, or a teammate replays
  signed-in checks signed out. Passwords stay in `.env` or CI secrets.
- **Use a test account that is past any first-run screen** (consent,
  onboarding), or every check ends on that screen.

More in [usage.md](usage.md).

### 3.7 Guard the repository

```bash
contexer init --ci       # a workflow that replays every approved contract on each pull request
contexer init --issues   # label an issue -> checks posted for approval -> a proven pull request
```

The gate uses no model: `contexer replay` just runs the approved checks.

### 3.8 What ends up in your project

```text
your-app/
  contexer.toml               settings (commit it)
  .contexer/
    contracts/<id>.json       approved checks (commit these)
    intent/                   what was understood about a feature
    runs/<run-id>/            report.html, result.json, screenshots, logs (not committed)
    shadow.git/               private snapshots used by `run` (not committed)
```

---

## 4. Use it inside your coding agent (MCP and the stop hook)

This is the "sits on top of the agent you already use" mode. **It is built
already**; nothing needs to be made.

```bash
contexer init --agent claude-code     # or: codex, opencode
```

| | Claude Code | Codex | OpenCode |
| --- | --- | --- | --- |
| MCP server registered in | `.mcp.json` | `.codex/config.toml` | `opencode.json` |
| Stop hook | yes | yes, once you trust it | a plugin, `.opencode/plugins/contexer.js` (see below) |
| Instructions written to | `.claude/skills/contexer/SKILL.md` | `AGENTS.md` | `AGENTS.md` |

For OpenCode, an `opencode.json` you already have is merged into (what is
there is kept). An `opencode.jsonc`, or an `opencode.json` with comments,
is never rewritten: `init` prints the block to add by hand.

### The MCP server (`contexer mcp`)

MCP (Model Context Protocol) is the standard way a coding agent calls an
outside tool. The agent starts `contexer mcp` and gets five tools:

| Tool | What the agent gets back |
| --- | --- |
| `contexer_checks` | The approved contract: each check's steps and what it expects |
| `contexer_verify` | The checks replayed in a real browser: passed, or what was expected and what the browser saw |
| `contexer_brief` | The instruction a Contexer run would give for the contract |
| `contexer_status` | How the last run in this project ended |
| `contexer_probe` | Advice, not a check: which API reads of the signed-in pages also answer a signed-out visitor |

**Does the agent get repair prompts this way? Yes.** What `contexer_verify`
returns for a failing check is the same material a repair prompt is made
of: the failed step, expected against actual, page errors, and what the
page offered when a control was not found. The agent reads it and fixes.

No tool approves a contract, edits one or changes a setting. Approval is
yours, in a terminal: `contexer contract approve ID`.

### The stop hook

An agent that may call a tool may also forget to. A hook is code the
agent's own program runs, so it does not depend on the agent remembering.
When the agent says "done", the hook replays the approved contracts:

- a check fails: **the stop is refused** and the agent is handed what
  failed; it keeps working;
- still failing after three tries in a row: the stop goes through, and you
  are told the work is not proven;
- nothing changed since the checks last passed: nothing is replayed.

**OpenCode** has no hook that can refuse a stop, so Contexer installs a
small plugin instead (`.opencode/plugins/contexer.js`, which OpenCode loads
when it starts). When a session goes idle, the plugin runs
`contexer hook stop --agent opencode`, the same decision as above:

- a check fails: what the browser saw is sent into the same session as its
  next prompt, so the agent repairs it in the chat you are in;
- still failing after three tries in a row: you are shown that the work is
  not proven, and the model is not started;
- the checks pass, nothing changed, or there is no approved check: nothing
  is sent.

The plugin ignores a sub-agent's session and a turn you stopped yourself,
runs one check per session at a time, and stops a check that has not finished after 11 minutes. If
`contexer` is not on the PATH OpenCode runs with, it says so once and
checks nothing. To remove it, delete the file.

### Which mode gives the agent what

| | `contexer test` | MCP + hook | `contexer run` |
| --- | --- | --- | --- |
| Who starts the coding agent | you | you | Contexer |
| Repair information reaches the agent | you paste the fix prompt | the tool result, or the refused stop | Contexer sends the repair prompt |
| A cause is looked for in the code | yes (Diagnoser) | no | yes (Triage and Diagnoser) |
| A bad attempt is undone | no | no | yes |
| Pull request with evidence | no | no | yes (`--pr`) |

For Claude Code and Codex there is no separate plugin: `contexer init
--agent` writes the MCP registration, the hook and a skill file, which is
what a plugin for Claude Code would bundle. For OpenCode the plugin is the
hook, and it only carries Contexer's decision; it decides nothing itself.

---

## 5. How it works

### 5.1 The pieces of a check

A check is data, not code. It has **steps** and **expectations**:

```json
{
  "steps": [
    { "action": "goto", "value": "/" },
    { "action": "fill", "target": { "label": "New task" }, "value": "Buy milk" },
    { "action": "click", "target": { "role": "button", "name": "Add" } }
  ],
  "expect": [
    { "kind": "text", "target": { "test_id": "remaining-count" }, "equals": "1 left" },
    { "kind": "no_errors" }
  ]
}
```

The language is closed: a fixed list of actions (`goto`, `fill`, `click`,
`check`, `select`, `press`, `request`, `upload` and a few more) and expectation kinds
(`visible`, `text`, `url`, `count`, `status`, `body`, `no_errors` and a few
more). A model can write a check but cannot make it run arbitrary code.
Targets are named the way a user sees them (role and name, label, text,
test id), not by CSS paths that break.

A **contract** is a goal plus its checks, stored as
`.contexer/contracts/<id>.json`. Approving it stores a sha256 of its
content. If anything edits the file afterwards, it is no longer approved.

### 5.2 Verdicts

Each check ends as one of:

| Verdict | Meaning |
| --- | --- |
| verified | Every expectation held |
| refuted | The steps ran and an expectation did not hold |
| unverified | It could not be checked (a control was not found, the reset failed) |

"Unverified" is deliberately not "failed": a button the check could not
find may mean the feature is missing or that the check named it wrongly.
The gate still blocks on it (exit 2). Nothing undecided passes quietly.

A check that fails once and passes on an immediate second replay is marked
**flaky**: it counts as passed, and a pull request made from that run is
opened as a draft.

### 5.3 The run loop

```mermaid
stateDiagram-v2
    [*] --> Baseline: snapshot the project
    Baseline --> Implement: brief for the coding agent
    Implement --> Prove: snapshot, tamper check
    Prove --> Review: every check proven
    Prove --> Repair: something failed, rounds left
    Prove --> Ended: no rounds, budget or time left
    Repair --> Prove
    Review --> Succeeded
    Ended --> [*]: best attempt (or the start) is restored
    Succeeded --> [*]: pull request, if asked
```

What makes this more than "run tests in a loop":

- **Baseline.** Before the agent touches anything, the earlier contracts
  are replayed. A check that passed then and fails later is a
  **regression**, named first in the repair prompt. A check that was
  already failing is **stale**: reported, but not blamed on this change.
- **Snapshots.** Every attempt is saved in a private git repository
  (`.contexer/shadow.git`) that never touches your own git history.
- **Keep the best.** Each attempt is scored (+1 per check of this contract
  proven, -2 per earlier check broken). A worse attempt is undone.
- **Tamper guard.** If the agent edits the contract to make it pass, the
  file is put back and the run ends as `tampered`.
- **Repeated failure.** If the same failure survives a repair, the next
  repair starts a fresh agent session focused on it.
- **The project is never left worse than it was found.**

### 5.4 Contexer's own agents

Seven small agents, each with one job, tools limited to that job, and a
step cap. They run on the model you chose.

| Agent | Job | Can it decide pass or fail? |
| --- | --- | --- |
| Intent | Read the goal, ask when it is ambiguous, draft checks | No |
| Planner | Read the code and write the first brief for the coding agent | No |
| Tester | Use the app in a browser and report findings | No: each finding is replayed by code |
| Challenger | Set aside findings that were the tester's mistake | It can only remove |
| Triage | After a failure, decide what kind it is (app bug, bad check, environment) | No |
| Diagnoser | Read the code for the likely cause; write the repair brief | No |
| Reviewer | Read the diff of a passing run (scope, dependencies, removed safeguards) | No: advice; a high-severity note makes the pull request a draft |
| Prover | Write a unit test for a Reviewer's note, with the sentence of the goal it is about | No: code runs the test. Only a test that code saw fail lets the note ask for one repair |
| Referee | Read a test that failed against the goal alone: does the goal require what it asserts? | It can only set a test aside |

With no model configured, fixed rules take each of these decisions and a
run still works: replaying approved contracts never needs a model.

### 5.5 What the repair prompt holds

For each failing check: the step that failed, expected against actual, up
to three exceptions and console errors, what the page offered when a
control was missing, the checks already passing ("keep these passing"),
the last lines of the server log, whether an attempt was undone, and which
failures repeat. With a model, the Diagnoser adds the likely cause and the
files involved. Secrets typed during sign-in are masked.

---

## 6. System design

### 6.1 The picture

```mermaid
flowchart LR
    goal["Goal, issue or intent"] --> draft["Draft checks"]
    app[("Your running app")] --> draft
    draft --> approve{"You approve<br/>(sha256)"}
    approve --> loop["Run loop"]
    loop -- "brief / repair prompt" --> agent["Coding agent<br/>Claude Code, Codex, OpenCode"]
    agent -- "edits files" --> repo[("Project files")]
    loop -- "snapshot / restore" --> shadow[("shadow.git")]
    loop -- "prove" --> runner["Check runner<br/>Chromium"]
    runner --> app
    runner --> evidence["report.html, result.json"]
    loop --> pr["Branch + pull request"]
    approve -. "every later change" .-> replay["contexer replay<br/>no model"]
    replay --> runner
    mcp["contexer mcp / stop hook"] --> runner
```

### 6.2 Design decisions, and why

The full records are in [docs/decisions](decisions/README.md).

1. **Only a replayed check counts** ([0001](decisions/0001-only-a-replayed-check-is-proof.md)).
   Models are wrong often enough that a verdict from one is worthless as
   proof. So models propose and code verifies.
2. **Contexer writes no application code** ([0002](decisions/0002-contexer-does-not-write-application-code.md)).
   A checker that also writes the code checks its own work. Coding agents
   are rented behind an adapter; the verdict is owned.
3. **"Done" is out of the agent's reach** ([0003](decisions/0003-what-defines-done-is-out-of-the-agents-reach.md)).
   The agent cannot approve, edit or skip a check, through any door: the
   run loop, MCP or the hook.
4. **Deterministic code owns control flow.** The loop is a graph in code
   (LangGraph). Agents are called at fixed points for one job each.
5. **Fail safe.** Anything undecided blocks.
6. **Measured before claimed.** Accuracy numbers come from `contexer bench`
   on apps with bugs planted on purpose.

### 6.3 The packages

Python 3.11+, about 60 modules, grouped by job:

| Package | Job |
| --- | --- |
| `cli/` | The commands and the terminal output |
| `config/` | `contexer.toml`, `.env`, the user's saved keys |
| `contract/` | The contract, its hash, approval, the file store |
| `verification/` | The check language and the Playwright runner |
| `gate/` | Turning check results into pass, fail, needs action or error |
| `appserver/` | Finding out how to start the app, starting and stopping it |
| `agents/` | Adapters for Claude Code, Codex, OpenCode, and a scripted one for tests |
| `checkpoint/` | Snapshots and restores |
| `graph/` | The run loop |
| `controller/` | Scoring, keep-best, the tamper guard, prompts for the coding agent |
| `crew/` | Contexer's own agents and their shared loop |
| `browser/` | The browser the Tester drives, and replay of what it found |
| `integrations/` | The MCP server, the stop hook, agent set-up |
| `github/` | Commit status, pull request hand-off, the issue flow |
| `evidence/` | Run folders, the HTML report, the trace, OpenTelemetry export |
| `llm/` | The provider catalog and model clients |
| `bench/` | The seeded-bug benchmark |

Built on: Playwright (browser), LangChain and LangGraph (agents and the
loop), Typer and Rich (command line), Pydantic (data), the `mcp` SDK, httpx.

### 6.4 Security model, briefly

The coding agent runs with a shell in your project, and pages, issues and
model replies are all text an attacker can write. So:

- Text from a page, an issue or a model is quoted as data and never
  followed as an instruction.
- The check language cannot run code, leave the app's own site, or read
  secrets other than the test account's.
- Git commands Contexer runs do not run hooks the agent could have planted,
  and a changed `.git/config` stops the hand-off.
- A change that adds something that looks like a secret is never pushed.
- In the issue workflow the build job has no write token; a second job
  that runs nothing from the project pushes the patch.
- A project's `.env` cannot redirect where keys or traces are sent.

What is sent to a model, and what never is: [data-and-limits.md](data-and-limits.md).

---

## 7. The access prober

**The problem.** Apps built by agents often forget access control on the
server: the page hides the data, but the API behind it answers anyone. A
browser check on one signed-in account cannot see this, because for that
account everything works.

**What the prober does.** It needs no model.

1. With the `[auth]` test account, it opens the pages the approved checks
   visit and records the app's own API reads (same site, `GET`, answered
   with JSON).
2. It does the same as a signed-out visitor on the public pages, to learn
   which reads are public anyway (config, session), and leaves those out.
3. It sends each remaining read again **with no session at all**.
4. A read that still answers with data is a **finding**, with the request
   that proves it.

```bash
contexer verify --all --probe
```

A finding is **advice, not a verdict**: some data is meant to be public,
and only you know. It never changes pass or fail. It only sends `GET`
requests, to the app's own address.

Tried on a real app (HealthCare.Ai, 2026-11-28): one signed-in page made 5
API reads; 4 refused a visitor, 1 was public anyway, and none leaked. On a
fixture app with one endpoint that forgets to check, it finds that endpoint
and not the two beside it.

**What it does not do yet.** It cannot see one signed-in user reading
*another* user's data, which is the more common leak. That needs a second
test account and is the next step. The building block is there: a check can
already make a request and assert on its status and body (the `request`
step), so you can write such a check by hand today.

**Through MCP.** An agent working in the project can call the
`contexer_probe` tool and is given the findings, with the instruction to
tell you and not to change a check because of them. The findings are not
yet part of `contexer run`'s repair prompt or the HTML report.

---

## 8. Models: large, small, and Azure

Two different things use a model:

| | What | Chosen with |
| --- | --- | --- |
| Contexer's agents | Intent, Planner, Tester, Challenger, Triage, Diagnoser, Reviewer | `contexer setup`, or `[compiler]` and `[agents]` in `contexer.toml` |
| The coding agent | Claude Code, Codex or OpenCode, with its own model | `--agent`, `--model`, or `[agent]` |

The coding agent can have a second, stronger model that is used only for
what the first could not fix:

```toml
[agent]
name = "claude-code"
model = "haiku"            # every run starts here
escalate_model = "opus"    # the model for what the first could not fix
escalate_after = 2         # repair rounds in a row that did not help (optional, at least 1)
max_repair_rounds = 4      # the switch adds no round: it needs more rounds than escalate_after
```

`escalate_model` alone is enough. With no `escalate_after` the count is
2, lowered when the run has too few rounds for that so the last round is
the second model's: with the default 2 repair rounds the first model
gets the first attempt and one repair, and the second model gets the
last round.

A repair "did not help" when it did not raise the best score of the run
(section 5.3, *Keep the best*): one more check proven counts as help, the
same failure again does not. After `escalate_after` such repairs in a
row, the next turn goes to `escalate_model` in a new session, with the
first instruction, the Planner's brief and what the browser saw for the
checks that still fail, on the files keep-best left (the best attempt, or
a later one that scored the same). The run says so
in one line and stays on that model until it ends; it switches at most
once. Code decides this, never a model, and a check replayed in the
browser still decides whether the work is proven. The round limit and
the budgets hold as before. `run.json` records the model of each attempt,
and `escalated_at`, the first attempt of the second model.

`escalate_model` is written the way the agent takes a model (`--model`
for Claude Code and Codex, `provider/model` for OpenCode). A run is
refused before anything is spent, with exit code 2, when it is the model
the run starts on, when the agent's model is not Contexer's to choose,
when an `escalate_after` you wrote is not below the number of repair
rounds, or when the run has fewer than 2 repair rounds: the second model
would never get a turn, and the message says which number to change.
`contexer doctor` and the head of a run show the pair with the count the
run uses. `contexer run --resume` continues on the model the run had
reached.

**A model that does not answer.** While the coding agent works, the run
shows what it is doing, and says `no answer from <model> for 2m 10s` once
the agent has sent nothing for half a minute. With OpenCode, a turn in
which the model sends nothing at all for 4 minutes is ended, and the run
says why: the model, how long, and OpenCode's own error when it reported
one (a rate limit, a refused key). An agent that is inside a long command
is not silent.

```toml
[agent]
turn_timeout = 900       # seconds one turn may take, whatever the agent is doing
silence_timeout = 240    # seconds with nothing at all from the agent; 0 turns it off
```

Raise `silence_timeout` for a model that thinks for minutes before it
sends anything. Claude Code and Codex are not ended early (their streams
cannot tell a model that is writing a long file from one that is gone), so
there only `turn_timeout` ends a turn.

**OpenCode's permission questions.** OpenCode can stop a tool call and ask
whether it may go on (a path outside the project, the same call three
times, any rule you set to `ask`). Nobody is there to answer during a run,
so Contexer starts its server with those refused, and refuses any request
that is pending all the same. The run says so: `! OpenCode asked to use C:\
outside the project: refused`, and the model is told to work inside the
project. What you allow in your own OpenCode configuration stays allowed;
an `ask` is a `deny` for the run.

Each of Contexer's agents can have its own model and step cap, so the
cheap decisions can go to a small model:

```toml
[agents]
max_usd = 2.00

[agents.triage]
model = "gpt-5.4-mini"

[agents.reviewer]
max_steps = 8
```

A reasoning model bills its thinking as output tokens. `effort` says how
hard it thinks: `"low"`, `"medium"` or `"high"`, for one agent or, under
`[agents]`, for all of them (the agent's own wins):

```toml
[agents]
effort = "medium"

[agents.triage]
effort = "low"       # a small decision
```

With no `effort`, nothing is sent and the provider's default applies. It
is sent only to a model known to take it: OpenAI and Azure reasoning
models (`o1`, `o3`, `o4-mini`, and GPT from 5 on; an Azure deployment
has to be named after its model), Claude Opus from 4.5, Sonnet from 4.6,
Fable and Mythos from 5.2, and the models OpenRouter lists as taking
it. For any other
model it is left out, never an error, and `contexer doctor` shows a
warning beside that agent.

Which models take it is mostly a rule on their names. One case is
measured: `gpt-5.4` on Azure, with tools. If a provider refuses the
setting anyway, the first call is repeated without it and the agent goes
on at the provider's default; its transcript says `effort_refused`.

**Cached input.** A provider that has seen the start of a prompt before
reads it from its cache and charges less for it. Contexer helps where it
can: on Anthropic it marks each agent's tools and system prompt for
caching, and on OpenAI and Azure, which cache by themselves, it sends a
`prompt_cache_key` so that one agent's requests in one project reach the
same cache. The key is a short hash, the same on every run; it holds no
part of your project's path or text. If your prices are set by hand, say
what cached input costs too:

```toml
[agents]
input_usd_per_mtok = 2.50
output_usd_per_mtok = 15.00
cached_input_usd_per_mtok = 0.25   # optional; without it cached input is priced as input
```

Without the three rates, each call is priced from its model's own record,
cached input at the cached price when the record has one. Input written
to Anthropic's cache is priced at 1.25 times the input price; on every
other provider a write is priced as input.

**Azure.** Set `AZURE_OPENAI_API_KEY` and `AZURE_OPENAI_ENDPOINT` (ending
in `/openai/v1`), provider `azure`, and the model is your deployment name.
`contexer doctor` says whether the model can call tools, which the agents
need.

**OpenCode on Azure** as the coding agent: OpenCode's built-in `azure`
provider, pointed at the endpoint without the trailing `/v1`, then
`contexer run ... --agent opencode --model azure/<deployment>`. With Azure
as Contexer's own provider, `--model` can be left out: OpenCode builds on
the same deployment.
Contexer starts OpenCode without its language servers: in a live run they
made a one-line change take a whole 15-minute turn.

**Small models, honestly.** The design is meant to help them: the checks,
not the model, decide when work is done, and the repair prompt says exactly
what failed. But only one model (`gpt-5.4`) has been measured for
Contexer's agents. How much worse a small model drafts checks, tests or
diagnoses is **not measured yet**. The proof rule limits the damage (a
weak model cannot produce a false pass), but it can produce weak checks,
and a weak check proves little. Read the checks before you approve them.

---

## 9. Developing Contexer

```bash
git clone https://github.com/murtuza777/contexer-agent
cd contexer-agent/contexer-agent
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
contexer setup --browser

python -m pytest -q -n auto      # about 1,690 tests; real Chromium, Node and git; no network, no model
ruff check src tests
pyright src
contexer bench --repeats 2       # the seeded-bug benchmark
```

How work is done here:

- **Tests first.** Write the test, see it fail for the right reason, then
  build. A feature is not done because the code exists.
- **Real things in tests**: a real browser against fixture apps, real
  process trees, real git. Models are scripted (`tests/fakes.py`), so the
  suite needs no key.
- **Conventional commits**, small pull requests, nine CI checks (tests on
  Linux, Windows and macOS, a clean install on each, the benchmark, the
  acceptance gate run on Contexer's own fixture).
- **A release** is a version bump and a tag; a workflow publishes to PyPI
  only if the benchmark and CI passed on that commit.

Where to read next: [architecture.md](architecture.md) is the full
technical reference; [docs/agentic/architecture.md](agentic/architecture.md)
is the design of the agents; [docs/production](production/) holds the
audit, the roadmap and the tickets with what was built under each.

### What has been measured

From [bench/RESULTS.md](../bench/RESULTS.md) and [status.md](status.md):

| What | Result |
| --- | --- |
| Replaying hand-written checks on apps with planted bugs | 40 of 40 caught, no false failure |
| The Tester, from a one-line intent | 25 of 40 found; 3 of 6 on an app written afterwards |
| A coding agent driven by Contexer (OpenCode, `gpt-5.4`) | 46 of 46 planted bugs fixed |
| The Reviewer | 10 of 10 planted problems flagged; 1 false high-severity note on 10 clean diffs |

---

## 10. What to try, and what to report

A path for a friend, about 30 minutes:

1. `uv tool install contexer-agent`, then `contexer demo`. Did it install?
   Did the demo fail with "1 left" against "2 left"?
2. `contexer setup`, `contexer doctor`. Was anything unclear or red?
3. In `contexer-demo`: `contexer test "Users can add tasks and complete
   them, and the remaining count stays correct"`. Did it find the bug? Was
   the fix prompt something you could act on?
4. Paste the fix prompt into your coding agent, then
   `contexer test --again`. Did it pass?
5. On an app of your own: `contexer init`, `contexer doctor`,
   `contexer test "one thing it should do"`.
6. In that app: `contexer init --agent claude-code` (or `codex`,
   `opencode`), approve a contract, ask the agent for a small change. Did it
   check itself? Did the hook refuse a "done" that was not done?
7. If you are brave: `contexer run "a small change" --pr`.

What is worth writing down:

- anything it called a bug that was not one (the most valuable report);
- a real bug it missed;
- any moment you did not know what to do next;
- how long it took and what it cost;
- the run folder (`.contexer/runs/<id>/report.html`) for anything odd.

Issues: https://github.com/murtuza777/contexer-agent/issues

---

## 11. Known gaps

Said plainly, so nobody finds them the hard way:

- **Web apps in Chromium only.** No mobile, no desktop, no visual checks.
- **Check quality depends on the model and on you reading them.** A run
  approved with `--yes` once passed while the agent had removed a delete
  confirmation; the review caught it, the checks did not.
- **The Tester misses things**: 25 of 40 planted bugs from a one-line
  intent. It is a second pair of eyes, not a guarantee.
- **Small models are not measured.**
- **Codex has not been run against a real account**; it is tested against
  its real protocol with a stand-in program. `contexer init --agent` has
  been run for real only in Claude Code.
- **The issue workflow in two jobs has not run on GitHub itself.**
- **The budget cannot stop a coding agent in the middle of a turn**, so one
  turn can overshoot it.
- **The access prober covers signed-out access only**, and its findings are
  not in `contexer run` or the HTML report yet.
- **Sign-in kept only in `sessionStorage` is not carried into checks.**
- **OpenCode cannot be stopped by a hook**; there it relies on the agent
  calling `contexer_verify`.
- **Checks share server data** unless you give an `[app] reset`.

---

## 12. Words used here

| Word | Meaning |
| --- | --- |
| Check | Steps for a browser plus what must then be true |
| Contract | A goal and its checks, in one file |
| Approved | A person accepted the contract; its hash is stored |
| Replay | Running the checks with code, no model |
| Verified / refuted / unverified | Held / did not hold / could not be checked |
| Proof rule | Only a replayed check counts |
| Intent | What Contexer understood you to want, written down |
| Fix prompt, repair prompt | What failed, for the coding agent to act on |
| Baseline | How the earlier checks stood before the agent changed anything |
| Regression | A check that passed at the baseline and fails now |
| Stale | A check that was already failing at the baseline |
| Hand-off | Branch, commit, push and pull request at the end of a run |
| Gate | The CI job that replays approved contracts on a pull request |
| MCP | The protocol a coding agent uses to call Contexer's tools |
| Stop hook | Code the agent's program runs when the agent says "done" |
