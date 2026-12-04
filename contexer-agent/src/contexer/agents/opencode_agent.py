"""Drive OpenCode through its HTTP server.

If no server answers at the configured URL, the adapter starts
``opencode serve`` itself (in its own process tree) and stops it on
``close()``. Models are named ``provider/model``. Which one a run uses when
none is named, and when it is refused instead, is in ``agents/opencode_model.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from contexer.agents.base import AgentTurn, CodingAgentAdapter, ProgressFn
from contexer.agents.claude_code import agent_env
from contexer.checkpoint.shadow import SECRET_FILES
from contexer.opencode.adapter import OpenCodeAdapter
from contexer.opencode.models import ExecutionStatus
from contexer.procutil import ProcessTree, spawn_tree

if TYPE_CHECKING:
    from contexer.config.project import CompilerSettings


class OpenCodeAgent(CodingAgentAdapter):
    name = "opencode"
    sets_model = True  # provider/model, on every message
    # The turn's result (opencode/adapter.py) carries no cost, so a turn's cost is recorded as unknown.
    reports_cost = False

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        start_server: bool = True,
        *,
        compiler: CompilerSettings | None = None,
    ) -> None:
        from contexer.agents.opencode_model import choose_opencode_model
        from contexer.config.settings import load_config

        config = load_config()
        # The model that was named, else Contexer's own (``compiler``: the project's [compiler]). With
        # neither this raises NoCodingModel: OpenCode's own free models answer nothing to a program,
        # so there is no default to fall back to, and the command says what to set instead.
        chosen = choose_opencode_model(model, config, compiler)
        self.provider, self.model_id = chosen.provider, chosen.model_id
        # Where the model came from; the run's header and `contexer doctor` say it (run_resources.model_origin).
        self.model_source = chosen.source
        # Never None here: OpenCode is always sent a model.
        self.model = chosen.name
        self.base_url = (base_url or config.opencode_server_url).rstrip("/")
        # Nobody named a server, so the run has its own, on a port of its own (REL-12). The default
        # port was shared: a second run borrowed the first run's server, which had been started in
        # another project, and lost it when the first run ended.
        self._own_server = start_server and base_url is None and not os.environ.get("OPENCODE_SERVER_URL", "").strip()
        self.start_server = start_server
        self._server: ProcessTree | None = None
        self._adapter: OpenCodeAdapter | None = None

    def describe(self) -> str:
        return f"opencode ({self.provider}/{self.model_id})"

    async def run_turn(
        self,
        workdir: Path,
        prompt: str,
        *,
        session_id: str | None = None,
        timeout: float = 900.0,
        budget_usd: float | None = None,
        on_progress: ProgressFn | None = None,
    ) -> AgentTurn:
        started = time.monotonic()
        tools = _ToolWatch(Path(workdir))
        try:
            adapter = self._ensure_server(Path(workdir))
            if session_id is None:
                session = await adapter.create_session(title="Contexer run", directory=str(Path(workdir).resolve()))
                session_id = session.id
            else:
                await tools.poll(adapter, session_id, None, count=False)  # earlier turns' calls are not this turn's
            if on_progress:
                on_progress(f"OpenCode session {session_id} working")
            # The message endpoint answers only when the turn ends; report tool calls as they happen.
            watcher = asyncio.create_task(tools.follow(adapter, session_id, on_progress))
            try:
                result = await adapter.send_prompt(session_id=session_id, prompt=prompt, wait=True, timeout=timeout)
            finally:
                watcher.cancel()
            await tools.poll(adapter, session_id, on_progress)  # the calls made since the last poll
        except asyncio.CancelledError:
            # Ctrl+C: the server would carry on with the turn, editing files after Contexer stopped.
            if session_id is not None and self._adapter is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self._adapter.abort(session_id)), 5)
                except Exception:
                    pass
            raise
        except Exception as exc:
            return AgentTurn(
                status="failed",
                session_id=session_id,
                error=f"OpenCode unavailable: {exc}",
                duration_seconds=time.monotonic() - started,
                tool_calls=tools.count,
            )
        status = {
            ExecutionStatus.COMPLETED: "completed",
            ExecutionStatus.ABORTED: "cancelled",
        }.get(result.status, "failed")
        timed_out = bool(result.error and "timed out" in result.error)
        if timed_out:
            # The server keeps working after we stop waiting; left alone it would edit files while
            # Contexer checks them, or during the next repair turn.
            try:
                await adapter.abort(session_id)
            except Exception:
                pass
        return AgentTurn(
            status="timeout" if timed_out else status,  # type: ignore[arg-type]
            session_id=session_id,
            summary=result.response_text[:4000],
            error=result.error,
            duration_seconds=time.monotonic() - started,
            tool_calls=tools.count,
            files_touched=[d.file for d in result.diff],
        )

    def close(self) -> None:
        if self._server is not None:
            self._server.kill()
            self._server = None

    def _ensure_server(self, workdir: Path) -> OpenCodeAdapter:
        if self._adapter is not None and (self._server is None or self._server.poll() is None):
            return self._adapter
        if self._own_server:
            self.base_url = f"http://127.0.0.1:{_free_port()}"
        if self._own_server or not _healthy(self.base_url):
            if not self.start_server:
                raise RuntimeError(f"no OpenCode server at {self.base_url}")
            exe = shutil.which("opencode")
            if exe is None:
                raise RuntimeError("the opencode CLI is not installed")
            port = self.base_url.rsplit(":", 1)[-1]
            self._server = spawn_tree([exe, "serve", "--port", port], workdir, opencode_env(self.model))
            deadline = time.monotonic() + 60
            while not _healthy(self.base_url):
                if self._server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("opencode serve did not become healthy")
                time.sleep(0.5)
        self._adapter = OpenCodeAdapter(base_url=self.base_url, model_provider=self.provider, model_id=self.model_id)
        return self._adapter


# Edits OpenCode is told to refuse: the approved contract, the intent and the run evidence live there.
# The rule is the first layer. A shell command can still write there, and the tamper guard catches that.
PROTECTED_EDIT_PATTERNS = (".contexer/**", "**/.contexer/**")

# The project's secret files, refused to OpenCode's `read` tool and to its shell. Seen in a field test: the coding
# agent ran `cat .env`, then signed in to the app with the test account it found there.
# OpenCode's `permission` config (https://opencode.ai/docs/permissions; the page as of 1.4.3, the version this was
# written against: https://github.com/anomalyco/opencode/blob/v1.4.3/packages/web/src/content/docs/permissions.mdx):
# `read` matches the file's path, `bash` matches each parsed command, `*` is any run of characters, and the last
# rule that matches wins. OpenCode itself denies `*.env` and `*.env.*` to `read`; it has no rule for .dev.vars,
# and none for the shell.
SECRET_READ_PATTERNS = tuple(f"*{name}" for name in SECRET_FILES)
# The file as an argument of a command: `cat .env`, `grep KEY apps/web/.env -n`. The space before the name is what
# keeps `grep -rn process.env src` allowed. A deny-list of command text is a first layer and no more: a script
# that opens the file, a quoted name or a pattern (`cat .e*`) is not matched.
SECRET_SHELL_PATTERNS = tuple(
    pattern for name in SECRET_FILES for pattern in (f"* {name}", f"* {name} *", f"* */{name}", f"* */{name} *")
)


def _with_denials(current: object, denied: tuple[str, ...], default: str | None = None) -> dict[str, str]:
    """A permission's rules with ``denied`` refused. The denials go last, because the last rule that matches wins.

    ``current`` is what the person's own configuration holds for it: one word for everything, rules by pattern,
    or nothing. ``default`` is the rule for everything else when they gave none; with None there is no such
    rule, and theirs (or OpenCode's own) stands.
    """
    rules: dict[str, str] = {}
    if isinstance(current, str):
        rules["*"] = current
    elif isinstance(current, dict):
        rules = {str(k): str(v) for k, v in current.items()}
    if default is not None and "*" not in rules:
        rules = {"*": default, **rules}
    for pattern in denied:
        rules.pop(pattern, None)
        rules[pattern] = "deny"
    return rules


def opencode_env(model: str | None = None) -> dict[str, str]:
    """The environment for `opencode serve`: the agent environment, plus rules that deny edits under .contexer/
    and reading the project's secret files. ``model`` is the ``provider/model`` the turns will ask for: an
    Azure deployment is described to OpenCode here (:func:`_azure_provider`)."""
    env = agent_env()
    raw = env.get("OPENCODE_CONFIG_CONTENT", "").strip()
    try:
        config = json.loads(raw) if raw else {}
    except ValueError:
        return env  # not ours to repair; OpenCode reports it
    if not isinstance(config, dict):
        return env
    permission = config.get("permission")
    permission = dict(permission) if isinstance(permission, dict) else {}
    permission["edit"] = _with_denials(permission.get("edit"), PROTECTED_EDIT_PATTERNS, default="allow")
    permission["read"] = _with_denials(permission.get("read"), SECRET_READ_PATTERNS)
    permission["bash"] = _with_denials(permission.get("bash"), SECRET_SHELL_PATTERNS)
    config["permission"] = permission
    # No language servers, unless the person asked for them. Seen in a live run: after its first edit
    # OpenCode waited 45 seconds for a TypeScript server, then began downloading and building an ESLint
    # server and never came back, so a one-line change took the whole turn. The work is proven in a
    # browser; the editor's diagnostics are not needed for that.
    config.setdefault("lsp", False)
    azure = _azure_provider(model, env)
    providers = config.get("provider")
    providers = dict(providers) if isinstance(providers, dict) else {}
    if azure and "azure" not in providers:  # a person who configured it themselves keeps what they wrote
        config["provider"] = {**providers, "azure": azure}
    env.setdefault("OPENCODE_DISABLE_LSP_DOWNLOAD", "true")
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
    return env


def _azure_provider(model: str | None, env: dict[str, str]) -> dict[str, Any] | None:
    """OpenCode's `azure` provider for the deployment in ``model`` (``azure/<deployment>``), or None.

    OpenCode knows the provider and not the resource: it needs the address and, for a deployment whose
    name is not a model it lists, the name. The address is the one Contexer itself calls, without `/v1`
    (tried on OpenCode 1.4.3). The key is named, not copied: OpenCode reads `AZURE_OPENAI_API_KEY` from
    its own environment.
    """
    from contexer.llm.catalog import normalize_endpoint

    provider, _, deployment = (model or "").partition("/")
    if provider != "azure" or not deployment or not env.get("AZURE_OPENAI_API_KEY", "").strip():
        return None
    saved = env.get("CONTEXER_LLM_BASE_URL", "") if env.get("CONTEXER_LLM_PROVIDER", "").lower() == "azure" else ""
    endpoint = normalize_endpoint(saved.strip() or env.get("AZURE_OPENAI_ENDPOINT", "").strip())
    if not endpoint.lower().endswith("/openai/v1"):
        return None
    return {
        "options": {"baseURL": endpoint[: -len("/v1")], "apiKey": "{env:AZURE_OPENAI_API_KEY}"},
        "models": {deployment: {}},
    }


_TARGET_KEYS = ("filePath", "path", "command", "pattern", "url")


class _ToolWatch:
    """Turns the session's tool parts into progress lines ("edit app.js", "bash npm test")."""

    def __init__(self, workdir: Path, interval: float = 2.0) -> None:
        self.workdir = workdir.resolve()
        self.interval = interval
        self.count = 0
        self._seen: set[str] = set()

    async def follow(self, adapter: OpenCodeAdapter, session_id: str, on_progress: ProgressFn | None) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.poll(adapter, session_id, on_progress)
            except Exception:  # progress is best effort; the turn's own result is what counts
                continue

    async def poll(
        self, adapter: OpenCodeAdapter, session_id: str, on_progress: ProgressFn | None, count: bool = True
    ) -> None:
        for message in await adapter.get_messages(session_id):
            for part in message.parts:
                status = (part.state or {}).get("status")
                key = part.id or part.callID
                if part.type != "tool" or status not in ("running", "completed", "error") or not key:
                    continue
                if key in self._seen:
                    continue
                self._seen.add(key)
                if not count:
                    continue
                self.count += 1
                if on_progress:
                    on_progress(self._describe(part.tool or "tool", (part.state or {}).get("input") or {}))

    def _describe(self, tool: str, params: dict) -> str:
        target = next((str(params[k]) for k in _TARGET_KEYS if params.get(k)), "")
        try:
            target = Path(target).resolve().relative_to(self.workdir).as_posix() if target else target
        except (ValueError, OSError):
            pass
        return f"{tool} {target[:100]}".strip()


def _free_port() -> int:
    """A port nothing listens on now. Another program can take it before the server does; the start then fails and says so."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _healthy(base_url: str) -> bool:
    try:
        return httpx.get(f"{base_url}/global/health", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False
