"""Drive OpenCode through its HTTP server.

If no server answers at the configured URL, the adapter starts
``opencode serve`` itself (in its own process tree) and stops it on
``close()``. Models are named ``provider/model``; the default comes from
``OPENCODE_MODEL_PROVIDER`` / ``OPENCODE_MODEL_ID``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import time
from pathlib import Path
from typing import Any

import httpx

from contexer.agents.base import AgentTurn, CodingAgentAdapter, Progress, ProgressFn, tell
from contexer.agents.claude_code import agent_env
from contexer.checkpoint.shadow import SECRET_FILES
from contexer.opencode.adapter import OpenCodeAdapter
from contexer.opencode.models import ExecutionStatus
from contexer.procutil import ProcessTree, spawn_tree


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
    ) -> None:
        from contexer.config.settings import DEFAULT_OPENROUTER_CODING_MODEL, load_config

        config = load_config()
        provider, model_id = config.opencode_model_provider, config.opencode_model_id
        configured = any(os.environ.get(k) for k in ("OPENCODE_MODEL_PROVIDER", "OPENCODE_MODEL_ID"))
        if not model and not configured and os.environ.get("OPENROUTER_API_KEY"):
            # OpenCode's own free models refuse headless use; an OpenRouter key works.
            provider, model_id = "openrouter", DEFAULT_OPENROUTER_CODING_MODEL
        if model and "/" in model:
            provider, model_id = model.split("/", 1)
        elif model:
            model_id = model
        self.provider, self.model_id = provider, model_id
        # Never None here: OpenCode is always sent a model, the one given or the configured one.
        self.model = f"{provider}/{model_id}"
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
            tell(on_progress, Progress("note", f"OpenCode session {session_id} working"))
            # The message endpoint answers only when the turn ends; report what the session gains as it happens.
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
                tokens=tools.tokens,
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
            tokens=tools.tokens,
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


# OpenCode's tools that write a file.
_EDIT_TOOLS = {"edit", "write", "multiedit", "patch", "apply_patch"}


class _ToolWatch:
    """Reads the session while a turn runs and passes on what it gained: the tool calls ("edit app.js",
    "bash npm test"), what the agent said, what the model has begun, and the tokens so far.

    The server stores a part when it begins and again when it ends (opencode 1.4.3, session/processor.ts):
    a thought and a message first with no text and no end time, a tool call as ``pending`` while the model
    writes its input, then ``running``, then ``completed`` or ``error``. The words in between are not
    stored, so a part that has begun and not ended is all that says the model is at work.
    """

    def __init__(self, workdir: Path, interval: float = 2.0) -> None:
        self.workdir = workdir.resolve()
        self.interval = interval
        self.count = 0
        # Every token of this turn's model calls so far. None: the server has not said any yet.
        self.tokens: int | None = None
        self._seen: set[str] = set()
        # Parts the session held before this turn: an earlier turn's, never this one's.
        self._earlier: set[str] = set()
        self._edited: set[str] = set()
        # What the agent has begun and not finished, as it was last passed on; "" when nothing is.
        self._begun = ""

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
        running = writing_call = writing_message = thinking = False
        tokens = self.tokens
        for message in await adapter.get_messages(session_id):
            for index, part in enumerate(message.parts):
                key = part.id or part.callID or f"{message.info.id}:{index}"
                if not count:
                    self._earlier.add(key)
                    continue
                if key in self._earlier or message.info.role != "assistant":
                    continue  # an earlier turn's, or the prompt itself
                status = (part.state or {}).get("status")
                unfinished = bool(part.time and part.time.get("start") and not part.time.get("end"))
                if part.type == "tool":
                    running = running or status == "running"
                    writing_call = writing_call or status == "pending"
                    if status in ("running", "completed", "error") and key not in self._seen:
                        self._seen.add(key)
                        self.count += 1
                        tell(on_progress, self._call(part.tool or "tool", (part.state or {}).get("input") or {}, status == "running"))
                elif part.type == "reasoning":
                    thinking = thinking or unfinished
                elif part.type == "text":
                    writing_message = writing_message or unfinished
                    if part.text and not unfinished and key not in self._seen:
                        self._seen.add(key)
                        tell(on_progress, Progress("message", part.text))
                elif part.type == "step-finish" and part.tokens and key not in self._seen:
                    self._seen.add(key)
                    self.tokens = (self.tokens or 0) + _step_tokens(part.tokens)
        begun = (
            "tool" if running
            else "Writing a tool call" if writing_call
            else "Writing a message" if writing_message
            else "Thinking" if thinking
            else ""
        )  # fmt: skip
        if begun != self._begun:
            self._begun = begun
            if not begun:
                tell(on_progress, Progress("idle"))
            elif begun != "tool":  # a running call was passed on as the call itself
                tell(on_progress, Progress("busy", begun))
        if self.tokens != tokens:
            tell(on_progress, Progress("usage", tokens=self.tokens))

    def _call(self, tool: str, params: dict, running: bool) -> Progress:
        target = next((str(params[k]) for k in _TARGET_KEYS if params.get(k)), "")
        try:
            target = Path(target).resolve().relative_to(self.workdir).as_posix() if target else target
        except (ValueError, OSError):
            pass
        target = target[:100]
        if tool in _EDIT_TOOLS and target:
            self._edited.add(target)
        files = len(self._edited) or None
        return Progress("tool", f"{tool} {target}".strip(), tool=tool, target=target, running=running, files=files)


def _step_tokens(tokens: dict[str, Any]) -> int:
    """Every token of one model call as a ``step-finish`` part counts them: in, out, reasoning, and the cache's."""
    cache = tokens.get("cache")
    cached = [cache.get("read"), cache.get("write")] if isinstance(cache, dict) else []
    counts = [tokens.get("input"), tokens.get("output"), tokens.get("reasoning"), *cached]
    return sum(int(c) for c in counts if isinstance(c, (int, float)))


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
