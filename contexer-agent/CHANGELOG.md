# Changelog

## Unreleased

## 0.9.2 — 2026-12-06

From two audits of 2026-12-04: a newcomer's first hour, and mistakes in a project's own files.

### Added

- **`contexer contract remove ID` deletes a contract, and the gate says a draft can be removed.** Every goal
  tried once left a draft, and each draft kept `replay` and `verify --all` at "needs action" with no command
  to remove it. A draft is removed at once; a contract that was approved, or one that cannot be read, is
  asked about first, and `--yes` does not ask (`DX-20`).

### Fixed

- **`contexer verify "<goal>"` no longer says PASS when no model drafted the checks.** With no model, or one
  that did not answer, the goal fell back to checks from fixed rules, where the only one that gates is "the
  page loads without errors": a shopping cart on a page that says "Hello" read "PASS: 1 verified", exit 0. It
  now ends as needs action (exit 2), in the text and in `--json`, with why and the next command. The same
  holds when a model drafted and nothing is left that tests the goal, and that draft is not saved.
  `verify --contract` and `replay` are unchanged (`REL-29`).
- **Approving a contract never writes to another contract's file, and a copy that kept its original's id is
  refused.** A contract made by copying `todo-basics.json` to `heading.json` kept `"id": "todo-basics"`.
  `contexer contract approve heading` then said "Approved todo-basics" and replaced `todo-basics.json`: its
  seven approved checks were gone and the copy was still a draft. A contract in `.contexer/contracts` whose
  id is not its file name is now an error that names the file, the id and what to write, and `approve` writes
  the file it read (`REL-27`).
- **A misspelt key in a hand-written contract is an error, an empty contract is not approved, and
  `judged = "block"` now blocks.** `"criterias"` gave a contract with no checks that `contract approve`
  approved; `"chek"` turned a criterion into advice, so a replay said PASS; `"maxx"` turned "exactly 1" into
  "at least 1". A contract read from a file is now compared with what Contexer reads, and a key nothing reads
  is refused by name with the key it was probably meant to be. What a model drafts is read as before. A key that
  begins with `_`, `$` or `//` is a note and is read past, and a file from a newer Contexer is said to be that. Under
  `[gate] judged = "block"` (or `--judged block`) a criterion with no check ends the gate "needs action";
  before, the setting changed nothing. `verify` and `replay` now read the setting from `contexer.toml`
  (`REL-28`).
- **A contract file that cannot be read is one sentence in every command, with exit code 3.** A contract cut
  off in the middle, or with `"action": "tap"`, ended `contexer contract list` and `contexer run` in a
  traceback, gave `replay` and `verify` a usage box and exit 2, and put a validation library's text in
  `doctor`. Now each command says which file, where in it (`criterion 1 (add-shows-task), step 2, action`),
  what is there and what can be, then what to do next. For `replay` and `verify` that is a change of exit
  code, from 2 to 3. `contract list` still lists the contracts it can
  read, and `contexer test` reads them before a model is built (`DX-16`).
- **A contract saved by a Windows tool is read, or refused with a sentence.** Windows PowerShell 5.1's `>`
  writes a byte-order mark, or UTF-16. With the mark a contract was "Unexpected UTF-8 BOM"; in UTF-16,
  `doctor`, `replay` and `contract list` ended in a traceback. The mark is now read past, and any other
  encoding is one sentence that names the file and says to save it as UTF-8. The same for `contexer.toml` is
  not built yet (`DX-15`).
- **A model that cannot be reached is reported as that.** With a saved model that did not answer, a run ended
  "write the goal more concretely", `contexer test` ended "Could not test: Connection error." and
  `contexer doctor` showed a tick. The run and the test now name the model, its provider and its address and
  give the next commands, and doctor asks the provider once, waits at most 8 seconds, and warns when it
  cannot be reached or refuses the key (`DX-17`).
- **`contexer run "<goal>"` before setup says to run `contexer setup`.** Such a run used to start the app, save checks from fixed rules and ask for them to be approved; it
  now stops first with what `contexer test` says. A second draft of one goal is still numbered (`-2`), never
  written over the first, because nothing in a file says whether a person has edited it; remove one you do
  not want with `contexer contract remove` (`DX-20`).
- **An address in the dev server's log is no longer taken for the app.** Contexer read every localhost
  address the dev server printed as a place the app might be, so a line such as
  `[proxy] /api -> http://localhost:8000`, or an API or database tool started beside the app, answered
  first and every check ran against that program. The port the dev server was given is now tried alone for
  30 seconds; after that an address from the log is used only when the app is not building on the given
  port, its line does not give it to something else, and (on Windows and Linux) a process the dev server
  started is the one listening there. A start command whose API takes the given port and answers "not
  found" there is found at the address its front end prints; a server that ignores its port and calls
  itself an API or a backend is still found, as the last resort; and the run says which address it uses.
  On Linux and macOS a time limit also ends a process that handles SIGTERM after its shell has exited
  (`REL-22`, `REL-23`).


## 0.9.1 — 2026-12-05

Found by a first real run on someone's own project on 2026-12-05, and by a reliability audit the day before.
Two reviewers read all of it before the release; what they found is fixed and said in the entries below.

### Added

- **While the coding agent works, the run shows what it is doing, not only a timer.** "Agent working" and
  the seconds read the same for a turn that goes well and for a model that never answers. The block now
  shows the agent's last tool calls with the one it is inside marked (`› Run npm test`), the last thing it
  said as one quoted line, and its counts so far: tool calls, files changed, and tokens when the agent
  reports them (a count it does not report is left out, never shown as 0). Once nothing has arrived for
  30 s it says `no answer from <model> for 2m 10s`, as a warning after 3 minutes. The line that stays has
  the calls and tokens: `1 file changed, 4 tool calls, 93.1k tokens, 41s`. `--plain` prints the calls, what
  was said and the silence as lines, and `--json` and `trace.jsonl` have them as events. Claude Code, Codex
  and OpenCode each send what their stream has; none reports cost before a turn ends. A command line or a
  notice is masked like what the agent says, so a key in a command it ran is not printed. A turn that did
  not complete says why under its closing line. Tried live with OpenCode on an Azure `gpt-5.4` deployment;
  not yet with Claude Code or Codex (`#182`).

### Changed

- **Contexer is described as an autonomous agent harness for coding agents that owns "done"**, in the
  README, on PyPI and in `contexer --help`, not as an engineer.
- **Contexer is licensed under the Apache License 2.0, not MIT.** Apache 2.0 adds an express patent grant
  from every contributor and says how contributions are licensed. Releases up to 0.9.0 stay available under
  MIT. A `NOTICE` file is added at the root and in the package, and the wheel carries it with `LICENSE`.
- **The repository holds the tool and its docs only.** The landing page (`website/`), the launch kit and
  video (`marketing/`), the vendored agent skills used to build the page (`.agents/`, `skills-lock.json`),
  the October 2026 market research and launch brief (`docs/product/`, `docs/agentic/launch.md`) are
  removed. They remain in the git history. The README cites its sources directly.

### Fixed

- **With OpenCode and no coding model saved, a run builds on the model you chose for Contexer, and says so
  before you approve anything.** A settings file from 0.8.0 with Azure as the provider and OpenCode as the
  coding agent held no model for OpenCode, and so did `--agent opencode` on the command line. Contexer then
  filled in one of OpenCode's own free models, which answer nothing when a program calls them: the first
  turn waited 15 minutes and the run said only that it had timed out. That fallback is gone. With no coding
  model named, OpenCode is sent Contexer's own provider and model when OpenCode knows the provider
  (`azure/<deployment>`, `openrouter/...` and the rest of the catalogue), by the same rule `contexer setup`
  saves by. Otherwise the run is refused before anything is drafted or spent, with what to set. A model you
  name is used as given. The run's header shows the model and where it came from, and `contexer doctor` has
  an "OpenCode model" line. A chosen provider now comes before an OpenRouter key that is merely set, and
  `OPENCODE_MODEL_PROVIDER` alone no longer names a model (`#181`).
- **A check that observes nothing of what it describes is not offered as a check, and a goal no check tests
  starts no run.** A goal about the repository (remove committed secrets from git history, rotate them, add
  secret scanning) came back from the Intent agent as three checks that each opened `/` and expected no
  console errors, under three different descriptions. They were shown, approved, and a coding turn was paid
  for; on a running app, a turn that changed nothing would have ended "3 of 3 checks proven". Code now
  decides which checks are hollow: one that expects only `no_errors` under a description that names no error
  and no page load, a second smoke check of the same page load under other words, or every check being the
  same page load under different descriptions. A hollow draft goes back to the Intent agent once; what is
  still hollow is listed before approval under "Not checked: nothing in the app shows this", kept in the
  contract, and named in the run's last line, `run.json`, the pull request and the issue comments. When no
  check is left that tests the goal, `contexer run` ends before approval and before any coding turn,
  `contexer test` does not start the Tester and `contexer contract draft` saves nothing. With no app that
  starts, the reason also says how to tell Contexer to start one. Only a bare page load can be hollow: a
  check whose steps act on the page (a crash found by `contexer test`, a fix for an error on a form) is a
  real check whatever it expects, and a second smoke check of the same load is dropped, not listed as
  unchecked (`#183`).
- **Nothing OpenCode asks a person can hold a run until its time limit.** A model searched from the root of
  the drive, OpenCode asked whether it may leave the project, nobody was there to answer, and the turn sat
  until Contexer's limit and said only "timed out": three times out of three on an Azure `gpt-5.4`
  deployment. Contexer now starts OpenCode with what it would ask about refused: a path outside the project,
  the same call three times, reading an env file, and the tool that asks the person a question. An `ask` in
  your own OpenCode configuration is a `deny` for the run; what you allow stays allowed. A request that is
  pending all the same is refused while the turn runs, with a reason the model is given so it carries on,
  and the run says so. A turn that still ends at a limit with a request pending names it. With this, a
  whole run on that deployment succeeded in 1m 04s, 7 of 7 checks proven (`#184`).
- **A turn in which OpenCode's model sends nothing ends after four minutes and says why.** A run on a model
  that never answered waited the whole 15-minute turn and ended "Execution timed out after 900.0 seconds".
  A turn is now stopped once the session has gained nothing at all for `[agent] silence_timeout` seconds
  (240; 0 turns it off), and the reason names the model and the time and says what to try. When OpenCode's
  server said what was wrong (a rate limit it is retrying, a refused key), that is in the reason. An agent
  inside a long command, and a model that has begun to answer, are not silent. Claude Code and Codex are
  not ended early: their streams cannot tell a model that is writing a long file from one that is gone.
  A pass on files such a turn had already changed says the work may be unfinished, as a time limit does.
  A provider called at an address of its own (a local server, a gateway) is not passed to OpenCode as the
  stock provider: that run is refused too. Tried live on OpenCode's free model with a 60 s limit: the turn
  ended after 66 s with "OpenCode reported: Free usage exceeded" (`#181`).
- A file changed by a patch (`apply_patch`, how the gpt-5 family edits in OpenCode) is named in the run's
  activity and counted, instead of a bare "Edit".
- **Ctrl+C in the terminal no longer cuts short the git that puts your files back.** A terminal sends Ctrl+C
  to every process it started, so the snapshot store's git died with the press even though Contexer's own
  handler took it: in a restore of 3,000 files, 729 were put back and 2,271 were left as the attempt wrote
  them. That git, and the hand-off's git in your checkout, are now started outside the terminal's Ctrl+C,
  and a press that stops the program is acted on once the running git command has ended. A push stays on
  the terminal, where ssh can still ask for a passphrase (`REL-21`).
- **In a project that is a folder of a larger repository, what that repository ignores is no longer
  snapshotted, sent to a model or committed.** The snapshot store read only the ignore files inside the
  project folder, so a `.gitignore` at the top of the repository and its `.git/info/exclude` were never
  seen: a build folder and a local secrets file were in the run's diff, went to the Reviewer and the
  Diagnoser with it, and `--pr` then failed at `git add`, leaving the checkout on `contexer/<id>` with half
  of the change staged. Each snapshot now asks your repository what it ignores; the hand-over leaves such
  files out and names them, and goes back to the base branch when it fails before the commit (`SEC-12`).
