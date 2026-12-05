"""Drive Claude Code headlessly (``claude -p --output-format stream-json``).

* The prompt goes in on stdin (no command-line length or quoting limits).
* The NDJSON stream is parsed as it arrives: tool calls become progress lines,
  and the final ``result`` line supplies status, cost and the session id used
  to resume the same conversation for a repair turn.
* Permissions: edits are auto-accepted, a short list of shell commands is
  allowed, and edits under ``.contexer/`` (where the approved contract lives)
  are denied. That deny rule is the first of three tamper layers; Contexer's
  own file hashing and snapshot diff are the ones it relies on.
* Contexer runs the user's own, unmodified ``claude`` binary with whatever
  login it already has. It never reads or handles credentials.
* A turn is not ended early for silence (``silence_timeout``). The stream has
  whole messages, not the model's words as they come: a model that is writing
  a long file sends nothing for minutes, the same as one that is gone. The
  run shows the silence, and ``timeout`` ends the turn.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from contexer.agents.base import AgentTurn, CodingAgentAdapter, Progress, ProgressFn, tell
from contexer.procutil import AGENT_SESSION_PREFIXES, AGENT_SESSION_VARS, REPOSITORY_TOKENS, ProcessTree, spawn_tree

DEFAULT_ALLOWED_TOOLS = (
    "Read",
    "Edit",
    "MultiEdit",
    "Write",
    "Glob",
    "Grep",
    "LS",
    "TodoWrite",
    "Bash(npm install:*)",
    "Bash(npm i:*)",
    "Bash(pnpm add:*)",
    "Bash(pnpm install:*)",
    "Bash(yarn add:*)",
    "Bash(npx tsc:*)",
    "Bash(npm run build:*)",
    "Bash(npm run lint:*)",
    "Bash(ls:*)",
    "Bash(git status:*)",
    "Bash(git diff:*)",
)
DENIED_TOOLS = (
    "Edit(.contexer/**)",
    "MultiEdit(.contexer/**)",
    "Write(.contexer/**)",
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git reset:*)",
    "Bash(git checkout:*)",
    "Bash(rm -rf:*)",
)

# Variables a hosting Claude Code session sets for its own plumbing. A coding
# agent Contexer starts is a separate session and must not inherit them.
_PARENT_SESSION_PREFIXES = AGENT_SESSION_PREFIXES
_PARENT_SESSION_VARS = AGENT_SESSION_VARS
# Contexer pushes and opens the pull request itself. The agent edits files and needs no way into the
# repository: text from an issue reaches its prompt, and in Actions these tokens can push and comment.
_REPOSITORY_TOKENS = REPOSITORY_TOKENS

_EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}


class ClaudeCodeAgent(CodingAgentAdapter):
    name = "claude-code"
    sets_model = True  # --model

    def __init__(
        self,
        executable: str = "claude",
        model: str | None = None,
        allowed_tools: tuple[str, ...] = DEFAULT_ALLOWED_TOOLS,
        denied_tools: tuple[str, ...] = DENIED_TOOLS,
        extra_args: list[str] | None = None,
    ) -> None:
        self.executable = shutil.which(executable) or executable
        self.model = model
        self.allowed_tools = allowed_tools
        self.denied_tools = denied_tools
        self.extra_args = extra_args or []

    def describe(self) -> str:
        return f"claude-code{f' ({self.model})' if self.model else ''}"

    def argv(self, session_id: str | None, budget_usd: float | None) -> list[str]:
        args = [
            self.executable,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "acceptEdits",
            "--allowedTools",
            ",".join(self.allowed_tools),
            "--disallowedTools",
            ",".join(self.denied_tools),
        ]
        if self.model:
            args += ["--model", self.model]
        if session_id:
            args += ["--resume", session_id]
        if budget_usd is not None:
            args += ["--max-budget-usd", f"{budget_usd:.2f}"]
        return args + self.extra_args

    async def run_turn(
        self,
        workdir: Path,
        prompt: str,
        *,
        session_id: str | None = None,
        timeout: float = 900.0,
        budget_usd: float | None = None,
        on_progress: ProgressFn | None = None,
        silence_timeout: float = 0.0,
    ) -> AgentTurn:
        # silence_timeout is accepted for the interface and not acted on (see the module's text): only
        # `timeout` ends a turn here.
        try:
            return await asyncio.to_thread(
                self._run_blocking, Path(workdir), prompt, session_id, timeout, budget_usd, on_progress
            )
        except asyncio.CancelledError:
            self.stop()  # Ctrl+C: otherwise the worker thread waits for the agent to finish its turn
            raise

    # -- blocking implementation (runs in a worker thread) ------------------------

    def _run_blocking(
        self,
        workdir: Path,
        prompt: str,
        session_id: str | None,
        timeout: float,
        budget_usd: float | None,
        on_progress: ProgressFn | None,
    ) -> AgentTurn:
        started = time.monotonic()
        try:
            tree = spawn_tree(self.argv(session_id, budget_usd), workdir, agent_env(), stdin=subprocess.PIPE)
        except OSError as exc:
            return AgentTurn(status="failed", session_id=session_id, error=f"could not start claude: {exc}")

        state = _StreamState(session_id=session_id)
        reader = threading.Thread(target=_consume, args=(tree, state, on_progress), daemon=True)
        reader.start()
        try:
            assert tree.proc.stdin is not None
            tree.proc.stdin.write(prompt.encode("utf-8"))
            tree.proc.stdin.close()
        except OSError:
            pass

        self._track(tree)
        try:
            reader.join(timeout)
            timed_out = reader.is_alive()
            if timed_out:
                tree.kill()
                reader.join(5)
            else:
                tree.kill(grace=5)  # reap anything the agent left running
        finally:
            self._untrack(tree)
        return state.to_turn(timed_out=timed_out, duration=time.monotonic() - started, returncode=tree.poll())


class _StreamState:
    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id
        self.result: dict[str, Any] | None = None
        self.tool_calls = 0
        self.files: list[str] = []
        self.last_text = ""
        self.noise: list[str] = []
        # Tool calls whose result has not come back, by id.
        self.running: set[str] = set()
        # Tokens by the model's message. A message can arrive as one event per block, each with the same usage.
        self._usage: dict[str, int] = {}

    @property
    def tokens(self) -> int | None:
        """The turn's tokens so far, as the stream has said them; None before it said any."""
        return sum(self._usage.values()) if self._usage else None

    def count_tokens(self, message: dict[str, Any]) -> bool:
        """Count ``message``'s usage once; whether the total changed."""
        used = _tokens(message.get("usage"))
        key = str(message.get("id") or f"#{len(self._usage)}")
        if used is None or self._usage.get(key) == used:
            return False
        self._usage[key] = used
        return True

    def to_turn(self, *, timed_out: bool, duration: float, returncode: int | None) -> AgentTurn:
        r = self.result or {}
        denials = [_denial_text(d) for d in r.get("permission_denials") or []]
        base: dict[str, Any] = dict(
            session_id=r.get("session_id") or self.session_id,
            summary=str(r.get("result") or self.last_text)[:4000],
            cost_usd=_float(r.get("total_cost_usd")),
            duration_seconds=duration,
            num_turns=r.get("num_turns"),
            tool_calls=self.tool_calls,
            # The result counts the whole turn; without one, what the messages said on their way.
            tokens=_tokens(r.get("usage")) or self.tokens,
            files_touched=sorted(dict.fromkeys(self.files)),
            permission_denials=denials,
        )
        if timed_out:
            return AgentTurn(status="timeout", error="the agent turn timed out", **base)
        if not r:
            detail = "; ".join(self.noise[-5:]) or f"exit code {returncode}"
            return AgentTurn(status="failed", error=f"no result from claude ({detail})", **base)
        subtype = str(r.get("subtype") or "")
        if "budget" in subtype:
            return AgentTurn(status="budget_exceeded", error=subtype, **base)
        if r.get("is_error") or subtype.startswith("error"):
            reason = r.get("terminal_reason") or subtype or "error"
            return AgentTurn(status="failed", error=f"{reason}: {str(r.get('result') or '')[:300]}", **base)
        return AgentTurn(status="completed", **base)


