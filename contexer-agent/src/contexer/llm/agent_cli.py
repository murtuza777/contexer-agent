"""Contexer's own model calls through the Claude Code CLI and the login it already has (MOD-9).

Someone who codes with Claude Code has a model and no API key. With the ``claude-code`` provider every
call Contexer makes (drafting checks, each step of its agents) is one ``claude -p``:

* its tools are off (``--tools ""``), so the model reads and changes nothing on the machine;
* no session is saved, no MCP server and no project or user setting is loaded, and it starts in an
  empty folder, so no ``CLAUDE.md`` reaches it;
* the message goes in on stdin, and the one JSON line Claude Code prints is read back.

Contexer runs the user's own ``claude`` binary and never reads a credential, as the coding-agent
adapter does (``agents/claude_code.py``).

The CLI has no tools API to call, so an agent's tools are described in the message and the model
answers with one JSON object naming its calls (``{"calls": [...]}``). :class:`ClaudeCodeChatModel`
turns that into ordinary tool calls, and ``crew/base.py`` runs it like any other model.

What it costs: a process per call (a few seconds each), and no price Contexer can hold a run to: a
login reports a list price, not what the plan is charged.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from contexer.llm.base import (
    LLMAuthenticationError,
    LLMError,
    LLMNetworkError,
    LLMProvider,
    LLMRateLimitError,
    LLMResponse,
)
from contexer.llm.structured import parse_json_object

PROVIDER_ID = "claude-code"
EXECUTABLE = "claude"
# The model Claude Code is set to: no ``--model`` is passed, so the user's own choice stands.
DEFAULT_MODEL = "default"
# Claude Code's own names for its newest models; a full model id works too.
MODELS = (DEFAULT_MODEL, "sonnet", "opus", "haiku")
DEFAULT_TIMEOUT = 300.0
INSTALL_HINT = "Claude Code is not installed (no `claude` on PATH): npm i -g @anthropic-ai/claude-code, then `claude` once to sign in."

# One plain line: it travels on a command line, through the npm shim's cmd.exe on Windows.
_SYSTEM = "You are a language model called by a program. Follow the instructions in the message exactly and add nothing else."
_HOW_TO_CALL = (
    "# How to reply\n"
    "You cannot act yourself. You act by calling the tools above: the program runs each call and shows you its result.\n"
    "Reply with one JSON object and nothing else (no prose, no code fence):\n"
    '{"calls": [{"tool": "<tool name>", "arguments": {<arguments that fit that tool\'s parameters>}}]}\n'
    "Put more than one call in the list only when they do not depend on each other."
)


@dataclass
class CLIReply:
    """What one ``claude -p`` call answered. ``input_tokens`` is everything it read, cached or not."""

    text: str
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    stop_reason: str = ""


Runner = Callable[[str, "str | None", float], CLIReply]

# The processes of the call being awaited, so a cancelled call (Ctrl+C, an agent's timeout) stops its own.
_LIVE: contextvars.ContextVar[list[Any] | None] = contextvars.ContextVar("contexer_claude_calls", default=None)


async def _in_thread(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """``function`` in a worker thread; cancelling the wait kills the ``claude`` it started."""
    started: list[Any] = []
    token = _LIVE.set(started)  # `to_thread` copies the context, so the thread appends to this list
    try:
        return await asyncio.to_thread(function, *args, **kwargs)
    except asyncio.CancelledError:
        for tree in started:
            tree.kill(grace=0)
        raise
    finally:
        _LIVE.reset(token)


def installed() -> str | None:
    """The path of the ``claude`` CLI, or None."""
    return shutil.which(EXECUTABLE)


def cli_model(model: str | None) -> str | None:
    """What to pass as ``--model``: None for the model Claude Code is set to."""
    return None if not model or model == DEFAULT_MODEL else model


def run_claude(prompt: str, model: str | None, timeout: float = DEFAULT_TIMEOUT) -> CLIReply:
    """One model call: ``prompt`` to a ``claude -p`` with its tools off, and its answer. Blocking."""
    executable = installed()
    if not executable:
        raise LLMError(INSTALL_HINT)
    argv = [
        executable, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence", "--strict-mcp-config",
        "--disable-slash-commands", "--setting-sources", "", "--system-prompt", _SYSTEM,
    ]  # fmt: skip
    if model:
        argv += ["--model", model]
    with tempfile.TemporaryDirectory(prefix="contexer-claude-", ignore_cleanup_errors=True) as empty:
        try:
            returncode, output = _communicate(argv, prompt, Path(empty), timeout)
        except subprocess.TimeoutExpired as exc:
            raise LLMNetworkError(f"claude did not answer within {timeout:.0f}s") from exc
        except OSError as exc:
            raise LLMError(f"could not start claude: {exc}") from exc
    result = _result_line(output)
    if result is None:
        raise _failure(output.strip()[-400:] or f"exit code {returncode}")
    if result.get("is_error") or str(result.get("subtype") or "success") != "success":
        raise _failure(str(result.get("result") or result.get("subtype") or "error"))
    usage = result.get("usage") or {}
    cached, written = _int(usage.get("cache_read_input_tokens")), _int(usage.get("cache_creation_input_tokens"))
    return CLIReply(
        text=str(result.get("result") or ""),
        model=next(iter(result.get("modelUsage") or {}), ""),
        input_tokens=_int(usage.get("input_tokens")) + cached + written,
        output_tokens=_int(usage.get("output_tokens")),
        cached_tokens=cached,
        cache_write_tokens=written,
        stop_reason=str(result.get("stop_reason") or ""),
    )


def _communicate(argv: list[str], prompt: str, cwd: Path, timeout: float) -> tuple[int, str]:
    """Run ``argv`` with ``prompt`` on stdin; the exit code and everything it printed. Its tree is killed on a timeout."""
    from contexer.agents.claude_code import agent_env
    from contexer.procutil import spawn_tree

    tree = spawn_tree(argv, cwd, agent_env(), stdin=subprocess.PIPE)
    started = _LIVE.get()
    if started is not None:
        started.append(tree)
    try:
        output, _ = tree.proc.communicate(prompt.encode("utf-8"), timeout=timeout)
    finally:
        tree.kill(grace=2)
    return tree.poll() or 0, output.decode("utf-8", errors="replace")


def _result_line(output: str) -> dict[str, Any] | None:
    """The JSON object Claude Code prints last; warnings may come before it."""
    for line in reversed(output.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and ("result" in data or data.get("type") == "result"):
            return data
    return None


def _failure(detail: str) -> LLMError:
    low = detail.lower()
    if any(sign in low for sign in ("not logged in", "/login", "invalid api key", "authentication", "oauth")):
        return LLMAuthenticationError(f"claude is not signed in: run `claude` once and sign in. ({detail[:200]})")
    if any(sign in low for sign in ("rate limit", "usage limit", "overloaded", "429", "529")):
        return LLMRateLimitError(f"claude hit a limit of your plan: {detail[:300]}")
    return LLMError(f"claude failed: {detail[:400]}")


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# -- the text call (drafting checks) -------------------------------------------------------------------


class ClaudeCodeProvider(LLMProvider):
    """``LLMProvider`` over the CLI: text in, text out."""

    def __init__(self, model: str | None = None, timeout: float = DEFAULT_TIMEOUT, runner: Runner | None = None) -> None:
        self._model = model or DEFAULT_MODEL
        self._timeout = timeout
        self._runner = runner
        # The model that answered. `default`, `sonnet` and the like are Claude Code's names for whichever
        # model they stand for today; once one has answered, that model is the one this provider is on.
        self._answered = ""

    @property
    def name(self) -> str:
        return PROVIDER_ID

    @property
    def model(self) -> str:
        return self._answered or self._model

    async def generate(self, prompt: str | list[Any], system_instruction: str | None = None, **kwargs: Any) -> LLMResponse:
        text = prompt if isinstance(prompt, str) else "\n".join(str(part) for part in prompt)
        if system_instruction:
            text = f"# Instructions\n{system_instruction}\n\n# Task\n{text}"
        runner = self._runner or run_claude  # looked up at the call, so a test can replace the process
        reply = await _in_thread(runner, text, cli_model(self._model), self._timeout)
        self._answered = reply.model or self._answered
        return LLMResponse(
            text=reply.text,
            model=reply.model or self._model,
            usage={
                "prompt_tokens": reply.input_tokens,
                "completion_tokens": reply.output_tokens,
                "total_tokens": reply.input_tokens + reply.output_tokens,
            },
        )

    def validate_configuration(self) -> tuple[bool, str | None]:
        return (True, None) if installed() else (False, INSTALL_HINT)


# -- the tool-calling loop (Contexer's agents) ---------------------------------------------------------


class ClaudeCodeChatModel(BaseChatModel):
    """A chat model over the CLI whose tool calls are JSON in the reply (see the module's text)."""

    model_name: str = DEFAULT_MODEL
    timeout: float = DEFAULT_TIMEOUT
    runner: Any = Field(default=None, exclude=True)

    @property
    def _llm_type(self) -> str:
        return PROVIDER_ID  # `crew/base.py: _provider` names the provider by this

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools])

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        tools: list[dict[str, Any]] = list(kwargs.get("tools") or [])
        runner = self.runner or run_claude
        reply = runner(render(messages, tools), cli_model(self.model_name), self.timeout)
        return ChatResult(generations=[ChatGeneration(message=_message(reply, tools, self.model_name))])

    async def _agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        return await _in_thread(self._generate, messages, stop, None, **kwargs)