- **The time limits on `[app] reset` and on the dependency install are real limits.** Both ran through a
  shell or npm's launcher, and the limit ended only that first process: on Windows the real command kept
  the output open and Contexer then waited for it with no limit (a 3 s limit answered after 20 s), and on
  Linux and macOS the command went on behind the run and changed the app's data under the next checks. The
  limit now ends everything the command started, and a run stopped during a reset ends the reset too
  (`REL-23`).
- **Three small files that broke quietly are now read, or refused with a sentence.** A `credentials.toml`
  saved by Windows PowerShell with a byte-order mark read as no keys, and the next `contexer setup` wrote
  it again with only the new key; it is read now, and a file Contexer cannot read is never written over:
  setup names the file and the problem and stops. A `run.lock` left by a killed run refused every run once
  its process id belonged to another program; the lock now records when its process started. A
  `turns.json` for `--agent scripted` written by PowerShell (a byte-order mark, or UTF-16) failed with a
  codec error; it is read now, and its errors name the file (`DX-13`).

## 0.9.0 — 2026-12-04

Milestone I, spending less on models: [the plan](docs/production/cost.md). The field test of
2026-12-02 on a real app, and a first setup from nothing on Azure on 2026-12-03.

### Added

- **A review note that a test proves can start a repair.** A model's note was advice and nothing was
  done with it, even when it was right. Now, after the Reviewer, a second call (the Prover) is asked
  for a unit test for each note above low, with the sentence of the goal the test is about. Code finds
  that sentence in the goal or in an approved check, writes the test to a new file, runs it with the
  project's own `test` script and takes it out again. A test that fails on an assertion is read once
  more by a third call (the Referee), which sees the goal and the test and not the note, and can only
  set the test aside. A note whose test failed and was not set aside asks for the one repair a review
  may ask for. After the repair the same text is run again: a test that passes now is kept in the
  project and named in the pull request as a model's; one that still fails is dropped and its note
  stays open. A repair that breaks a check is undone as before. `[review] prove_notes = false` turns
  it off. Tried on a real app with OpenCode and DeepSeek V4.1 Flash, and corrected twice by what that
  showed: asked in its own prompt, the Reviewer wrote no test in two runs, so the test is asked for
  in a call of its own; and the first test that started a repair was wrong (it took a rule the goal
  states for two lab tests and applied it to a third), so the Referee was added, and set that test
  aside 3 times of 3. Not yet seen on a real app: a right test going through a repair and being kept
  (`AGT-7`, [field test](docs/production/field-test-2026-12-02.md)).
- **Contexer's own model can be your Claude Code login, with no API key.** `contexer setup --provider
  claude-code` asks for no key: every call Contexer makes (drafting the checks, each step of its
  agents) is one `claude -p` with its tools off, in an empty folder, on the login `claude` already
  has. An agent's tools are described in the message and the calls it names come back as ordinary tool
  calls, so the Tester, the Reviewer and the others run as on any model. Setup suggests Claude Code as
  the coding agent on the same model: one model for checking and for coding. Tried live with no key
  set: setup proved an answer and a tool call, `contexer contract draft` drafted five checks, and an
  agent ran a tool and handed in its answer. A call takes a few seconds longer than over an API, and a
  dollar limit needs prices in `[agents]` (`MOD-9`).
- **One Azure key for checking and for coding.** With OpenCode as the coding agent and an Azure
  deployment as its model (`azure/<deployment>`), Contexer describes the deployment to the OpenCode
  server it starts: no OpenCode config file to write. `contexer setup --provider azure` now offers
  OpenCode on the deployment it just proved. The key is passed by name, not copied. Tried live on
  OpenCode 1.4.3 with a DeepSeek deployment (`DX-9`).
- **OpenCode is held to the approved checks, from inside OpenCode.** `contexer init --agent opencode`
  registers the MCP server in `opencode.json` and installs a small plugin
  (`.opencode/plugins/contexer.js`). When a session goes idle the plugin replays the approved checks; if
  one fails, it sends what the browser saw into that same session as the next prompt, so the agent
  repairs in the chat you are in. After three tries it says the work is not proven. A config file with
  comments is never rewritten: the block to add is printed. Tried live on OpenCode 1.4.3 with a DeepSeek
  model, once with the MCP server and once with the plugin alone (`INT-3`).
- **`contexer bench --suite repair --arm alone|rules|agents|ladder`** measures a coding model alone and
  with each part of Contexer's loop, all scored by the same replayed contract. `--compare` given twice
  compares two reports without running anything, naming each report's arm and models. No comparison of
  arms has been published yet: the one cheap model tried fixes every seeded bug in one turn (`EVAL-2`).
- **`contexer bench --suite repair --stack N`** puts up to N of an app's seeded bugs in the app at once,
  so a case is several fixes and counts only when the whole contract passes. Bugs that change the same
  lines go to different cases, and no bug is left out. A stacked report is compared only with one of
  the same stacks (`EVAL-5`).
- **`--arm goal`**: one coding turn told only the goal in a sentence and never shown a check. This is
  the coding model with no Contexer at all; `alone` already carries the approved checks. First
  comparison, OpenCode on Azure DeepSeek V4.1 Flash with `--stack 6` and three repeats: 42 of 48 cases
  fixed told only the goal, 48 of 48 with the checks and repair rounds
  ([results](bench/repair-results/opencode-azure-deepseek-v4.1-flash-stacked.md)).
- **A stronger coding model only for what the first could not fix.** `[agent] escalate_model` names a
  second model for the coding agent, and `escalate_after` says how many repair rounds in a row may fail
  to raise the best score before the run switches to it. Unset, it is 2, or one less than the repair
  rounds when that is smaller, so with the default 2 rounds the second model gets the last one. Code
  decides the switch: no model judges an answer. It happens once, in a new session with the first
  instruction and what the browser saw, and adds no round. `run.json` records the model of each attempt
  and `escalated_at`. A setting that could never take effect is refused before anything is spent. Not
  yet tried with a live agent (`MOD-7`).
- **`[agents.<name>] effort` sets how hard an agent's reasoning model thinks.** `"low"`, `"medium"` or
  `"high"`; `[agents] effort` is the default for all of them. It is sent to OpenAI and Azure reasoning
  models, Claude Opus 4.5 and later, Sonnet 4.6 and later, Fable and Mythos, and the models OpenRouter
  lists as taking it; otherwise it is left out and `contexer doctor` says so. If a provider refuses it,
  that call is repeated without it. A wrong value is refused when `contexer.toml` is read. Tried on
  Azure `gpt-5.4` with tools; the other providers are a rule on the model's name (`MOD-6`).
- **A cache key on OpenAI and Azure.** Contexer's agents send a `prompt_cache_key`, so one agent's
  requests in one project reach the same prompt cache. The key is a short hash and holds nothing of your
  project. `[agents] cached_input_usd_per_mtok` prices cached input when you set prices by hand, and
  input written to Anthropic's cache is billed at 1.25 times the input price. Azure `gpt-5.4` accepts
  the key; what it saves is not measured yet (`COST-6`, `COST-7`).
- **`run.json` says what was read from a provider's cache, and which model.** Per agent, `tokens_cached`
  and `model`, in `run.json` and in `contexer test`'s `result.json`; the coding agent's model as
  `agent_model`. `contexer runs --stats` shows the agents' tokens with the cached share, per model with
  `--by model`, and in `--json`. Older files still load (`COST-5`).
- **`contexer bench --sample N`.** The same N cases of the tester, reviewer or repair suite every time,
  spread over the apps, so a benchmark can be run before and after a change. Reports carry input, cached
  input and output tokens and cost per run, and `--compare` shows them for both reports. A sample is
  compared only with the same sample (`EVAL-4`).
- **Checks of one contract can start from different data.** `[app.data]` in `contexer.toml` names more
  reset commands (`no-reports = "..."`), and a check that says `"data": "no-reports"` starts from that
  command instead of `[app] reset`. The checklist shows it as `data:   no-reports`, the agent that
  drafts checks is shown the names and what each loads, and a name the file does not define stops the
  replay with the names it does define. Tried on a real app: a page with reports and the same page
  with none, both proven in one contract (`DX-7`).
- **A check can upload a file**: `{"action": "upload", "target": {"label": "Choose a file"}, "value":
  "tests/fixtures/report.pdf"}`. The file must already be in the project; a path that leaves it, names
  a secret or local data, or is over 20 MB is refused and nothing is sent. Hidden inputs, labels and
  buttons that open the file chooser work. The evidence names the file and its size, never its
  content. Tried on a real app: a report uploaded through its page and found in the list (`DX-6`).
- **What the goal states in quotes is checked, or said to be unchecked.** Code reads the sentences a
  goal gives in double quotes and compares them with what the drafted checks expect. The ones no check
  expects go back to the Intent agent once, by name. What is still expected by nothing is listed before
  approval under "Stated in the goal, checked by nothing:", kept in the contract, and counted in the
  run's last line, `run.json`, the pull request and the issue comments. When `[app] reset` names a file
  in the project, the Intent agent is shown it as the data every check starts from; `.env`, `*.db` and
  files outside the project are never read (`AGT-5`).

### Security

Found in a field test on a real app with an open model:
[what happened](docs/production/field-test-2026-12-02.md).

- **What a coding agent's tools leave in a project is never committed.** A browser tool from the
  person's own OpenCode configuration left `.playwright-mcp/page-*.yml` (signed-in pages as text) in the
  project, and the hand-over pushed three of them to a public repository. `.playwright-mcp/`,
  `playwright-report/` and `test-results/` are now in no snapshot, diff, revert or hand-over, and the
  hand-over's note names such a folder when it holds files. **A change the agent makes to a tracked file
  in one of these folders is no longer handed over** (`SEC-11`).
- **The coding agent is not pointed at the project's secrets.** The first instruction listed `.env` under
  "Files:"; it no longer names `.env`, `.env.local`, `.env.*.local` or `.dev.vars`, and it says not to
  read or print such files and that the test account is not needed. The OpenCode that Contexer starts
  refuses them to its read tool and as an argument of a shell command: tried live on OpenCode 1.4.3,
  where `cat .env` and reading `.dev.vars` were refused and both had been answered before. The shell
  rule matches command text, so a script that opens the file is not stopped (`SEC-11`).

### Fixed

- **`contexer setup` on Azure offers your deployments.** It listed every model Azure sells and
  suggested the first, an image model, which no resource can chat with. It now lists the resource's
  deployments with the model each serves (also in `contexer models --provider azure`, which reads
  `AZURE_OPENAI_ENDPOINT`), and asks for "Your Azure endpoint" in place of a gateway URL.
- **A model that does not answer in `contexer setup` is asked for again.** Setup ended there, so the
  provider and the key had to be entered again to try another model. With `--model` or `--yes` it
  still exits with code 1. A key the provider accepted is saved at once, so it is not typed again;
  a model is still saved only after it answered.
- The model question in `contexer setup` says what the model is for: Contexer's own work (drafting the
  checks, the tester and the reviewer). The coding agent is the question after it.
- **`contexer setup` asks again when the provider cannot be reached.** One dropped connection at the
  key step ended setup, and the provider, the address and the key had to be typed again. Setup now
  tries once more by itself, and then asks "Try again?". With `--yes` it still exits with code 1. A
  key the provider refuses is refused at once, as before. On Azure a dropped connection is no longer
  reported as a resource with no deployments (`DX-10`).
- **A step acts on the element with exactly the name the check gives.** A click on the button named
  "Upload" pressed "Cancel upload", which came first on the page, because a name is matched as a part
  of a name. An element whose name or text is exactly what the check says is now taken before one that
  only contains it. When several are still left, the first is used as before, and a failed check says
  how many the step matched (`REL-16`).
- **Sign-in waits for a slow first page.** The `[auth]` flow's expectations now get at least 20 s. On a
  dev server that had not compiled yet, a sign-in that worked was judged failed after 2 s. A sign-in
  that really fails is reported up to 20 s later than before (`REL-17`).
- **A stopped run no longer waits forever on its browser.** When a run ended while a check was still in
  its browser, the process never exited: Playwright answers a cancelled call by waiting for its driver
  again, and at that moment nothing is left to answer. Starting the browser now has a limit of 90 s
  (a check then fails with "the browser did not start within 90 s"), closing it has a limit of 5 s,
  the waiting calls are woken when everything is cancelled at once, and the browser's processes are
  ended when a limit passes. This covers the checks, the sign-in, the access probe, `contexer doctor`
  and the tester's browser (`REL-18`).
- **A run no longer ends on a bare "Succeeded" when something did not finish.** A project command the
  review stopped at its time limit is now a high note, kept in `run.json` with its seconds and limit, and
  holds a pull request as a draft; it starts no repair turn. A coding turn stopped at its time limit is
  said too. The state stays `succeeded`; the last line carries the warning mark and says the project's
  tests are not known to pass, or that the agent's work may be unfinished. Seen live: a run said
  "Succeeded" while one of the project's 250 unit tests failed (`REL-15`).
- **Project commands get 600 s each, and `[review] command_timeout` changes it.** It was 180 s, and a
  250-test suite that takes 157 s idle was stopped inside a run (`REL-15`).
- **The hand-over no longer says "all" when it was not all.** A run with 6 checks proven and 3 earlier
  checks already failing before the change wrote "Contexer proved all 6 checks in Chromium" in its
  commit. The commit, the issue comment, the commit status and the report now say "all N checks" only
  when every check was proven, and otherwise the count out of the total and what stands beside it. A
  check that a model judged is counted the same way, in the pull request too (`REL-14`).
- **`--pr` and `--issue` look for the base branch on the remote before anything is spent.** A base that
  only your machine has is refused at the start with the command that pushes it
  (`git push -u <remote> <base>`); before, the run worked, pushed, and GitHub refused the pull request.
  A remote that does not answer stops nothing and is said. Commits on the base that the remote does
  not have are said too, because the pull request will show them (`REL-14`).
- **The warning about earlier checks that were already failing says why.** Each reason is given once,
  so three checks that failed for one reason are one sentence (`REL-14`).
- **An agent's last step is its answer.** An agent that kept reading until its step limit handed in
  nothing: on a cheap model the Planner made 24 reads in 12 steps and the instruction went out without a
  brief. Before its last step an agent is now told to hand in what it has, and that step offers only
  `submit`. The agent's transcript has a `last_step` line when this happened (`AGT-6`).
- **A CI run that failed only because GitHub had no runner is run again by itself**, up to attempt 3. A
  run in which a job really failed is left alone (`REL-13`).
- **Two runs with OpenCode at the same time no longer break each other.** Each run starts its own
  OpenCode server on a free port. Before, both used port 4096: the second run borrowed the first run's
  server and failed with "OpenCode server is not reachable" when the first run ended.
  `OPENCODE_SERVER_URL` still names a server to use instead, and that one is never stopped (`REL-12`).

### Changed

- **A long agent run keeps the provider's prompt cache.** Once a large task or its newest results filled
  most of the context window, an old tool result was replaced at every step, and each replacement made
  the provider read the whole conversation again at full price. Old results are now cleared in batches:
  in a scripted 40-step run, 3 clearings and not 36. Each one is a `cleared` line in `trace.jsonl`. A
  run that never fills the window is unchanged (`CTX-6`).

## 0.8.0 — 2026-11-29

The entries marked *field test* come from running Contexer on a real app with a sign-in
(HealthCare.Ai) the way a new user would.

### Added

- **`[app] host` names the address the app is opened at** (*field test*). An app that only lets
  people sign in from `http://localhost:5173` could not be signed in to: Contexer opened it at
  `127.0.0.1`. `host = "localhost"` with `port` gives it the address it expects. A sign-in that fails
  now says where the app was opened.
