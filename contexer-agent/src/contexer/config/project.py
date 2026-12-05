"""Per-project settings from ``contexer.toml`` at the project root.

Everything is optional; detection fills the gaps. Example::

    [app]
    start = "npm run dev -- --port {port}"   # {port} is substituted
    port = 5173
    ready_path = "/"
    ready_timeout = 120
    install = true
    reset = "npm run db:reset"               # before every check

    [app.data]                               # other starting data a check can name: "data": "no-reports"
    no-reports = "npm run db:empty"

    [compiler]
    provider = "anthropic"   # or "openai", "openrouter"; default: whichever key is set
    model = "claude-opus-5-5"

    [gate]
    judged = "advisory"

    [agent]
    name = "claude-code"
    max_repair_rounds = 2
    budget_usd = 3.0
"""

from __future__ import annotations

import difflib
import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from contexer.verification.checks import (
    _LOCATOR_KEY_ALIASES,
    DATA_NAME_RULE,
    Check,
    Expectation,
    Locator,
    Step,
    valid_data_name,
)

CONFIG_FILE = "contexer.toml"


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str | None = None
    port: int | None = None
    # The name the browser opens the app at. An app that only lets people sign in from
    # http://localhost:3000 needs `host = "localhost"` and `port = 3000`. Where the app listens
    # does not change, and a name that is not this machine is refused.
    host: Literal["127.0.0.1", "localhost"] = "127.0.0.1"
    ready_path: str = "/"
    ready_timeout: float = 120.0
    install: bool = True
    env: dict[str, str] = Field(default_factory=dict)
    # Run before every check to put server-side data back (checks share the
    # app's database), e.g. "npm run db:reset". {url} and {port} are filled in.
    reset: str | None = None
    # More starting data, by name: `[app.data] no-reports = "npm run db:empty"`. A check that says
    # `"data": "no-reports"` starts from that command instead of `reset`. {url} and {port} are filled in.
    data: dict[str, str] = Field(default_factory=dict)

    @field_validator("data")
    @classmethod
    def _named_commands(cls, value: dict[str, str]) -> dict[str, str]:
        for name, command in value.items():
            if not valid_data_name(name):
                raise ValueError(f'"{name}" cannot name starting data: {DATA_NAME_RULE}')
            if not command.strip():
                raise ValueError(f'"{name}" has no command: give the command that loads this data, or remove the line')
        return {name: command.strip() for name, command in value.items()}


class GateSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    judged: Literal["advisory", "block"] = "advisory"


class LimitSettings(BaseModel):
    """What one run of Contexer's own agents may spend.

    ```toml
    [limits]
    tokens = 800000     # in and out together; default 1,500,000
    cost_usd = 2.50     # only where the provider reports prices
    ```
    """

    model_config = ConfigDict(extra="forbid")

    tokens: int | None = Field(default=None, gt=0)
    cost_usd: float | None = Field(default=None, gt=0)


CREW_AGENTS = ("intent", "planner", "tester", "challenger", "triage", "diagnoser", "reviewer")
# How hard a reasoning model thinks before it answers: the three values every provider with the setting takes.
Effort = Literal["low", "medium", "high"]


def _provider_id(value: str | None) -> str | None:
    """The catalog's id for a provider named in ``contexer.toml``; an unknown one is an error that lists them."""
    if value is None:
        return None
    from contexer.llm.catalog import provider_spec

    return provider_spec(value).id


