"""Non-interactive commands: verify, replay and contract management.

These are what CI and scripts call. Exit codes are part of the interface:
0 pass, 1 fail, 2 needs action, 3 error.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape

from contexer.appserver import AppStartError, RunningApp, open_app
from contexer.cli import term
from contexer.contract import Contract, ContractError, ContractStore
from contexer.contract.models import (
    INSTEAD_OF_A_RUN,
    UNCHECKED_HEADING,
    UNOBSERVABLE_HEADING,
    cannot_observe,
    unobservable_parts,
)
from contexer.evidence import RunDir, write_evidence
from contexer.evidence.report import result_json
from contexer.gate import GateDecision, RunResult
from contexer.gate.decision import goal_not_proven
from contexer.gate.session import VerificationSession
from contexer.integrations.replay import probe as probe_access
from contexer.llm.base import LLMProvider
from contexer.verification.access import AccessReport
from contexer.verification.runner import CheckRunner
from contexer.verification.verifier import Verifier
from contexer.workflow.criteria import NO_DRAFTING_MODEL, GoalAnalyzer

contract_app = typer.Typer(help="Create, review and approve acceptance contracts.", no_args_is_help=True)

_VERDICT_MARK = {"verified": "pass", "refuted": "fail", "unverified": "open"}
_METHODS = {"assertion": "[dim]proven[/]", "judgment": "[yellow]LLM-judged[/]", "heuristic": "[yellow]heuristic[/]"}

DirOption = typer.Option(Path("."), "--dir", "-d", help="Project directory.", file_okay=False)
UrlOption = typer.Option(None, "--url", "-u", help="Use an app you already run instead of starting one.")
JudgedOption = typer.Option(
    None,
    "--judged",
    help="Criteria with no check: advisory, or block (they then stop the gate). Default: \\[gate] judged in contexer.toml, else advisory.",
)


def judged_policy(project_dir: Path, flag: str | None) -> str:
    """What a criterion with no check does to the gate: ``--judged``, else ``[gate] judged`` in contexer.toml, else advisory.

    ``verify`` and ``replay`` took the flag only, so the setting the README shows under ``[gate]`` reached
    ``run`` and never the gate. A contexer.toml that cannot be read is said by the command when it opens the app.
    """
    if flag:
        return flag
    from contexer.config.project import ProjectConfigError, load_project_config

    try:
        return load_project_config(project_dir).gate.judged
    except ProjectConfigError:
        return "advisory"


def register(app: typer.Typer) -> None:
    from contexer.cli.bench_cli import bench
    from contexer.cli.demo_cli import demo
    from contexer.cli.doctor_cli import doctor
    from contexer.cli.hook_cli import hook_app
    from contexer.cli.init_cli import init
    from contexer.cli.issue_cli import issue_app
    from contexer.cli.mcp_cli import mcp
    from contexer.cli.run_cli import run
    from contexer.cli.runs_cli import restore, runs_app
    from contexer.cli.setup_cli import models, setup
    from contexer.cli.test_cli import test

    # `contexer --help` lists commands by what a person is doing, in the order they meet them.
    start, build, ci, more = "Get started", "Build and prove", "CI and GitHub", "More"
    app.command("setup", rich_help_panel=start)(setup)
    app.command("demo", rich_help_panel=start)(demo)
    app.command("doctor", rich_help_panel=start)(doctor)
    app.command("init", rich_help_panel=start)(init)
    app.command("test", rich_help_panel=build)(test)
    app.command("run", rich_help_panel=build)(run)
    app.command("verify", rich_help_panel=build)(verify)
    app.add_typer(contract_app, name="contract", rich_help_panel=build)
    app.add_typer(runs_app, name="runs", rich_help_panel=build)
    app.command("restore", rich_help_panel=build)(restore)
    app.command("mcp", rich_help_panel=build)(mcp)
    app.add_typer(hook_app, name="hook", hidden=True)
    app.command("replay", rich_help_panel=ci)(replay)
    app.add_typer(issue_app, name="issue", rich_help_panel=ci)
    app.command("models", rich_help_panel=more)(models)
    app.command("bench", rich_help_panel=more)(bench)


# -- verify / replay -----------------------------------------------------------


def verify(
    goal: str | None = typer.Argument(None, help="Compile this goal into a draft contract and verify it."),
    contract: list[str] = typer.Option([], "--contract", "-c", help="Contract id or file to verify (repeatable)."),
    all_contracts: bool = typer.Option(False, "--all", "-a", help="Verify every contract in the project."),
    project_dir: Path = DirOption,
    url: str | None = UrlOption,
    judged: str | None = JudgedOption,
    trace: str = typer.Option("off", "--trace", help="Playwright traces: off, on-failure or on."),
    json_output: bool = typer.Option(False, "--json", help="Print result.json to stdout."),
    open_report: bool = typer.Option(False, "--open", help="Open the HTML report when done."),
    github: bool = typer.Option(False, "--github", help="Post a contexer/acceptance commit status (needs GITHUB_TOKEN)."),
    probe: bool = typer.Option(
        False, "--probe", help="Also ask the app's API, signed out, for what the signed-in pages read. Advice; never changes the verdict."
    ),
) -> None:
    """Prove the running app against contracts; exit 0 pass, 1 fail, 2 needs action, 3 error."""
    if not goal and not contract and not all_contracts:
        raise typer.BadParameter("give a GOAL, --contract ID, or --all")
    if judged not in (None, "advisory", "block"):
        raise typer.BadParameter("--judged must be 'advisory' or 'block'")
    if trace not in ("off", "on", "on-failure"):
        raise typer.BadParameter("--trace must be 'off', 'on' or 'on-failure'")
    judged = judged_policy(project_dir, judged)
    console = Console(stderr=json_output)
    result = asyncio.run(
        run_verification(
            project_dir,
            goal=goal,
            contract_refs=contract,
            all_contracts=all_contracts,
            url=url,
            judged=judged,  # type: ignore[arg-type]
            trace=trace,  # type: ignore[arg-type]
            console=console,
            probe=probe,
        )
    )
    _report_to_github(result, console, project_dir, post=github)
    _finish(result, console, json_output, open_report)


def replay(
    project_dir: Path = DirOption,
    url: str | None = UrlOption,
    judged: str | None = JudgedOption,
    trace: str = typer.Option("on-failure", "--trace", help="Playwright traces: off, on-failure or on."),
    json_output: bool = typer.Option(False, "--json", help="Print result.json to stdout."),
    open_report: bool = typer.Option(False, "--open", help="Open the HTML report when done."),
    github: bool = typer.Option(False, "--github", help="Post a contexer/acceptance commit status (needs GITHUB_TOKEN)."),
) -> None:
    """Replay every approved contract with no LLM calls (the CI gate)."""
    verify(
        goal=None,
        contract=[],
        all_contracts=True,
        project_dir=project_dir,
        url=url,
        judged=judged,
        trace=trace,
        json_output=json_output,
        open_report=open_report,
        github=github,
        probe=False,
    )


def changed_since_base(project_dir: Path, contracts: list[Contract], base_ref: str) -> list[str]:
    """A warning for each contract whose approved content differs from the same file on ``base_ref``.

    An approval is a hash of the goal and the checks, and whoever edits the file can recompute it. So a pull
    request can drop a check and still show as approved. The gate cannot know whether the change was meant;
    it can say that it happened, so that the person reviewing reads the contract's diff. A contract the base
    does not have is not listed: a new contract weakens nothing.
    """
    project = Path(project_dir).resolve()
    warnings: list[str] = []
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=project, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return warnings
    if top.returncode != 0:
        return warnings
    root = Path(top.stdout.strip()).resolve()
    store = ContractStore(project)
    for contract in contracts:
        try:
            relative = store.path_for(contract.id).resolve().relative_to(root).as_posix()
            shown = subprocess.run(
                ["git", "show", f"{base_ref}:{relative}"], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=30
            )
            if shown.returncode != 0:
                continue  # not on the base, or no such base here
            before = Contract.model_validate(json.loads(shown.stdout))
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        if before.content_hash() != contract.content_hash():
            warnings.append(
                f"[{contract.id}] changed in this pull request: {len(before.criteria)} check(s) on {base_ref}, "
                f"{len(contract.criteria)} now. An approval can be recomputed by whoever edits the file, so read the "
                "contract's diff before relying on this result."
            )
    return warnings


def _report_to_github(result: RunResult, console: Console, project_dir: Path, *, post: bool) -> None:
    from contexer.github import GitHubReportError, detect_target, post_status, write_step_summary

    summary = write_step_summary(result)
    if summary is not None:
        console.print(f"[dim]Job summary written to {escape(str(summary))}[/]")
    base = os.environ.get("GITHUB_BASE_REF", "").strip()
    changed = changed_since_base(project_dir, [o.contract for o in result.contracts], f"origin/{base}") if base else []
    for warning in changed:
        term.note(console, "warn", escape(warning))
    if changed and summary is not None:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("\n### Contracts changed in this pull request\n\n" + "\n".join(f"- {w}" for w in changed) + "\n")
    if not post:
        return
    try:
        target = detect_target(project_dir)
        post_status(target, result.decision)
        console.print(f"{term.mark('pass')} Posted [bold]contexer/acceptance[/] on {escape(target.repo)}@{target.sha[:8]}")
    except GitHubReportError as exc:
        term.note(console, "warn", f"GitHub status not posted: {escape(str(exc))}")


async def run_verification(
    project_dir: Path,
    *,
    goal: str | None = None,
    contract_refs: list[str] | None = None,
    all_contracts: bool = False,
    url: str | None = None,
    judged: str = "advisory",
    trace: str = "off",
    console: Console | None = None,
    llm: LLMProvider | None = None,
    probe: bool = False,
) -> RunResult:
    """Resolve contracts, start the app, verify, and write the evidence."""
    access: AccessReport | None = None
    console = console or Console()
    project = project_dir.resolve()
    store = ContractStore(project)
    contracts = _resolve_contracts(store, contract_refs or [], all_contracts)

    run = RunDir.create(project)
    runner = CheckRunner(trace=trace)  # type: ignore[arg-type]
    session = VerificationSession(project, run, verifier=Verifier(llm_provider=None, runner=runner))
    _print_start(console, project, goal, contracts)

    def status(message: str) -> None:
        console.print(f"  [dim]{escape(message)}[/]")

    try:
        undefined = session.undefined_data(contracts)
        if undefined is not None:  # known from the contracts and contexer.toml: said before the app is started
            raise AppStartError(undefined)
        with open_app(project, url, log_path=run.server_log, on_status=status) as app:
            term.fields(console, [("App", f"{escape(app.url)} [dim]({app.kind})[/]")])
            with console.status("[dim]Loading the app...[/dim]"):
                await session.observe(app)
            not_tested: str | None = None
            if goal:
                analyzer = GoalAnalyzer(llm_provider=llm or compiler_llm(project))
                with console.status("[dim]Compiling the goal into executable checks...[/dim]"):
                    drafted = await session.compile(goal, analyzer, store.unique_id(goal), app.repo_context)
                not_tested = goal_not_tested(drafted, analyzer.last_error)
                print_drafted_by(console, analyzer)
                if not drafted.nothing_tests_the_goal():  # such a draft is not written, as `contract draft` writes none
                    path = store.save(drafted)
                    term.fields(console, [("Draft", escape(term.path(path)))])
                    warn_if_weak_draft(console, drafted, analyzer.last_error)
                    contracts = [drafted, *(c for c in contracts if c.id != drafted.id)]  # not the draft it replaced
            if not_tested and not contracts:
                result = session.result(app, [], GateDecision(outcome="needs_action", reasons=[not_tested]), require_approval=False)
            else:
                with console.status(f"[dim]Running {sum(len(c.criteria) for c in contracts)} checks in Chromium...[/dim]"):
                    result = await session.verify(
                        app,
                        contracts,
                        require_approval=not goal,
                        judged_policy=judged,  # type: ignore[arg-type]
                    )
                if not_tested:  # the page loading clean is not this goal proven: never a pass, in the text and in --json
                    result.decision = goal_not_proven(result.decision, not_tested)
            if probe:
                with console.status("[dim]Asking the app's API as a signed-out visitor...[/dim]"):
                    access = await probe_access(session, app, contracts)
    except AppStartError as exc:
        decision = GateDecision(outcome="error", reasons=[str(exc)])
        result = session.result(None, [], decision, require_approval=not goal, error=str(exc))
        result.server_log_tail = exc.log_tail

    write_evidence(result, run)
    render_result(console, result)
    if access is not None:
        (run.path / "access.json").write_text(json.dumps(access.as_dict(), indent=2), encoding="utf-8")
        _render_access(console, access)
    return result


def _render_access(console: Console, access: AccessReport) -> None:
    term.section(console, "Access", "advice from asking the app's API signed out; it does not change the verdict")
    for finding in access.findings:
        console.print(f"  {term.mark('open')} {escape(finding.line())}")
    console.print(f"  [dim]{escape(access.summary())}[/]")
    if access.findings:
        console.print("  [dim]If that data is not meant for everyone, the server must check who is asking.[/]")


def _resolve_contracts(store: ContractStore, refs: list[str], all_contracts: bool) -> list[Contract]:
    """The contracts to verify. One that cannot be read ends the command (``cli/__init__.py`` says why, exit 3).

    It used to be raised as a bad parameter: a usage box and exit 2, which a gate reads as "needs action",
    for a file that was cut off.
    """
    contracts = [store.load(ref) for ref in refs]
    if all_contracts:
        known = {c.id for c in contracts}
        contracts.extend(c for c in store.list() if c.id not in known)
    return contracts


async def preview_draft(session: VerificationSession, app: RunningApp, contract: Contract) -> RunResult | None:
    """Run a draft's checks once on the app as it is now, so its reviewer sees how they fare."""
    if not any(c.check for c in contract.criteria):
        return None
    if contract.origin.strip():
        # Drafted from text anyone could write (an issue). Its steps are not run until a person has approved them.
        return None
    try:
        return await session.verify(app, [contract], require_approval=False)
    except Exception:  # a preview must never cost the user their draft
        return None