def render(messages: Sequence[BaseMessage], tools: Sequence[dict[str, Any]]) -> str:
    """The conversation as one message for the CLI: the instructions, each turn in order, then the tools and how to call them."""
    named = {call["id"]: call["name"] for message in messages if isinstance(message, AIMessage) for call in message.tool_calls}
    instructions = [_text(message) for message in messages if isinstance(message, SystemMessage)]
    parts = ["# Instructions\n" + "\n\n".join(instructions)] if instructions else []
    for message in messages:
        if isinstance(message, SystemMessage):
            continue
        if isinstance(message, ToolMessage):
            name = named.get(message.tool_call_id) or message.name or "the tool"
            parts.append(f"## Result of {name}\n{_text(message)}")
        elif isinstance(message, AIMessage):
            said = _text(message)
            if message.tool_calls:
                calls = [{"tool": call["name"], "arguments": call["args"]} for call in message.tool_calls]
                said = (said + "\n" if said else "") + json.dumps({"calls": calls}, ensure_ascii=False)
            parts.append(f"## You replied\n{said}")
        else:
            parts.append(f"## {'User' if isinstance(message, HumanMessage) else message.type}\n{_text(message)}")
    if tools:
        described = [
            {"name": tool["function"]["name"], "description": tool["function"].get("description", ""), "parameters": tool["function"].get("parameters", {})}
            for tool in tools
        ]
        parts.append("# Tools\n" + json.dumps(described, ensure_ascii=False, indent=1))
        parts.append(_HOW_TO_CALL)
    return "\n\n".join(parts)


