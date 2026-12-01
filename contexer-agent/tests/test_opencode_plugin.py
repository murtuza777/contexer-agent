"""The OpenCode plugin Contexer installs: OpenCode as the top layer (INT-3).

OpenCode has no hook that refuses a stop, but a plugin sees every event. On ``session.idle`` the plugin runs
``contexer hook stop --agent opencode`` (the same decision Claude Code and Codex get) and, when a check
fails, sends what the browser saw into the same session as its next prompt.

The plugin's behaviour is tested in JavaScript (``tests/js/opencode_plugin.test.mjs``) with a fake OpenCode
client, run here through ``node``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from contexer.integrations.agent_setup import OPENCODE_PLUGIN_FILE, install_stop_hook

JS_TESTS = Path(__file__).resolve().parent / "js" / "opencode_plugin.test.mjs"


def _shipped() -> str:
    """The plugin as the installed package holds it, found the way an installed Contexer finds it."""
    return (files("contexer.integrations") / OPENCODE_PLUGIN_FILE).read_text(encoding="utf-8")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")  # both read as text: a checkout or a write may change line endings


def test_the_plugin_ships_inside_the_package() -> None:
    text = _shipped()

    assert text.startswith("//")  # a comment block first: what it does, who wrote it, how to remove it
    assert "Contexer" in text and "remove" in text.lower()
    assert "export const ContexerPlugin" in text
    assert "require(" not in text  # an ES module with no dependency OpenCode would have to install


def test_init_copies_the_shipped_plugin_into_the_project(tmp_path: Path) -> None:
    done = install_stop_hook(tmp_path, "opencode")

    assert done.status == "written" and done.path == tmp_path.resolve() / ".opencode" / "plugins" / "contexer.js"
    assert _text(done.path) == _shipped()
    assert install_stop_hook(tmp_path, "opencode").status == "present"


def test_an_older_plugin_contexer_wrote_is_brought_up_to_date(tmp_path: Path) -> None:
    plugin = tmp_path / ".opencode" / "plugins" / "contexer.js"
    plugin.parent.mkdir(parents=True)
    plugin.write_text(_shipped().splitlines()[0] + "\n// an older version\n", encoding="utf-8")

    done = install_stop_hook(tmp_path, "opencode")

    assert done.status == "written" and _text(plugin) == _shipped()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed; the plugin's JavaScript tests need it")
def test_the_plugin_behaves_with_a_fake_opencode(tmp_path: Path) -> None:
    # A copy named .mjs: Node versions before module detection would read a .js outside a package as CommonJS.
    copy = tmp_path / "contexer.mjs"
    copy.write_text(_shipped(), encoding="utf-8")
    env = {**os.environ, "CONTEXER_PLUGIN": str(copy)}

    done = subprocess.run(
        [shutil.which("node") or "node", "--test", str(JS_TESTS)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=120
    )

    assert done.returncode == 0, done.stdout + done.stderr
