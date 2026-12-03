"""Self-contained HTML evidence report and machine-readable result for a run.

The report is what a reviewer opens instead of re-testing by hand, so it puts
the verdict and the failures first, shows expected vs. actual for every
refuted check, and inlines the screenshot each check was judged on. It needs
no network access: styles are inline and images are data URIs.
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path

from contexer.evidence.rundir import PROMPT_FILE, RunDir, write_whole
from contexer.evidence.screenshots import image_in_run
from contexer.gate.models import AgentRunSummary, CommandRow, ContractOutcome, RunResult
from contexer.verification.models import CriterionResult

_METHOD_LABELS = {"assertion": "proven", "judgment": "LLM-judged", "heuristic": "heuristic"}
_VERDICT_ICONS = {"verified": "✓", "refuted": "✗", "unverified": "?"}
_OUTCOME_LABELS = {"pass": "Pass", "fail": "Fail", "needs_action": "Needs action", "error": "Error"}
_LOG_TAIL_LINES = 80


def write_evidence(result: RunResult, run: RunDir) -> tuple[Path, Path]:
    """Write ``result.json`` and ``report.html`` into the run directory."""
    write_whole(run.result_json, result_json(result))
    run.report_html.write_text(render_report(result), encoding="utf-8")
    return run.result_json, run.report_html


def result_json(result: RunResult) -> str:
    """JSON without the bulky page capture (full HTML and inline screenshot)."""
    data = result.model_dump(
        mode="json",
        exclude={"load": {"html", "screenshot_base64", "visible_text"}},
    )
    for outcome in data.get("contracts", []):
        for c in outcome.get("contract", {}).get("criteria", []):
            if c.get("check") is None:
                c.pop("check", None)
    return json.dumps(data, indent=2, ensure_ascii=False)


def render_report(result: RunResult) -> str:
    decision = result.decision
    project = Path(result.project_dir).name or result.project_dir
    outcome = decision.outcome
    sections = [
        _header(result, project),
        _reasons(result),
        _earlier_section(result),
        _agent_run_section(result),
        *(_contract_section(o, result.run_dir) for o in _ordered(result.contracts)),
        _load_section(result),
        _log_section(result),
        _footer(result),
    ]
    body = "\n".join(s for s in sections if s)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Contexer · {_e(project)} · {_e(_OUTCOME_LABELS[outcome])}</title>
<style>{_CSS}</style>
</head>
<body class="outcome-{outcome}">
<main>
{body}
</main>
</body>
</html>
"""


# -- sections ----------------------------------------------------------------


def _header(result: RunResult, project: str) -> str:
    d = result.decision
    stats = [
        ("Verified", d.verified, "ok"),
        ("Refuted", d.refuted, "bad"),
        ("Unverified", d.unverified, "warn"),
        ("Advisory", d.advisory, "muted"),
    ]
    if d.stale:  # a pass beside these is not a clean pass, so the header says it too
        stats.append(("Already failing before", len(d.stale), "warn"))
    stat_html = "".join(
        f'<div class="stat stat-{cls}"><span class="num">{n}</span><span class="lbl">{label}</span></div>'
        for label, n, cls in stats
    )
    mode = "gate" if result.require_approval else "ad-hoc goal"
    meta = [
        ("App", f'<a href="{_e(result.app_url)}">{_e(result.app_url)}</a>' if result.app_url else "—"),
        ("Started", _e(result.started_at)),
        ("Duration", f"{result.duration_seconds:.1f}s"),
        ("Mode", mode),
        ("Run", f"<code>{_e(result.run_id)}</code>"),
    ]
    meta_html = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in meta)
    return f"""<header class="hero">
  <div class="hero-top">
    <div>
      <p class="eyebrow">Contexer acceptance report</p>
      <h1>{_e(project)}</h1>
    </div>
    <span class="badge badge-{d.outcome}">{_e(_OUTCOME_LABELS[d.outcome])}</span>
  </div>
  <div class="stats">{stat_html}</div>
  <dl class="meta">{meta_html}</dl>
</header>"""