def print_draft_preview(console: Console, result: RunResult | None) -> None:
    """Facts for the person approving a draft: which checks already pass, fail, or cannot run yet."""
    if result is None or result.decision.outcome == "error":
        return
    executed = [
        r
        for o in result.contracts
        for r in (o.verification.criteria_results if o.verification else [])
        if r.check_result is not None
    ]
    if not executed:
        return
    passing = [r for r in executed if r.verdict == "verified"]
    failing = [r for r in executed if r.verdict == "refuted"]
    blocked = [r for r in executed if r.verdict == "unverified"]
    term.section(console, "Tried on the app as it is now", "before any change")
    if passing:
        console.print(
            f"  {term.mark('pass')} {len(passing)} already pass [dim]· they will guard that behaviour from now on: "
            f"{escape(', '.join(r.criterion_id for r in passing))}[/]"
        )
    if failing:
        console.print(f"  {term.mark('fail')} {len(failing)} fail [dim]· the change must make them pass, or the check is wrong[/]")
        for r in failing:
            detail = r.check_result.summary() if r.check_result else r.evidence
            console.print(f"      [dim]{escape(r.criterion_id)}: {escape(detail[:160])}[/]")
    if blocked:
        console.print(
            f"  {term.mark('open')} {len(blocked)} could not run [dim]· the element is not there yet, "
            "or the check names it differently[/]"
        )
        for r in blocked:
            step = r.check_result.failed_step if r.check_result and r.check_result.failed_step else r.evidence
            console.print(f"      [dim]{escape(r.criterion_id)}: {escape(step[:160])}[/]")
    if passing and not failing and not blocked:
        console.print(
            f"  {term.mark('warn')} Every check already passes. [dim]If the goal asks for new behaviour, "
            "these checks do not test it yet.[/]"
        )


