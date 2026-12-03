"""Two faults seen on a real app on 2026-12-03 (REL-16, REL-17).

REL-16: a click on the button named "Upload" pressed "Cancel upload". A name is matched as a part of the
accessible name and the first match was taken, with nothing said.

REL-17: on a dev server that had not compiled its pages yet, the sign-in was judged failed while the
browser was still on its way to the app; the screenshot saved a moment later showed the signed-in app.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from contexer.verification.checks import Check
from contexer.verification.runner import CheckRunner, SignInError
from contexer.workflow.app_server import StaticAppServer

pytestmark = pytest.mark.anyio

# The cancel button comes first in the page, as it did in the app.
FORM = """<!doctype html><html><head><meta charset="utf-8"><title>Reports</title></head><body>
<button id="cancel" aria-label="Cancel upload">Cancel</button>
<button id="send">Upload</button>
%s
<p id="said"></p>
<script>
  for (const b of document.querySelectorAll("button")) b.addEventListener("click", () => {
    document.getElementById("said").textContent = "pressed " + b.id;
  });
</script></body></html>
"""


def _app(tmp_path: Path, extra: str = "") -> Path:
    (tmp_path / "index.html").write_text(FORM % extra, encoding="utf-8")
    return tmp_path


def _click(name: str, expect: str) -> Check:
    return Check.model_validate(
        {
            "steps": [{"action": "click", "target": {"role": "button", "name": name}}],
            "expect": [{"kind": "visible", "target": {"text": expect}}],
        }
    )


async def test_a_step_presses_the_button_with_exactly_that_name_not_one_that_contains_it(tmp_path: Path) -> None:
    with StaticAppServer(_app(tmp_path)) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("upload", _click("Upload", "pressed send"))])

    assert result.passed, result.summary()
    assert result.ambiguous == []  # one button has exactly that name: nothing to say


async def test_a_name_that_is_only_part_of_one_button_still_finds_it(tmp_path: Path) -> None:
    with StaticAppServer(_app(tmp_path)) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("cancel", _click("Cancel up", "pressed cancel"))])

    assert result.passed, result.summary()
    assert result.ambiguous == []


async def test_two_buttons_of_the_same_name_are_said_and_the_first_is_used(tmp_path: Path) -> None:
    with StaticAppServer(_app(tmp_path, '<button id="again">Upload</button>')) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("upload", _click("Upload", "pressed again"))])

    assert not result.passed
    [said] = result.ambiguous
    assert 'button "Upload"' in said and "2" in said and "first" in said
    assert said in result.failure_report()


async def test_an_exact_text_wins_over_a_longer_text_that_holds_it(tmp_path: Path) -> None:
    page = '<a href="#" onclick="document.getElementById(\'said\').textContent=\'opened all\'">Reports and letters</a>'
    page += ' <a href="#" onclick="document.getElementById(\'said\').textContent=\'opened reports\'">Reports</a>'
    check = Check.model_validate(
        {"steps": [{"action": "click", "target": {"text": "Reports"}}], "expect": [{"kind": "visible", "target": {"text": "opened reports"}}]}
    )
    with StaticAppServer(_app(tmp_path, page)) as server:
        [result] = await CheckRunner(action_timeout=2.0).run(server.url, [("reports", check)])

    assert result.passed, result.summary()


# -- sign-in -------------------------------------------------------------------------------------------

SLOW_LOGIN = """<!doctype html><html><head><meta charset="utf-8"><title>Sign in</title></head><body>
<button id="go">Sign in</button>
<script>
  document.getElementById("go").addEventListener("click", () => {
    setTimeout(() => { location.href = "/app.html"; }, %d);
  });
</script></body></html>
"""
SIGN_IN = {"steps": [{"action": "click", "target": {"role": "button", "name": "Sign in"}}], "expect": [{"kind": "url", "contains": "/app"}]}


def _slow(tmp_path: Path, delay_ms: int) -> Path:
    (tmp_path / "login.html").write_text(SLOW_LOGIN % delay_ms, encoding="utf-8")
    (tmp_path / "app.html").write_text("<!doctype html><title>App</title><h1>Dashboard</h1>", encoding="utf-8")
    return tmp_path


async def test_sign_in_waits_for_an_app_that_takes_five_seconds_to_let_the_person_in(tmp_path: Path) -> None:
    runner = CheckRunner(action_timeout=2.0)  # an ordinary expectation waits 2 s
    with StaticAppServer(_slow(tmp_path, 5000)) as server:
        await runner.sign_in(server.url, "/login.html", Check.model_validate(SIGN_IN))

    assert runner.signed_in_url.endswith("/app.html")
    assert runner.expect_timeout == 2.0  # the checks after it wait as before


async def test_a_sign_in_that_never_arrives_still_fails_with_where_the_browser_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("contexer.verification.runner.SIGN_IN_EXPECT_SECONDS", 3.0)
    with StaticAppServer(_slow(tmp_path, 600_000)) as server:
        with pytest.raises(SignInError) as failed:
            await CheckRunner(action_timeout=2.0).sign_in(server.url, "/login.html", Check.model_validate(SIGN_IN))

    assert "/login.html" in str(failed.value)
