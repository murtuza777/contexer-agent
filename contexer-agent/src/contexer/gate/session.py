"""One verification pass: observe the running app, run each contract, decide."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

from contexer import __version__
from contexer.appserver import RunningApp
from contexer.appserver.reset import reset_command, run_reset, unknown_data
from contexer.browser.tools import sign_in_secrets
from contexer.config.project import (
    AuthSettings,
    ProjectConfig,
    ProjectConfigError,
    load_project_config,
    load_project_env,
)
from contexer.contract.models import Contract, utc_now
from contexer.evidence.rundir import RunDir
from contexer.gate.decision import decide
from contexer.gate.models import ContractOutcome, GateDecision, JudgedPolicy, RunResult
from contexer.llm.chat import clean_error
from contexer.observer.browser import browser_problem
from contexer.observer.models import BrowserObservation
from contexer.observer.playwright import PlaywrightObserver
from contexer.procutil import ProcessTree
from contexer.verification.checks import allow_secret_names
from contexer.verification.runner import SignInError
from contexer.verification.verifier import Verifier
from contexer.workflow.criteria import GoalAnalyzer
from contexer.workflow.inspector import RepositoryContext

# A dev server compiles each page and API route the first time it is hit, which
# on a cold start or a busy machine takes seconds; static files answer at once.
DEV_SERVER_TIMEOUT_SCALE = 2.5
DEV_SERVER_LOAD_TIMEOUT = 60.0


class ResetBeforeEach(Protocol):
    """Puts the app's data back: the default with no name, the named ``[app.data]`` with one. Answers why it failed."""

    def __call__(self, data: str | None = None) -> Awaitable[str | None]: ...


class _FromProject:
    """Sentinel: read [auth] from the project's contexer.toml."""


FROM_PROJECT = _FromProject()


