"""The nodes of the loop. Each does one thing and returns the part of the state it changed.

A node may be run again from its start: when a run is resumed after its
process died, and (for the two that wait for a person) when the answer
arrives. So a node writes to the state only by returning, and the work tree
is reset to the last snapshot before a resumed node runs.

Who decides what:

* ``intent``, ``plan``, ``triage`` and ``diagnose`` ask a model, when one
  is configured. Without one they do nothing, apply fixed rules, or leave
  the prompt as code wrote it.
* ``baseline``, ``guard_snapshot``, ``score`` and ``finalize`` ask nobody.
  Which earlier checks were already failing, tampering, the score, the revert
  to the best attempt and the final outcome are code.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langgraph.types import interrupt

from contexer.agents.base import AgentTurn
from contexer.appserver import AppStartError, open_app
from contexer.appserver.reset import starting_data
from contexer.config.project import ProjectConfigError, dependency_lookup, load_project_config, prove_notes
from contexer.contract import Contract
from contexer.contract.coverage import observes_nothing
from contexer.contract.models import Unobservable, cannot_observe, unchecked_line, unobservable_line
from contexer.controller.models import Attempt
from contexer.controller.prompts import (
    failure_report,
    implement_prompt,
    masked_for_agent,
    repair_prompt,
    restated_prompt,
    with_brief,
)
from contexer.controller.shared import (
    DEPENDENCY_FILES,
    check_count,
    score,
    sig_label,
    signatures,
    turn_line,
    write_run_evidence,
)
from contexer.crew.diagnoser import DEFAULT_MAX_STEPS as DEFAULT_DIAGNOSER_STEPS
from contexer.crew.diagnoser import brief_section, diagnose
from contexer.crew.intent import DEFAULT_MAX_STEPS as DEFAULT_INTENT_STEPS
from contexer.crew.intent import run_intent
from contexer.crew.planner import DEFAULT_MAX_STEPS as DEFAULT_PLANNER_STEPS
from contexer.crew.planner import plan_task, task_brief_section
from contexer.crew.proofs import PROOF_TIMEOUT
from contexer.crew.proofs import write as write_proof
from contexer.crew.reviewer import (
    DEFAULT_REVIEW_STEPS,
    ReviewNote,
    command_caveats,
    proven_notes,
    review,
    review_repair_prompt,
    settle_proofs,
)
from contexer.crew.transcript import Masker
from contexer.crew.triage import DEFAULT_MAX_STEPS as DEFAULT_TRIAGE_STEPS
from contexer.crew.triage import MOVE_LABELS, AttemptView, Situation, TriageDecision, legal_moves, triage
from contexer.crew.untrusted import quoted_goal
from contexer.evidence.rundir import PROMPT_FILE, RunDir, write_whole
from contexer.gate.decision import decide
from contexer.gate.models import GateDecision
from contexer.gate.session import VerificationSession
from contexer.graph.context import RunContext
from contexer.graph.endings import _outcome
from contexer.graph.facts import (
    BASELINE_DIR,
    _attempts,
    _caveats,
    _check_rows,
    _criteria,
    _dump,
    _failures,
    _others_failing,
    _regressions,
    _saved_checks,
    _stale,
    _tried,
    _used,
    already_failing_line,
    baseline_checks,
    escalation_due,
)
from contexer.graph.routing import settle
from contexer.graph.state import CARRIED_SCORE, UNSCORED, LoopState
from contexer.graph.turn_events import TurnEvents
from contexer.intent.store import IntentSpec
from contexer.llm.chat import model_failed
from contexer.verification.verifier import Verifier

Node = Callable[[LoopState], Awaitable[dict[str, Any]]]
_REVIEW_DIFF_CHARS = 200_000
# A review may ask the coding agent for one more turn on work that passed, and no more.
MAX_REVIEW_REPAIRS = 1


def make_nodes(ctx: RunContext) -> dict[str, Node]:
    """The nodes, bound to one run's live objects."""

    # -- intent: what should be true -----------------------------------------------------

    async def intent(state: LoopState) -> dict[str, Any]:
        correction = (state.get("correction") or "").strip()
        contract_id = state.get("contract_id") or ""
        existing = _stored_contract(ctx, contract_id)
        if existing is not None and not correction:
            return {}  # a contract was given; nothing to draft
        intent_model = ctx.model_for("intent")
        if intent_model is None:
            return {"terminal": "needs_human", "reason": "No model is configured to draft checks from the goal."}

        cannot_sign_in = await _sign_in_problem(ctx)
        if cannot_sign_in:
            return {"terminal": "needs_human", "reason": cannot_sign_in}
        goal = state.get("goal") or (existing.goal if existing else "")
        intent_id = state.get("intent_id") or ""
        stored = ctx.intents.load(intent_id) if intent_id and ctx.intents.exists(intent_id) else ctx.intents.find(goal)
        spec = stored or IntentSpec(id=ctx.intents.id_for(goal), goal=goal.strip())
        known = _saved_checks(existing) if existing is not None else ctx.intents.load_checks(spec.id)
        ctx.event("phase-quiet", "Redrafting the checks for your correction" if correction else "Drafting checks from the goal")
        start_data, data_names = _start_data(ctx)
        result = await run_intent(
            goal,
            intent_model,
            stored=spec,
            existing_checks=known,
            correction=correction or None,
            repo_summary=ctx.repo.format_summary() if ctx.repo is not None else "",
            ui_snapshot=await _ui_snapshot(ctx, goal),
            assume=True,  # questions are not asked mid-run; assumptions are shown with the checks, and can be corrected
            run_dir=ctx.run.path,
            budget=ctx.budget,
            max_steps=_steps(ctx, "intent", DEFAULT_INTENT_STEPS),
            origin=(existing.origin if existing is not None else "") or state.get("goal_origin", ""),
            sources=ctx.sources(state, ("issue",)),
            secrets=ctx.secrets(),
            start_data=start_data,
            data_names=data_names,
        )
        ctx.intents.save(result.spec)
        ctx.intents.save_checks(result.spec.id, result.checks)
        updates: dict[str, Any] = {
            "intent_id": result.spec.id,
            "correction": "",
            "agents": _used(state, "intent", result, _cost(ctx, result)),
        }
        if result.status != "ok":
            ctx.event("strategy", f"The Intent agent did not finish ({result.error or result.status}); the checks are as they were.")
        criteria = _criteria(result.checks, existing)
        # What an earlier draft set aside stays on the list until a check is written for it.
        described = {c.description for c in criteria}
        set_aside = [*(existing.unobservable if existing is not None else []), *result.unobservable]
        unobservable = [Unobservable(description=d) for d in dict.fromkeys(u.description for u in set_aside) if d not in described]
        if unobservable and observes_nothing(c.check for c in criteria):
            # Before approval: a checklist of page loads under these descriptions is not offered to anybody.
            parts = [u.description for u in unobservable]
            updates.update(guard=ctx.recapture_guard(), terminal="needs_human", reason=_no_check_tests_the_goal(ctx, parts, state))
            return updates
        if existing is None and not any(c.check for c in criteria):
            reason = (
                "The Intent agent drafted no check that can be executed, so nothing says what done means. "
                "Write the goal more concretely, or write a contract by hand."
            )
            if result.status == "model_error":
                # The model was never heard from (not running, a wrong address, a refused key): rewriting the goal
                # would change nothing, so the reason names the model and where it is.
                reason = f"No check was drafted, and the goal is not why. {model_failed(intent_model, result.error)}"
            updates.update(guard=ctx.recapture_guard(), terminal="needs_human", reason=reason)
            return updates

        if existing is None:
            contract = Contract(
                id=contract_id or ctx.store.unique_id(goal),
                goal=goal.strip(),
                summary="Drafted by the Intent agent from the goal.",
                criteria=criteria,
                source="llm",
                origin=state.get("goal_origin", ""),
                unchecked=result.unchecked,
                unobservable=unobservable,
            )
        else:
            contract = existing.model_copy(update={"criteria": criteria, "unchecked": result.unchecked, "unobservable": unobservable})
        if existing is None or contract.content_hash() != existing.content_hash():
            ctx.store.save(contract)  # a changed contract is not approved any more: its hash differs
        elif correction:
            ctx.event("strategy", "The correction changed no check; the approved checks stand.")
        if correction:
            updates["corrections"] = [*state.get("corrections", []), correction]
            updates["restate"] = correction
        updates.update(contract_id=contract.id, guard=ctx.recapture_guard())
        return updates

    # -- approve: a person says these checks are what done means ---------------------------

    async def approve(state: LoopState) -> dict[str, Any]:
        contract = _stored_contract(ctx, state["contract_id"])
        if contract is None:
            return {"terminal": "needs_human", "reason": f"Contract '{state['contract_id']}' is not in the project any more."}
        if contract.nothing_tests_the_goal():
            # A contract written by hand, or approved before hollow checks were refused: the same rule, before any turn.
            return {"terminal": "needs_human", "reason": _no_check_tests_the_goal(ctx, contract.unobservable_lines(), state)}
        restate = state.get("restate") or ""
        if contract.status == "approved" and contract.content_hash() == state.get("approved_hash"):
            ctx.contract = contract
            if not restate:
                return {}
            return {"prompt": _job_prompt(ctx, contract, state, restate), "fresh": True, "restate": ""}

        spec = ctx.intents.load(state["intent_id"]) if state.get("intent_id") and ctx.intents.exists(state["intent_id"]) else None
        answer = interrupt(
            {
                "kind": "approve",
                "contract_id": contract.id,
                "goal": contract.goal,
                "checks": contract.describe_lines(),
                "assumptions": list(spec.assumptions) if spec else [],
                # What the goal states in quotes and no check expects; code compared the two texts.
                "unchecked": contract.unchecked_lines(),
                # Parts of the goal that are not checks: a check drafted for each observed nothing of it.
                "not_checked": contract.unobservable_lines(),
                # Said when nothing could be started: these checks were drafted from the goal alone.
                "no_app": _no_app_note(ctx),
                "source": contract.source,
                # True when checks that were approved before have changed since.
                "changed": bool(state.get("approved_hash") or state.get("corrections")),
            }
        )
        answer = answer if isinstance(answer, dict) else {}
        typed = str(answer.get("correction") or "").strip()
        if typed:
            return {"correction": typed}
        if answer.get("approve") is not True:
            return {"terminal": "needs_human", "reason": "The checks were not approved, so nothing was built against them."}

        approved = ctx.store.approve(contract.id, by=str(answer.get("by") or "") or None)
        ctx.contract = approved
        ctx.event("approved", f"Approved {approved.id}")
        updates: dict[str, Any] = {"approved_hash": approved.content_hash(), "guard": ctx.recapture_guard(), "restate": ""}
        updates["prompt"] = _job_prompt(ctx, approved, state, restate)
        if state.get("n", 0) == 0:
            return updates
        # The checks changed after work began. Scores under the old checks say nothing about the new ones:
        # the files that are there stay the fallback, and any attempt that runs under the new checks beats it.
        current = state.get("current")
        held = next((int(n) for n, snap in state.get("snapshots", {}).items() if snap == current and int(n) > 0), None)
        updates.update(
            fresh=True,
            best=held,
            best_score=CARRIED_SCORE if held is not None else UNSCORED,
            last_signatures=[],
            stalled=0,  # repairs that did not help under the old checks say nothing about the model under these
            # A pass under the old checks is not a pass under these. The review's set-aside pass is dropped
            # with it, or a later attempt that fails the new checks would be undone back to "passed".
            review_passed=None,
            accepted=None,
            review_repairs=0,
            review_proofs=[],
        )
        return updates

    # -- plan: a brief for the first turn, from reading the project -------------------------

    async def plan(state: LoopState) -> dict[str, Any]:
        planner_model = ctx.model_for("planner")
        if not ctx.settings.plan or planner_model is None or (ctx.budget is not None and ctx.budget.exhausted()):
            return {}  # the instruction goes out as code wrote it
        approved = state.get("approved_hash") or ""
        updates: dict[str, Any] = {}
        if state.get("planned") == approved:
            # A correction that changed no check came back here: the brief for these checks is already paid for.
            brief = state.get("brief", "")
        else:
            cannot_sign_in = await _sign_in_problem(ctx)  # before a model is paid for a run that cannot check anything
            if cannot_sign_in:
                return {"terminal": "needs_human", "reason": cannot_sign_in}
            ctx.event("phase-quiet", "Reading the project to plan the work")
            found = await plan_task(
                _contract(ctx),
                planner_model,
                ctx.project,
                others=ctx.others,
                repo_summary=ctx.repo.format_summary() if ctx.repo is not None else "",
                sources=ctx.sources(state),
                run_dir=ctx.run.path,
                budget=ctx.budget,
                max_steps=_steps(ctx, "planner", DEFAULT_PLANNER_STEPS),
                secrets=ctx.secrets(),
            )
            if found.status != "ok":
                ctx.event("strategy", f"The Planner did not finish ({found.error or found.status}); the instruction is sent without a brief.")
            brief = task_brief_section(found.brief)
            updates.update(
                planned=approved,
                brief=brief,
                agents=_used(state, "planner", found, _cost(ctx, found)),
            )
        if brief and not state["prompt"].endswith(brief):
            updates["prompt"] = with_brief(state["prompt"], brief)
        return updates

    # -- baseline: which earlier checks hold on the project as it was found -------------------

    async def baseline(state: LoopState) -> dict[str, Any]:
        if state.get("baseline") is not None or not ctx.others:
            return {}  # taken once in a run; with no earlier contract there is nothing to replay
        cannot_sign_in = await _sign_in_problem(ctx)
        if cannot_sign_in:
            return {"terminal": "needs_human", "reason": cannot_sign_in}
        count = check_count(ctx.others)
        ctx.event(
            "phase-quiet",
            f"Replaying {count} earlier check{'' if count == 1 else 's'} on the project as it is, before the first turn",
        )
        passed: list[str] = []
        failing: list[str] = []
        warning = ""
        ran = False
        if _start_app(ctx, []) is None and ctx.app is not None:
            path = ctx.run.path / BASELINE_DIR
            path.mkdir(parents=True, exist_ok=True)
            folder = RunDir(run_id=f"{ctx.run.run_id}/{BASELINE_DIR}", path=path)
            session = VerificationSession(ctx.project, folder, verifier=Verifier(llm_provider=None, runner=ctx.runner))
            result = await session.verify(ctx.app, ctx.others, judged_policy=ctx.settings.judged_policy)
            write_whole(path / "run-result.json", result.model_dump_json())  # what the baseline is read from, kept
            ran = bool(result.contracts)  # none when the page did not load or the sign-in failed
            passed, failing = baseline_checks(result)
            warning = already_failing_line(result)  # which checks, and why: the reason is not left in the file
        if not ran:
            ctx.event(
                "strategy",
                "The earlier checks could not be replayed before the first turn (the app does not start or load yet), "
                "so nothing says which of them were already failing. Every earlier check that fails counts against this change.",
            )
        elif failing:
            ctx.event("strategy", warning, stale=len(failing))
        return {"baseline": {"ran": ran, "passed": passed, "failing": failing}, "elapsed": ctx.elapsed()}

    # -- coder_turn: the coding agent edits files --------------------------------------------

    async def coder_turn(state: LoopState) -> dict[str, Any]:
        correction = ctx.take_correction()
        if correction:
            return {"correction": correction}
        if ctx.elapsed() > ctx.settings.wall_clock:
            return {"terminal": "timed_out", "reason": "Wall-clock budget used up."}
        if state.get("n", 0) == 0:  # before the first turn is paid for
            cannot_sign_in = await _sign_in_problem(ctx)
            if cannot_sign_in:
                return {"terminal": "needs_human", "reason": cannot_sign_in}
        cost = state.get("cost_usd", 0.0)
        remaining = None
        if ctx.settings.budget_usd is not None:
            remaining = ctx.settings.budget_usd - cost
            if remaining <= 0:
                return {"terminal": "budget_exhausted", "reason": "Spending budget used up."}
        # The one budget for the whole run: what this agent and Contexer's own agents have spent together.
        used_up = ctx.spent(cost)
        if used_up:
            return {"terminal": "budget_exhausted", "reason": f"Stopped: {used_up}."}
        total_left = ctx.budget.total_left() if ctx.budget is not None else None
        if total_left is not None:
            remaining = total_left if remaining is None else min(remaining, total_left)

        n = state.get("n", 0) + 1
        fresh = state.get("fresh", True)
        doing = "implementing" if n == 1 else "repairing"
        coder = ctx.coder(state, n)  # the second model's agent, from the attempt the run switched at
        _announce_checks(ctx)
        ctx.detail("attempt-start", n=n, doing=doing, fresh=bool(fresh and n > 1), agent=coder.describe(), model=coder.model)
        ctx.event("phase", f"Attempt {n}: {doing}{' (fresh session)' if fresh and n > 1 else ''} with {coder.describe()}")
        # Every prompt to the coding agent passes here: the first instruction, a repair, a restated job. What is
        # sent is masked, and the same text is kept as evidence in the run folder (never in a snapshot or a hand-off).
        sent = masked_for_agent(state["prompt"], ctx.secrets())
        write_whole(ctx.attempt_dir(n).path / PROMPT_FILE, sent)
        # What the agent does, says and uses while it works is passed on as events, and so is its silence.
        told = TurnEvents(ctx, coder)
        quiet = asyncio.create_task(told.say_when_quiet())
        try:
            turn = await coder.run_turn(
                ctx.project,
                sent,
                session_id=None if fresh else state.get("session_id"),
                timeout=ctx.settings.turn_timeout,
                budget_usd=remaining,
                on_progress=told.watcher,
                silence_timeout=ctx.settings.silence_timeout,
            )
        finally:
            quiet.cancel()
        ctx.spent(cost + (turn.cost_usd or 0.0))  # so the agents that run next see it
        return {
            "n": n,
            "turn": turn.model_dump(mode="json"),
            "session_id": turn.session_id or state.get("session_id"),
            "cost_usd": cost + (turn.cost_usd or 0.0),
        }

    # -- guard_snapshot: keep what the agent did, and check it left "done" alone -----------

    async def guard_snapshot(state: LoopState) -> dict[str, Any]:
        assert ctx.guard is not None
        n = state["n"]
        turn = AgentTurn.model_validate(state.get("turn"))
        tampered = ctx.guard.restore_if_changed()
        snapshot = ctx.shadow.snapshot(f"{ctx.run.run_id}/{n}", f"attempt {n}")
        changed = ctx.shadow.changed_paths(state["current"], snapshot)
        attempt = Attempt(
            n=n,
            kind="implement" if n == 1 else "repair",
            fresh_session=state.get("fresh", True),
            model=ctx.coder(state, n).model,
            agent=turn,
            snapshot=snapshot,
            changed_files=changed,
            outcome="error",
            score=-(10**6),
        )
        ctx.event(
            "agent-done",
            turn_line(turn, changed),
            n=n,
            status=turn.status,
            # Why it did not complete, for the screen; the run knows its secrets and takes them out.
            error=Masker(ctx.secrets()).text(turn.error) if turn.error and not turn.ok else None,
            seconds=round(turn.duration_seconds, 1),
            cost_usd=turn.cost_usd,
            files=len(changed),
            spent_usd=state.get("cost_usd", 0.0),
            tool_calls=turn.tool_calls,
            tokens=turn.tokens,
        )
        if (turn.status == "timeout" or turn.stopped_early) and changed:
            # The adapter says so (AgentTurn.status, or stopped_early for a turn ended for another reason). The
            # files are checked as they are; a pass on them is still a pass, and the end of the run says the
            # agent never said it was done (facts.py: _caveats).
            stopped = (
                f"because {turn.stopped_early}" if turn.stopped_early
                else f"at its time limit ({ctx.settings.turn_timeout:g} s)"
            )  # fmt: skip
            ctx.event(
                "strategy",
                f"The coding agent was stopped {stopped} before it said it was done. "
                "The checks are replayed on the files as it left them.",
            )
        updates: dict[str, Any] = {
            "snapshots": {**state.get("snapshots", {}), str(n): snapshot},
            "current": snapshot,
            "changed": changed,
            "reverted_from": None,
            "elapsed": ctx.elapsed(),
        }
        if tampered:
            attempt.note = f"Agent modified what defines done (contracts, intent or contexer.toml): {', '.join(tampered)} (restored)."
            updates.update(terminal="tampered", reason=attempt.note)
        elif not turn.ok and not changed and state.get("review_passed") is not None:
            # The turn a review asked for did not happen. The work it was asked on had passed, and still stands.
            accepted = state.get("review_passed")
            attempt.note = f"The repair the review asked for did not complete ({turn.error or turn.status}); attempt {accepted} stands."
            ctx.event("strategy", attempt.note)
            updates.update(
                accepted=accepted,
                reviewed=n,
                terminal="succeeded",
                reason=f"Every check proven in the browser (attempt {accepted}).",
            )
        elif not turn.ok and not changed:
            attempt.note = turn.error or turn.status
            updates.update(
                terminal="budget_exhausted" if turn.status == "budget_exceeded" else "agent_error",
                reason=f"The coding agent did not complete: {attempt.note}",
            )
        updates["attempts"] = [*state.get("attempts", []), attempt.model_dump(mode="json")]
        return updates

    # -- ensure_app: the app runs the files as they are now ---------------------------------

    async def ensure_app(state: LoopState) -> dict[str, Any]:
        return {"app_error": _start_app(ctx, state.get("changed", []))}

    # -- test: replay every approved check in a browser ---------------------------------------

    async def test(state: LoopState) -> dict[str, Any]:
        n = state["n"]
        contracts = _contracts(ctx)
        folder = ctx.attempt_dir(n)
        error = state.get("app_error")
        if error is None and ctx.app is None:
            # A run resumed at this step: the process that started the app is gone.
            error = _start_app(ctx, [])
        if error is None and ctx.app is not None:
            ctx.event("phase", f"Attempt {n}: proving {check_count(contracts)} checks in Chromium", n=n, proving=check_count(contracts))
            session = VerificationSession(ctx.project, folder, verifier=Verifier(llm_provider=None, runner=ctx.runner))
            result = await session.verify(ctx.app, contracts, judged_policy=ctx.settings.judged_policy)
            stale = _stale(ctx, state)
            if stale and result.contracts:
                # The same verdicts, decided again with what the baseline showed: a check that already
                # failed before the first turn is listed, and does not count against this change.
                result.decision = decide(
                    result.contracts,
                    require_approval=result.require_approval,
                    judged_policy=ctx.settings.judged_policy,
                    stale=stale,
                )
            result.decision.regressions = _regressions(state, result)
        else:
            session = VerificationSession(ctx.project, folder)
            decision = GateDecision(outcome="error", reasons=[f"App did not start: {error}"])
            result = session.result(ctx.app, [], decision, error=error)
            if not result.server_log_tail and error:
                result.server_log_tail = error
        ctx.save_result(n, result)
        attempts = _attempts(state)
        attempts[-1].result_dir = str(folder.path)
        return {"attempts": _dump(attempts)}

    # -- score: is it done, is it the best so far, is it worse ---------------------------------

    async def score_attempt(state: LoopState) -> dict[str, Any]:
        n = state["n"]
        contract = _contract(ctx)
        result = ctx.result(n)
        assert result is not None
        attempts = _attempts(state)
        attempt = attempts[-1]
        attempt.outcome = result.decision.outcome
        attempt.verified, attempt.refuted, attempt.unverified = (
            result.decision.verified,
            result.decision.refuted,
            result.decision.unverified,
        )
        attempt.score = score(result, contract.id)
        sigs = signatures(result)
        attempt.signatures = sorted(sigs)
        ctx.event(
            "verdict",
            f"Attempt {n}: {result.decision.headline()}",
            n=n,
            outcome=result.decision.outcome,
            verified=result.decision.verified,
            refuted=result.decision.refuted,
            unverified=result.decision.unverified,
            checks=_check_rows(result, contract.id),
            others_failing=_others_failing(result, contract.id),
            stale=len(result.decision.stale),
            regressions=[{"check": label, "attempt": broke} for label, broke in result.decision.regressions.items()],
        )
        updates: dict[str, Any] = {"elapsed": ctx.elapsed()}

        if result.decision.outcome == "pass":
            updates.update(attempts=_dump(attempts), best=n, terminal="succeeded", reason="Every check proven in the browser.")
            return updates

        snapshots = state.get("snapshots", {})
        accepted = state.get("review_passed")
        if accepted is not None and str(accepted) in snapshots:
            # This attempt was the repair a review asked for, on work that had already passed. It broke a
            # check, so it is undone: a review can ask for more, it cannot take a pass away.
            ctx.shadow.restore(snapshots[str(accepted)])
            attempt.reverted_to = accepted
            attempt.note = f"The repair the review asked for broke a check; went back to attempt {accepted}, which passed."
            ctx.event("revert", attempt.note)
            _restart_if_dependencies_changed(ctx, snapshots[str(n)], snapshots[str(accepted)])
            updates.update(
                attempts=_dump(attempts),
                best=accepted,
                accepted=accepted,
                reviewed=n,  # what the review found on that attempt still stands; it is not read again
                current=snapshots[str(accepted)],
                reverted_from=accepted,
                terminal="succeeded",
                reason=f"Every check proven in the browser (attempt {accepted}). A repair the review asked for was undone.",
            )
            return updates
        best, best_score = state.get("best"), state.get("best_score", UNSCORED)
        current = state["current"]
        reverted_from: int | None = None
        usable = result.decision.outcome != "error"  # an app that does not start is never kept
        # Repairs in a row that did not raise the best score: what the switch to a second model is decided on.
        stalled = state.get("stalled", 0) + 1 if n > 1 else 0
        if usable and attempt.score > best_score:
            best, best_score = n, attempt.score
            stalled = 0
        elif best is not None and attempt.score < best_score:
            ctx.shadow.restore(snapshots[str(best)])
            attempt.reverted_to = best
            reverted_from = best
            attempt.note = f"Scored lower than attempt {best}; reverted to it."
            ctx.event("revert", attempt.note)
            _restart_if_dependencies_changed(ctx, snapshots[str(n)], snapshots[str(best)])
            current = snapshots[str(best)]

        repeated = sorted({sig_label(s) for s in sigs & set(state.get("last_signatures", []))})
        updates.update(
            attempts=_dump(attempts),
            best=best,
            best_score=best_score,
            current=current,
            reverted_from=reverted_from,
            repeats={**state.get("repeats", {}), str(n): repeated},
            last_signatures=sorted(sigs),
            stalled=stalled,
        )
        if n > ctx.settings.max_repair_rounds:
            only_unverified = result.decision.refuted == 0 and result.decision.outcome == "needs_action"
            updates.update(
                terminal="needs_human" if only_unverified or state.get("app_error") else "failed_checks",
                reason=f"Not all checks passed after {ctx.settings.max_repair_rounds} repair round(s). "
                + "; ".join(result.decision.reasons[:3]),
            )
        return updates

    # -- review: the diff of a passing attempt is read before the run ends --------------------------

    async def review_node(state: LoopState) -> dict[str, Any]:
        n = state["n"]
        updates: dict[str, Any] = {"reviewed": n}
        if not ctx.settings.review:
            return updates
        snapshots = state["snapshots"]
        passed = snapshots[str(n)]
        contract = _contract(ctx)
        ctx.event("phase-quiet", "Reading the change before it is handed over")
        found = await review(
            ctx.shadow.diff(snapshots["0"], passed, max_chars=_REVIEW_DIFF_CHARS),
            ctx.project,
            ctx.model_for("reviewer"),
            intent=quoted_goal(contract.goal, contract.origin),
            checks=[c.description for c in contract.criteria],
            sources=ctx.sources(state) if ctx.model_for("reviewer") is not None else (),
            # Where the work was said to be: the files named here are the ones the change was expected to touch.
            plan="\n".join([state.get("brief", ""), *(" ".join(lead.values()) for lead in state.get("leads", {}).values())]),
            dependency_lookup=dependency_lookup(ctx.project),
            prove=prove_notes(ctx.project),
            command_timeout=ctx.settings.command_timeout,
            run_dir=ctx.run.path,
            budget=ctx.budget,
            max_steps=_steps(ctx, "reviewer", DEFAULT_REVIEW_STEPS),
            secrets=ctx.secrets(),
        )
        # A project command may write files (a formatter, a snapshot test). What passed is the snapshot.
        if ctx.shadow.changed_paths(passed, ctx.shadow.snapshot()):
            ctx.shadow.restore(passed)
        # The repair this review follows was asked for on a test a model wrote. The same test is run again:
        # kept in the project when it passes now, dropped when it does not (crew/reviewer.py: settle_proofs).
        earlier = [ReviewNote.model_validate(note) for note in state.get("review_proofs", [])]
        if earlier:
            updates["review_proofs"] = []
            settled, kept = settle_proofs(earlier, ctx.project, min(ctx.settings.command_timeout, PROOF_TIMEOUT))
            ctx.shadow.restore(passed)  # what a test run wrote, and every test that is not kept
            for note in settled:
                if note.proof is not None and note.proof.status == "kept":
                    write_proof(ctx.project, note.proof)
            if kept:
                # A test file is added to what passed. The checks were proven without it, and it is no part
                # of the app; it is in the hand-over, named as a model's.
                passed = ctx.shadow.snapshot(f"{ctx.run.run_id}/{n}", f"attempt {n}")
                attempts = _attempts(state)
                attempts[-1].snapshot = passed
                attempts[-1].changed_files = sorted({*attempts[-1].changed_files, *kept})
                updates.update(snapshots={**snapshots, str(n): passed}, current=passed, attempts=_dump(attempts))
                ctx.event("strategy", f"Kept {len(kept)} test(s) a model wrote for the review's notes: failing before the repair, passing after it ({', '.join(kept)}).")
            open_still = [note for note in settled if note.proof is not None and note.proof.status != "kept"]
            if open_still:
                ctx.event("strategy", f"{len(open_still)} test(s) a model wrote for the review's notes still fail after the repair; the note(s) stay open and the test(s) are dropped.")
            found.notes = [*found.notes, *settled]
        if found.status != "scan_only":
            updates["agents"] = _used(state, "reviewer", found, _cost(ctx, found))
            if found.status != "ok":
                ctx.event("strategy", f"The Reviewer did not finish ({found.error or found.status}); the notes are what a program found.")
        updates["review"] = [note.model_dump(mode="json") for note in found.notes]
        # Kept, not only shown to the Reviewer: how each of the project's commands ended. What it printed stays
        # out (a failing or unfinished command's last lines are in its note); for one that was not run it is why.
        updates["review_commands"] = [
            ran.model_dump(mode="json", exclude=set() if ran.status == "not_run" else {"output_tail"}) for ran in found.commands
        ]
        for unknown in command_caveats(found.commands):
            ctx.event("strategy", unknown)  # said when it happens; the last line of the run says it again
        to_fix = found.blocking
        if found.notes:
            ctx.event(
                "review",
                f"Review: {len(found.notes)} note(s), {len(to_fix)} to fix",
                notes=len(found.notes),
                to_fix=len(to_fix),
                high=sum(1 for note in found.notes if note.severity == "high"),
            )

        budget_left = ctx.settings.budget_usd is None or ctx.settings.budget_usd - state.get("cost_usd", 0.0) > 0
        if (
            to_fix
            and state.get("review_repairs", 0) < MAX_REVIEW_REPAIRS
            and n <= ctx.settings.max_repair_rounds
            and budget_left
            and ctx.elapsed() < ctx.settings.wall_clock
        ):
            # Not a failure: the pass is set aside for one turn, and comes back if that turn breaks anything.
            updates.update(
                terminal="",
                reason="",
                review_repairs=state.get("review_repairs", 0) + 1,
                review_passed=n,
                review_proofs=[note.model_dump(mode="json") for note in proven_notes(found.notes)],
                prompt=review_repair_prompt(found.notes),
                fresh=not state.get("session_id"),
            )
        return updates

    # -- triage: what next ------------------------------------------------------------------------

    async def triage_node(state: LoopState) -> dict[str, Any]:
        correction = ctx.take_correction()
        if correction:
            return {"correction": correction, "move": ""}
        n = state["n"]
        situation = _situation(ctx, state)
        switch = _switch_models(ctx, state, situation)
        decision = switch or await triage(
            situation,
            ctx.model_for("triage"),
            run_dir=ctx.run.path,
            budget=ctx.budget,
            secrets=ctx.secrets(),
            max_steps=_steps(ctx, "triage", DEFAULT_TRIAGE_STEPS),
        )
        updates: dict[str, Any] = {
            "move": decision.move,
            "decisions": [*state.get("decisions", []), decision.model_dump(mode="json")],
        }
        if switch is not None:
            updates["escalated_at"] = n + 1
        if decision.source == "model" or decision.rejected:
            updates["agents"] = _used(state, "triage", decision, _cost(ctx, decision))
        if decision.rejected:
            ctx.event("strategy", decision.rejected)
        if decision.source == "model":
            ctx.event("strategy", f"Triage: {MOVE_LABELS[decision.move]}. {decision.reason}", move=decision.move, source="model", n=n)
        elif decision.move != "repair_same_session":
            ctx.event("strategy", decision.reason, move=decision.move, source="rules", n=n)
        else:
            ctx.detail("strategy", move=decision.move, source="rules", n=n)

        if decision.move == "stop":
            result = ctx.result(n)
            only_unverified = result is not None and result.decision.refuted == 0 and result.decision.outcome == "needs_action"
            updates.update(
                terminal="needs_human" if only_unverified or state.get("app_error") else "failed_checks",
                reason=f"Stopped after attempt {n}: {decision.reason}",
            )
            # Out of money is its own ending: the work may be fine, there is nothing left to pay for the next turn.
            used_up = ctx.spent(state.get("cost_usd", 0.0))
            if used_up:
                updates.update(terminal="budget_exhausted", reason=f"Stopped after attempt {n}: {used_up}.")
        elif decision.move == "rollback_and_retry":
            best = state.get("best")
            snapshots = state.get("snapshots", {})
            if best is not None and str(best) in snapshots:  # legal_moves guarantees it; a missing snapshot must not crash a run
                ctx.shadow.restore(snapshots[str(best)])
                attempts = _attempts(state)
                attempts[-1].reverted_to = best
                attempts[-1].note = f"No better than attempt {best}; Triage went back to it."
                ctx.event("revert", attempts[-1].note)
                _restart_if_dependencies_changed(ctx, snapshots[str(n)], snapshots[str(best)])
                updates.update(attempts=_dump(attempts), current=snapshots[str(best)], reverted_from=best)
        if decision.move in ("fresh_approach", "rollback_and_retry"):
            updates["fresh"] = True
        elif decision.move == "repair_same_session":
            updates["fresh"] = False
        return updates

    # -- ask_user: the run waits for a person ---------------------------------------------------

    async def ask_user(state: LoopState) -> dict[str, Any]:
        n = state["n"]
        decisions = state.get("decisions", [])
        result = ctx.result(n)
        answer = interrupt(
            {
                "kind": "ask",
                "attempt": n,
                "question": decisions[-1]["reason"] if decisions else "",
                "failing": sorted({sig_label(s) for s in signatures(result)}) if result is not None else [],
            }
        )
        answer = answer if isinstance(answer, dict) else {}
        asked = state.get("asked", 0) + 1
        typed = str(answer.get("correction") or "").strip()
        if typed and ctx.model_for("intent") is not None:
            return {"correction": typed, "asked": asked}
        if answer.get("stop"):
            return {"asked": asked, "terminal": "needs_human", "reason": f"Stopped at your request after attempt {n}."}
        # The person answered; how the repair continues is the rules' call (they were just asked once).
        repeated = state.get("repeats", {}).get(str(n), [])
        fresh = bool(repeated) or state.get("reverted_from") is not None or not state.get("session_id")
        return {"asked": asked, "answer": str(answer.get("answer") or typed).strip(), "fresh": fresh}

    # -- diagnose: write the repair prompt ---------------------------------------------------------

    async def diagnose_node(state: LoopState) -> dict[str, Any]:
        n = state["n"]
        contract = _contract(ctx)
        result = ctx.result(n)
        assert result is not None
        best, reverted_from = state.get("best"), state.get("reverted_from")
        # After a revert the files are the best attempt's, so its failures are the ones to fix.
        shown = (ctx.result(best) if reverted_from is not None else None) or result
        app_error = state.get("app_error")
        prompt = repair_prompt(
            contract,
            shown,
            repeated=state.get("repeats", {}).get(str(n), []),
            reverted_from=reverted_from,
            app_error=app_error,
            fresh_session=state.get("fresh", False),
            others=ctx.others,
            # The second model starts where the first did: with the Planner's brief after the instruction.
            brief=state.get("brief", "") if state.get("escalated_at") == n + 1 else "",
        )
        updates: dict[str, Any] = {}
        failures = _failures(shown)
        diagnoser_model = ctx.model_for("diagnoser")
        if diagnoser_model is not None and failures and not app_error and not (ctx.budget is not None and ctx.budget.exhausted()):
            ctx.event("phase-quiet", "Reading the code for the cause")
            found = await diagnose(
                failures,
                diagnoser_model,
                ctx.project,
                intent=quoted_goal(contract.goal, contract.origin),
                diff=ctx.shadow.diff(state["snapshots"]["0"], state["current"]),  # the Diagnoser cuts it, by what failed
                server_log=shown.server_log_tail,
                tried=_tried(state),
                run_dir=ctx.run.path,
                budget=ctx.budget,
                max_steps=_steps(ctx, "diagnoser", DEFAULT_DIAGNOSER_STEPS),
                secrets=ctx.secrets(),
            )
            updates["agents"] = _used(state, "diagnoser", found, _cost(ctx, found))
            if found.status != "ok":
                ctx.event("strategy", f"The Diagnoser did not finish ({found.error or found.status}); the repair prompt holds what the browser saw, without a cause.")
            section = brief_section(found.brief)
            if section and found.brief is not None:
                prompt += "\n\n" + section
                # Kept for the next diagnosis: what the coding agent was told after this attempt.
                lead = {"cause": found.brief.cause, "instruction": found.brief.instruction}
                updates["leads"] = {**state.get("leads", {}), str(n): lead}
        answer = (state.get("answer") or "").strip()
        if answer:
            prompt += "\n\nThe person you are working for was asked about these failures and answered:\n" + answer
        updates.update(prompt=prompt, answer="")
        return updates

    # -- finalize: leave the best state, and say what happened ------------------------------------

    async def finalize(state: LoopState) -> dict[str, Any]:
        snapshots = state.get("snapshots", {})
        baseline = snapshots["0"]
        attempts = _attempts(state)
        best = state.get("best")
        final_n = attempts[-1].n if attempts else 0
        # The one outcome nobody may assert: it is recomputed from the checks that were replayed.
        # The attempt that must have passed: the last one, or the one that stands after a review's repair was undone.
        accepted = state.get("accepted")
        proven = accepted if accepted is not None and accepted == best else (best if best == final_n else None)
        terminal, reason = settle(state.get("terminal") or "", state.get("reason") or "", _gate(ctx, proven, _stale(ctx, state)))
        # A run with an earlier check that was failing before it never reads as fully clean, whatever it ends as.
        left = ctx.result(best) if best is not None else ctx.result(final_n)
        already_failing = left.decision.stale_line() if left is not None else ""
        if already_failing:
            reason = f"{reason.replace('Every check proven', 'Every other check proven', 1)} {already_failing}".strip()
        # "Every check proven" is about the checks. What the goal states and no check expects is said next to it.
        left_out = [u.sentence for u in ctx.contract.still_unchecked()] if ctx.contract is not None else []
        if left_out and terminal == "succeeded":
            reason = f"{reason} {unchecked_line(len(left_out))}".strip()
        # The same for the parts of the goal that were never checks, because nothing in the app shows them.
        not_shown = ctx.contract.unobservable_lines() if ctx.contract is not None else []
        if not_shown and terminal == "succeeded":
            reason = f"{reason} {unobservable_line(len(not_shown))}".strip()
        # Every check was proven, and nothing more: what the run does not know is said in the same line.
        caveats = _caveats(state, attempts, best, ctx.settings.turn_timeout) if terminal == "succeeded" else []
        if caveats:
            reason = f"{reason} {' '.join(caveats)}".strip()

        # Leave the project in the best state that was reached, and never worse than it was found.
        if terminal == "tampered":
            ctx.shadow.restore(snapshots[str(best if best is not None else 0)])
        elif terminal != "succeeded" and best is not None and (best != final_n or state.get("current") != snapshots[str(best)]):
            ctx.shadow.restore(snapshots[str(best)])
            if best != final_n:
                ctx.event("revert", f"Restored attempt {best}, the best one reached.")
        elif terminal != "succeeded" and best is None and final_n > 0:
            ctx.shadow.restore(baseline)
            ctx.event("revert", "No attempt produced a working app; restored the project as it was.")
        if ctx.pending_correction:
            ctx.event("strategy", "The run ended before the correction could be applied.")
        # The guard looked after each turn. The app's own code ran after that (its server, its install scripts, the
        # review's commands) and could have rewritten what defines done; whatever it changed is put back now.
        late = ctx.guard.restore_if_changed() if ctx.guard is not None else []
        if late:
            ctx.event("strategy", f"Files that define done were changed after the agent's turn and were put back: {', '.join(late)}")
            reason = f"{reason} Files that define done were changed while the app ran and were put back: {', '.join(late)}.".strip()

        end = snapshots.get(str(best), baseline) if best is not None else ctx.shadow.snapshot()
        outcome = _outcome(ctx, state, attempts)
        outcome.terminal, outcome.reason = terminal, reason  # type: ignore[assignment]
        outcome.caveats = caveats
        outcome.best_attempt = best
        outcome.approved_hash = state.get("approved_hash") or ""
        outcome.unchecked = left_out
        outcome.unobservable = not_shown
        outcome.final = left
        if left is not None:
            outcome.stale, outcome.regressions = list(left.decision.stale), dict(left.decision.regressions)
        outcome.diff = ctx.shadow.diff(baseline, end)
        outcome.changed_files = ctx.shadow.changed_paths(baseline, end)
        outcome.duration_seconds = ctx.elapsed()
        write_run_evidence(ctx.project, outcome, ctx.run)
        ctx.outcome = outcome
        ctx.detail(
            "end",
            run_id=outcome.run_id,
            terminal=terminal,
            reason=reason,
            attempts=len(attempts),
            best_attempt=best,
            cost_usd=outcome.cost_usd,
            crew_cost_usd=outcome.crew_cost_usd,
            seconds=round(outcome.duration_seconds, 1),
            review_notes=len(outcome.review),
            caveats=caveats,
        )
        return {"terminal": terminal, "reason": reason, "elapsed": outcome.duration_seconds}

    nodes: dict[str, Node] = {
        "intent": intent,
        "approve": approve,
        "plan": plan,
        "baseline": baseline,
        "coder_turn": coder_turn,
        "guard_snapshot": guard_snapshot,
        "ensure_app": ensure_app,
        "test": test,
        "score": score_attempt,
        "review": review_node,
        "triage": triage_node,
        "ask_user": ask_user,
        "diagnose": diagnose_node,
        "finalize": finalize,
    }
    return {name: _mirrored(ctx, node) for name, node in nodes.items()}