def print_drafted_by(console: Console, analyzer: GoalAnalyzer) -> None:
    """Which model wrote the checks, and say so when it is not the one that was asked."""
    asked = analyzer.llm_provider.model if analyzer.llm_provider else None
    served = analyzer.drafted_by
    if not served:
        return
    if asked and served != asked:
        term.note(
            console,
            "warn",
            f"Drafted by {escape(served)} [dim]({escape(asked)} was unavailable, so the provider fell back; "
            "review these checks with extra care or retry later)[/]",
        )
    else:
        console.print(f"[dim]Drafted by {escape(served)}[/]")


def _rate_limited(reason: str | None) -> bool:
    return bool(reason) and ("rate limit" in str(reason).lower() or "429" in str(reason) or "free-models-per-day" in str(reason))


def goal_not_tested(contract: Contract, why: str | None) -> str | None:
    """Why a pass of ``contract``, just drafted from a goal, would say nothing about the goal. None when its checks test it.

    Two rules meet here, and each ends with the next command. No model drafted the checks (``source`` is
    ``rules``; ``why`` is the analyzer's ``last_error``): the one check that gates is that the page loads,
    whatever the goal. Or a model did and nothing in the app shows what the goal asks
    (``Contract.nothing_tests_the_goal``): what is left is the same page load.
    """
    if contract.nothing_tests_the_goal():
        return cannot_observe(contract.unobservable_lines(), "No contract was saved.")
    if contract.source != "rules":
        return None
    if why == NO_DRAFTING_MODEL:
        because, then = f": {why}", "`contexer setup` to choose a model, then run this again"
    elif _rate_limited(why):
        because, then = f" ({str(why).rstrip('.')})", "run this again when the model's limit has reset"
    elif why:
        because, then = f" ({why.rstrip('.')})", "`contexer doctor` to see whether the model answers, then run this again"
    else:
        because, then = ": the model returned none that can be run", "run this again, or choose a stronger model with `contexer setup`"
    return (
        f"[{contract.id}] no model drafted checks for this goal{because}. What ran came from fixed rules and "
        f"does not prove the goal. Next: {then}."
    )


