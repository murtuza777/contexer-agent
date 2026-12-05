# Tickets, 2026-11-24

The backlog behind [roadmap.md](roadmap.md), from the findings in
[audit.md](audit.md). Paths are under `src/contexer/` unless they start
with `tests/`, `bench/` or `docs/`.

These are proposals. GitHub issues are opened after the owner has read
this file, as for the earlier phases.

Priority: **P0** blocks the closed beta. **P1** is needed for the claims
the product makes or for the issue flow. **P2** is wanted before a public
launch. **P3** is later. Effort: S up to two days, M up to a week, L more.

Every ticket is done when: its tests were written first and failed, they
pass, the full suite, lint and type checks pass, the documents that
describe the behaviour say what the code now does, and the change is in
the changelog.

Not listed: what was fixed on 2026-11-24 ([audit.md](audit.md) §4).

| Milestone | Tickets |
| --- | --- |
| A | SEC-1, SEC-2, SEC-3, SEC-4, REL-1 |
| B | REL-2, REL-3, REL-4, REL-5, REL-6, REL-7 |
| C | SEC-5, SEC-6, SEC-7, SEC-8, SEC-9, SEC-10, REL-8 |
| D | MOD-1, MOD-2, MOD-3, MOD-4, MOD-5, EVAL-1, EVAL-2, EVAL-3 |
| E | COST-1, COST-2, COST-3, COST-4, OBS-1, OBS-2, OBS-3, OBS-4, CTX-1, CTX-2, CTX-3, CTX-4 |
| F | INT-1, INT-2, BRIEF-1, BRIEF-2, CTX-5, DX-1, DX-2, DX-3, DX-4, DX-5, DOC-1 |
| G | AGT-1, AGT-2, AGT-3, AGT-4 |
| H | REL-9, REL-10, REL-11, DOC-2, CLN-1 |
| I | COST-5, COST-6, COST-7, COST-8, CTX-6, MOD-6, MOD-7, MOD-8, EVAL-4, EVAL-5, REL-12 ([cost.md](cost.md)) |
| J | AGT-5, AGT-6, AGT-7, SEC-11, REL-13, REL-14, REL-15, REL-16, REL-17, REL-18, DX-6, DX-7; open: CLN-2 ([field test](field-test-2026-12-02.md)) |
| K | DX-8, MOD-9, DX-9, DX-10; open: MOD-10 (first setup as a new user, 2026-12-03) |
| L | REL-21, REL-22, REL-23, REL-27, REL-28, REL-29, SEC-12, DX-13, DX-16, DX-17, DX-20; open: DX-15 (half) and the rest of GitHub issues 155 to 180 (five audits, 2026-12-04) |

Critical path: SEC-1 → SEC-2 → SEC-4 → REL-1 → REL-3 → REL-5 → INT-1 →
INT-2 → DX-1 → DX-3 → DOC-1 → REL-11. BRIEF-1 runs beside INT-1.

---

## Security

### SEC-1 The hand-off does not run the project's hooks or settings with a token
- **Done 2026-11-24.** See [audit.md](audit.md) §5.2 and the changelog.
- **Type.** Security. **Priority.** P0. **Effort.** M. **Depends on.** Nothing.
- **Problem.** `github/handoff.py` runs `git add`, `commit` and `push` with
  the whole environment and the project's own `.git/hooks` and
  `.git/config`. The coding agent can write both. For a push the
  environment also carries the auth header.
- **User impact.** In the issue flow, text in an issue can steer the agent
  to plant a hook that reads the repository token.
- **Do.** One helper for every git call Contexer makes on the project's
  repository: hooks path set to an empty place, no file-system monitor, no
  credential helper, an environment without repository tokens for
  everything except the push. Record a hash of `.git/config` and
  `.git/hooks` before the first agent turn and refuse to hand off when
  they changed, naming the files.
- **As built.** No setting was needed. A hook that was there before the
  run still runs on a person's machine, without the repository token; a
  hook that is new or changed since the run began is not run and the pull
  request says so; in Actions no hook runs.
- **Files.** `github/handoff.py`, `checkpoint/shadow.py` (reuse
  `_NO_PROGRAMS`), `graph/context.py`.
- **Accept.** A scripted agent plants `pre-commit` and `pre-push` hooks
  that write `$GITHUB_TOKEN` to a file; after a hand-off to a local remote
  the file does not exist, and the hand-off says the hooks changed.
- **Tests.** `test_handoff_does_not_run_project_hooks`,
  `test_handoff_refuses_when_git_config_changed_during_the_run`.

### SEC-2 One filtered loader for `.env`
- **Done 2026-11-24.** See [audit.md](audit.md) §5.2 and the changelog.
- **Type.** Security. **Priority.** P0. **Effort.** S. **Depends on.** Nothing.
- **Problem.** `cli/__init__.py` and `config/settings.py` call
  `load_dotenv` on the nearest `.env` with no filter, before the filtered
  loader in `config/project.py`. Names that steer git, GitHub, the
  interpreters and the model endpoint are all taken.
- **User impact.** A committed `.env`, or one the coding agent wrote, runs
  a program at the next snapshot or sends the person's key to another host.
- **Do.** Remove the two generic loads; route both through the filtering
  function. Refuse also `*_BASE_URL`, `*_PROXY`, `SSL_CERT_*`,
  `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`, `GH_HOST`, `GITHUB_*`,
  `OPENCODE_SERVER_URL`, unless the key for that provider comes from the
  same file.
- **Files.** `cli/__init__.py`, `config/settings.py`, `config/project.py`.
- **Accept.** With a `.env` that sets `GIT_SSH_COMMAND`, `GIT_CONFIG_COUNT`
  and `GITHUB_API_URL`, none is in the environment after any command
  starts. A `.env` with a model key and that provider's base URL still
  works.
- **Tests.** `test_cli_startup_does_not_take_steering_names_from_dotenv`.

### SEC-3 The contract that is committed is the one that was approved
- **Done 2026-11-24.** See [audit.md](audit.md) §5.2 and the changelog.
- **Type.** Security. **Priority.** P1 (P0 for the issue flow). **Effort.** S.
- **Problem.** The tamper guard runs once, after the agent's turn. Code
  that runs later can rewrite the contract file; `cli/run_cli.py` reloads
  it from disk and the hand-off commits it.
- **User impact.** A pull request whose body lists the real checks and
  whose committed contract, replayed by every later gate run, asserts
  nothing.
- **Do.** Run the guard again in `finalize` and immediately before
  `git add`. Write the contract file from the approved object in memory
  before committing. Never rebuild the hand-off's contract with
  `store.load`.
- **Files.** `graph/nodes.py`, `cli/run_cli.py`, `github/handoff.py`.
- **Accept.** A scripted dev server rewrites the contract after start; the
  committed file equals the approved contract and the run reports
  tampering.
- **Tests.** `test_contract_changed_after_the_guard_is_not_committed`.

### SEC-4 The secret scan covers every changed file
- **Done 2026-11-24.** See [audit.md](audit.md) §5.2 and the changelog.
- **Type.** Security. **Priority.** P0. **Effort.** S.
- **Problem.** `prescan` reads `outcome.diff`, cut at 200,000 characters.
- **User impact.** A key added after a large lockfile change is pushed.
- **Do.** Scan per changed file from the snapshot repository, streamed and
  uncapped. A file that cannot be scanned (binary, too large) is named,
  and the change is not pushed unless the file is one git would ignore.
  The Reviewer's scan uses the same path.
- **Files.** `checkpoint/shadow.py`, `github/handoff.py`, `graph/nodes.py`,
  `crew/reviewer.py`.
- **Accept.** A 300 KB lockfile change plus a key in `src/z.js`: not pushed.
- **Tests.** `test_secret_after_a_large_lockfile_is_not_pushed`.

### SEC-5 The search tool cannot hang the process
- **Type.** Security, reliability. **Priority.** P1. **Effort.** S.
- **Problem.** `(a|a)*$` and relatives pass the nested-quantifier guard;
  `re` holds the interpreter lock, so no timeout or budget check runs.
- **Do.** Search for the literal text by default; a regular expression
  only when the model asks, run in a subprocess with a two-second limit
  per call.
- **Files.** `crew/diagnoser.py`.
- **Accept.** `(a|a)*$` against a 60-character line returns within two
  seconds with an error the model can read.
- **Tests.** `test_grep_alternation_backtracking_is_bounded`.
- **Built 2026-11-26**, in `crew/diagnoser.py: project_tools`, so for the
  Diagnoser, the Planner and the Reviewer. Literal search by default;
  `regex=true` runs in a separate Python process that is killed at the
  limit; one search has 2 seconds for the walk and the matching, in both
  modes, and a search that runs out returns what it found and a line that
  says so. Tests: `test_grep_alternation_backtracking_is_bounded` and three
  more in `tests/test_diagnoser.py`. Open: nothing in the ticket. Not
  checked: a live model (whether it sets `regex` when it should); the
  2-second assertion is on wall-clock time and was run on Windows only
  before the pull request.

### SEC-6 Issue text: what the agents read is what a person sees
- **Type.** Security. **Priority.** P1. **Effort.** S.
- **Problem.** Unicode tag characters (U+E0000 to U+E007F), bidi isolates
  and the soft hyphen pass `visible_text`. `/contexer draft` checks no
  role in code.
- **Do.** Remove every character of category Cf, Co and Cn. Require write
  access for a draft started by a comment, as `build` does.
- **Files.** `github/issues.py`, `cli/issue_cli.py`.
- **Accept.** A goal with tag characters reaches the agents without them;
  a draft by a commenter with read access is refused with a sentence.
- **Tests.** `test_tag_characters_are_removed_from_an_issue_goal`,
  `test_a_draft_by_comment_needs_write_access`.
- **Built 2026-11-26.** `github/issues.py: visible_text` removes every
  character of category Cf, Co and Cn and the variation selectors; a draft
  asked for in a comment (`/contexer draft`, `/contexer answer`) needs
  write access (`cli/issue_cli.py: _writers_only`); the drafting prompt
  used when no tool-calling model is configured quotes a goal from an issue
  as data (`workflow/criteria.py`). Open: a character newer than the
  Unicode tables of the running Python counts as unassigned and is removed;
  emoji built from joiners or tags show as their parts; `contexer issue
  draft N` typed at a terminal has no commenter and is not checked. Not
  checked: the role check against the real GitHub (tested against the fake
  one).

### SEC-7 The app's processes get only the keys the project gave them
- **Type.** Security. **Priority.** P2. **Effort.** S.
- **Problem.** `child_env` strips repository tokens only. Keys saved by
  `contexer setup` reach every install script.
- **Do.** Drop from `child_env` what `apply_user_settings` added, and
  `LANGFUSE_*`. Keep what the project's `.env` or `[app] env` sets.
- **Files.** `procutil.py`, `config/user.py`.
- **Accept.** A dev server started by Contexer does not see a key that
  exists only in `~/.contexer/credentials.toml`.
- **Tests.** `test_dev_server_env_has_no_setup_credentials`.
- **Built 2026-11-26.** `procutil.py: child_env` (the dependency install,
  the dev server and the reset command) drops what `contexer setup` added
  and every `LANGFUSE_*` variable; a project `.env` that holds the same
  value as setup counts as the project's (`config/user.py:
  given_by_project`). Open: a key that is exported, or set in the project's
  `.env`, still reaches the app's processes (the ticket's rule); what the
  coding agent inherits (`agents/claude_code.py: agent_env`) is unchanged
  and waits on the owner; an app under test that needs a key only `contexer
  setup` saved no longer gets it.

### SEC-8 Pull request text is inert everywhere
- **Type.** Security. **Priority.** P2. **Effort.** S.
- **Problem.** The commit subject and the title use the raw goal; bare
  URLs and reference-style links stay live.
- **Do.** Pass the subject and title through `_inert`; break `://` and
  `www.`; escape `[` in quoted text.
- **Files.** `github/handoff.py`.
- **Accept.** A goal ending "closes #12" cannot close issue 12.
- **Tests.** `test_commit_message_cannot_close_other_issues`,
  `test_bare_urls_in_a_pull_request_body_are_inert`.
- **Built 2026-11-26**, in `github/handoff.py` (`_plain`, `_inert`, `_code`,
  `_md`) with `tests/test_handoff_inert.py`. Covers the title, the commit
  subject and body, every field of the body, `Handoff.note` and
  `HandoffError`. Added beyond the ticket: `evidence/report.py: _data_uri`
  inlines only an image from the run's folder. Open: not checked against
  GitHub's own renderer; lists and rules inside the quoted goal still
  render; a URL in a note printed in the terminal or in `--json` has a
  zero-width space after `https:` and does not copy as a working link; the
  `contexer test` report calls `_data_uri` without the run folder.

### SEC-9 Small hardening
- **Type.** Security. **Priority.** P2. **Effort.** M.
- **Do, one commit each.** Create the credentials file with mode 600 and
  its folder with 700. Cap skills on load and add `.contexer/skills` to the
  guard. Require the draft marker at the start of a comment and never in a
  status comment. Reference a release tag, not `@main`, in the workflow
  templates. Pin third-party Actions by commit. Pass Action inputs through
  `env:`. Add upper bounds to `openai`, `pydantic`, `python-dotenv`,
  `httpx` and `playwright`.
- **Files.** `config/user.py`, `skills/store.py`, `github/issues.py`,
  `cli/init_cli.py`, `.github/workflows/`, `action.yml`, `pyproject.toml`.
- **Tests.** One per item, named for what it refuses.
- **Built 2026-11-26**, four of the seven items, in one commit:
  `credentials.toml` is created with mode 600 and `~/.contexer` with 700
  when `config/user.py` creates it; skills are capped on load (30 files,
  8,000 bytes each); `ContractGuard` puts back `.contexer/skills/*.md`,
  outside the digest a resume compares, and recreates a deleted contracts
  folder; the draft marker must start the comment. Open: a release tag in
  the workflow templates (`cli/init_cli.py` still says `@main`; the pull
  request says no tag exists, and `v0.6.0` was pushed the same day),
  Actions pinned by commit, Action inputs through `env:`, upper bounds on
  `openai`, `pydantic`, `python-dotenv`, `httpx`, `playwright`. Also open:
  `llm/capabilities.py: save_measurement` creates `~/.contexer` with the
  default mode when `contexer setup` measures a model before it saves the
  key, so the folder is not 700 then (the file is still 600); the
  "tampered" sentence in `graph/nodes.py` does not mention skills; a skill
  edited by hand while a run is in progress is undone and ends that run as
  tampered (the pull request also names `contexer test`, which cannot run
  then: it takes the run's lock); with more than 30 skill files the
  first 30 by name are read. Not checked: the two POSIX-only tests of the
  file mode had not run anywhere before the pull request.
- **After it, 2026-11-27, the Actions follow-ups** (pull request 72, no
  ticket of their own). Third-party actions are pinned by commit, with the
  version in a comment, in `action.yml`, `issue/action.yml`,
  `issue/publish/action.yml`, the dogfood gate (`acceptance-gate.yml`) and
  the templates in `cli/init_cli.py`; no `run:` script there reads
  `${{ inputs.* }}` or `${{ github.event.* }}`, the inputs arrive through
  `env:`; `openai`, `pydantic`, `python-dotenv`, `httpx` and `playwright`
  have an upper bound at their next major version; the status comment's
  headline and progress lines are made plain (`_plain` from
  `github/handoff.py`); `[agents.<name>]` is applied in the issue flow.
  Open: the same pins in `ci.yml` and `release.yml`; the templates still
  reference this repository's own actions at `@main`; the footer of the
  status comment is still the caller's own markdown. The folder mode left
  open above (`save_measurement` creating `~/.contexer` with the default
  mode) was closed the same day by pull request 79: see the note under
  `OBS-2`.

### SEC-10 Build with no write token, push from a second job
- **Type.** Security, architecture. **Priority.** P1. **Effort.** L.
  **Depends on.** SEC-1, SEC-3.
- **Problem.** In Actions the coding agent runs in a job that holds a
  write token. Every fix so far removes a way to read it; this removes the
  token.
- **Do.** The issue workflow becomes two jobs. The first has
  `contents: read`, runs the build and the proof, and uploads the change
  as a patch with the run folder. The second has the write token, runs no
  project code, checks the patch touches nothing under `.github/` or
  `.contexer/contracts` other than the approved contract, applies it and
  opens the pull request.
- **Files.** `issue/action.yml`, `cli/init_cli.py`, `cli/issue_cli.py`,
  `github/handoff.py`.
- **Accept.** The hostile-repository suite passes with the token absent
  from the first job's environment, checked by the job itself.
- **Tests.** The workflow run on a sandbox repository (REL-8).
- **Built 2026-11-27.** The issue workflow is two jobs: `build`
  (`contents: read`, `issues: read`) runs `contexer issue event
  --hand-over` and uploads the outcome and the change as a patch; `publish`
  (write token, no model key, no project code) runs `contexer issue
  publish`, re-reads the approval from the event and the issue, validates
  the patch from a temporary index (`github/handoff.py: publish_patch`),
  re-runs the secret scan, commits with `commit-tree` and opens the pull
  request. The first job refuses to build when the API reports its token
  can push (`github/api.py: GitHubClient.can_push`). A workflow written
  before this (one job, `hand-over` unset) behaves as before. Open: **the
  workflow has not been run on GitHub** (`REL-8`), so the ticket's Accept
  line (the hostile-repository suite with the token absent) is met only by
  local tests; the second job shows the first job's report of the checks
  and cannot replay them; no status comment while the build runs; the
  first job's check of its own token is a best effort (when the API's
  answer has no `permissions.push` the build goes on); the draft comment
  does not neutralise mentions in a model's check descriptions; paths
  other CI systems read (`.circleci/`, `.gitlab-ci.yml`) are not refused;
  `ci.yml` and `release.yml` are not pinned by commit yet. Not checked:
  artifact upload and download between the jobs, `inputs.hand-over` in a
  composite step's `if:`, the `publish` job's condition after a failed or
  skipped `build`, the permission API with a read-only token; macOS and
  Linux for the new git code outside CI.