class CrewAgentSettings(BaseModel):
    """One of Contexer's own agents: the model it runs on, how hard that model thinks and how many steps it may take."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    max_steps: int | None = Field(default=None, gt=0)
    effort: Effort | None = None

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, value: str | None) -> str | None:
        return _provider_id(value)

    @model_validator(mode="after")
    def _provider_needs_a_model(self) -> CrewAgentSettings:
        # Used to be read and dropped: the agent ran on the default provider and nothing said so.
        if self.provider and not self.model:
            raise ValueError(f"provider = \"{self.provider}\" is set with no model: add model = \"...\" beside it, or remove provider")
        return self


class AgentsSettings(BaseModel):
    """Cost controls for a run, and a model per agent.

    ```toml
    [agents]
    max_usd = 5.00              # one budget: the coding agent and Contexer's agents together
    input_usd_per_mtok = 2.50   # prices, for a provider that reports none (Azure, most others)
    output_usd_per_mtok = 15.00
    cached_input_usd_per_mtok = 0.25  # optional: input the provider read from its cache; unset, it costs what input costs
    effort = "medium"          # how hard a reasoning model thinks, for every agent: low, medium or high

    [agents.triage]             # intent, planner, tester, challenger, triage, diagnoser, reviewer
    model = "gpt-5.4-mini"      # a cheaper model for a small decision
    effort = "low"              # the agent's own wins

    [agents.reviewer]
    max_steps = 8
    ```

    ``contexer run`` and ``contexer test`` both read it. A model that cannot be built, and a
    provider named with no model, stop the command before it starts.

    A reasoning model bills its thinking as output tokens, which is what ``effort`` is for. It is
    sent only to a model known to take it (``llm/capabilities.py``), and ``contexer doctor`` says
    when it is not. Unset, nothing is sent and the provider's default applies.
    """

    model_config = ConfigDict(extra="forbid")

    max_usd: float | None = Field(default=None, gt=0)
    input_usd_per_mtok: float | None = Field(default=None, ge=0)
    output_usd_per_mtok: float | None = Field(default=None, ge=0)
    cached_input_usd_per_mtok: float | None = Field(default=None, ge=0)
    effort: Effort | None = None
    intent: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    planner: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    tester: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    challenger: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    triage: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    diagnoser: CrewAgentSettings = Field(default_factory=CrewAgentSettings)
    reviewer: CrewAgentSettings = Field(default_factory=CrewAgentSettings)

    def for_agent(self, name: str) -> CrewAgentSettings:
        if name not in CREW_AGENTS:
            raise KeyError(f"there is no agent named '{name}'")
        return getattr(self, name)

    def effort_for(self, name: str) -> Effort | None:
        """The effort asked for ``name``: its own, else the one for every agent, else None (nothing is sent)."""
        return self.for_agent(name).effort or self.effort


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "claude-code"
    model: str | None = None
    max_repair_rounds: int = 2
    budget_usd: float | None = None
    turn_timeout: float = 900.0
    # Seconds a turn may go with nothing at all from the agent before it is ended early, with the model and
    # the time in the reason; 0 turns it off. Acted on where the adapter can tell a silent model from an
    # agent inside a long command (OpenCode); the others are left to turn_timeout.
    silence_timeout: float = Field(default=240.0, ge=0)
    # A stronger model, in the form the agent takes, for what `model` could not fix: the run switches to it
    # once, after `escalate_after` repair rounds in a row that did not raise the best score (graph/facts.py).
    # Unset, escalate_after is 2, or less when the run has too few rounds for that (cli/run_resources.py:
    # escalate_after_for); a number written here is taken as written.
    escalate_model: str | None = None
    escalate_after: int | None = Field(default=None, ge=1)

    @field_validator("escalate_model")
    @classmethod
    def _names_a_model(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("names no model: give the stronger model's name, or remove the line")
        return value.strip() if value is not None else None


class AuthSettings(BaseModel):
    """How to sign in before checks run. Values may use ``${ENV_VAR}`` secrets.

    ```toml
    [auth]
    url = "/login"
    steps = [
      { action = "fill", target = { label = "Email" }, value = "${CONTEXER_TEST_EMAIL}" },
      { action = "fill", target = { label = "Password" }, value = "${CONTEXER_TEST_PASSWORD}" },
      { action = "click", target = { role = "button", name = "Sign in" } },
    ]
    expect = [{ kind = "url", contains = "/dashboard" }]
    ```
    """

    model_config = ConfigDict(extra="forbid")

    url: str = "/"
    steps: list[Step] = Field(min_length=1)
    expect: list[Expectation] = Field(min_length=1)

    def as_check(self) -> Check:
        return Check(steps=list(self.steps), expect=list(self.expect), login=False)


class CompilerSettings(BaseModel):
    """Which model compiles goals into checks (draft quality depends on it)."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None  # any id from contexer.llm.catalog (`contexer models --providers`)
    model: str | None = None

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, value: str | None) -> str | None:
        return _provider_id(value)