def _consume(tree: ProcessTree, state: _StreamState, on_progress: ProgressFn | None) -> None:
    stdout = tree.proc.stdout
    assert stdout is not None
    for raw in iter(stdout.readline, b""):
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            state.noise.append(line[:200])
            continue
        _handle_event(event, state, on_progress)


def _handle_event(event: dict[str, Any], state: _StreamState, on_progress: ProgressFn | None) -> None:
    """One line of the stream: kept in ``state``, and passed on as progress.

    The stream has whole messages, not the model's words as they come, so between a tool's result and
    the next message nothing arrives however hard the model works. A tool call is known to be running
    from its ``tool_use`` to its ``tool_result``.
    """
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        state.session_id = event.get("session_id") or state.session_id
    elif kind == "assistant":
        message = event.get("message") or {}
        for block in message.get("content") or []:
            if block.get("type") == "tool_use":
                state.tool_calls += 1
                name = str(block.get("name") or "tool")
                params = block.get("input") or {}
                target = params.get("file_path") or params.get("path") or params.get("command") or params.get("pattern")
                if name in _EDIT_TOOLS and params.get("file_path"):
                    state.files.append(str(params["file_path"]))
                call_id = str(block.get("id") or "")
                if call_id:
                    state.running.add(call_id)
                line = f"{name} {str(target)[:400]}" if target else name
                edited = len(set(state.files)) or None
                tell(on_progress, Progress("tool", line, tool=name, target=str(target or "")[:400], running=bool(call_id), files=edited))
            elif block.get("type") == "text" and block.get("text"):
                state.last_text = str(block["text"])
                tell(on_progress, Progress("message", state.last_text))
        if state.count_tokens(message):
            tell(on_progress, Progress("usage", tokens=state.tokens))
    elif kind == "user":
        content = (event.get("message") or {}).get("content")
        blocks = content if isinstance(content, list) else []  # a line of text is a string, not blocks
        back = {str(b.get("tool_use_id")) for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"}
        if state.running & back:
            state.running -= back
            if not state.running:
                tell(on_progress, Progress("idle"))
    elif kind == "result":
        state.result = event
        state.session_id = event.get("session_id") or state.session_id


def _tokens(usage: Any) -> int | None:
    """Every token of a ``usage`` object, in and out, read from a cache and written to one; None when it has none."""
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(k) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")]
    known = [int(c) for c in counts if isinstance(c, (int, float))]
    return sum(known) if known else None


def agent_env() -> dict[str, str]:
    """The environment for a spawned agent: the user's, minus a parent agent session's plumbing and repository tokens."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _PARENT_SESSION_VARS
        and k not in _REPOSITORY_TOKENS
        and not k.startswith(_PARENT_SESSION_PREFIXES)
    }
    env.setdefault("CI", "1")
    return env


def _denial_text(denial: Any) -> str:
    if isinstance(denial, dict):
        tool = denial.get("tool_name") or denial.get("tool") or "tool"
        params = denial.get("tool_input") or {}
        target = params.get("file_path") or params.get("command") or ""
        return f"{tool} {target}".strip()
    return str(denial)


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