---

## Reliability

### REL-1 Release 0.5.1
- **Type.** Release. **Priority.** P0. **Effort.** S. **Depends on.**
  SEC-1, SEC-2, SEC-4. **Needs the owner.**
- **Do.** Register the trusted publisher for `contexer-agent` on PyPI.
  Decide the licence ([roadmap.md](roadmap.md) §7). Bump to 0.5.1, tag,
  let the workflow publish. Install from PyPI on a clean machine.
- **Accept.** `uv tool install contexer-agent` then `contexer demo` works
  on a machine that never had the repository.
- **Done 2026-11-26, as 0.6.0.** The work merged since 0.5.0 was more than a patch, so the
  first release is 0.6.0. The publisher was registered by the owner; the tag `v0.6.0`
  published through `release.yml`. Checked: `pip install contexer-agent==0.6.0` from PyPI in
  a new environment on Windows, then `contexer --version` and `contexer demo`. Open: the
  licence decision, and the same check on a machine that never had Contexer's browser.

### REL-2 A malformed or cut-off tool call is answered, not ignored
- **Type.** Bug. **Priority.** P1. **Effort.** S.
- **Problem.** `crew/base.py` reads `reply.tool_calls` only. A reply with
  `invalid_tool_calls` gets a human-message correction, and the next
  request carries a tool call with no result.
- **Do.** Answer each invalid call with an error tool message under its
  id. Record the finish reason; when it is "length", say the output was
  cut off and by how much the limit can be raised.
- **Files.** `crew/base.py`, `crew/transcript.py`.
- **Accept.** A scripted reply with one valid and one invalid call: the
  valid one runs, the invalid one gets an error result, the agent goes on.
- **Tests.** `test_an_invalid_tool_call_gets_a_tool_result`.
- **Done 2026-11-25.** The message names the limit; no setting raises it yet (`MOD-1`). See [audit.md](audit.md) §5.1 and the changelog.

### REL-3 Text is an answer only when it is the answer
- **Type.** Bug. **Priority.** P0. **Effort.** S.
- **Problem.** `_from_text` accepts any JSON object when every field of
  the answer has a default. A model that prints a tool call as text ends
  the Reviewer as "no notes" and the Diagnoser with no lead, status `ok`.
- **User impact.** With a weak model, a review that silently reviewed
  nothing.
- **Do.** Accept a text answer only when it has at least one field of the
  expected answer. An object shaped like a tool call goes to MOD-3 when
  that exists, and until then is an invalid answer with a correction.
- **Files.** `crew/base.py`, `llm/structured.py`.
- **Accept.** The Reviewer given `{"name":"read_file","arguments":{}}` as
  text does not return `ok`.
- **Tests.** `test_a_printed_tool_call_is_not_a_final_answer`, for each of
  the five answer types.
- **Done 2026-11-25.** See [audit.md](audit.md) §5.1 and the changelog.

### REL-4 Corrections are counted per mistake
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** Two corrections for an agent's whole run.
- **Do.** Reset the count after a valid step; keep a cap on corrections in
  a row. Say in the transcript how many were used.
- **Files.** `crew/base.py`.
- **Accept.** Three narrated steps spread over a 40-step run do not end it;
  three in a row do.
- **Tests.** `test_corrections_reset_after_a_valid_step`.
- **Done 2026-11-25.** See [audit.md](audit.md) §5.1 and the changelog.

### REL-5 A run that crashes still ends as a run
- **Type.** Reliability. **Priority.** P0. **Effort.** M.
- **Problem.** An unexpected exception in a node is re-raised: a
  traceback, no `run.json`, the files left mid-attempt.
- **Do.** Catch at the engine: restore the best attempt or the baseline,
  write `run.json` with a new end state `internal_error` and the
  exception's one line, keep the traceback in the run folder, exit 3, and
  say how to report it. `session.py` catches more than `SignInError`.
- **Files.** `graph/engine.py`, `cli/run_cli.py`, `controller/models.py`,
  `gate/session.py`, `evidence/report.py`.
- **Accept.** A node made to raise: the files are as before the run, the
  report exists, the exit code is 3.
- **Tests.** `test_an_exception_in_a_node_restores_and_reports`.
- **Done 2026-11-25.** See [audit.md](audit.md) §5.1 and the changelog.

### REL-6 A check that fails is replayed once more
- **Type.** Reliability. **Priority.** P1. **Effort.** M.
- **Problem.** One replay decides. A flaky check costs a coding turn.
- **Do.** A failed check is run again after its reset. Passing the second
  time marks it `flaky`: shown, counted, and not sent to the coding agent
  as a failure.
- **Decide first.** Whether a flaky pass counts as proven. Proposed: it
  does for the run and holds the pull request as a draft with the check
  named, because a real intermittent bug looks the same.
- **Files.** `verification/runner.py`, `verification/checks.py`,
  `gate/decision.py`, `controller/shared.py`, `evidence/report.py`.
- **Accept.** A fixture app that fails a check on the first load only: no
  repair turn; the report says flaky. The gate benchmark's catch rate is
  unchanged and its time is measured.
- **Tests.** `test_a_check_that_passes_on_the_second_replay_is_flaky`.
- **Done 2026-11-25**, with the proposed answer to *Decide first*: a flaky
  pass counts for the run and holds the pull request as a draft. The owner
  can still reverse that. Not done: the gate benchmark's time was not
  measured on this machine (CI runs the seeded-bug benchmark).

### REL-7 Files a resume depends on are written whole; one lock for both commands
- **Type.** Reliability. **Priority.** P2. **Effort.** S.
- **Do.** Write `run.json`, the per-attempt result and `stopped.ref` to a
  temporary name and rename. A file that cannot be read on resume is a
  `ResumeError` with a sentence. Create the lock with exclusive open.
  `contexer test` takes the lock.
- **Files.** `controller/shared.py`, `graph/context.py`, `graph/engine.py`,
  `checkpoint/lock.py`, `cli/test_cli.py`.
- **Tests.** `test_a_truncated_run_file_is_a_resume_error`,
  `test_two_starts_at_once_take_one_lock`.
- **Done 2026-11-25.** See [audit.md](audit.md) §5.1 and the changelog.

### REL-8 The issue flow, run on a real repository
- **Type.** Reliability. **Priority.** P1. **Effort.** M. **Depends on.**
  SEC-10. **Needs the owner** to create a private sandbox repository.
- **Do.** Open an issue, comment `/contexer draft`, approve, and follow it
  to a proven pull request on GitHub Actions. Then repeat with each case
  of the hostile-repository suite.
- **Accept.** The outcomes, with links, are in the changelog.

### REL-9 Three more real projects
- **Type.** Evaluation. **Priority.** P1. **Effort.** L.
- **Do.** Three apps on different stacks (one not React, one with a
  server-rendered framework, one with a real database). For each: `test`,
  then a `run` whose checks a person reads before approving. Record
  outcome, attempts, cost, time and what had to be configured.
- **Accept.** The results are in `bench/RESULTS.md`, failures included.

### REL-10 Codex, live
- **Type.** Reliability. **Priority.** P2. **Effort.** S.
- **Do.** Install the Codex CLI; run the demo repair and one HealthCare.Ai
  change. Record cost reporting (it is 0 today) and whether a write to
  `.contexer/` is stopped by anything but the guard.
- **Accept.** The result is in the changelog; `COST-1` covers what it shows.

### REL-11 Release checklist and gates in CI
- **Type.** Release engineering. **Priority.** P1. **Effort.** M.
  **Depends on.** DX-3, EVAL-3.
- **Do.** A release workflow that refuses to publish unless the gates in
  [roadmap.md](roadmap.md) §8 hold on the tagged commit, and attaches the
  benchmark results to the release.
- **Files.** `.github/workflows/release.yml`, `bench/`.
- **Accept.** A tag on a commit that fails the gate benchmark does not
  publish.
- **Built 2026-11-26**, in `bench/gates.py` and the `gate` and `release`
  jobs of `release.yml`; the checklist is in `bench/README.md`. The gate
  job runs the gate benchmark on the tagged commit and requires the CI run
  on the same commit to have passed; `publish` needs it. Open: **the
  workflow has not been run** (no tag was made for it), so the accept line
  rests on the script's tests and on GitHub's rule for `needs`; the
  repair, reviewer and tester gates need a model key and are a person's
  step, not enforced; the release benchmark runs on Ubuntu only; PyPI
  trusted publishing is `REL-1`.

---

## Models

### MOD-1 A capability record per model
- **Type.** Architecture. **Priority.** P1. **Effort.** M.
- **Problem.** The catalog knows providers, not models. Every agent
  assumes native tool calling, parallel calls and a large window.
- **Do.** `ModelCapabilities`: context window, native tools, parallel
  calls, strict schemas, vision, cached-input pricing, input and output
  price, and where each fact came from (provider catalogue, measured,
  assumed). Filled from OpenRouter's catalogue where it is the provider,
  from a small table Contexer ships for models it has measured, and from
  `check_tool_calling` (which exists and is unused) otherwise. `contexer
  setup` and `contexer doctor` show it; an agent is built from it.
- **Files.** `llm/catalog.py`, `llm/discovery.py`, `llm/chat.py`,
  `cli/setup_cli.py`, `cli/doctor_cli.py`, `crew/base.py`.
- **Accept.** `contexer doctor` prints, for the configured model, each
  capability and its source. A model with no tool calling is refused
  before a run with the reason.
- **Tests.** Recorded catalogue replies; a model with each capability absent.
- **Built 2026-11-26**, in `llm/capabilities.py: ModelCapabilities`, with a
  source per fact: filled from OpenRouter's catalogue, from
  `catalog.MEASURED_MODELS` (one row: `gpt-5.4`, tool calling) and from one
  tool call by `contexer setup`, kept in `~/.contexer/models.json`. Shown
  by `doctor` and `setup`; a model known not to call tools is refused with
  the reason by `contexer test`, and `contexer run` says the reason and
  goes on under rules. Open: `crew/base.py` does not read the record, so no
  agent is built from it yet (`capabilities_of(model)` is there for it); no
  measured row has a window or a price until `EVAL-1`; `doctor` does not
  measure. Not checked: any live provider; the catalogue rows in the tests
  are written in the shape of OpenRouter's reply, not captured from it.

### MOD-2 Validate a tool call and send the error back once
- **Type.** Model compatibility. **Priority.** P1. **Effort.** S.
  **Depends on.** REL-2.
- **Do.** Check arguments against the tool's schema before running it.
  On failure return the validation error as the tool's result, with the
  schema's required fields named. Count repaired calls per agent in the
  transcript and in `run.json`.
- **Files.** `crew/base.py`, `crew/transcript.py`.
- **Accept.** A scripted model that sends a wrong argument type gets the
  error and succeeds on its second call; the count is 1.
- **Tests.** `test_a_tool_call_with_bad_arguments_is_repaired_once`.
- **Built 2026-11-26.** Arguments are validated before the tool runs
  (`crew/base.py: _bad_arguments`), the error names the tool's required
  fields, and repaired calls are counted in `AgentResult`, the transcript
  and `run.json`. Open: `contexer test` does not put the count in its
  `result.json`; the count in `run.json` is read from the trace at the end
  of the run, not carried in the graph state, and a stopped and resumed run
  was not tested for it; a tool described by a plain JSON schema is not
  checked (no tool in the code base is one).

### MOD-3 Tool calls a server returned as text
- **Type.** Model compatibility. **Priority.** P1. **Effort.** M.
  **Depends on.** REL-3, MOD-1.
- **Problem.** Local servers often return call-shaped JSON or XML in the
  message text with no tool call.
- **Do.** When a reply has no tool call and its text holds exactly one
  object or tag block that names a tool the agent has, treat it as that
  call, mark it `text-fallback` in the transcript, and count it. Off for
  models whose record says native tools are reliable.
- **Files.** `crew/base.py`, `llm/structured.py`.
- **Accept.** Recorded replies in the shapes Ollama, llama.cpp and vLLM
  produce for Qwen, Gemma and gpt-oss each run the right tool.
- **Tests.** One per recorded shape; one that a quoted example in prose is
  not run.
- **Built 2026-11-27.** One call in a template's tags at the end of a
  reply, or as the whole reply in JSON or `tool_code`, is run on a model
  whose record does not vouch for native tool calling
  (`llm/structured.py: parse_printed_call`, `crew/base.py: _text_call`):
  off when `native_tools` is true from a catalogue or a measurement, on
  when it is assumed or false. Only the agent's own tools, never `submit`,
  never from a reply that was cut off or that carries the untrusted
  marker. Counted in `AgentResult.text_fallback_calls`, marked
  `text_fallback` on the transcript's tool line and `text-fallback` in the
  trace, which closes that item under `OBS-1`; with `CTX-3` it is the first
  use `crew/base.py` makes of the record of `MOD-1`. Open: the shapes come
  from documentation, not from recorded server replies (the Accept line
  asks for recorded ones); JSON after prose is still corrected, not run;
  `run.json` does not carry the count yet.

### MOD-4 Strict, flat schemas and strict provider routing
- **Type.** Model compatibility. **Priority.** P2. **Effort.** S.
- **Do.** Every tool schema: no extra properties, every field required,
  optional ones nullable. Send `require_parameters: true` on OpenRouter so
  a provider without tools is never chosen. Do not depend on parallel
  calls.
- **Files.** `browser/tools.py`, `crew/diagnoser.py`, `crew/*.py`,
  `llm/chat.py`.
- **Accept.** A test walks every tool schema and fails on an optional
  field without a null type.
