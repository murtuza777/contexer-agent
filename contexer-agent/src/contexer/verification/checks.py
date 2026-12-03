"""Executable acceptance checks.

A ``Check`` is the machine-verifiable form of an acceptance criterion: a few
interaction steps followed by expectations about the resulting page. Checks
are written before any code exists, handed to the coding agent as a contract,
and executed by a real browser — so pass/fail comes from the running
application, never from a model's opinion of a DOM dump.

The vocabulary is deliberately small and closed. Anything an LLM produces
outside it fails validation and the criterion falls back to judgment, rather
than being half-executed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from contexer.verification.uploads import upload_value

# Roles accepted by Playwright's ``get_by_role``.
ARIA_ROLES = frozenset(
    {
        "alert", "alertdialog", "application", "article", "banner", "blockquote",
        "button", "caption", "cell", "checkbox", "code", "columnheader", "combobox",
        "complementary", "contentinfo", "definition", "deletion", "dialog",
        "directory", "document", "emphasis", "feed", "figure", "form", "generic",
        "grid", "gridcell", "group", "heading", "img", "insertion", "link", "list",
        "listbox", "listitem", "log", "main", "marquee", "math", "meter", "menu",
        "menubar", "menuitem", "menuitemcheckbox", "menuitemradio", "navigation",
        "none", "note", "option", "paragraph", "presentation", "progressbar",
        "radio", "radiogroup", "region", "row", "rowgroup", "rowheader",
        "scrollbar", "search", "searchbox", "separator", "slider", "spinbutton",
        "status", "strong", "subscript", "superscript", "switch", "tab", "table",
        "tablist", "tabpanel", "term", "textbox", "time", "timer", "toolbar",
        "tooltip", "tree", "treegrid", "treeitem",
    }
)

# Tag names models commonly write where an ARIA role is meant.
_ROLE_ALIASES = {
    "a": "link",
    "anchor": "link",
    "input": "textbox",
    "textarea": "textbox",
    "select": "combobox",
    "dropdown": "combobox",
    "image": "img",
    "nav": "navigation",
    **{f"h{n}": "heading" for n in range(1, 7)},
}

_LOCATOR_KEY_ALIASES = {
    "selector": "css",
    "testid": "test_id",
    "testId": "test_id",
    "data-testid": "test_id",
    "data_testid": "test_id",
}

LOCATOR_STRATEGIES = ("role", "text", "label", "placeholder", "test_id", "css")
MAX_WAIT_MS = 10_000


class Locator(BaseModel):
    """How to find an element: exactly one strategy (``name`` refines ``role``)."""

    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    role: str | None = None
    name: str | None = None
    text: str | None = None
    label: str | None = None
    placeholder: str | None = None
    test_id: str | None = None
    css: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = {_LOCATOR_KEY_ALIASES.get(k, k): v for k, v in data.items()}
        role = normalized.get("role")
        if isinstance(role, str):
            role = role.strip().lower()
            normalized["role"] = _ROLE_ALIASES.get(role, role)
        return normalized

    @model_validator(mode="after")
    def _exactly_one_strategy(self) -> Locator:
        chosen = [s for s in LOCATOR_STRATEGIES if getattr(self, s)]
        if len(chosen) != 1:
            raise ValueError(f"locator needs exactly one of {LOCATOR_STRATEGIES}, got {chosen or 'none'}")
        if self.name and not self.role:
            raise ValueError("'name' is only valid together with 'role'")
        if self.role and self.role not in ARIA_ROLES:
            raise ValueError(f"unknown ARIA role '{self.role}'")
        return self

    def describe(self) -> str:
        if self.role:
            return f'{self.role} "{self.name}"' if self.name else f"any {self.role}"
        if self.text:
            return f'text "{self.text}"'
        if self.label:
            return f'field labelled "{self.label}"'
        if self.placeholder:
            return f'field with placeholder "{self.placeholder}"'
        if self.test_id:
            return f'[data-testid="{self.test_id}"]'
        return f"css `{self.css}`"


StepAction = Literal[
    "click", "fill", "press", "select", "check", "uncheck", "hover", "wait", "goto", "accept_dialog", "dismiss_dialog",
    "request", "upload",
]  # fmt: skip
# Steps that answer the browser dialog (confirm, alert, prompt) the NEXT step opens. They act on nothing themselves.
DIALOG_ACTIONS = {"accept_dialog": "accept", "dismiss_dialog": "dismiss"}
UNANSWERED_DIALOG = "dismissed: no step of the check answered it"

_TARGET_REQUIRED = {"click", "fill", "select", "check", "uncheck", "hover", "upload"}
_VALUE_REQUIRED = {"fill", "select", "press", "wait", "goto", "request", "upload"}
# An `upload` step sets a file input (its target) to a file of the project: the value is that file's path
# from the project root. What the path may be, and why, is in verification/uploads.py.
# A `request` step asks the app one thing over HTTP, with the session the check has: "GET /api/notes".
# A path of the app and nothing else: no host, so it cannot be sent anywhere but the app under test, and
# no ${NAME}, so a secret is never put in an address.
REQUEST_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_REQUEST = re.compile(r"^(?P<method>[A-Za-z]+) (?P<path>/(?!/)[^\s\\${}]*)$")


def request_parts(value: str) -> tuple[str, str]:
    """The method and the path of a ``request`` step's value, or ValueError."""
    match = _REQUEST.match(value.strip())
    if match is None or match["method"].upper() not in REQUEST_METHODS:
        raise ValueError(
            f"'request' value must be a method ({', '.join(REQUEST_METHODS)}), a space and a path of the app "
            'starting with one "/", for example "GET /api/notes"'
        )
    return match["method"].upper(), match["path"]