def warn_if_weak_draft(console: Console, contract: Contract, reason: str | None = None) -> None:
    """Say loudly when a draft did not come from the model, and why, before anyone approves it."""
    if contract.source != "rules":
        return
    executable = sum(1 for c in contract.criteria if c.check)
    why = f"Why: {reason}\n" if reason else ""
    hint = "Retry"
    if reason and "free-models-per-day" in reason:
        hint = "OpenRouter's daily free-model limit is used up (it resets at 00:00 UTC; credits raise it). Retry later"
    elif reason and ("rate limit" in reason.lower() or "429" in reason):
        hint = "The model is rate-limited. Retry in a minute"
    console.print()
    term.note(console, "warn", "[bold yellow]Weak draft[/]")
    if reason == NO_DRAFTING_MODEL:  # there was no model to return anything, and a stronger one is not what is missing
        console.print(
            f"  No model is configured, so this draft was built from simple rules and only has {executable} "
            "executable check(s): far too few to define done."
        )
        console.print(
            "  Run `contexer setup` to choose a model (or set ANTHROPIC_API_KEY, OPENAI_API_KEY or OPENROUTER_API_KEY), "
            "or edit the contract file and add checks before approving it."
        )
        return
    console.print(
        "  The model did not return usable checks, so this draft was built from simple rules and only "
        f"has {executable} executable check(s): far too few to define done."
    )
    if why:
        console.print(f"  [dim]{escape(why.strip())}[/]")
    console.print(
        f"  {escape(hint)}, use a stronger drafting model (ANTHROPIC_API_KEY or OPENAI_API_KEY, or \\[compiler] in "
        "contexer.toml), or edit the contract file and add checks before approving it."
    )