def _reasons(result: RunResult) -> str:
    reasons = result.decision.reasons
    if result.error:
        reasons = [result.error, *reasons]
    if not reasons:
        return ""
    items = "".join(f"<li>{_e(r)}</li>" for r in reasons[:30])
    more = f"<li class='muted'>… and {len(reasons) - 30} more</li>" if len(reasons) > 30 else ""
    return f'<section class="card reasons"><h2>Why</h2><ul>{items}{more}</ul></section>'


def _earlier_section(result: RunResult) -> str:
    """Earlier approved checks that fail in this state: the ones the run broke, and the ones that failed before it."""
    d = result.decision
    described = {f"{o.contract.id}/{c.id}": c.description for o in result.contracts for c in o.contract.criteria}

    def item(label: str, tail: str = "") -> str:
        return f"<li>{_e(described.get(label, label))} <code>{_e(label)}</code>{_e(tail)}</li>"

    parts: list[str] = []
    if d.regressions:
        items = "".join(item(label, f", broken in attempt {n}") for label, n in d.regressions.items())
        parts.append(f"<p><strong>Regressions.</strong> These passed before this change and fail now:</p><ul>{items}</ul>")
    if d.stale:
        items = "".join(item(label) for label in d.stale)
        parts.append(
            "<p><strong>Not proven.</strong> These were already failing before this change. They did not count "
            f"toward the verdict, and nobody was asked to repair them:</p><ul>{items}</ul>"
        )
    if result.agent_run is not None and result.agent_run.baseline_ran is False:
        parts.append(
            "<p class='muted'>The earlier checks could not be replayed before the first turn, so nothing says which "
            "of them were already failing. Every earlier check that fails counts against this change.</p>"
        )
    if not parts:
        return ""
    return f'<section class="card reasons"><h2>Earlier behaviours</h2>{"".join(parts)}</section>'


def _contract_section(outcome: ContractOutcome, run_dir: str = "") -> str:
    contract = outcome.contract
    status = outcome.status
    if status == "approved" and contract.approval:
        approval = contract.approval
        status_html = (
            f'<span class="pill pill-ok">approved</span> by {_e(approval.by)} · {_e(approval.at[:10])} · '
            f"<code>{_e(approval.sha256[:12])}</code>"
        )
    elif status == "modified":
        status_html = '<span class="pill pill-warn">modified after approval</span>'
    else:
        status_html = '<span class="pill pill-warn">draft — not approved</span>'

    rows: list[str] = []
    if outcome.error:
        rows.append(f'<p class="bad">{_e(outcome.error)}</p>')
    verification = outcome.verification
    results = {r.criterion_id: r for r in verification.criteria_results} if verification else {}
    for criterion in contract.criteria:
        result = results.get(criterion.id)
        steps = criterion.check.describe_lines() if criterion.check else []
        rows.append(_criterion_row(criterion.id, criterion.description, steps, result, run_dir))
    if verification and not verification.criteria_results and verification.reason:
        rows.append(f'<p class="bad">{_e(verification.reason)}</p>')

    return f"""<section class="card contract">
  <div class="contract-head">
    <h2>{_e(contract.goal)}</h2>
    <p class="muted"><code>{_e(contract.id)}</code> · {status_html}</p>
  </div>
  <ol class="criteria">{''.join(rows)}</ol>
</section>"""