def _mirrored(ctx: RunContext, node: Node) -> Node:
    """Keep a copy of the state as each node leaves it: a stopped run is reported from that copy."""

    async def run(state: LoopState) -> dict[str, Any]:
        ctx.mirror = dict(state)
        updates = await node(state)
        ctx.mirror.update(updates)
        return updates

    run.__name__ = node.__name__
    return run


# -- helpers ----------------------------------------------------------------------------------------------


def _start_app(ctx: RunContext, changed: list[str]) -> str | None:
    """Start the app, or refresh it for the files that changed. Returns why it did not start, or None."""
    try:
        if ctx.app is None:
            ctx.app = ctx.stack.enter_context(
                open_app(
                    ctx.project,
                    ctx.url,
                    repo_context=ctx.repo,
                    log_path=ctx.run.server_log,
                    on_status=lambda m: ctx.event("app", m),
                )
            )
        elif ctx.app.server is not None and DEPENDENCY_FILES & {Path(p).name for p in changed}:
            ctx.event("app", "Dependencies changed; reinstalling and restarting the dev server")
            ctx.app.url = ctx.app.server.restart(install=True)
        else:
            ctx.app.ensure_running()
    except AppStartError as exc:
        ctx.event("app", f"The app did not start: {exc}")
        ctx.app_error = str(exc)
        return f"{exc}\n{exc.log_tail}".strip()
    except Exception as exc:  # restart failures (DevServerError) carry the install/server log
        ctx.event("app", f"The app did not restart: {exc}")
        return f"{exc}\n{getattr(exc, 'log_tail', '')}".strip()
    ctx.app_error = ""
    return None


