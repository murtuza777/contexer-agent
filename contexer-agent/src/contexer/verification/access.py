"""The signed-out access probe: does the app's API answer someone who is not signed in?

A browser check on one signed-in account cannot see missing access control, because for that account
everything works. The probe needs no model:

1. Signed in with the project's ``[auth]`` account, it opens the pages the approved checks open and
   records what they read from the app's own API (same site, ``GET``, answered with JSON).
2. Signed out, it opens the public pages (the sign-in page) and records the same. A read a visitor's
   page makes anyway is public on purpose and is left out.
3. It asks for each remaining read again with no session.
4. A read that gives a visitor the same data the signed-in account got is a finding.

A finding is advice. Some data is meant to be public, and only the person knows; nothing here changes
a verdict. Only ``GET`` is sent, only to the app's own address, and what an answer held is compared and
then dropped: the evidence names the request, never the data.

What it cannot see: one signed-in account reading another account's data. That needs a second account.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

MAX_PAGES = 15
MAX_READS = 40
_SETTLE_MS = 1500
# An answer this empty says nothing about who may read it.
_EMPTY = (None, [], {}, "", 0, False)


@dataclass
class AccessFinding:
    method: str
    path: str  # with its query: it is the request that proves the finding
    status: int
    seen_on: str  # the page that made the read while signed in

    def line(self) -> str:
        return f"{self.method} {self.path} answered a signed-out visitor ({self.status}) with what the signed-in account got on {self.seen_on}"


@dataclass
class AccessReport:
    findings: list[AccessFinding] = field(default_factory=list)
    pages: int = 0  # signed-in pages opened
    reads: int = 0  # API reads those pages made
    public: int = 0  # left out: a visitor's page makes the same read
    refused: int = 0  # the app refused the visitor, or sent it elsewhere
    different: int = 0  # the visitor got an answer, and not the signed-in account's data
    inconclusive: int = 0  # the signed-in answer was empty, or the request could not be sent
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary(self) -> str:
        if self.note:
            return self.note
        if not self.reads:
            return f"The {self.pages} signed-in page(s) the checks open read nothing from the app's own API, so there was nothing to probe."
        parts = [f"{self.reads} API read(s) from {self.pages} signed-in page(s)"]
        for count, what in (
            (self.refused, "refused a visitor"),
            (self.public, "public anyway"),
            (self.different, "answered a visitor with something else"),
            (self.inconclusive, "could not be told"),
        ):
            if count:
                parts.append(f"{count} {what}")
        found = len(self.findings)
        return ", ".join(parts) + (f". {found} answered a visitor with the signed-in account's data." if found else ". None gave a visitor the signed-in account's data.")


async def probe_signed_out(
    base_url: str,
    pages: list[str],
    storage_state: dict[str, Any],
    *,
    public_pages: list[str] | None = None,
    headless: bool = True,
    navigation_timeout: float = 15.0,
) -> AccessReport:
    """Probe the reads of ``pages`` (paths on the app) as a signed-out visitor. See the module docstring."""
    from playwright.async_api import async_playwright

    report = AccessReport()
    wanted = _unique(pages)[:MAX_PAGES]
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            member = await browser.new_context(storage_state=storage_state, ignore_https_errors=True)  # type: ignore[arg-type]
            visitor = await browser.new_context(ignore_https_errors=True)
            try:
                seen = await _reads(member, base_url, wanted, navigation_timeout)
                report.pages, report.reads = len(wanted), len(seen)
                open_to_all = await _reads(visitor, base_url, _unique(public_pages or []), navigation_timeout)
                for address, (page_path, body) in list(seen.items())[:MAX_READS]:
                    if address in open_to_all:
                        report.public += 1
                        continue
                    theirs = _parsed(body)
                    if theirs in _EMPTY:
                        report.inconclusive += 1
                        continue
                    try:
                        answer = await visitor.request.get(
                            address, max_redirects=0, fail_on_status_code=False, timeout=navigation_timeout * 1000
                        )
                        status, kind, text = answer.status, answer.headers.get("content-type", ""), await answer.text()
                    except Exception:  # noqa: BLE001 - the request could not be sent; nothing is known
                        report.inconclusive += 1
                        continue
                    if not 200 <= status < 300:
                        report.refused += 1
                    elif "json" in kind and _parsed(text) == theirs:
                        split = urlsplit(address)
                        report.findings.append(
                            AccessFinding("GET", split.path + (f"?{split.query}" if split.query else ""), status, page_path)
                        )
                    else:
                        report.different += 1
            finally:
                await member.close()
                await visitor.close()
        finally:
            await browser.close()
    return report


async def _reads(context: Any, base_url: str, paths: list[str], navigation_timeout: float) -> dict[str, tuple[str, str]]:
    """The app's own JSON ``GET`` reads made by ``paths``: address -> (the page that made it, the answer)."""
    origin = _origin(base_url)
    found: dict[str, tuple[str, str]] = {}
    for path in paths:
        page = await context.new_page()
        answers: list[Any] = []

        def keep(response: Any, answers: list[Any] = answers) -> None:
            request = response.request
            if (
                request.method == "GET"
                and request.resource_type in ("fetch", "xhr")
                and _origin(response.url) == origin
                and 200 <= response.status < 300
                and "json" in (response.headers.get("content-type") or "")
            ):
                answers.append(response)

        page.on("response", keep)
        try:
            await page.goto(urljoin(base_url, path), wait_until="load", timeout=navigation_timeout * 1000)
            try:
                await page.wait_for_load_state("networkidle", timeout=_SETTLE_MS * 2)
            except Exception:  # noqa: BLE001 - a page that polls never goes idle
                await page.wait_for_timeout(_SETTLE_MS)
            for response in answers:
                if response.url in found:
                    continue
                try:
                    found[response.url] = (path, await response.text())
                except Exception:  # noqa: BLE001 - the answer is gone (the page moved on)
                    continue
        except Exception:  # noqa: BLE001 - a page that does not load is read as having made no reads
            pass
        finally:
            await page.close()
    return found


def pages_of(checks: list[Any]) -> list[str]:
    """The paths signed-in checks open: every ``goto`` of a check that does not run signed out."""
    paths: list[str] = []
    for check in checks:
        if check is None or check.login is False:
            continue
        opened = [step.value for step in check.steps if step.action == "goto" and step.value]
        paths.extend(opened or ["/"])
    return _unique(paths)


def _unique(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(path for path in paths if path))


def _origin(address: str) -> tuple[str, str]:
    split = urlsplit(address)
    return split.scheme, split.netloc


def _parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None