- **A failed check says when the app sent the browser somewhere else** (*field test*). A clone with
  no `[auth]` ended every signed-in check on the sign-in page, and a check of the sign-in form started
  signed in and was sent to the app. The result records the move ("from /app to /login", paths only)
  and says which of the two it is.
- **A run's trace can go to an OpenTelemetry collector.** With `OTEL_EXPORTER_OTLP_ENDPOINT` set in your
  environment, `contexer run` sends one trace at its end: a span per model call and tool call with the
  names, token counts, times and costs `trace.jsonl` holds. No prompt, reply or page text is sent, a
  project's `.env` cannot switch it on, and a collector that fails does not fail the run. OTLP over
  HTTP as JSON; nothing new to install. Not yet tried against a real collector (`OBS-4`).
- **`contexer_probe`, a fifth MCP tool.** An agent working in the project can ask for the signed-out
  probe and is given its findings as advice, with the instruction to tell you and not to change a check
  because of them.
- **`contexer verify --probe` asks the app's API as a signed-out visitor.** A browser check on one
  signed-in account cannot see an API that answers anyone. The probe records what the signed-in pages
  read from the app's own API (`GET`, JSON), leaves out what a visitor's page reads anyway, and asks for
  the rest with no session. A read that gives a visitor the signed-in account's data is listed with the
  request that proves it, and written to `access.json`. No model; advice only, the verdict does not
  change. It cannot see one account reading another's data: that needs a second account (second part of
  `AGT-4`).
- **[docs/guide.md](docs/guide.md)**: Contexer in one read for someone new to it. Use, internals, system
  design, what was measured and the known gaps.
- **A check can ask the app over HTTP.** A `request` step (`"GET /api/notes"`) is sent with the session
  the check has, and two new expectations read the answer: `status` and `body`. A browser check on one
  account cannot see that an API answers someone it should refuse; this can. The step takes a method
  and a path of the app and nothing else, so it cannot be sent to another site, and a redirect is
  reported, not followed. For checks written by hand for now: Contexer's agents are not told about it
  yet (first part of `AGT-4`).

### Changed

- **Checks are drafted from the page sign-in lands on** (*field test*). On an app whose `/` is a public
  landing page even for a signed-in person, checks were drafted from that page: the model never saw the
  app's own menu and wrote a check that clicked "Create a free account". With `[auth]`, the page shown
  to the drafting model is now where the sign-in ended, with its address. With this and the entry below,
  the same goal that failed three live runs was built by OpenCode in one attempt and proven.
- **A drafted check that opens an address nobody gave is sent back** (*field test*). The goal said "the
  Readings page", the app's page linked to `/app/vitals`, and the check opened `/readings`. Such a check
  goes back to the model once with the addresses the app did show. If it comes back the same (a page
  that does not exist yet has no link to click) it is kept, and the guess is listed under what was
  assumed, where you see it before you approve.
- **`contexer test` exits 2 when the tester checked nothing** (*field test*). The tester opened an
  address that was a guess, saw "Page not found" and submitted a question; the run said "No
  confirmed bugs" and exited 0 with not one behaviour checked. That is now "Could not test". A script
  that read exit 0 from such a run as a pass will see 2. The tester is told to reach a screen
  through the app's own navigation, and the intent agent not to assume an address.
- The front page of the repository is shorter and leads with the two ways to use Contexer: inside the
  coding agent you already work in, or driving one. The how-to sections moved to
  [docs/usage.md](docs/usage.md) and the status with its live runs to [docs/status.md](docs/status.md),
  text for text.
- No behaviour change: `graph/nodes.py` and `cli/run_cli.py`, the two largest and most changed
  files, each lost a part to a module of its own (`graph/facts.py`, `graph/endings.py`,
  `cli/run_resources.py`). [docs/decisions](docs/decisions/README.md) records where code lives and
  four other decisions that would be expensive to reverse.

### Fixed

- **The app's address no longer depends on which name answers first** (*field test*). When the first
  request timed out while the app compiled, `localhost` answered next and that run used `localhost`
  where the run before used `127.0.0.1`: the same project signed in on one run and not on the next.
- **OpenCode is started without its language servers** (*field test*). After its first edit OpenCode
  waited 45 seconds for a TypeScript server, then began downloading and building an ESLint server and
  never came back: a one-line change used the whole 15-minute turn, twice. If you set `lsp` in your
  OpenCode config, or `OPENCODE_DISABLE_LSP_DOWNLOAD`, your value is kept.
- **A wrong value in `contexer.toml` is said in the file's own words**: `[app] host: input should be
  '127.0.0.1' or 'localhost' (it is 'example.com')`, where it was the validation library's text with a link
  to its documentation. That text also quoted the value, so a wrong value under `[auth]` could put a
  password on the screen and in a CI log. Nothing under `[auth]` is quoted now.
- `--url` that is not an `http://` or `https://` address is refused before a browser starts; an app nobody
  answers at is reported without the browser's call log.
- `contexer run "   "` is refused like an empty goal; it used to draft a contract with no goal.
- `contexer mcp --dir` on a folder that does not exist says so and exits 2; it used to serve nothing.
- **What the agent is handed says when the app sent the browser elsewhere.** The repair prompt, the MCP
  answer and the stop hook read a failed check's report; only its one-line summary said the app had moved
  the browser before the check did anything.
- **The tester sees the browser's own "Please fill out this field"** (*field test*). That bubble is not part
  of the page, so a form the browser refused was reported as "accepted with no message". A failed
  `expect` now says the browser did not submit the form, and which field said what.
- **The challenger is told when the steps started signed in** (*field test*). It set aside a reproduced
  finding because "the steps never signed in"; with `[auth]` they do not need to.
- **The hand-off says when `contexer.toml` is not in git** (*field test*). A pull request carried the
  contract and not the sign-in its checks need, so the next clone replayed them signed out.
- `contexer test --help` names the `contexer.toml` sections it points at. They were read as markup
  and dropped: "(default:  tokens, else 1,500,000)".
- `contexer issue build` refusing a dollar limit it cannot keep no longer tells you to use
  `--max-usd`, an option that command does not have. It names `max_usd` under `[agents]` in
  `contexer.toml`.

## 0.7.0 — 2026-11-28

### Added

- **`contexer run ... --pr --screenshots`** pushes one screenshot per check to a branch
  `contexer-evidence/<contract>-<commit>` and shows them in the pull request: checks that did not
  pass first, passed ones folded. Off by default, because the screenshots show your app's data to
  everyone who can read the repository. Only JPEG files inside the run's folder are pushed, never a
  trace, and nothing is pushed when the secret scan stops the hand-off. Deleting the branch removes
  the images from the pull request. Not checked: no real pull request was opened, so whether the
  images render on GitHub is unverified (`DX-2`).
- **Every run folder has a `trace.jsonl`:** each run event as `--json` prints it, and one line per
  model call and per tool call of Contexer's agents, named after OpenTelemetry's generative-AI
  conventions. It holds no prompt, reply, tool argument or tool result, and every line is masked.
  (`OBS-1`)
- Repaired tool calls are counted: per agent in its transcript (`repaired` on a tool line,
  `repaired_calls` on the end line) and in the `agents` rows of `run.json`. (`MOD-2`)
- `contexer doctor` shows what is known about the configured model (tool calling, parallel calls,
  strict schemas, vision, context window, prices) and where each fact comes from: the provider's
  catalogue, a measurement, or an assumption. (`MOD-1`)
- `contexer setup` makes one real tool call when nothing says whether the chosen model can call
  tools, saves the answer in `~/.contexer/models.json`, and prints the record. `--no-test` skips it.
  (`MOD-1`)
- `contexer bench`: every suite prints its rates with a 95% Wilson interval, and
  `--compare REPORT.json` says whether each rate is higher or lower than in an earlier report or
  cannot be told apart from it. The intervals treat every run as an independent trial of one rate,
  and `--compare` changes no exit code. (`EVAL-3`)
- **`contexer run` replays the other approved contracts once before the first coding turn.** An
  earlier check that passed then and fails after an attempt is reported as a regression, with the
  attempt that broke it: first in the repair prompt, and in the run view, the report, `run.json`
  and the pull request. (`AGT-1`)
- A run now reads more than the goal: the comments on the issue it started from (from people with
  write access only), the project's `AGENTS.md`, `CLAUDE.md` and `CONTRIBUTING.md` as they were
  before the coding agent started, and the stored intent. The Planner and the Reviewer are given
  them as quoted data, and the run prints which were read (`Context read: ...`). (`CTX-5`)
- The Planner's brief can list conventions the project states, and the Reviewer can note a change
  that breaks one. Both quote the line and name the file, and code drops any that the file does not
  state. A convention note is advice: it never starts a repair and never holds a pull request.
  (`CTX-5`)