_HOW_TO_START = "say how to start the app with `[app] start` in contexer.toml, or run Contexer in the app's folder"


def _why_no_app(ctx: RunContext) -> str:
    """Why no app runs, in one line, when starting one was tried and failed; '' when one runs or none was tried."""
    lines = ctx.app_error.strip().splitlines() if ctx.app is None else []
    return lines[0].rstrip(".") if lines else ""


def _no_app_note(ctx: RunContext) -> str:
    """What a person approving checks is told when nothing could be started, or ''.

    The run goes on if they approve: the goal may be an app that does not exist yet, which the first coding
    turn creates. Code cannot tell that from Contexer started in the wrong folder, so it is said, not decided.
    """
    why = _why_no_app(ctx)
    if not why:
        return ""
    return (
        f"No app could be started here ({why}), so these checks were drafted from the goal alone and cannot be replayed "
        "until the first coding turn has made an app that starts. If the app exists already, answer n, then "
        f"{_HOW_TO_START}."
    )


def _no_check_tests_the_goal(ctx: RunContext, parts: list[str], state: LoopState) -> str:
    """The reason a run ends with when no check tests its goal, in the form ``_sign_in_problem`` uses.

    Where no app could be started either, it says so and how to start one: checks drafted from the goal
    alone for an app that does not start could not have been replayed.
    """
    then = "Nothing was built and nothing was spent on the coding agent." if state.get("n", 0) == 0 else ""
    why = _why_no_app(ctx)
    if why:
        then = f"{then} No app could be started here either ({why}), so a check drafted from the goal alone could not have been replayed: {_HOW_TO_START}."
    return cannot_observe(parts, then)