def compiler_llm(project_dir: Path | None = None) -> LLMProvider | None:
    """The model that compiles goals into checks: [compiler] in contexer.toml, then env, then any key."""
    from contexer.config.project import ProjectConfigError, load_project_config, load_project_env
    from contexer.config.settings import load_config
    from contexer.llm.factory import compiler_provider

    settings = None
    if project_dir is not None:
        load_project_env(project_dir)  # a model key kept in the project's .env
        try:
            settings = load_project_config(project_dir).compiler
        except ProjectConfigError:
            settings = None
    try:
        return compiler_provider(load_config(), settings)
    except Exception:
        return None



def _finish(result: RunResult, console: Console, json_output: bool, open_report: bool) -> None:
    if json_output:
        sys.stdout.write(result_json(result) + "\n")
    if open_report and result.run_dir:
        webbrowser.open(Path(result.run_dir, "report.html").resolve().as_uri())
    raise typer.Exit(code=result.decision.exit_code)


# -- rendering -----------------------------------------------------------------


def _print_start(console: Console, project: Path, goal: str | None, contracts: list[Contract]) -> None:
    term.header(console, "verify", project.name)
    rows = [("Goal", escape(goal))] if goal else []
    rows += [("Contract", f"{escape(c.id)} [dim]· {c.status}[/]") for c in contracts]
    term.fields(console, rows)