class Step(BaseModel):
    """A single user interaction performed before expectations are evaluated."""

    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    action: StepAction
    target: Locator | None = None
    value: str | None = None

    @model_validator(mode="after")
    def _validate_shape(self) -> Step:
        if self.action in _TARGET_REQUIRED and self.target is None:
            raise ValueError(f"'{self.action}' needs a target")
        if self.action in _VALUE_REQUIRED and self.value is None:
            raise ValueError(f"'{self.action}' needs a value")
        if self.action == "wait":
            assert self.value is not None
            if not self.value.strip().isdigit() or int(self.value) > MAX_WAIT_MS:
                raise ValueError(f"'wait' value must be milliseconds between 0 and {MAX_WAIT_MS}")
        if self.action == "request":
            assert self.value is not None
            self.value = " ".join(request_parts(self.value))
        if self.action == "upload":
            assert self.value is not None
            self.value = upload_value(self.value)
        return self

    def describe(self) -> str:
        target = self.target.describe() if self.target else ""
        if self.action == "fill":
            return f'fill {target} with "{self.value}"'
        if self.action == "select":
            return f'select "{self.value}" in {target}'
        if self.action == "press":
            return f"press {self.value}" + (f" in {target}" if target else "")
        if self.action == "wait":
            return f"wait {self.value}ms"
        if self.action == "goto":
            return f"go to {self.value}"
        if self.action == "request":
            return f"request {self.value}"
        if self.action == "upload":
            return f"upload {self.value} to {target}"
        if self.action in DIALOG_ACTIONS:
            return f"{DIALOG_ACTIONS[self.action]} the dialog the next step opens"
        return f"{self.action} {target}"


ExpectKind = Literal[
    "visible", "hidden", "checked", "unchecked", "count", "text", "value", "attribute", "css", "url", "title",
    "no_errors", "status", "body",
]

_NEEDS_TARGET = {"visible", "hidden", "checked", "unchecked", "count", "text", "value", "attribute", "css"}
_TRUTHY = {"", "true", "checked", "on", "1", "yes"}
_NEEDS_COMPARATOR = {"text", "value", "attribute", "css", "url", "title", "status", "body"}
# What the last `request` step was answered with. There is no "before" to compare it with.
RESPONSE_KINDS = {"status", "body"}