def _text(message: BaseMessage) -> str:
    """A message's text. The CLI takes text only, so a picture is named and left out."""
    content = message.content
    if isinstance(content, str):
        return content
    pieces: list[str] = []
    for part in content:
        if isinstance(part, str):
            pieces.append(part)
        elif part.get("type") == "text":
            pieces.append(str(part.get("text") or ""))
        else:
            pieces.append(f"[{part.get('type') or 'attachment'} left out: this model is given text only]")
    return "\n".join(pieces)


def _message(reply: CLIReply, tools: Sequence[dict[str, Any]], asked: str) -> AIMessage:
    calls = _tool_calls(reply.text) if tools else []
    return AIMessage(
        content="" if calls else reply.text,
        tool_calls=calls,
        usage_metadata={
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "total_tokens": reply.input_tokens + reply.output_tokens,
            "input_token_details": {"cache_read": reply.cached_tokens, "cache_creation": reply.cache_write_tokens},
        },
        response_metadata={"model_name": reply.model or asked, "stop_reason": reply.stop_reason},
    )


def _tool_calls(text: str) -> list[dict[str, Any]]:
    """The calls a reply names, or none when it is not the JSON object asked for (the loop then says so to the model)."""
    try:
        data = parse_json_object(text, expect_key="calls")
    except ValueError:
        return []
    listed = data.get("calls")
    if listed is None and "tool" in data:
        listed = [data]  # one call written without the list around it
    calls: list[dict[str, Any]] = []
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            return []
        arguments = item.get("arguments")
        calls.append({"name": item["tool"], "args": arguments if isinstance(arguments, dict) else {}, "id": f"call_{uuid.uuid4().hex[:12]}", "type": "tool_call"})
    return calls