_CONTRACT_STATUS = {"approved": "[dim]approved[/]", "draft": "[yellow]draft[/]", "modified": "[yellow]modified since approval[/]"}


def render_result(console: Console, result: RunResult) -> None:
    for outcome in result.contracts:
        contract = outcome.contract
        term.section(console, contract.goal)
        console.print(f"[dim]{escape(contract.id)} ·[/] {_CONTRACT_STATUS[contract.status]}")
        verification = outcome.verification
        if verification is None:
            continue
        for r in verification.criteria_results:
            console.print(
                f"  {term.mark(_VERDICT_MARK[r.verdict])} {escape(r.description)} "
                f"[dim]· {escape(r.criterion_id)} ·[/] {_METHODS.get(r.method, r.method)}"
            )
            check = r.check_result
            if check is not None and not r.passed:
                for line in check.failure_report().splitlines()[1:10]:
                    style = "red" if line.strip().startswith(("actual", "uncaught", "console error")) else "dim"
                    console.print(f"      [{style}]{escape(line.strip())}[/]")
            elif check is None and not r.passed and r.evidence:
                console.print(f"      [dim]{escape(r.evidence)}[/]")
    render_decision(console, result)


def render_decision(console: Console, result: RunResult) -> None:
    """The verdict line, its reasons, and where the evidence is."""
    d = result.decision
    console.print()
    console.print(f"[bold {term.OUTCOME_STYLE[d.outcome]}]{escape(d.headline())}[/]")
    term.bullets(console, [escape(reason) for reason in d.reasons[:6]])
    if len(d.reasons) > 6:
        console.print(f"  [dim]… {len(d.reasons) - 6} more in the report[/]")
    rows: list[tuple[str, str]] = []
    # Checks from fixed rules are not offered for approval as they are: the reason above says what to do first.
    drafts = [o.contract.id for o in result.contracts if o.contract.status != "approved" and o.contract.source != "rules"]
    if drafts and not result.require_approval:
        rows.append(("Approve", f"contexer contract approve {escape(drafts[0])}"))
    if result.run_dir:
        rows.append(("Report", escape(term.path(Path(result.run_dir, "report.html")))))
    rows.append(("Took", term.duration(result.duration_seconds)))
    console.print()
    term.fields(console, rows, indent=0)