_PAGE_IN_GOAL = re.compile(r"(?<![\w:/.])/[a-z][\w.-]*(?:/[\w.-]+)*", re.IGNORECASE)
MAX_GOAL_PAGES = 3


def pages_in_goal(goal: str) -> list[str]:
    """The paths a goal names (``/app/symptoms``), in order, at most three. Not ``and/or``, not a full URL."""
    found: list[str] = []
    for match in _PAGE_IN_GOAL.finditer(goal):
        path = match.group(0).rstrip(".")
        if path not in found:
            found.append(path)
    return found[:MAX_GOAL_PAGES]


async def _sign_in_problem(ctx: RunContext) -> str | None:
    """Why Contexer cannot sign in to the app as it is now, or None. Asked once, before anything is spent.

    A run whose ``[auth]`` steps do not work cannot check anything, and no coding agent can repair that:
    the steps and the test account are the person's. Without ``[auth]``, or when nothing runs yet, there
    is nothing to ask.
    """
    if ctx.signed_in_checked:
        return None
    ctx.signed_in_checked = True
    session = VerificationSession(ctx.project, ctx.run)
    if session.auth is None or _start_app(ctx, []) is not None or ctx.app is None:
        return None
    await session.signed_in_state(ctx.app)
    if session.sign_in_error is None:
        return None
    return (
        f"Could not sign in with the [auth] flow in contexer.toml: {session.sign_in_error}. Nothing was built and "
        "nothing was spent on the coding agent. Fix the [auth] steps or the test account, then run again "
        "(what the browser showed: sign-in.jpg in the run folder)."
    )


