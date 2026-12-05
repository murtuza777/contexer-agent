"""``contexer doctor``: check everything Contexer needs, with the fix for each problem."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import typer
from rich.console import Console
from rich.markup import escape
from rich.padding import Padding
from rich.table import Table

from contexer import __version__
from contexer.cli import term
from contexer.github.api import github_token
from contexer.llm import discovery
from contexer.llm.capabilities import ModelCapabilities, model_capabilities

if TYPE_CHECKING:
    import httpx

    from contexer.config.project import AuthSettings, ProjectConfig
    from contexer.llm.chat import ModelChoice

Status = Literal["ok", "warn", "fail"]
# Seconds doctor waits for the provider's model list: a provider that is not there must not make doctor slow.
PROVIDER_TIMEOUT = 8.0
_MARK = {"ok": "pass", "warn": "warn", "fail": "fail"}


@dataclass
class Finding:
    area: str
    status: Status
    detail: str
    fix: str = ""


def doctor(
    project_dir: Path = typer.Option(Path("."), "--dir", "-d", help="Project to check as well.", file_okay=False),
) -> None:
    """Check Python, Chromium, git, Node, a drafting model, coding agents and the project setup."""
    console = Console()
    term.header(console, "doctor", f"version {__version__}")
    with console.status("[dim]Checking the browser, tools, models and the project...[/]"):
        findings = environment_findings() + project_findings(project_dir.resolve())
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold")
    for f in findings:
        table.add_row(term.mark(_MARK[f.status]), escape(f.area), escape(f.detail))
        if f.fix and f.status != "ok":
            table.add_row("", "", f"[dim]→ {escape(f.fix)}[/]")
    console.print(Padding(table, (0, 0, 0, 2), expand=False))
    failures = [f for f in findings if f.status == "fail"]
    warnings = [f for f in findings if f.status == "warn"]
    console.print()
    if failures:
        term.note(console, "fail", f"[red]{len(failures)} problem(s) will stop Contexer from working.[/]")
    elif warnings:
        term.note(console, "warn", f"Ready, with {len(warnings)} warning(s).")
    else:
        term.note(console, "pass", "Everything Contexer needs is in place.")
    raise typer.Exit(code=1 if failures else 0)


def environment_findings() -> list[Finding]:
    from contexer.cli.gate_cli import compiler_llm
    from contexer.config.settings import OPENROUTER_FREE_ROUTER
    from contexer.observer.browser import INSTALL_COMMAND, chromium_status

    findings: list[Finding] = []
    py = sys.version_info
    findings.append(
        Finding("Python", "ok" if py >= (3, 11) else "fail", f"{py.major}.{py.minor}.{py.micro}", "Use Python 3.11 or newer")
    )

    ok, detail = asyncio.run(chromium_status())
    findings.append(Finding("Browser", "ok" if ok else "fail", detail, INSTALL_COMMAND))

    git = _version(["git", "--version"])
    findings.append(
        Finding("git", "ok" if git else "fail", git or "not found", "Install git; `contexer run` snapshots attempts with it")
    )

    node = _version(["node", "--version"])
    findings.append(
        Finding(
            "Node.js",
            "ok" if node else "warn",
            node or "not found (only needed for JavaScript apps)",
            "Install Node.js 18+ to verify Vite, Next.js and other JS apps",
        )
    )

    findings.append(_settings_finding())

    llm = compiler_llm(None)
    if llm is not None:
        detail = f"{llm.name} · {llm.model}"
        status: Status = "warn" if llm.name == "openrouter" and llm.model == OPENROUTER_FREE_ROUTER else "ok"
        findings.append(
            Finding(
                "Drafting model",
                status,
                detail + (" (free routing gives inconsistent drafts)" if status == "warn" else ""),
                "Set ANTHROPIC_API_KEY or OPENAI_API_KEY, or pin OPENROUTER_MODEL to a strong model",
            )
        )
        findings += _model_findings(llm.name, llm.model)
    else:
        findings.append(
            Finding(
                "Drafting model",
                "warn",
                "none configured: you can still write contracts by hand and replay them",
                "Set ANTHROPIC_API_KEY, OPENAI_API_KEY or OPENROUTER_API_KEY to draft checks from a goal",
            )
        )

    agents = [name for name in ("claude", "opencode", "codex") if shutil.which(name)]
    detail = ", ".join(agents) if agents else "none found (only `contexer run` needs one)"
    # Which model OpenCode would build with is a line of the project's findings: [agent] and [compiler] decide it too.
    findings.append(
        Finding(
            "Coding agents",
            "ok" if agents else "warn",
            detail,
            "Install Claude Code (npm i -g @anthropic-ai/claude-code), Codex or OpenCode for `contexer run`",
        )
    )

    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    quota = discovery.openrouter_free_quota(openrouter_key) if openrouter_key else None
    if quota is not None:
        findings.append(
            Finding(
                "Free requests",
                "ok" if quota.remaining >= discovery.LOW_FREE_REQUESTS else "warn",
                f"{quota.remaining} of {quota.limit} OpenRouter free-model requests left today (reset at 00:00 UTC)",
                "A small change takes about 15; $10 of OpenRouter credit raises the limit to 1,000 a day",
            )
        )

    token = github_token()
    findings.append(
        Finding(
            "GitHub",
            "ok" if token else "warn",
            "token found (`--pr`, `--issue` and commit statuses can use it)" if token else "no token (only `--pr`, `--issue` and `--github` need one)",
            "Run `gh auth login`, or set GITHUB_TOKEN",
        )
    )
    return findings


def project_findings(project: Path) -> list[Finding]:
    from contexer.appserver.detect import StartPlanError, plan_start
    from contexer.config.project import ProjectConfigError, load_project_config, load_project_env
    from contexer.contract import ContractError, ContractStore
    from contexer.workflow.inspector import RepositoryInspector

    findings: list[Finding] = []
    if not project.is_dir():
        return [Finding("Project", "fail", f"{project} is not a directory")]
    from contexer.riskscan import scan_project

    findings += [Finding("Secrets", "warn", risk.message) for risk in scan_project(project)]
    try:
        settings = load_project_config(project)
    except ProjectConfigError as exc:
        return [Finding("contexer.toml", "fail", str(exc), "Fix the file or delete it to use detection")]

    context = RepositoryInspector().inspect(project)
    if context.is_static_site and not settings.app.start:
        findings.append(Finding("App", "ok", f"{project.name}: static site, served by Contexer"))
    else:
        try:
            plan = plan_start(project, settings.app)
            install = ""
            if plan.install_argv and not (project / "node_modules").is_dir():
                install = f" (after `{' '.join([Path(plan.install_argv[0]).stem, *plan.install_argv[1:]])}`)"
            findings.append(Finding("App", "ok", f"{project.name}: starts with `{plan.display}`{install}"))
        except StartPlanError as exc:
            findings.append(
                Finding("App", "fail", str(exc), 'Add [app] start = "<command with {port}>" to contexer.toml')
            )
    if settings.auth is not None:
        findings.append(_sign_in_finding(project, settings.auth))
    findings += _agent_findings(project, settings)
    load_project_env(project)  # a model key kept in the project's .env, as a run reads it
    opencode = _opencode_finding(settings)
    if opencode is not None:
        findings.append(opencode)
    if settings.agent.escalate_model:
        # The pair as contexer.toml sets it. Whether this agent can switch is asked when a run starts: --agent may differ.
        # The number is the one a run with the file's rounds would use; --rounds can change it.
        from contexer.cli.run_resources import EscalationRefused, escalate_after_for

        first = settings.agent.model or "the coding agent's own default"
        try:
            after = escalate_after_for(settings.agent, settings.agent.max_repair_rounds)
            findings.append(
                Finding(
                    "Coding models",
                    "ok",
                    f"{first} first, then {settings.agent.escalate_model} "
                    f"after {after} repair{'' if after == 1 else 's'} that did not help",
                )
            )
        except EscalationRefused as exc:
            findings.append(Finding("Coding models", "fail", exc.why, exc.remedy[0].upper() + exc.remedy[1:]))

    try:
        contracts = ContractStore(project).list()
    except ContractError as exc:
        findings.append(Finding("Contracts", "fail", str(exc), "Fix or remove the invalid contract file"))
        return findings
    if not contracts:
        findings.append(
            Finding("Contracts", "warn", "none yet", 'contexer contract draft "<what must be true>"')
        )
        return findings
    by_status = {s: [c.id for c in contracts if c.status == s] for s in ("approved", "draft", "modified")}
    summary = ", ".join(f"{len(ids)} {status}" for status, ids in by_status.items() if ids)
    pending = by_status["draft"] + by_status["modified"]
    findings.append(
        Finding(
            "Contracts",
            "warn" if pending else "ok",
            summary,
            f"Review and approve: contexer contract approve {pending[0]}" if pending else "",
        )
    )
    return findings


def _settings_finding() -> Finding:
    """What `contexer setup` saved: the provider and model, and the coding agent with the model saved for it."""
    from contexer.config.user import contexer_home, load_user_settings

    saved = load_user_settings()
    if not saved.provider:
        return Finding("Settings", "warn", "no provider chosen yet", "Run `contexer setup` to bring your own key and pick models")
    building = ""
    if saved.agent:
        building = f" · coding agent {saved.agent}" + (f" on {saved.agent_model}" if saved.agent_model else "")
    return Finding("Settings", "ok", f"{saved.provider} · {saved.model or 'default model'}{building} (saved in {contexer_home()})")


def _opencode_finding(settings: ProjectConfig) -> Finding | None:
    """The model OpenCode would build with in this project and where it came from, as a run's header says it.

    None when OpenCode is neither installed nor the agent a run here would use. With no model to give it
    a run is refused before it starts (``agents/opencode_model.py``), so that is said here first: a
    warning when OpenCode is the agent a run would use.
    """
    from contexer.agents import create_agent
    from contexer.agents.opencode_model import NoCodingModel
    from contexer.cli.run_resources import choose_agent, model_origin

    chosen = choose_agent(settings.agent, None, None)[0] == "opencode"
    if not chosen and shutil.which("opencode") is None:
        return None
    flag = None if chosen else "opencode"
    prefix = "" if chosen else "with --agent opencode: "
    try:
        agent = create_agent(*choose_agent(settings.agent, flag, None), compiler=settings.compiler)  # starts nothing
    except NoCodingModel as exc:
        return Finding("OpenCode model", "warn" if chosen else "ok", prefix + exc.why, exc.remedy[0].upper() + exc.remedy[1:])
    return Finding("OpenCode model", "ok", f"{prefix}{agent.model} · {model_origin(agent, settings.agent, flag, None)}")


def _sign_in_finding(project: Path, auth: AuthSettings) -> Finding:
    from dotenv import dotenv_values

    secrets = auth.as_check().secrets()
    env_file = project / ".env"
    known = set(os.environ) | (set(dotenv_values(env_file)) if env_file.is_file() else set())
    missing = [name for name in secrets if name not in known]
    if missing:
        return Finding(
            "Sign-in",
            "fail",
            f"[auth] uses {', '.join(missing)}, which {'is' if len(missing) == 1 else 'are'} not set",
            "Set test credentials in the environment (CI secrets) or the project's .env, kept out of git",
        )
    if not secrets and any(step.action == "fill" for step in auth.steps):
        return Finding(
            "Sign-in",
            "warn",
            f"[auth] signs in at {auth.url} with credentials written in contexer.toml",
            'Use a test account and reference it as value = "${CONTEXER_TEST_PASSWORD}"',
        )
    using = f" with {', '.join(secrets)}" if secrets else ""
    return Finding("Sign-in", "ok", f"[auth] signs in at {auth.url}{using}")


def _agent_findings(project: Path, settings: ProjectConfig) -> list[Finding]:
    """One line for each agent ``[agents]`` gives a model or an effort: the model it runs on, and the effort beside it.

    An effort that is asked for and not sent is a warning that says why: the run itself leaves it out
    without a word (``build_model``), because a provider that does not know the parameter refuses the call.
    """
    from contexer.cli.gate_cli import compiler_llm
    from contexer.config.project import CREW_AGENTS

    findings: list[Finding] = []
    default = None
    records: dict[tuple[str, str], ModelCapabilities] = {}  # agents usually share a model: its record is read once
    for name in CREW_AGENTS:
        chosen, effort = settings.agents.for_agent(name), settings.agents.effort_for(name)
        if not chosen.model and not effort:
            continue
        provider = (chosen.provider or settings.compiler.provider) if chosen.model else None
        model = chosen.model
        if not provider:  # as `build_model` chooses: the drafting model's provider, and its model when none is named
            default = default or compiler_llm(project)
            if default is None:
                findings.append(Finding(f"Agent {name}", "warn", "no model is configured for it to run on", "Run `contexer setup`"))
                continue
            provider, model = default.name, model or default.model
        key = (provider, model or "")
        if key not in records:
            records[key] = _record(*key)
        record = records[key]
        detail = f"{record.provider} · {record.model}"
        if not effort:
            findings.append(Finding(f"Agent {name}", "ok", detail))
        elif record.reasoning_effort.value:
            findings.append(Finding(f"Agent {name}", "ok", f"{detail} · effort {effort}"))
        else:
            findings.append(
                Finding(
                    f"Agent {name}",
                    "warn",
                    f'{detail} · effort = "{effort}" is set and not sent ({record.reasoning_effort.origin()})',
                    "It runs at the provider's default. Remove effort for this agent, or give it a model that takes one",
                )
            )
    return findings


def _record(provider: str, model: str) -> ModelCapabilities:
    """The record of the model a run would use (no model request is made). Assumptions when it cannot be looked up."""
    from contexer.llm.base import LLMError
    from contexer.llm.chat import resolve_model

    try:
        choice = resolve_model(provider, model or None)  # the key and the endpoint a run would use
        return model_capabilities(choice.spec.id, choice.model, api_key=choice.api_key, base_url=choice.base_url)
    except (ValueError, LLMError):  # a provider outside the catalog, or one with no key or endpoint yet
        return ModelCapabilities(provider=provider, model=model)


def ask_provider(choice: ModelChoice, transport: httpx.BaseTransport | None = None) -> list[discovery.ModelInfo] | None:
    """The provider's model list: the one free request `contexer models` makes, with a short wait. No model is called.

    None for a provider with no address to ask (`claude-code` is a CLI with its own login, and doctor starts
    no `claude`). Raises ``discovery.DiscoveryError`` when the provider cannot be reached or refuses the key.
    """
    if choice.spec.cli:
        return None
    return discovery.list_models(choice.spec, choice.api_key, choice.base_url or None, transport, timeout=PROVIDER_TIMEOUT)


def _model_findings(provider: str, model: str) -> list[Finding]:
    """Whether the configured model's provider answers, then each capability of the model and where it is known from.

    The provider is asked once for its model list, and the model's record is read from that answer. A
    provider that does not answer is a warning, not a tick beside the model: seen on 0.9.0, a saved local
    model that was not running had every line green, and the run then ended as if the goal were at fault.
    """
    from contexer.llm.base import LLMError
    from contexer.llm.chat import resolve_model

    reached: list[Finding] = []
    try:
        choice = resolve_model(provider, model or None)  # the key and the endpoint a run would use
    except (ValueError, LLMError):  # a provider outside the catalog, or one with no key or endpoint yet
        record = ModelCapabilities(provider=provider, model=model)
    else:
        listed: list[discovery.ModelInfo] | None
        try:
            listed = ask_provider(choice)
            if listed is not None:
                reached.append(Finding("Provider", "ok", f"{choice.spec.label} answers at {choice.base_url}"))
        except discovery.DiscoveryError as exc:
            listed = []  # it was asked once: the record below does not ask again
            cannot = isinstance(exc, discovery.ProviderUnreachable) or "rejected the key" in str(exc)
            reached.append(
                Finding(
                    "Provider",
                    "warn",
                    str(exc),
                    "`contexer run` and `contexer test` cannot draft or test until it answers: start it, or correct "
                    "the address or the key with `contexer setup`"
                    if cannot
                    else "it does not list its models, which some gateways do not; a run may still work: "
                    "`contexer setup` tests one real request",
                )
            )
        record = model_capabilities(choice.spec.id, choice.model, api_key=choice.api_key, base_url=choice.base_url, models=listed)
    rows = record.rows()[1:]  # tool calling has its own line: it is the one that can stop the agents
    return [*reached, _tool_calling_finding(record), *[Finding(name, "ok", f"{value} ({origin})") for name, value, origin in rows]]


def _tool_calling_finding(record: ModelCapabilities) -> Finding:
    """Whether the model can drive Contexer's agents."""
    tools, model = record.native_tools, record.model
    if tools.source == "assumed":
        return Finding(
            "Tool calling",
            "ok",
            f"{model} is assumed to call tools: {record.provider or 'the provider'} does not say, and it was not "
            "measured. `contexer setup` measures it with one tool call",
        )
    return Finding(
        "Tool calling",
        "ok" if tools.value else "warn",
        (f"{model} can call tools" if tools.value else f"{model} cannot call tools, which Contexer's agents need")
        + f" ({tools.origin()})",
        "Choose a model that supports tool calling: `contexer models` marks them",
    )


def _version(argv: list[str]) -> str:
    exe = shutil.which(argv[0])
    if exe is None:
        return ""
    try:
        out = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or out.stderr).strip().splitlines()[0] if out.returncode == 0 else ""