class Expectation(BaseModel):
    """An assertion about the page after the steps ran.

    Comparators combine with AND. ``contains`` is case-insensitive and
    whitespace-normalised; ``equals`` is exact after whitespace normalisation;
    ``matches`` is a regular expression; ``changed`` compares against the value
    captured before any step ran.
    """

    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True, populate_by_name=True)

    kind: ExpectKind
    target: Locator | None = None
    attribute: str | None = None
    css_property: str | None = Field(default=None, alias="property")
    equals: str | None = None
    contains: str | None = None
    matches: str | None = None
    changed: bool | None = None
    min: int | None = None
    max: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _checked_attribute_means_state(cls, data: Any) -> Any:
        """``attribute "checked"`` only reflects the initial markup, never a user's click.

        Models reach for it to say "the box is ticked"; read it as the live state.
        """
        if (
            isinstance(data, dict)
            and data.get("kind") == "attribute"
            and str(data.get("attribute", "")).lower() == "checked"
            and data.get("changed") is None
            and data.get("contains") is None
            and data.get("matches") is None
        ):
            wanted = str(data.get("equals", "true")).strip().lower()
            return {"kind": "checked" if wanted in _TRUTHY else "unchecked", "target": data.get("target")}
        return data

    @model_validator(mode="after")
    def _validate_shape(self) -> Expectation:
        if self.kind in _NEEDS_TARGET and self.target is None:
            raise ValueError(f"'{self.kind}' expectation needs a target")
        if self.kind == "attribute" and not self.attribute:
            raise ValueError("'attribute' expectation needs an attribute name")
        if self.kind == "css" and not self.css_property:
            raise ValueError("'css' expectation needs a property")
        if self.kind in _NEEDS_COMPARATOR and not self.has_comparator:
            raise ValueError(f"'{self.kind}' expectation needs equals, contains, matches, or changed")
        if self.kind in RESPONSE_KINDS and (self.changed is not None or self.target is not None):
            raise ValueError(f"'{self.kind}' is about the response to a request step: it takes equals, contains or matches only")
        if self.kind == "count":
            if self.min is None and self.max is None:
                raise ValueError("'count' expectation needs min or max")
            if self.min is not None and self.max is not None and self.min > self.max:
                raise ValueError("'count' min is greater than max")
        if self.matches is not None:
            try:
                re.compile(self.matches)
            except re.error as exc:
                raise ValueError(f"invalid regex {self.matches!r}: {exc}") from exc
        return self

    @property
    def has_comparator(self) -> bool:
        return any(v is not None for v in (self.equals, self.contains, self.matches, self.changed))

    def compare(self, actual: str | None, before: str | None = None) -> bool:
        """Apply this expectation's comparators to an observed value."""
        if actual is None:
            # Only "changed" can hold for an absent value (it disappeared).
            return self.changed is True and before is not None and not any(
                v is not None for v in (self.equals, self.contains, self.matches)
            )
        normalized = " ".join(actual.split())
        if self.equals is not None and normalized != " ".join(self.equals.split()):
            return False
        if self.contains is not None and " ".join(self.contains.split()).lower() not in normalized.lower():
            return False
        if self.matches is not None and re.search(self.matches, actual) is None:
            return False
        if self.changed is not None and (actual != before) != self.changed:
            return False
        return True

    def describe(self) -> str:
        target = self.target.describe() if self.target else ""
        if self.kind == "visible":
            return f"{target} is visible"
        if self.kind == "hidden":
            return f"{target} is hidden or absent"
        if self.kind == "checked":
            return f"{target} is checked"
        if self.kind == "unchecked":
            return f"{target} is not checked"
        if self.kind == "no_errors":
            return "no uncaught exceptions or console errors"
        if self.kind == "count":
            if self.min is not None and self.max is not None:
                bound = f"between {self.min} and {self.max}" if self.min != self.max else f"exactly {self.min}"
            elif self.min is not None:
                bound = f"at least {self.min}"
            else:
                bound = f"at most {self.max}"
            return f"{bound} × {target}"
        subject = {
            "text": f"text of {target}",
            "value": f"value of {target}",
            "attribute": f'attribute "{self.attribute}" of {target}',
            "css": f'css "{self.css_property}" of {target}',
            "url": "page URL",
            "title": "page title",
            "status": "status of the response",
            "body": "body of the response",
        }[self.kind]
        return f"{subject} {self._describe_comparators()}"

    def _describe_comparators(self) -> str:
        parts: list[str] = []
        if self.equals is not None:
            parts.append(f'equals "{self.equals}"')
        if self.contains is not None:
            parts.append(f'contains "{self.contains}"')
        if self.matches is not None:
            parts.append(f"matches /{self.matches}/")
        if self.changed is not None:
            parts.append("changes" if self.changed else "stays the same")
        return " and ".join(parts)


_DATA_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
DATA_NAME_RULE = "lower case letters, digits and dashes, at most 40 characters, such as no-reports"


def valid_data_name(name: str) -> bool:
    """Whether ``name`` can name starting data: in ``[app.data]`` of contexer.toml and in a check's ``"data"``."""
    return len(name) <= 40 and _DATA_NAME.fullmatch(name) is not None