async def _ui_snapshot(ctx: RunContext, goal: str = "") -> str:
    """What the app shows now: its roles, labels, placeholders and test ids. Empty when it does not run yet.

    Checks drafted without it invent names, and a coding agent told to make them pass renames the app to
    fit. With it, the checks use the names that are there. The app is read signed in when ``[auth]`` is
    configured, and the pages the goal names are read too: a goal about ``/app/symptoms`` is not drafted
    from the landing page.
    """
    if _start_app(ctx, []) is not None or ctx.app is None:
        ctx.event("app", "Nothing runs yet, so the checks are drafted from the goal alone.")
        return ""
    session = VerificationSession(ctx.project, ctx.run)
    try:
        seen = await session.observe(ctx.app)
    except Exception as exc:  # a page that will not load must not stop the drafting
        ctx.event("app", f"The app could not be read before drafting: {exc}")
        return ""
    parts = [seen.ui_snapshot]
    state = await session.signed_in_state(ctx.app)
    for path in pages_in_goal(goal):
        try:
            extra: dict[str, Any] = {"storage_state": state} if state is not None else {}
            page = await session.observer.observe(ctx.app.url.rstrip("/") + path, screenshot=False, **extra)
        except Exception:  # one page that will not load is not a reason to draft blind on the others
            continue
        if page.success and page.ui_snapshot.strip():
            parts.append(f"The page at {path}:\n{page.ui_snapshot}")
    return "\n\n".join(part for part in parts if part.strip())