def _criterion_row(cid: str, description: str, steps: list[str], result: CriterionResult | None, run_dir: str = "") -> str:
    if result is None:
        return (
            f'<li class="crit crit-unverified"><div class="crit-line"><span class="icon">?</span>'
            f'<span class="desc">{_e(description)}</span><span class="tag">not run</span></div></li>'
        )
    verdict = result.verdict
    method = _METHOD_LABELS.get(result.method, result.method)
    method_cls = "proven" if result.proven else "judged"
    check = result.check_result
    duration = f"{check.duration_seconds:.1f}s" if check else ""

    details: list[str] = []
    if steps:
        details.append("<pre class='steps'>" + _e("\n".join(steps)) + "</pre>")
    if check is not None:
        if check.failed_step:
            details.append(f"<p class='warn'>Could not perform {_e(check.failed_step)}</p>")
        failed = [o for o in check.outcomes if not o.passed]
        if failed:
            table = "".join(
                f"<tr><td>{_e(o.description)}</td><td class='bad'>{_e(o.actual)}</td></tr>" for o in failed
            )
            details.append(f"<table class='diff'><tr><th>Expected</th><th>Actual</th></tr>{table}</table>")
        if check.page_errors:
            errs = "".join(f"<li>{_e(e)}</li>" for e in check.page_errors[:5])
            details.append(f"<p class='bad'>Uncaught exceptions:</p><ul class='errors'>{errs}</ul>")
        if check.ui_at_failure:
            details.append(
                "<details><summary>What the page offered instead</summary>"
                f"<pre>{_e(check.ui_at_failure)}</pre></details>"
            )
        image = _data_uri(check.screenshot, run_dir)
        if image:
            details.append(f'<figure><img src="{image}" alt="Page when {_e(cid)} was judged" loading="lazy"></figure>')
        if check.trace:
            details.append(
                f"<p class='muted'>Trace: <code>{_e(check.trace)}</code> — open with "
                f"<code>npx playwright show-trace</code></p>"
            )
    elif result.evidence:
        details.append(f"<p class='muted'>{_e(result.evidence)}</p>")

    open_attr = " open" if verdict != "verified" else ""
    return f"""<li class="crit crit-{verdict}">
  <details{open_attr}>
    <summary class="crit-line">
      <span class="icon">{_VERDICT_ICONS[verdict]}</span>
      <span class="desc"><code>{_e(cid)}</code> {_e(description)}</span>
      <span class="tag tag-{method_cls}">{_e(method)}</span>
      <span class="dur">{duration}</span>
    </summary>
    <div class="crit-body">{''.join(details)}</div>
  </details>
</li>"""


_TERMINAL_LABELS = {
    "succeeded": ("Every check proven", "ok"),
    "failed_checks": ("Checks still failing", "bad"),
    "needs_human": ("Needs a human decision", "warn"),
    "budget_exhausted": ("Budget used up", "warn"),
    "timed_out": ("Out of time", "warn"),
    "tampered": ("Agent edited the contract", "bad"),
    "agent_error": ("Coding agent failed", "bad"),
    "app_error": ("App did not start", "bad"),
    "cancelled": ("Stopped", "warn"),
    "internal_error": ("Contexer failed", "bad"),
}