class ReviewSettings(BaseModel):
    """What the review of a passing run may do beyond reading the diff.

    ```toml
    [review]
    dependency_lookup = false   # do not ask npm or PyPI about the packages a change adds
    command_timeout = 1200      # seconds each of the project's own commands may take; default 600
    prove_notes = false         # do not ask a model for unit tests for the review's notes, and run none
    ```

    The lookup sends each added package's name to a public registry. A name that is misspelt here is
    an error, not a setting that is quietly left on.

    ``command_timeout`` is for one command (``npm run test``, ``lint``, ``typecheck``), not for all of
    them together. A command that takes longer is stopped; the run then says the project's tests are
    not known to pass, and a pull request stays a draft. The default is the reviewer's
    ``DEFAULT_COMMAND_TIMEOUT`` (a test keeps the two the same).
    """

    model_config = ConfigDict(extra="forbid")

    dependency_lookup: bool = True
    command_timeout: float = Field(default=600.0, gt=0)
    # A model's note may ask for a repair when a unit test written for it fails (crew/proofs.py). Off: the
    # notes are advice, as they were, and no test a model wrote is run in the project.
    prove_notes: bool = True

    @field_validator("command_timeout", mode="before")
    @classmethod
    def _seconds(cls, value: object) -> object:
        # TOML's `true` would otherwise be read as one second.
        if isinstance(value, bool):
            raise ValueError("must be a number of seconds above 0")
        return value


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app: AppSettings = Field(default_factory=AppSettings)
    auth: AuthSettings | None = None
    compiler: CompilerSettings = Field(default_factory=CompilerSettings)
    gate: GateSettings = Field(default_factory=GateSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    agents: AgentsSettings = Field(default_factory=AgentsSettings)
    limits: LimitSettings = Field(default_factory=LimitSettings)
    review: ReviewSettings = Field(default_factory=ReviewSettings)


class ProjectConfigError(Exception):
    """``contexer.toml`` exists but cannot be used."""


# Names that steer Contexer's own tools (git, the GitHub client, the interpreters it starts, where its requests
# go). A .env file never sets them: the coding agent can write that file, and a repository can carry one.
_ENV_NEVER_FROM_FILE = ("GIT_", "LD_", "DYLD_", "PYTHON", "SSL_CERT_", "OTEL_")
_ENV_NAMES_NEVER_FROM_FILE = {
    "PATH", "PATHEXT", "COMSPEC", "SHELL", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS", "GITHUB_API_URL", "GITHUB_SERVER_URL",
    "GH_HOST", "GH_ENTERPRISE_TOKEN", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "OPENCODE_SERVER_URL",
}  # fmt: skip
_ENV_NEVER_FROM_FILE_SUFFIXES = ("_PROXY",)
# Where a model key is sent. Taken from a file only together with the key it belongs to (see ``_endpoint_key``).
_ENDPOINT_SUFFIXES = ("_BASE_URL", "_ENDPOINT", "_API_BASE")
# Projects whose .env this process has read. It is read once, before any coding agent runs.
_env_loaded: set[str] = set()


def _steers(name: str) -> bool:
    upper = name.upper()
    return upper in _ENV_NAMES_NEVER_FROM_FILE or upper.startswith(_ENV_NEVER_FROM_FILE) or upper.endswith(_ENV_NEVER_FROM_FILE_SUFFIXES)


def _endpoint_key(name: str, values: dict[str, str | None]) -> str | None:
    """The key variable an endpoint variable belongs to, or None when ``name`` is not an endpoint."""
    upper = name.upper()
    if not upper.endswith(_ENDPOINT_SUFFIXES):
        return None
    if upper == "CONTEXER_LLM_BASE_URL":
        from contexer.llm.catalog import provider_spec

        provider = (values.get("CONTEXER_LLM_PROVIDER") or os.environ.get("CONTEXER_LLM_PROVIDER") or "custom").strip().lower()
        try:
            return provider_spec(provider).key_env
        except ValueError:
            return "CONTEXER_CUSTOM_API_KEY"
    stem = upper
    for suffix in _ENDPOINT_SUFFIXES:
        stem = stem.removesuffix(suffix)
    return f"{stem}_API_KEY"


def load_env_file(env_file: str | Path, on_refused: Callable[[str], None] | None = None) -> None:
    """Load one ``.env`` file into the environment. Every place Contexer reads such a file goes through here.

    An exported variable wins over the file; the file wins over what ``contexer setup`` saved. Two kinds of
    name are not taken, and ``on_refused`` is told which:

    * names that steer Contexer's own tools (``_ENV_NEVER_FROM_FILE``);
    * an endpoint (``OPENAI_BASE_URL``, ``AZURE_OPENAI_ENDPOINT``, ``CONTEXER_LLM_BASE_URL``) whose key does not
      come from this same file: a file must not be able to send a key the person exported, or saved with
      ``contexer setup``, to another address.
    """
    path = Path(env_file)
    if not path.is_file():
        return
    from dotenv import dotenv_values

    from contexer.config.user import from_user_settings, given_by_project

    values = dict(dotenv_values(path))

    def taken(name: str) -> bool:
        return values.get(name) is not None and (name not in os.environ or from_user_settings(name))

    takes = {name: taken(name) for name in values}  # decided before anything is set
    for name, value in values.items():
        key = _endpoint_key(name, values)
        if _steers(name) or (key is not None and not takes.get(key, False)):
            if on_refused is not None:
                on_refused(name)
            continue
        if value is not None and takes[name]:
            os.environ[name] = value
            given_by_project(name)


def load_nearest_env() -> None:
    """Load the ``.env`` nearest the working folder (it, or a parent's), filtered as every such file is."""
    from dotenv import find_dotenv

    nearest = find_dotenv(usecwd=True)
    if nearest:
        load_env_file(nearest)


def load_project_env(project_dir: str | Path, on_refused: Callable[[str], None] | None = None) -> None:
    """Load ``<project>/.env`` into the environment, once per process.

    Model and agent keys and ``[auth]`` test credentials can live there, and
    the coding agent Contexer starts inherits them.

    Once, because the coding agent can write ``.env`` and git usually ignores
    it: what appears there after the run began is not configuration. And some
    names are never taken from it at all (see :func:`load_env_file`).
    """
    key = str(Path(project_dir).resolve())
    if key in _env_loaded:
        return
    _env_loaded.add(key)
    load_env_file(Path(project_dir) / ".env", on_refused)


def load_project_config(project_dir: str | Path) -> ProjectConfig:
    path = Path(project_dir) / CONFIG_FILE
    if not path.is_file():
        return ProjectConfig()
    try:
        data = tomllib.loads(_text(path))
        unknown = _unknown_names(data, ProjectConfig, [])
        if unknown:
            more = len(unknown) - 5
            raise ProjectConfigError(f"Invalid {path}: {'; '.join(unknown[:5])}" + (f"; and {more} more" if more > 0 else ""))
        return ProjectConfig.model_validate(data)
    except ValidationError as exc:
        raise ProjectConfigError(f"Invalid {path}: {_problems(exc)}") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProjectConfigError(f"Invalid {path}: {exc}") from exc


def _text(path: Path) -> str:
    """The file's text, read as Windows tools save it.

    A byte-order mark is read past: with one, a first line that reads ``[app]`` was "Invalid statement
    (at line 1, column 1)". Windows PowerShell 5.1's ``>`` writes UTF-16, which ended the command in a
    traceback; that, and any other encoding, is one sentence that says how to save the file. UTF-16 with
    no mark is valid UTF-8 full of NUL characters, which no TOML file has.
    """
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    if text is None or "\x00" in text:
        raise ProjectConfigError(
            f"Invalid {path}: it is not saved as UTF-8 (Windows PowerShell's `>` writes UTF-16); save it as UTF-8 and run again"
        )
    return text


# What people write for a name that is spelt nothing like it: the flag's name, or the page's. Only what was seen.
_ALSO_CALLED = {"login": "auth", "rounds": "max_repair_rounds"}


def _table_model(annotation: object) -> type[BaseModel] | None:
    """The model of the table, or of each table of the list, that a field holds; None for a plain value."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return next((found for found in map(_table_model, get_args(annotation)) if found is not None), None)


def _read_names(model: type[BaseModel]) -> dict[str, type[BaseModel] | None]:
    """Every name ``model`` reads from a table, with the model of the table under that name (None: a plain value)."""
    names: dict[str, type[BaseModel] | None] = {}
    for name, field in model.model_fields.items():
        names[name] = _table_model(field.annotation)
        if field.alias:
            names[field.alias] = names[name]
    if model is Locator:
        names.update(dict.fromkeys(_LOCATOR_KEY_ALIASES))  # testid, selector: the other names a target takes
    return names


def _unknown_names(table: dict[str, object], model: type[BaseModel], where: list[str]) -> list[str]:
    """A sentence for every name in the file that Contexer does not read, with the nearest name it does.

    A misspelt name was dropped without a word: ``[apps]``, ``rest`` for ``reset`` and ``[login]`` for
    ``[auth]`` all gave "Ready", and a replay that never reset and never signed in. The steps and
    expectations under ``[auth]`` are checked here, by their names, and not by their models
    (verification/checks.py): the same models read what a model drafts, where an extra field is dropped.
    Only names are said, never a value: under ``[auth]`` a value can be a password.
    """
    known = _read_names(model)
    said: list[str] = []
    listed = False
    for name, value in table.items():
        if name in known:
            inner = known[name]
            for index, item in enumerate(value if isinstance(value, list) else [value]):
                if inner is not None and isinstance(item, dict):
                    said += _unknown_names(item, inner, [*where, name, *([str(index)] if isinstance(value, list) else [])])
            continue
        near = _ALSO_CALLED.get(name)
        if near not in known:
            near = next(iter(difflib.get_close_matches(name, list(known), n=1)), None)
        # A name that is right one table down, or under another section, is said before a guess at the spelling:
        # `[agents] max_steps` belongs to one agent's table, and `[limits] max_usd` (the flag's name) to `[agents]`.
        # Another section is not said for a name inside a step or an expectation: a step's `model` is not `[agent] model`.
        below = ", ".join(inner_name for inner_name, inner in known.items() if inner and name in inner.model_fields)
        elsewhere = " or ".join(
            f"[{section}] {name}"
            for section, inner in _read_names(ProjectConfig).items()
            if inner and name in inner.model_fields and model.__module__ == __name__
        )
        if not where and isinstance(value, dict):
            hint = f"did you mean [{near}]?" if near else "the sections are " + ", ".join(f"[{section}]" for section in known)
            said.append(f"[{name}] is not a section; {hint}")
            continue
        if not where:
            hint = f"did you mean {elsewhere}?" if elsewhere else "put it under the section it belongs to"
            said.append(f"{name} is outside any section; {hint}")
            continue
        if below:
            hint = f"; it is a setting of the tables under it ({below})"
        elif elsewhere or near:
            hint = f"; did you mean {elsewhere or near}?"
        else:  # nothing to point at: the names there are, said once for the table
            hint = "" if listed else "; the settings there are " + ", ".join(model.model_fields)
            listed = True
        said.append(f"[{where[0]}] {'.'.join([*where[1:], name])} is not a setting{hint}")
    return said


def _problems(exc: ValidationError) -> str:
    """What is wrong, in the file's own words: ``[app] host: ...``.

    The library's text names its own classes and links to its documentation. It also quotes the value
    it was given, and under ``[auth]`` that value can be a password, so nothing there is quoted.
    """
    said: list[str] = []
    for error in exc.errors()[:5]:
        where = [str(part) for part in error["loc"]]
        name = f"[{where[0]}] {'.'.join(where[1:])}".strip() if where else "the file"
        why = str(error["msg"]).removeprefix("Value error, ")
        why = why[0].lower() + why[1:] if why else "is not valid"
        given = error.get("input")
        quotable = isinstance(given, (str, int, float, bool)) and len(str(given)) <= 60 and where[:1] != ["auth"]
        said.append(f"{name}: {why}" + (f" (it is {given!r})" if quotable else ""))
    more = len(exc.errors()) - len(said)
    return "; ".join(said) + (f"; and {more} more" if more > 0 else "")


def prove_notes(project_dir: str | Path) -> bool:
    """Whether the review may run a unit test a model wrote for a note. Off when the file cannot be read: nothing is run on a guess."""
    try:
        return load_project_config(project_dir).review.prove_notes
    except ProjectConfigError:
        return False


def dependency_lookup(project_dir: str | Path) -> bool:
    """Whether the review may ask a package registry about added packages. Off when the file cannot be read: nothing is sent on a guess."""
    try:
        return load_project_config(project_dir).review.dependency_lookup
    except ProjectConfigError:
        return False