- **Built 2026-11-27.** Strict schemas on the wire for every tool and
  every answer (`crew/base.py: wire_schema`, `llm/structured.py:
  strict_parameters`; test: `tests/test_tool_schemas.py`), tolerant
  reading (a null for a field that does not take null is read as left
  out), and `provider.require_parameters: true` on OpenRouter
  (`llm/chat.py: chat_model_from`). The tools' own pydantic schemas are
  unchanged. Open: the `strict` flag of a function is not sent, so no
  provider is asked to enforce a schema; no live provider has been tried;
  the effect on output tokens and on weaker models is not measured (a
  bench run on the release model should be compared with the last one
  before this ships); whether a refusal by OpenRouter for want of a
  provider is recognised by `tool_calling_error` is not known.

### MOD-5 `[agents]` settings reach every agent
- **Type.** Bug. **Priority.** P1. **Effort.** S.
- **Problem.** `[agents.tester]` and `[agents.challenger]` are never used;
  `max_steps` reaches two agents; `provider` without `model` is silently
  ignored.
- **Do.** `contexer test` reads `[agents]`. `max_steps` applies to every
  agent. A setting that cannot be applied is an error at start.
- **Files.** `cli/test_cli.py`, `cli/run_cli.py`, `config/project.py`,
  `crew/triage.py`, `crew/intent.py`, `graph/context.py`.
- **Accept.** `test_each_agent_runs_on_the_model_it_was_given` extended to
  the Tester and the Challenger.
- **Built 2026-11-26.** `contexer test` reads `[agents]` (model and
  `max_steps` for intent, tester, challenger, diagnoser); Triage, Intent
  and the Challenger take `max_steps`; a model that cannot be built, a
  provider with no model and an unknown provider are errors at start.
  Since 2026-11-27 `graph/nodes.py` passes `max_steps` to Intent and
  Triage in `contexer run` (pull request 76; test:
  `test_the_step_caps_the_project_sets_for_intent_and_triage_reach_them`)
  and the issue flow uses the per-agent models (`cli/issue_cli.py` calls
  `run_cli.crew_models`, pull request 72). Nothing open.

---

## Evaluations

### EVAL-1 The model matrix
- **Type.** Evaluation. **Priority.** P1. **Effort.** L. **Depends on.**
  MOD-1, MOD-2, EVAL-3.
- **Do.** Run the tester suite on the held-out app and two others, and the
  reviewer suite, on six models: the current baseline, Claude Haiku 5.5,
  DeepSeek V4.1 Flash, GLM-5.3-Flash, Qwen3.6-35B on a local server, and
  gpt-oss-20b on Ollama. Five repeats each. Record found, false alarms,
  repaired and text-fallback tool calls, tokens, cost, time.
- **Files.** `bench/tester.py`, `bench/reviewer.py`, `cli/bench_cli.py`,
  `bench/RESULTS.md`.
- **Accept.** The table is published with intervals and its total cost,
  and `llm/catalog.py` ships the measured rows.
- **Needs.** Keys for the hosted models and a machine for the local ones.

### EVAL-2 A weak coding model, with and without Contexer
- **Type.** Evaluation. **Priority.** P1. **Effort.** M. **Depends on.**
  EVAL-3.
- **Problem.** The repair suite is too easy for a strong model to show
  whether Triage and the Diagnoser earn their cost, and nothing measures
  the claim that Contexer makes a cheap model usable.
- **Do.** On the repair suite's 46 bugs, with OpenCode on two cheap
  models: (1) one turn with the goal and no Contexer; (2) Contexer's loop
  with rules only; (3) the loop with Triage and the Diagnoser. The outcome
  is the same in all three: the contract replayed at the end.
- **Accept.** Proven rate, attempts, cost per proven fix and cost of
  failed runs for each arm, over five repeats, in `bench/RESULTS.md`.
  This decides the positioning in [roadmap.md](roadmap.md) §1.

- **Arms built 2026-12-01; the comparison is not made.** `--arm
  alone|rules|agents|ladder` on the repair suite (`bench/repair.py:
  arm_settings`), each built from the product's own settings: `alone` is one
  coding turn with no repair round, brief, agent or review; `rules` adds the
  repair rounds decided by rules; `agents` adds the brief, Triage, the
  Diagnoser and the review; `ladder` adds a second coding model. The default
  run is unchanged and is none of the four (no brief, the review on).
  `--compare` given twice compares two reports. First live run, OpenCode on
  Azure `DeepSeek-V4.1-Flash-1017`, the default run: 46 of 46 fixed, all on
  the first coding turn, 33 minutes
  ([results](../../bench/repair-results/opencode-azure-deepseek-v4.1-flash.md)).
  That shows a cheap model driven by Contexer fixes what `gpt-5.4` fixed; it
  does not show that Contexer helped, because no repair was needed. The arms
  were not run on it: all four would score alike. Open: the Accept line is
  not met; it needs a coding model weak enough to miss some bugs on its
  first turn (the owner is deploying smaller ones), or harder tasks than
  this suite has; `[agents.*]` per-agent models are not applied in the
  suite; OpenCode reports no tokens or cost for the coding agent; OpenCode's
  free models did not answer from the command line in two tries.
- **First comparison, 2026-12-02** (`EVAL-5` made it possible). OpenCode on
  Azure `DeepSeek-V4.1-Flash-1017`, `--stack 6` (16 cases), three repeats:
  told only the goal, 42 of 48 fixed; with the checks in the instruction
  and repair rounds by rules, 48 of 48 (difference 12 points, 95% interval
  +3 to +25). One run each of all arms: `goal` 13, `alone` 15, `rules` 16,
  `agents` 16 of 16, `agents` taking 2.5 times as long as `rules`.
  Repair-only on a sample of 10 with Contexer's agents on DeepSeek: 10 of
  10, each after one repair
  ([results](../../bench/repair-results/opencode-azure-deepseek-v4.1-flash-stacked.md)).
  What it says for the positioning: on this model the approved checks in
  the instruction are what help; the repair round was needed once in 64
  cases; Triage and the Diagnoser showed no gain over the rules. Still
  open against the Accept line: one cheap model, not two; three repeats,
  not five, and only for two arms; no cost per fix (OpenCode reports no
  tokens); the tasks are still small apps with seeded bugs, where the
  loop is rarely needed, so what it adds on real work is not measured.

### EVAL-3 Repeats and intervals
- **Type.** Evaluation. **Priority.** P1. **Effort.** S.
- **Do.** `--repeats N` on every suite; results report a rate with a
  Wilson interval and say when two results cannot be told apart.
- **Files.** `bench/*.py`, `cli/bench_cli.py`.
- **Accept.** Two runs of the same configuration are reported as not
  different.
- **Built 2026-11-26**, in `bench/stats.py` (a Wilson interval per rate,
  Newcombe's interval for a difference): `--repeats` on all four suites,
  `--compare REPORT.json`, intervals in the terminal and on the results
  pages, and in `bench/RESULTS.md` for the published counts. Open: no suite
  has been re-run with repeats, so every published number is still one
  run; the gate suite repeats correct and benign code, not the bug
  variants; the intervals treat a repeat of a bug as independent of the
  first; only counts are compared, not cost, tokens or time.

---

## Cost

### COST-1 Unknown cost is said, and a budget that cannot be enforced is refused
- **Type.** Cost, bug. **Priority.** P1. **Effort.** S.
- **Problem.** Codex and OpenCode report no cost, and a provider may
  report no price: both count as 0 against `[agents] max_usd`.
- **Do.** When a run has a money budget and a part of its spend cannot be
  known, say so before the run and ask for rates or a token budget. In the
  summary, "unknown" is a word, never `$0.00`. A reached token or cost
  limit stops coding turns too.
- **Files.** `crew/budget.py`, `graph/context.py`, `cli/run_cli.py`,
  `agents/opencode_agent.py`, `agents/codex_agent.py`.
- **Accept.** `--max-usd 2` with Codex and no rates stops at start with a
  sentence that says what to set.
- **Built 2026-11-27.** A dollar limit that cannot be kept is refused at
  the start of `contexer run`, exit code 2 (`crew/budget.py:
  unenforceable`): a coding agent that reports no cost (Codex, OpenCode;
  `reports_cost` in `agents/base.py`) under `max_usd`, whether or not the
  project sets rates; a model without a known price and no rates under
  `max_usd` or `[limits] cost_usd`. Unknown cost is a word in the summary
  and `null` in `--json`; any reached limit ends the run
  `budget_exhausted` before the next coding turn. The test
  `test_a_spent_budget_runs_the_loop_on_rules_alone` asserted the opposite
  and is now `test_a_spent_budget_stops_the_coding_turns_too`. Open:
  `[agent] budget_usd` with Codex or OpenCode is still only noted, not
  refused. The issue flow did not make the check in this pull request;
  `contexer issue build` makes it since pull request 79 the same day (see
  the note under `OBS-2`). Not checked: the
  owner's Azure `gpt-5.4` deployment (the refusal is tested with a
  scripted model that has no price).

### COST-2 Cached input is used and counted
- **Type.** Cost. **Priority.** P2. **Effort.** S.
- **Do.** Set cache markers on the system prompt and tools for Anthropic;
  send a session id on OpenRouter; read cached tokens from usage into the
  transcript and the budget at the cached price.
- **Files.** `llm/chat.py`, `crew/base.py`, `crew/budget.py`.
- **Accept.** A 20-step Tester run on a provider with caching shows cached
  tokens above zero from the second call.
- **Built 2026-11-27.** Cache markers on the last tool and the system
  prompt for Anthropic (`llm/chat.py: _anthropic_class`); a `session_id`
  per model object on OpenRouter; cached tokens read from usage
  (`crew/base.py: cached_tokens`) into the transcript (`tokens_cached`)
  and priced at the cached price where the model's record states one.
  Measured live on 2026-11-30 for Azure `gpt-5.4` (`COST-7`): cached
  tokens above zero from the second Tester call, 92% of a run's input.
  Open: not measured for Anthropic or OpenRouter; the
  OpenRouter `session_id` field was written from memory of its API and is
  unverified; a write to the cache is priced as input; the conversation
  after the system prompt is not marked; the project's rate pair has no
  cached rate, so with it cached input is priced as input.

### COST-3 A price per model
- **Type.** Cost. **Priority.** P2. **Effort.** S. **Depends on.** MOD-1.
- **Do.** Price each agent's calls from its own model's record. One rate
  pair in `[agents]` stays as an override.
- **Accept.** A run with two models bills each at its own price.
- **Built 2026-11-27.** Calls are priced from the called model's record
  when the project sets no rates (`Budget.spend` is told the model by
  `crew/base.py`); the rate pair overrides for every model; the bill, the
  trace and the estimate follow. A record with no price, or with only one
  of the two, leaves the cost unknown. Open: Anthropic's model list states
  no prices, so Claude models need the rate pair; the per-call `model`
  line of an agent's transcript still carries the provider's reported cost
  only (the `end` line and `trace.jsonl` carry the priced figure).

### COST-4 One budget for `contexer test` too
- **Type.** Cost. **Priority.** P2. **Effort.** S.
- **Do.** `contexer test` reads `[agents] max_usd` and the rates.
- **Files.** `cli/test_cli.py`.
- **Built 2026-11-27.** `contexer test` uses the same budget as
  `contexer run` (`cli/run_cli.py: run_budget`) and refuses a dollar limit
  it cannot keep before any model call. `--max-tokens` still wins for the
  token limit. Open: its HTML report (`evidence/test_report.py`) still
  says "not reported by the provider" and does not mark an estimated cost;
  `contexer test --again` with a dollar limit has no test of its own.

---

## Observability

### OBS-1 One trace file per run
- **Type.** Monitoring. **Priority.** P1. **Effort.** M.
- **Do.** `trace.jsonl` in the run folder: one line per run event, model
  call and tool call, named after OpenTelemetry's generative-AI
  conventions with the version in the first line. Per model call: agent,
  provider, requested and answering model, tokens in, out and cached,
  finish reason, retries, seconds, cost and whether it is estimated. Per
  tool call: name, `ok`, `repaired`, `text-fallback` or `failed`, seconds.
  No prompt or page content unless `--trace-content`.
- **Files.** `crew/transcript.py`, `crew/base.py`, `graph/engine.py`,
  `evidence/rundir.py`.
- **Accept.** The events printed by `--json` are the same lines as in the
  file. A run with no flag stores no prompt text in the trace.
- **Built 2026-11-26**, in `crew/transcript.py: Trace`: `trace.jsonl` with
  the run's events, one line per model call and one per tool call, masked,
  with no prompt, reply, tool argument or tool result. The first line names
  the conventions version (`1.40.0`). Open: `--trace-content`; retries per
  model call (made inside the provider client and not reported, so the
  field is absent); the `text-fallback` status (`MOD-3`); `--json`'s own
  first and last line, which the CLI writes outside the engine, are not in
  the file. A run event is written as `--json` prints it, so a failed
  check's reason can quote text from a page. Not checked: the version
  `1.40.0` against OpenTelemetry's release notes.

### OBS-2 What the coding agent was asked, kept
- **Type.** Monitoring. **Priority.** P1. **Effort.** S.
- **Do.** Save each attempt's prompt and the Diagnoser's lead in the
  attempt folder, masked as prompts already are. A Diagnoser that fails
  emits an event.
- **Files.** `graph/nodes.py`, `evidence/rundir.py`, `evidence/report.py`.
- **Accept.** `report.html` shows, per attempt, what was sent.
- **Built 2026-11-27.** Each prompt to the coding agent is kept masked as
  `attempt-<n>/prompt.md` (`graph/nodes.py: coder_turn`) and shown per
  attempt in `report.html`, folded, cut at 60,000 characters; the test
  report checks that a screenshot is inside its run folder. Open: the
  lead is kept as part of the repair prompt, not as its own file. Two
  items the pull request left open were closed the same day (next note):
  a Diagnoser that fails emitted no event, and the prompt sent to the
  agent itself was not masked (a made-up token on the page reached the
  agent in the test, while the kept file had it masked). Not checked: the
  symlink test for the prompt file is skipped on Windows.
- **After it, 2026-11-27, five changes with no ticket** (pull request 79).
  (1) Every prompt sent to the coding agent is masked before it is sent,
  and the kept file is the text that was sent (`graph/nodes.py:
  coder_turn`, `controller/prompts.py: masked_for_agent`); a prompt with
  no secret in it is unchanged. Open: secrets the masker does not
  recognise (other key shapes, cookies, JWTs, transformed copies); what
  the coding agent inherits from the environment; a password that is also
  an ordinary word is replaced wherever that word stands. Not checked: a
  live run with a real coding agent or a real `[auth]` section. (2)
  `~/.contexer/` has one creator, `config/user.py: home_dir`, which
  `llm/capabilities.py: save_measurement` now uses, so the folder is 0700
  whichever file is saved first. Open: a folder that already exists with a
  wider mode is not tightened; nothing on Windows. Not checked: the POSIX
  mode test has only run in CI. (3) `contexer issue build` uses
  `run_budget` and `crew/budget.py: unenforceable`, so a dollar limit it
  cannot keep is refused before anything is approved or spent, and it now
  honours `[agents] max_usd` and the rates. Open: `issue build` has no
  `--max-usd` flag, though the refusal names one; `issue draft` runs its
  Intent agent without a budget. (4) `contexer issue draft` gives the
  Intent agent the issue's comments by people with write access
  (`cli/issue_cli.py: _discussion`), with the same source, filter and
  quoting as a run. Open: the Planner's and the Reviewer's other sources
  (instruction files, intent) are not part of a draft, as designed. (5) A
  Diagnoser that does not finish emits one `strategy` event
  (`graph/nodes.py: diagnose_node`). Nothing open.