def _start_data(ctx: RunContext) -> tuple[str, list[str]]:
    """For the Intent agent: what ``[app] reset`` and ``[app.data]`` put back before a check, and the names a check may give.

    Empty when nothing is configured.
    """
    try:
        settings = load_project_config(ctx.project).app
    except ProjectConfigError:
        return "", []
    return starting_data(ctx.project, settings.reset, settings.data), list(settings.data)


def _stored_contract(ctx: RunContext, contract_id: str) -> Contract | None:
    """The contract as the project has it; or, when it was handed to the run and never saved there, that one.

    A caller that keeps its contracts elsewhere (the benchmark does) hands one over as an object, and the
    run uses it as given.
    """
    if contract_id and ctx.store.exists(contract_id):
        return ctx.store.load(contract_id)
    if ctx.contract is not None and ctx.contract.id == contract_id:
        return ctx.contract
    return None


def _contract(ctx: RunContext) -> Contract:
    if ctx.contract is None:
        raise RuntimeError("the run has no approved contract")  # routing makes this unreachable
    return ctx.contract


def _job_prompt(ctx: RunContext, contract: Contract, state: LoopState, correction: str) -> str:
    """The whole job: for a first turn, or restated after a correction changed it in the middle of a run."""
    if state.get("n", 0) > 0:
        return restated_prompt(contract, ctx.others, correction or "The checks changed.")
    prompt = implement_prompt(contract, ctx.repo, ctx.others)
    if correction:
        prompt += f"\n\nA correction from the person you are working for:\n{correction.strip()}"
    return prompt