def print_checklist(console: Console, contract: Contract, *, steps: bool = True) -> None:
    """A contract as a numbered checklist, each check's steps beneath it."""
    executable = sum(1 for c in contract.criteria if c.check)
    term.section(console, "Definition of done", f"{contract.id} · {executable} of {len(contract.criteria)} checks run in a browser")
    for n, criterion in enumerate(contract.criteria, 1):
        how = "" if criterion.check else " [yellow](judged by a model)[/]"
        console.print(f"  [dim]{n:>2}[/]  {escape(criterion.description)}{how}")
        if steps and criterion.check:
            for line in criterion.check.describe_lines():
                console.print(f"      [dim]{escape(line)}[/]")
    left_out = contract.unchecked_lines()
    if left_out:  # wherever the checks are read, what they leave out of the goal is read with them
        console.print()
        console.print(f"  [yellow]{UNCHECKED_HEADING}[/]")
        term.bullets(console, [escape(line) for line in left_out], indent=4)
    not_checked = contract.unobservable_lines()
    if not_checked:  # apart from the checks: nothing above proves these
        console.print()
        console.print(f"  [yellow]{UNOBSERVABLE_HEADING}[/]")
        term.bullets(console, [escape(line) for line in not_checked], indent=4)


# -- contract subcommands --------------------------------------------------------


@contract_app.command("list")
def contract_list(project_dir: Path = DirOption) -> None:
    """List the project's contracts and their approval status."""
    console = Console()
    # The ones that can be read are still listed: this is the command a person runs to see what is wrong.
    contracts, unreadable = ContractStore(project_dir).readable()
    if not contracts and not unreadable:
        console.print("[dim]No contracts yet. Create one with:[/] contexer contract draft \"<goal>\"")
        return
    colors = {"approved": "dim", "draft": "yellow", "modified": "red"}
    for c in contracts:
        checks = sum(1 for crit in c.criteria if crit.check)
        console.print(
            f"[{colors[c.status]}]{c.status:<9}[/] [bold]{escape(c.id)}[/] "
            f"[dim]{checks}/{len(c.criteria)} executable ·[/] {escape(c.goal.splitlines()[0] if c.goal else '')}"
        )
    for problem in unreadable:
        term.note(Console(stderr=True), "fail", escape(str(problem)))
    if unreadable:
        raise typer.Exit(code=3)


@contract_app.command("show")
def contract_show(contract_id: str, project_dir: Path = DirOption) -> None:
    """Print a contract as a readable checklist."""
    console = Console()
    contract = _load_or_exit(ContractStore(project_dir), contract_id)
    console.print()
    console.print(f"[bold]{escape(contract.goal)}[/]")
    rows = [("Status", f"{contract.status} [dim]· drafted from {contract.source}[/]")]
    if contract.approval:
        a = contract.approval
        rows.append(("Approved", f"by {escape(a.by)} at {escape(a.at)} [dim]· sha256 {a.sha256[:12]}[/]"))
    term.fields(console, rows, indent=0)
    print_checklist(console, contract)