class Check(BaseModel):
    """Steps to perform, then expectations that must all hold.

    ``login``: ``None`` follows the project (signed in when ``[auth]`` is
    configured), ``False`` runs signed out (e.g. "the dashboard redirects
    anonymous visitors"), ``True`` requires a signed-in session.
    """

    model_config = ConfigDict(extra="ignore")

    steps: list[Step] = Field(default_factory=list)
    expect: list[Expectation] = Field(min_length=1)
    login: bool | None = None
    # The starting data this check runs from, by its name under ``[app.data]`` in contexer.toml. Its command
    # runs before the check INSTEAD of ``[app] reset``, not after it: the named data is a whole starting
    # state ("an account with no reports"), and a state that was "the default, then this" would depend on
    # what the default leaves behind and cost two commands a check. A command that needs the default first
    # can run it itself (``npm run db:reset && npm run db:empty``). ``None``: the default reset, as before.
    data: str | None = None

    @model_validator(mode="after")
    def _data_is_a_name(self) -> Check:
        if self.data is not None and not valid_data_name(self.data):
            raise ValueError(f'"data" is the name of starting data the project defines: {DATA_NAME_RULE}')
        return self

    def describe_lines(self) -> list[str]:
        lines = ["as:     signed-out visitor"] if self.login is False else []
        if self.data is not None:
            lines.append(f"data:   {self.data}")
        lines.extend(f"do:     {s.describe()}" for s in self.steps)
        lines.extend(f"expect: {e.describe()}" for e in self.expect)
        return lines

    def secrets(self) -> list[str]:
        """Environment variables this check reads through ``${NAME}`` placeholders."""
        names: list[str] = []
        for step in self.steps:
            names.extend(_SECRET.findall(step.value or ""))
        return list(dict.fromkeys(names))


_SECRET = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class MissingSecretError(ValueError):
    """A ``${NAME}`` placeholder refers to an environment variable that is not set."""


class SecretNotAllowedError(MissingSecretError):
    """A ``${NAME}`` placeholder names an environment variable a check may not read."""


# Checks are also written by models, from goals that can come from an issue, and by the Tester while it reads
# a page. A check that could read any variable could type a model key or a repository token into the page, or
# put it in an address. So only these are expanded from the real environment: names that start with the
# prefix, and the names the project's own sign-in steps use (added by ``allow_secret_names``).
TEST_SECRET_PREFIX = "CONTEXER_TEST_"
_allowed_secret_names: set[str] = set()


def allow_secret_names(names: Iterable[str]) -> None:
    """Let checks read these environment variables: the ones ``[auth]`` in contexer.toml names."""
    _allowed_secret_names.update(names)


def _never_typed(name: str) -> bool:
    """Contexer's own credentials: repository tokens, model keys, tracing keys.

    ``contexer.toml`` is part of a pull request in the gate job, where the repository token is in the
    environment. A sign-in step that names it would type it into the app that pull request serves.
    """
    from contexer.llm.catalog import PROVIDERS
    from contexer.procutil import REPOSITORY_TOKENS

    return name in REPOSITORY_TOKENS or name.startswith("LANGFUSE_") or any(name == p.key_env for p in PROVIDERS)


def secret_allowed(name: str) -> bool:
    if name.startswith(TEST_SECRET_PREFIX):
        return True
    return name in _allowed_secret_names and not _never_typed(name)


def expand_secrets(value: str, env: dict[str, str] | None = None) -> str:
    """Replace ``${NAME}`` with the environment variable's value (never stored in contracts).

    Against the real environment only the allowed names are read (see ``allow_secret_names``). A mapping
    passed in is the caller's own and is used as it is.
    """
    source = os.environ if env is None else env

    def lookup(match: re.Match[str]) -> str:
        name = match.group(1)
        if env is None and not secret_allowed(name):
            raise SecretNotAllowedError(
                f"${{{name}}} may not be used in a check: only {TEST_SECRET_PREFIX}* and the names in [auth] of "
                "contexer.toml are read from the environment"
            )
        if name not in source:
            raise MissingSecretError(f"environment variable {name} is not set")
        return source[name]

    return _SECRET.sub(lookup, value)


MASK = "••••••"
# Shorter values would mask ordinary words; a real credential is longer.
_MIN_REDACTED_LENGTH = 3


def redact(text: str, values: list[str]) -> str:
    """Replace every occurrence of a sensitive value with :data:`MASK`."""
    for value in sorted({v for v in values if len(v) >= _MIN_REDACTED_LENGTH}, key=len, reverse=True):
        text = text.replace(value, MASK)
    return text


class ExpectationOutcome(BaseModel):
    """What the browser observed for one expectation."""

    description: str
    passed: bool
    actual: str = ""


