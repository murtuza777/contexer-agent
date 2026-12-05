"""Work picked up from GitHub issues: a checklist posted for approval, then a proven pull request.

1. **Draft.** Labelling an issue ``contexer`` (or ``/contexer draft`` in a comment
   by someone with write access) drafts the contract from the issue and posts it as a comment: the checks in
   plain words, how each one fares on the app today, and the exact contract
   as JSON. Someone with write access may edit that JSON in the comment.
2. **Approve.** ``/contexer approve`` from someone with write access approves
   the contract in the comment, in that person's name. The coding agent
   builds it, Contexer proves it, and a pull request that closes the issue
   is opened. One status comment follows the run as it goes.

Nothing in an issue or a comment counts as an approval except that command
from a person with write access, checked through the API.

When the Intent agent drafts the checks, the comment also shows what it
understood and any question it has. ``/contexer answer <text>`` answers one:
the checks are drafted again with every answer given by someone with write
access. An answer changes what is drafted, never what is approved.

The issue's own text is data: wherever it goes into a prompt it is quoted,
with a fixed preamble (``crew/untrusted.py: quoted_goal``).
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from contexer.contract import Contract
from contexer.contract.models import UNCHECKED_HEADING, UNOBSERVABLE_HEADING
from contexer.gate.models import RunResult
from contexer.github.api import GitHubClient, GitHubError, github_token, repo_of

if TYPE_CHECKING:
    from contexer.crew.intent import Question
    from contexer.intent.store import IntentSpec

Command = Literal["draft", "build", "ignore"]

DEFAULT_LABEL = "contexer"
# Matched at the start of a comment only: a comment that quotes a draft further down (a status comment, say)
# is not one.
_DRAFT = re.compile(r"\s*<!-- contexer:draft id=(?P<id>[\w.-]+) sha256=(?P<sha>[0-9a-f]+) -->")
_JSON_BLOCK = re.compile(r"```json\s*\n(?P<json>.*?)\n```", re.DOTALL)
STATUS_MARKER = "<!-- contexer:status -->"
WRITE_ROLES = {"admin", "maintain", "write"}
# What a contract drafted from an issue records as the origin of its goal.
ISSUE_ORIGIN = "GitHub issue #{number}"
_ANSWER = re.compile(r"^\s*/contexer\s+answer\s+(?P<text>.+)", re.IGNORECASE | re.DOTALL)
MAX_ANSWER_CHARS = 1000
# What of an issue's discussion the agents of a run are given: the newest comments, each cut to this length.
MAX_COMMENT_CHARS = 1500
MAX_COMMENTS = 20
_ISSUE_ORIGIN = re.compile(r"GitHub issue #(\d+)")


@dataclass(frozen=True)
class Answer:
    """What someone replied to the Intent agent's questions with ``/contexer answer``."""

    by: str
    text: str


class IssueFlowError(Exception):
    """The issue flow cannot go on; the message is fit to post on the issue."""


def command_for(event_name: str, event: dict[str, Any], label: str = DEFAULT_LABEL) -> tuple[Command, int | None, str]:
    """What a GitHub event asks Contexer to do: (command, issue number, who asked)."""
    issue = event.get("issue") or {}
    number = issue.get("number")
    if not isinstance(number, int) or issue.get("pull_request"):
        return "ignore", None, ""
    if event_name == "issues" and event.get("action") == "labeled":
        if (event.get("label") or {}).get("name") == label:
            return "draft", number, str((event.get("sender") or {}).get("login", ""))
        return "ignore", number, ""
    if event_name == "issue_comment" and event.get("action") == "created":
        comment = event.get("comment") or {}
        words = str(comment.get("body") or "").strip().split()
        login = str((comment.get("user") or {}).get("login", ""))
        if len(words) >= 2 and words[0].lower() == "/contexer":
            verb = words[1].lower()
            if verb == "draft" or (verb == "answer" and len(words) >= 3):
                return "draft", number, login  # an answer drafts the checks again, with the answer applied
            if verb in ("approve", "build"):
                return "build", number, login
    return "ignore", number, ""


_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
# Characters that draw nothing on the page and are still read by a model: format characters (zero-width,
# direction marks and isolates, the soft hyphen, Unicode tags), private use, and code points assigned to nothing.
_UNSEEN_CATEGORIES = frozenset({"Cf", "Co", "Cn"})
# Variation selectors only pick how the character before them is drawn; a run of them can carry hidden bytes.
_VARIATION_SELECTORS = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")