- `contexer issue draft` gives the Intent agent the issue's comments by people with write access,
  quoted as data, as a run does.
- `contexer run` keeps what the coding agent was asked: `attempt-<n>/prompt.md` in the run folder,
  with secrets masked, and `report.html` shows it for each attempt. It can quote text from the
  app's pages and stays on the machine; a hand-off never commits it. (`OBS-2`)
- `contexer runs --stats --by model`: a row per model Contexer's own agents called (runs proven,
  attempts, calls, tokens, cost, cost per proven run, tool error and repair rates), counted from
  each run's `trace.jsonl`. (`OBS-3`)
- `contexer runs --json` and `contexer runs --stats --json` print JSON and nothing else. (`OBS-3`)
- `contexer run` shows the checks to approve as a numbered list with the keys under it: `y`
  approves, `n` does not, `e` opens the contract in your editor (`$VISUAL` or `$EDITOR`), and a
  sentence says what to change. (`DX-4`)
- `contexer run --plain`: the run without colour, redrawing or symbols, one line per event, nothing
  wrapped, for a CI log, a pipe or a screen reader. (`DX-4`)
- The review looks up every package a change adds to `package.json`, a requirements file or
  `pyproject.toml` on npm or PyPI. A name the registry does not have is a high note: it gets the
  review's one repair turn and keeps the pull request a draft. A package first published in the
  last 30 days is a medium note, or a high one when its name is one edit from a much used package.
  Only the package's name is sent. Where a registry of your own is set (in the project, in
  `~/.npmrc`, in pip's configuration or in the environment) nothing is looked up, and a lookup that
  fails is a low note that says nothing was checked. `[review] dependency_lookup = false` in
  `contexer.toml` turns the lookup off. (`AGT-2`)
- The review notes a validation the change removed (a `required`, a length limit, a call to a
  validator), and its notes about removed assertions and a removed confirmation now give the count
  and the removed lines. When the Planner's brief names files, one low note lists the files the
  change edited that nothing named. (`AGT-3`)
- Reviewer suite: 12 planted and 12 clean cases (two of each added). (`AGT-3`)
- `contexer runs show RUN` lists a run's attempts; `--diff` prints what the run changed and
  `--diff --attempt N` what one attempt changed, coloured and paged in a terminal. (`DX-4`)
- A tool call that a local server returns as text (Qwen, Gemma and gpt-oss formats through Ollama,
  llama.cpp or vLLM) is now run as a call when the model is not known to call tools natively. It is
  limited to the agent's own tools, checked against the tool's schema, and counted
  (`text_fallback_calls` in the transcript, `text-fallback` in the trace). The final answer is
  never taken this way. The formats were written from documentation, not recorded from a live
  server. (`MOD-3`)
- Cached input: Claude models are asked to cache the tools and the system prompt, OpenRouter calls
  carry a session id, and cached input tokens are recorded (`tokens_cached` in an agent's
  transcript) and priced at the cached price where the model lists one. Not measured live, and the
  OpenRouter field was not checked against OpenRouter. (`COST-2`)

### Changed

- `contexer bench --repeats N` now works on the repair and reviewer suites, and on the tester suite
  it repeats the seeded bugs as well as correct and benign code. On the gate suite it is unchanged.
  No suite has been re-run with repeats, so every published number is still one run. (`EVAL-3`)
- Releases: a version tag publishes only if the gate benchmark catches every seeded bug with no
  false failure on the tagged commit and CI passed on it. The GitHub release carries the benchmark
  report. **The release workflow has not been run yet.** The repair, reviewer and tester gates need
  a model key and stay a person's step before tagging. (`REL-11`)
- `[agents.<name>]` in `contexer.toml` now applies to `contexer test`: Intent, the Tester, the
  Challenger and the Diagnoser each run on the model and step cap named for them. `--model` is for
  every agent of that run; `--steps` wins for the Tester. (`MOD-5`)
- A model under `[agents.<name>]` that cannot be built stops `contexer run` and `contexer test` at
  the start. It used to print a warning and use the default model. `provider` with no `model`, and
  an unknown provider, are errors in `contexer.toml`. (`MOD-5`)
- `contexer run` says why Contexer's agents are off when the configured model cannot call tools. It
  used to go on under fixed rules without saying so. (`MOD-1`)
- A tool call from one of Contexer's agents is checked against the tool's schema before the tool
  runs. A call that does not fit gets the problem and the tool's required fields back, and an error
  from inside a tool is no longer reported as bad arguments. (`MOD-2`)
- The Diagnoser is shown the leads it already gave in the run, with the files the next attempt
  changed and which checks then passed, broke or kept failing, and is told to say when its new lead
  repeats one. No code compares leads: whether a repeat is named depends on the model. (`CTX-1`)
- CI runs the test suite on one worker process per core (`pytest -n auto`, pytest-xdist, now in the
  `dev` extra). The Ubuntu `Tests` job takes 11 to 12 minutes where it took 33 to 36, and its limit
  is 30 minutes. The same tests run and the same tests are skipped on each system.
- **A piped `y` no longer approves: a run with no terminal (a pipe, CI) approves nothing.**
  `echo y | contexer run "goal"` used to approve; use `--yes`, which is recorded as not reviewed by
  a person, or `contexer contract approve ID` after reading. At a terminal, one word that is not a
  key is asked about again and is no longer treated as a correction. (`DX-4`)
- **The review of a passing run sends the names of the packages a change adds to
  `registry.npmjs.org` or `pypi.org`**, one request per package, the name and nothing else of
  yours. Turn it off with `[review] dependency_lookup = false` in `contexer.toml`, or with
  `--no-review` for one run. Nothing is sent when a registry of your own is set in the project, in
  `~/.npmrc`, in pip's configuration or in `npm_config_registry`, `PIP_INDEX_URL` or
  `PIP_EXTRA_INDEX_URL`. Not seen as a registry of your own: npm's global config, a `pip.conf`
  inside a virtual environment, `C:\ProgramData\pip\pip.ini`, Yarn and pnpm settings, and a
  registry given only on a command line. (`AGT-2`)
- **`contexer run` refuses `--max-usd` (or `[agents] max_usd`, `[limits] cost_usd`) at the start
  when it could not enforce it:** the coding agent reports no cost (Codex, OpenCode), or a model
  Contexer's agents will call has no known price and the project sets no rates. The message says
  what to set. Before, the unknown part counted as $0 and the budget was never reached. (`COST-1`)
- **A token or cost limit that is reached now ends the run** (`budget_exhausted`) before the next
  coding turn. Before, Contexer's agents went quiet and the coding agent kept working. (`COST-1`)
- **An earlier check that was already failing before the run no longer fails the run** and is not
  sent to the coding agent to repair. It is listed as not proven on every verdict, in `run.json`,
  in the report and in the pull request, and the last line of the run says how many there are.
  `contexer verify`, `contexer replay`, the MCP server and the stop hook are unchanged: a failing
  approved check fails there. When the app does not start before the first turn there is nothing
  to compare with, and every earlier failure counts against the change as before. (`AGT-1`)
- **A run of a contract whose goal came from a GitHub issue reads that issue's comments from the
  GitHub API** when a token is available, also without `--issue` or `--pr`. (`CTX-5`)
- **`contexer issue build` and `contexer issue draft` use the models `[agents.<name>]` in
  `contexer.toml` names**, as `contexer run` does. A model named there that cannot be built stops
  the command. (`MOD-5`)
- **`contexer init --issues` writes a workflow with two jobs** (see Security). With it Contexer
  comments on the issue once the build has ended, not while it runs. A workflow written earlier
  keeps working as it did; write the new one with `contexer init --issues` after deleting the old
  file. The two-job workflow has not been run on GitHub yet (`REL-8`). (`SEC-10`)
- A run's summary says "cost unknown" where a cost is not known, instead of leaving it out or
  counting it as $0.00; `--json` prints `"cost_usd": null` for it. (`COST-1`)
- `contexer runs` and `runs --stats` no longer count a cost that is not known as $0: the sum is
  labelled "known", the runs are counted, and no cost per proven run is given. (`OBS-3`)
- Without rates in `contexer.toml`, each model call is priced from its own model's listed price,
  so a run with two models bills each at its own. `[agents] input_usd_per_mtok` and
  `output_usd_per_mtok` still override this for every model. (`COST-3`)
- `contexer test` reads `[agents] max_usd` and the rates, and refuses a dollar limit it could not
  enforce. (`COST-4`)
- `contexer issue build` refuses, before anything is approved or spent, a dollar limit it cannot
  keep, and says why on the issue. It now reads `[agents] max_usd` and the `[agents]` rates, as
  `contexer run` does; before, they were ignored there.
- A run now says when the Diagnoser did not finish and the repair prompt went out without a likely
  cause.
- The errors of `contexer run` have one form: what happened and why, the next step, the exit code.
  The refusals that were a boxed usage error are in it too; exit codes are unchanged. With `--json`
  an error is printed on stderr instead of not at all. (`DX-4`)
- `run.json` has `baseline`, `stale` and `regressions`; `result.json` has `decision.stale` and
  `decision.regressions`; the `verdict` event of `--json` has `stale` and `regressions`, and its
  `others_failing` no longer counts stale checks. A run with other approved contracts costs one
  more replay of their checks. (`AGT-1`)
- A diff too long for the Diagnoser or the Reviewer is cut by file, not at a character count:
  files named by the failed steps, the page's errors or the server log first, then the smallest,
  and the last line names the files left out. (`CTX-2`)
- A long agent conversation no longer grows without limit: past 60% of the model's context window,
  old tool results are replaced by a one-line note. The last three, the newest result of each
  tool, corrections and errors are kept. A model with no stated window is taken to have 128,000
  tokens. (`CTX-3`)
- Tools are sent to the model with strict argument schemas (every field required, optional ones
  nullable, no extra properties). A null for an optional argument means its default. No provider
  has seen these schemas yet. (`MOD-4`)
- OpenRouter requests ask for a provider that supports every parameter sent, so a provider without
  tool calling is not chosen. (`MOD-4`)
- The live block of `contexer run` shows the plan of the run with the current step marked, the
  most attempts the run may make, and the coding agent's budget next to its spend. It is drawn
  while checks are drafted too. The spinner moves. (`DX-4`)
- `openai`, `pydantic`, `python-dotenv`, `httpx` and `playwright` now have an upper bound at their
  next major version. (`SEC-9`)

### Fixed

- **A `no_errors` check no longer passes on an app that throws just after it loads.** Errors were
  counted after a fixed 250 ms; a slow machine could outlast that, and the macOS benchmark run of
  2026-11-26 missed `shop/load-crash` this way. The check now waits until the page's own short
  timers (2 seconds or less) have finished, for at most 3 seconds. Still outside the wait: an error
  from a longer timer, from `setInterval`, or from a network response that arrives after the timers
  are done. Not run on macOS yet.
- In Actions, the pull request said the evidence is in the `contexer-report` artifact; the issue
  workflow uploads it as `contexer-report-issue-<n>-<attempt>`. It now says the artifact's name
  starts with `contexer-report`.
- The tamper guard no longer fails when the whole `.contexer/contracts` folder was deleted; it puts
  the folder back.
- `contexer test --again` and `--correct` could pick the wrong feature when two were saved within
  the same instant.
- `[agents.intent] max_steps` and `[agents.triage] max_steps` now apply inside `contexer run`.
  (`MOD-5`)
- A second Ctrl+C during `contexer run` no longer interrupts putting the project back. It used to
  be able to leave the agent's half-done change in the project with no record of the run. Ctrl+C
  at a question now leaves the question at once. Not tried with a real key press at a real
  console. (`DX-4`)

### Security

- **The `grep` tool of Contexer's agents (Diagnoser, Planner, Reviewer) can no longer hang a run.**
  A pattern such as `(a|a)*$` used to hold the process on one 60-character line with no timeout
  able to fire. The tool now searches for the literal text; a regular expression runs only when the
  model asks for one, in a separate process that is stopped at the limit. Any search, literal or
  not, stops after two seconds and says so. (`SEC-5`)