def _agent_run_section(result: RunResult) -> str:
    run = result.agent_run
    if run is None:
        return ""
    label, cls = _TERMINAL_LABELS.get(run.terminal, (run.terminal, "muted"))
    d = result.decision
    if run.terminal == "succeeded" and d.verified != d.total:
        # "Every" only when every check was proven: one that was failing before the run, or was judged, is not.
        label = f"{d.proven_count()} proven"
    if run.terminal == "succeeded" and run.caveats:
        cls = "warn"  # proven, and the reason under it says what was not finished: not the colour of "all is well"
    rows: list[str] = []
    for a in run.attempts:
        best = " <span class='pill pill-ok'>kept</span>" if a.n == run.best_attempt else ""
        counts = f"{a.verified} ✓ · {a.refuted} ✗ · {a.unverified} ?" if a.outcome != "error" else "—"
        status = a.agent_status if a.agent_status == "completed" else f"{a.agent_status}: {a.agent_error or ''}"
        session = " (fresh session)" if a.fresh_session and a.n > 1 else ""
        files = ", ".join(a.changed_files[:6]) + (f" +{len(a.changed_files) - 6}" if len(a.changed_files) > 6 else "")
        cost = f" · ${a.cost_usd:.2f}" if a.cost_usd else ""
        note = f"<div class='muted'>{_e(a.note)}</div>" if a.note else ""
        model = f"<div class='muted'>{_e(a.model)}</div>" if a.model else ""  # a run that switched coding models
        summary = (
            f"<details><summary class='muted'>Agent's own summary (not evidence)</summary>"
            f"<pre>{_e(a.agent_summary)}</pre></details>"
            if a.agent_summary
            else ""
        )
        rows.append(
            f"<tr><td>{a.n}{best}</td><td>{_e(a.kind)}{_e(session)}{model}{_prompt(result.run_dir, a.n)}</td>"
            f"<td>{_e(status)}<div class='muted'>{a.duration_seconds:.0f}s{_e(cost)}</div></td>"
            f"<td>{_e(files) or '<span class=muted>none</span>'}</td>"
            f"<td><span class='{_OUTCOME_CLASS.get(a.outcome, 'muted')}'>{_e(_OUTCOME_LABELS.get(a.outcome, a.outcome))}</span>"
            f"<div class='muted'>{counts}</div>{note}{summary}</td></tr>"
        )
    table = (
        "<table class='diff attempts'><tr><th>#</th><th>Turn</th><th>Agent</th><th>Files changed</th>"
        f"<th>Contexer's verdict</th></tr>{''.join(rows)}</table>"
    )
    cost = f" · total ${run.cost_usd:.2f}" if run.cost_usd else ""
    diff = (
        f"<details><summary>Final diff</summary><pre class='log'>{_e(run.diff)}</pre></details>"
        if run.diff.strip()
        else ""
    )
    return f"""<section class="card">
  <h2>Agent run</h2>
  <p><span class="{cls}"><strong>{_e(label)}</strong></span> · {_e(run.agent)}{_e(cost)}</p>
  <p class="muted">{_e(run.reason)}</p>
  {table}
  {_loop_details(run)}
  {diff}
</section>"""


# A prompt longer than this is cut in the report; the file in the attempt's folder is whole.
_PROMPT_CHARS = 60_000


def _prompt(run_dir: str, n: int) -> str:
    """What the coding agent was sent for attempt ``n``, from the file the run kept. Empty when there is none.

    The file was masked when it was written. It is read only as a plain file inside the run's folder:
    in Actions the report is uploaded, so a link out of the folder is not followed.
    """
    if not run_dir:
        return ""
    name = f"attempt-{n}/{PROMPT_FILE}"
    try:
        folder = Path(run_dir).resolve()
        file = (folder / name).resolve()
        if not file.is_relative_to(folder) or not file.is_file():
            return ""
        with file.open(encoding="utf-8", errors="replace") as handle:
            text = handle.read(_PROMPT_CHARS + 1)
    except OSError:
        return ""
    cut = ""
    if len(text) > _PROMPT_CHARS:
        text = text[:_PROMPT_CHARS]
        cut = f"<p class='muted'>Cut here; the whole text is in <code>{_e(name)}</code>.</p>"
    return (
        "<details><summary class='muted'>What the coding agent was asked</summary>"
        f"<p class='muted'><code>{_e(name)}</code> in the run folder, with secrets masked. It can quote text from the app.</p>"
        f"<pre>{_e(text)}</pre>{cut}</details>"
    )


_MOVE_LABELS = {
    "repair_same_session": "Repair in the same session",
    "fresh_approach": "Fresh approach",
    "rollback_and_retry": "Roll back to the best attempt and retry",
    "ask_user": "Ask the user",
    "stop": "Stop",
}