class CheckResult(BaseModel):
    """Outcome of executing one check against the live application."""

    criterion_id: str
    passed: bool
    outcomes: list[ExpectationOutcome] = Field(default_factory=list)
    failed_step: str | None = None
    # A step could not act on its target. Either the feature is missing or the
    # check named it differently, so this is not proof of broken behaviour.
    blocked: bool = False
    # Locator vocabulary of the page at the moment a step was blocked.
    ui_at_failure: str = ""
    page_errors: list[str] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    # Every browser dialog the page opened during the check, with how it was answered.
    dialogs: list[str] = Field(default_factory=list)
    # Every file an `upload` step set: its path in the project and its size, never its content.
    uploads: list[str] = Field(default_factory=list)
    # Every step whose target matched more than one element the person can see, and which one was used.
    ambiguous: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0
    # Evidence files, when the runner was given an artifacts directory.
    screenshot: str | None = None
    trace: str | None = None
    # The first replay failed and the second, after a reset, passed. The check counts as passed, and is
    # named wherever the result is shown: an intermittent bug looks the same as a slow page.
    flaky: bool = False
    # What the first replay saw, when ``flaky``.
    first_failure: str = ""
    # A failed check only: the app moved the browser off the page the check opened before the check
    # did anything there ("from /app to /login"), and what that usually means for this project.
    redirect: str = ""
    redirect_advice: str = ""

    def summary(self) -> str:
        """One-line evidence statement."""
        if self.passed or not self.redirect:
            return self._what_happened()
        told = f"{self._what_happened()} (the app sent the browser {self.redirect} before the check did anything there"
        return told + (f"; {self.redirect_advice})" if self.redirect_advice else ")")

    def _what_happened(self) -> str:
        if self.failed_step:
            return f"Could not perform {self.failed_step}"
        if self.passed:
            proven = "Executed in browser: " + "; ".join(o.description for o in self.outcomes)
            if self.uploads:
                proven += f"; uploaded {', '.join(self.uploads)}"
            if self.flaky:
                return f"{proven} (flaky: the first replay failed, the second passed. First: {self.first_failure})"
            return proven
        failed = [o for o in self.outcomes if not o.passed]
        return "; ".join(f"expected {o.description}, got {o.actual}" for o in failed)

    def redacted(self, values: list[str]) -> CheckResult:
        """A copy with sensitive values (expanded ``${NAME}`` secrets) masked in every text field."""
        if not any(len(v) >= _MIN_REDACTED_LENGTH for v in values):
            return self
        return self.model_copy(
            update={
                "failed_step": redact(self.failed_step, values) if self.failed_step else self.failed_step,
                "ui_at_failure": redact(self.ui_at_failure, values),
                "first_failure": redact(self.first_failure, values),
                "page_errors": [redact(e, values) for e in self.page_errors],
                "console_errors": [redact(e, values) for e in self.console_errors],
                "dialogs": [redact(d, values) for d in self.dialogs],
                "outcomes": [
                    o.model_copy(update={"actual": redact(o.actual, values), "description": redact(o.description, values)})
                    for o in self.outcomes
                ],
            }
        )

    def failure_report(self) -> str:
        """Multi-line expected-vs-actual report used in repair prompts."""
        status = "BLOCKED" if self.blocked else "FAILED"
        lines = [f"[{self.criterion_id}] executable check {status}"]
        if self.failed_step:
            lines.append(f"  could not perform {self.failed_step}")
        if self.ui_at_failure:
            lines.append("  the page offered instead:")
            lines.extend(f"    {line}" for line in self.ui_at_failure.splitlines()[:20])
        for o in self.outcomes:
            if not o.passed:
                lines.append(f"  expected: {o.description}")
                lines.append(f"  actual:   {o.actual}")
        for err in self.page_errors[:3]:
            lines.append(f"  uncaught exception: {err}")
        if self.uploads:
            lines.append(f"  the check uploaded: {', '.join(self.uploads)}")
        for said in self.ambiguous[:3]:
            # A check that failed after acting on one of several look-alikes may have acted on the wrong one.
            lines.append(f"  {said}")
        if self.redirect:
            # The one-line summary said this and the report did not, so the agent was never told.
            moved = f"  the app sent the browser {self.redirect} before the check did anything there"
            lines.append(moved + (f": {self.redirect_advice}" if self.redirect_advice else ""))
        lines.extend(self.dialog_lines())
        return "\n".join(lines)

    def dialog_lines(self) -> list[str]:
        """What to say about a dialog the check did not answer: the check is what has to change, not the app."""
        unanswered = [d for d in self.dialogs if UNANSWERED_DIALOG in d]
        if not unanswered:
            return []
        return [
            *[f"  the page asked: {d}" for d in unanswered[:3]],
            "  A dialog nobody answers is dismissed, so what it guards did not happen. If the question belongs in the "
            'app, the check needs {"action": "accept_dialog"} before the step that opens it. Do not remove the '
            "question from the app to make the check pass.",
        ]