def _contracts(ctx: RunContext) -> list[Contract]:
    return [_contract(ctx), *ctx.others]



def _announce_checks(ctx: RunContext) -> None:
    """Tell a view which checks decide this run, once for each version of the contract."""
    contract = ctx.contract
    if contract is None or ctx.announced == contract.content_hash():
        return
    ctx.announced = contract.content_hash()
    ctx.detail(
        "checks",
        contract_id=contract.id,
        goal=contract.goal,
        checks=[{"id": c.id, "description": c.description, "executable": c.check is not None} for c in contract.criteria],
        earlier_checks=check_count(ctx.others),
    )



def _cost(ctx: RunContext, used: Any) -> float | None:
    """What an agent's calls cost: the provider's figure or the budget's price for its model (``run_agent`` adds both up), else unknown."""
    if ctx.budget is None:
        return used.cost_usd
    return ctx.budget.cost_of(used.tokens_in, used.tokens_out, used.cost_usd)


def _steps(ctx: RunContext, agent: str, default: int) -> int:
    """The step cap the project set for an agent, or the agent's own."""
    return ctx.settings.agent_steps.get(agent) or default


def _budget_left(ctx: RunContext, agent_budget: float | None, spent: float) -> float | None:
    """What the coding agent may still spend: the smaller of its own budget and the run's."""
    left = None if agent_budget is None else agent_budget - spent
    total = ctx.budget.total_left() if ctx.budget is not None else None
    if total is None:
        return left
    return total if left is None else min(left, total)