def _command_ending(command: CommandRow) -> str:
    """``passed in 12 s``, ``failed (exit 1) in 40 s``, ``timed out after 600 s``, ``not run: npm is not installed``."""
    if command.status == "timed_out":
        limit = f"{command.limit:g} s" if command.limit is not None else f"{command.seconds:.0f} s"
        return f"<span class='warn'>timed out after {_e(limit)}</span>: not known to pass"
    if command.status == "not_run":
        why = f": {_e(command.output_tail)}" if command.output_tail.strip() else ""
        return f"<span class='warn'>not run</span>{why}"
    if command.status == "failed":
        return f"<span class='bad'>failed</span> (exit {_e(str(command.exit_code))}) in {command.seconds:.0f} s"
    return f"{_e(command.status)} in {command.seconds:.0f} s"


def _loop_details(run: AgentRunSummary) -> str:
    """What only the graph engine records: the intent, each triage decision, and Contexer's own agents."""
    parts: list[str] = []
    if run.intent_id or run.corrections:
        intent = f"Intent: <code>.contexer/intent/{_e(run.intent_id)}.md</code>" if run.intent_id else ""
        corrections = "".join(f"<li>{_e(text)}</li>" for text in run.corrections)
        parts.append(
            f"<h3>Intent</h3><p class='muted'>{intent}</p>"
            + (f"<p>Corrections given during the run:</p><ul>{corrections}</ul>" if corrections else "")
        )
    if run.triage:
        rows = "".join(
            f"<tr><td>{d.attempt}</td><td>{_e(_MOVE_LABELS.get(d.move, d.move))}</td>"
            f"<td>{'a model' if d.source == 'model' else 'the rules'}</td><td>{_e(d.reason)}"
            + (f"<div class='muted'>{_e(d.rejected)}</div>" if d.rejected else "")
            + "</td></tr>"
            for d in run.triage
        )
        parts.append(
            "<h3>Triage</h3><p class='muted'>What was decided after each attempt that did not pass. A decision can "
            "choose how to repair; it cannot make a run pass.</p>"
            f"<table class='diff attempts'><tr><th>After attempt</th><th>Decision</th><th>Decided by</th><th>Reason</th></tr>{rows}</table>"
        )
    if run.review:
        rows = "".join(
            f"<tr><td>{_e(n.severity)}</td><td>{_e(n.category)}</td>"
            f"<td><code>{_e(n.file)}{f':{n.line}' if n.line else ''}</code></td>"
            f"<td>{_e(n.found_by or ('a program' if n.backed else 'a model (advice)'))}</td><td>{_e(n.explanation)}</td></tr>"
            for n in run.review
        )
        parts.append(
            "<h3>Review</h3><p class='muted'>What reading the diff found after every check passed. A note does not "
            "change the verdict: the checks decide that.</p>"
            f"<table class='diff attempts'><tr><th>Severity</th><th>About</th><th>Where</th><th>Found by</th><th>Note</th></tr>{rows}</table>"
        )
    if run.commands:
        rows = "".join(f"<tr><td><code>{_e(c.command)}</code></td><td>{_command_ending(c)}</td></tr>" for c in run.commands)
        parts.append(
            "<h3>The project's own commands</h3><p class='muted'>Run once after every check passed, each with a time "
            "limit. A command that did not finish, or was not run, says nothing about the change.</p>"
            f"<table class='diff attempts'><tr><th>Command</th><th>How it ended</th></tr>{rows}</table>"
        )
    if run.agents:
        rows = "".join(
            f"<tr><td>{_e(a.agent)}</td><td>{a.steps}</td><td>{a.tokens_in:,} in · {a.tokens_out:,} out</td>"
            f"<td>{f'${a.cost_usd:.4f}' if a.cost_usd is not None else '—'}</td>"
            f"<td><code>agents/{_e(a.agent)}.jsonl</code></td></tr>"
            for a in run.agents
        )
        parts.append(
            "<h3>Contexer's agents</h3>"
            f"<table class='diff attempts'><tr><th>Agent</th><th>Steps</th><th>Tokens</th><th>Cost</th><th>Transcript</th></tr>{rows}</table>"
        )
    return "\n".join(parts)