def visible_text(text: str) -> str:
    """``text`` without what GitHub does not show: HTML comments and invisible characters."""
    shown = _VARIATION_SELECTORS.sub("", _HTML_COMMENT.sub("", text))
    cleaned = "".join(ch for ch in shown if unicodedata.category(ch) not in _UNSEEN_CATEGORIES)
    lines = [line.rstrip() for line in cleaned.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def issue_goal(issue: dict[str, Any]) -> str:
    """The goal an issue states: its title and text as a person reading the issue sees them.

    The person who approves the checks reads the rendered issue. Text that does not render there
    would reach the agents without anyone having seen it, so it is removed first.
    """
    title = visible_text(str(issue.get("title") or ""))
    body = visible_text(str(issue.get("body") or ""))
    return f"{title}\n\n{body[:4000]}".strip()


def issue_answers(comments: list[dict[str, Any]]) -> list[Answer]:
    """Every ``/contexer answer`` on the issue, oldest first. Whether its author may answer is the caller's check."""
    answers: list[Answer] = []
    for comment in comments:
        if (comment.get("user") or {}).get("type") == "Bot":
            continue
        match = _ANSWER.match(str(comment.get("body") or ""))
        if match is None:
            continue
        text = " ".join(match.group("text").split())[:MAX_ANSWER_CHARS]
        login = str((comment.get("user") or {}).get("login", ""))
        if text and login:
            answers.append(Answer(by=login, text=text))
    return answers


@dataclass(frozen=True)
class IssueComment:
    by: str
    text: str


@dataclass(frozen=True)
class Discussion:
    """What was said on an issue by people who may decide what is built there."""

    comments: list[IssueComment]
    # Comments by people without write access: counted, never quoted.
    left_out: int = 0


def issue_number(origin: str) -> int | None:
    """The issue a contract's ``origin`` names, when it names one."""
    match = _ISSUE_ORIGIN.fullmatch(origin.strip())
    return int(match.group(1)) if match else None


def issue_discussion(comments: list[dict[str, Any]], may_write: Callable[[str], bool]) -> Discussion:
    """The comments on an issue as a run's agents may read them, oldest first.

    Anyone can comment on a public issue, so only people with write access are quoted
    (``may_write``, asked once per person); the others are counted. A bot's comments, Contexer's own
    (a draft, a status) and ``/contexer`` commands are not discussion. Each comment is what GitHub
    shows of it (``visible_text``), cut to ``MAX_COMMENT_CHARS``; the newest ``MAX_COMMENTS`` are kept.
    """
    allowed: dict[str, bool] = {}
    kept: list[IssueComment] = []
    left_out = 0
    for comment in comments:
        author = comment.get("user") or {}
        login = str(author.get("login") or "")
        body = str(comment.get("body") or "").lstrip()
        if not login or author.get("type") == "Bot" or body.startswith("<!-- contexer:") or body.lower().startswith("/contexer"):
            continue
        text = visible_text(body)[:MAX_COMMENT_CHARS]
        if not text:
            continue
        if login not in allowed:
            allowed[login] = may_write(login)
        if allowed[login]:
            kept.append(IssueComment(by=login, text=text))
        else:
            left_out += 1
    return Discussion(comments=kept[-MAX_COMMENTS:], left_out=left_out)


def read_discussion(project: Path, number: int) -> Discussion | None:
    """The discussion on issue ``number`` of the project's repository; None when GitHub cannot be asked."""
    repo = repo_of(project)
    token = github_token() if repo else None
    if not repo or not token:
        return None
    try:
        with GitHubClient(repo, token) as client:

            def may_write(login: str) -> bool:
                try:
                    return client.permission(login) in WRITE_ROLES
                except GitHubError:
                    return False

            return issue_discussion(client.comments(number), may_write)
    except GitHubError:
        return None


def draft_comment(
    contract: Contract,
    preview: RunResult | None,
    drafted_by: str = "",
    note: str = "",
    *,
    intent: IntentSpec | None = None,
    questions: Sequence[Question] = (),
    answers: Sequence[Answer] = (),
) -> str:
    lines = [
        f"<!-- contexer:draft id={contract.id} sha256={contract.content_hash()} -->",
        "### Contexer: what \"done\" means for this issue",
        "",
    ]
    if intent is not None and (intent.behaviours or intent.assumptions):
        lines += ["### What Contexer understood", ""]
        lines += [f"- {_md(line)}" for line in intent.behaviours]
        if intent.assumptions:
            lines += ["", "Assumed without asking:", "", *[f"- {_md(line)}" for line in intent.assumptions]]
        lines.append("")
    if answers:
        lines += ["Answers applied: " + "; ".join(f"@{a.by}: {_md(a.text)}" for a in answers), ""]
    if questions:
        lines += ["### Questions", "", "The issue can be read in more than one way. The checks below take the first reading.", ""]
        for number, q in enumerate(questions, 1):
            lines += [
                f"{number}. **{_md(q.question)}**",
                f"   - Taken: {_md(q.reading_a)}",
                f"   - Otherwise: {_md(q.reading_b)}",
            ]
        lines += [
            "",
            "To answer, someone with write access replies `/contexer answer <your answer>`; the checks are drafted again.",
            "",
        ]
    lines += [
        "Contexer drafted these checks from the issue. Each one runs in a real browser against the app.",
        "",
        "The goal, exactly as the agents will read it (anything hidden in the issue was removed):",
        "",
        *[f"> {line}" if line.strip() else ">" for line in contract.goal.strip()[:3000].splitlines()],
        "",
        "| | Check | On the app today |",
        "|---|---|---|",
    ]
    today = _preview_marks(preview)
    for criterion in contract.criteria:
        mark = "🔎" if criterion.check else "📝"
        lines.append(f"| {mark} | {_md(criterion.description)} | {today.get(criterion.id, '—')} |")
    executable = sum(1 for c in contract.criteria if c.check)
    lines += ["", f"{executable} of {len(contract.criteria)} checks are executable in the browser."]
    left_out = contract.unchecked_lines()
    if left_out:  # what approving these checks leaves out of the goal
        lines += ["", UNCHECKED_HEADING, "", *[f"- {_md(line)}" for line in left_out]]
    not_checked = contract.unobservable_lines()
    if not_checked:  # never checks: approving the table above claims none of these
        lines += ["", f"{UNOBSERVABLE_HEADING}:", "", *[f"- {_md(line)}" for line in not_checked]]
    if note:
        lines += ["", f"> ⚠️ {note}"]
    if drafted_by:
        lines += ["", f"<sub>Drafted by {drafted_by}.</sub>"]
    lines += [
        "",
        "**To build it,** someone with write access replies `/contexer approve`. The coding agent then builds it, "
        "Contexer proves every check, and opens a pull request that closes this issue.",
        "**To change the checks,** edit the JSON below in this comment, then approve. To start over, edit the "
        "issue and reply `/contexer draft`.",
        "",
        "<details><summary>The contract (JSON)</summary>",
        "",
        "```json",
        json.dumps(contract.model_dump(mode="json", exclude={"approval"}), indent=2, ensure_ascii=False),
        "```",
        "",
        "</details>",
    ]
    return "\n".join(lines) + "\n"


def find_draft(comments: list[dict[str, Any]], own: str = "") -> tuple[dict[str, Any], Contract, bool]:
    """The newest Contexer draft on the issue: (comment, contract, edited since drafting).

    ``own`` is the login Contexer's token posts as. Only that account's comment is a draft: with a
    personal token that is a person, in Actions it is ``github-actions[bot]``. When the login is not
    known, a comment by any bot is taken, as before. The comment has to begin with the draft marker.
    """
    for comment in reversed(comments):
        body = str(comment.get("body") or "")
        marker = _DRAFT.match(body)
        author = comment.get("user") or {}
        ours = (str(author.get("login") or "").lower() == own.lower()) if own else author.get("type") == "Bot"
        if marker is None or not ours:
            continue
        block = _JSON_BLOCK.search(body, marker.end())
        if block is None:
            raise IssueFlowError("The draft comment has no contract JSON any more; reply `/contexer draft` to draft again.")
        try:
            contract = Contract.model_validate(json.loads(block.group("json")))
        except (json.JSONDecodeError, ValidationError) as exc:
            first = str(exc).splitlines()[0][:200]
            raise IssueFlowError(f"The contract JSON in the draft comment is not valid ({first}). Fix it, or reply `/contexer draft`.") from exc
        if not contract.criteria:
            raise IssueFlowError("The contract in the draft comment has no checks.")
        return comment, contract.model_copy(update={"approval": None}), contract.content_hash() != marker.group("sha")
    raise IssueFlowError("There is no Contexer draft on this issue yet. Reply `/contexer draft` first.")


def status_comment(headline: str, lines: list[str], footer: str = "") -> str:
    """The comment that follows a run. The headline and the progress lines are shown and do nothing.

    Both carry text from the run (a reason, a model's words, what the app printed): the headline is one plain
    line, and no progress line can close the fence it is shown in. The footer is the caller's own markdown.
    """
    # Imported here: the hand-off imports the Reviewer, whose context sources import this module.
    from contexer.github.handoff import _plain

    body = [STATUS_MARKER, f"### {_plain(' '.join(headline.split()))}", ""]
    if lines:
        body += ["```text", *[_plain(" ".join(line.split())) for line in lines[-15:]], "```", ""]
    if footer:
        body.append(footer)
    return "\n".join(body) + "\n"


def _preview_marks(preview: RunResult | None) -> dict[str, str]:
    marks: dict[str, str] = {}
    if preview is None or preview.decision.outcome == "error":
        return marks
    for outcome in preview.contracts:
        for r in outcome.verification.criteria_results if outcome.verification else []:
            if r.check_result is None:
                continue
            marks[r.criterion_id] = {
                "verified": "✅ already passes",
                "refuted": f"❌ not yet: {_md(r.evidence)[:80]}",
                "unverified": "❔ cannot run yet",
            }[r.verdict]
    return marks


def _md(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")