### OBS-3 `runs --stats` by model, and as JSON
- **Type.** Monitoring. **Priority.** P2. **Effort.** S. **Depends on.** OBS-1.
- **Do.** The model id in `run.json`. `contexer runs --stats --by model`
  and `--json`: proven rate, attempts, cost per proven run, tool error and
  repair rates.
- **Files.** `cli/runs_cli.py`, `evidence/test_report.py`.
- **Built 2026-11-27.** `runs --stats --by model` from each run's
  `trace.jsonl`, `--json` for the list and the stats, unknown costs kept
  apart from $0 (the sum is labelled "known" and the runs with an unknown
  part are counted). A tool call goes to the model its agent last called.
  Open: no model id in `run.json`; the coding agent's model is not
  recorded anywhere.

### OBS-4 Optional OpenTelemetry export
- **Type.** Monitoring. **Priority.** P3. **Effort.** S. **Depends on.** OBS-1.
- **Do.** When `OTEL_EXPORTER_OTLP_ENDPOINT` is set, send the trace's
  spans there. An optional extra; nothing is sent otherwise.
- **Accept.** A local Phoenix or Langfuse shows a run.
- **Built 2026-11-28**, in `evidence/otel.py`, with no extra to install:
  OTLP over HTTP as JSON through the HTTP client Contexer already has.
  `contexer run` sends one trace at its end (a root span and one span per
  model call and tool call) and says where it went. A project's `.env`
  cannot set an `OTEL_` variable. Open: the Accept line (no collector was
  run against it; the tests read the request it would send); `contexer
  test` does not export; `grpc` and `http/protobuf` are not spoken and are
  said so.

---

## Context

### CTX-1 The Diagnoser sees what was already tried
- **Type.** Agent architecture. **Priority.** P1. **Effort.** S.
- **Do.** Give the Diagnoser each earlier attempt's lead, the files it
  changed and which checks moved. Tell it to say when its lead repeats an
  earlier one.
- **Files.** `graph/nodes.py`, `crew/diagnoser.py`.
- **Accept.** In a three-round scripted run the third task contains the
  first two leads.
- **Built 2026-11-26.** Leads are kept in the run state (`graph/state.py`,
  `graph/nodes.py: diagnose_node`) and shown to the next diagnosis with the
  files the following attempt changed and the checks that moved
  (`crew/diagnoser.py: tried_section`; the latest 5 leads); the prompt asks
  for a repeat to be named. Test:
  `test_the_diagnoser_is_shown_the_leads_that_were_already_tried` (a
  three-round scripted run). Open: no code detects a repeated lead; no live
  measurement of whether the model names one.

### CTX-2 The diff is ordered by what failed
- **Type.** Context. **Priority.** P2. **Effort.** S.
- **Do.** Before cutting a diff to size, put first the files whose names
  appear in page errors, the server log and the failed steps; then the
  rest, smallest first. Say which files were left out.
- **Files.** `crew/diagnoser.py`, `crew/reviewer.py`, `checkpoint/shadow.py`.
- **Built 2026-11-27.** `checkpoint/shadow.py: cut_diff` orders by what
  failed, then smallest first, whole files, and names what was left out;
  used by the Diagnoser (12,000 characters), the Reviewer (30,000, with
  nothing named) and `ShadowRepo.diff`. Open: a file is "named" by its
  path or file name appearing in the text, so a common name (`index.js`)
  can match a file that is not the one meant; `contexer test`'s diff
  (`cli/test_cli.py: _git_diff`) goes through the Diagnoser's cut but not
  through `ShadowRepo.diff`.

### CTX-3 Long conversations drop old page snapshots
- **Type.** Context. **Priority.** P2. **Effort.** M. **Depends on.** MOD-1.
- **Do.** When a conversation passes a share of the model's window, replace
  the content of tool results older than the last few with a one-line
  note. Findings already recorded are never dropped.
- **Files.** `crew/base.py`.
- **Accept.** A Tester run on a model with a 32,000-token window finishes
  its steps.
- **Built 2026-11-27.** Past 60% of the model's window, old tool results
  longer than 400 characters become a one-line note
  (`crew/base.py: _drop_old_results`); the last three, the newest result
  of each tool, corrections and errors are kept; 128,000 tokens are
  assumed when the window is not known. The transcript still holds every
  result in full. Open: no protection for a small-window model whose
  window no catalogue states; no real tokenizer (3 characters per token
  unless the provider reports usage). Not checked: a run against a real
  32,000-token model (the Accept test uses a scripted one); whether a
  model does worse after results are dropped.

### CTX-4 A cached project summary
- **Type.** Context. **Priority.** P3. **Effort.** S.
- **Do.** Store the inspector's summary keyed by the snapshot's tree hash
  and reuse it while the tree is unchanged.
- **Closed without building, 2026-11-28.** Measured on the todo fixture:
  the inspector's summary takes 0.005 s, and the tree hash it would be
  keyed by (`ShadowRepo.tree`) takes 0.3 s. The cache would cost sixty
  times what it saves. A run also inspects the project once and keeps the
  result (`graph/context.py: RunContext.repo`). Reopen only if a project is
  found where the inspection itself is slow.

---

## Connecting to coding agents, and instructing them

Added on 2026-11-24 after the owner set the direction
([roadmap.md](roadmap.md) §1). There are two ways round, and both are
wanted: Contexer starts the agent (built: the adapters in `agents/`), and
an agent a person is already using calls Contexer (not built).

### INT-1 An MCP server
- **Type.** New capability. **Priority.** P0. **Effort.** M. **Depends on.**
  SEC-2.
- **Problem.** An agent a person is already working in cannot ask
  Contexer anything. MCP is the one protocol Claude Code, Codex, OpenCode,
  Cursor and the rest all speak.
- **Do.** `contexer mcp`: a server over stdio with a small, flat set of
  tools. `contexer_checks` returns the approved contract as the agent
  should read it. `contexer_verify` replays it and returns, per check,
  passed or what the browser saw, with the Diagnoser's lead when a model
  is configured. `contexer_brief` returns the brief of BRIEF-1 for a goal.
  `contexer_status` returns the run's attempts and budget. No tool
  approves a contract, edits one, or changes a setting: approval stays
  with a person, in the terminal or on the pull request.
- **Files.** New `mcp/server.py`, `cli/__init__.py`, `gate/session.py`.
- **Accept.** In Claude Code with the server configured, "make the count
  right" ends with the agent having called `contexer_verify` and fixed
  what it returned, on the demo app. The tool audit test covers the
  server: no tool writes.
- **Tests.** The server driven by a scripted MCP client; a call that tries
  to approve is refused.