_OUTCOME_CLASS = {"pass": "ok", "fail": "bad", "needs_action": "warn", "error": "bad"}


def _load_section(result: RunResult) -> str:
    load = result.load
    if load is None:
        return ""
    parts: list[str] = []
    title = f"“{_e(load.page_title)}”" if load.page_title else "untitled page"
    status = f"HTTP {load.status_code}" if load.status_code else ("unreachable" if not load.success else "")
    parts.append(f"<p class='muted'>{title} · {_e(status)}</p>")
    if load.page_errors:
        errs = "".join(f"<li>{_e(e)}</li>" for e in load.page_errors[:5])
        parts.append(f"<p class='bad'>Uncaught exceptions on load:</p><ul class='errors'>{errs}</ul>")
    image = _data_uri(load.screenshot_path, result.run_dir)
    if image:
        parts.append(f'<figure><img src="{image}" alt="Page on load" loading="lazy"></figure>')
    return (
        "<section class='card'><details><summary><h2 class='inline'>Page on load</h2></summary>"
        f"{''.join(parts)}</details></section>"
    )


def _log_section(result: RunResult) -> str:
    tail = result.server_log_tail.strip()
    if not tail:
        return ""
    lines = tail.splitlines()[-_LOG_TAIL_LINES:]
    return (
        "<section class='card'><details><summary><h2 class='inline'>Server log (last lines)</h2></summary>"
        f"<pre class='log'>{_e(chr(10).join(lines))}</pre></details></section>"
    )


def _footer(result: RunResult) -> str:
    return (
        "<footer><p><strong>proven</strong> verdicts come from executing the check in Chromium. "
        "<strong>LLM-judged</strong> and <strong>heuristic</strong> verdicts are advisory and never pass the gate "
        f"on their own.</p><p class='muted'>Contexer {_e(result.contexer_version)} · "
        f"<code>{_e(result.run_dir)}</code></p></footer>"
    )


# -- helpers -----------------------------------------------------------------


def _ordered(outcomes: list[ContractOutcome]) -> list[ContractOutcome]:
    """Contracts with failures first, so the reader starts where the problem is."""

    def rank(o: ContractOutcome) -> int:
        if o.error:
            return 0
        v = o.verification
        if v is None:
            return 0
        verdicts = {r.verdict for r in v.criteria_results}
        if "refuted" in verdicts:
            return 1
        if "unverified" in verdicts or o.status != "approved":
            return 2
        return 3

    return sorted(outcomes, key=rank)


def _data_uri(path: str | None, run_dir: str = "") -> str:
    """An image of the run, inlined. Only an image, and with ``run_dir`` only one from that folder.

    A result can name any path as a screenshot, and in Actions the report is uploaded as an artifact:
    a file that is not an image, or that lies outside the run's folder, is left out.
    """
    if not path:
        return ""
    file = Path(path)
    data = image_in_run(file, run_dir or file.parent, (".png", ".jpg", ".jpeg"), limit=None)
    if data is None:
        return ""
    mime = "image/png" if file.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