- **Pull request text is inert everywhere.** The title and the commit message used the goal as
  written, so a goal ending "closes #12" closed issue 12 when the pull request was merged. Titles,
  commit messages, the pull request description, and the notes and errors Contexer posts on an
  issue now go through one escape: no mention notifies anyone, no `#12` or `GH-12` links or closes
  an issue, and bare URLs, reference links, HTML, character references and code fences are shown as
  text. The only issue a pull request closes is the one given with `--issue`. Not checked against
  GitHub's own renderer. (`SEC-8`)
- **The HTML report inlines only images from its own run folder.** A result that named another file
  as a screenshot had that file embedded in `report.html`, which is uploaded as an artifact in
  Actions. Since 2026-11-27 the `contexer test` report makes the same check: it no longer inlines
  a screenshot from outside its run folder. (`OBS-2`)
- Issue text: characters that do not render on GitHub (Unicode tag characters, bidi isolates, the
  soft hyphen, private-use and unassigned characters, variation selectors) are removed before an
  issue becomes a goal. Emoji and other scripts are kept. (`SEC-6`)
- `/contexer draft` and `/contexer answer` in a comment need write access; someone without it gets
  a sentence on the issue and nothing is drafted. Labelling an issue works as before. (`SEC-6`)
- The drafting prompt used when no tool-calling model is configured quotes a goal from an issue as
  data. (`SEC-6`)
- The app's own processes (dependency install, dev server, `[app] reset`) no longer see the keys
  and choices saved by `contexer setup`, or `LANGFUSE_*`. A variable you export, or set in the
  project's `.env` or `[app] env`, still reaches them. **This can break an app under test** that
  needs a key only `contexer setup` saved: export it, or put it in the project's `.env` or
  `[app] env`. (`SEC-7`)
- `~/.contexer/credentials.toml` is created with mode 600 (POSIX); the file is never readable by
  others while it is written. Its folder is created with mode 700 when saving the key or the
  settings creates it; a folder that already exists is left as it is. (`SEC-9`)
- Skills are bounded on load (30 files, 8,000 bytes each) and a skill file that is not UTF-8 no
  longer stops `contexer test`. (`SEC-9`)
- During `contexer run`, a skill file the coding agent changed, added or deleted is put back and
  the run ends as tampered. (`SEC-9`)
- A comment counts as Contexer's draft only when it begins with the draft marker. (`SEC-9`)
- **The issue workflow that `contexer init --issues` writes has two jobs.** The job in which the
  app and the coding agent run has a token that can only read: it cannot push, comment or open a
  pull request. It leaves the change as a patch. A second job with the write token, and no model
  key, runs nothing from the repository: it reads who approved which checks from the issue again,
  refuses a change that touches `.github/`, a contract other than the approved one, a symbolic
  link or a submodule, or that adds a secret, then pushes the branch and opens the pull request.
  New: `contexer issue event --hand-over DIR`, `contexer issue publish DIR`, the `issue/publish`
  action, and the `hand-over` input of the issue action. Not yet run on GitHub (`REL-8`).
  (`SEC-10`)
- Every third-party action in `action.yml`, `issue/action.yml`, the dogfood gate and the workflows
  `contexer init` writes is named by commit. Action inputs reach the scripts as environment
  variables. `ci.yml` and `release.yml` are not pinned by commit yet. (`SEC-9`)
- The status comment on an issue shows its headline and progress lines as plain text: a failure
  reason or a progress line can no longer close the code fence, mention someone or reference an
  issue.
- **The prompt Contexer sends to the coding agent is now masked like the copy it keeps.** A repair
  prompt quotes the page, so before this an `[auth]` password or a key the app displayed could
  reach the coding agent. The masker knows the `[auth]` passwords and codes, the key and token
  variables Contexer knows by name, and OpenAI, OpenRouter and Google key shapes; other secrets a
  page prints are not recognised. A password that is also an ordinary word is replaced wherever
  that word stands in the prompt.
- `~/.contexer/` is created owner-only (mode 0700 on POSIX) whichever file `contexer setup` saves
  first. Before, saving a model measurement first created it with the default mode. An existing
  folder is left as it is; on Windows the mode does nothing.

## 0.6.0 — 2026-11-26

The first release on PyPI: `uv tool install contexer-agent`.

An audit of the whole system on 2026-11-24: [what was found](docs/production/audit.md),
[the research behind the plan](docs/production/research.md), [the roadmap](docs/production/roadmap.md)
and [the tickets](docs/production/tickets.md).

### Added

- **A brief before the first coding turn.** With a model configured, a Planner reads the project
  (read-only, the Diagnoser's `read_file` and `grep`) and its `TaskBrief` is added after the first
  instruction: files to change, files to read first, what to reuse, the order of work, the edge cases
  the checks imply, what must not change. The goal, the checks and the rules are still written by
  code and are the same bytes with or without it. File names in the brief must exist inside the
  project; `.env`, `.contexer/`, absolute and `../` paths are dropped. With no model, a spent budget,
  a Planner that fails, or `contexer run --no-plan`, the instruction is sent as before. The Planner's
  calls count against the run's budget and are in the estimate; `[agents.planner]` sets its model
  and `max_steps` (default 12). Not measured yet: whether the brief lowers the number of repair
  rounds (`BRIEF-2`).
- **`contexer mcp`: Contexer inside the coding agent you already use.** A Model Context Protocol
  server on stdio with four tools: `contexer_checks` (the approved contract), `contexer_verify`
  (replay it in a browser and say what was seen), `contexer_brief` (the instruction for it) and
  `contexer_status` (the last run). No tool approves a contract, edits one or changes a setting, and
  a contract is named by its id, never by a path. Adds the dependency `mcp>=2.3,<3.0`.
- **CI on Ubuntu, Windows and macOS.** Ubuntu runs everything, as before. Windows and macOS run
  lint, the type check and every test that starts no browser on each push. All three install the
  package cleanly with pipx and follow steps 1 and 2 of `docs/try-it.md` (`contexer --version`,
  `contexer setup --browser`, `contexer demo` ending in `6 verified, 1 refuted`). The seeded-bug
  benchmark runs on all three once a week and when started by hand. pip downloads and the
  Playwright browsers are cached. Known: on macOS the benchmark missed one seeded bug
  (`shop/load-crash`) in its first run; it caught all 46 on Ubuntu and Windows.
- `pytest --no-browser` skips a test at the moment it starts a browser and runs every other test
  whole, for a machine with no Chromium.
- **A stop hook: the agent cannot say "done" while an approved check fails.**
  `contexer init --agent claude-code` (or `codex`) adds a Stop hook to the agent's project settings,
  keeping what is there. The hook runs `contexer hook stop`, which replays the approved contracts
  and refuses the stop with what the browser saw. After three refusals in a row it lets the stop
  through and says the work is not proven. Nothing is replayed when no file and no contract changed
  since the last pass. OpenCode has no hook that can refuse a stop, and `init` says so.
- **`contexer init --agent NAME` sets a coding agent up in one command.** Beside the stop hook it
  registers the MCP server (`.mcp.json` for Claude Code, `.codex/config.toml` for Codex) and writes
  the agent's instructions (a skill for Claude Code, a marked section of `AGENTS.md` for Codex and
  OpenCode): read the checks first, verify before saying done, never edit `.contexer/`. Existing
  files are kept. It warns when `contexer` is not on the PATH.
- A `contexer_verify` that passes every approved contract is remembered, so the stop hook does not
  replay the same files again when the agent stops.
- **[What Contexer sends, and what it does not do](docs/data-and-limits.md).** One page for a
  security review: which command calls which model, what each prompt contains, what is kept out
  and where that stops, every other network destination, what stays on disk, and what Contexer
  does not control about the coding agent it starts. Each row names the code behind it. No code
  changed.
- **`contexer runs prune --keep N`: remove old runs.** Run folders and snapshots were never removed.
  Prune keeps the newest N runs (20 by default), lists the rest with their sizes, asks, then removes
  those folders and their snapshots and collects the snapshot repository, reporting the space freed.
  `--dry-run` only lists; `--yes` does not ask; with no terminal and no `--yes` nothing is removed.
  It removes nothing while a run holds the project's lock (exit 2). A stopped run that can still be
  resumed is kept unless `--include-unfinished` is given. It deletes only run folders directly inside
  `.contexer/runs` and never follows a symlink or a junction. `contexer runs` itself is unchanged.

### Fixed

- **What the app prints is masked before it is kept.** A dev server that printed a key or the test
  account's password at start-up had it written to `server.log` and `result.json`, shown in the
  report, and sent to the model provider in the Diagnoser's task and to the coding agent in the
  repair prompt. Each line is now masked as it is recorded, so every reader of the log gets the
  masked text.
- **The task an agent is given is masked, not only what its tools return.** The diff, the failure
  report and the log tail in the first message of an agent's prompt went to the provider as built.
  A task with no secret in it is sent unchanged, byte for byte. For that to hold, the `sk-...` key
  shape now has to start a word: a test id or a class name such as `task-remaining-count-label-wide`
  was masked from `sk-` on, in tool results and transcripts too.
- **Check drafting without tools marks and masks what the app says.** The page, the project summary
  and the front-end source excerpt went to the drafting model with no `<untrusted>` marker and no
  masking (`contexer verify` with a goal, `contexer contract draft`, and `contexer issue draft` and
  `contexer run` when no crew model is configured). They are now wrapped and masked like in every
  agent's task, and the injection tests cover this channel.
- **In `contexer run`, the agents know the `[auth]` password.** The Intent agent, Triage, the
  Diagnoser and the Reviewer were given no list of secrets, so a page, a diff or a failure that
  showed the test account's password sent it to the provider. They get the same list `contexer test`
  gives its Tester. The Intent agent and the Challenger of `contexer test`, and the Intent agent of
  `contexer issue draft`, get it too.
- **`contexer run --issue N` reads the issue as GitHub shows it.** It built the goal from the raw
  title and body, so an HTML comment or invisible characters in an issue reached the agents unseen
  by the person who ran it. It now uses the same reading as the Actions path.
- The masker knows the `[auth]` password, the exact values of the key variables Contexer knows by
  name, and three key shapes; `SECURITY.md` and `docs/architecture.md` now say that, and what passes
  unmasked.
- **A run could end as succeeded on checks that had since been corrected.** Attempt 1 passed, the
  review asked for one repair, the checks were corrected, and a later attempt that failed the new
  checks was undone back to attempt 1 and reported as proven. Approving changed checks now drops
  that earlier pass.
- A run stopped while its checks were replaying, then resumed, recorded "App did not start: None"
  and paid for a repair of nothing. The app is started again.
- The project's file list shown to the Intent agent and the coding agent listed `.contexer/runs`
  first and walked `node_modules`.
- The warning about OpenRouter's free daily requests now covers Contexer's own agents and compares
  what is left with the most model calls the run can make.

- **A tool call a model wrote out as text is no longer taken for its answer.** The Reviewer given
  `{"name": "read_file", "arguments": {}}` as text ended as "no notes" and the Diagnoser with no
  lead, both marked `ok`. Text is an answer only when it has a field of the answer; a printed tool
  call, or JSON with none of the fields, is sent back with the reason.
- A tool call whose arguments are not valid JSON gets an error result under its own id. Before, the
  next request carried a call with no result, which OpenAI-style providers refuse.
- A reply cut off at the output limit is told so, with the limit, and the transcript records why
  each reply ended.
- Corrections are counted in a row, not over an agent's whole run: two are allowed, and a reply
  without a mistake starts the count again. Three narrated steps in a long Tester run no longer end it.
- **A run that hits a fault in Contexer still ends as a run.** It ended in a traceback with no
  `run.json` and the files left mid-attempt. Now the files go back to the best attempt or to how
  they were, the unfinished work is kept as a snapshot, `run.json` and the report are written with
  the new end state `internal_error` (exit code 3), the traceback is kept in the run folder as
  `crash.txt` with keys masked, and nothing is committed or pushed.
- **A check that fails is replayed once more, after the reset.** One that passes the second time is
  marked flaky: it counts as passed, no repair turn is spent on it, and the report, the terminal and
  the pull request name it. A pull request with a flaky check is opened as a draft, because a slow
  page and an intermittent bug look the same. **A check that really fails now takes two replays**,
  so a failing run is slower. `CheckRunner(replay_failed=False)` turns it off.
