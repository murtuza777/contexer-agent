# Contexer architecture

This is the technical reference for how Contexer works, module by module: what
each part does, the data it reads and writes, the decisions it makes, and the
constants that govern them. It describes version 0.9.1 as it is in the code.
Product reasoning is in [product-plan.md](product/product-plan.md), the build history
in [the technical plan for 0.1 to 0.4](archive/technical-plan-0.1-to-0.4.md), and day-to-day use in [try-it.md](try-it.md).

Paths are relative to `contexer-agent/src/contexer/` unless they start with
`contexer-agent/` or the repository root.

## Contents

1. [Principles](#1-principles)
2. [System overview](#2-system-overview)
3. [Repository and package layout](#3-repository-and-package-layout)
4. [Data model](#4-data-model)
5. [The check language](#5-the-check-language)
6. [Proving checks in a browser](#6-proving-checks-in-a-browser)
7. [Starting the app](#7-starting-the-app)
8. [Drafting checks from a goal](#8-drafting-checks-from-a-goal)
9. [The run loop](#9-the-run-loop)
10. [Snapshots](#10-snapshots)
11. [Coding agent adapters](#11-coding-agent-adapters)
12. [Models and bring your own key](#12-models-and-bring-your-own-key)
13. [Evidence](#13-evidence)
14. [GitHub](#14-github)
15. [The command line](#15-the-command-line)
16. [Configuration reference](#16-configuration-reference)
17. [Security model](#17-security-model)
18. [Benchmark](#18-benchmark)
19. [CI, the actions and releases](#19-ci-the-actions-and-releases)
20. [The OpenCode client](#20-the-opencode-client)
21. [Tests](#21-tests)
22. [Extending Contexer](#22-extending-contexer)
23. [Known limits](#23-known-limits)

## 1. Principles

1. **Rent the agents, own the verdict.** Contexer writes the contract, the
   verdict, the repair controller and the evidence. Coding agents (Claude
   Code, Codex, OpenCode) and models are dependencies behind adapters.
2. **The agent's word never counts.** An agent turn's report is stored, never
   used as a pass. Changed files come from Contexer's own snapshots.
3. **Deterministic code owns control flow.** The agent is called for exactly
   two things, implementing and repairing, inside a loop Contexer controls.
4. **Replays need no model.** An approved contract runs with zero model calls.
5. **Fail safe.** Anything undecided blocks (`needs_action`); nothing reports
   a quiet pass.
6. **Measured before claimed.** Accuracy claims come from `contexer bench`.

## 2. System overview

```mermaid
flowchart LR
    goal["Goal or GitHub issue"] --> draft["Draft checks<br/>workflow/criteria.py"]
    app[("The running app<br/>appserver/")] --> draft
    draft --> approve{"A person approves<br/>contract/ (sha256)"}
    approve --> controller["Run controller<br/>controller/run.py"]
    controller -- "implement / repair prompt" --> agent["Coding agent<br/>agents/"]
    agent -- "edits files" --> repo[("Project files")]
    controller -- "snapshot / restore" --> shadow[(".contexer/shadow.git<br/>checkpoint/")]
    controller -- "prove" --> verify["Checks in Chromium<br/>verification/"]
    verify --> app
    verify --> evidence["report.html, result.json<br/>evidence/"]
    controller --> handoff["Branch + pull request<br/>github/handoff.py"]
    approve -. "every later change" .-> replay["contexer replay<br/>(no model)"]
    replay --> verify
```

A `contexer run "GOAL" --pr`, end to end:

1. **Checks before spending anything** (`cli/run_cli.py`): refuse a home
   folder or drive root (`checkpoint/shadow.py: unsafe_work_tree`); with
   `--pr`, check the git checkout (`github/handoff.py: plan_handoff`); load
   the project's `.env` and `contexer.toml`; choose the agent; with `--issue`,
   read the issue; check OpenRouter's free requests when a free model is in
   use (`check_free_quota`).
2. **Draft** (`_draft`): start the app, take its ARIA snapshot, have the model
   compile the goal into a contract, then try the draft once on the app as it
   is (`preview_draft`).
3. **Approve** (`_approve`): show the checklist and the preview, ask, and on
   yes store the approval with the contract's sha256.
4. **Run** (`execute_graph` → `GraphController.run`): snapshot, implement, prove,
   repair up to the limit, keep the best attempt, write the evidence.
5. **Hand off** (`hand_off`): branch, commit, push, pull request.
6. **Report** (`_render`): one aligned summary, exit code from the outcome.

## 3. Repository and package layout

```text
<repository>/
  contexer-agent/            the Python package (published to PyPI as contexer-agent)
    src/contexer/            the code (below)
    tests/                   pytest suite
    bench/fixtures/          seeded-bug benchmark apps
    docs/                    product plan, roadmap, landscape, this file, try-it guide
    pyproject.toml PYPI.md CHANGELOG.md LICENSE THIRD_PARTY_NOTICES.md .env.example
  action.yml                 the acceptance-gate GitHub Action (composite)
  issue/action.yml           the issue-agent GitHub Action (composite)
  .github/workflows/         ci.yml, acceptance-gate.yml, release.yml
  website/                   the landing page (Next.js 16, Tailwind 4, static)
  marketing/                 launch kit and the Remotion launch video
  .agents/skills/            agent skills used to build this repository (ui-skills etc.)
```

| Package | Responsibility |
| --- | --- |
| `cli/` | The commands. `term.py` is the shared terminal design; `run_cli`, `gate_cli` (verify, replay, contract), `issue_cli`, `setup_cli` (setup, models), `doctor_cli`, `demo_cli`, `init_cli`, `runs_cli` (runs, runs prune, restore), `bench_cli` |
| `contract/` | `Contract` model, canonical hash, approval, file store |
| `verification/` | The check language (`checks.py`), the Playwright runner (`runner.py`), the verifier (`verifier.py`), result models |
| `observer/` | Page observation: ARIA snapshot, password masking, Chromium status |
| `gate/` | `GateDecision`, `RunResult`, the decision rules (`decision.py`) and `VerificationSession` |
| `appserver/` | Start-plan detection, the dev server, `open_app`, `[app] reset`, Windows Job Objects |
| `agents/` | `CodingAgentAdapter` and the Claude Code, Codex, OpenCode and scripted adapters |
| `opencode/` | HTTP client and adapter for `opencode serve` |
| `checkpoint/` | Shadow-git snapshots and restores |
| `controller/` | What a run is made of: scoring, failure signatures, the tamper guard and the evidence (`shared.py`), the run's models, and the prompts for the coding agent. The loop itself is `graph/` |
| `graph/` | The run loop as a LangGraph graph that can wait for a person, stop and resume: state, nodes, routing, the compiled graph, `GraphController` |
| `evidence/` | Run directories, `report.html`, `result.json` |
| `github/` | Commit status and job summary, the REST client, the pull-request hand-off, the issue flow |
| `llm/` | Provider catalog, model discovery, provider clients, structured-output parsing, chat models with tools (`chat.py`) |
| `crew/` | Contexer's own agents: the loop (`base.py: run_agent`), transcripts, the Intent agent (`intent.py`), the Planner (`planner.py`), the Tester (`tester.py`), the Challenger (`challenger.py`), the Diagnoser (`diagnoser.py`) and Triage (`triage.py`); prompts in `prompts/` |
| `intent/` | The intent store: what each feature should do, in the project (`.contexer/intent/`) |
| `skills/` | The skills store: what Contexer learned about operating the app (`.contexer/skills/`) |
| `browser/` | A browser an agent operates: the tools (`tools.py`), the recording of what it did (`recorder.py`), and freezing findings into checks and replaying them (`freeze.py`) |
| `config/` | Environment settings, `contexer.toml`, per-user settings in `~/.contexer` |
| `workflow/` | Goal-to-checks compiler (`criteria.py`), repository inspector, static file server |
| `bench/` | The seeded-bug benchmark: the gate suite (`runner.py`), the tester suite (`tester.py`), the repair suite (`repair.py`) and the reviewer suite (`reviewer.py`) |
| `demo/` | The `contexer demo` todo app and its contract |
| `procutil.py` | Process trees that are always stopped together |

Runtime dependencies: `typer`, `rich`, `openai` (the OpenAI-compatible
client), `pydantic` 2, `python-dotenv`, `httpx`, `playwright` (≥1.49, for
`Locator.aria_snapshot`), and for the agents being built on top of 0.4 (see
[agentic/architecture.md](agentic/architecture.md)) `langchain-core`,
`langchain-openai`, `langchain-anthropic`, `langgraph` and
`langgraph-checkpoint-sqlite`. Python 3.11 or newer. The
drafting client for Anthropic is plain `httpx`; the `anthropic` package is
there only because `langchain-anthropic` needs it.

## 4. Data model

### Files in a project

```text
<project>/
  contexer.toml                     optional settings (§16)
  .env                              optional keys and [auth] secrets (never committed)
  .contexer/
    .gitignore                      commits contracts/, intent/ and skills/; ignores the rest
    contracts/<id>.json             contracts (commit these)
    intent/<feature>.md             what the feature should do: goal, behaviours, corrections, assumptions
    intent/<feature>.checks.json    its checks: drafts, and the ones a replay confirmed
    intent/index.md                 the list of features
    skills/<name>.md                what Contexer learned about operating the app (advice)
    runs/<run-id>/                  evidence for one verify or run (§13)
    shadow.git/                     private snapshot repository (§10)
```

### Contract (`contract/models.py`)

```json
{
  "version": 1,
  "id": "todo-basics",
  "goal": "Users can add, complete and delete tasks, and the remaining count stays correct",
  "summary": "...",
  "criteria": [
    {"id": "complete-decrements", "description": "Completing a task lowers the remaining count",
     "verification_method": "interactive_test",
     "check": {"steps": [...], "expect": [...]}}
  ],
  "source": "llm | rules | user",
  "created_at": "2026-10-15T10:00:00Z",
  "approval": {"by": "murtuza777", "at": "...", "sha256": "40740b37aeef..."}
}
```

- **Hash** (`content_hash`): SHA-256 of canonical JSON (`sort_keys`, compact
  separators, `ensure_ascii=False`) over `goal` and each criterion's `id`,
  `description`, `verification_method` and `check` (by alias, nulls
  excluded). `summary`, `source` and dates are not hashed.
- **Status**: `draft` (no approval), `approved` (hash matches), `modified`
  (approved, but the content changed since). A modified contract never runs
  as approved.
- **Ids**: `slugify` keeps up to 6 words without stop words (`"contract"` if
  none); `ContractStore.unique_id` appends `-2`, `-3`. A draft Contexer made
  from the same goal that nobody approved is replaced by the next draft (its
  id is given again), so trying a goal several times leaves one draft. A
  contract somebody approved, one written by hand (`source` is `user`) and
  one for another goal are never replaced.
- **Approver**: `--by`, else `git config user.name`, else `USER`/`USERNAME`,
  else `unknown`. The issue flow records the approving GitHub login.

### Verdicts and outcomes

| Verdict (per check) | Rule (`verification/models.py`) |
| --- | --- |
| `verified` | The check passed |
| `unverified` | A step could not act (`blocked`) or a step failed: nothing was decided |
| `refuted` | The steps ran and an expectation was observed to fail |

Each verdict carries its method: `proven` (`method == "assertion"`, executed
in the browser), `LLM-judged` (`judgment`) or `heuristic` (keyword matching,
confidence capped at 0.6). Only proven verdicts gate, plus judged ones when
`[gate] judged = "block"`.

Gate outcome (`gate/decision.py`), most severe wins: `error` (the app or a
step of Contexer failed) > `fail` (a gating check refuted) > `needs_action`
(anything unverified, a draft or modified contract where approval is
required, or a contract with no gating results) > `pass`.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | pass / run succeeded |
| `1` | fail: a check was refuted / run ended on failing checks |
| `2` | needs action: unverified checks, draft or modified contract, budget or time used up, tampering, not approved |
| `3` | error: the app or the agent could not run, a pull request could not be prepared, no free requests left, or Contexer itself failed (`internal_error`) |
| `130` | stopped with Ctrl+C |

## 5. The check language

Defined in `verification/checks.py`. A check is a list of steps then a list
of expectations (`expect` needs at least one), run in a fresh browser.

**Targets** (`Locator`): exactly one strategy of `role`, `text`, `label`,
`placeholder`, `test_id`, `css`. `name` only goes with `role`, and `role` must
be an ARIA role. Aliases: `selector`→`css`; `testid`, `testId`, `data-testid`
→`test_id`; roles `a`→`link`, `input`/`textarea`→`textbox`,
`select`/`dropdown`→`combobox`, `image`→`img`, `nav`→`navigation`, `h1`–`h6`
→`heading`. A `role`+`name` target also matches a role element whose visible
text contains the name; the first visible match is used (at most 20 scanned).

**Steps**: `click`, `fill`, `press`, `select`, `check`, `uncheck`, `hover`,
`wait`, `goto`, `accept_dialog`, `dismiss_dialog`, `request`, `upload`.
Target required for click, fill, select, check, uncheck, hover, upload; value
required for fill, select, press, wait, goto, request, upload. `wait` is
whole milliseconds up to 10,000.

`upload` sets a file input to a file that is already in the project:
`{"action": "upload", "target": {"label": "Choose a file"}, "value":
"tests/fixtures/report.pdf"}`. The value is the file's path from the project
root, with forward slashes. It is refused when the contract is read, before
the check opens the page and again when the step runs if it is absolute, has
a drive letter, a `..` part, a `${NAME}` or an address in it, resolves
outside the project (links are followed), names a secret or local data (the
snapshots' `DEFAULT_EXCLUDES`: `.env`, `*.db`, `node_modules/`, ...), is not
a regular file, or is over 20 MB (`verification/uploads.py`); the check is
then blocked and nothing is sent. The input may be hidden (`sr-only`,
`display: none`): the target can be the input, its label (`<label>` around
it or `for=`), or a button whose click opens the file chooser. A target that
is none of these is blocked as "not a file input". The file is read once and
those bytes are what the browser gets; the evidence names the path and the
size, never the content. A replay knows the project folder through
`VerificationSession`; a runner with none refuses the step, so the Tester
and the Intent explorer, which act through their own runner, cannot upload.

`request` asks the app one thing over HTTP: its value is a method (`GET`,
`HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`), a space and a path of the app
(`GET /api/notes`). It is sent by the browser context's own client, so it
carries the session the check has: signed in when the check is, signed out
with `"login": false`. The value takes a path and nothing else: no host, so
it cannot leave the app under test, and no `${NAME}`. No body or header can
be set. A redirect is reported as the status it is, and not followed.

**Expectations**: `visible`, `hidden`, `checked`, `unchecked`, `count`
(`min`/`max`), `text`, `value`, `attribute`, `css` (`property`), `url`,
`title`, `no_errors`, and for the answer to the last `request` step
`status` and `body` (the first 100,000 characters; `equals`, `contains` or
`matches` only). Comparators, ANDed: `equals` (exact after whitespace
normalisation), `contains` (case-insensitive), `matches` (regex), `changed`
(differs from the value read before the steps ran). `attribute "checked"` is
rewritten to `checked`/`unchecked`.

**Sign-in**: `login` unset follows the project (signed in when `[auth]`
exists), `false` runs signed out, `true` requires a signed-in session.

**Secrets**: `${NAME}` in step values (pattern `[A-Za-z_][A-Za-z0-9_]*`) is
expanded from the environment at run time; an unset name fails the check
before it navigates (`MissingSecretError`). Expanded values are redacted to
`••••••` (longest first, values of 3+ characters) in the failed step, the UI
snapshot, page and console errors and each outcome.

**Failure report** (`CheckResult.failure_report`): `[id] executable check
BLOCKED|FAILED`, what could not be performed, up to 20 lines of what the page
offered instead, expected/actual for each failed expectation, and the first 3
uncaught exceptions. This text goes to the person and to the repair prompt.

## 6. Proving checks in a browser

### CheckRunner (`verification/runner.py`)

| Setting | Default |
| --- | --- |
| headless | `True` |
| navigation timeout | 15 s |
| action timeout | 3 s |
| expectation timeout | 2 s (polled every 0.1 s) |
| settle after steps | 250 ms |
| traces | `off` (`on`, `on-failure`) |

- One Chromium per run; each check gets a new context (viewport 1280×800,
  HTTPS errors ignored), with the signed-in `storage_state` unless the check
  says `login: false`.
- `timeout_scale` multiplies the navigation, action and expectation timeouts
  (not the settle time).
- `before_each` (the `[app] reset`) runs before every check; a failure blocks
  that check as unverified, never refuted.
- Execution (`_exercise`): `goto` with `wait_until="load"`, read baselines for
  `changed` comparators, run the steps, settle, then evaluate expectations.
  A missing or hidden target makes the check `blocked` with an ARIA snapshot
  of what the page offered; a target that was there but did not respond is
  a refutation.
- Page errors (`pageerror`) and console errors (`console` of type `error`,
  ignoring `/favicon.ico`) are collected; `no_errors` is evaluated last so
  late asynchronous exceptions count.
- Evidence: a JPEG screenshot per check (quality 70); a trace only when
  `trace != "off"`, and never for a signed-in check unless `trace == "on"`,
  because a trace records the session cookie.

### Sign-in (`[auth]`)

`CheckRunner.sign_in` runs the `[auth]` steps once per verification and keeps
`context.storage_state()` (cookies and local storage) in memory only. On
failure it raises `SignInError` with what did not hold, the final URL, any
`role=alert` text and a `sign-in.jpg`, with every typed value redacted; the
verification ends as an error. `sessionStorage` is not carried over.

### Observation (`observer/playwright.py`)

Before drafting, Contexer loads the app (`domcontentloaded`, 15 s, then
500 ms), and records the status, title, text, up to 40 interactive elements,
h1–h3 headings, errors and a screenshot. `capture_ui_snapshot` takes
`body.aria_snapshot()` plus `data-testid` and placeholder extras (up to 60),
cut at 4,000 characters. Password input values in the snapshot are replaced
with `••••••` before the snapshot goes anywhere.

### Verifier and session

`verification/verifier.py`: criteria with a check run as assertions; without
one, a model judges if one is available, else keyword heuristics. A page that
failed to load or answered HTTP 400+ fails at once.

`gate/session.py: VerificationSession` ties it together per run: `observe`,
`compile` (grounded in the snapshot), `verify` (per contract, evidence in
`runs/<id>/checks/<contract>/`, reset before each check, and for dev servers
`timeout_scale = 2.5` with a 60 s first load, because pages compile on first
use), and `result`.

## 7. Starting the app

`appserver/app.py: open_app` is a context manager that yields a `RunningApp`
(`url`, `kind`, `repo_context`, `log_tail`, `command`, `server`):

1. `--url` → `external`: used as is.
2. A static site without `[app] start` → `static`: `workflow/app_server.py`,
   a threaded HTTP server on `127.0.0.1`, OS-assigned port,
   `Cache-Control: no-store`. A static site has an `index.html` and no
   `package.json`, `pyproject.toml`, `requirements.txt` or `manage.py`.
3. Otherwise → `dev`: a start plan and a `DevServer`.

Every start failure becomes `AppStartError` with the log tail; the server is
always stopped on exit.

### Start plan (`appserver/detect.py`)

- `[app] start` wins: `{port}` is replaced (configured or a free port), run
  through the shell (`cmd.exe /d /s /c` or `/bin/sh -c`), `PORT` set.
- Else `package.json`: the first of the `dev`, `start`, `serve`, `preview`
  scripts. A port already pinned in the script is used as is.
- Framework (from the script, then dependencies): Next.js (`-p N -H
  127.0.0.1`), Astro and Nuxt (`--port N --host 127.0.0.1`), Vite (`--port N
  --strictPort --host 127.0.0.1`), CRA and others (environment only). npm puts
  `--` before the flags. Environment: `PORT`, `BROWSER=none`,
  `HOST=127.0.0.1`, plus `[app] env`.
- Package manager: the `packageManager` field, else the lockfile (`pnpm`,
  `yarn`, `bun`), else npm. Install: `npm ci` with `package-lock.json`, `pnpm
  install --frozen-lockfile` with `pnpm-lock.yaml`, else `<manager> install`;
  only when `[app] install` is true.

### Dev server (`appserver/devserver.py`)

- Installs when `node_modules` is missing (or on request; 900 s limit), then
  spawns the start command as a process tree (§procutil) with `FORCE_COLOR=0`
  and `CI=1`.
- The install, the server and the reset command get `procutil.child_env`:
  the person's environment without a hosting agent session's variables,
  without repository tokens, without `LANGFUSE_*`, and without the keys and
  choices `contexer setup` saved (those are Contexer's). A variable that is
  exported, or set in the project's `.env`, still reaches them, model keys
  and `[auth]` credentials included. `[app] env` is applied last.
- Output goes to `server.log` and a 400-line ring buffer (ANSI stripped).
- Ready when the port answers 200–399 or 400–403 (Playwright `webServer`
  semantics), polled every 0.5 s up to `ready_timeout` (120 s), on both
  `127.0.0.1` and `localhost`. An early exit raises with the log tail.
- A server that moved to another port is found through an address its log
  names, and such an address is not proof that it is the app's (a proxy
  target, an API or a database tool started beside the app). It is tried only
  when all of this holds: the given port was tried alone for 30 s
  (`_OWN_PORT_ALONE`, or half of `ready_timeout` when that is less); the app
  is not building on the given port (it took the connection and has not
  answered, or answers 5xx: it is waited for; a 404 or another 4xx outside
  the ready set is an answer with no page, as from the API of a command that
  starts an API and a front end together, and does not hold the announced
  address back); the words in front of the
  address do not give it to something else (`_NOT_THE_APP`: an arrow, proxy,
  API, backend, studio, emulator and the like); and, on Windows and Linux, a
  process of the started tree is the one listening there
  (`appserver/listener.py`: `GetExtendedTcpTable` with the job object, or
  `/proc`; macOS is not asked). The status line says when such an address is
  used.
- The run loop restarts with a reinstall when an attempt (or a revert)
  changes `package.json` or a lockfile (`_DEPENDENCY_FILES`).

### `[app] reset` (`appserver/reset.py`)

A shell command run before every check (120 s limit), with `{url}` and
`{port}` filled in. Checks share the app's server, so data one check saves is
there for the next; the reset puts it back. A failing reset blocks its check.

`[app.data]` names more such commands (`no-reports = "npm run db:empty"`), and
a check names one with `"data": "no-reports"` (`Check.data`). Its command runs
before that check instead of the reset, not after it: named data is a whole
starting state, and a command that needs the default first can run it itself.
There is one seam: `VerificationSession.reset_before_each` returns a callable
that takes the name, and `CheckRunner` calls it through `_put_data_back` before
the first replay of a check and before the second replay of a failed one, so
`run`, `verify`, `replay`, `test`, the MCP server and the stop hook all honour
it. A contract that names data the project does not define is an error before
any check runs (`VerificationSession.undefined_data`; `verify`, `replay` and
the MCP replay say it before the app is started). The approval hash covers the
field when it is set and is unchanged for a check without it.
`starting_data` lists each name, its command and the files it names for the
Intent agent, with at most 12,000 characters of file text over all of them,
and a drafted check that names data the project lacks is sent back once.

### Process trees (`procutil.py`)

- **Windows**: the child starts `CREATE_SUSPENDED` (plus
  `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`), is assigned to a
  kill-on-close Job Object (`appserver/winjob.py`, `JOB_OBJECT_LIMIT_KILL_ON
  _JOB_CLOSE`), then resumed with `NtResumeProcess`. Starting suspended stops a
  launcher such as `opencode.cmd` from spawning children before it is in the
  job. Without a job, `taskkill /T /F` is the fallback.
- **POSIX**: a new session; the whole process group gets `SIGTERM`, then
  `SIGKILL` after the grace period.
- `ProcessTree.kill` is lock-protected, so Ctrl+C and a worker thread can both
  call it.
- `popen_args`: a `cmd.exe /d /s /c X` command is passed as one string so
  quoted paths survive `cmd.exe`'s own parsing.
- `run_tree`: `subprocess.run` for a command that starts others, used by the
  dependency install and `[app] reset`. At the limit the whole tree is ended
  and `TimeoutExpired` carries what was printed. `subprocess.run(timeout=)`
  ends only the shell or launcher: on Windows the real command then holds the
  pipe and the read has no limit, on POSIX it goes on running. A run stopped
  while a reset runs ends the reset's tree (`gate/session.py`).

## 8. Drafting checks from a goal

`workflow/criteria.py: GoalAnalyzer.analyze(goal, repo_context, ui_snapshot)`:

- **Prompt**: a QA-architect brief asking for 4–10 criteria, the goal, the
  project summary (`RepositoryInspector.format_summary`), the live ARIA
  snapshot with the rule that existing elements must be located exactly as
  listed (or, with no rendered UI, that every locator becomes part of the
  contract), a source excerpt used only to learn locators, and
  `CHECK_DSL_GUIDE`. The model must reply with JSON (`summary`,
  `acceptance_criteria`).
- **The guide's rules**: prefer role+name, then text, then label/placeholder,
  then test id, CSS last; one behaviour per check; exact values; verify by
  interacting; each check runs alone in a fresh browser; checks start signed
  in (`"login": false` for signed-out behaviour); server data is shared, so
  created items get unique names that include the criterion id; cover edge
  cases (repeat, toggle back, edit one of many, form rules), each with
  `no_errors`; omit `check` only for criteria a browser cannot decide.
- **Attempts**: at most 2, each capped at 180 s. The first asks for JSON mode,
  the second does not. The better attempt by executable coverage is kept,
  stopping once at least 50% of criteria are executable. A 429 or rate limit
  stops retrying. `last_error` keeps the reason, `drafted_by` the model that
  actually answered.
- **Fallback**: with no usable reply, simple rules produce a draft
  (`source = "rules"`): a runtime check, keyword criteria and visible-text
  checks for quoted text. `--yes` never approves such a draft, and the CLI
  shows it as a "Weak draft". `contexer verify "GOAL"` does not end as a pass
  on one: its result is needs action (exit 2) with the reason "no model
  drafted checks for this goal" and the next command, in the text and in
  `--json` (`cli/gate_cli.py: goal_not_tested`, `gate/decision.py:
  goal_not_proven`). The same holds when a model drafted and nothing is left
  that tests the goal (`Contract.nothing_tests_the_goal`); that draft is not
  saved.
- **Parsing** (`llm/structured.py`): strip `<think>` blocks, try the first
  fenced block, then the whole text, then every `{` with `raw_decode`,
  preferring objects with the expected key. Invalid checks are dropped.
- **Runtime check**: an LLM draft always gets a `no_errors` criterion
  (`crit-runtime`) if it has none.

**Preview** (`cli/gate_cli.py: preview_draft`): the draft runs once on the app
as it is, and the person sees which checks already pass (they will guard that
behaviour), which fail (the change must make them pass, or the check is
wrong) and which cannot run yet. When every check already passes, the person
is warned the checks may not test anything new.

**Repository inspector** (`workflow/inspector.py`): frameworks from
`package.json` (Next.js, Vite, React, Vue, Svelte, Node) or Python files
(FastAPI, Flask, Django), entry points, up to 50 key files, and a source
excerpt of up to 8,000 characters (entry points first; `.html`, `.js`,
`.mjs`, `.jsx`, `.ts`, `.tsx`, `.vue`, `.svelte`).

## 9. The run loop

`graph/engine.py: GraphController.run(contract, others)`. The contract must be
approved; `others` are the other approved contracts, replayed as regression
checks unless `--no-replay`. There is one loop. Until 0.5.0 there were two:
the loop of 0.4 (`--engine classic`) was removed once the graph had fixed the
same 46 of 46 seeded bugs ([phase-3.md](agentic/phase-3.md)). `--engine graph`
is still accepted; any other name is refused with a message that says so.

This part describes what every run does, with or without a model. What a
model adds, and waiting, stopping and resuming, follow under
[The graph](#the-graph-graph).

| Setting (`RunSettings`) | Default | Source |
| --- | --- | --- |
| `max_repair_rounds` | 2 | `--rounds`, `[agent] max_repair_rounds` |
| `budget_usd` | none | `--budget`, `[agent] budget_usd` |
| `turn_timeout` | 900 s | `[agent] turn_timeout` |
| `silence_timeout` | 240 s | `[agent] silence_timeout` (0 turns it off; acted on by OpenCode only) |
| `escalate_after` | 2, or rounds − 1 when that is less | `[agent] escalate_after` (used only with `[agent] escalate_model`) |
| `command_timeout` | 600 s | `[review] command_timeout` (each of the project's own commands in the review) |
| `wall_clock` | 3600 s | — |
| `judged_policy` | `advisory` | `[gate] judged` |

```mermaid
stateDiagram-v2
    [*] --> Baseline: snapshot run/0
    Baseline --> Implement
    Implement --> Prove: snapshot run/n, tamper check
    Prove --> Succeeded: every check verified and proven
    Prove --> Repair: rounds left
    Prove --> Ended: no rounds left
    Repair --> Prove
    Implement --> Ended: agent failed with no changes / tampered / budget / time
    Repair --> Ended: agent failed with no changes / tampered / budget / time
    Ended --> [*]: restore best attempt (or baseline)
    Succeeded --> [*]
```

Before the first turn, when there are other approved contracts
(`graph/nodes.py: baseline`): their checks are replayed once on the project as
it was found, in `runs/<run>/baseline/`. The run keeps which passed and which
failed. A check that passed there and fails after an attempt is a
**regression**: it is named first in the repair prompt, with the attempt that
broke it (`_broken_in`), and in the report, the run view and the pull
request. A check that already failed there is **stale**: it does not fail the
gate (`gate/decision.py: decide(stale=...)`), costs nothing in the score, has
no signature and is not sent to the coding agent, Triage or the Diagnoser. It
is listed as not proven on every verdict, in `run.json`, the report and the
pull request, and the run's last line says how many there are. If the app
does not start or load for that replay there is no baseline: every earlier
check that fails counts against the change, as before. No model takes part.
`contexer verify`, `contexer replay`, the MCP server and the stop hook have no
baseline, so a failing approved check fails there. Limits: a check that was
stale at the baseline and is broken again later in the run stays stale; and
files the app writes during the replay are in the first attempt's changed
files.

Per attempt *n*:

1. **Agent turn**: implement (attempt 1) or repair, with the remaining budget
   and `turn_timeout`. The session is resumed unless a fresh one is needed.
2. **Tamper guard** (`_ContractGuard`): the contract files are compared with
   the bytes saved at the start; any change is put back and the run ends
   `tampered`.
3. **Snapshot** `refs/contexer/<run>/<n>`; changed files are the diff against
   the previous state the agent started from.
4. **Agent failure**: a failed turn with no changes ends the run
   (`agent_error`, or `budget_exhausted` when the budget ran out).
5. **Prove**: start the app once (`open_app`), or restart with a reinstall if
   dependencies changed, or `ensure_running`. An app that does not start
   becomes an `error` attempt whose log goes into the repair prompt. Otherwise
   all checks run (target plus regression contracts) in
   `runs/<run>/attempt-<n>/`.
6. **Score** (`_score`): +1 per proven verified check of the target contract,
   −2 per proven refuted check of another contract (a regression costs double),
   −1,000,000 for an attempt where the app did not run.
7. **Keep the best**: a better-scoring usable attempt becomes the best; a
   worse one is reverted to the best (`shadow.restore`), reinstalling if the
   revert changes dependencies.
8. **Signatures** (`_signatures`): for each proven, not-verified check,
   SHA-1 (10 hex) of the verdict, the failed expectations with their actual
   values, the failed step and the first page error. If a signature survives
   a repair unchanged, or the attempt was reverted, the next repair starts a
   fresh agent session focused on that failure.
9. **Repair prompt** (`controller/prompts.py: repair_prompt`): the app-start
   error or reasons, a failure bundle per failing proven check (failed step,
   expected vs actual, up to 3 exceptions and 3 console errors, and when
   blocked up to 25 lines of what the page offered), the checks already
   passing (keep them passing), the last 25 server-log lines, a revert notice,
   and the repeated failures.

**A second coding model** (`[agent] escalate_model`, `escalate_after`). The
run starts on `[agent] model` and can switch once to a stronger one. The rule
is code (`graph/facts.py: escalation_due`), and no model is asked:

- `score` counts in the state, as `stalled`, the repair attempts in a row
  that did not raise the best score: the number keep-best compares in step 7.
  A repair that proved one more check sets it to 0; one that failed in the
  same way, moved the failure, was reverted or left the app not starting adds
  1. The first attempt is not a repair and is not counted. Checks approved
  again after a correction set it to 0, and the one repair a review asks for
  never reaches the count.
- `triage` then makes the decision itself when `stalled` has reached
  `escalate_after`, the run is still on the first model, and a fresh session
  is a legal move (a round and money are left): the move is `fresh_approach`
  with source `rules`, the Triage model is not called, and `escalated_at` is
  set to the next attempt. The reason is the line the run prints:
  "Switching the coding agent to M after N repairs that did not help".
- `diagnose` writes that turn's prompt as for any fresh session (the first
  instruction, then what the browser saw) with the Planner's brief after the
  instruction, and `coder_turn` runs it on the second adapter
  (`RunContext.coder`), a second instance of the same agent built with
  `escalate_model`. The files are the ones keep-best left. Every later turn,
  the review's repair too, uses that adapter and its sessions.
- Nothing else moves: the switch adds no round, the budgets are the same, and
  only a check replayed by code proves the work.

`Attempt.model` records the model of each attempt; `RunOutcome` keeps
`agent_model` (the first), `escalate_model` (the pair that was set) and
`escalated_at` (the first attempt built with the second model; null when the
run never switched). `escalated_at` is in the checkpointed state, so a resumed
run goes on with the model it had reached; a resume that is given no second
agent for such a run is refused. `cli/run_resources.py: escalation_agent`
builds the second adapter and refuses, before anything is spent and with exit
code 2, a setting that would do nothing: an adapter whose `sets_model` is
false (the scripted agent, whose `--model` is its turns file; Claude Code,
Codex and OpenCode all take a model), and an `escalate_model` equal to the
model the run starts on. The count is worked out in one place,
`escalate_after_for`, for `contexer run`, the issue build and `contexer
doctor`. `[agent] escalate_after` is unset (None) by default: the count is
then 2, lowered to the rounds minus 1 so the last round is the second
model's (one repair with the default 2 rounds). A count that was written is
kept as written and refused when it is not below the repair rounds; a run
with fewer than 2 rounds is refused whatever the count, since the second
model would never get a turn.

**Terminal states**: `succeeded`, `failed_checks`, `needs_human` (only
unverified checks, or the app did not start, after the last round),
`budget_exhausted`, `timed_out`, `tampered`, `agent_error`, `app_error`,
`cancelled`, `internal_error` (a fault in Contexer: the files are put back as
for a stopped run, and the traceback is kept in the run folder as `crash.txt`).

**What a pass does not know** (`graph/facts.py: _caveats`,
`RunOutcome.caveats`): `succeeded` means every check was proven in the
browser, and nothing more. When the review could not finish or run one of
the project's own commands, or the coding turn of the attempt that is handed
over was stopped at `turn_timeout` (`AgentTurn.status == "timeout"`), the run
still ends `succeeded` with exit code 0, and its reason goes on in plain
words: the project's tests are not known to pass, or the agent's work may be
unfinished. The terminal prints that last line with the warning mark instead
of the tick, and the same sentences are in `run.json` (`caveats`), the
report, the pull request body and the `end` event of `--json`. A stopped
turn whose checks failed and that a later repair turn completed is not said
again at the end.

**End state**: a successful run leaves the last attempt. Otherwise the best
attempt is restored; with no usable attempt the baseline comes back. A
tampered run restores the best attempt or the baseline. The project is never
left worse than it was found.

**Ctrl+C** (`on_exit`, registered first on the `ExitStack` so it runs after
the app has stopped): the agent's process tree is killed (or the OpenCode
session aborted), the unfinished work is snapshotted as
`refs/contexer/<run>/stopped`, the best attempt or the baseline is restored,
the evidence is written with the outcome `cancelled`, and the command exits
130. `contexer restore <run> --stopped` brings the unfinished work back.

**Implement prompt** (`implement_prompt`): the checks, not the agent's
judgement, decide when the work is done; the goal; the contract "executed
verbatim"; the other approved goals that must keep working; the project
summary; and the rules: smallest complete change using the exact names the
checks reference; do not start a dev server; do not install Playwright or
browsers or write end-to-end tests; do not touch `.contexer/`; do not commit,
push or rewrite history; no uncaught exceptions; reply with a short summary.

### The graph (`graph/`)

The loop is a LangGraph graph with a checkpoint after every node. With no
model configured it applies the fixed rules above and writes the plain
prompts; `tests/test_controller.py` pins what those produce.

- **Before anything is spent.** With `[auth]` configured, the sign-in flow
  is tried once before the first coding turn and before checks are
  drafted. If it does not work the run ends `needs_human` with nothing
  built: a coding agent cannot repair the person's test account. The
  first run behind a sign-in on a real app paid for three turns before
  this existed.
- **One budget.** `Budget.max_total_usd` (`[agents] max_usd`, `--max-usd`)
  covers the coding agent and Contexer's agents together. The engine tells
  the budget what the coding agent has spent; each turn is told what is
  left; a run that runs out ends `budget_exhausted` on its best attempt.
  Any limit that is reached, the token limit too, ends the run before the
  next coding turn. A call the provider did not price is priced from its
  tokens and the total is marked as an estimate: at `[agents]
  input_usd_per_mtok` and `output_usd_per_mtok` when the project sets
  them (for every model), else at the prices in the called model's own
  record, cached input at its cached price. `[agents]
  cached_input_usd_per_mtok` is the cached price for every model; with
  the pair and no cached rate, cached input is priced as input. Input
  written to a cache is priced at 1.25 times the input price on
  Anthropic (`budget.ANTHROPIC_CACHE_WRITE`) and as input elsewhere.
  Read and written tokens are inside LangChain's `input_tokens` for
  OpenAI and Anthropic, so `Budget.price` takes them out of the plain
  input and prices each token once. With neither, cost is unknown
  and is said as "unknown", never as $0.00. `contexer run`, `contexer
  test` and `contexer issue build` refuse a dollar limit they could not
  keep before anything is spent (`budget.unenforceable`): a model with no
  known price, or a coding agent that reports no cost (Codex, OpenCode)
  under `max_usd`. `contexer test` and `contexer issue build` read the
  same `[agents] max_usd` and rates (an issue build has no `--max-usd`
  flag, and says the refusal on the issue). Cached input: the
  Anthropic model marks the tools and the system prompt for caching, and
  OpenRouter is sent one `session_id` per model object (`llm/chat.py`).
  OpenAI and Azure cache by themselves from 1,024 identical leading
  tokens; they are sent a `prompt_cache_key`, which routes the requests
  that share it to one cache. `build_model` puts the project's part on
  the model (`project_cache_key`: a hash of the project's path), and
  `run_agent` sends the agent's own with each call (`agent_cache_key`:
  that, the agent's name and a hash of its system prompt), so the key is
  the same for an agent in a project on every run and never varies by
  run, step or time. A refused key is dropped like a refused effort
  (below). The trace line of a model call carries
  `gen_ai.usage.cache_creation.input_tokens` when the provider reports
  a write.
  A coding agent can overshoot within one turn: Claude Code
  checks its budget between its own steps, and one turn went from $2.42
  to $6.26 against a $5 limit.
- **A model per agent.** `[agents.<name>] model`, `provider` and
  `max_steps` for intent, planner, tester, challenger, triage, diagnoser
  and reviewer. An agent that is not named uses the default model.
  `contexer run` reads it for the five agents it runs and `contexer test`
  for its four (intent, tester, challenger, diagnoser); a model named on
  `contexer test --model` is for every agent of that run. A model that
  cannot be built, an unknown provider, and a provider with no model stop
  the command before it starts. Not wired yet: the issue flow, which runs
  every agent on the default model.
- **How hard a model thinks.** A reasoning model bills its thinking as
  output tokens. `[agents.<name>] effort` is `"low"`, `"medium"` or
  `"high"`, and `[agents] effort` is the default for every agent (the
  agent's own wins). Unset, nothing is sent. It is sent only to a model
  whose record says it is taken (`ModelCapabilities.reasoning_effort`,
  `llm/capabilities.py`), under the provider's own name (`llm/chat.py`):
  `reasoning_effort` to OpenAI and Azure, `reasoning.effort` to
  OpenRouter, `output_config.effort` to Anthropic. OpenRouter's model
  list says which models take it. For the other three it is a rule on
  the model's name, not a measurement: OpenAI's `o1`, `o3`, `o3-mini`,
  `o4-mini` and GPT from 5 on with no upper version (`gpt-5`,
  `gpt-5.4-mini`; not the chat, codex and pro variants; an Azure
  deployment counts when it is named after its model), and Claude Opus
  from 4.5, Sonnet from 4.6, Fable and Mythos from 5.2. Every other model and provider is
  sent nothing, and `contexer doctor` says so beside the agent. Measured:
  an Azure `gpt-5.4` deployment took `reasoning_effort` with a function
  tool on Chat Completions (2026-11-30). Reports say OpenAI's own API
  refuses that pair from GPT-5.4 on, which was not measured. So a refusal
  is made harmless: when a provider answers 400 and the message names the
  parameter, the model object drops the effort, repeats that one call and
  sends no effort again (`_drops_refused`, `llm/chat.py`; the same
  class drops a refused `prompt_cache_key`). The
  agent's transcript then carries `effort_refused` on its model lines.
  Any other error is raised as it came. A model named on
  `contexer test --model` runs every agent without the setting.
- **The estimate** (`crew/estimate.py`) is printed before a run: the most
  coding-agent turns and model calls it can make, from the caps in code.
  It is a ceiling, not a prediction.

```text
intent → approve → coder_turn → guard_snapshot → ensure_app → test → score ─ pass ─► review ─► finalize
   ▲        │           ▲  ▲                                            │               │
   │        │           │  └──────────── one repair, when code saw something ───────────┘
   │        │           │                                               │
   │   correction       │                                            triage ── stop ──► finalize
   └────────┴───────────┼──── correction ◄──────────────────────────────┤
                        │                                            ask_user
                        └────────────── diagnose ◄──────────────────────┘
```

Before the first turn, `approve` leads to `plan` and `plan` to `coder_turn`;
when there are other approved contracts and no baseline yet, `plan` leads to
`baseline` first. Checks approved again after work began go from `approve` straight to
`coder_turn`.

| Node | Does | Asks a model |
| --- | --- | --- |
| `intent` | Starts the app and reads what the page shows, then drafts checks from the goal, or redrafts them for a correction; saves the intent and an unapproved contract | The Intent agent, when a model is configured |
| `approve` | Waits for a person (`interrupt`) unless the contract is approved at the hash the state holds | No |
| `plan` | Before the first turn only: reads the project and adds a brief after the first instruction. Does nothing with no model, a spent budget or `--no-plan` | The Planner, when a model is configured |
| `baseline` | Once, before the first turn, when there are other approved contracts: replays their checks on the project as found and keeps which passed and which failed. A run resumed after it does not replay them again | No |
| `coder_turn` | One turn of the coding agent; before it, the wall-clock and budget limits | No |
| `guard_snapshot` | Restores the files that define done if the agent touched them (`tampered`), snapshots the work | No |
| `ensure_app` | Starts or refreshes the app | No |
| `test` | Replays every approved check in Chromium | No |
| `score` | Scores the attempt, reverts a worse one to the best, ends the run on a pass or when no round is left | No |
| `review` | Reads the diff of an attempt that passed: a scan, the project's own commands, the Reviewer. May ask for one repair; cannot fail the run | The Reviewer, the Prover and the Referee, when a model is configured |
| `triage` | Chooses the next move among the legal ones | Triage, when a model is configured; otherwise the 0.4 rules |
| `ask_user` | Waits for a person's answer to Triage's question | No |
| `diagnose` | Writes the repair prompt from the browser's evidence; adds the Diagnoser's brief as a marked lead | The Diagnoser, when a model is configured |
| `finalize` | Restores the best attempt, writes the evidence, settles the outcome | No |

- **State and context.** `state.py: LoopState` is plain data (ids, attempts,
  snapshot commits, the prompt, scores, decisions) and is all a later
  process needs. The browser, dev server, coding agent, snapshot repository
  and models are in `context.py: RunContext` and are built again on resume.
  Each attempt's `RunResult` is also written to
  `attempt-<n>/run-result.json`, because a resumed run needs the failures to
  write the next repair prompt.
- **Drafting looks at the app first.** Before the Intent agent is asked,
  the `intent` node starts the app, signs in when `[auth]` is configured,
  and passes it the roles, labels, placeholders and test ids of the page
  it lands on and of up to three pages the goal names by path
  (`/app/symptoms`), all marked as untrusted (`ui_snapshot`). Checks
  drafted without it name things the app does not have, and a coding agent
  told to make them pass renames the app to fit; a live run did exactly
  that. When nothing runs yet the checks are drafted from the goal alone.
  The page is read as it loads, so names that only exist after an action
  (the label a new task's checkbox gets) are still guessed. The approval
  then says that nothing could be started, and how to tell Contexer to
  start the app (`[app] start`, or the app's folder): code cannot tell an
  app the first turn will create from Contexer started in the wrong folder.
- **A check must observe what it describes.** Code decides which checks
  are hollow (`contract/coverage.py: hollow_checks`), and only a bare
  page load can be: one that expects only `no_errors` under a description
  that is not about the page loading or about errors, or every check
  being the same page load under different descriptions. A check with a
  step that acts on the page is never hollow, and a second smoke check of
  the same page load is dropped without being set aside. A hollow draft
  goes back to the Intent agent once with the invalid ones
  (`crew/intent.py`); what is still hollow, and what the agent lists as
  `not_checkable`, is kept in the contract as `unobservable`, shown apart
  from the checks before approval and named in the run's last line. When
  that list is not empty and no check is left but a page load without
  errors, the `intent` node ends the run before approval, and `approve`
  does the same for a contract written or approved earlier
  (`Contract.nothing_tests_the_goal`). `contexer test`, `contexer
  contract draft` and a run with no model for its own agents apply the
  same rule in their own words.
- **Routing.** `routing.py` holds every edge as a pure function of the
  state. A state with a terminal outcome goes to `finalize` from every node;
  a move that is not one of the five goes to `finalize`.
- **Who may say "succeeded".** Only `score`, on a gate decision of `pass`.
  `finalize` does not trust the state: `settle()` keeps `succeeded` only when
  `decide()` run again on the last attempt's recorded verdicts returns
  `pass`, and otherwise ends the run as `failed_checks`.
- **Review** (`crew/reviewer.py`). After an attempt passes, and before
  `finalize`, the diff from the baseline is read. Three sources, kept
  apart:
  - `prescan(diff)`, code only: a secret on an added line (known key
    formats, a private key, a mixed-case value of 16 or more characters
    assigned to a name like `api_key`, `token` or `secret`; the note says
    where and never repeats the value), an environment file in the
    change, `.only` or `skip` added in a test file, a deleted test file,
    more assertions removed than added in a test file, and `console.log`,
    `debugger` or `breakpoint()` added outside tests. Outside tests it
    also counts what was taken away: more `confirm(` calls removed than
    added in a file, and more validations removed than added (a
    `required`, a `minlength` or `maxlength`, a `pattern=`, a call to a
    function named like a validator, a `ValidationError` raised) in a
    code or markup file, unless the whole change adds as many as it
    removes. Each of these notes gives the count and the first three
    removed lines with their numbers in the old file.
  - `scope_notes`, code only: one low note listing the files the change
    edited or deleted whose path or name appears nowhere in the goal, the
    checks, the Planner's brief or the Diagnoser's leads. It is made only
    when the brief or a lead names a file that is in the project; a run
    without a Planner has no such note. Files the change created and lock
    files are not listed. The brief is written by a model, so the note
    stays low: it starts no repair and holds no pull request.
  - `dependency_notes` (`crew/dependencies.py`), code only: each package
    the change adds to `package.json`, a `requirements*.txt` or
    `pyproject.toml` is looked up on npm or PyPI with one GET request
    that carries the package's name and nothing else (5 s each, at most
    20 in a review). A name the registry does not have is a high note; a
    package first published in the last 30 days is a medium one, or a
    high one when its name is one edit from a much used package; an older
    package with such a name is a low one. About sixty much used names
    per registry are not looked up. Where a registry other than the public
    one is set, nothing is looked up for that ecosystem and a low note
    says so. It is looked for in the project (`.npmrc`, `pip.conf`, an
    index option in the requirements file, a uv or Poetry source) and for
    the person (`~/.npmrc` or the file `NPM_CONFIG_USERCONFIG` names,
    pip's user and system configuration files, and `npm_config_registry`,
    `PIP_INDEX_URL`, `PIP_EXTRA_INDEX_URL`). Only the lines that set a
    registry are read, and the note names the place, never the address.
    `[review] dependency_lookup = false` in `contexer.toml` turns the
    lookup off: no request, no note. A lookup that
    fails is a low note that says nothing was checked, and the registry
    is not asked again in that review. Packages from a path, a git
    address or a URL are not looked up.
  - `run_commands`, code only: the `test`, `lint`, `typecheck` and
    `type-check` scripts of the project's `package.json`, each once, with
    a time limit (600 s for each command, `[review] command_timeout`),
    `CI=1`, and an environment without any variable named like a
    credential. Nothing else is ever run. npm's placeholder test script is
    skipped, and when npm is missing or dependencies are declared but not
    installed the commands are not run. A command that fails is a medium
    note. One that does not finish in its time is stopped and proves
    nothing: it is a high note (`unfinished`), so a pull request stays a
    draft, and it starts no repair turn, because a slow suite is not the
    coding agent's to fix. Commands that could not be run are one low
    note. How each command ended, its seconds and its limit are kept in
    `run.json` (`commands`) and shown in the report. Files a command wrote
    are put back to the snapshot that passed.
  - the Reviewer agent, when a model is configured: `read_file`, `grep`
    and `list_changed_files`, all read-only. Its notes must name a file
    the diff touches, are capped at 500 characters and 20 notes, and
    repeat nothing the scan found.
  - the Prover (`ask_for_tests`), when the Reviewer left notes above
    low and the project has a `test` script: a second call that is
    given the notes (at most 8), the goal, the checks and the start of
    one of the project's own test files, and hands in a unit test and
    a quoted sentence for the notes it can. Code decides the rest
    (`crew/proofs.py`, `prove_notes`): the sentence has to be in the
    goal or in an approved check word for word, the file has to be a
    new test file inside the project, and the test has to assert
    something. Then `npm run test -- <file>` runs that one file (at
    most 3 for a review, 300 s each and never more than `[review]
    command_timeout`) and the file is taken out again.
    A run that failed on an assertion makes the note `backed`, so it
    may ask for the one repair, unless the Referee sets the test
    aside (`referee_tests`): one more call, with no tools, that is
    shown the goal, the checks, the quoted sentence, the test and
    what it printed, and not the note. It answers whether the goal's
    own words require what the test expects for its input. A test it
    does not call required, or says nothing about, is set aside and
    its note is advice again. The first test this was tried with on a
    real app failed as written and was wrong: it took a rule the goal
    states for two lab tests and applied it to a third. A test that
    passed, could not be loaded or did not finish leaves the note as
    advice too, and the report says which. After the repair the review runs the same
    text again (`settle_proofs`): a test that passes now is kept in
    the project and listed as a low note that says a model wrote it;
    one that still fails is dropped and its note stays open. A repair
    that breaks a check is undone as before, and the test goes with
    it. What code does not know: whether the test asserts what the
    quoted sentence means. That is why the test is shown in the
    repair prompt and named in the pull request.
    `[review] prove_notes = false` in `contexer.toml` turns all of
    this off.

  A note from the first two is `backed`: code saw it. A note from the
  model is advice and is never `backed`. When there is a backed note of
  medium or high severity, and a repair round, budget and time are left,
  the review asks the coding agent for **one** more turn
  (`MAX_REVIEW_REPAIRS`), in the session that did the work, with only the
  backed notes in the prompt. If that turn passes, it is reviewed again
  and the run ends. If it breaks a check, or the agent does not complete
  it, the files go back to the attempt that passed, the run ends
  `succeeded` on that attempt, and the notes stay in the report. So a
  review can ask for more, and it cannot take a pass away: `finalize`
  still recomputes the gate's decision on the attempt that stands.
  `RunSettings.review` (`contexer run --no-review`) turns the node off.
  Limits: a failing command is not run on the baseline, so the note says
  it may have failed before the change; only npm scripts are known.
- **Triage** (`crew/triage.py`). `legal_moves()` is code: no repair when no
  round or budget is left; no same-session repair after a revert; a
  rollback only when an earlier attempt is still the best; a question only
  when a person is at the terminal and has not been asked yet in this run.
  The model sees only the legal moves and answers with one and a one-line
  reason. Anything else (a move that is not legal now, a word that is not a
  move, a model error, a spent budget) is replaced by `rule_move()`, the 0.4
  rules, and what the model answered is kept in `rejected` and shown in the
  report. Triage has no tools.
- **Corrections.** A correction is text from the person about what done
  means. It is taken at the approval prompt, at Triage's question, from
  `--resume RUN --correct TEXT`, and from the controller's `corrections`
  callable before each turn and after each failed attempt. It goes to the
  Intent agent with the current checks; if the contract's hash changes it is
  saved unapproved and `approve` waits again. Checks that did not change keep
  the exact criterion that was approved. After a change, the next prompt
  restates the whole job in a fresh session, and the files that are there
  stay the fallback with a score any attempt that runs will beat.
- **Stopping.** Ctrl+C, or leaving a prompt, stops the app, kills the
  agent's process tree, snapshots the unfinished work as `stopped`, restores
  the best attempt or the baseline, writes the evidence as `cancelled` and
  exits 130.
- **Resuming** (`GraphController.resume`, `contexer run --resume RUN`). The
  checkpoint is `checkpoint.sqlite` in the run folder, written with
  `durability="sync"`. Resume refuses a run with no checkpoint (one made
  before 0.5.0, or a verification), reports a finished run without running anything, and refuses when a
  file that defines done differs from the hash in the state: those files are
  not in the snapshots, so a change made while the run was down was approved
  by nobody. Otherwise the files as they are are kept as
  `refs/contexer/<run>/before-resume`, the work tree is reset to the snapshot
  the next node expects, and the graph continues; a pending question is
  asked again.
- **Not built.** The Tester does not explore inside the loop: `test` replays
  approved checks only.

## 10. Snapshots

`checkpoint/shadow.py: ShadowRepo` is a private git repository at
`.contexer/shadow.git` whose work tree is the project:

- It works in folders that are not git repositories and never touches the
  user's `.git`, branches, index or stash (`GIT_DIR`/`GIT_WORK_TREE` are set
  per command; `GIT_INDEX_FILE` removed).
- Config: `core.autocrlf=false`, `core.safecrlf=false` (byte-exact),
  `core.longpaths=true`, `gc.auto=0`. `info/exclude`: `/.contexer/`,
  `node_modules/`, `.next/`, `.nuxt/`, `.svelte-kit/`, `.turbo/`, `.vercel/`,
  `.cache/`, `dist/`, `coverage/`, `.venv/`, `venv/`, `__pycache__/`, `*.log`.
  The project's own `.gitignore` files apply too, so `.env` is never
  snapshotted or restored.
- The work tree is the project folder, so the snapshot repository reads only
  the ignore files inside it. At each snapshot the person's own repository,
  when the project is in one, is asked what it ignores in the project folder
  (`_ignored_by_repository`: `ls-files --others --ignored --exclude-standard
  --directory` there, 60 seconds at most, with no program its settings name),
  and the answers join the frozen excludes. That covers a `.gitignore` above
  a project that is a folder of a larger repository, and `.git/info/exclude`.
  A folder is left out whole only when a rule names it (`check-ignore`); a
  folder that merely holds ignored files still takes the run's new files.
  The first time, what an earlier snapshot repository recorded of those
  paths is forgotten (`rm --cached`), not deleted.
- `snapshot(ref)`: `add --all`, `write-tree`, `commit-tree` (no parent), and
  `update-ref refs/contexer/<ref>`.
- `restore(commit)`: index the current state first (so files created since
  are known), then `read-tree -u --reset`: created files are removed, ignored
  files are left alone.
- `changed_paths` (`diff --name-only --no-renames`), `diff` (stat and patch,
  cut at 200,000 characters), `resolve(ref)`.
- `unsafe_work_tree` refuses a drive root or the home folder.
- Every git call passes `-c core.hooksPath=<null device>`, `core.fsmonitor=false`,
  `commit.gpgSign=false`, and diffs use `--no-ext-diff --no-textconv`: the folder is
  inside the project, so the coding agent can write to it, and nothing planted there
  (a hook, a setting that names a program) is started.

Refs per run: `<run>/0` (baseline), `<run>/<n>` (attempts), `<run>/stopped`,
`<run>/undo` (before a `contexer restore`), `<run>/before-resume`.

### Pruning (`contexer runs prune`, `cli/runs_cli.py: prune`)

Nothing else removes run folders or snapshots, and `gc.auto` is 0, so both
grow until a person prunes.

- **What goes.** Direct children of `.contexer/runs` that are plain folders
  named like a run id (`YYYYMMDD-HHMMSS-xxxx`), sorted by name, newest first
  as `contexer runs` lists them; the first `--keep N` (default 20, 0 allowed)
  stay. A symlink or a Windows junction is never entered and is left where it
  is, also when it is named like a run; a `runs` folder or a `.contexer` that
  is itself a link is refused. Other folders and files are left and named.
  Nothing outside `runs/` and `shadow.git` is opened for writing.
- **Unfinished runs are kept.** A run older than the newest N stays when it
  has `stopped.ref`, when its `run.json` ends in `cancelled` or
  `internal_error`, or when it has a checkpoint and no `run.json` (killed):
  `run --resume` can continue it, and its unfinished work exists only in its
  `stopped` snapshot. The output names it. `--include-unfinished` removes
  these too.
- **Lock.** The run lock is taken before the list is made and held until the
  last removal. When a run holds it, nothing is removed and the command
  exits 2 with the holder's name. `--dry-run`, and a call with no terminal
  and no `--yes`, remove nothing and so take no lock.
- **Asking.** The list (folder size, number of snapshots, outcome) is
  printed, then a yes/no question with "no" as the default. `--yes` skips
  the question. With no terminal and no `--yes` nothing is removed and the
  exit code is 2.
- **Removing.** The folder first (`shutil.rmtree`, which removes a link
  inside a run as a link; read-only files are made writable and retried; on
  Windows the `\\?\` path form lifts the 260-character limit), then
  `ShadowRepo.drop_run`, which deletes `refs/contexer/<run>/*` for exactly
  that run. A folder that could not be removed keeps its snapshots, and the
  exit code is 1.
- **Collecting.** `ShadowRepo.collect` runs `git gc --prune=now` with the
  same no-hook settings as every other call. `gc.recentObjectsHook` names a
  program that git starts while pruning and that no command-line setting
  turns off; one found in the snapshot repository's own config is removed
  first, and if it is still set (in the person's global config) nothing is
  collected and the command says so. The space freed is the run folders plus
  the difference in the size of `shadow.git`. Objects the index holds (the
  files as they were at the last snapshot) are not freed.
- **Not covered.** `contexer verify` and `contexer replay` do not take the
  run lock, so `--keep 0` during one of them removes the folder it is
  writing to. Snapshots whose run folder was deleted by hand are not found
  and stay.

## 11. Coding agent adapters

Two directions. Below, Contexer starts an agent headless and drives it. The
other way round, an agent a person is already working in calls Contexer:
`contexer mcp` (`integrations/mcp_server.py`) is a Model Context Protocol
server on stdio, built on the official `mcp` SDK. Its tools are
`contexer_checks`, `contexer_verify`, `contexer_probe`, `contexer_brief` and `contexer_status`,
each taking at most one optional string (`contract`, an id matched against
the project's contracts and never opened as a path). `contexer_verify` takes
the run lock, replays in a worker thread so the server keeps answering, and
returns the same expected-and-actual report a repair prompt carries. Nothing
in the module prints, because stdout carries the protocol. No tool writes
what defines done; `tests/test_mcp_server.py` drives the server with a real
client and holds that.

The server is something the agent may call. The stop hook is something it
cannot skip. `contexer init --agent claude-code|codex`
(`integrations/agent_setup.py`) adds one Stop hook to the agent's project
settings; the agent's harness then runs `contexer hook stop`
(`integrations/stop_hook.py`) each time the agent ends a turn. It takes the
run lock, replays the approved contracts with `integrations/replay.py` (the
code `contexer_verify` uses) and prints `{"decision": "block", "reason":
...}` while one fails. Its state is `.contexer/hook-state.json`: the
session, the blocks in a row (the stop goes through after `--max-blocks`,
three by default, with a message to the person), and a fingerprint of the
project's files (the snapshot repository's tree id) and approved contracts,
so nothing is replayed when nothing changed since a pass. It always exits
0, and an exception inside Contexer lets the stop through.

OpenCode has no hook that can refuse a stop, so `init --agent opencode`
copies a plugin into `.opencode/plugins/contexer.js` (OpenCode 1.4 loads
`{plugin,plugins}/*.{ts,js}` from a project's `.opencode/`; checked with
`opencode debug config` on 1.4.3). The plugin ships in the package as
`integrations/opencode_plugin.js`, a dependency-free ES module whose first
line marks it as Contexer's: a file there without that line is never
overwritten, and an older one of Contexer's is brought up to date. On
`session.idle` for a session with no `parentID` (a sub-agent's session has
one), it runs `contexer hook stop --agent opencode --dir <project>` with
`{"session_id", "cwd"}` on stdin. With `--agent opencode` the command prints
one object, always: `{"refuse": bool, "message": str, "gave_up": bool}`.
The decision is `answer_stop`'s, so the cap, the "nothing changed" skip and
a remembered `contexer_verify` pass hold unchanged. On `refuse` the plugin
sends `message` into the same session with `client.session.promptAsync`;
any other non-empty message (giving up, or Contexer failing) goes with
`noReply: true`, shown without a model turn. One check runs per session at
a time, the child is killed with its tree after 11 minutes, and nothing
thrown inside the plugin reaches OpenCode. `tests/js/opencode_plugin.test.mjs`
drives it with a fake client, run from `tests/test_opencode_plugin.py`
through `node`.

`init --agent` (`agent_setup.set_up`) does three things per agent, each in
the file that agent reads: the server (`.mcp.json`; a table appended to
`.codex/config.toml`, which is parsed to check and never rewritten;
`mcp.contexer` merged into `opencode.json`, which is created with its
`$schema` when missing, while an `opencode.jsonc` or a file with comments is
left alone and the block to add is printed), the hook (or OpenCode's
plugin), and the instructions (a skill at `.claude/skills/contexer/SKILL.md`,
or a block in `AGENTS.md` that starts with a marker so it is added once).

`agents/base.py: CodingAgentAdapter.run_turn(workdir, prompt, *, session_id,
timeout, budget_usd, on_progress, silence_timeout) -> AgentTurn` with `status`
(`completed`, `failed`, `timeout`, `budget_exceeded`, `cancelled`),
`session_id`, `summary`, `error`, `cost_usd`, `duration_seconds`,
`num_turns`, `tool_calls`, `tokens` (every token of the turn's model calls,
where the agent says), `files_touched`, `permission_denials`. The turn is
informational only. Process-based adapters track their running trees
(`_track`/`_untrack`); `stop()` kills them, and `close()` calls `stop()`.

**Progress during a turn** (`agents/base.py: Progress`, `TurnWatcher`,
`tell`). `on_progress` given a plain callback is told one line per tool
call, as it always was. Given a `TurnWatcher`, it is told each `Progress`
whole: a `tool` call with its tool and target and whether it is still
`running`, `busy` when the model has begun something that is not a call
yet, `idle` when what was running is over and the model is waited on
again, a `message` the agent wrote, `usage`, and the counts so far
(`files`, `tokens`, `cost_usd`; None where the agent's stream does not say,
never zero). What each adapter can say:

| Adapter | Calls | Said | Tokens | Known to be at work |
| --- | --- | --- | --- | --- |
| Claude Code | each `tool_use`, running until its `tool_result` | each text block | per message of the model as the stream has it; the whole turn from `result` | inside a tool call only: the stream has whole messages, so a model that is writing one sends nothing |
| Codex | commands and MCP calls from `item.started` to `item.completed`; edits when done | each `agent_message` | once, at `turn.completed` | inside a command or a tool call only |
| OpenCode | each tool part, running until it is `completed` or `error` | each text part when it has ended | per `step-finish` part | also while a thought, a message or a tool call's input has begun and not ended (the server stores a part at its start and at its end, not the words between) |

No adapter reports cost before its turn ends. The run turns this into
events (`graph/turn_events.py`, below under the run view).

**A turn in which the agent sends nothing** (`run_turn(silence_timeout=)`,
from `[agent] silence_timeout`, 240 s; 0 turns it off). `turn_timeout` ends
a turn however busy the agent is. This one is for a model that never
answers: seen on 2026-12-05, a session that received nothing for 904 s and
ended "Execution timed out after 900.0 seconds" with no word about the
model. The limit is handed to every adapter, and an adapter acts on it only
where it can tell a silent model from an agent at work:

- **OpenCode** ends the turn when the session has gained nothing from the
  agent for that long (no new part, no tool call that went on, no text) and
  nothing the agent began is unfinished (`_ToolWatch.follow`). A running
  tool call is not silence, however long the command takes; nor is a
  thought, a message or a tool call's input that has begun, because the
  server does not store the words in between. The session is aborted and
  the turn is `failed` with: "opencode/<model> sent nothing for 4m 00s, so
  the turn was stopped. The model may be rate-limited or not available: try
  another with --model, or run `contexer setup`." When the server said what
  is wrong, that takes the place of the guess ("OpenCode reported: Too Many
  Requests (retry 6)"): the provider's answer while the server retries a
  call (`GET /session/status`, type `retry`), or the error on the turn's
  message. The same text is added to a turn that reaches `turn_timeout`.
  A turn that changed nothing ends the run `agent_error` with that sentence
  as its reason; one that changed files is checked like any failed turn.
  What it cannot see: a model that began a part and then stopped, and a
  command that hangs. Those wait for `turn_timeout`. A model that thinks
  for longer than the limit without the server storing a thought is ended
  too: raise the limit for it, or set 0.
- **Claude Code and Codex** do not end a turn early. Their streams have
  whole messages and items, so a model that is writing a long file sends
  nothing for minutes, the same as one that is gone. The run shows the
  silence (`no answer from <model> for 2m 10s`) and `turn_timeout` ends the
  turn.

**Nothing OpenCode asks a person may wait for an answer**
(`opencode_agent.py: _for_a_run`, `_ToolWatch._refuse_what_is_asked`).
OpenCode can stop a tool call and ask whether it may go on, and the
server waits for the answer for as long as the turn lasts. Seen on
2026-12-05 on OpenCode 1.4.3: a model searched from the root of the drive
(`glob` with the path `/`), the server asked for `external_directory` with
the pattern `C:\*`, and the turn hung until Contexer's time limit. Three
layers:

1. *The configuration the server is started with.* What 1.4.3 asks about
   by default is refused (`agent/agent.ts`): `external_directory` and
   `doom_loop` become `deny`, and `read` denies `*.env.*` (OpenCode's code
   asks before it reads an env file; its documentation says it denies) and
   still allows `*.env.example`. `question`, the tool with which the model
   asks the person something, is always `deny`: `opencode serve` offers
   it, and its answer would not come either. In the person's own
   `OPENCODE_CONFIG_CONTENT` every `ask` becomes `deny` for the run, at any
   level: one word for all permissions, a permission's word, a rule by
   pattern, and an agent's own `permission`. What they allow or deny stays:
   `external_directory: "allow"` is kept, rules such as
   `{"~/shared/**": "allow"}` get `"*": "deny"` in front of them, and a
   rule of theirs for `*` leaves none of OpenCode's defaults to refuse.
2. *While a turn runs*, the watcher lists the session's pending requests
   at every look (`GET /permission?directory=`, every 2 s) and refuses each
   (`POST /permission/<id>/reply` with `{"reply": "reject", "message"}`).
   The message is what the model is told: with one the turn goes on, and a
   refusal without one ends the turn (`session/processor.ts`). The run
   says it once, as a line that stays: `! OpenCode asked to use C:\ outside
   the project: refused` (the `agent-notice` event). This is for what the
   first layer cannot see: an `ask` in an `opencode.json` of the person's,
   which the server reads itself. A failure of either call changes nothing
   for the turn.
3. *A turn that ends with a request still pending says so.* When a refusal
   failed or did not take, a turn that reaches `turn_timeout` ends "…
   OpenCode was waiting for a permission nobody could give:
   external_directory C:\*." And the silence rule treats such a call as not
   at work: after `silence_timeout` with nothing new the turn is ended with
   that as the reason, not "sent nothing".

Refusing one request also refuses the session's other pending requests,
without a reason, and that ends the turn (OpenCode's own behaviour). The
question tool's own requests (`GET /question`) are not read: the tool is
denied in the configuration.

| Adapter | How it runs |
| --- | --- |
| Claude Code (`claude_code.py`) | `claude -p --output-format stream-json --verbose --permission-mode acceptEdits` with an allowed-tools list (Read, Edit, MultiEdit, Write, Glob, Grep, LS, TodoWrite, package installs, `npx tsc`, `npm run build/lint`, `ls`, `git status/diff`) and denied tools (`Edit/MultiEdit/Write(.contexer/**)`, `git commit/push/reset/checkout`, `rm -rf`); `--max-budget-usd`, `--model`, `--resume <session>`. The prompt goes to stdin; NDJSON events are parsed for progress, cost and the final `result` |
| Codex (`codex_agent.py`) | `codex exec --json --skip-git-repo-check --sandbox workspace-write --config approval_policy="never" --config sandbox_workspace_write.network_access=true --cd <dir> [--model] -`, and `resume <thread_id> -` for repairs. Only `turn.completed` / `turn.failed` end a turn. Codex reports no cost, so `--budget` does not apply |
| OpenCode (`opencode_agent.py`) | Talks to `opencode serve` over HTTP (its own server on a free port for each run; `OPENCODE_SERVER_URL` names one to use instead), starting it if `/global/health` does not answer (60 s). A session per run; tool calls are polled every 2 s for progress. The server is started with `OPENCODE_CONFIG_CONTENT` carrying `permission.edit` rules that deny `.contexer/**` and rules that refuse whatever OpenCode would ask a person (above), added to any config the user passes (checked live on OpenCode 1.4.3; a shell command can still write there, which the tamper guard catches). On a timeout, a silence longer than `silence_timeout` or Ctrl+C the session is aborted. The model is chosen in `opencode_model.py`: the one that was named (`--model`, `[agent] model`, what setup saved, `OPENCODE_MODEL_ID` with `OPENCODE_MODEL_PROVIDER`), else Contexer's own provider and model when OpenCode knows the provider, else `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free` with an `OPENROUTER_API_KEY`. With none of these the adapter is not built (`NoCodingModel`) and `contexer run` is refused before anything is drafted: OpenCode's own free models answer nothing to a program, so there is no default behind them |
| Scripted (`scripted.py`) | Applies queued file writes per turn (`None` deletes). `--agent scripted --model turns.json` reads them from a JSON list; used by tests and to try a setup without a model |

Claude Code and Codex run in a worker thread; on cancellation the tree is
killed so the thread (and Python's executor shutdown) does not wait for the
turn. Agent processes get the user's environment minus a parent Claude
session's plumbing and minus every repository token (`GITHUB_TOKEN`,
`GH_TOKEN`, `CONTEXER_GITHUB_TOKEN`, `ACTIONS_RUNTIME_TOKEN`,
`ACTIONS_ID_TOKEN_REQUEST_*`), with `CI=1`.

Agent choice (`cli/run_cli.py: choose_agent`): `--agent`, then `[agent] name`
if set in `contexer.toml`, then `CONTEXER_AGENT` (from `contexer setup`),
then `claude-code`. The model: `--model`, then `[agent] model`, then
`CONTEXER_AGENT_MODEL` when it was saved for that agent.

## 12. Models and bring your own key

### Provider catalog (`llm/catalog.py`)

`ProviderSpec(id, label, key_env, keys_url, protocol, base_url,
default_model, opencode_id, native_agent, local, note)`:

| Id | Key variable | Base URL | Default model | Native agent |
| --- | --- | --- | --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` | openrouter.ai/api/v1 | `nvidia/nemotron-3-ultra-550b-a55b:free` | — |
| `anthropic` | `ANTHROPIC_API_KEY` | api.anthropic.com/v1 (Anthropic protocol) | `claude-opus-5-5` | Claude Code |
| `openai` | `OPENAI_API_KEY` | api.openai.com/v1 | `gpt-5` | Codex |
| `azure` | `AZURE_OPENAI_API_KEY` | your own, from `AZURE_OPENAI_ENDPOINT` (Azure AI Foundry; the model is your deployment name; OpenCode is told the deployment when Contexer starts it) | — | — |
| `google` | `GEMINI_API_KEY` | generativelanguage.googleapis.com/v1beta/openai | — | — |
| `groq` | `GROQ_API_KEY` | api.groq.com/openai/v1 | — | — |
| `deepseek` | `DEEPSEEK_API_KEY` | api.deepseek.com | — | — |
| `mistral` | `MISTRAL_API_KEY` | api.mistral.ai/v1 | — | — |
| `togetherai` | `TOGETHER_API_KEY` | api.together.xyz/v1 | — | — |
| `xai` | `XAI_API_KEY` | api.x.ai/v1 | — | — |
| `fireworks-ai` | `FIREWORKS_API_KEY` | api.fireworks.ai/inference/v1 | — | — |
| `cerebras` | `CEREBRAS_API_KEY` | api.cerebras.ai/v1 | — | — |
| `nvidia` | `NVIDIA_API_KEY` | integrate.api.nvidia.com/v1 | — | — |
| `ollama` | `OLLAMA_API_KEY` | localhost:11434/v1 (local, no key needed) | — | — |
| `claude-code` | none: the `claude` CLI's own login | none: one `claude -p` per call, tools off (`llm/agent_cli.py`) | `default` (the model Claude Code is set to) | Claude Code |
| `custom` | `CONTEXER_CUSTOM_API_KEY` | `--base-url` | — | — |

Providers without a native agent build through OpenCode as
`<opencode_id>/<model>` (`ProviderSpec.opencode_model`). `contexer setup`
saves that id for OpenCode, and a run with no coding model saved or named
works it out by the same rule from Contexer's own provider and model
(`agents/opencode_model.py`), so the two cannot disagree.

### Clients

- `llm/openrouter.py: OpenAICompatibleProvider` (the `openai` SDK) serves every
  OpenAI-protocol provider (`for_spec`). It reports the model that actually
  answered (`response.model`). Errors map to `LLMAuthenticationError` (401,
  bad key), `LLMRateLimitError` (429, quota, credits),
  `LLMModelUnavailableError` (404), `LLMNetworkError` and `LLMError`, with the
  key scrubbed from messages.
- `OpenRouterProvider`: when the model is the default, the request carries
  `extra_body={"models": [default, "openrouter/free"]}` so OpenRouter falls
  back to its free router; a model the user picked is used as given.
- `llm/anthropic.py`: plain `httpx` to `/v1/messages` (`anthropic-version:
  2023-06-01`, 16,000 max tokens, 300 s), no tool calling.

### Chat models with tools (`llm/chat.py`)

The drafting clients above cannot call tools. The agents use LangChain chat
models built from the same catalog:

- `resolve_model(provider, model, config)` gives the model, key and endpoint
  with the factory's rules (below), and refuses a provider with no key or no
  model instead of guessing.
- `chat_model(provider, model)`: `ChatAnthropic` for the Anthropic protocol;
  for every other provider one class, `ChatOpenAI`, on Chat Completions with
  the provider's base URL. OpenAI and Azure get `max_completion_tokens`
  (Azure's models refuse the old name); every other provider gets
  `max_tokens`. An Azure endpoint is recognised by its host even under the
  `custom` provider, and is accepted however it was pasted: the resource
  URL or the full URL of one API (`.../openai/v1/responses`) both become
  `.../openai/v1`. OpenRouter keeps its
  attribution headers and, for the default model, its free fallback list.
  Every OpenRouter request carries `provider.require_parameters: true`, so
  it is routed only to a provider that takes every parameter sent (`tools`
  among them).
  Building a model makes no network call, and LangChain is imported only then.
- `llm/capabilities.py: ModelCapabilities` is the record per model: context
  window, native tool calling, parallel calls, strict schemas, vision, and
  the input, output and cached-input price. Each fact carries its source:
  `catalogue` (the provider's model list; OpenRouter publishes all of it),
  `measured` (the model is in `catalog.MEASURED_MODELS`, today `gpt-5.4`
  for tool calling only, or `contexer setup` made one real tool call with
  `check_tool_calling` and saved the answer in `~/.contexer/models.json`),
  or `assumed` (nobody says: the agents' expectation, or "not known" for
  the window and the prices). `model_capabilities(provider, model)` builds
  it with one read of the model list and no model request. `contexer
  doctor` prints every row with its source, `contexer setup` prints it
  after saving, and `build_model` keeps it so `capabilities_of(model)`
  returns it for the chat model an agent runs on. `crew/base.py` reads two
  facts from it: native tool calling (whether a call returned as text is
  run) and the context window (when old tool results are dropped).
- `supports_tools(provider, model)`: True, False or None (nobody says),
  taken from that record.
- A model that cannot call tools gives a `ToolCallingError` that names it:
  from `require_tools` when the record says so (catalogue or measured), from
  `tool_calling_error` when the API refuses the request, and from
  `check_tool_calling` (one real tool call and its result, used by
  `contexer setup` and the live test) when the model answers without
  calling the tool. `contexer test` stops on it; `contexer run` says it
  and goes on with fixed rules and no agents.

### The agent loop (`crew/base.py`)

`run_agent(spec, model, tools, user_input, *, run_dir) -> AgentResult` runs
one agent. `AgentSpec` holds its name, system prompt, output schema (a
pydantic model) and limits: `max_steps` (30), `timeout` (600 s) and
`max_output_tokens` (4,096).

- The model gets the agent's tools plus `submit`, whose arguments are the
  output schema. Calling `submit` with a valid answer ends the run. An answer
  written as JSON text is accepted too.
- Each tool is sent as a function description with strict arguments
  (`wire_schema`, `llm/structured.py: strict_parameters`): at every depth no
  extra properties, every field required, and a field that has a default
  may be null. The tool's own schema keeps its defaults: a null for a field
  that does not take null is read as "left out" (`_given`), and a field
  left out altogether is still accepted. The `strict` flag of the function
  is not sent, so no provider is asked to enforce the schema. The loop
  does not need several calls in one reply; it runs however many arrive.
- An answer that does not fit the schema goes back to the model with what was
  wrong, at most twice (`MAX_CORRECTIONS`).
- Tool calls in one reply run in order. A tool that raises, an unknown tool
  and bad arguments all become an error result the model can read; none ends
  the run. Results longer than 20,000 characters are cut.
- The arguments of a call are checked against the tool's schema before the
  tool runs. A call that does not fit gets the problem and the tool's
  required fields as its result. The next call of that tool that runs
  without an error is counted in `AgentResult.repaired_calls`.
- A tool call a server returned as text (`_text_call`,
  `llm/structured.py: parse_printed_call`) is run as that call when the
  model's record does not say, from a catalogue or a measurement, that it
  calls tools natively. The text must be exactly one call of one of the
  agent's own tools: a Hermes `<tool_call>` block, a `<function=name>` block
  or a Harmony `to=functions.name` message that ends the reply, or bare
  JSON, a fenced JSON block or a Gemma `tool_code` block that is the whole
  reply. It then passes the same limits, schema check and masking as any
  call, and is counted in `AgentResult.text_fallback_calls`. `submit` is
  never read from text this way, nor is a reply that was cut off or that
  carries the `<untrusted>` marker. Anything else that looks like a call is
  sent back with a correction, as before.
- Before each model call the conversation is sized: the larger of its
  characters divided by 3, and the tokens the provider counted for the last
  request plus the characters added since. Past 60% (`CONTEXT_SHARE`) of the
  model's context window, the content of old tool results is replaced by a
  one-line note under the same call id (`_drop_old_results`). Only results
  of calls that worked and are longer than 400 characters are replaced. The
  last three of those and the newest result of each tool are kept; the
  task, the model's own replies and calls, corrections and error results
  are never changed. A model whose record states no window is taken to have
  128,000 tokens (`ASSUMED_CONTEXT_WINDOW`), so a model with a smaller
  window that no catalogue states is not protected. The count is
  `AgentResult.dropped_results`, and the transcript gets a `dropped` line;
  its `tool` lines still hold every result in full.
- A clearing changes messages a provider has cached, so the request after
  it is not read from the cache. Every result the rules allow goes in the
  one step, and the next clearing is many steps away: a 40-step run on a
  32,000-token window with 5,700-character results is cleared 5 times.
  When what is never dropped leaves the conversation over 35%
  (`CLEARED_SHARE`) of the window after a clearing (a long task, say), the
  next one waits until the conversation has grown by 25% of the window
  again, and happens at 80% (`CONTEXT_CEILING`) at the latest; before, such
  a run dropped one result at every step. Each clearing is a `cleared` line
  in `trace.jsonl` with the agent, the step, the results replaced, the
  estimated tokens before and after, and the size the next one waits for
  (`contexer.cleared.*`); the transcript's `dropped` line has the same
  numbers. Not covered: when the last three results alone fill 60% of the
  window (20,000-character results on a 32,000-token window), every step
  still replaces one result.
- The last step is for the answer (`_last_step`). Before the last model
  call `max_steps` allows, an agent that has tools is sent one more message,
  after the results of the step before: this is its last step, and it is to
  call `submit` now with what it has. That call offers `submit` and no other
  tool. No tool choice is forced, since not every provider takes one. The
  transcript gets a `last_step` line with the step, the tools offered and
  the message. The call keeps the cache key, the effort and the output
  limit; its tools differ from the steps before, so a provider that caches
  by prefix reads that one request in full. An agent that hands in earlier
  never sees the message, and an agent whose only tool is `submit` is never
  sent it. A model that still does not hand in ends the run as `step_limit`.
- `AgentResult.status`: `ok`, `step_limit`, `timeout`, `invalid_output`,
  `model_error`. It also carries the steps (model calls), tool calls, tokens
  in and out, the duration, and the cost when the provider reports one
  (OpenRouter's `usage.cost`); otherwise the cost is `None`, never a guess.
- The output is the agent's opinion. Nothing in `crew/` can mark a result as
  proven.

**Transcript** (`crew/transcript.py`): each run appends to
`runs/<run-id>/agents/<name>.jsonl`. A `start` line (model, input, tools,
limits), then one `model` line per model call (step, seconds, tokens in and
out, cost, text, tool calls, or the error) and one `tool` line per tool call
(name, arguments, status, whether it was a repaired call, whether it was
read from text, result, seconds), a `last_step` line when the agent was told
its last step had come (above),
then an `end` line (status, totals, the output).

**Trace** (`crew/transcript.py: Trace`): `runs/<run-id>/trace.jsonl` is one
file for the whole run. Its first line names the version of OpenTelemetry's
semantic conventions it follows. The engine writes every run event as the
line `--json` prints (`graph/engine.py: _context`). Every agent writes one
`model` line per model call (agent, provider, requested and answering model,
tokens in, out and read from cache, finish reason, seconds, cost and whether
it is an estimate) and one `tool` line per tool call (name, `ok`, `repaired`,
`text-fallback` or `failed`, seconds), under `gen_ai.*` names, with `contexer.*` for what the
conventions do not name. An agent also writes a `cleared` line each time it
replaces old tool results (above); the OTLP export leaves that line out. It holds no prompt, reply, tool argument or tool
result; those are in the agent's transcript under the same agent and step.
Every line is masked. `run.json` gets each agent's count of repaired calls
from this file when the run ends.

**Usage per agent** (`evidence/test_report.py: AgentUsage`): `run.json`
(`contexer run`) and `result.json` (`contexer test`) hold one row per agent:
steps, tokens in and out, `tokens_cached` (the part of the input the provider
read from its cache; 0 also when it did not say), cost, and `model`, the model
the agent called as it was asked for. An agent that called more than one
model in a run has the last one there; the trace has every call. Each agent's
result carries the numbers out of `run_agent` and `AgentUsage.add` sums them.
`run.json` also has `agent_model`, the model the coding agent was told to use
(`--model`, `[agent] model`, `CONTEXER_AGENT_MODEL`); null when it ran on its
own default, which Contexer does not know. A file written before these fields
loads with 0 and null. `contexer runs --stats` shows the agents' tokens with
the cached share of the input, added up from `run.json`; `--by model` shows
the same share per model, added up from the trace. Both count the same
replies, so they agree for a run that has both files.

**Masking** (`crew/transcript.py: Masker`): one masker is used in five
places.

- Every prompt for the coding agent (the first instruction, a repair, a
  restated job) is masked in `coder_turn` before it is handed over
  (`controller/prompts.py: masked_for_agent`), and that same text is kept
  as `attempt-<n>/prompt.md`. A prompt with no secret in it is sent as
  code wrote it. A password that is also an ordinary word is replaced
  wherever the word stands, in the rules and the checks too.

- The task an agent is given and every tool result are masked before the
  model is sent them (`crew/base.py`), and so is every line of the transcript.
- What the app prints is masked line by line as the dev server's output is
  recorded (`appserver/devserver.py: _record`), before it is kept in memory or
  written to `server.log`. `result.json`, the report, the repair prompt, the
  Diagnoser's task and `contexer mcp`'s verdict all read the log from there.
- The prompt of check drafting without tools (`workflow/criteria.py`) is
  masked before it is sent.

What it replaces is exactly this, and nothing else:

1. the values the caller names: what the `[auth]` sign-in types into a field
   that looks like a password, a token or a one-time code, or takes from a
   `${NAME}` whose name does (`browser/tools.py: credential_secrets`). They
   are named for the agents of `contexer run` (`graph/context.py:
   RunContext.secrets`), of `contexer test` and of `contexer issue draft`,
   for check drafting without tools and for the server log. The benchmark
   (`bench/`) names them for its Tester only. The email or user name of the
   test account is never masked: an agent may need to see it;
2. the exact values of the provider keys Contexer knows by variable name
   (the `key_env` of every provider in `llm/catalog.py`) and of
   `CONTEXER_GITHUB_TOKEN`, `GITHUB_TOKEN`, `GH_TOKEN`, `CODEX_API_KEY`,
   `LANGFUSE_SECRET_KEY` and `LANGFUSE_PUBLIC_KEY`, when they are set and at
   least six characters long;
3. three key shapes, where a word starts: `sk-or-v1-...`, `sk-...` followed
   by twenty or more key characters, and `AIza...` (Google). `sk-` in the
   middle of a word (`task-remaining-count-label-wide`) is a name, and is
   left as it is.

Anything else passes unchanged: the app's own secrets under other variable
names (`DATABASE_URL`, `STRIPE_SECRET_KEY`, a session secret), keys of other
shapes (AWS, GitHub `ghp_...`, a JWT), and a secret that is encoded, split
over two lines or cut by a length limit. An app that prints such a value, or
a file that holds one and is read by an agent, sends it to the model
provider. Keep those out of the test environment's output, and use a
dedicated test account.

**Tracing**: with `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set and the
`tracing` extra installed, `tracing_callbacks()` attaches Langfuse's LangChain
handler to every model call. With them unset, `langfuse` is not imported.

### The Tester and `contexer test` (`browser/`, `crew/tester.py`, `cli/test_cli.py`)

```mermaid
flowchart LR
    intent["Intent, in words"] --> tester["Tester agent<br/>crew/tester.py"]
    tester -- "browser tools" --> page[("One page on the running app<br/>browser/tools.py")]
    page -- "every action a Step,<br/>every expect an observation" --> rec["Recorder"]
    tester -- "record_finding(e3)" --> findings["Findings<br/>(claims)"]
    rec --> findings
    findings --> freeze["freeze → Check<br/>browser/freeze.py"]
    freeze --> replay["CheckRunner, fresh browser, twice"]
    replay --> shown["Confirmed bugs and working behaviours"]
    replay --> dropped["unconfirmed.json"]
```

- **Browser tools.** `BrowserSession` holds one Chromium page on the app,
  with the project's signed-in state. The tools are `snapshot`, the step
  verbs (`click`, `fill`, `press`, `select`, `check`, `uncheck`, `hover`,
  `goto`), `expect`, `read_errors` (uncaught exceptions, console errors,
  requests that failed or answered 400+), `screenshot` and `reset` (a fresh
  context, the `[app] reset` command if there is one, optionally signed
  out). Targets are validated by `Locator`; actions run through
  `CheckRunner._perform` and expectations through `CheckRunner._evaluate`,
  the code a replay uses. A tool never raises: a problem is text starting
  with `Error:`, with the page's snapshot when a target matched nothing.
  Only actions that happened are recorded.
- **Recorder.** Steps since the page was last fresh, and an `Observation`
  per `expect` (id `e1`, `e2`..., the steps so far, the expectation, pass or
  fail, what the page showed, whether it was signed out).
- **Tester.** `run_tester(intent, model, browser, ...)` runs in `run_agent`
  with the browser tools and `record_finding(kind, title, observation, ...)`.
  The model gets the intent, the current snapshot and the descriptions of
  the approved checks. A finding is refused when the observation does not
  exist, when a `bug` points at a pass or a `works` at a fail, or when the
  observation was already reported. Default 40 steps, 900 s. Whatever ends
  the run, the findings recorded so far are returned.
- **Freeze and replay.** `freeze(finding)` is the recorded steps plus the one
  expectation. `replay_findings` runs every check `DEFAULT_REPEATS` (2)
  times with the project's sign-in and reset. Confirmed: a `bug` whose check
  is refuted every time, a `works` whose check passes every time.
  Unconfirmed, with the reason: the other answer, a step that could not act,
  or replays that disagreed. `draft_contract` turns the confirmed checks into
  an unapproved contract; the checks of confirmed bugs fail today and are
  the acceptance checks for the fix.
- **`contexer test`.** Builds the model (`--provider`/`--model`, else the
  drafting model's choice; a model its provider lists without tools is
  refused), starts the app, signs in, runs the Tester, replays, and writes
  `result.json`, `report.html`, `agents/<agent>.jsonl`, `replay/` screenshots,
  `draft-contract.json`, `fix-prompt.md` and `unconfirmed.json` in the run folder. `--save`
  also stores the draft among the project's contracts. Outcomes and exit
  codes: `no_bugs` 0, `bugs` 1, `could_not_test` 2 (no model, or the model
  failed before any bug was confirmed), `error` 3 (the app did not start,
  sign-in failed, Chromium missing), 130 after Ctrl+C.
- **When the app said why.** A failed `expect` records the page's visible
  `role=alert` messages. A bug whose observation has such a message is not
  asserted as a bug: the app most likely refused something on purpose and
  said so. This is decided by code, with no model; the finding is listed
  with the message (`explained` in `result.json`) for the person to judge,
  and it is not challenged, diagnosed or saved as a check. It was added
  after two model-judgement layers (the Tester seeing the message, then the
  Challenger) each let the same false alarm through on a held-out app.
- **Challenger** (`crew/challenger.py`). Replay proves that a finding's steps
  end with its expectation not holding; it cannot tell whose fault that is.
  After replay, one model call reviews the confirmed bugs against the
  intent, the steps and what the app was showing (a failed `expect` records
  the page's visible `role=alert` messages). A finding is set aside only
  with a `tester_error` verdict and a reason; a verdict on a finding that
  does not exist, any other verdict, a model error or a spent budget leave
  every finding standing. Set-aside findings are printed and stored in
  `result.json` (`set_aside`), not saved as checks, and not diagnosed.
- **Intent** (`intent/store.py`, `crew/intent.py`). A feature's intent is a
  Markdown file a person can edit: the goal, the behaviours derived from it,
  dated corrections, and assumptions taken without asking. `as_text()` is
  what the agents read; corrections are marked as overriding the rest.
  `run_intent` gives the Intent agent the goal, the stored intent, the
  project summary and the page, and takes back behaviours, draft checks and
  questions. Code keeps these rules: a correction is written into the intent
  before the model is called; a question without two different readings is
  dropped and at most 3 are kept; with `assume` the first reading is
  recorded as an assumption instead of asked; each draft check is validated
  by `workflow/criteria.py: _parse_check`, sent back once when invalid, then
  dropped and reported; after a correction only the checks the agent names
  are replaced or removed, and a check a replay confirmed cannot be removed.
  The tamper guard (`controller/run.py`) covers `intent/` as well as
  `contracts/`.
- **Diagnoser** (`crew/diagnoser.py`). `fix_prompt(failures, brief)` writes
  the prompt a person pastes into a coding agent. Everything under "What is
  wrong" (the steps, each failed expectation with what the browser saw, the
  uncaught exceptions) is inserted by code from the `CheckResult`, word for
  word, and is the same text with or without a brief. `diagnose` runs the
  agent with `read_file` and `grep`, both read-only, confined to the project
  and closed to `.contexer/`, `.git/`, dependencies, `.aws/`, `.ssh/` and files that hold
  credentials by name (`.env`, `*.env`, `.npmrc`, `.netrc`, `*.pem`, `*.key`, `id_rsa`...).
  `grep` resolves every file first, so a link or a junction cannot lead out of the project
  or into a closed folder. It searches for the literal text; a regular expression,
  when the model asks for one, runs in a separate process. One search has two seconds
  for the walk and the matching, then is stopped and says so. Its
  `RepairBrief` adds the likely cause (labelled a hypothesis), the files,
  the instruction and what must keep working. With no brief the prompt is
  still complete. In a run, each lead is kept in the state (`leads`), and the next
  diagnosis is shown every earlier lead with the files the attempt after it changed
  and the checks that then passed, broke or kept failing (`graph/nodes.py: _tried`);
  the prompt tells the Diagnoser to say when its lead repeats one of them. Nothing in
  code compares the leads.
- **Planner** (`crew/planner.py`). Runs once before the first coding turn,
  in the `plan` node, with the Diagnoser's two tools and nothing else. It
  is given the goal, the approved checks as `format_contract` prints them,
  the goals of earlier contracts and the project summary (marked
  untrusted), and returns a `TaskBrief`: files to change, files to read
  first, what is already there to reuse, the order of work, the edge cases
  the checks imply, and what must not change. `validated_task_brief`
  passes both file lists through `diagnoser.py: existing_files`, the same
  check the `RepairBrief` gets: a path that is absolute, leaves the
  project, is not a file that exists, is under `.contexer/` or another
  closed folder, or holds credentials by name is dropped. Every other item
  is cut to one line of 300 characters, eight per list. `prompts.py:
  with_brief` puts the brief after the instruction, under a note that a
  model wrote it and that the checks and the rules decide. The instruction
  itself (`implement_prompt`: goal, checks, rules) is the same bytes with
  or without a brief. With no model, a spent budget, `RunSettings.plan`
  off (`contexer run --no-plan`), a Planner that fails or answers in the
  wrong shape, or a brief with nothing left after the check, the
  instruction goes out exactly as before. The state keeps the brief and
  the approved hash it was made for, so a correction that changes no check
  does not pay for a second one; changed checks are planned again. Its
  model calls go through the run's `Budget` and into the `agents` rows and
  the estimate like every other agent's. Limits: the brief is only in the
  first instruction, not in a repair or a restated job; a file the change
  must create cannot be in the file lists; `contexer mcp`'s
  `contexer_brief` still returns the instruction without a brief; the
  seeded-bug benchmark runs with the Planner off.
- **Context from where the task came from** (`crew/context_sources.py`,
  `graph/context.py: RunContext.sources`). Besides the goal, the Planner
  and the Reviewer are given three sources, and the Intent agent the
  first: the comments on the issue the goal came from
  (`github/issues.py: read_discussion`; only from people with write
  access, the newest 20, 1,500 characters each, the others counted and
  left out; bots, Contexer's own comments and `/contexer` commands are
  skipped); `AGENTS.md`, `CLAUDE.md` and `CONTRIBUTING.md` from the
  project's root (6,000 characters each), read from the snapshot taken
  before the coding agent's first turn (`ShadowRepo.read_file`), so what
  the agent writes into them during the run is not read; and the stored
  intent, when it holds more than the goal. Each goes through
  `visible_text`, is capped, and is quoted in `<untrusted>` under a fixed
  line that says it cannot change the checks, the rules or what the agent
  hands in. Each kind is read once per process, and the run prints
  `Context read: ...` with what was cut or left out. The Planner's brief
  has a `conventions` list and the Reviewer a note category `convention`;
  code keeps either only when the quoted line is found in one of the
  instruction files (`stated_in`: the same words, spacing and case
  aside), and adds the file's name. A convention note is never `backed`
  and is lowered from high to medium, so it cannot start a repair or hold
  a pull request. Limits: only the three file names at the root are
  read; a line the file states is passed on whatever it says (the coding
  agent reads the same file itself); when GitHub cannot be asked, the run
  says so and goes on without the comments; `contexer issue draft` gives
  its Intent agent the same comments, filtered and quoted the same way
  (`cli/issue_cli.py: _discussion`); the Diagnoser, the Tester and Triage are not given these sources.
- **A diff that is too long** (`checkpoint/shadow.py: cut_diff`). The
  Diagnoser's diff (12,000 characters), the Reviewer's (30,000) and
  `ShadowRepo.diff` itself (200,000) are cut by file, not at a character
  count: first the files whose path or file name appears in the failed
  steps, the page's errors or the server log (the Diagnoser only), then
  the rest from the smallest up, each whole. A named file that does not
  fit is shown in part. The last line names what was left out or cut
  short (20 names, then a count). A diff that fits is not reordered.
- **Skills** (`skills/store.py`). When it submits, the Tester may propose up
  to 3 skills about operating the app. `SkillStore.save` refuses one that
  contains a configured secret or anything shaped like an API key. Before a
  run, the skills whose name or description shares a meaningful word with
  the intent (at most 5) are added to the Tester's task as advice. On load
  at most 30 files are read, 8,000 bytes of each, with the description and
  the body capped as on save; a file that is not UTF-8 is read with the
  bytes that do not decode replaced. During `contexer run` the tamper guard
  puts back a skill file that was changed, added or deleted.
- **One run of `contexer test`.** Intent agent (questions asked once when a
  person is at the terminal and `--yes` is not given), Tester, replay,
  then for confirmed bugs the Diagnoser and `fix-prompt.md`. The intent and
  the confirmed checks are saved in `.contexer/intent/`. `--again` replays
  the saved confirmed checks with no model: if any fails it prints which,
  rebuilds the prompt from the facts and stops without building a model; if
  all pass it goes on to explore. `--correct "..."` records a correction
  through the Intent agent and tests again. `--copy` puts the prompt on the
  clipboard.
- **Ctrl+C.** asyncio cancels Playwright's own tasks with ours, and a close
  then waits for an answer that never comes. `BrowserSession.close` bounds
  the wait (5 s, 1 s when interrupted) and leaves the close behind; the
  driver exits with the event loop and takes Chromium with it. The app's
  server is stopped by `open_app`.

### Guardrails

The rule is to assume the model is compromised: a page, a file or a saved
skill can carry text written to steer it. Each guardrail is a property of
the code and has a test in which a scripted model does what an attacker
wants (`tests/test_guardrails.py`). The plan is in
[agentic/hardening.md](agentic/hardening.md).

| A steered agent tries to | What stops it |
| --- | --- |
| Report a bug that is not there | `browser/freeze.py`: a finding that does not reproduce on replay is never shown. `crew/challenger.py`: a second look at each confirmed bug can set it aside as the tester's doing (the steps skipped a condition the intent states, or the app said why it refused); it can only remove, needs a reason, and what it removes is listed with that reason |
| Spend without limit | `crew/budget.py`: one `Budget` per run, shared by every agent, checked before each model call (`[limits] tokens`, `--max-tokens`, default 1,500,000). At most 25 tool calls run from one reply, and the same call four times in a row is refused |
| A replayed check leaves the app | `verification/runner.py`: a `goto` to another site is refused, and so is an address with a backslash, a control character, a user name or `${NAME}` in it (a browser and Python do not read every address alike). A check stops at the first step after the page has left the app's origin; the `[auth]` sign-in may pass through another site. `[auth]` cannot name a repository token, a model key or a tracing key |
| Leave the app and act elsewhere | `browser/tools.py`: `goto` to another origin is refused; an action that leaves the origin is undone, not recorded, and marks the recording unreliable; pop-ups are closed |
| Click and type on a live site | `contexer test --url` to a host that is not this machine or a private network needs `--allow-remote` |
| Change the project | No agent has a write tool (the table below, enforced by a test); a full run leaves every file outside `.contexer/` unchanged |
| Read secrets or Contexer's files | `read_file` and `grep` refuse paths outside the project, `.contexer/`, `.git/`, dependencies and `.env` files; the secrets the masker knows (see Masking above: the `[auth]` password, the known key variables, three key shapes) are masked in the task, in tool results and in transcripts |
| Steer the coding agent through the fix prompt | `validated_brief`: files must exist inside the project, the cause and instruction are capped, and the prompt tells the coding agent what a model-written section may not ask for |
| Plant instructions for later runs | Skills are capped (160 and 800 characters, 30 in the store) and `--no-skills` ignores them; the Intent agent cannot change the goal, writes at most 25 behaviours, and what it adds or rewrites is printed |
| Redefine "done" or the command Contexer runs | The tamper guard covers `contracts/`, `intent/` and `contexer.toml`. A resumed run compares those files with the hashes in its checkpoint and refuses to continue if one changed while it was stopped |
| Declare the work done | `graph/routing.py: settle`: a run ends `succeeded` only when the gate's decision, computed again from the replayed checks, is `pass`. Triage's moves do not include one that passes a run, and a move outside the legal list is replaced by the rules |

Text from the app (page snapshots, project summaries, diffs, server logs,
failure reports, command output, saved skills) and the context a run reads
(an issue's comments, the project's instruction files, the stored intent)
goes into a prompt inside
`<untrusted source="...">`, and text that imitates the closing marker is
neutralised (`crew/untrusted.py`). That holds for the task of each of the six
agents, for the coding agent's repair prompt, and for check drafting without
tools (`workflow/criteria.py`: the page, the project summary and the
front-end source excerpt). `tests/test_security.py` puts the same hostile
strings through each of those channels. Two things are not inside the
marker: what an agent's own tool returns (a file it reads, a page it
snapshots), and a goal from a GitHub issue in check drafting without tools,
where it is given as the goal. That is the soft layer: it makes steering
less likely, and nothing depends on it.

A goal a person typed to Contexer is theirs. A goal taken from a GitHub
issue is not: anyone who can open an issue wrote it. A contract drafted
from an issue records that in `origin` ("GitHub issue #7"; not part of the
approved hash), and `quoted_goal()` then puts the goal into every prompt
(the coding agent's, the Intent agent's, the Planner's, the Diagnoser's, the Reviewer's)
inside `<untrusted source="issue">` under a fixed preamble that says who
wrote it and that anything in it which is not about the app's behaviour is
not the goal. `contexer issue build` sets `origin` itself, so editing the
JSON in the draft comment cannot remove it. The approval by someone with
write access is still what makes the checks count.

An issue is read in one place, `github/issues.py: issue_goal`, by the
Actions path (`contexer issue`) and by `contexer run --issue N` alike. It
removes what GitHub does not show before the text becomes a goal: HTML
comments, every character of Unicode category Cf, Co and Cn (zero-width and
direction characters, bidi isolates, the soft hyphen, tag characters,
private use, unassigned) and the variation selectors. The category of a
character comes from Python's `unicodedata`, so a character newer than the
Unicode version of the Python in use counts as unassigned and is removed.
The drafting prompt used when no tool-calling model is configured
(`workflow/criteria.py`) quotes a goal from an issue as data, like the
agents' prompts. A draft asked for in a comment (`/contexer draft`,
`/contexer answer`) needs write access, checked through the API
(`cli/issue_cli.py: _writers_only`); a label needs triage rights on GitHub
and is not checked again.

### Tool audit

| Agent | Tools | Can it write? |
| --- | --- | --- |
| Intent | none (only `submit`) | No. Code writes the intent file from its answer |
| Tester | `snapshot`, `click`, `fill`, `press`, `select`, `check`, `uncheck`, `hover`, `goto`, `read_errors`, `screenshot`, `expect`, `reset`, `record_finding` | Only the app under test, through its own UI, on its own origin. `screenshot` writes a JPEG into the run folder |
| Challenger | none (only `submit`) | No. It can only set a confirmed bug aside, with a reason |
| Triage | none (only `submit`) | No. It chooses one of the moves code lists as legal; no move ends a run as succeeded |
| Diagnoser | `read_file`, `grep` | No. Both are read-only and confined |
| Planner | `read_file`, `grep` | No. The Diagnoser's two tools. Code adds its brief after the first instruction |
| Reviewer | `read_file`, `grep`, `list_changed_files` | No. All three are read-only and confined. The project's `test`, `lint` and `typecheck` scripts are run by code before the agent starts, not by the agent; files they write are put back |
| Prover | `read_file`, `grep` | No. It hands in the text of a test; code writes it to a new test file, runs it with the project's `test` script and removes it. The file stays only when it failed before a repair and passes after it |
| Referee | none (only `submit`) | No. It can only set aside a test that failed; with no answer from it, every test is set aside |

Only the external coding agent edits the project. A new tool for an agent
has to be added to this table and to `test_each_agent_has_exactly_the_tools_in_the_audit_table`.

### Choosing the drafting model (`llm/factory.py`)

1. `[compiler] provider` / `model` in `contexer.toml`.
2. `CONTEXER_LLM_PROVIDER` (what `contexer setup` saved).
3. The first of `anthropic`, `openai`, `openrouter` with a key, then any other
   keyed catalog provider with a default model, whose configuration is valid.

The model for a provider: an explicit argument, then `CONTEXER_LLM_MODEL` only
if that provider is the one named in `CONTEXER_LLM_PROVIDER` (the "paired"
rule: a provider never inherits another's model or base URL), then the
provider's own variable (`OPENROUTER_MODEL`, `OPENAI_MODEL`,
`ANTHROPIC_MODEL`), then the catalog default.

### Discovery (`llm/discovery.py`)

- `list_models`: `GET {base}/models`, newest first; free when both prices are
  zero or the id ends in `:free`; tool support from `supported_parameters`.
- `check_key`: OpenRouter's model list is public, so its key is checked with
  `GET /key`; other providers by listing models. 401/403 means "rejected the
  key", never echoing it.
- `try_model`: one tiny request ("Reply with the single word: ok"); `contexer
  setup` saves nothing unless it answers.
- `openrouter_free_quota`: `GET /key` → `free_model_daily_requests`
  (`used`, `limit`, `remaining`). `contexer run` stops when none are left and
  asks when fewer than 25 (`LOW_FREE_REQUESTS`) remain; `doctor` shows it.

### User settings (`config/user.py`)

- `~/.contexer/` (or `CONTEXER_HOME`): `config.toml` (`[model]` provider,
  model, base URL; `[agent]` name, model) and `credentials.toml` (`[keys]`,
  created with mode 0600 on POSIX, its folder with 0700 when Contexer creates
  it, whichever file is saved first (`home_dir`); on Windows the mode bits do nothing and the folder's access rules apply).
- Both files are read with a byte-order mark allowed (Windows PowerShell 5.1
  writes one). A file that cannot be read gives no settings and every command
  still starts. `save_credential` writes `credentials.toml` whole from what it
  read, so it refuses a file it could not read (`UserConfigError`): `contexer
  setup` says which file and why before it asks for a key, and `setup --show`
  says it too.
- Precedence: exported variables, then the project's `.env`, then what
  `contexer setup` saved, then `contexer.toml` for the settings it covers.
  `apply_user_settings` fills only unset variables and records what it set,
  so a project's `.env` loaded later (`--dir` elsewhere) can replace exactly
  those values.
- `contexer setup` flow: provider → key (hidden input, or reuse an existing
  one) → `check_key` → model from the provider's list (OpenRouter suggests
  free models with tools; Azure lists the resource's deployments, because
  its `/models` is every model Azure sells) → `try_model`, and at the prompt
  a model that does not answer is asked for again → coding agent (the provider's native
  agent if installed, else OpenCode) → save → check Chromium and offer to
  install it.

## 13. Evidence

`evidence/rundir.py`: run ids are `%Y%m%d-%H%M%S-<4 hex>`; everything for a
run is in `.contexer/runs/<run-id>/`:

```text
report.html            self-contained report (inline CSS, screenshots as data URIs)
result.json            the RunResult, without the page's HTML, text and base64 screenshot
run.json               contexer run only: the whole RunOutcome (attempts, agent turns, diff, cost)
server.log             the dev server's output
checks/<contract>/     per-check screenshots (and traces when kept)
attempt-<n>/           contexer run: the same, per attempt (plus run-result.json, and prompt.md:
                       what the coding agent was sent, secrets masked; it can quote the app's pages)
checkpoint.sqlite      contexer run: the state after every node; what --resume reads
agents/<name>.jsonl    one transcript per Contexer agent (crew/), secrets masked
trace.jsonl            every run event, model call and tool call in order; no prompts or page content,
                       but one line of each thing the coding agent said (secrets masked)
replay/                contexer test: a screenshot per replayed finding
screens/               contexer test: screenshots the Tester took
draft-contract.json    contexer test: the confirmed checks, not approved
fix-prompt.md          contexer test: the prompt to paste into a coding agent, when a bug was confirmed
unconfirmed.json       contexer test: findings that did not reproduce, with the reason
sign-in.jpg            when sign-in failed
observation_*.png      the page as observed before drafting
```

`report.html` (`evidence/report.py`): a header with the verdict and counts
(verified, refuted, unverified, advisory), app, start, duration, mode and run
id; up to 30 reasons; for `contexer run` the attempts table; a card per
contract, failures first, with each check's mark, `proven` or `LLM-judged`
tag, steps, expected vs actual, up to 5 exceptions, what the page offered
instead, the screenshot and the trace path; the loaded page; and the last 80
server-log lines.

## 14. GitHub

### Commit status and job summary (`github/status.py`)

`contexer replay --github` posts `contexer/acceptance` on the commit (the pull
request's head SHA from `GITHUB_EVENT_PATH`, else `GITHUB_SHA`, else `git
rev-parse HEAD`): `pass`→`success`, `fail` and `needs_action`→`failure`
(statuses have no neutral, and a required check must not pass quietly),
`error`→`error`, with a description of at most 140 characters and a link to
the workflow run. In Actions it also writes a per-check markdown table to
`$GITHUB_STEP_SUMMARY`.

### REST client and token (`github/api.py`)

`GitHubClient` (httpx, API version 2022-11-28): issues, issue comments (paged,
100 per page), comment edits, collaborator permission, and pull requests. The
token comes from `CONTEXER_GITHUB_TOKEN` (a personal or app token, so pull
requests Contexer opens in Actions start other workflows), `GITHUB_TOKEN`,
`GH_TOKEN`, then `gh auth token`. The repository comes from
`GITHUB_REPOSITORY`, else the `origin` remote URL.

### Pull-request hand-off (`github/handoff.py`)

`plan_handoff(project)`, before anything is spent: a git repository with a
commit, on a branch (not detached), with no uncommitted changes to tracked
files; the remote (`origin`, else the first) and its GitHub repository.
The remote is asked once, with `git ls-remote`, whether it has the base
branch (the branch checked out). If it answers and does not, the run is
refused with the command that puts it there (`git push -u <remote>
<base>`): a pull request cannot target a branch only one machine has. A
remote that does not answer (no network, no access) stops nothing and is
said as a warning (`HandoffPlan.warnings`), and so are commits on the base
that the remote does not have, which the pull request would show beside
the run's own commit. A base that is behind the remote is not mentioned.

`hand_off(plan, outcome, contract, issue)` after the run, unless it was
tampered or cancelled, and only when files changed:

1. Branch `contexer/<contract-id>` (`-2`, `-3` if taken locally or on the
   remote), switched to with the working changes.
2. `git add --all -- <changed files> <contract file>`: exactly the files the
   run changed (from the shadow diff) plus the approved contract, unless the
   project's `.gitignore` ignores it. Monorepo projects use paths from the
   repository root. The user's other untracked files stay out. A changed
   file the repository ignores (`check-ignore`, the whole repository's
   rules) is left out and named in the note; when it ignores all of them,
   the hand-off stops before the branch is made. When `git add` fails, the
   index is reset, the checkout goes back to the base branch and the new
   branch is deleted (`_back_to_base`).
3. Commit with the goal as subject (cut at a word boundary, 72 characters) and
   the proof in the body, as one line. It says "all N checks" only when every
   check was proven; otherwise the count out of the total and what stands
   beside it ("6 of 9 checks ...; 3 earlier checks were already failing
   before this change and are not proven: ..."), from
   `GateDecision.proven_count` and `not_proven`, which the pull request, the
   issue comment, the commit status and the report use too. A fallback
   identity `Contexer
   <contexer@users.noreply.github.com>` only when git has none. A failing
   pre-commit hook leaves the changes staged and says so.
4. Push with `--set-upstream` (`GIT_TERMINAL_PROMPT=0`); in Actions the token
   is passed as an `http.<server>/.extraheader`, so nothing is stored in
   `.git/config`.
5. Open the pull request: ready for review when the run succeeded, a draft
   otherwise, and also a draft when the run succeeded but the review holds
   a high-severity note of any kind (from the scan or from the model); where drafts are not supported, a normal one titled
   `[Draft] ...`; an existing one for the branch is reused. Without a token,
   the result is the compare link.

The description (`pull_request_body`): the outcome, the goal, the checklist
with each verdict and evidence, the regression replay count, the agent,
attempts, repair rounds, cost and duration, the contract and its approval
hash, where the evidence is (the workflow run's artifact in Actions), and
`Closes #N` for issue runs. You are left on the new branch.

Text that comes from an issue, the app, a model or git is made inert before
it is written. `_plain` puts a zero-width space where a mention, `#12`,
`GH-12`, a URL, a link, an image, a tag or a code fence would form; it is
used for the title, the commit message, `Handoff.note` and `HandoffError`.
`_inert` (the body) also writes `&`, `<` and `[` as character references.
`_code` is for code spans, and `_md` shortens a table cell before escaping
it. The only issue reference a pull request acts on is the `Closes #N` line
Contexer writes itself.

With `--screenshots` (off by default, `run` only), step 5 is preceded by a
second push: one JPEG per check of the contract
(`evidence/screenshots.py: check_screenshots`), written as blobs, a tree and
a commit with no parent, pushed by its id to
`contexer-evidence/<contract-id>-<commit8>` with no hook run. No local
branch is made and the index and the checkout are not touched. A file counts
only if it resolves inside the run's folder, is a `.jpg` that starts with
the JPEG signature and is under 4 MB; a trace is never used. The body then
has a **Screenshots** section after the checklist (checks that did not pass
shown open, the others folded), with image links to that branch. Nothing is
pushed if the secret scan stopped the first push, without a token, or for a
remote that is not GitHub. If the second push fails the pull request is
still opened and the note says so.

It also carries: **What was understood** (the
intent's behaviours, corrections and assumptions, when the run wrote an
intent), **Attempts** (each attempt's result and what was decided after
it, by a model or by the rules, when there was more than one), and
**Review** (each note with its severity, where, and whether a program or
a model found it). Checks found by the Tester are not there: the Tester
does not run inside the loop yet.

### Issue flow (`github/issues.py`, `cli/issue_cli.py`, `issue/action.yml`)

```mermaid
sequenceDiagram
    actor Maintainer
    participant Issue as GitHub issue
    participant Action as issue/action.yml
    participant Contexer
    Maintainer->>Issue: label "contexer" (or /contexer draft)
    Issue->>Action: issues: labeled
    Action->>Contexer: contexer issue event
    Contexer->>Issue: comment "drafting…", then the checks + contract JSON
    Maintainer->>Issue: /contexer approve
    Issue->>Action: issue_comment: created (owner, member, collaborator only)
    Action->>Contexer: contexer issue event → build
    Contexer->>Contexer: write access? draft comment from the bot? approve as the commenter
    Contexer->>Issue: live status comment (attempts, verdicts)
    Contexer->>Issue: pull request "Closes #N", final status
```

- `command_for(event)`: `issues: labeled` with the label → draft;
  `issue_comment: created` starting with `/contexer draft` or
  `/contexer answer <text>` → draft,
  `/contexer approve` or `/contexer build` → build; comments on pull requests
  and anything else → ignore. `contexer issue event --plan` prints it (and
  writes `command=` to `GITHUB_OUTPUT`) so the action installs the coding
  agent only for builds.
- **Draft comment**: `<!-- contexer:draft id=<id> sha256=<hash> -->`, the
  checks with how each fares on the app today, and the contract as JSON inside
  `<details>`. A maintainer may edit the JSON; the build notices
  (`edited since drafting`). A comment is a draft only when it begins with
  the marker, so a comment that quotes one (a status comment) is not.
- **Drafting with the Intent agent** (when a model is configured): the comment also shows what the agent
  understood (behaviours, assumptions) and its questions, each with the
  reading the checks take and the other one. `/contexer answer <text>`
  drafts again; every answer on the issue from someone with write access
  is written into the intent as a correction before the model is called,
  and answers from anyone else are ignored. Nothing is kept between
  workflow runs: the issue and its comments are the state. With no model,
  the checks are drafted the 0.4 way.
- **Build**: the contract from the comment is approved in the approver's name
  and the graph starts at its approval point, which passes; the checks are
  not drafted a second time, because a second draft could differ from what
  was approved. Triage does not stop to ask (nobody is at a terminal).
  The approver must have `admin`, `maintain` or `write` access
  (checked through the API); only a comment by a `Bot` user counts as the
  draft, so a person's imitation is ignored; the contract is approved in the
  approver's name; `check_free_quota` warns; the run is followed by one
  status comment (`<!-- contexer:status -->`), edited on each phase and
  verdict (at most every 5 s, verdicts immediately); the hand-off closes the
  issue.
- **Two jobs** (the workflow `contexer init --issues` writes; not yet run on
  GitHub, see REL-8). The job in which the app and the coding agent run has
  `contents: read` and `issues: read` and runs `contexer issue event
  --hand-over DIR`: it posts and pushes nothing, refuses to build when the
  API reports that its token can push, and leaves `handover.json` (the
  draft's parts, or the run's outcome and status lines, or why it stopped)
  and `change.patch` (`handoff.make_patch`) as an artifact. The second job
  has the write token and no model key and runs `contexer issue publish
  DIR`. It takes the issue, the approver and the time of the approval from
  the event, asks GitHub again whether the approver has write access and
  which checks are in the draft, and gives the patch to
  `handoff.publish_patch`: applied to a temporary index, read back with
  `git diff-index --raw`, refused when a path is under `.github/`, is a
  contract other than the approved one, is a symbolic link or a submodule,
  when the contract in it does not hold the approved checks and approval,
  when it is over 5 MB or adds a secret; then committed with `commit-tree`
  and pushed by id. No file of the change is written to that job's checkout
  and no hook runs. What the first job says about the checks (passed or
  not) is shown as reported: the second job cannot replay them. There is no
  status comment while the build runs, one when it has ended.

## 15. The command line

Entry point `contexer = "contexer.cli:app"`; `python -m contexer` works too.
The root callback loads the environment (exported variables, the nearest
`.env` with `override=False`, then saved settings); with no command it prints
the help.

| Group (`contexer --help`) | Commands |
| --- | --- |
| Get started | `setup`, `demo`, `doctor`, `init` |
| Build and prove | `test`, `run`, `verify`, `contract` (`draft`, `list`, `show`, `approve`), `runs` (`prune`), `restore`, `mcp` |
| CI and GitHub | `replay`, `issue` (`draft`, `build`, `event`) |
| More | `models`, `bench` |

### Terminal design (`cli/term.py`)

- No boxes: output reads the same in a terminal, a CI log and an issue.
- Colour carries meaning only (`OUTCOME_STYLE`, `TERMINAL_STYLE`): green
  proven, red refuted or broken, yellow needs a person; headings bold,
  secondary text dim.
- Marks `✓ ✗ ? ! ›` with ASCII stand-ins when the console encoding cannot
  show them (`mark`).
- `header` ("contexer run · subject"), `section`, `fields` (aligned key–value
  rows with a shared 12-character key column), `bullets` (hanging indent),
  `note`, `path` (relative to the current folder), `duration`.
- `Activity`: a transient live line (`⠋ Agent working · 0:42 · 7 tool
  calls`) drawn by Rich `Live` at 8 refreshes a second, with the elapsed time
  computed at each refresh; nothing is drawn when the output is not a
  terminal.

**The run view** (`cli/runview.py`). A run is drawn from its
events (`graph/context.py: RunEvent`: the words the log always had, plus
the values a view needs). Two things come from the same events:

- *Lines that stay.* `› Attempt 1 · implementing with claude-code`, then
  `1 file changed · 5 tool calls · 12.4k tokens · 1m 16s · $1.06` (tokens
  and cost when the agent reported them), then the verdict (`✗ 5 of 7 checks proven
  · 2 failed`) with each check that did not hold and what the browser saw
  under it, with a hanging indent. Triage's decision, a revert and the
  review are one line each. They are printed once, so a terminal, a CI
  log and a pasted issue show the same thing. The coding agent's tool
  calls are not printed unless `--verbose`.
- *A block redrawn in place*, in a terminal only: the plan of the run
  (`✓ draft  ✓ approve  › build  · prove  · review  · hand off`, the step
  it is at marked), the attempt and the most attempts the run may make,
  every check with its state (the ones that failed first, with the short
  reason, at most 12 lines), a status line (`Agent working · 0:41 · 2 tool
  calls · 1 file changed · 12.4k tokens`), and a footer with the time and
  what the coding agent has spent, next to its budget when one is set. It
  is drawn from the first drafting or planning step, and taken away for a
  question to the person and at the end. The step is worked out from the
  kinds of events, so a redraft after a correction in the middle of a run
  still shows `build`. Nothing says how full a model's context is, so the
  block does not either.

**While the coding agent works** (`graph/turn_events.py`,
`RunView._turn_lines`). A timer reads the same for a turn that goes well
and for a model that never answers, so the block shows the agent's own
events under the status line:

```
⠋ Agent working · 1:16 · 7 tool calls · 2 files changed · 21.9k tokens
    Read src/app.js
    Edit src/app.js
  › Run npm test · 45s
    "The count is read before the task is marked done, so it is one…"
```

The last three tool calls, worded from the tool and its target
(`_CALL_WORDS`: `bash` and `shell` are "Run", `grep` is "Search for"; a
tool that is not listed keeps its name). The one the agent is inside has
the `›` mark and is not dim, with its age once that passes 30 s; so does
"Thinking" when the adapter knows the model has begun to answer. The last
thing the agent said is one quoted line, cut after a word. The counts are
the ones the agent reported, and a count it did not report is left out,
never shown as 0. When nothing is running and nothing has arrived for 30 s
the block says `no answer from <model> for 2m 10s` (the model the run
chose, else the agent's name), and from 3 minutes with the `!` mark in
yellow. Terminals have one dim, so the earlier calls are all equally dim.
The block's clock is the run's own (`RunView._elapsed`), so it also moves
in a run that was resumed.

The events of a turn, all in `--json` and `trace.jsonl`: `agent` (a tool
call: `message` is its line, and `tool`, `target`, `running` when the
adapter knows them), `agent-busy`, `agent-idle`, `agent-says` (one line of
what the agent said, at most 300 characters, secrets masked),
`agent-usage`, `agent-note` (the agent's session id), `agent-notice` (what was
done to the turn: a permission that was refused), and `agent-quiet`
(`model`, `seconds`): the run's own line about a silence, after 30 s and
then every 30 s while it lasts, for a log that has no clock. `files`,
`tokens` and `cost_usd` ride on these when the agent reported them;
`attempt-start` has the `model`, and `agent-done` has `tool_calls` and
`tokens`.

`contexer runs show RUN` lists the attempts of a run. With `--diff` it
prints the change of the whole run (kept in `run.json`), or with
`--attempt N` the change of one attempt, from the snapshot of the files
it began with to its own; that needs the run's snapshots, which
`runs prune` removes. In a terminal the diff is coloured and goes through
the system pager; into a pipe it is the plain diff, unwrapped.

The summary at the end of a graph run does not repeat the attempts.

`contexer run --json` prints the events instead, one JSON object per line
and nothing else: `run-start`, `checks`, `attempt-start`, `agent` and the
other events of a turn (above), `agent-done`, `phase`, `verdict`,
`strategy`, `review`, `revert`, `app`, and a last `end` with `terminal`, `reason`, `exit_code`, `attempts`,
`cost_usd`, `caveats` (what a pass does not know; empty for a clean run),
`report`, `pull_request` and `draft`. It needs `--yes`, since
it cannot stop to ask.

`contexer run --plain` (`term.plain_console`) prints the lines that stay
for a CI log, a pipe or a screen reader: no colour, nothing redrawn, a
mark at the start of a line as a word (`ok:`, `not ok:`, `open:`,
`warning:`), `·` as a comma, a failed check and what the browser saw on
one line, and no line wrapped. It has no block, so a turn is lines too:
each tool call (`    Run npm test`), what the agent said in quotes, and
the run's `no answer from <model> for 30s` lines, a `warning:` from 3
minutes (a pipe without `--plain` gets only those). It is a rewrite of the text on its way
out, so it also changes those characters inside a check's own words. It
is an option of `run` only, and Typer's own usage errors (an option that
does not exist) keep their box.

**Approval** (`cli/run_cli.py: _asker`, `_approve`). The checks are a
numbered list and the keys are shown: `y` approves, `n` does not, `e`
opens the contract's file in `$VISUAL` or `$EDITOR`, and a sentence is a
correction. Only `y` approves: an empty line is a no, one word that is
not a key is asked about again, and where stdin or stdout is not a
terminal nothing is approved (`--yes` is the only approval without a
person, recorded as `--yes (not reviewed by a person)`). The editor is
started as a program with the file as its last argument, never through a
shell. What comes back is read as a contract: one that does not parse,
has another id or has no executable check is put back as it was; a valid
one is shown and asked about again, and is put back as drafted when the
answer is no. Where no model is configured for Contexer's own agents the
contract is approved before the run and a sentence cannot redraft it, so
the keys there are `y`, `n` and `e`.

**Ctrl+C** (`cli/run_cli.py: _CtrlC`). The first press cancels the run's
task and says so; the engine then stops in order ("Stopping" in the run loop). From then
on a press prints one line and changes nothing, so the project cannot be
left half restored and the run lock is released. At a question to the
person Ctrl+C leaves the question. The handler is in place from the
moment the lock is held until it is released. A stop that waits for the
current step to finish does not exist: the first press stops the agent
at once.

A terminal sends the press to every process in its foreground group, not
only to Contexer, so the handler alone does not protect a git that is
putting files back. The snapshot store's git, and the hand-off's git in
the checkout, are started outside it (`procutil.run_to_the_end`: a process
group of its own on Windows, a session of its own on POSIX), and where the
press raises `KeyboardInterrupt` that is raised once the command has ended.
A push and `ls-remote` stay on the terminal, where ssh may ask for a key's
passphrase; a push that Ctrl+C ends leaves the commit on the local branch.

**Errors** (`term.error`). Every error `contexer run` prints is three
lines: what happened and why, `Next:` with the next step, and `Exit code
N.` With `--json` it goes to stderr.

`contexer doctor` checks Python, Chromium (launching it), git, Node, saved
settings, the drafting model, whether its provider answers, coding agents,
OpenRouter's free requests, the GitHub token, how the project starts, its
contracts and its sign-in secrets, and prints the fix under each problem. The
provider is asked once for its model list (`ask_provider`, the request
`contexer models` makes, with an 8 second wait); the model's record is read
from that answer, and a provider that cannot be reached or refuses the key is
a warning. The `claude-code` provider has no address and is not asked.

When a call to Contexer's own model fails, the reason names the model, its
provider and its address and gives the next commands (`llm/chat.py:
model_failed`): a run that could draft no check for that reason does not say
the goal should be rewritten, and `contexer test` does not end on the
provider's bare error.

## 16. Configuration reference

### `contexer.toml`

| Key | Default | Meaning |
| --- | --- | --- |
| `[app] start` | from `package.json` | Start command; `{port}` is replaced |
| `[app] port` | a free port | Fixed port |
| `[app] host` | `127.0.0.1` | The name the browser opens the app at: `127.0.0.1` or `localhost`. Where the app listens does not change |
| `[app] ready_path` | `/` | Path probed for readiness |
| `[app] ready_timeout` | 120 | Seconds to wait for readiness |
| `[app] install` | `true` | Install dependencies from the lockfile when missing or changed |
| `[app] env` | `{}` | Extra environment for the app |
| `[app] reset` | none | Command run before every check; `{url}`, `{port}` |
| `[app.data] <name>` | none | Command run instead of the reset before a check that says `"data": "<name>"`; `{url}`, `{port}`. Names: lower case letters, digits, dashes |
| `[auth] url` | `/` | Where sign-in starts |
| `[auth] steps`, `expect` | — | Sign-in steps and proof, in the check language |
| `[compiler] provider`, `model` | from setup / keys | Drafting model; any catalog id |
| `[gate] judged` | `advisory` | `block` makes LLM-judged refutations gate |
| `[agent] name` | `claude-code` | `claude-code`, `codex`, `opencode`, `scripted` |
| `[agent] model` | agent default | Agent model (`provider/model` for OpenCode) |
| `[agent] max_repair_rounds` | 2 | Repair rounds after the first attempt |
| `[agent] budget_usd` | none | Stop when the agent has spent this much |
| `[agent] turn_timeout` | 900 | Seconds per agent turn |
| `[agent] silence_timeout` | 240 | Seconds a turn may go with nothing at all from the agent before it is ended early, with the model and the time in the reason. 0 turns it off. Acted on by OpenCode; Claude Code and Codex are left to `turn_timeout` ([adapters](#11-coding-agent-adapters)) |
| `[agent] escalate_model` | none | A stronger model for what `model` could not fix ([the run loop](#9-the-run-loop)) |
| `[agent] escalate_after` | unset: 2, or rounds − 1 when that is less | Repair rounds in a row that did not help before the switch (at least 1, below the rounds) |
| `[agents] max_usd` | none | One budget in USD for the coding agent and Contexer's agents together; `--max-usd` wins. Read by `run`, `test` and `issue build`. Refused at the start when part of the spend cannot be known |
| `[agents] input_usd_per_mtok`, `output_usd_per_mtok` | none | Prices per million tokens for every model, used when the provider reports no cost. Without them a call is priced from its model's own record, when that states a price |
| `[agents] cached_input_usd_per_mtok` | none | Price per million input tokens the provider read from its cache, for every model. Without it cached input costs what input costs under the pair, or the cached price in the model's record |
| `[agents.<name>] model`, `provider`, `max_steps` | the default model, the agent's own cap | Per agent: `intent`, `planner`, `tester`, `challenger`, `triage`, `diagnoser`, `reviewer`. Read by `run` and `test`. `provider` needs `model`; a model that cannot be built stops the command |
| `[agents] effort`, `[agents.<name>] effort` | none: nothing is sent | How hard a reasoning model thinks: `"low"`, `"medium"` or `"high"`; any other value is refused when the file is read. The agent's own wins over `[agents]`. Sent only to a model known to take it (OpenAI and Azure reasoning models, Claude, and what OpenRouter lists); otherwise left out, and `contexer doctor` says so. A provider that refuses it costs one repeated call, after which it is no longer sent |
| `[review] dependency_lookup` | `true` | Whether the review asks npm or PyPI about each package a change adds. `false`: no request, no note. A misspelt key in `[review]` is an error |
| `[review] prove_notes` | `true` | Whether a model is asked for a unit test for the review's notes, and whether such a test is run with the project's `test` script. `false`: no Prover, no Referee, no test; the model's notes are advice only |
| `[review] command_timeout` | 600 | Seconds each of the project's own commands (`npm run test`, `lint`, `typecheck`) may take in the review, not all of them together. A command that takes longer is stopped: the run says the project's tests are not known to pass and a pull request stays a draft. Must be above 0 |
| `[limits] tokens` | 1,500,000 | Tokens (in and out) Contexer's own agents may use in one run |
| `[limits] cost_usd` | none | Cost limit for the same. Refused at the start when a model that will be called has no known price |

### Environment variables

| Variable | Used for |
| --- | --- |
| `AZURE_OPENAI_ENDPOINT` | The endpoint of your Azure AI Foundry resource, for the `azure` provider |
| `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `AZURE_OPENAI_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `TOGETHER_API_KEY`, `XAI_API_KEY`, `FIREWORKS_API_KEY`, `CEREBRAS_API_KEY`, `NVIDIA_API_KEY`, `OLLAMA_API_KEY`, `CONTEXER_CUSTOM_API_KEY` | Provider keys |
| `CODEX_API_KEY` | Codex in CI |
| `CONTEXER_LLM_PROVIDER`, `CONTEXER_LLM_MODEL`, `CONTEXER_LLM_BASE_URL` | Drafting provider, and its model and URL (paired rule) |
| `OPENROUTER_MODEL`, `OPENAI_MODEL`, `OPENAI_BASE_URL`, `ANTHROPIC_MODEL` | Per-provider model overrides |
| `OPENROUTER_SITE_URL`, `OPENROUTER_APP_NAME` | OpenRouter attribution headers |
| `CONTEXER_AGENT`, `CONTEXER_AGENT_MODEL` | Coding agent and its model (from setup) |
| `CONTEXER_ENGINE` | Chose between two run loops until 0.5.0. `graph` is accepted; any other value is refused with a message |
| `OPENCODE_SERVER_URL`, `OPENCODE_MODEL_PROVIDER`, `OPENCODE_MODEL_ID` | OpenCode server and model |
| `CONTEXER_HOME` | Where user settings live (default `~/.contexer`) |
| `CONTEXER_GITHUB_TOKEN`, `GITHUB_TOKEN`, `GH_TOKEN` | Pull requests, issues, commit statuses |
| `GITHUB_REPOSITORY`, `GITHUB_SHA`, `GITHUB_EVENT_NAME`, `GITHUB_EVENT_PATH`, `GITHUB_RUN_ID`, `GITHUB_SERVER_URL`, `GITHUB_API_URL`, `GITHUB_STEP_SUMMARY`, `GITHUB_OUTPUT`, `GITHUB_ACTIONS` | Read in GitHub Actions |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Optional tracing of the agents to Langfuse (needs the `tracing` extra; Langfuse reads its other variables itself) |
| `${NAME}` (any) | Secrets referenced by checks and `[auth]` |

## 17. Security model

| Risk | Protection |
| --- | --- |
| The agent moves the goalposts | Contracts are hashed at approval; Claude Code and OpenCode are denied edits to `.contexer/**` (Codex has no per-path rule); the controller compares the contract files after every turn, puts them back and ends the run `tampered`; a modified contract never runs as approved |
| The agent's claim is taken as proof | Only Contexer's own browser checks decide; changed files come from the shadow diff |
| An attempt makes things worse | Every attempt is snapshotted; worse attempts are reverted; the run ends on the best attempt or the baseline |
| Secrets leak into evidence or prompts | `${NAME}` values and password fields are masked in snapshots, `result.json`, `report.html` and repair prompts; the dev server's log, the task of every agent and what its tools return are masked for the `[auth]` password, the known key variables and three key shapes, and for nothing else (§ Masking: an app's own secrets under other names are not recognised); signed-in checks keep no trace unless `--trace on`; the browser session lives only in memory |
| Keys leak | Keys live in `~/.contexer/credentials.toml` (0600 on POSIX), never in a project; masked in output; discovery errors never echo the key |
| Issue text steers the agent (prompt injection) | A person with write access approves the checks first; the agent gets no GitHub or Actions token in its environment; the issue workflow checks out without stored credentials; only Contexer pushes, with the token passed per command |
| Someone forges an approval | The workflow runs only for owners, members and collaborators; Contexer checks the approver's write access through the API; only the bot's own draft comment counts |
| Something the agent left runs inside Contexer's own git | Snapshot git passes `core.hooksPath`, `core.fsmonitor` and no external diff on the command line. `github/handoff.py` notes a digest of `.git/config` and of every hook where git looks for them (`plan_handoff`, before any agent runs): a changed config stops the hand-off, a changed hook is not run, every call but the push has no repository token in its environment, and in Actions no hook runs |
| A `.env` file steers Contexer | `config/project.py: load_env_file` is the only loader. Names that steer git, GitHub, proxies, certificates and interpreters are refused; an endpoint is taken only with its key from the same file |
| A contract is swapped after it was approved | `finalize` runs the tamper guard once more; `RunOutcome.approved_hash` is what the run approved and `hand_off` refuses a contract that differs |
| A secret is pushed | `hand_off` scans the whole staged change (`git diff --cached`), not the run's cut diff; a hit is committed locally and not pushed |
| A required check passes on "neutral" | Contexer never reports neutral; undecided is `failure` |
| Ctrl+C leaves an agent running | The agent's tree is killed (or its OpenCode session aborted) and the project restored |
| A commit or pull request carries a secret | Before a run, `riskscan.py` warns about an environment file (`.env`, `.env.*`, `.dev.vars`) that git does not ignore or that is committed, and about a secret in a committed file; `contexer doctor` shows the same. After a run, the review's scan finds a secret the change added and keeps the pull request a draft. Both report and neither prints the value |
| Text the app printed steers the coding agent | The failures, page errors and server log in a repair prompt are inside `<untrusted>` under a line that says they are evidence, not instructions. `tests/test_security.py` puts twelve hostile strings through every channel to every agent |
| Snapshotting the wrong folder | A home folder or drive root is refused |
| The PyPI package leaks local files | The sdist respects `.gitignore`; `.env` is never included |

## 18. Benchmark

`bench/runner.py`, `contexer bench [--repeats N] [--live] [--app NAME] [--fixtures DIR] [--out
FILE] [--compare FILE] [--suite gate|tester|repair|reviewer] [--agent NAME]` (run from `contexer-agent/`; the fixtures are not in the PyPI package).

Every suite prints its headline counts as rates with a 95% Wilson interval
(`bench/stats.py`), and `--compare` says per rate whether it is higher or
lower than in an earlier `--out` report or cannot be told apart (Newcombe's
interval for the difference). `--repeats` repeats every variant in the
tester, repair and reviewer suites; in the gate suite it repeats correct and
benign code only, and each bug runs once. `bench/gates.py` turns a gate
report and the CI runs on a commit into the release decision (section 19).

- Fixtures in `bench/fixtures/<app>/`: `app/` (the correct app with approved
  contracts in `app/.contexer/contracts/`), `bugs/<id>/` (file overlays with
  one realistic bug each, and a `BUG.md` naming the check that should catch
  it), `benign/<id>/` (refactors, restyles, slow APIs that must still pass).
  The apps: todo, shop, signup, notes, members (sign-in), budget-react (React
  19 + Vite 8), guestbook-next (Next.js 16 with server data and `[app]
  reset`).
- Plan: the good app × repeats, each benign variant × repeats, each bug once
  (default 3 repeats). No model is used to verify.
- Validity: an app whose contracts are not all approved, or whose good version
  does not pass, is excluded.
- Scoring: a bug is **caught** when a proven check is refuted, **flagged** when
  something is only unverified or the app errors, otherwise **missed**. A
  clean run with any check not verified, or an app that does not start, is a
  **false failure**.
- `--live` compiles each app's goal with the drafting model, keeps only the
  executable checks that pass on the good app, and scores those.
- A workspace per app keeps `node_modules` between variants.

**Repair suite** (`bench/repair.py`, `contexer bench --suite repair --agent
NAME [--model M] [--bug app/bug] [--limit N]
[--rounds N] [--repair-only]`): measures the run loop. For each bug the
workspace is laid out afresh (the good app, the bug on top), and
`GraphController` runs the app's approved contract with a
new agent session. **Fixed** means the run ended `succeeded`. `--repair-only`
wraps the agent so its first turn carries the job and an instruction to
change nothing, and allows one more round, so every fix is a repair. The
report has the totals (fixed, attempts, minutes, cost when the agent
reports one) and lists the bugs that were not fixed. A run that
raises is recorded as `error` and the benchmark goes on. Results:
`bench/repair-results/`.

**Reviewer suite** (`bench/reviewer.py`, `contexer bench --suite reviewer
--agent scan|reviewer`): `bench/reviewer/<case>/` has `before/`, `after/`
and `case.json`. Twelve cases have one planted issue (its file, the
categories a note may carry, whether a scan can see it); twelve are clean
changes, some written to look suspicious. A planted issue is **flagged**
when a note points at its file with a fitting category; the wording is not
judged. A **false high** is a high-severity note on a clean diff. `scan`
runs no model. Results: `bench/reviewer-results/`.

**Tester suite** (`bench/tester.py`, `contexer bench --suite tester --agent
NAME`): measures an agent that explores instead of a contract. A
`TesterAgent` gets `explore(goal, app, project_dir)` with the goal in words
and a working copy that holds no contract, and returns `Finding`s, each with
a `Check` stating the behaviour it expected. `_replay` runs those checks
through `VerificationSession` like any contract. A finding refuted on the app
under test has reproduced; on a bug variant it is replayed once more on the
correct app and counts as **found** only if it passes there. Refuted there too, it is
**rejected** (the expectation is wrong). A finding refuted on correct or
benign code is a **false alarm**; anything that did not reproduce
is **unconfirmed**. Steps and reported cost are summed per app. The `stub`
agent returns no findings, so the suite runs with no model; `tester` is the
Tester agent on the configured model, reporting the bugs it recorded. The command
exits 1 only when an app did not start, and writes
`bench/tester-results/<agent>.md` after a run of every app.

Results and method: [bench/RESULTS.md](../bench/RESULTS.md).

## 19. CI, the actions and releases

| Workflow | Triggers | Does |
| --- | --- | --- |
| `ci.yml` | push to main and `feat/**`, pull requests | Python 3.12 + Node 22, `pip install -e ".[dev]"`, Chromium (apt only if it will not start). Two jobs in parallel, each with its own time limit: `Tests` (ruff, pyright, the test suite without the live OpenCode test) and `Seeded-bug benchmark` (`contexer bench --repeats 2`). They were one job until the tests alone took 18 minutes and the job was cancelled at its 30-minute limit with nothing failing. The tests run on one worker process per core (`pytest -n auto`, pytest-xdist): 12 minutes for the Ubuntu job on 2026-11-26, where one process took 33 |
| `acceptance-gate.yml` | the same | Runs the root action on `contexer-agent/bench/fixtures/todo/app`: Contexer gating its own fixture |
| `release.yml` | push to main and `v*` tags (path-filtered), manual | Build: tag matches version, `python -m build`, `twine check --strict`, install the wheel in a fresh venv and run it. Release gates (tags, and manual runs): `contexer bench --repeats 2` on the commit, then `python -m contexer.bench.gates`, which fails unless every seeded bug was caught, no clean run failed and the latest CI run a push started on the commit passed. Publish (tags only, needs the gates): PyPI trusted publishing in the `pypi` environment. Release (tags only, after publish): a GitHub release with the benchmark report and the gate summary attached. The gates that need a model key are a person's step (`bench/README.md`) |

**Acceptance-gate action** (`action.yml`): inputs `working-directory`, `url`,
`post-status`, `github-token`, `python-version`; installs Contexer from the
action's own checkout, caches Chromium by Playwright version, runs `contexer
replay --dir . --json [--url] [--github]`, exposes `outcome`, uploads
`.contexer/runs/` as `contexer-report`.

**Issue action** (`issue/action.yml`): inputs `agent`, `model`,
`working-directory`, `label`, `github-token`, `python-version`,
`node-version`, `hand-over`; reads the event (`contexer issue event
--plan`), installs Node, Chromium and (for builds) the coding agent, runs
`contexer issue event`, uploads the evidence. With `hand-over: true` it
posts and pushes nothing and uploads `contexer-hand-over-<issue>`.

**Issue publish action** (`issue/publish/action.yml`): inputs
`working-directory`, `label`, `github-token`, `python-version`; installs
Contexer from the action's own checkout, downloads
`contexer-hand-over-<issue>` outside the checkout and runs `contexer issue
publish`. No Node, no browser, no command of the project. `contexer init
--issues` writes a workflow with one job for each action. A workflow
written before the split (one job, `hand-over` unset) works as it did.

Third-party actions are named by commit with the version in a comment, and
no input or event value is written into a script: each goes through `env`.

**Publishing**: the distribution is `contexer-agent` (`contexer` on PyPI is a
different project); the command and import package are `contexer`. The wheel
carries `LICENSE` and `THIRD_PARTY_NOTICES.md` as PEP 639 licence files and
`PYPI.md` as its description.

## 20. The OpenCode client

`opencode/` is the HTTP client for `opencode serve` (`client.py`), with an
adapter (`adapter.py`) that creates a session, sends a prompt, waits for it to
finish, and reads its messages and diff. `agents/opencode_agent.py` uses it to
drive OpenCode.

## 21. Tests

About 1,650 tests (`contexer-agent/tests/`), about 35 minutes on one process
and 11 on four workers (timed on 2026-11-26, when there were about 1,160), no
network and no model. They use real Chromium against fixture apps, real Node process trees
for the dev-server tests, real git for snapshots and hand-offs (with a local
bare remote), fake `claude` and `codex` binaries that speak the real stream
protocols, the scripted agent through the real controller, and
`httpx.MockTransport` for GitHub and model APIs (the chat models replay
recorded replies through the real LangChain client). `conftest.py` isolates
`CONTEXER_HOME` and the environment per test and stubs OpenRouter's quota
lookup. The live OpenCode test runs only when its prerequisites exist. The live
tool-calling check runs only with `CONTEXER_LIVE_TESTS=1` and a provider key:
`CONTEXER_LIVE_TESTS=1 pytest tests/test_llm_chat.py -k live`.

## 22. Extending Contexer

| To add | Do |
| --- | --- |
| A model provider | A `ProviderSpec` in `llm/catalog.py`. OpenAI-compatible providers need nothing else; `setup`, `models`, `doctor` and the factory pick it up |
| A coding agent | A `CodingAgentAdapter` in `agents/`, a branch in `agents.create_agent`, an install line in `issue/action.yml` |
| A step or expectation | `StepAction` / `ExpectKind` and their validation in `verification/checks.py`, execution in `runner.py`, and a line in `CHECK_DSL_GUIDE` |
| A framework's start flags | `appserver/detect.py` (framework detection and `_port_flags`) |
| A benchmark app | `bench/fixtures/<app>/` with `app/`, `bugs/`, `benign/` |

## 23. Known limits

- The pull-request hand-off has pushed a branch in a live run, to a local
  remote; it and the issue workflow have not yet opened a pull request on
  GitHub itself.
- Live runs so far used OpenCode with a free OpenRouter model; Claude Code
  and Codex are tested against their real protocols with fake binaries.
- No GitHub App (check runs, an approve button) and no run database yet:
  `contexer runs` reads each run's `run.json`.
- No visual-design checks; `sessionStorage` sign-ins are not carried over.
- Draft quality depends on the model (33/40 seeded bugs from one-line goals on
  the pinned free model; 40/40 with hand-written contracts).