@contract_app.command("remove")
def contract_remove(
    contract_id: str,
    project_dir: Path = DirOption,
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before removing a contract that was approved."),
) -> None:
    """Remove a contract. A draft is removed at once; a contract that was approved is asked about first."""
    from contexer.cli.test_cli import is_interactive

    console = Console()
    store = ContractStore(project_dir)
    try:
        path = store.contract_file(contract_id)  # an id of this project; never a path
    except ContractError as exc:
        Console(stderr=True).print(f"[red]✗[/] {escape(str(exc))}")
        raise typer.Exit(code=3) from exc
    try:
        contract = store.load(contract_id)
        # What is lost with it, said before the question. A draft guards nothing yet.
        was = {"draft": "", "approved": "is approved", "modified": "was approved and has changed since"}[contract.status]
        count = f"{len(contract.criteria)} check{'' if len(contract.criteria) == 1 else 's'}"
        losing = f"{contract_id} {was} ({count}): removing it takes that out of every replay." if was else ""
    except ContractError as exc:
        losing = f"{contract_id} cannot be read, so whether it was approved is not known: {exc}."
    if losing and not yes:
        console.print(escape(losing))
        if not is_interactive():
            term.note(console, "warn", "Nothing was removed: nobody is at the terminal to confirm. Pass --yes to remove it.")
            raise typer.Exit(code=2)
        if not typer.confirm("Remove it?", default=False):
            console.print("Nothing was removed.")
            return
    store.remove(contract_id)
    console.print(f"{term.mark('pass')} Removed [bold]{escape(contract_id)}[/] [dim]({escape(str(path))})[/]")
    console.print("[dim]If the file was committed, commit its removal too, or the gate still replays it.[/]")


@contract_app.command("approve")
def contract_approve(
    contract_id: str,
    project_dir: Path = DirOption,
    by: str | None = typer.Option(None, "--by", help="Approver name (default: git user.name)."),
) -> None:
    """Approve a contract at its current content; later edits will need re-approval."""
    console = Console()
    store = ContractStore(project_dir)
    _load_or_exit(store, contract_id)
    contract = store.approve(contract_id, by)
    assert contract.approval is not None
    console.print(
        f"{term.mark('pass')} Approved [bold]{escape(contract.id)}[/] as {escape(contract.approval.by)} "
        f"[dim](sha256 {contract.approval.sha256[:12]})[/]"
    )
    console.print(f"[dim]Commit {escape(str(store.path_for(contract.id)))} so the gate replays it.[/]")


@contract_app.command("draft")
def contract_draft(
    goal: str,
    project_dir: Path = DirOption,
    url: str | None = UrlOption,
    contract_id: str | None = typer.Option(None, "--id", help="Contract id (default: from the goal)."),
) -> None:
    """Compile a goal into a draft contract grounded in the running app's UI."""
    console = Console()
    store = ContractStore(project_dir)
    cid = contract_id or store.unique_id(goal)

    analyzer = GoalAnalyzer(llm_provider=compiler_llm(project_dir))

    async def _draft() -> tuple[Contract, RunResult | None]:
        run = RunDir.create(project_dir)
        session = VerificationSession(project_dir, run)
        try:
            with open_app(project_dir, url) as app:
                await session.observe(app)
                drafted = await session.compile(goal, analyzer, cid, app.repo_context)
                return drafted, await preview_draft(session, app, drafted)
        except AppStartError as exc:
            term.note(console, "warn", f"{escape(str(exc))} [dim]Drafting without the live UI.[/]")
            return await session.compile(goal, analyzer, cid), None

    with console.status("[dim]Compiling the goal into checks, then trying them on the app as it is...[/dim]"):
        contract, preview = asyncio.run(_draft())
    if contract.nothing_tests_the_goal():
        # A draft of page loads under these descriptions would be approved by somebody. It is not written.
        term.error(console, "No contract was saved", unobservable_parts(contract.unobservable_lines()), INSTEAD_OF_A_RUN, 2)
        raise typer.Exit(code=2)
    path = store.save(contract)
    print_checklist(console, contract)
    print_draft_preview(console, preview)
    print_drafted_by(console, analyzer)
    warn_if_weak_draft(console, contract, analyzer.last_error)
    console.print()
    term.fields(
        console,
        [("Saved", escape(term.path(path))), ("Next", f"review it, then contexer contract approve {escape(contract.id)}")],
        indent=0,
    )


def _load_or_exit(store: ContractStore, ref: str) -> Contract:
    try:
        return store.load(ref)
    except ContractError as exc:
        Console(stderr=True).print(f"[red]✗[/] {escape(str(exc))}")
        raise typer.Exit(code=3) from exc