- `run.json`, each attempt's result and the marker of a stopped run are written to a temporary name
  and renamed, so a kill in the middle of a write leaves the old file whole. A run file that cannot
  be read is a plain "cannot be continued" on resume.
- The run lock is created with an exclusive open: of two runs started at the same moment exactly one
  goes on. `contexer test` takes the same lock.
- A sign-in that breaks outside its own steps (the browser closing, say) is reported as "could not
  sign in" instead of ending the command.

### Security

- A check's `goto` refuses an address a browser reads differently from Python (`http://other\@app/`),
  one with a user name in it, and one with `${NAME}` in it. **This can break a hand-written
  contract** whose `goto` contains `${NAME}`.
- A check stops at the first step after the page has left the app, so nothing is typed on another
  site. The sign-in from `contexer.toml` may still pass through one.
- `[auth]` cannot name a repository token, a model key or a tracing key.
- The model's search tool no longer follows a link or a junction out of the project or into a
  closed folder, and credential files (`.npmrc`, `.netrc`, `*.pem`, `id_rsa`, `.aws/`, any `*.env`)
  are closed to it.
- A hook or a setting planted in `.contexer/shadow.git` is not run by a snapshot, a diff or a
  restore.

- **The hand-off no longer runs what an agent left for git.** The repository's settings and hooks are
  noted before any agent runs. A changed `.git/config` stops the hand-off; a changed or new hook is
  not run, and the pull request says so. A hook that was there before still runs on your machine,
  without the repository token in its environment. In GitHub Actions no hook runs at all.
- **Every `.env` goes through one filter.** The file nearest the working folder was loaded as it was
  when any command started. Names that steer git, the GitHub client, proxies and certificates are
  never taken from a file, and an endpoint (`OPENAI_BASE_URL`, `CONTEXER_LLM_BASE_URL`,
  `AZURE_OPENAI_ENDPOINT`) is taken only when its key comes from the same file. **This can break a
  setup** that exports a key and keeps only the endpoint in `.env`: export both, or put both in the file.
- **The secret scan before a push reads everything that is staged.** It read the first 200,000
  characters of the run's diff, which a lockfile change alone can fill.
- **The contract that is committed is the one that was approved.** Files that define done are checked
  again when the run ends and put back if the app's own code changed them, and a contract file that
  differs from what the run approved is not committed.

Still open: [docs/production/audit.md](docs/production/audit.md) section 5.2.

## 0.5.0 — 2026-11-21

The [agentic harness](docs/agentic/architecture.md). Contexer now has its
own agents: one works out what you meant, one uses the app like a person,
one looks for the cause of a failure in the code, one decides what to try
next, one reads the diff. None of them decides whether the work is done:
that is still a check replayed by code. `contexer test` is new, and
`contexer run` has one loop that can wait for you, stop and resume.

### Live runs (2026-11-19, Claude Code, Contexer's agents on Azure `gpt-5.4`)