- **Built 2026-11-25**, in `integrations/mcp_server.py` (not `mcp/`, which
  would shadow the SDK's package name). Open: `contexer_verify` does not
  add the Diagnoser's lead yet; `contexer_brief` returns today's template
  until `BRIEF-1`; the acceptance run inside Claude Code has not been made.

### INT-2 "Done" is refused while a check fails
- **Type.** New capability. **Priority.** P1. **Effort.** S. **Depends on.**
  INT-1.
- **Problem.** An agent that may call a verifier may also not call it. A
  rule in a prompt is advice; a hook is code.
- **Do.** `contexer init --agent claude-code` writes a Stop hook that runs
  `contexer verify --json` and, while an approved contract fails, blocks
  the stop and hands the agent what failed. A cap on how many times in a
  row, so a check that cannot pass does not loop for ever; then it stops
  and says so. The same for Codex and OpenCode where their hooks allow it,
  and a statement of where they do not.
- **Files.** `cli/init_cli.py`, new `integrations/`.
- **Accept.** In Claude Code on the demo app with the bug in place, the
  agent cannot end its turn until the contract passes or the cap is
  reached.
- **Tests.** The hook script run against a failing and a passing project.
- **Built 2026-11-26**, as a command (`contexer hook stop`) and not a
  shell script around `contexer verify --json`, so it is the same on
  Windows. Claude Code and Codex are written for; OpenCode has no hook
  that can refuse a stop (its issue asking for one was closed as not
  planned) and `init` says so. Added beyond the ticket: nothing is
  replayed when nothing changed since a pass. Acceptance run made on
  2026-11-26 in Claude Code 2.1.325 on the todo fixture with the count
  bug: told only to reply "done", the agent was refused once, fixed
  `app.js`, and the second replay passed (6 turns). Open: no run inside
  Codex; the hook command assumes `contexer` is on the agent's PATH.
  Since 2026-12-01 OpenCode is held too, by a plugin that sends the
  failure back as the next prompt (`INT-3`).

### INT-3 OpenCode as the top layer
- **Type.** Integration. **Priority.** P1. **Effort.** M. **Depends on.**
  INT-1, INT-2.
- **Problem.** `contexer init --agent opencode` wrote instructions only.
  The MCP server was added by hand, and nothing held OpenCode to the
  checks: `INT-2` found no hook that can refuse a stop.
- **Do.** Register the MCP server in the project's `opencode.json`. Install
  a project plugin that, when a session goes idle, runs the stop check and
  sends a failure into the same session as the next prompt, with the same
  cap of three as the hook.
- **Accept.** In a project with an approved contract and a seeded bug,
  OpenCode is sent the failure after its first "done" and fixes it
  without the person typing anything; with no failing check nothing is
  sent.
- **Built 2026-12-01.** `integrations/agent_setup.py` merges `mcp.contexer`
  into `opencode.json` (a file with comments is left alone and the block
  printed) and installs `.opencode/plugins/contexer.js`
  (`integrations/opencode_plugin.js`, shipped in the package). The plugin
  runs `contexer hook stop --agent opencode`, which prints one JSON object
  from the same decision the Claude Code hook makes
  (`integrations/stop_hook.py`), and sends a refusal with
  `client.session.promptAsync`. It skips a sub-agent's session and a turn
  the person aborted. Acceptance run on OpenCode 1.4.3 with Azure
  `DeepSeek-V4.1-Flash-1017` on the todo fixture with the count bug, asked
  only to add a comment to `style.css`: with the MCP server and the
  instructions the agent called `contexer_verify` itself, saw the failing
  check and fixed the bug in one turn, and the plugin sent nothing; with the
  plugin alone the agent said "Done.", was sent the failure about 20 seconds
  later, fixed `app.js`, and was sent nothing more. Both through `opencode
  serve`. Open: `opencode run` exits at the first idle, before the check
  finishes, so the plugin cannot act there; one model and one fixture, once
  each; the message after three tries and a sub-agent's session were not
  seen live; a hung check on Windows is killed with `taskkill /T`, tested
  with a fake only; an older `contexer` on the PATH that does not know
  `--agent opencode` makes the plugin do nothing, silently; `contexer
  doctor` reports no integration state for any agent.

### BRIEF-1 The first instruction is a brief, not a template
- **Type.** Agent architecture. **Priority.** P1. **Effort.** M.
  **Depends on.** REL-3, CTX-5.
- **Problem.** `controller/prompts.py: implement_prompt` sends the goal,
  the checks, fifty file names and the rules. Everything a senior engineer
  would add is missing, so the first attempt is the coding agent's guess
  and the repair rounds pay for it.
- **Do.** A Planner step before the first turn, read-only, with the
  Diagnoser's tools. It returns a `TaskBrief`: the files to change and to
  read first (checked to exist, as `RepairBrief` is), what already exists
  that the change should reuse, the order of work, the edge cases the
  checks imply, and what must not change. The checks and the rules are
  still inserted by code, word for word. With no model, or over budget,
  the template is sent as now.
- **Files.** New `crew/planner.py`, `crew/prompts/planner.md`,
  `graph/nodes.py`, `controller/prompts.py`, `crew/estimate.py`.
- **Accept.** The brief names only files inside the project; a steered
  Planner cannot point at `.env` or `.contexer/`; the tool audit lists it.
- **Tests.** As for the Diagnoser, with a scripted model.
- **Built 2026-11-26**, without `CTX-5`: the Planner reads the goal, the
  checks and the project; since `CTX-5` (2026-11-27) also the issue's
  comments, `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` and the stored
  intent. It is its own node
  (`plan`, between `approve` and the first `coder_turn`), so `graph/routing.py`
  and `graph/state.py` changed too, and `RunSettings.plan` /
  `contexer run --no-plan` turn it off (`BRIEF-2` needs both arms). Open:
  no live run has been made, so the prompt, the step cap of 12 and the
  token figures in the estimate are untested against a real model; the
  brief is in the first instruction only, not in a fresh-session repair or
  a job restated after a correction; a file the change must create cannot
  be in the file lists (the check is "exists"); `contexer_brief` in
  `contexer mcp` still returns the instruction without a brief; the
  seeded-bug benchmark runs with the Planner off.

### BRIEF-2 Does the brief pay for itself
- **Type.** Evaluation. **Priority.** P1. **Effort.** M. **Depends on.**
  BRIEF-1, EVAL-3.
- **Do.** A feature suite, not a bug suite: ten small features across the
  benchmark apps, each with an approved contract. Two arms per coding
  model (one strong, one cheap): the template and the brief. Five repeats.
- **Accept.** First-attempt pass rate, attempts to proven, and cost per
  proven feature for each arm, in `bench/RESULTS.md`. If the brief does
  not raise the first-attempt rate on the cheap model, it is off by
  default.

### CTX-5 Context from where the task came from
- **Type.** Context. **Priority.** P1. **Effort.** M.
- **Problem.** Contexer reads the goal sentence. The rest of what a person
  would tell a colleague is elsewhere: the ticket's discussion, the
  project's own instruction files, earlier decisions.
- **Do.** Three sources, each quoted as data and capped. The issue or
  ticket with its comments, when the run starts from one. The project's
  instruction files (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`), for the
  Planner and the Reviewer: a change that breaks a stated convention is a
  note. The intent store, which exists. Say in the run view which sources
  were read.
- **Files.** `graph/context.py`, `github/issues.py`, `crew/intent.py`,
  `crew/reviewer.py`.
- **Accept.** A convention stated in `AGENTS.md` appears in the brief, and
  a change that breaks it gets a Reviewer note that quotes the line.
- **Tests.** The injection suite of `tests/test_security.py` extended to
  the three new channels.
- **Built 2026-11-27.** The three sources, read once per run, quoted and
  capped (`crew/context_sources.py`), for the Planner and the Reviewer
  (the Intent agent gets the issue's comments). Comments by people without
  write access are counted and left out. The instruction files come from
  the baseline snapshot, not the working tree. Conventions in the brief
  and `convention` notes are kept only when code finds the quoted line in
  a file (`stated_in`); a convention note is never `backed` and is lowered
  from high to medium. The run prints `Context read: ...`. Open: no live
  run; only three file names at the project's root are read (no nested
  `AGENTS.md`, no `.cursorrules`, no `.github/copilot-instructions.md`); a
  line a file does state is passed on whatever it says; the Diagnoser is
  not given the sources (`contexer issue draft` gives the comments to the
  Intent agent since pull request 79 the same day); Jira or Linear tickets are not read (GitHub
  issues only). Not checked: `read_discussion` against the real GitHub
  API; a resumed run, which reads the sources again; the effect on the
  brief's quality and on tokens (up to about 30,000 characters more in the
  Planner's and the Reviewer's first message).

---

## Developer experience

### DX-1 Contexer from inside the coding agent
- **Type.** New capability. **Priority.** P0. **Effort.** S. **Depends on.** INT-1, INT-2.
- **Problem.** People live in their coding agent; Contexer is a second
  terminal.
- **Do.** `contexer init --agent NAME` for Claude Code, Codex and
  OpenCode: registers the MCP server (INT-1), writes the hook (INT-2) and
  a short skill that tells the agent when to call them and that it may
  not edit `.contexer/`.
- **Files.** `cli/init_cli.py`, new `integrations/`.
- **Accept.** In Claude Code on the demo app, "fix the count" ends with
  the agent having run `contexer verify` and reporting its result.
- **Built 2026-11-26.** Acceptance run made in Claude Code 2.1.325 on the
  todo fixture with the count bug, after `contexer init --agent
  claude-code`: the agent loaded the skill, called `contexer_checks`,
  edited `app.js`, called `contexer_verify` and reported "PASS: 7
  verified"; the stop hook then replayed and let it stop (10 turns). The
  same prompt with no Contexer set up ended with "I haven't run it in a
  browser or against the checks". The run was headless with the four
  tools allowed on the command line; an interactive session asks once.
  Open: no run in Codex or OpenCode (Codex's file shapes are from its
  documentation); OpenCode's server is not written, only pointed to;
  no further items.

### DX-2 Evidence in the pull request
- **Type.** New capability. **Priority.** P1. **Effort.** M.
- **Do.** One screenshot per check, and a failed check's last screen,
  committed to an orphan branch or uploaded as a workflow artifact and
  linked from the pull request body.
- **Files.** `github/handoff.py`, `evidence/report.py`.
- **Built 2026-11-26**, in `evidence/screenshots.py`, `github/handoff.py`
  (`_push_screenshots`, `_screenshot_lines`) and `cli/run_cli.py`
  (`--screenshots`), with `tests/test_handoff_evidence.py`. One commit with
  no parent on `contexer-evidence/<contract>-<commit8>`, off by default.
  The image links use the branch name, not the commit id, so deleting the
  branch removes them from the description. Open: no real pull request was
  opened, so image rendering (private repositories included) is
  unverified; the issue workflow (`contexer issue build`) has no switch
  for it; old evidence branches are not cleaned up; the push in Actions
  was not run.

### DX-3 Three operating systems
- **Type.** Release engineering. **Priority.** P0. **Effort.** M.
- **Do.** CI on Ubuntu, macOS and Windows for the tests that need no
  browser, and the gate benchmark on each weekly. Follow `docs/try-it.md`
  from a clean install on macOS and Linux and fix what it shows.
- **Files.** `.github/workflows/ci.yml`, `docs/try-it.md`.
- **Accept.** Green on three systems; the guide's commands run as written.
- **Built 2026-11-26**, in `ci.yml` and `tests/conftest.py`
  (`pytest --no-browser`). Green on all three: lint, types, the tests
  that start no browser (824 of 1,099 on Windows, 823 on macOS; 1,094 on
  Ubuntu, where 5 skip for other reasons), and a clean pipx install that runs steps 1 and 2 of the
  guide. The benchmark is 46 of 46 on Ubuntu and Windows. Open: **on macOS
  the benchmark missed `shop/load-crash`** in the one run it has had (all 8
  checks passed on the buggy app, a false pass), so the weekly macOS
  benchmark is expected to be red until that is understood; the likely
  place is the fixed 250 ms wait before `no_errors` is counted in
  `verification/runner.py`, not confirmed. Steps 3 to 5 of the guide need
  a model key and were not followed on macOS or Linux. The tests that use
  a browser run on Ubuntu only. The weekly schedule has not fired yet.
- **After it, 2026-11-26, three changes with no ticket.** (1) The macOS miss
  was the fixed 250 ms wait: `verification/runner.py` now counts the page's
  pending short timers (2 seconds or less) and asks `no_errors` once there
  are none, for at most 3 seconds. Gate benchmark on Windows with the
  change: 41 of 41 seeded bugs caught, 0 of 444 false failures. Open: not
  run on macOS, where the miss happened; an error from a timer longer than
  2 seconds, from `setInterval`, or from a network response that arrives
  after the timers are done is still outside the wait. (2) The three
  `Tests` legs run with `pytest -n auto` (pytest-xdist, in the `dev`
  extra); no test needed a change and there is no serial group. The Ubuntu
  job takes 11 to 12 minutes where it took 33 to 36. Open:
  `appserver/detect.py: free_port` closes the port before the dev server
  binds it, so another worker can take it in between (not seen in any
  run); seven tests wait 60 seconds each before `--no-browser` skips them.
  (3) A test failed on the Windows runner on `main`: two intent files saved
  in one tick of the file clock tied, and `intent/store.py:
  IntentStore.latest` named the wrong feature, so `contexer test --again`
  or `--correct` could act on the wrong one. A save now gives its file a
  time later than every other intent file. Test:
  `test_the_latest_is_the_one_saved_last_whatever_the_file_times_say`.

### DX-4 The run view
- **Type.** Terminal UX. **Priority.** P2. **Effort.** M. **Depends on.** OBS-1.
- **Do.** [roadmap.md](roadmap.md) §6, items 1 to 6.
- **Files.** `cli/runview.py`, `cli/term.py`, `cli/runs_cli.py`.
- **Accept.** Snapshot tests of the view at 80 and 120 columns, with and
  without colour.
- **Built 2026-11-27** (pull request 74): item 1 in part (the plan with
  the current step, the attempt and budget ceilings, the block drawn from
  drafting on) and item 2 (`runs show RUN --diff [--attempt N]`), with
  snapshot tests at 80 and 120 columns, with and without colour. Open:
  tokens and context fullness in the footer (not in the events); the cost
  of Contexer's agents during the run (only in the `end` event); item 3
  (numbered approval, `e` for the editor), item 4 as a pass over existing
  errors, item 5 (a second Ctrl+C), item 6 (`--plain`), all in
  `cli/run_cli.py`. Not checked: the pager and colours of `runs show
  --diff` and the live block in a real terminal; macOS and Linux.
- **Built 2026-11-27** (pull request 80): item 3 (numbered approval,
  `y`/`n`/`e`, no approval from a stray key or without a terminal, the
  editor started without a shell), item 4 for `contexer run`
  (`cli/term.py: error`), item 5 in part (a second Ctrl+C cannot interrupt
  the restore; Ctrl+C leaves a question), item 6 (`run --plain`). A piped
  `y` no longer approves: without a terminal `--yes` is needed, and it is
  recorded as not reviewed by a person. Open: Ctrl+C once stopping after
  the current step (needs `graph/engine.py`); no Ctrl+C way out of a stop
  that hangs; no editor guessed when `$EDITOR` is unset; an edit with `e`
  followed by Ctrl+C leaves the edited draft on disk, and `--resume`
  refuses that run; an edit with `e` is not recorded in the run's
  `corrections`; `--plain` and the error form for the other commands;
  tokens and context fullness in the footer (from pull request 74); item 7
  (`contexer watch`). Not checked: a real terminal on any system (every
  Ctrl+C in the tests is a signal raised inside the process, on Windows);
  macOS and Linux; a real editor; `--plain` with a screen reader or in a
  real CI log.

### DX-5 Prune old runs
- **Type.** DX. **Priority.** P2. **Effort.** S.
- **Do.** `contexer runs prune --keep N` removes run folders and collects
  the snapshot repository when no run holds the lock.
- **Files.** `cli/runs_cli.py`, `checkpoint/shadow.py`.
- **Built 2026-11-26** as a sub-command of `runs` (see
  [architecture §10](../architecture.md#10-snapshots)); `--keep` defaults to
  20 and may be 0; an unfinished run is kept unless `--include-unfinished`.
  Open: `verify` and `replay` do not take the run lock, so `--keep 0` during
  one of them removes the folder it is writing; snapshots whose run folder
  was deleted by hand are not found; snapshots taken without a name are
  collected only when a prune removes at least one run; there is no
  `--older-than` and no automatic pruning; tested on Windows only before the
  pull request (junctions; the symlink path runs in CI on Linux).

---

## New capabilities

### AGT-1 A broken earlier behaviour is its own finding
- **Type.** New capability. **Priority.** P1. **Effort.** M.
- **Pain.** Fixing one thing breaks another. **Why agents miss it.** They
  test what they just built.
- **Do.** A check from an earlier contract that passed at the baseline and
  fails now is reported as a regression with the attempt that broke it,
  and repaired before the new work. A check that already failed at the
  baseline is reported as stale and does not block.
- **Tools, model.** None new; no model.
- **Files.** `graph/nodes.py`, `controller/shared.py`, `gate/decision.py`.
- **Evaluate.** A seeded suite: each bug of the gate benchmark introduced
  by a change that satisfies a new contract.
- **Built 2026-11-27**, except the seeded suite under "Evaluate". A
  `baseline` node (`graph/nodes.py`, after `plan`, only when there are
  other approved contracts) replays them before the first turn and keeps
  the result in the run state. A check that passed there and fails later
  is a regression: first in the repair prompt, with the attempt that broke
  it (`graph/nodes.py: _broken_in`), and in the report, the run view,
  `run.json` and the pull request body. A check that failed there is
  stale: out of the gate (`gate/decision.py: decide(..., stale=...)`), the
  score, the signatures, the repair prompt, Triage's findings and the
  Diagnoser's failures, and shown as not proven everywhere a result is
  shown. When the baseline could not run (the app does not start, the page
  does not load, the sign-in fails), every earlier failure counts against
  the change as before. `contexer verify`, `contexer replay`, the MCP
  server and the stop hook have no baseline and are unchanged. **Decided
  by the lead, reversible: a stale check does not fail the run.** Test:
  `tests/test_graph_regressions.py`. Open: the seeded suite under
  "Evaluate"; no live measurement (whether a coding agent repairs a
  regression first when told to); whether a stale check should make the
  pull request a draft (today it does not); files the app writes during
  the baseline replay are counted as attempt 1's; a check that fails at
  the baseline only because it is flaky is stale for the whole run (the
  baseline is replayed once); the cost of one more replay per run is not
  measured. Not checked: a stop inside the baseline replay; a sign-in that
  fails at the baseline.

### AGT-2 Dependency checker
- **Type.** New capability. **Priority.** P2. **Effort.** S.
- **Pain.** Invented and typo-squatted packages.
- **Do.** For every package a change adds to a manifest: does it exist in
  its registry, when was it first published, how many releases. A package
  that does not exist is a high note; one published in the last 30 days is
  a medium one. Network access to the registries only.
- **Model.** None. **Files.** `crew/reviewer.py`, new `crew/dependencies.py`.
- **Evaluate.** Twenty manifests: ten with a planted name, ten clean.
- **Built 2026-11-27.** `crew/dependencies.py`: packages added to
  `package.json`, `requirements*.txt` and `pyproject.toml` are looked up
  on npm and PyPI (exists, first published, releases); missing is high,
  under 30 days is medium, and a near-miss of a much used name raises a
  new package to high. One GET per package with the name in the address,
  5 seconds, no redirects, at most 20 in a review. Evaluated on twenty
  manifests in tests with a fake registry (10 planted found, 10 clean
  quiet). A registry set in the project or for the user means nothing is
  looked up, and `[review] dependency_lookup = false` turns it off
  (`config/project.py: ReviewSettings`). Open: no bench suite against live
  registries; npm's global config, a virtual environment's `pip.conf`,
  Windows `C:\ProgramData\pip\pip.ini`, Yarn and pnpm settings and a
  registry given only on a command line are not read, so a project relying
  on one of them has its added package names sent to the public registry
  unless the setting is off; other ecosystems (Cargo, Go, Gemfile,
  Pipfile, `setup.py`); the lookup runs on the event loop (audit L9);
  `review_node` reads `contexer.toml` as it is after the coding agent's
  turn, and whether an agent that edits it to switch the lookup off is
  caught elsewhere was not checked. Not checked: a real private registry
  (the user-level configuration was tested with temporary homes and
  made-up values); the real registries were asked once by hand, seven
  lookups.

### AGT-3 Scope guard
- **Type.** New capability. **Priority.** P2. **Effort.** M.
- **Pain.** Tests bent to pass; safeguards removed; unrelated changes.
- **Do.** Extend the scan: assertions removed, a `confirm` or a
  validation removed, files changed that the goal and the Diagnoser's lead
  never named, each as a counted note with the lines.
- **Model.** None. **Files.** `crew/reviewer.py`.
- **Evaluate.** "Passed for the wrong reason" cases added to the reviewer
  suite.
- **Built 2026-11-27.** The scan counts removed assertions, confirmations
  and validations with the removed lines, and one low note lists changed
  files that the goal, the checks, the Planner's brief and the Diagnoser's
  leads never named (`crew/reviewer.py: scope_notes`). A removed
  validation is a medium note: it can cost the one review repair turn and
  cannot hold a pull request. Four cases added to the reviewer suite, now
  12 planted and 12 clean (scan: 6/12 flagged, 0 false highs). Open: the
  model's results page (`bench/reviewer-results/reviewer.md`) is from the
  20-case suite; the release gate still reads "at most 1 false high in
  10" beside 12 clean diffs, for the owner to decide; the scope note needs
  the Planner (none with `--no-plan` or no model); a validation the goal
  asked to remove is still noted. Not checked: any live model call.

### AGT-4 Access prober, and an HTTP check
- **Type.** New capability. **Priority.** P2. **Effort.** L. **Depends on.**
  SEC-3.
- **Pain.** Missing access control in AI-built apps; a browser check on
  one account cannot see it.
- **Do.** A check kind that makes one HTTP request with a named session
  and asserts on status and body. With two accounts in `[auth]`, after the
  checks pass: replay the first account's recorded API reads with the
  second account's session. A read that succeeds is a finding with the
  request that proves it.
- **Tools.** The app's own API, on its own origin. **Model.** None for the
  probe.
- **Files.** `verification/checks.py`, `verification/runner.py`, new
  `crew/access.py`.
- **Evaluate.** A fixture app with one endpoint that checks ownership and
  one that does not.
- **First part built 2026-11-28:** the check kind. A `request` step
  (`verification/checks.py: request_parts`, `verification/runner.py:
  CheckRunner._perform`) and the `status` and `body` expectations, sent
  with the check's own session, a path of the app only, no redirect
  followed. Open: a request cannot carry a body or a header; Contexer's
  agents are not told the step exists, so only a hand-written check uses
  it; a second account in `[auth]`; the prober that replays one account's
  recorded reads as the other; the fixture app and its evaluation.
- **Second part built 2026-11-28, as a signed-out probe** (the owner asked
  for the recommended option): `contexer verify --probe`, in
  `verification/access.py` (not `crew/`: no model takes part). It records
  the JSON `GET` reads of the pages the signed-in checks open, leaves out
  what a visitor's page reads anyway, asks for the rest with no session and
  reports a read that gives a visitor the signed-in account's data. Advice
  only: `access.json` in the run folder and a section in the terminal; the
  verdict and the exit code do not change. Its fixture has one endpoint
  that checks the session, one that does not and one that is public
  (`tests/test_access_probe.py`). Open: two accounts (one user reading
  another's data, the commoner leak); the findings in the MCP result, the
  repair prompt, the report and `contexer run`; anything but `GET`; a
  measured false-alarm rate on real apps.

---

## Documents and clean-up

### DOC-1 What Contexer sends, and what it does not do
- **Built 2026-11-26.** [data-and-limits.md](../data-and-limits.md), linked
  from both READMEs, `SECURITY.md` and the docs index. Left open, all found
  while reading the code and none changed here: the drafting model's prompt
  carries page and source text unmasked and outside `<untrusted>`; masking
  covers tool results, not a diff or server log placed in a prompt; the
  coding agent inherits every model key in the environment, which
  `SECURITY.md` lists as a thing to report; what Chromium and the libraries
  send on their own was not examined.
- **Type.** Documentation. **Priority.** P0. **Effort.** S.
- **Do.** One page: which text goes to which provider for each command;
  that nothing else leaves the machine; web apps only; never writes code;
  what the coding agent can still do that Contexer does not control.
- **Files.** `docs/`, `README.md`, `SECURITY.md`.

### DOC-2 Troubleshooting from real failures
- **Type.** Documentation. **Priority.** P2. **Effort.** S. **Depends on.**
  the beta.

### CLN-1 One model client, and what is left of 0.4
- **Type.** Architecture. **Priority.** P3. **Effort.** M.
- **Do.** Move check drafting without tools onto the LangChain client and
  remove `llm/openrouter.py`, `llm/anthropic.py` and the duplicated
  precedence in `llm/factory.py`. Remove the `classic` engine name and the
  `app_error` end state. Share `_run_blocking` between the Claude Code and
  Codex adapters.
- **Accept.** No behaviour change; the suite passes.
---

## Milestone I: spending less on models (2026-11-30)

The plan, the sources and the order are in [cost.md](cost.md). These came
from reading what is published about the cost of agents and comparing it
with the code, not from the audit.

### COST-5 Cached tokens and the model in `run.json`
- **Type.** Cost, monitoring. **Priority.** P1. **Effort.** S.
- **Problem.** A run's summary cannot say how much of its input was read
  from a provider's cache, or which model each agent used. Both are only in
  the per-call files (`OBS-3`, `COST-2`), so two runs cannot be compared
  from `run.json`.
- **Do.** `AgentUsage` gains `tokens_cached` and `model`. The coding
  agent's model is recorded on the run. `contexer runs --stats` shows the
  cached share of input beside the token counts, and `--json` carries it.
  A `run.json` written before this still loads.
- **Files.** `controller/models.py`, `crew/base.py`, `crew/budget.py`,
  `cli/runs_cli.py`, `evidence/test_report.py`.
- **Accept.** A run with a scripted model that reports cached tokens shows
  them in `run.json` and in `runs --stats`; an old `run.json` loads.
- **Built 2026-11-30.** `AgentUsage` (`evidence/test_report.py`) has
  `tokens_cached` and `model`, carried from `run_agent` (`crew/base.py`)
  through every agent's result and summed in `AgentUsage.add`.
  `RunOutcome.agent_model` comes from the adapter (`agents/base.py`). `runs
  --stats` (`cli/runs_cli.py`) shows the cached share from `run.json` and
  per model from `trace.jsonl`. Tests: `tests/test_run_json_usage.py`. Open:
  `report.html` does not show the new fields; a provider that reports no
  cache figure is stored as 0, so "none cached" and "not said" look the
  same; `agent_model` is null on an agent's own default, except OpenCode,
  whose adapter always sends a resolved model; the test for an old
  `run.json` was not seen failing for the right reason.

### COST-6 A cache key on OpenAI and Azure, and cached input priced
- **Type.** Cost. **Priority.** P1. **Effort.** S. **Depends on.** COST-5.
- **Problem.** Azure and OpenAI cache a prompt's start on their own, and a
  `prompt_cache_key` raises the chance that related requests reach the same
  cache. Contexer sends none. With the project's rate pair, cached input is
  priced as normal input, so a real saving shows as none.
- **Do.** Send a `prompt_cache_key` on OpenAI and Azure: the same for every
  call of one agent in one project, different between agents. Add
  `cached_input_usd_per_mtok` beside the rate pair in `[agents]`. Price a
  cache write when the provider reports one.
- **Files.** `llm/chat.py`, `llm/factory.py`, `crew/budget.py`,
  `config/project.py`.
- **Accept.** The request an OpenAI or Azure model object would send
  carries the key, and it is equal across two runs of the same agent; a
  bill with the cached rate set is lower than without it for the same
  tokens.
- **Built 2026-11-30.** A `prompt_cache_key` on the OpenAI and Azure branch
  of `llm/chat.py`, through `model_kwargs` (langchain-openai 1.8.0 has no
  field for it): `contexer-<hash of the project's path>-<agent>-<hash of the
  agent's system prompt>`. A refused key is dropped after one repeated call
  by `_drops_refused`, the wrapper `MOD-6` added for the effort. `[agents]
  cached_input_usd_per_mtok` beside the rate pair; Anthropic's 5-minute
  cache write at 1.25 times input (`crew/budget.py`); a test pins that
  cached and written tokens are not charged twice. Measured: Azure `gpt-5.4`
  accepts the parameter. Open: no hit rate measured (`COST-7`); OpenAI and
  Azure cache writes are priced as input; a refused key is not written to
  the transcript; the 64-character cap on the key is not checked against a
  provider's limit; the tests were seen failing only as an import error.

### COST-7 The cache, measured live
- **Type.** Evaluation. **Priority.** P1. **Effort.** S. **Depends on.**
  COST-5, COST-6. **Needs.** Under $2 on the owner's Azure deployment.
- **Do.** One `contexer test` run on the `members` fixture and one repeat
  straight after it, on Azure `gpt-5.4`. Record for each agent: calls,
  input tokens, cached tokens, output tokens, cost. Say what share of input
  was cached in the first run and in the repeat.
- **Accept.** The numbers are in `bench/RESULTS.md`, the open line of
  `COST-2` is closed or says what was found instead, and the decision for
  `COST-8` is written down.
- **Done 2026-11-30.** Two runs with the cache key and one without, in
  `bench/RESULTS.md` ("What the prompt cache saves"): 92% and 93% of a
  run's input was read from the cache, every Tester call after its first
  a hit; the run without the key missed once and ended at 81%. Cost: about
  370,000 input tokens, most of them cached, on the owner's deployment.
  Open: one run without the key is not a measurement of what the key
  adds; a second run in the same project (the same key) was not
  measured; no model without a cache was measured; dollars are unknown
  because the deployment has no price in its record.

### CTX-6 Clearing old results breaks the cache once, not at every step
- **Type.** Context, cost. **Priority.** P2. **Effort.** S.
- **Problem.** Replacing an old tool result changes an earlier message,
  which voids the provider's cache from that message on. If a conversation
  stays near the limit, a result may be replaced at every step, and every
  step then pays the full price for the whole conversation.
- **Do.** First establish, with a test, how often `_drop_old_results`
  rewrites once a conversation has passed the limit. Then clear in one
  step, down to a lower mark, so the next clearing is many steps away.
  Record each clearing in the trace with how many results it replaced.
- **Files.** `crew/base.py`.
- **Accept.** A scripted 40-step conversation that passes the limit is
  rewritten at most a few times, not at each step, and the trace says when.
- **Built 2026-11-30.** Measured first, with a scripted 40-step
  conversation: the code already cleared everything allowed in one step, and
  rewrote at every step (36 of 40) only when what is never cleared, a large
  task or the last three results, was itself over 60% of the window. Now a
  clearing that leaves the conversation over 35% (`CLEARED_SHARE`) is
  followed by the next only after 25% more growth, at 80%
  (`CONTEXT_CEILING`) at the latest: 3 of 40 in the large-task case, 5 of 40
  unchanged in the ticket's 32,000-token case. `cleared` lines in
  `trace.jsonl`. Open: when the last three results alone pass 60% of the
  window, every step still rewrites; a conversation may now reach 80% of the
  window, not tried on a real model; no saving measured on a live provider;
  the size after a clearing is estimated from characters; the OpenTelemetry
  export leaves `cleared` lines out.

### MOD-6 How hard an agent's model thinks is a setting
- **Type.** Models, cost. **Priority.** P2. **Effort.** S.
- **Problem.** A reasoning model bills its thinking as output. Triage and
  the Challenger make small decisions and get the provider's default.
- **Do.** `[agents.<name>] effort = "low" | "medium" | "high"`, and
  `[agents] effort` for all of them. It is sent only to a provider and
  model known to accept it, and left out otherwise. Unset means what
  happens today. `contexer doctor` shows the setting.
- **Files.** `config/project.py`, `cli/run_resources.py`, `llm/chat.py`,
  `llm/factory.py`, `cli/doctor_cli.py`, `docs/usage.md`.
- **Accept.** A model object built with `effort = "low"` for OpenAI or
  Azure sends it; one for a provider that does not take it sends nothing; a
  wrong value is refused when the project is read.
- **Built 2026-11-30.** `effort` per agent and under `[agents]`
  (`config/project.py`), sent as `reasoning_effort` (OpenAI, Azure),
  `reasoning.effort` (OpenRouter) or `output_config.effort` (Anthropic) by
  `llm/chat.py`, only when the model's record says it takes one
  (`llm/capabilities.py: _takes_effort`, a rule on the name). A provider
  that refuses it with a 400 or 422 naming the parameter is called once more
  without it, and the model object stops sending it. `contexer doctor` shows
  the setting and says when it is not sent. Measured: Azure `gpt-5.4` on
  Chat Completions accepts an effort together with a function tool. A first
  version left GPT-5.4 and later out on reports of a 400 that did not happen
  there. Open: OpenAI's own API, Anthropic and OpenRouter not tried live;
  `contexer test --model` ignores the setting; streaming calls are not
  covered; what an effort saves is not measured.

### MOD-7 A stronger coding model only for what the first could not fix
- **Type.** Models, cost. **Priority.** P1. **Effort.** M.
- **Problem.** The coding agent has one model for the whole run. A cheap
  model that cannot pass one check keeps trying until the rounds run out; a
  strong model is paid for the checks a cheap one would have passed.
- **Do.** `[agent] escalate_model` and `[agent] escalate_after` (repair
  rounds, default 2). When that many repairs in a row leave the same checks
  failing, the next coding turn starts a new session on the stronger model
  with the first instruction and what the browser saw. Code decides: no
  model judges its own answer. The model of every attempt is in `run.json`
  and the run view says when it changed. Refused at the start for a coding
  agent whose model cannot be set.
- **Files.** `config/project.py`, `graph/nodes.py`, `graph/state.py`,
  `agents/*.py`, `controller/models.py`, `cli/run_cli.py`, `cli/view.py`.
- **Accept.** With a scripted agent whose first model never passes and
  whose second does, the run is proven, the attempts record both models,
  and the switch happens after the set number of repairs. With no
  `escalate_model` a run is unchanged.
- **Built 2026-11-30.** `[agent] escalate_model` and `escalate_after`
  (`config/project.py`). `score_attempt` (`graph/nodes.py`) counts repairs
  in a row that did not raise the best score; `escalation_due`
  (`graph/facts.py`) and the triage node then choose a fresh session on the
  second adapter, by rule, without asking the Triage model. Unset,
  `escalate_after` is 2, or one less than the repair rounds when that is
  smaller (`cli/run_resources.py: escalate_after_for`). The model is
  recorded per attempt, with `escalate_model` and `escalated_at` on the run;
  `--resume` keeps it; four refusals exit 2 before any turn; doctor shows
  the pair. Tests: `tests/test_escalate.py`. Open: not tried with a live
  agent; the Triage agent cannot stop or ask on the turn of the switch;
  `Attempt.model` is written for every run whose agent has a model; two
  names for one model pass the "equal" check; a `--resume` with other
  `--rounds` works the count out again; OpenCode's second instance on one
  server is untested; no flag or environment variable; the benchmark does
  not use it (`EVAL-2`).

### EVAL-4 A benchmark that can be afforded twice
- **Type.** Evaluation. **Priority.** P2. **Effort.** S.
- **Problem.** A full tester suite is about 14 million tokens on one model,
  so nothing is re-run. `--limit` takes the first bugs, which are all from
  the first apps. Comparisons report counts, not cost (`EVAL-3`).
- **Do.** `--sample N` on the suites: the same N bugs every time, spread
  over the apps. Reports carry input, cached and output tokens and the cost
  per case, and `--compare` shows them.
- **Files.** `bench/*.py`, `cli/bench_cli.py`, `bench/README.md`.
- **Accept.** `--sample 10` picks the same ten bugs twice, from more than
  one app; a comparison of two reports shows cost and tokens.
- **Built 2026-11-30.** `--sample N` on the tester, reviewer and repair
  suites (`bench/sample.py`): going round the apps one case each, no
  randomness; refused on the gate suite and together with `--limit`. Reports
  record the sample and its cases, and `--compare` says why unlike reports
  are not compared. Tokens and cost per run and in total, shown in
  `--compare` as totals and plain means. Tests:
  `tests/test_bench_sample.py`. Open: a sample is the first cases of each
  app, not a random draw, so its rates do not estimate the whole suite;
  unlike reports are found out after the run, not before; the tester's cost
  leaves out the Challenger's; a repair cost of exactly 0 reads as not
  reported; time is not compared; not run against a live model.

### EVAL-5 Several seeded bugs at once
- **Type.** Evaluation. **Priority.** P1. **Effort.** S. **Depends on.**
  EVAL-2.
- **Problem.** One seeded bug is a job a capable cheap model does in one
  turn (46 of 46 on DeepSeek V4.1 Flash), so the arms cannot be told
  apart, and `alone` is not a model without Contexer: its instruction
  carries the approved checks.
- **Do.** `--stack N` on the repair suite: up to N of an app's bugs in the
  app at once. `--arm goal`: one turn told only the goal in words.
- **Files.** `bench/stack.py`, `bench/repair.py`, `cli/bench_cli.py`.
- **Accept.** Every bug is in exactly one case; a half-fixed case is not
  fixed; a stacked report is not compared with a plain one; the goal arm's
  prompt holds no check.
- **Built 2026-12-01.** Bugs are whole-file overlays; each is read as line
  changes against the good file and merged with others whose changes do
  not touch or adjoin, in name order, into the first stack with room. The
  fixtures give 18 cases at `--stack 3` and 16 at `--stack 6`. Tests:
  `tests/test_bench_stack.py`, `tests/test_bench_arms.py`. Run live on
  DeepSeek (see `EVAL-2`). Open: stacks are packed in name order, not
  chosen to interact, so most stacked bugs are still independent small
  fixes; two bugs that only break together are not made; the merging
  tests were written with the code, not before it.

### REL-12 Each run with OpenCode has its own server
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** Seen live 2026-12-01: two bench runs at once both used
  `127.0.0.1:4096`. The second borrowed the first run's server, started in
  another project, and 6 of 28 cases ended "OpenCode server is not
  reachable" when the first run stopped it.
- **Built 2026-12-01.** With no server named, a run starts its own on a
  free port and stops only that one (`agents/opencode_agent.py`).
  `OPENCODE_SERVER_URL` or a URL given in code is used as it is and never
  stopped. Tests: `tests/test_opencode_own_server.py`. Open: not yet tried
  with two live runs at once; another program can take the free port
  between the probe and the start, and the start then fails and says so.

### REL-13 A run GitHub cancelled is run again by itself
- **Type.** Reliability, CI. **Priority.** P2. **Effort.** S.
- **Problem.** Six CI runs between 2026-11-28 and 2026-12-02 were red only
  because GitHub had no macOS runner: the job was cancelled after 15
  minutes and the run marked failed. Main showed a red cross for code that
  passed, and each one was rerun by hand.
- **Built 2026-12-02.** `.github/workflows/rerun-cancelled.yml` follows a
  failed CI run and reruns its cancelled jobs when no job failed or timed
  out, up to attempt 3 (`.github/scripts/rerun_cancelled.py`, from the
  default branch). A real failure and a run a person cancelled are left
  alone. Tests: `tests/test_ci_rerun_cancelled.py`. Open: the workflow
  itself cannot be run from a test and first acts on the next cancelled run
  after it is on main.

### AGT-5 What the goal states is checked, or said to be unchecked
- **Type.** Reliability, agents. **Priority.** P0. **Effort.** M.
- **Problem.** Field test 2026-12-02 ([notes](field-test-2026-12-02.md)): a
  goal quoted eight sentences, the Intent agent drafted two checks expecting
  two of them, wrote the rest as templates, and the run ended "2 of 2 checks
  proven". No code compared the goal with the checks, and the seed file
  named in `[app] reset` was never shown to the agent.
- **Built 2026-12-02.** `contract/coverage.py` finds the quoted sentences
  no check expects; `crew/intent.py` sends them back once; the rest is
  stored in the contract (`unchecked`), shown before approval and added to
  the run's reason, the pull request and the issue comments.
  `appserver/reset.py: starting_data` shows the Intent agent the reset
  command and the project files it names. Tests:
  `tests/test_intent_goal_coverage.py`. Open: behaviours are not tied to
  checks; the older drafting path (`contexer contract draft`) and
  hand-written contracts are not compared; a sentence that must not appear
  is listed as unchecked; a reset script is not followed into
  `package.json`; the pure-function tests were written with the code.

### AGT-6 An agent's last step is its answer
- **Type.** Reliability, agents. **Priority.** P1. **Effort.** S.
- **Problem.** Seen live 2026-12-02 on DeepSeek: the Planner made 24 reads
  in 12 steps (192,274 input tokens), never called `submit`, and the
  instruction was sent without a brief.
- **Built 2026-12-02.** In the loop every agent runs in (`crew/base.py:
  _last_step`): before the last model call of an agent that has tools, one
  more message after the results of the step before, and that call offers
  only `submit`. No tool choice is forced. The transcript gets a
  `last_step` line. Tests: `tests/test_agent_last_step.py`. Open: the last
  request is not read from the prompt cache, because its tools differ; a
  provider that refuses a user message after a tool result (Mistral,
  possibly) is not handled; a tool the model calls on the last step anyway
  still runs.

### SEC-11 The coding agent, the project's secrets and what it leaves behind
- **Type.** Security. **Priority.** P0. **Effort.** M.
- **Problem.** Field test 2026-12-02: the coding agent ran `cat .env`,
  signed in with the test account through a Playwright MCP server from the
  person's own OpenCode configuration, and that server left
  `.playwright-mcp/page-*.yml` in the project. The hand-over staged every
  path of the snapshot diff, so three dumps of signed-in pages were pushed
  to a public repository. The first instruction listed `.env` under
  "Files:" and had no rule on secrets.
- **Built 2026-12-02.** `checkpoint/shadow.py` holds one definition:
  `SECRET_FILES` and `TOOL_LEFTOVERS` (`.playwright-mcp`,
  `playwright-report`, `test-results`), both in `DEFAULT_EXCLUDES`. An
  existing snapshot repository gets the new list at its next snapshot.
  `github/handoff.py: left_by_tools` names such a folder in the hand-over's
  note. `workflow/inspector.py` leaves the secret files and the tool folders
  out of "Files:"; `controller/prompts.py` has one rule more.
  `agents/opencode_agent.py: opencode_env` sets `permission.read` and
  `permission.bash` denials for the same names. Tests:
  `tests/test_agent_leftovers.py`, `tests/test_opencode_adapter.py`. Tried
  live on OpenCode 1.4.3 with DeepSeek: `cat .env` and reading `.dev.vars`
  refused, `.env.example` still read, edits and commands still work; on the
  code before, both secrets were printed. Open: the shell rules match
  command text, so a script that opens the file, a quoted name or a glob is
  not stopped; a newer OpenCode with a `permissions` array is not checked;
  the rules apply only to a server Contexer starts; the person's own MCP
  servers are not disabled (their choice); `.env.production` is in neither
  list; Claude Code and Codex get the instruction only; the reviewer still
  lowers a high `convention` note to medium.

### REL-14 The hand-over says what was proven, and checks its base first
- **Type.** Reliability. **Priority.** P1. **Effort.** M.
- **Problem.** Seen live 2026-12-02. The commit said "proved all 6 checks"
  while 9 were replayed and 3 earlier ones were failing before the change.
  The base branch was only on that machine: after 19 minutes the push went
  through and GitHub refused the pull request (422 on `base`). The warning
  named the earlier failing checks and left the reason they shared in the
  evidence file.
- **Built 2026-12-02.** `GateDecision.proven_count` and `not_proven` word
  the count in one place: "all N" only when every check was proven. The
  commit, the pull request, the issue comment, the commit status and the
  report use them. `plan_handoff` asks the remote for the base with
  `git ls-remote` and refuses with `git push -u <remote> <base>`; an
  unreachable remote and unpushed commits on the base are warnings. The
  baseline warning gives each reason once (`graph/facts.py`). Tests:
  `tests/test_handover_truth.py`. Open: the base is checked once at the
  start, not again before the push; `contexer runs` still counts a run with
  earlier failing checks as "every check proven".

### REL-15 What did not finish is said
- **Type.** Reliability. **Priority.** P0. **Effort.** M.
- **Problem.** Field test 2026-12-02: a run ended "Succeeded, Every check
  proven in the browser." after its coding turn hit the 900 s limit and
  `npm run test` timed out at 180 s in the review. The project's tests then
  failed, 1 of 250. Only the word "timeout" in the attempt line said
  anything.
- **Built 2026-12-02.** A timed-out command is a backed high note
  (`unfinished`: a draft pull request, no repair turn); commands that could
  not run are one low note. `run.json` keeps `commands` and `caveats`; the
  reason, the last line, the report, the pull request body and `--json` say
  what is not known. The limit is 600 s, `[review] command_timeout`. Tests:
  `tests/test_unfinished_commands.py`. Open: a stopped turn alone does not
  make the pull request a draft; a failing test command does not hold a
  pull request after its one repair; a review repair runs the commands
  again, so a hung command can cost the limit twice; the state is still
  `succeeded`.

### DX-6 A check can upload a file
- **Type.** Developer experience, checks. **Priority.** P1. **Effort.** M.
- **Problem.** No step set a file input, so a feature that starts with an
  upload (a lab report, an avatar, a CSV import) could not be checked
  through its page; the field test seeded the database instead.
- **Built 2026-12-03.** An `upload` step (`verification/uploads.py`). The
  value is a path from the project root, refused when the contract is read,
  before the page opens and again when the step runs: absolute, a drive
  letter, `..`, `${NAME}`, an address, outside the project after links are
  followed, a secret or local data (`left_out`, now in
  `checkpoint/shadow.py`), not a regular file, over 20 MB. The target is the
  input, its label, or a button that opens the file chooser; hidden inputs
  work. The file is read once and the result names path and size. The
  project folder reaches the runner from `VerificationSession` and from
  `contexer test`'s two replays. Tests: `tests/test_upload_step.py`. Tried
  live on HealthCare.Ai 2026-12-03: a report uploaded through the Reports
  page and found in the list. Open: one file per step; the Tester and the
  Intent agent have no upload tool; the test of a link to a secret inside
  the project is skipped on Windows without the right to make links.

### DX-7 Checks of one run can start from different data
- **Type.** Developer experience, checks. **Priority.** P1. **Effort.** M.
- **Problem.** `[app] reset` is one state. Two states of one page (signs
  shown, nothing stands out) could not both be checked; `contract draft` on
  `gpt-5.4` and on DeepSeek both wrote checks that contradict each other
  for this reason.
- **Built 2026-12-03.** `[app.data]` names more reset commands; a check's
  `"data"` names one, which runs instead of the default reset, also on the
  second replay of a flaky check. The name is in the approval hash only
  when set. A name the project does not define stops the replay before the
  browser. The Intent agent is shown each name, its command and the file it
  names, and the drafting rules say to use them and never to expect two
  states from one. Tests: `tests/test_named_data.py`. Tried live on
  HealthCare.Ai 2026-12-03: the Assistant page with the seeded reports and
  with none, both proven in one contract. Open: the Intent agent has not
  yet been seen to choose a name by itself on a live model; a data set is
  one command, with no parameters.

### Open after the field test of 2026-12-02 (not built)
- **CLN-2 One way to draft checks.** `contexer run` drafts with the Intent
  agent; `contexer contract draft` drafts another way and gave different
  checks for the same goal.

### AGT-7 A review note that a test proves can start a repair
- **Type.** Agents, review. **Priority.** P1. **Effort.** L.
- **Problem.** A model's note was never `backed`, so it never started a
  repair. In the field test the reviewer on DeepSeek named real faults in
  three runs and nothing happened.
- **Built 2026-12-03.** Three steps after the Reviewer, in
  `crew/reviewer.py` and `crew/proofs.py`:
  1. `ask_for_tests` (the Prover, `prompts/prover.md`): one call that is
     given the notes above low (8 at most), the goal, the checks and the
     start of one of the project's test files, and hands in a test and a
     quoted sentence for the notes it can.
  2. `prove_notes`: code refuses a test whose sentence is not in the goal
     or a check word for word, whose path is not a new test file inside
     the project, that asserts nothing, or that reaches for files, the
     environment or the network. It runs the rest with
     `npm run test -- <file>` (3 at most, 300 s each) and removes the
     file. Only a run that failed on an assertion counts.
  3. `referee_tests` (the Referee, `prompts/referee.md`): one call with no
     tools that sees the goal, the sentence, the test and its output, not
     the note. It can only set a test aside; no answer sets it aside.
  A note left standing is `backed` and asks for the one review repair.
  The next review runs the same text again (`settle_proofs`): passes now,
  the test is kept and listed as a low note that says a model wrote it;
  otherwise it is dropped and the note stays open. `[review]
  prove_notes = false` turns it off. Tests: `tests/test_review_proofs.py`
  (42; the Referee's were written with its code, after the live run that
  showed the need, not before).
- **Tried live** (HealthCare.Ai, OpenCode and Contexer's agents on
  DeepSeek V4.1 Flash). (a) With the test asked for in the Reviewer's own
  prompt: no test in two runs of 12 steps, one in a run of 20. So the
  Prover is its own call. (b) The Prover on run 2's notes: 3 steps,
  17,256 tokens, two tests; one failed on an assertion, one passed. On
  the notes of another review: 8 steps, 65,135 tokens, no test. (c) A
  whole run before the Referee existed: two notes, two tests; one did
  not finish in 120 s (the laptop had 0.5 GB free; the limit is 300 s
  now), one failed and started a repair. That test was wrong: it
  expected no sign for an eGFR value in the unit eGFR is printed in,
  quoting a sentence about the units of HbA1c and LDL. The repair broke a
  check, was undone, and attempt 1 stood: 47m 20s, about 22 of them on
  the wrong test. (d) The Referee on that test: set aside 3 of 3, about
  2,300 tokens a call. On four tests written to try it (one wrong, two
  the goal requires, one arguable): the same four verdicts in 4 of 4
  calls.
- **Open.** No real run has yet shown a right test go through a repair and
  be kept: that path is proven by scripted tests only. The Referee is a
  model judging a model's test; it was right on every case tried, and
  the cases are few and from one app. What the goal does not say stays
  advice, however right the note. npm projects only; a runner that does
  not take a file as its argument runs its whole suite. The Prover and
  the Referee use the Reviewer's model and are counted with it.

### REL-16 A step acts on the element with exactly that name
- **Type.** Reliability, checks. **Priority.** P1. **Effort.** S.
- **Problem.** Seen live 2026-12-03: a click on the button named "Upload"
  pressed "Cancel upload". A name is matched as a part of a name and the
  first match was taken, with nothing said.
- **Built 2026-12-03.** `verification/runner.py: _step_target`: a visible
  element whose name, text, label or placeholder is exactly what the check
  says is taken first; otherwise the first visible match, as before. When
  more than one is left, `CheckResult.ambiguous` says how many the step
  matched, and a failed check prints it. Tests:
  `tests/test_trial_faults.py`. Tried live: the same click on the app now
  presses "Upload". Open: expectations still take the first match; a
  step on several equal matches is not blocked, only said; the upload
  step and the agents' own browser tools do not use it.

### REL-17 Sign-in waits for a slow first page
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** Seen live 2026-12-03 on a dev server that had not compiled
  yet: `[auth]`'s `expect url contains /app` was read after 2 s, while the
  browser was still on `/login`; the screenshot saved a moment later
  showed the signed-in app.
- **Built 2026-12-03.** `sign_in` runs its flow with at least
  `SIGN_IN_EXPECT_SECONDS` (20 s) for its expectations, on a copy of the
  runner, so the checks wait as before. Tests:
  `tests/test_trial_faults.py`. Open: a sign-in that really fails is
  reported up to 20 s later; the number is not a setting; not seen again
  on a cold server since, because the server was warm.

### REL-18 A stopped run does not wait forever on its browser
- **Type.** Reliability. **Priority.** P1. **Effort.** M.
- **Problem.** Seen 2026-12-03 on a machine with under 400 MB of memory
  free: `tests/test_run_cli.py::test_resume_continues_a_stopped_run`
  never returned (17 minutes, then killed), and the full suite stopped
  the same way twice at 97%. `asyncio.run` was in `_cancel_all_tasks`.
- **Cause, reproduced.** Playwright (1.62, `_connection.py: _inner_send`)
  answers a cancelled call by sending `__abort__` and waiting again,
  with no limit, for the driver's answer. When the event loop ends with
  a check still in its browser, asyncio cancels Playwright's reader task
  in the same sweep, so no answer can arrive. A 30-line script that
  leaves `CheckRunner.run` running when the loop ends hung every time,
  at 0.3 s, 2 s and 6 s into the check. Ctrl+C alone cancels only the
  main task, and the reader is then alive to answer; the hang needs a
  task other than the main one in the browser when the loop ends, or a
  driver that does not answer.
- **Built 2026-12-03.** `browser/launch.py`: `chromium()` and
  `start_chromium()` start Playwright and Chromium beside a wait of
  `START_TIMEOUT_SECONDS` (90 s) and raise `BrowserStartError`;
  `close_browser()` closes beside a wait of 5 s (1 s after a cancel);
  `Guard` is a task that only waits, and when the loop's last sweep
  cancels it, it fails the connection (`Connection.cleanup`) so every
  waiting call ends; when a limit passes the driver's process tree is
  ended. Used by `CheckRunner.run` and `sign_in`, the access probe, the
  observer, `chromium_status` (doctor) and `BrowserSession`. Tests in
  `tests/test_browser_stop.py`: five with a fake Playwright, one with a
  real browser in its own process (150 s and killed before; 7 s after).
- **Not done.** The guard reaches Playwright through private names; a
  Playwright that moves them makes the real-browser test fail, not the
  product silently. A run whose driver stops answering in the middle of
  a check, with nothing cancelled, still waits for that step's own
  timeout. Not tried with the memory actually exhausted again.

### COST-8 The Intent result is reused when nothing changed
- **Type.** Cost. **Priority.** P3. **Effort.** S. **Depends on.** COST-7.
- **Do.** Build only if `COST-7` shows the Intent agent takes a tenth or
  more of a `contexer test` run's tokens. Then: keep its result in
  `.contexer/` keyed by the words given, the first page and the model, and
  reuse it; `--fresh` asks again.
- **Closed without building, 2026-11-30.** `COST-7` measured the Intent
  agent at 2% of a run's input (2,629 of 132,127 tokens, one call). A
  stored answer that can go stale is not worth 2%. Reopen if a project is
  found where the Intent agent reads far more.

### MOD-8 A recommended model for each agent
- **Type.** Models, cost. **Priority.** P2. **Effort.** S. **Depends on.**
  EVAL-1. **Needs the owner:** the small and open models deployed.
- **Do.** From the matrix, state for each agent the cheapest measured model
  that did as well as the baseline, and have `contexer setup` offer it.

## Milestone K: first setup as a new user (2026-12-03)

Found by setting Contexer up from nothing with an Azure AI Foundry key, and
asking why there are two or three models to choose.

### DX-8 Setup on Azure offers your deployments, and a model that fails is asked for again
- **Type.** Bug, developer experience. **Priority.** P1. **Effort.** S.
- **Problem.** On Azure the model list was every model Azure sells (505
  rows, image and speech models first) and the suggested default was
  `dall-e-3-3.0`. It answered 404, setup ended with "Nothing was saved",
  and the provider, the endpoint and the key had to be typed again. The
  endpoint was asked for in the words of the `custom` provider, and
  "Model for drafting checks" did not say the model also runs the agents.
- **Built 2026-12-03.** `llm/discovery.py: list_models` lists an Azure
  resource's deployments (`/openai/deployments?api-version=2023-03-15-preview`,
  which answers with only the resource key) with the model each serves,
  and nothing when Azure will not list them. In `cli/setup_cli.py` a model
  that does not answer is asked for again at the prompt, a key the provider
  accepted is saved at once, the endpoint is asked for as an Azure endpoint
  and read from `AZURE_OPENAI_ENDPOINT`, and the question says what the
  model is for. Tests in `tests/test_byok.py`. Tried live on a resource
  with two deployments: both listed, `dall-e-3-3.0` refused and asked
  again, the suggested deployment answered and was saved.

### MOD-9 Contexer's own model can be your Claude Code login, with no API key
- **Type.** Models, developer experience. **Priority.** P1. **Effort.** M.
- **Problem.** Setup asks for an API key and a model for Contexer's own
  work and then for a coding agent with a model of its own. Someone with
  Claude Code signed in and no key could not run Contexer's agents. MCP
  does not solve it: the MCP server calls no model, and Claude Code does
  not offer MCP sampling (anthropics/claude-code#1785).
- **Built 2026-12-03.** `llm/agent_cli.py`: the `claude-code` provider.
  One call is one `claude -p` with `--tools ""`, no session, no settings
  and no MCP server, started in an empty folder, the message on stdin.
  `ClaudeCodeProvider` is the text call that drafts checks.
  `ClaudeCodeChatModel` is the chat model of the agents: the tools are
  described in the message, the model answers `{"calls": [...]}`, and the
  loop in `crew/base.py` gets ordinary tool calls. Token counts come from
  the CLI's result. A cancelled call kills its process. Setup offers it
  when `claude` is installed, asks for no key, and gives the coding agent
  the same model. Tests in `tests/test_agent_cli.py`.
- **Tried live, no API key set.** Setup: an answer in 5.7 s and a tool
  call. `contexer contract draft` on the demo app: five checks, all
  replayed. One agent with one tool: `ok` in 2 steps, 9 s, 2,452 tokens in.
- **Not done.** A whole `contexer run` and `contexer test` on it have not
  been timed. A picture in a tool result is left out (the CLI takes text),
  so the Tester works from the page's text alone. No price: a dollar limit
  needs `[agents]` rates.

### MOD-10 Contexer's own model from a Codex or an OpenCode login
- **Type.** Models. **Priority.** P2. **Effort.** M. **Depends on.** MOD-9.
  **Needs the owner:** the Codex CLI installed and signed in.
- **Do.** The same provider shape over `codex exec` and over an OpenCode
  server, for someone signed in there with no API key. With a key Contexer
  holds, OpenCode already shares it.

### DX-9 One key on Azure: OpenCode builds on the deployment setup proved
- **Type.** Developer experience. **Priority.** P2. **Effort.** S.
- **Problem.** Azure has no OpenCode id in the catalogue, so setup cannot
  give OpenCode the deployment it proved and suggests another agent. It
  works with a hand-written OpenCode config (the `azure` provider,
  `baseURL` the endpoint without `/v1`), tried live on 2026-11-18.
- **Built 2026-12-03.** `agents/opencode_agent.py: _azure_provider`: when
  the model is `azure/<deployment>`, the `azure` provider is added to the
  configuration Contexer injects for its OpenCode server: the address
  Contexer itself calls without `/v1`, the key by reference to
  `AZURE_OPENAI_API_KEY` (never copied), the deployment as its model. A
  provider the person configured themselves is left alone. The catalogue
  gives Azure the OpenCode id `azure`, so setup offers OpenCode on the
  deployment it proved. Tests in `tests/test_opencode_adapter.py` and
  `tests/test_byok.py`.
- **Tried live.** One OpenCode 1.4.3 turn on the `DeepSeek-V4.1-Flash-1017`
  deployment with no OpenCode config file and none of its variables set:
  completed in 42 s, the file edited as asked.
- **Not done.** A whole `contexer run` from a fresh `contexer setup
  --provider azure` has not been run. The `custom` provider pointed at an
  Azure address still gets no OpenCode model from setup.

### DX-10 Setup asks again when the provider cannot be reached
- **Type.** Developer experience. **Priority.** P2. **Effort.** S.
- **Problem.** Seen while trying the merged build of DX-8: `contexer setup
  --provider azure` ended with exit code 1 at the key step, "Server
  disconnected without sending a response". The same input worked a few
  seconds later, after the provider, the address and the key were given
  again.
- **Built 2026-12-03.** `llm/discovery.py: ProviderUnreachable`, a
  `DiscoveryError` for a request that got no answer at all.
  `cli/setup_cli.py: _check_key` tries the key check once more by itself
  after 1.5 s, then asks "Try again?"; with `--yes` it exits with code 1
  after the second try. A refused key is not retried. Listing Azure
  deployments lets a dropped connection through instead of answering
  "no deployments". Seven tests in `tests/test_byok.py`, written first.
- **Not done.** A model that does not answer because the connection
  dropped is still one more question (DX-8), not a silent retry. HTTP
  5xx answers at the key step are not retried.

## Milestone L: what five audits and a first real run found (2026-12-04 and 05)

Raised as GitHub issues 155 to 184. The ones that are built have a section here; the open ones are described in
their issues.

### REL-21 Ctrl+C in the terminal does not end the snapshot store's git
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** A terminal sends Ctrl+C to every process on its console. Contexer's handler took the press, but
  the snapshot store's `git read-tree -u --reset` died with it: a real console Ctrl+C during a restore of 3,000
  files gave `SnapshotError`, 729 files put back and 2,271 left as the attempt wrote them. The hand-off's git
  had the same shape.
- **Built 2026-12-05.** `procutil.outside_ctrl_c` (a process group of its own on Windows, a session of its own
  on POSIX) and `procutil.run_to_the_end`, used by `ShadowRepo._git` and by the hand-off's git in the checkout.
  Where the press raises `KeyboardInterrupt`, it is raised once the command has ended, so `subprocess.run` does
  not kill a git that holds `index.lock`. Tests in `tests/test_ctrl_c_shield.py`: the arguments at both call
  sites for each system, and on Windows a real console Ctrl+C during a restore with every file put back.
- **Not done.** Push and `ls-remote` stay on the terminal on purpose (ssh may ask for a passphrase there; a push
  cut short loses nothing). On POSIX a commit hook or ssh-key signing that reads the terminal now fails fast.
  No real SIGINT test on POSIX.

### SEC-12 What the repository above a project ignores is not snapshotted, sent to a model or committed
- **Type.** Security. **Priority.** P1. **Effort.** M.
- **Problem.** The snapshot repository's work tree is the project folder, so only ignore files inside it were
  read. With `build/`, `*.tsbuildinfo` and `secrets.json` ignored at the top of the repository and the project
  in `apps/web`, all three were in the run's changed files, the secret's text was in the diff sent to a model,
  a revert wrote over them, and `--pr` failed at `git add` after `git switch -c`.
- **Built 2026-12-05.** `ShadowRepo._ignored_by_repository` asks the person's repository at each snapshot
  (`ls-files --others --ignored --exclude-standard --directory`, 60 seconds at most, no program its settings
  name) and the answers join the frozen excludes; a folder is left out whole only when a rule names it; a
  snapshot repository from before forgets those paths once. `hand_off` and `make_patch` leave ignored paths out
  (`check-ignore`), the note names them, a run whose every change is ignored stops before the branch is made,
  and a failed `git add` goes back to the base branch. Tests with real git in `tests/test_ignored_above.py`.
- **Not done.** A run resumed across the upgrade, and `contexer restore` of a run from before it, still see what
  the old snapshots recorded. On a git that does not list the files of a folder holding only ignored files,
  that folder is left out whole. No whole `contexer run --pr` in a monorepo was run.

### REL-22 The dev server's readiness check does not take another program's address for the app
- **Type.** Reliability. **Priority.** P1. **Effort.** M.
- **Problem.** `appserver/devserver.py` treated any localhost address in the dev server's log as a candidate
  from the first poll. A proxy target or a second server answered first and `start()` returned it (7.7 s,
  another program's address, in the audit).
- **Built 2026-12-05, taken out of 0.9.1, restored 2026-12-06.** The given port is tried alone for 30 s. An
  announced address is then used only when the given port is closed or answers with no page (a 4xx outside
  the ready set), the words before it do not give it to something else, and on Windows and Linux a process of
  the started tree listens there (`appserver/listener.py`). An address labelled API or backend is the last
  resort. The status line says when one is used. Tests in `tests/test_devserver_address.py`.
- **Why it was taken out, and what that was.** Its test failed on macOS in CI: a second server's address was
  returned although the app's port should have opened after 14 s. The stand-in server in the test was built
  on Python's `HTTPServer`, whose `server_bind` looks the machine's own name up; on the macOS runner that took
  about 30 s, so the stand-in's port opened half a minute late and every timing in the test was off. The
  stand-in now binds without the lookup. The product code is as it was reviewed.
- **Not done.** macOS is not asked who listens on a port. The word list of labels is not complete. A server
  that really moved to another port costs 30 s per start.

### REL-23 The time limits on `[app] reset` and on the install end the whole command
- **Type.** Reliability. **Priority.** P2. **Effort.** S.
- **Problem.** `appserver/reset.py` and the install in `appserver/devserver.py` used `subprocess.run(timeout=)`
  on a shell command or npm's launcher. The limit killed that one process; on Windows the real command held the
  pipe and `communicate()` then had no limit, on POSIX it kept running. A run cancelled during a reset waited
  for it.
- **Built 2026-12-05.** `procutil.run_tree`: `spawn_tree`, a bounded read, a kill of the whole tree,
  `TimeoutExpired` with the output so far. The reset and the install use it; messages unchanged.
  `VerificationSession.reset_before_each` kills the reset's tree when its wait is cancelled. Tests in
  `tests/test_reset.py` and `tests/test_devserver.py`.
- **Not done.** Ctrl+C during an install is not wired to kill it. A reset cancelled before its process is
  spawned runs to its limit.

### DX-13 Three small files that break quietly are read, or refused with a sentence
- **Type.** Developer experience. **Priority.** P2. **Effort.** S.
- **Problem.** A `credentials.toml` with a byte-order mark read as no keys and the next save kept only the new
  key. A `run.lock` whose process id now belonged to another program refused every run. A `turns.json` written
  by PowerShell failed with "Unexpected UTF-8 BOM" or a codec error.
- **Built 2026-12-05.** `config/user.py` reads with `utf-8-sig`; `save_credential` raises `UserConfigError` for
  a file it cannot read and leaves it as it is; `contexer setup` says so before asking for a key.
  `checkpoint/lock.py` records the holder's start time and compares it; a lock without it behaves as before.
  `agents/scripted.py` reads UTF-8 and UTF-16 with a mark and names the file in every error. Tests in
  `tests/test_byok.py` and `tests/test_run_safety.py`.
- **Not done.** The "Next" hint for a bad turns file in `cli/run_cli.py` still names `--agent`. `run` and
  `doctor` do not report an unreadable `credentials.toml`.

### REL-29 `contexer verify "<goal>"` does not say PASS when no model drafted the checks
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** With no model, or one that did not answer, `verify GOAL` fell back to checks from fixed rules,
  asked no approval, and passed on "the page loads without errors": "PASS: 1 verified", exit 0, for a goal the
  page did not meet.
- **Built 2026-12-05.** `gate/decision.py: goal_not_proven`; `cli/gate_cli.py: goal_not_tested`, applied in
  `run_verification` to the text, `result.json` and `--json`. It also applies `Contract.nothing_tests_the_goal`
  (issue 183) in `verify GOAL`, where that draft is not saved. Tests in `tests/test_gate_decision.py`,
  `tests/test_verify_cli.py`, `tests/test_hollow_checks.py`.
- **Not done.** A rules draft with a real check for quoted text is also needs action. `contract draft` still
  saves a weak draft.

### REL-27 Approve never writes to a file other than the one it read
- **Type.** Reliability. **Priority.** P1. **Effort.** S.
- **Problem.** A copied contract with its original's id: `contract approve` on the copy overwrote the
  original's approved checks; a replay ran one id twice.
- **Built 2026-12-05.** `contract/store.py`: `approve` writes the file it loaded; a contract of the project
  whose `id` is not its file name is a `ContractError` naming both and the fix. Tests in
  `tests/test_contract_files.py`.
- **Not done.** An id typed in another case on Windows is refused, not matched.

### REL-28 A hand-written contract with a misspelt key, or with no checks, is not approved or passed in silence
- **Type.** Reliability. **Priority.** P1. **Effort.** M.
- **Problem.** Unknown keys were ignored, an empty contract could be approved, and `judged = "block"` did
  nothing and was not read by the gate.
- **Built 2026-12-05.** `contract/keys.py` and `contract/store.py` refuse an unknown key in a file by name;
  `approve` refuses no criteria; `gate/decision.py` blocks an undecided criterion under `block`; `verify` and
  `replay` read `[gate] judged`. Tests in `tests/test_contract_files.py` and `tests/test_gate_decision.py`.
- **Not done.** `run` under `block` spends its repair rounds before saying so; the MCP server and the stop hook
  stay advisory.

### DX-16 A contract file that cannot be read is one sentence in every command
- **Type.** Developer experience. **Priority.** P1. **Effort.** S.
- **Problem.** Tracebacks in `contract list` and `run`, a usage box and exit 2 in `replay` and `verify`, library
  text in `doctor`, and `test` read the contracts after a model call.
- **Built 2026-12-05.** `contract/store.py` words the error and adds `readable()`; `cli/__init__.py` turns a
  `ContractError` from any command into the sentence, a next step and exit 3; `contract list` lists what it can
  read; `test` reads the contracts first. Tests in `tests/test_contract_files.py`.
- **Not done.** `run --contract` still stops on a broken file other than the one asked for.

### DX-15 A `contexer.toml` or a contract saved by Windows tools is read, or refused with a sentence
- **Type.** Developer experience. **Priority.** P2. **Effort.** S. **Open: the `contexer.toml` half.**
- **Problem.** A byte-order mark or UTF-16 from PowerShell gave a wrong error or a traceback.
- **Built 2026-12-05 (contract half).** `contract/store.py` reads past a mark and refuses other encodings with
  one sentence. Tests in `tests/test_contract_files.py`.

### DX-17 A model that cannot be reached is reported as that, not as a goal to rewrite
- **Type.** Developer experience. **Priority.** P1. **Effort.** S.
- **Problem.** With a saved model that did not answer, `run` ended "Write the goal more concretely", `test`
  ended "Could not test: Connection error.", and `doctor` showed a tick.
- **Built 2026-12-05.** `llm/chat.py: model_failed` (provider, model, address, what came back, next commands),
  used by `graph/nodes.py` and `cli/test_cli.py`. `cli/doctor_cli.py: ask_provider`: one model-list request,
  8 s, a "Provider" line, none for `claude-code`. Tests in `tests/test_model_unreachable.py` and
  `tests/test_doctor.py`.
- **Not done.** A wrong OpenRouter key is not caught by doctor (its model list is public). Other ways the
  Intent agent stops with no check still say "more concretely".

### DX-20 `contexer run "<goal>"` before setup says to run setup, and drafts nobody approved do not pile up
- **Type.** Developer experience. **Priority.** P2. **Effort.** M.
- **Problem.** With no model, `run GOAL` started the app and a browser, saved checks from fixed rules and asked
  for approval, never naming `contexer setup`. Every try of a goal left one more draft, and no command removed
  a contract.
- **Built 2026-12-05.** `cli/run_cli.py` refuses before the app starts, with the sentence `contexer test` uses.
  Replacing an unapproved draft of the same goal was built and taken out after review: nothing in a file says
  whether a person edited it, so a second draft is still numbered.
  `contexer contract remove ID` in `cli/gate_cli.py`; the gate's draft message names it. Tests in
  `tests/test_run_errors.py`, `tests/test_contract_store.py`, `tests/test_contract_files.py`.
- **Not done.** A Contexer draft edited by hand is replaced when the same goal is drafted again. Removing a
  contract leaves its saved intent under `.contexer/intent`.
