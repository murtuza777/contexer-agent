"""``contexer setup`` and ``contexer models``: bring your own key, pick models, prove they answer."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from contexer.cli import term
from contexer.config.user import (
    UserConfigError,
    UserSettings,
    contexer_home,
    load_credentials,
    load_user_settings,
    mask,
    save_credential,
    save_user_settings,
)
from contexer.llm.base import LLMProvider
from contexer.llm.capabilities import ModelCapabilities, model_capabilities, save_measurement
from contexer.llm.catalog import PROVIDERS, ProviderSpec, is_azure, normalize_endpoint, provider_spec
from contexer.llm.chat import ModelChoice, ToolCallingError, chat_model_from, check_tool_calling, clean_error
from contexer.llm.discovery import DiscoveryError, ModelInfo, ProviderUnreachable, check_key, list_models, try_model

AGENT_BINARIES = {"claude-code": "claude", "codex": "codex", "opencode": "opencode"}
# Between the key check that got no answer and the one more try setup makes by itself (DX-10).
RETRY_PAUSE_SECONDS = 1.5
_SUGGESTIONS = 12


def setup(
    provider: str | None = typer.Option(None, "--provider", "-p", help="Provider id (`contexer models --providers`)."),
    model: str | None = typer.Option(None, "--model", "-m", help="Model that drafts checks from goals."),
    key: str | None = typer.Option(None, "--key", help="API key; leave out to be asked without echo."),
    base_url: str | None = typer.Option(None, "--base-url", help="Endpoint for the 'custom' provider, or to override one."),
    agent: str | None = typer.Option(None, "--agent", help="Coding agent for `contexer run`: claude-code, codex or opencode."),
    agent_model: str | None = typer.Option(None, "--agent-model", help="Model for the coding agent (OpenCode: provider/model)."),
    test: bool = typer.Option(True, "--test/--no-test", help="Send one tiny request to prove the model answers."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Take the defaults instead of asking."),
    show: bool = typer.Option(False, "--show", help="Print the saved settings and exit."),
    browser: bool = typer.Option(False, "--browser", help="Only install Chromium, which every check runs in. Needs no key."),
) -> None:
    """Bring your own key: choose a provider and models, test them live, and save them for every project."""
    console = Console()
    if show:
        _show(console)
        return
    if browser:
        # Asked for by name, so nothing is confirmed: this is the command every hint points to.
        raise typer.Exit(code=0 if ensure_browser(console, ask=False, install=True) else 1)
    try:
        load_credentials(strict=True)  # said before a key is asked for: a file that cannot be read is not written
    except UserConfigError as exc:
        console.print(f"[red]✗[/] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    try:
        spec = _choose_provider(console, provider, yes)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    url = base_url or spec.endpoint()
    if not url and not spec.cli:
        if yes:
            raise typer.BadParameter(f"the {spec.id} provider needs --base-url")
        if spec.id == "azure":
            url = typer.prompt("Your Azure endpoint (for example https://my-resource.services.ai.azure.com)").strip()
        else:
            url = typer.prompt("Base URL of the OpenAI-compatible API (for example https://gateway.example.com/v1)").strip()
    url = normalize_endpoint(url)  # Azure: the resource alone, or the URL of one API, becomes .../openai/v1

    api_key, pasted = _choose_key(console, spec, key, yes)
    if spec.cli:
        # No key and no endpoint: the coding agent's own CLI answers, on the login it already has.
        try:
            check_key(spec, None, url)
        except DiscoveryError as exc:
            console.print(f"[red]✗[/] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
        console.print(f"[green]✓[/] `{spec.cli}` is installed. Contexer will call it with its tools off; it uses the login it already has.")
    elif api_key or not spec.local:
        _check_key(console, spec, api_key, url, ask=not yes)
        console.print(f"[green]✓[/] {escape(spec.label)} accepted the key")
    # A key the provider accepted is kept from here on, so a model that fails does not cost typing it again.
    keep_key = bool(pasted and api_key)
    if keep_key:
        save_credential(spec.key_env, api_key or "")

    try:
        available = list_models(spec, api_key, url)
    except DiscoveryError as exc:
        console.print(f"[yellow]![/] Could not list models: {escape(str(exc))}")
        available = []
    azure = spec.id == "azure" or is_azure(url)
    asking = not model and not yes  # someone is at the prompt, so a model that fails is one more question
    while True:
        chosen = _choose_model(console, spec, model, available, yes, azure)
        if not test:
            break
        llm = build_provider(spec, chosen, api_key, url)
        with console.status(f"[dim]Asking {escape(chosen)} for a one-word answer...[/]"):
            ok, detail, seconds = asyncio.run(try_model(llm))
        if ok:
            console.print(f"[green]✓[/] {escape(chosen)} answered in {seconds:.1f}s [dim]({escape(detail)})[/]")
            break
        console.print(f"[red]✗[/] {escape(chosen)} did not answer: {escape(detail)}")
        if azure:
            console.print("[dim]On Azure the model is the name you gave the deployment, which can differ from the model it serves.[/]")
        kept = " Your key is saved, so setup will not ask for it again." if keep_key else ""
        if not asking:
            console.print(f"[dim]No model was saved.{kept} Pick another model, or retry if the provider is rate-limiting.[/]")
            raise typer.Exit(code=1)
        console.print(f"[dim]No model is saved yet.{kept} Pick another, type the same one to retry, or press Ctrl+C to stop.[/]")
    record = _capabilities(console, spec, chosen, api_key, url, available, measure=test)

    agent_name, agent_choice = _choose_agent(console, spec, chosen, agent, agent_model, yes)
    if keep_key and agent_name == "codex" and spec.id == "openai":
        save_credential("CODEX_API_KEY", api_key or "")  # `codex exec` reads its API key from here
    saved = UserSettings(
        provider=spec.id,
        model=chosen,
        base_url=url if url != spec.base_url else None,
        agent=agent_name,
        agent_model=agent_choice,
    )
    path = save_user_settings(saved)

    console.print()
    console.print(f"[bold]Saved[/] [dim]{escape(str(path))}[/]")
    console.print(f"  drafting  {escape(spec.label)} · {escape(chosen)}")
    if agent_name:
        console.print(f"  building  {escape(agent_name)}{f' · {escape(agent_choice)}' if agent_choice else ''}")
    else:
        console.print("  building  [yellow]no coding agent installed[/] [dim](npm i -g opencode-ai, then run setup again)[/]")
    if pasted and api_key:
        console.print(f"  key       {escape(spec.key_env)} {escape(mask(api_key))} [dim]in {escape(str(contexer_home()))}, never in a project[/]")
    ensure_browser(console, ask=not yes)
    show_capabilities(console, record)
    console.print()
    console.print('[dim]Next:[/] contexer doctor · contexer run "<what must be true>" [dim](in your app\'s folder)[/]')


def _capabilities(
    console: Console,
    spec: ProviderSpec,
    model: str,
    api_key: str | None,
    url: str,
    available: list[ModelInfo],
    measure: bool,
) -> ModelCapabilities:
    """What is known about the chosen model. With ``measure``, tool calling nobody vouches for is tried once and saved.

    One real tool call (``check_tool_calling``): a few hundred tokens, made only where the provider's
    list is silent and the model is not one Contexer has run its agents on.
    """
    endpoint = normalize_endpoint(url)
    record = model_capabilities(spec.id, model, api_key=api_key, base_url=endpoint, models=available)
    if not measure or record.native_tools.source != "assumed":
        return record
    choice = ModelChoice(spec=spec, model=model, api_key=api_key or "local", base_url=endpoint)
    try:
        with console.status(f"[dim]Asking {escape(model)} to call one tool...[/]"):
            asyncio.run(check_tool_calling(chat_model_from(choice, max_tokens=2000)))
    except ToolCallingError:
        save_measurement(spec.id, endpoint, model, native_tools=False)
        console.print(
            f"[yellow]![/] {escape(model)} cannot call tools. It can still draft checks, but Contexer's agents "
            "need tool calling: `contexer test` will refuse it and `contexer run` will decide by fixed rules."
        )
    except Exception as exc:
        console.print(f"[yellow]![/] Tool calling could not be measured ({escape(clean_error(exc))}); it stays assumed.")
        return record
    else:
        save_measurement(spec.id, endpoint, model, native_tools=True)
        console.print(f"[green]✓[/] {escape(model)} called a tool and used its result")
    return model_capabilities(spec.id, model, api_key=api_key, base_url=endpoint, models=available)


def show_capabilities(console: Console, record: ModelCapabilities) -> None:
    """Each capability of the model and where it is known from."""
    console.print()
    console.print(f"[bold]What Contexer knows about {escape(record.model)}[/]")
    for name, value, origin in record.rows():
        console.print(f"  {name:<15} {escape(value)} [dim]({escape(origin)})[/]")


def ensure_browser(console: Console, ask: bool, install: bool = False) -> bool:
    """Every check runs in Chromium; offer to install it now rather than fail at the first check.

    ``install`` downloads it without asking (the person asked for exactly that). Otherwise ``ask`` decides
    whether they are asked; with neither, nothing is downloaded and the command to run later is printed.
    """
    from contexer.observer.browser import INSTALL_COMMAND, LINUX_DEPS_HINT, chromium_status

    ok, detail = asyncio.run(chromium_status())
    if ok:
        console.print(f"  browser   {escape(detail)}")
        return True
    console.print(f"  browser   [yellow]{escape(detail)}[/]")
    command = [sys.executable, "-m", "playwright", "install", "chromium"]
    if not install and (not ask or not typer.confirm("Install Chromium for Contexer now (about 150 MB)?", default=True)):
        console.print(f"  [dim]Install it later with:[/] {INSTALL_COMMAND}")
        return False
    if subprocess.call(command) != 0:
        console.print("[yellow]Chromium did not install.[/] Check the network and the disk, then run this again.")
        return False
    ok, detail = asyncio.run(chromium_status())
    console.print(f"  browser   {'' if ok else '[yellow]'}{escape(detail)}{'' if ok else '[/]'}")
    if not ok and detail != LINUX_DEPS_HINT and sys.platform.startswith("linux"):
        console.print(f"  [dim]{escape(LINUX_DEPS_HINT)}[/]")
    return ok


def models(
    provider: str | None = typer.Option(None, "--provider", "-p", help="Provider id (default: the one you set up)."),
    free: bool = typer.Option(False, "--free", help="Only free models (OpenRouter)."),
    search: str | None = typer.Option(None, "--search", "-s", help="Only models whose id contains this."),
    limit: int = typer.Option(30, "--limit", min=1, help="How many to show."),
    providers: bool = typer.Option(False, "--providers", help="List the providers you can bring a key for."),
) -> None:
    """List a provider's models (or, with --providers, every provider Contexer supports)."""
    console = Console()
    if providers:
        _show_providers(console)
        return
    configured = os.environ.get("CONTEXER_LLM_PROVIDER")
    try:
        spec = provider_spec(provider or configured or "openrouter")
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    paired = spec.id == configured
    url = normalize_endpoint((os.environ.get("CONTEXER_LLM_BASE_URL") if paired else None) or spec.endpoint())
    azure = spec.id == "azure" or is_azure(url)
    try:
        found = list_models(spec, spec.key(), url)
    except DiscoveryError as exc:
        console.print(f"[red]✗[/] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    if free:
        found = [m for m in found if m.free]
    if search:
        found = [m for m in found if search.lower() in m.id.lower()]
    current = os.environ.get("CONTEXER_LLM_MODEL") if paired else None
    if azure and not found and not search:
        console.print("[yellow]![/] Azure listed no deployments for this resource. Deploy a model at https://ai.azure.com.")
    _model_table(console, f"{spec.label} {'deployments' if azure else 'models'}", found[:limit], spec.default_model, current)
    if len(found) > limit:
        console.print(f"[dim]{len(found) - limit} more; narrow with --search or raise --limit.[/]")
    console.print(f"[dim]Use one: contexer setup --provider {spec.id} --model <id>[/]")


# -- choices --------------------------------------------------------------------


def _choose_provider(console: Console, provider: str | None, yes: bool) -> ProviderSpec:
    if provider:
        return provider_spec(provider)
    default = next((p for p in PROVIDERS if p.key() and not p.local), provider_spec("openrouter"))
    if yes:
        return default
    _show_providers(console)
    for spec in PROVIDERS:
        if spec.cli and shutil.which(spec.cli):
            console.print(f"[dim]No API key? `{spec.id}` runs Contexer on your {escape(spec.label.split(' (')[0])} login: one model for checking and for coding.[/]")
    answer = typer.prompt("Provider (number or id)", default=default.id).strip()
    if answer.isdigit() and 1 <= int(answer) <= len(PROVIDERS):
        return PROVIDERS[int(answer) - 1]
    return provider_spec(answer)


def _check_key(console: Console, spec: ProviderSpec, api_key: str | None, url: str, ask: bool) -> None:
    """Check the key with the provider, or exit with code 1.

    A provider that cannot be reached is tried once more by itself: one dropped connection is common and says
    nothing about the key. If it still cannot be reached, a person at the prompt is asked whether to try again,
    so the provider, the address and the key are not typed a second time. A key the provider refuses is never
    retried.
    """
    while True:
        failure: DiscoveryError | None = None
        for attempt in (1, 2):
            with console.status(f"[dim]Checking the key with {spec.label}...[/]"):
                try:
                    check_key(spec, api_key, url)
                    return
                except ProviderUnreachable as exc:
                    failure = exc
                    if attempt == 1:
                        time.sleep(RETRY_PAUSE_SECONDS)
                except DiscoveryError as exc:
                    console.print(f"[red]✗[/] {escape(str(exc))}")
                    raise typer.Exit(code=1) from exc
        console.print(f"[red]✗[/] {escape(str(failure))}")
        if not ask or not typer.confirm("Try again?", default=True):
            console.print("[dim]Nothing was saved. The provider could not be reached; your key was not refused.[/]")
            raise typer.Exit(code=1) from failure


def _choose_key(console: Console, spec: ProviderSpec, key: str | None, yes: bool) -> tuple[str | None, bool]:
    """The key to use, and whether it is new (to be saved)."""
    if key:
        return key.strip(), True
    existing = spec.key()
    if existing:
        if yes or typer.confirm(f"Use the {spec.key_env} already set ({mask(existing)})?", default=True):
            return existing, False
    if spec.local:
        return None, False
    if yes:
        raise typer.BadParameter(f"no {spec.key_env} is set; pass --key or export it")
    where = f" (get one at {spec.keys_url})" if spec.keys_url else ""
    pasted = typer.prompt(f"Paste your {spec.label} API key{where}", hide_input=True).strip()
    return pasted, True


def _choose_model(
    console: Console, spec: ProviderSpec, model: str | None, available: list[ModelInfo], yes: bool, azure: bool = False
) -> str:
    """The model Contexer itself runs on. On Azure that is a deployment, and ``available`` lists them."""
    known = {m.id for m in available}
    if model:
        if available and model not in known:
            console.print(f"[yellow]![/] {escape(model)} is not in {escape(spec.label)}'s model list; using it anyway.")
        return model
    suggestions = _suggest(spec, available)
    default = spec.default_model if (not available or spec.default_model in known) else ""
    default = default or (suggestions[0].id if suggestions else "")
    if yes:
        if not default:
            raise typer.BadParameter(f"pass --model; `contexer models --provider {spec.id}` lists them")
        return default
    if azure and suggestions:
        _model_table(console, f"Your {spec.label} deployments", suggestions, spec.default_model, None)
    elif azure:
        console.print("[yellow]![/] Azure listed no deployments for this resource. Deploy a model at https://ai.azure.com first.")
        console.print("[dim]If you have one, type the name you gave the deployment (not the name of the model it serves).[/]")
    elif spec.cli:
        _model_table(console, f"{spec.label} models", suggestions, spec.default_model, None)
        console.print(f"[dim]`{spec.default_model}` is the model your `{spec.cli}` is set to. A full model id works too.[/]")
    elif suggestions:
        _model_table(console, f"Some {spec.label} models", suggestions, spec.default_model, None)
        console.print(f"[dim]Any id from `contexer models --provider {spec.id}` works.[/]")
    # One model is asked for here; the coding agent's model comes with the agent, in the next question.
    console.print("[dim]This model is Contexer's own: it drafts the checks from your goal and runs its tester and reviewer.[/]")
    return typer.prompt("Deployment for Contexer" if azure else "Model for Contexer", default=default or None).strip()


def _choose_agent(
    console: Console,
    spec: ProviderSpec,
    model: str,
    agent: str | None,
    agent_model: str | None,
    yes: bool,
) -> tuple[str | None, str | None]:
    installed = [name for name, binary in AGENT_BINARIES.items() if shutil.which(binary)]
    if agent:
        name: str | None = agent
    else:
        if spec.native_agent in installed:
            recommended: str | None = spec.native_agent
        elif "opencode" in installed and spec.opencode_id:
            recommended = "opencode"
        else:
            recommended = installed[0] if installed else None
        name = recommended
        if installed and not yes:
            answer = typer.prompt(f"Coding agent for `contexer run` ({', '.join(installed)})", default=recommended or installed[0])
            name = answer.strip()
    if name and name not in AGENT_BINARIES:
        raise typer.BadParameter(f"unknown agent '{name}' (choose {', '.join(AGENT_BINARIES)})")
    if spec.cli and name == spec.native_agent and not agent_model and model != spec.default_model:
        agent_model = model  # one model for both; the default is whatever the agent itself is set to
    if name == "opencode" and not agent_model:
        # The rule a run uses when no coding model is saved (agents/opencode_model.py), so the two cannot disagree.
        agent_model = spec.opencode_model(model)
        if agent_model is None:
            without = (
                "it builds on a free model of your OpenRouter key"
                if os.environ.get("OPENROUTER_API_KEY", "").strip()
                else "`contexer run` will not start with OpenCode"
            )
            console.print(
                f"[yellow]![/] OpenCode has no {escape(spec.label)} provider; pass --agent-model provider/model. Without one, {without}."
            )
    return name, agent_model


def _suggest(spec: ProviderSpec, available: list[ModelInfo]) -> list[ModelInfo]:
    if spec.id == "openrouter":
        # Free models that can call tools first (a coding agent needs tools), biggest context first.
        picks = sorted((m for m in available if m.free and m.tools), key=lambda m: -(m.context or 0))
    else:
        picks = list(available)
    default = next((m for m in available if m.id == spec.default_model), None)
    if default is not None:
        picks = [default, *(m for m in picks if m.id != default.id)]
    return picks[:_SUGGESTIONS]


# -- output ---------------------------------------------------------------------


def _show_providers(console: Console) -> None:
    table = Table(show_header=True, header_style="dim", box=None, pad_edge=False)
    for column in ("#", "provider", "id", "key", "notes"):
        table.add_column(column)
    for n, spec in enumerate(PROVIDERS, 1):
        if spec.local:
            status = "[dim]none needed[/]"
        elif spec.key():
            status = f"[green]✓[/] {spec.key_env}"
        else:
            status = f"[dim]{spec.key_env}[/]"
        notes = [spec.note] if spec.note else []
        if spec.native_agent:
            notes.append(f"builds with {spec.native_agent}")
        elif spec.opencode_id:
            notes.append("builds with opencode")
        table.add_row(str(n), spec.label, spec.id, status, escape("; ".join(notes)))
    console.print(table)


def _model_table(console: Console, title: str, rows: list[ModelInfo], default: str, current: str | None) -> None:
    table = Table(title=title, show_header=True, header_style="dim", box=None, pad_edge=False, title_justify="left")
    deployments = any(m.base for m in rows)  # Azure: the name to use, then the model it serves
    for column in ("deployment", "serves") if deployments else ("model", "context", "free", "tools"):
        table.add_column(column)
    table.add_column("")
    for m in rows:
        if deployments:
            table.add_row(escape(m.id), escape(m.base or ""), "[green]current[/]" if m.id == current else "")
            continue
        marks = []
        if m.id == current:
            marks.append("[green]current[/]")
        if m.id == default:
            marks.append("[cyan]recommended[/]")
        table.add_row(
            escape(m.id),
            f"{m.context:,}" if m.context else "",
            {True: "yes", False: "", None: ""}[m.free],
            {True: "yes", False: "no", None: ""}[m.tools],
            " ".join(marks),
        )
    console.print(table)


def _show(console: Console) -> None:
    settings = load_user_settings()
    home = contexer_home()
    term.header(console, "setup", f"saved in {home}")
    if not settings.provider:
        console.print("  Not set up yet: run `contexer setup`.")
    else:
        console.print(f"  drafting  {escape(settings.provider)} · {escape(settings.model or 'default model')}")
        if settings.base_url:
            console.print(f"  endpoint  {escape(settings.base_url)}")
        console.print(f"  building  {escape(settings.agent or 'not chosen')}{f' · {escape(settings.agent_model)}' if settings.agent_model else ''}")
    try:
        for name, value in load_credentials(strict=True).items():
            console.print(f"  key       {escape(name)} {escape(mask(value))}")
    except UserConfigError as exc:
        console.print(f"  [yellow]![/] {escape(str(exc))}")
    overrides = [n for n in ("CONTEXER_LLM_PROVIDER", "CONTEXER_LLM_MODEL", "CONTEXER_AGENT") if os.environ.get(n)]
    if overrides:
        console.print("[dim]Exported variables and a project's contexer.toml take precedence over these.[/]")


def build_provider(spec: ProviderSpec, model: str, api_key: str | None, base_url: str) -> LLMProvider:
    """A provider for ``spec`` using exactly this key, model and endpoint (not whatever the environment says)."""
    from contexer.llm.openrouter import OpenAICompatibleProvider, OpenAIProvider, OpenRouterProvider

    if spec.cli:
        from contexer.llm.agent_cli import ClaudeCodeProvider

        return ClaudeCodeProvider(model=model)
    if spec.id == "openrouter":
        return OpenRouterProvider(api_key=api_key, model=model, base_url=base_url)
    if spec.id == "anthropic":
        from contexer.llm.anthropic import AnthropicProvider

        return AnthropicProvider(api_key=api_key, model=model)
    if spec.id == "openai":
        return OpenAIProvider(api_key=api_key, model=model, base_url=base_url)
    return OpenAICompatibleProvider.for_spec(spec, model=model, base_url=base_url, api_key=api_key)