On [HealthCare.Ai](https://github.com/murtuza777/HealthCare.Ai), a React 19
and Vite app with a Cloudflare Worker, a local database and email sign-in.
Contexer had never been run on it and nothing was tuned for it.

| Run | Outcome | Attempts | Cost | Time |
| --- | --- | --- | --- | --- |
| `contexer test` on the public pages | No confirmed bugs; 5 working behaviours confirmed by replay; 1 question for the person | 20 Tester steps | not recorded | not recorded |
| `contexer run --pr`: a message for an empty or malformed email at sign-in | Passed: 3 of 3 checks, no review notes, [pull request #4](https://github.com/murtuza777/HealthCare.Ai/pull/4) | 1 | $0.85 for Claude Code, about 9,000 tokens for Contexer's agents | 4 min 5 s |
| `contexer run --pr` behind sign-in, frontend and Worker: first try | **Failed**, nothing proven. The test account stopped at a consent screen, so no check could run, and Contexer paid for three coding turns before ending | 3 | $6.26 | not recorded |
| The same change, second try | Passed: 4 of 4 checks, [pull request #6](https://github.com/murtuza777/HealthCare.Ai/pull/6). The review found that the change had removed a delete confirmation to make a check pass | 2 | $3.35 for Claude Code, about 50,000 tokens for Contexer's agents | 6 min 45 s |

The failed run is why a sign-in is now tried before anything is spent, and
the review note is why any high-severity note makes the pull request a
draft. The checks of these runs were approved with `--yes`, not read by a
person first. Details: [docs/agentic/phase-5.md](docs/agentic/phase-5.md).

Not run for this release: macOS, Codex live, and the issue flow against a
real GitHub issue.

### Security

Found by an independent review of the code before release; details and what
is still open are in [docs/agentic/readiness.md](docs/agentic/readiness.md).

- A check step reads only `CONTEXER_TEST_*` and the variables `[auth]` names
  from the environment, and a replayed `goto` cannot leave the app. **This
  can break a hand-written contract** that types another `${NAME}`.
- The dev server, the dependency install and `[app] reset` get no repository
  token. The project `.env` is read once and cannot set the names that steer
  git or the GitHub client.
- What git ignored stays out of snapshots whatever happens to `.gitignore`;
  a revert no longer deletes an ignored file.
- A change that adds a secret is committed locally and never pushed.
- Checks approved with `--yes` are recorded as not reviewed by a person, and
  the pull request is a draft that says so.

### Added (terminal)

- **A new run view.** One line per attempt, one for what the agent did, one
  for the verdict, with the checks that failed and what the browser saw
  under it. In a terminal, a block redrawn in place shows every check with
  its state, what is happening now, and the time and money so far. Tool
  calls stay out of the log unless `--verbose`.
- **`contexer run --json`**: the run as one JSON event per line, for CI and
  other tools. The last event has the exit code, the report and the pull
  request.

### Added (reliability)

- The issue flow: an approval given before the draft last changed is
  refused; the draft is found with a personal token too; hidden text in an
  issue does not reach the agents; pull request text from the app or a
  model is inert.
- The gate names a contract that the pull request itself changed.
- `--resume` lists the files it put back, and `contexer restore RUN
  --before-resume` returns them. The budget carries over a resume.
- `accept_dialog` and `dismiss_dialog` steps: a check can answer a browser
  confirmation, and one nobody answered is named in the failure.
- One run at a time per project; a plain message for a failed snapshot, a
  missing git or a port already in use.
- `contexer runs --stats`: how runs ended and what a proven run cost.
- **A first run without a browser.** A new install has no Chromium, and
  the fix Contexer printed (`python -m playwright install chromium`) fails
  after `uv tool install` or `pipx`, where `python` is another Python.
  `contexer setup --browser` installs it with the right one and needs no
  key; every hint and `contexer doctor` name that command; `contexer demo`
  offers the download to a person and then goes on. Found by following
  `docs/try-it.md` from a wheel in a clean environment.

### Changed

- **One run loop.** `contexer run`, `contexer issue` and `contexer demo
  --fix` run the graph. The loop of 0.4 is removed (see Removed).
- `docs/try-it.md` is rewritten around `contexer test` and the new
  `contexer run`. The earlier multi-agent plans moved to
  `docs/archive/multi-agent/`.
- A pull request is opened as a draft when the review holds a
  high-severity note of any kind, not only a security one.

### Added

- **Cost controls** (Phase 5). `[agents]` in `contexer.toml`: `max_usd`,
  one budget for the coding agent and Contexer's agents together
  (`--max-usd` on the command line); prices for a provider that reports
  none; a model and a step cap per agent. A run prints what it can use at
  most before it starts and what each agent used when it ends, and ends
  `budget_exhausted` on its best attempt when the budget runs out.
- **A sign-in check before anything is spent.** With `[auth]` configured,
  a sign-in that does not work ends the run before the first coding turn.
- **Checks are drafted from the signed-in app** and from the pages the
  goal names, not from the landing page.
- **A run behind a sign-in on a real project.**
  [HealthCare.Ai pull request #6](https://github.com/murtuza777/HealthCare.Ai/pull/6):
  a change across the frontend and the Worker, 2 attempts, 4 of 4 checks
  proven, $3.35. The Reviewer found that the change had removed a delete
  confirmation to make a check pass.
- **Security pass, first part** (Phase 5).
  - An injection suite: twelve hostile strings through every channel to
    every agent. It found that the repair prompt for the coding agent
    carried what the app printed unquoted; that is fixed.
  - OpenCode is denied edits under `.contexer/`, as Claude Code is.
  - `contexer run` and `contexer doctor` warn about an environment file
    git does not ignore and about a secret in a committed file.
- **First runs on a real project.** `contexer test` and `contexer run --pr`
  on [HealthCare.Ai](https://github.com/murtuza777/HealthCare.Ai), an app
  Contexer had not seen. The run opened
  [pull request #4](https://github.com/murtuza777/HealthCare.Ai/pull/4)
  there: one attempt, 3 of 3 checks proven, $0.85 of Claude Code.
- **The Reviewer: a passing run is read before it is handed over** (Phase 4
  of the agentic harness, graph engine).
  - A scan of the diff by code finds secrets, focused or skipped tests,
    deleted tests, removed assertions and leftover debug code. The
    project's own `test`, `lint` and `typecheck` scripts are run with a
    time limit and without credentials in their environment. With a model,
    the Reviewer agent reads the diff with read-only tools.
  - What code saw can get one more repair turn. If that turn breaks a
    check it is undone and the pass stands. What the model wrote is advice
    and never starts a repair. No note changes a verdict.
  - `contexer run --no-review` turns it off. The notes are in the report
    and in `run.json`.
  - `contexer bench --suite reviewer --agent scan|reviewer`: ten planted
    issues and ten clean diffs. The scan alone flags 4 of 10 with no false
    high-severity note; with the Reviewer on Azure gpt-5.4, 10 of 10 and
    one false high ([results](bench/reviewer-results/reviewer.md)).
- **Pull requests and issues on the graph engine.**
  - The pull request description adds what was understood, each attempt
    with what was decided after it, and the review's notes. A
    high-severity security note keeps a proven run a draft.
  - `contexer issue build --engine graph` (or `CONTEXER_ENGINE`).
  - With the graph engine and a model, `contexer issue draft` uses the
    Intent agent: the comment shows what it understood and its questions.
    `/contexer answer <text>` from someone with write access drafts the
    checks again with the answer applied.
  - An issue's text is quoted as data, under a fixed preamble, in every
    prompt it reaches. A contract drafted from an issue records where its
    goal came from (`origin`).
- **`contexer bench --suite repair`: the two engines, measured.** Each seeded
  bug goes to a coding agent once per engine; fixed means the gate passed.
  `--repair-only` makes every fix a repair, `--model` picks the coding
  model, `--engine`, `--bug`, `--limit` and `--rounds` narrow the run. With
  OpenCode on Azure gpt-5.4 both engines fixed 46 of 46 bugs with one repair
  each; the graph took 17% longer. The bugs were too easy for that model to
  tell the engines apart
  ([results](bench/repair-results/opencode-azure-gpt-5.4.md)).
- **`contexer run --engine graph`: the closed loop as a graph** (Phase 3 of
  the agentic harness, opt-in; `classic` is still the default). Also
  `CONTEXER_ENGINE=graph`.
  - **Stop and continue.** `contexer run --resume RUN` continues a run that
    was stopped with Ctrl+C or whose process died, from a checkpoint in the
    run folder. The files are reset to the last snapshot first. It refuses
    when a contract, the intent or `contexer.toml` changed while the run was
    stopped.
  - **Approval inside the run.** With a model configured, the Intent agent
    drafts the checks and the run waits: `y`, `n`, or type what to change.
    A typed correction redrafts the checks and asks again;
    `--resume RUN --correct "..."` does the same for a stopped run. Changed
    checks are never built against until they are approved.
  - **Triage.** After an attempt that does not pass, a model chooses the
    next move (repair in the same session, a fresh approach, roll back to
    the best attempt, ask you, stop) among the moves code lists as legal.
    An answer outside that list falls back to the 0.4 rules. No move can end
    a run as succeeded: only the gate's pass does, and it is checked again
    when the run ends.
  - **The Diagnoser in the loop.** The repair prompt still carries what the
    browser saw; the Diagnoser's likely cause is added as a marked lead.
  - The report and `run.json` list each Triage decision and who made it, the
    intent, and what each of Contexer's agents used.
  - With no model configured for Contexer's own agents the graph applies
    the 0.4 rules; every controller test runs on both engines.
- New dependencies: `langgraph` and `langgraph-checkpoint-sqlite`.
- **Guardrails**, built on one rule: assume the model is compromised. A
  page, a file or a saved skill can carry text written to steer it, so each
  guardrail is a property of the code, tested with a scripted model that
  does what an attacker wants (`tests/test_guardrails.py`,
  `docs/agentic/hardening.md`).
  - **A budget per run**, shared by every agent: `[limits] tokens` and
    `cost_usd` in `contexer.toml`, `contexer test --max-tokens N`, default
    1,500,000 tokens. A run that reaches it stops calling the model; what
    was found is still replayed and the fix prompt is written from the
    facts. `result.json` lists what each agent used.
  - At most 25 tool calls are run from one reply, and the same call four
    times in a row is refused.
  - **The browser stays on the app.** `goto` to another origin is refused;
    an action that leaves the app's origin is undone and not recorded;
    pop-ups are closed.
  - `contexer test --url` to a host that is not this machine or a private
    network needs `--allow-remote`: the Tester clicks and submits for real.
  - The Diagnoser's brief is validated before it reaches the fix prompt
    (files must exist inside the project; cause and instruction are
    capped), and the prompt tells the coding agent what a model-written
    section may not ask for.
  - Skills are capped in size and number, `--no-skills` ignores them, and
    whatever a run adds to the intent is printed.
  - Text from the app is marked as untrusted in every prompt.
  - The tamper guard covers `contexer.toml` as well: it names the command
    Contexer runs to start and reset the app.
- A tool audit in `docs/architecture.md`, enforced by a test: which agent
  has which tool, and that none of them can write to the project.
- A held-out benchmark app, `bookings`, that no prompt was tuned on. **It
  showed that the Tester's zero false alarms did not generalise: 3 of 6
  bugs found, and a bug reported on correct code in 2 of 4 runs.** Two
  guards were added because of it and it was measured again: 0 false
  alarms in 4 runs, still 3 of 6 found. `bench/RESULTS.md` has all three
  measurements and why the last two are not held-out evidence.
  - **The Challenger**: after replay, one model call reviews each
    confirmed bug and can set it aside as the tester's doing, with a
    reason that is shown. It can only remove.
  - **When the app said why**: a failed check records the messages the
    app is showing. A bug whose check failed while the app displayed a
    message is listed for you with that message and not reported as a
    bug. Decided by code, with no model.
- `ruff` and `pyright` run in CI before the tests. The package is type-clean on Windows, Linux and
  macOS, and modules no longer call each other's private functions.
- **The loop without a coding agent in the middle.** `contexer test` now
  understands the goal, tests against it, and writes the fix prompt; you
  paste the prompt into any coding tool and run `contexer test --again`.
  - **Intent** (`.contexer/intent/<feature>.md`): the goal, the behaviours
    derived from it, your corrections and the assumptions taken, as
    Markdown you can edit and commit. The Intent agent asks at most 3
    questions, each only where two readings of the goal would be tested
    differently; `--yes` takes the likeliest reading and records it.
    `--correct "deleting should ask first"` records a correction, updates
    only the checks it affects, and tests again. The tamper guard covers
    the intent like a contract.
  - **Fix prompt** (`fix-prompt.md`, printed, `--copy` for the clipboard):
    the Diagnoser reads the project (read-only) for the likely cause. The
    facts in the prompt (steps, expected, actual, exceptions) are inserted
    by code from the replay, word for word; the cause is labelled a
    hypothesis. With no cause found the prompt is still complete.
  - **`--again`**: replays the checks the last run confirmed, with no model.
    If any still fails it says which and stops; if all pass it explores.
  - **Project skills** (`.contexer/skills/<name>.md`): up to 3 things per
    run the Tester learned about operating the app, given to later runs as
    advice. A skill containing a secret is refused.
  Live on the demo app with Azure `gpt-5.4`: 3 bugs confirmed, a fix prompt
  naming the `refesh()` typo, a one-line fix by a coding agent from the
  pasted prompt, and `--again` green on all 6 saved checks. Skills are
  built and safe, and **no saving from them has been shown**: over twelve
  runs on the sign-in fixture the Tester took a median of 17 steps without
  skills and 18.5 with three saved ones, with identical runs differing by
  ten steps or more. See `docs/agentic/phase-2.md`.
- **`contexer test "what the app should do"`**: the Tester agent uses your
  running app in a real browser against the intent you state, then every
  finding is replayed by code in a fresh browser. Only findings that
  reproduce are shown: confirmed bugs, confirmed working behaviours, and a
  count of the ones that did not reproduce. No coding agent is involved and
  nothing in the project is changed. Options: `--url`, `--steps`, `--model`,
  `--provider`, `--save` (keep the confirmed checks as a draft contract),
  `--json`, `--open`. Exit codes: 0 no confirmed bugs, 1 confirmed bugs,
  2 could not test, 3 error, 130 stopped with Ctrl+C.
- **Azure AI Foundry** as a provider (`azure`): set `AZURE_OPENAI_API_KEY`,
  `AZURE_OPENAI_ENDPOINT` and use your deployment name as the model. The
  endpoint is accepted however the portal showed it. Azure and OpenAI are
  sent `max_completion_tokens`; Azure's current models refuse `max_tokens`.
- The Tester reports behaviour the intent does not mention (does data
  survive a reload?) as **questions**, shown apart from the bugs. A live run
  had reported one as a bug; only a broken stated behaviour or an outright
  failure is a bug.
- `reset` returns the fresh page, so the Tester does not spend a step asking
  for it, and the Tester tests a behaviour that acts on one item of a list
  with at least two items. With one task in the list, a delete that removes
  the wrong task looked correct.
- **Browser tools** (`browser/tools.py`, `browser/recorder.py`): `snapshot`,
  `click`, `fill`, `press`, `select`, `check`, `uncheck`, `hover`, `goto`,
  `read_errors`, `screenshot`, `expect` and `reset`, on one page that reuses
  the project's sign-in. They are the verbs of the check language and act
  through the code that replays checks, so every action is recorded as a
  `Step` and every `expect` as a replayable observation. A target that
  matches nothing comes back as an error with the page's snapshot; typed
  passwords are masked in what the model reads and in the transcript.
- **The Tester** (`crew/tester.py`, `crew/prompts/tester.md`): tests each
  stated behaviour and then the edge cases (empty input, twice, undo, reload,
  signed out). A finding points at one `expect` result; code copies the steps
  and the expectation from the recording and refuses a finding the
  observation does not support. Findings recorded before a step or time
  limit are kept.
- **Freeze and replay** (`browser/freeze.py`): a finding becomes a `Check`
  and is replayed twice with `CheckRunner`. A bug is confirmed when its check
  is refuted both times, a working behaviour when it passes both times;
  anything else goes to `unconfirmed.json` with the reason. Confirmed checks
  form a draft contract.
- `contexer bench --suite tester --agent tester` measures the Tester on the
  seeded bugs. **First numbers, Azure AI Foundry `gpt-5.4`, 2026-11-17: 25
  of 40 seeded bugs found, 0 false alarms in 22 runs on correct code**, 11
  findings rejected because the correct app fails their check too, 14.0M
  input tokens. One run per variant. Detail and the reasons for each miss
  are in `bench/RESULTS.md`.
- The tester benchmark counts a finding on a seeded bug that the correct app
  also fails as **rejected**, apart from a **false alarm** (a finding on
  correct code).
- **Chat models that can call tools** (`llm/chat.py`). `chat_model(provider,
  model)` builds a LangChain chat model for every provider in the catalog,
  with the same keys and precedence rules as the drafting model: one class
  for all OpenAI-compatible providers, Anthropic's own for Anthropic. New
  dependencies: `langchain-core`, `langchain-openai`, `langchain-anthropic`
  (and through them `anthropic` and `tiktoken`); `openai` is now 2.45 or
  newer. LangChain is imported only when an agent runs.
- **`run_agent`** (`crew/base.py`): the one loop every Contexer agent runs
  in. Model call, tool calls, results, repeat, until the model hands in an
  answer that fits the agent's schema or a limit set in code is reached
  (steps, time, output tokens, two corrections of an invalid answer). A tool
  that raises is an error result for the model, not the end of the run.
  `tests/fakes.py` has the scripted chat model the agent tests use.
- **Agent transcripts** (`crew/transcript.py`): `agents/<name>.jsonl` in the
  run folder, one line per model call and tool call with timing and token
  counts. Secrets are masked with the checks' redaction, in the transcript
  and in tool results before the model reads them.
- Optional Langfuse tracing: `pip install "contexer-agent[tracing]"` and set
  `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. Without them the package
  is never imported and nothing leaves the machine.
- **The tester benchmark**: `contexer bench --suite tester --agent stub`. An
  agent gets each fixture app's goal (not its contract) and the running app;
  its findings are replayed by code. A bug counts as found only when the
  finding fails on the buggy app and passes on the correct one; a finding
  that fails on correct code is a false alarm; one that does not reproduce
  is dropped and counted. The stub agent reports nothing, so the suite runs
  with no model: 0 of 40 found, 0 false alarms. Results are written to
  `bench/tester-results/`. `contexer bench` without `--suite` is unchanged.
- `contexer doctor` says whether the model in use can call tools, from the
  provider's own model list. A model that cannot gets an error that names it.
- A link checker for the Markdown in this repository
  (`pytest tests/test_docs_links.py`): relative links and heading anchors,
  no network.

### Removed

- **The classic engine**, the run loop of 0.4. It stayed as `--engine
  classic` until the graph had fixed the same seeded bugs (46 of 46 on
  each). `--engine graph` and `CONTEXER_ENGINE=graph` are still accepted;
  any other name is refused before anything runs, with a message that
  says so. **This can break a script or a workflow** that sets
  `CONTEXER_ENGINE=classic`: remove the variable. `contexer bench --suite
  repair` has no `--engine` any more and reports one row.
- **The interactive shell.** `contexer` with no command now prints the help.
  The shell was an earlier, separate chat agent
  that no command used; Contexer drives Claude Code, Codex and OpenCode
  instead. Removed with it: `runtime/`, `tools/`, `safety/`, `state/`,
  `context/`, `mcp/`, `project/`, the shell's settings
  (`CONTEXER_APPROVAL_POLICY`, `CONTEXER_REDACT_TOOL_OUTPUT`,
  `CONTEXER_PROTECT_TOOL_OBSERVATIONS`, `CONTEXER_MAX_TOOL_OUTPUT_CHARS`,
  `GITHUB_PERSONAL_ACCESS_TOKEN`, `GITHUB_TOOLSETS`, `GITHUB_READ_ONLY`,
  `LOG_LEVEL`, `VERBOSE`, `OPENCODE_TIMEOUT`), and the streaming and
  tool-calling code in the model providers, which only the shell used.

### Fixed

- **Security: Next.js 16.4.6** in the website and in the `guestbook-next` benchmark fixture. The website
  was on 16.3.5, inside the range of a critical advisory and several others; its production
  dependencies now audit clean. The fixture was on 16.4.2 (GHSA-mfr8-8qww-v76h, GHSA-vc7v-qv4w-wrv8).
  Dependabot now watches npm in the website and both JavaScript fixtures; before, nothing did.
- The Tester sees the email or user name of the test account again. Every
  value the sign-in typed was masked, which turned "Welcome,
  demo@example.com" into dots and hid a page that greets the member by email
  instead of by name. Only passwords, tokens and one-time codes are masked.
- A bug must say which words of the intent it breaks (`violates`), and code
  checks that the quote is in the intent; the one exception is a failed
  `no_errors`. This closes the gap that let "I would have built it
  differently" through as a bug.
- `expect` accepts `count` with `equals`, which is how models write it.
- A console line about a request the server refused (HTTP 400 on empty
  input) is no longer a crash. On the guestbook fixture it was reported as a
  bug on the correct app; only an uncaught exception counts.
- The tester benchmark survives an agent that fails on one variant; that run
  is reported and not scored.
- An app started by Contexer no longer inherits the markers of an agent
  session (`AI_AGENT`, `CLAUDECODE`, `CLAUDE_CODE_*`). Started from a coding
  agent's terminal, Next.js stopped `next dev` to show an upgrade notice and
  the app "did not start".

### Changed

- Docs: product research is in `docs/product/`, and the LangGraph study sits
  with the multi-agent plans as `docs/multi-agent/langgraph-port.md`. The raw
  research notes are gone; the market research report keeps their findings.
- Docs: `docs/roadmap.md` and the product plan no longer describe the removed
  interactive shell or `workflow/loop.py` as existing.

## 0.4.0 — 2026-10-28

From a goal or a GitHub issue to a pull request that carries its proof, a
terminal and a website that show only what is real, and the problems the
first live runs exposed, fixed.

### Packaging

- **Packaged for PyPI as `contexer-agent`** (`uv tool install contexer-agent`,
  `pipx install contexer-agent` or `pip install contexer-agent`); the command
  is still `contexer`. `contexer` on PyPI is a different project. The package
  is published when the `v0.4.0` tag is pushed; until then, install from
  GitHub.
- An MIT `LICENSE`, shipped in the wheel with the third-party notices, and a
  PyPI page (`PYPI.md`).
- `release.yml` builds and checks the package on every push and publishes it
  on a version tag through PyPI trusted publishing.
- `docs/architecture.md`: every module, data format, algorithm, constant and
  security measure in one technical reference.
- The guide covers Windows install failures: a `pip` launcher left by an
  uninstalled Python, and `contexer` "not recognized".

### Live run (OpenCode + `nvidia/nemotron-3-ultra-550b-a55b:free`, 2026-10-27)

- **The todo app's counting bug, with `--pr`:** the agent read four files and
  fixed the count in `app.js` in 81 s; Contexer proved 7/7 checks, committed
  only `app.js` to `contexer/todo-basics` and pushed it, in 91 s. The remote
  was local, so no pull request was opened on GitHub yet.

### Added

- **`contexer run --pr`** ends in a pull request: a branch
  `contexer/<contract>`, one commit with only the files the run changed and
  the approved contract, and a description that lists every check with its
  verdict, the regression replay, the attempts and the cost. Proven runs are
  ready for review; unfinished ones open as drafts that say what still
  fails. The checkout is checked before anything is spent.
- **`contexer run --issue N`** takes the goal from a GitHub issue; the pull
  request closes it.
- **Issues to pull requests on GitHub.** `contexer init --issues` adds a
  workflow: label an issue `contexer` and the checks are posted on it; a reply
  of `/contexer approve` from someone with write access builds, proves and
  opens the pull request, while one comment follows the run live. Also
  `contexer issue draft|build|event`, and the `contexer-agent/contexer-agent/issue`
  action.
- **`contexer restore RUN --attempt N | --stopped | --undo`** brings back any
  snapshot a run took.
- `--agent scripted --model turns.json` replays file edits, to try a setup
  end to end without a model.
- `contexer setup` checks that Chromium starts and offers to install it, so
  a first run does not fail at its first check.
- **Docs:** `docs/try-it.md` walks a user through install, setup, the demo and
  a first run on their own app, saying what each step should show, and a
  developer through the tests, the benchmark and the scripted agent.
- **Website:** `website/`, rewritten to show real output only (the old page
  promised installers that do not exist and called working agents
  "upcoming").

### Changed

- **One terminal design for every command.** No boxes, so output reads the
  same in a terminal, a CI log and an issue. Colour only means something:
  green proven, red refuted, yellow needs a person. Summaries are aligned
  key–value blocks with short paths. While the agent works, or the checks
  run, a live line shows the elapsed time and the tool calls so far.
  `contexer --help` groups commands by task and starts new users at
  `contexer setup`.

### Fixed

- **Ctrl+C** stops the coding agent at once. Before, Claude Code and Codex kept
  editing files after Contexer exited on Linux and macOS, and an OpenCode
  server kept working on the session. A stopped run puts back the best attempt
  or the project as it was, keeps the unfinished work, and exits 130.
- **OpenRouter's free limit.** `contexer run` reads how many free requests are
  left before it starts, stops when none are, and asks when fewer than 25
  are. When a limit stops a run anyway, the result says so and names the
  command that continues.
- `contexer run` in a home folder or a drive root is refused instead of
  snapshotting everything in it.
- A folder without an `index.html` (a bare `main.py`, say) is no longer taken
  for a static site; `contexer init` asks for its start command instead.
- `contexer init` printed "set .start there", dropping `[app]`.
- Long goals no longer cut a commit subject mid-word.
- With `--dir` pointing at another project, keys saved by `contexer setup`
  beat that project's `.env`; the project's `.env` now wins, and an exported
  variable still wins over both.
- The website's `src/lib/site.ts` was hidden by the root `.gitignore`, so a
  fresh clone of the website did not build.

### Security

- Coding agents get no GitHub token in their environment, and the issue
  workflow checks out without stored credentials: issue text reaches the
  agent's prompt, and only Contexer pushes.
- Only the workflow's own comment counts as the drafted checklist; a comment
  that imitates it is ignored.

## 0.3.0 — 2026-10-26

Bring your own key, any of 14 providers, and the first live end-to-end runs:
a free model built features through OpenCode, and Contexer proved them,
including one that needed a repair round.

### Live runs (OpenCode + `nvidia/nemotron-3-ultra-550b-a55b:free`)

- **Signed-in members app, "delete a project":** built in 101 s, then 5/5 new
  checks and 6/6 existing ones passed with no repair.
- **React + Vite, "edit an expense":** the agent hung on its own
  `npm run dev &` until the 15-minute turn limit. Contexer proved its change
  anyway: 9/9, including the 6 existing checks.
- **Clean `pip install` from GitHub, then `contexer setup`, then `contexer run`:**
  2 of 8 checks failed on the first attempt. Contexer sent the evidence back,
  the agent repaired it, and the result was 8/8 in 111 s.

### Added

- **Bring your own key.** `contexer setup` picks a provider, takes your key
  without echoing it, lets you choose a drafting model from the provider's
  own list, and tests that model with one real request before saving
  anything. Supported: OpenRouter (free models included), Anthropic, OpenAI,
  Google Gemini, Groq, DeepSeek, Mistral, Together AI, xAI, Fireworks,
  Cerebras, NVIDIA, a local Ollama, and any OpenAI-compatible endpoint.
  Settings and keys live in `~/.contexer/`, never in a project, and the coding
  agent inherits the key: Claude Code for Anthropic, Codex for OpenAI,
  OpenCode for the rest. `contexer setup --show` prints them with keys masked.
- **`contexer models`** lists a provider's models with context size, free
  models and tool support, plus `--free` and `--search` filters.
  `--providers` lists every provider and the keys you already have.
- Every draft names the model that wrote it, and warns when a router or
  fallback answered instead of the model that was asked for.

- **Codex.** `contexer run --agent codex` (or `[agent] name = "codex"`) drives
  `codex exec --json` in the `workspace-write` sandbox, resumes the same
  thread for repair turns, and reports progress and edited files. Codex
  reports no cost, so `--budget` does not apply to it.
- **`[app] reset`**, a command run before every check that puts server-side
  data back, because checks share the app's database. A failing reset blocks
  its check instead of refuting it. The drafting guide also asks for unique
  names for created items.
- **Benchmark:** `guestbook-next`, a Next.js 16 app whose entries live on the
  server, started through `npm ci` and `next dev`.
- **Free end-to-end runs.** With only `OPENROUTER_API_KEY`,
  `contexer run "GOAL" --agent opencode` uses
  `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`. The first live run
  (2026-10-26) built a feature in a signed-in app that passed all 5 new
  checks and the 6 existing ones. Tested with OpenCode 1.4.3 and 1.19.4.
- **OpenCode progress.** Each tool call (`read app.js`, `edit app.js`,
  `bash npm test`) is shown while the turn runs, instead of only "working".

### Changed

- **Drafting default.** With an OpenRouter key, drafts now come from
  `nvidia/nemotron-3-ultra-550b-a55b:free` instead of `openrouter/free`. That
  model caught 33/40 seeded bugs with 0/164 false failures across 7 apps,
  where the router varied between 25% and 83% per run. It falls back to the
  router when unavailable. `OPENROUTER_MODEL` still overrides it.
- For apps started with their dev server, the first load waits up to 60 s and
  checks wait 2.5× longer, because pages and API routes compile on first use.
- The coding agent is told not to install browsers or run its own end-to-end
  tests; Contexer runs the checks.

### Fixed

- On Windows, a configured command with a quoted path (for example
  `"C:\Program Files\nodejs\node.exe" app.js`) failed with "is not
  recognized", because `cmd.exe` cannot read `\"`-escaped quotes.
- `--agent opencode` without `--model` used OpenCode's own free model,
  which refuses headless use.
- The project's `.env` is loaded before drafting and before the coding agent
  starts, so a model key kept there reaches both, also with `--dir`.
- On Windows, a launcher that starts its program at once (npm's
  `opencode.cmd`) escaped the kill-on-close job, so `opencode serve` kept
  running after Contexer stopped. Processes now start suspended until they
  are inside the job.
- A timed-out OpenCode turn is aborted, so the agent cannot keep editing
  files while Contexer checks them.
- A repair turn no longer re-lists the previous turn's OpenCode tool calls.

### Performance

- The GitHub Action caches Chromium and skips `apt` when the browser already
  starts (it does on GitHub's Ubuntu images). The gate went from about 10
  minutes to 37 s on this repository.

## 0.2.0 — 2026-10-25

Real projects: apps behind a login, React and Vite through their own dev
server, a choice of drafting model, and a setup check.

### Added

- **Apps behind a login.** `[auth]` in `contexer.toml` describes the sign-in
  flow in the check DSL. Contexer signs in once per run and starts every check
  signed in; `"login": false` runs a check as a signed-out visitor. `${NAME}`
  values come from the environment or the project's `.env`.
- **Draft preview.** `contract draft` and `run "GOAL"` try the drafted checks
  on the app as it is and show, before approval, which already pass, which
  fail (expected vs actual) and which cannot run yet.
- **Drafting model choice.** Anthropic, OpenAI or OpenRouter, chosen by
  `[compiler]` in `contexer.toml`, `CONTEXER_LLM_PROVIDER`, or the first key
  set.
- **`contexer doctor`.** Checks Python, Chromium, git, Node, the drafting
  model, coding agents, the project's start command, its contracts and its
  sign-in secrets, and prints the fix for each problem.
- **Benchmark:** a signed-in `members` app and a React 19 + Vite 8
  `budget-react` app started through `npm ci` and its dev server. 35/35
  seeded bugs caught across six apps, 0/248 false-failing checks.

### Changed

- Dependencies install from the lockfile exactly (`npm ci`,
  `pnpm install --frozen-lockfile`), so a gate run never rewrites it, and are
  reinstalled when an agent changes `package.json` or a lockfile.
- A missing Chromium is reported as the install command instead of "app
  unreachable".
- The benchmark starts every fixture the way `contexer verify` starts a
  project. A clean run whose app does not start now counts as a false
  failure, and a bug that stops the app counts as flagged, not missed.

### Security

- Password fields and typed `${NAME}` values are masked in `result.json`,
  `report.html` and the repair prompts sent to the coding agent's model.
  Playwright's ARIA snapshot used to include them.
- Signed-in checks keep no Playwright trace unless `--trace on` is passed,
  because a trace records the session cookie and CI uploads traces.

### Fixed

- When an agent's change broke the app without stopping it (for example the
  sign-in flow), the repair prompt said nothing about why no check ran.
- A failed dev-server restart after a revert aborted the whole run.

## 0.1.0 — 2026-10-16

The acceptance gate: contracts compiled from a goal and approved by a person
(sha256), proven in Chromium, a bounded repair loop over Claude Code or
OpenCode with snapshots, keep-best and a tamper guard, regression replay, a
`contexer/acceptance` commit status and a reusable GitHub Action, the
self-contained HTML report, and the seeded-bug benchmark.