class VerificationSession:
    """Verifies a running app against contracts and records the evidence.

    If the project configures ``[auth]``, the session signs in once (lazily)
    and every observation and check runs with that signed-in browser state,
    unless a check says ``"login": false``. Secrets referenced as ``${NAME}``
    come from the environment or the project's ``.env``.
    """

    def __init__(
        self,
        project_dir: str | Path,
        run: RunDir,
        verifier: Verifier | None = None,
        observer: PlaywrightObserver | None = None,
        auth: AuthSettings | None | _FromProject = FROM_PROJECT,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.run = run
        # No LLM by default: approved contracts replay without a model.
        self.verifier = verifier or Verifier(llm_provider=None)
        self.verifier.runner.project_root = self.project_dir  # where an `upload` step may take a file from
        self.observer = observer or PlaywrightObserver()
        config = _project_config(self.project_dir)
        self.auth: AuthSettings | None = (config.auth if config else None) if isinstance(auth, _FromProject) else auth
        # [app] reset: run before every check so checks don't see each other's server-side data.
        self.reset: str | None = config.app.reset if config else None
        # [app.data]: the starting data a check can name instead, each a command like the reset.
        self.data: dict[str, str] = dict(config.app.data) if config else {}
        self._app_env: dict[str, str] = dict(config.app.env) if config else {}
        load_project_env(self.project_dir)  # [auth] secrets can live in the project's .env
        if self.auth is not None:
            allow_secret_names(self.auth.as_check().secrets())  # what the person's own sign-in steps name
        self._started = time.monotonic()
        self._started_at = utc_now()
        self.load: BrowserObservation | None = None
        self.sign_in_error: str | None = None
        self._signed_in_state: dict[str, Any] | None = None

    async def signed_in_state(self, app: RunningApp) -> dict[str, Any] | None:
        """Sign in once per session; None when there is no [auth] or it failed."""
        if self.auth is None or self.sign_in_error is not None:
            return None
        if self._signed_in_state is None:
            try:
                self._signed_in_state = await self.verifier.runner.sign_in(
                    app.url, self.auth.url, self.auth.as_check(), screenshot=self.run.path / "sign-in.jpg"
                )
            except SignInError as exc:
                self.sign_in_error = str(exc)
                return None
            except Exception as exc:
                # The browser closing, a timeout outside a step, a page that will not load: to the run they
                # are all "could not sign in", and it goes on to say so instead of ending in a traceback.
                self.sign_in_error = f"{type(exc).__name__}: {clean_error(exc)}"
                return None
        return self._signed_in_state

    async def observe(self, app: RunningApp) -> BrowserObservation:
        """Load the app once (signed in, if configured): reachability, page errors, UI vocabulary."""
        state = await self.signed_in_state(app)
        kwargs: dict[str, Any] = {"screenshot": True, "screenshot_dir": self.run.path}
        if state is not None:
            kwargs["storage_state"] = state
        if app.kind == "dev":
            kwargs["timeout"] = DEV_SERVER_LOAD_TIMEOUT
        home = self._signed_in_home(app) if state is not None else ""
        self.load = await self.observer.observe(urljoin(app.url, home) if home else app.url, **kwargs)
        if home and self.load.ui_snapshot:
            # Seen on a real app: "/" was a public landing page even signed in, checks were drafted from
            # it, and the model never saw the app's own menu. The page shown is where sign-in lands, and
            # the drafting model is told its address, because a check still starts at "/".
            self.load.ui_snapshot = (
                f"Page address: {home} (where the app puts a person who has signed in; a check starts at /, so a "
                f"check about this page begins with a goto to {home})\n" + self.load.ui_snapshot
            )
        return self.load

    def _signed_in_home(self, app: RunningApp) -> str:
        """The path sign-in ended on, when it is on the app and is not the page the app opens anyway."""
        landed = urlsplit(getattr(self.verifier.runner, "signed_in_url", "") or "")
        base = urlsplit(app.url)
        if not landed.path or landed.netloc != base.netloc or landed.path.rstrip("/") == base.path.rstrip("/"):
            return ""
        return landed.path

    def reset_before_each(self, app: RunningApp) -> ResetBeforeEach | None:
        """What puts the app's data back before each check, or None when the project has no such command.

        Called with nothing it runs ``[app] reset``; called with a name it runs that ``[app.data]`` command
        instead. Every replay gets its data from here (``verify`` below, and the replays of ``contexer test``),
        and the runner calls it with the name a check gives (``verification/runner.py: _put_data_back``).
        """
        if not self.reset and not self.data:
            return None

        async def reset(data: str | None = None) -> str | None:
            if data is None:
                template = self.reset  # none: a project with only named data leaves the other checks as they were
            elif data in self.data:
                template = self.data[data]
            else:
                return unknown_data(data, self.data)
            if not template:
                return None
            started: list[ProcessTree] = []
            try:
                return await asyncio.to_thread(
                    run_reset, reset_command(template, app.url), self.project_dir, self._app_env, started=started
                )
            except asyncio.CancelledError:
                for tree in started:  # Ctrl+C: otherwise the worker thread, and the process, wait for the command
                    tree.kill(grace=0)
                raise

        return reset

    def undefined_data(self, contracts: list[Contract]) -> str | None:
        """Why ``contracts`` cannot be replayed here: a check starts from data this project does not define."""
        missing = [
            f'"{c.check.data}" (check {c.id} of {contract.id})'
            for contract in contracts
            for c in contract.criteria
            if c.check is not None and c.check.data is not None and c.check.data not in self.data
        ]
        if not missing:
            return None
        defined = f"It defines: {', '.join(sorted(self.data))}" if self.data else "It defines no starting data"
        return (
            f"A check starts from data this project does not define: {', '.join(missing)}. {defined}. "
            'Add the name with its command under [app.data] in contexer.toml, or change the check\'s "data".'
        )

    async def compile(
        self,
        goal: str,
        analyzer: GoalAnalyzer,
        contract_id: str,
        repo_context: RepositoryContext | None = None,
        origin: str = "",
    ) -> Contract:
        """Compile a goal into a draft contract grounded in the app's current UI.

        ``origin`` is where a goal nobody typed came from (a GitHub issue); the drafting prompt quotes it as data.
        """
        ui = self.load.ui_snapshot if self.load and self.load.success else ""
        analysis = await analyzer.analyze(goal, repo_context, ui, secrets=sign_in_secrets(self.auth), origin=origin)
        return Contract.from_analysis(analysis, contract_id)

    async def verify(
        self,
        app: RunningApp,
        contracts: list[Contract],
        *,
        require_approval: bool = True,
        judged_policy: JudgedPolicy = "advisory",
    ) -> RunResult:
        # Decided from the two files alone, before the app is opened: no check of a run is replayed when one
        # of them could only start from the wrong data.
        undefined = self.undefined_data(contracts)
        if undefined is not None:
            return self.result(app, [], decide([], app_error=undefined), require_approval=require_approval)
        load = self.load or await self.observe(app)
        outcomes: list[ContractOutcome] = []
        app_error: str | None = None
        if not load.success:
            # The browser's own call log ("navigating to ..., waiting until ...") says nothing a person can act on.
            why = " ".join(str(load.error or "").split("Call log")[0].split())
            app_error = browser_problem(load.error) or f"Application unreachable at {app.url}: {why}"
        elif self.sign_in_error is not None:
            app_error = (
                f"Could not sign in with the [auth] flow in contexer.toml: {self.sign_in_error}. "
                "Check the test credentials and the [auth] steps"
            )
            if app.kind == "dev":
                # Seen on a real app: it refused the sign-in because of the address, not the password.
                app_error += (
                    f". Contexer opened the app at {app.url}; if the app only lets people sign in from one "
                    "address, set that address's `host` and `port` under [app] in contexer.toml"
                )
            if (self.run.path / "sign-in.jpg").is_file():
                app_error += " (screenshot: sign-in.jpg in the run folder)"
            app_error += "."
        else:
            state = await self.signed_in_state(app)
            before_each = self.reset_before_each(app)
            for contract in contracts:
                extra: dict[str, Any] = {"artifacts_dir": self.run.checks_dir(contract.id)}
                if state is not None:
                    extra["storage_state"] = state
                if before_each is not None:
                    extra["before_each"] = before_each
                if app.kind == "dev":
                    extra["timeout_scale"] = DEV_SERVER_TIMEOUT_SCALE
                verification = await self.verifier.verify(
                    contract.goal,
                    load,
                    contract.to_analysis(),
                    app.repo_context,
                    **extra,
                )
                outcomes.append(ContractOutcome(contract=contract, verification=verification))

        decision = decide(
            outcomes,
            require_approval=require_approval,
            judged_policy=judged_policy,
            app_error=app_error,
        )
        return self.result(app, outcomes, decision, require_approval=require_approval)

    def result(
        self,
        app: RunningApp | None,
        outcomes: list[ContractOutcome],
        decision: GateDecision,
        *,
        require_approval: bool = True,
        error: str | None = None,
    ) -> RunResult:
        return RunResult(
            run_id=self.run.run_id,
            project_dir=str(self.project_dir),
            app_url=app.url if app else "",
            started_at=self._started_at,
            duration_seconds=time.monotonic() - self._started,
            require_approval=require_approval,
            contracts=outcomes,
            decision=decision,
            load=self.load,
            server_log_tail=app.log_tail() if app else "",
            contexer_version=__version__,
            run_dir=str(self.run.path),
            error=error,
        )


def _project_config(project_dir: Path) -> ProjectConfig | None:
    try:
        return load_project_config(project_dir)
    except ProjectConfigError:
        return None  # the app runner reports an invalid contexer.toml