_CSS = """
:root {
  --bg: #f6f7f9; --card: #ffffff; --text: #16181d; --muted: #5f6672; --border: #e3e6eb;
  --ok: #157f3b; --ok-bg: #e5f5ea; --bad: #b42318; --bad-bg: #fdecea; --warn: #9a5b00; --warn-bg: #fdf3e1;
  --code-bg: #f0f2f5; --accent: #2f5bd3;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1115; --card: #171a21; --text: #e7e9ee; --muted: #9aa3b2; --border: #272c36;
    --ok: #4cc27a; --ok-bg: #12301f; --bad: #ff6b5e; --bad-bg: #3a1714; --warn: #f0b04a; --warn-bg: #3a2a10;
    --code-bg: #1f232c; --accent: #7c9cff;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
main { max-width: 980px; margin: 0 auto; padding: 24px 16px 48px; }
a { color: var(--accent); }
code, pre { font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace; font-size: 13px; }
code { background: var(--code-bg); padding: 1px 5px; border-radius: 4px; }
pre { background: var(--code-bg); padding: 10px 12px; border-radius: 8px; overflow-x: auto; white-space: pre-wrap; }
h1 { font-size: 26px; margin: 2px 0 0; }
h2 { font-size: 17px; margin: 0; }
h2.inline { display: inline; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; margin-top: 16px; }
.hero { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 20px 18px; }
.hero-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.eyebrow { margin: 0; color: var(--muted); font-size: 13px; text-transform: uppercase; letter-spacing: .06em; }
.badge { font-weight: 700; padding: 6px 14px; border-radius: 999px; font-size: 15px; white-space: nowrap; }
.badge-pass { background: var(--ok-bg); color: var(--ok); }
.badge-fail { background: var(--bad-bg); color: var(--bad); }
.badge-needs_action { background: var(--warn-bg); color: var(--warn); }
.badge-error { background: var(--bad-bg); color: var(--bad); }
.stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-top: 16px; }
.stat { border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; }
.stat .num { font-size: 22px; font-weight: 700; }
.stat .lbl { color: var(--muted); font-size: 13px; }
.stat-ok .num { color: var(--ok); } .stat-bad .num { color: var(--bad); } .stat-warn .num { color: var(--warn); }
.stat-muted .num { color: var(--muted); }
.meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 8px 16px; margin: 16px 0 0; }
.meta dt { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .05em; }
.meta dd { margin: 0; overflow-wrap: anywhere; }
.reasons ul { margin: 8px 0 0; padding-left: 20px; }
.reasons li { margin: 4px 0; overflow-wrap: anywhere; }
.contract-head p { margin: 4px 0 0; }
.pill { padding: 1px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.pill-ok { background: var(--ok-bg); color: var(--ok); } .pill-warn { background: var(--warn-bg); color: var(--warn); }
.criteria { list-style: none; padding: 0; margin: 12px 0 0; }
.crit { border-top: 1px solid var(--border); }
.crit > details > summary { list-style: none; cursor: pointer; }
.crit > details > summary::-webkit-details-marker { display: none; }
.crit-line { display: flex; align-items: baseline; gap: 10px; padding: 10px 2px; }
.crit-line .icon { width: 20px; flex: none; font-weight: 700; text-align: center; }
.crit-line .desc { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.crit-verified .icon { color: var(--ok); } .crit-refuted .icon { color: var(--bad); } .crit-unverified .icon { color: var(--warn); }
.tag { font-size: 12px; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border); white-space: nowrap; }
.tag-proven { color: var(--ok); border-color: var(--ok); }
.tag-judged { color: var(--warn); border-color: var(--warn); }
.dur { color: var(--muted); font-size: 12px; width: 44px; text-align: right; flex: none; }
.crit-body { padding: 0 2px 12px 30px; }
.diff { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 14px; }
.diff th, .diff td { text-align: left; border: 1px solid var(--border); padding: 6px 8px; vertical-align: top; overflow-wrap: anywhere; }
.diff th { color: var(--muted); font-weight: 600; font-size: 12px; text-transform: uppercase; }
figure { margin: 10px 0 0; }
figure img { max-width: 100%; border: 1px solid var(--border); border-radius: 8px; display: block; }
.errors { margin: 4px 0; padding-left: 20px; }
.ok { color: var(--ok); } .bad { color: var(--bad); } .warn { color: var(--warn); } .muted { color: var(--muted); }
.log { max-height: 360px; overflow-y: auto; }
footer { margin-top: 24px; color: var(--muted); font-size: 13px; }
@media (max-width: 560px) {
  .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .crit-body { padding-left: 4px; }
  .dur { display: none; }
}
"""