def _situation(ctx: RunContext, state: LoopState) -> Situation:
    n = state["n"]
    repeats = state.get("repeats", {})
    views = [
        AttemptView(
            n=a.n,
            outcome=a.outcome,
            score=a.score,
            verified=a.verified,
            refuted=a.refuted,
            unverified=a.unverified,
            failing=sorted({sig_label(s) for s in a.signatures}),
            repeated=repeats.get(str(a.n), []),
            reverted_to=a.reverted_to,
        )
        for a in _attempts(state)
    ]
    budget = ctx.settings.budget_usd
    result = ctx.result(n)
    findings = (state.get("app_error") or "") or (failure_report(result) if result is not None else "")
    return Situation(
        attempts=views,
        rounds_left=ctx.settings.max_repair_rounds - (n - 1),
        budget_left_usd=_budget_left(ctx, budget, state.get("cost_usd", 0.0)),
        best_attempt=state.get("best"),
        has_session=bool(state.get("session_id")),
        can_ask=ctx.can_ask,
        asked=state.get("asked", 0),
        findings=findings,
    )



def _switch_models(ctx: RunContext, state: LoopState, situation: Situation) -> TriageDecision | None:
    """The decision to give the next turn to the second coding model, or None when that is not due.

    Code decides it and no model is asked: a Triage model that saw the same repairs fail would end the run
    one turn before the model that was set aside for exactly this. The switch is a fresh approach (a new
    session on the files as keep-best left them), so it is taken only where that move is allowed: with a
    round and money left.
    """
    stronger = ctx.escalation
    if stronger is None or not escalation_due(state, ctx.settings.escalate_after):
        return None
    if "fresh_approach" not in legal_moves(situation):
        return None
    repairs = state.get("stalled", 0)
    reason = (
        f"Switching the coding agent to {stronger.model or stronger.describe()} after {repairs} "
        f"repair{'' if repairs == 1 else 's'} that did not help; the next turn starts a new session."
    )
    return TriageDecision(move="fresh_approach", reason=reason, attempt=state["n"])


def _gate(ctx: RunContext, n: int | None, stale: set[str] | None = None) -> GateDecision | None:
    """The gate's decision on attempt ``n``, computed again from the verdicts that were recorded.

    ``stale`` is read from the baseline in the state, not from the result: the checks that were failing
    before the first turn.
    """
    result = ctx.result(n)
    if result is None:
        return None
    again = decide(
        result.contracts,
        require_approval=result.require_approval,
        judged_policy=ctx.settings.judged_policy,
        stale=stale or (),
    )
    return again if result.decision.outcome == "pass" else result.decision


def _restart_if_dependencies_changed(ctx: RunContext, a: str, b: str) -> None:
    app = ctx.app
    if app is None or app.server is None:
        return
    if DEPENDENCY_FILES & {Path(p).name for p in ctx.shadow.changed_paths(a, b)}:
        try:
            app.url = app.server.restart(install=True)
        except Exception as exc:  # the next attempt restarts it and reports the failure
            ctx.event("app", f"The app did not restart after the revert: {exc}")
