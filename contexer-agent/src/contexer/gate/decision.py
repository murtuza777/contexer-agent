"""Turning verdicts into a gate outcome.

The rules are deliberately fail-safe:

* only checks executed in a browser (``proven``) can pass or fail the gate;
* anything that could not be decided blocks as ``needs_action``, never as a
  quiet pass;
* a contract that is a draft, or was edited after approval, is not trusted
  until a person approves it;
* a goal compiled into checks that do not test it (no model drafted them, or
  nothing in the app shows what it asks) is not proven by the page loading
  (``goal_not_proven``);
* LLM-judged criteria are advisory unless the policy says ``block``, because a
  noisy judge in a merge gate gets switched off;
* under ``block`` a criterion with no check that no model judged is undecided,
  so it blocks as ``needs_action``. No command gives the verifier a model today,
  so that is every criterion with no check: before, ``block`` changed nothing,
  and a criterion whose check was lost to a misspelt key passed as advice;
* a check named in ``stale`` that fails is left out and listed. Only a run
  passes ``stale``: it replayed the earlier contracts before its first turn,
  so it knows which of their checks this change did not break. ``contexer
  verify``, ``contexer replay``, the MCP server and the stop hook have no such
  replay, and a failing approved check fails there.
"""

from __future__ import annotations

from collections.abc import Collection

from contexer.gate.models import ContractOutcome, GateDecision, GateOutcome, JudgedPolicy

_SEVERITY: dict[GateOutcome, int] = {"pass": 0, "needs_action": 1, "fail": 2, "error": 3}


def decide(
    outcomes: list[ContractOutcome],
    *,
    require_approval: bool = True,
    judged_policy: JudgedPolicy = "advisory",
    app_error: str | None = None,
    stale: Collection[str] = (),
) -> GateDecision:
    if app_error:
        return GateDecision(outcome="error", reasons=[app_error])
    if not outcomes:
        return GateDecision(outcome="needs_action", reasons=["No contracts to verify."])

    worst: GateOutcome = "pass"
    reasons: list[str] = []
    counts = {"verified": 0, "refuted": 0, "unverified": 0, "advisory": 0}
    left_out: list[str] = []

    def escalate(level: GateOutcome, reason: str) -> None:
        nonlocal worst
        reasons.append(reason)
        if _SEVERITY[level] > _SEVERITY[worst]:
            worst = level

    for outcome in outcomes:
        cid = outcome.contract.id
        if outcome.error:
            escalate("error", f"[{cid}] {outcome.error}")
            continue
        if require_approval and outcome.status == "draft":
            # A draft nobody wants (a goal that was tried once) kept every later gate at "needs action".
            escalate(
                "needs_action",
                f"[{cid}] is a draft; approve it with `contexer contract approve {cid}`, or remove it with "
                f"`contexer contract remove {cid}`.",
            )
        elif require_approval and outcome.status == "modified":
            escalate("needs_action", f"[{cid}] changed after it was approved; review and re-approve it.")

        verification = outcome.verification
        if verification is None:
            escalate("error", f"[{cid}] was not verified.")
            continue
        if not verification.criteria_results:
            escalate("error", f"[{cid}] {verification.reason or 'produced no verdicts'}")
            continue

        gating = 0
        for result in verification.criteria_results:
            counts_toward_gate = result.proven or (judged_policy == "block" and result.method == "judgment")
            if judged_policy == "block" and not counts_toward_gate:
                # No check ran and no model judged it: what is left is a match of keywords, which decides nothing.
                gating += 1
                counts["unverified"] += 1
                escalate(
                    "needs_action",
                    f"[{cid}/{result.criterion_id}] has no check, and nothing judged it: with judged set to \"block\" a "
                    "criterion with no check does not pass. Give it a check, or set judged to \"advisory\".",
                )
                continue
            if not counts_toward_gate:
                counts["advisory"] += 1
                continue
            gating += 1
            verdict = result.verdict
            if verdict != "verified" and f"{cid}/{result.criterion_id}" in stale:
                left_out.append(f"{cid}/{result.criterion_id}")
                continue
            counts[verdict] += 1
            if verdict == "refuted":
                escalate("fail", f"[{cid}/{result.criterion_id}] {result.description}: {result.evidence}")
            elif verdict == "unverified":
                escalate(
                    "needs_action",
                    f"[{cid}/{result.criterion_id}] could not be checked: {result.evidence}",
                )
        if gating == 0:
            escalate("needs_action", f"[{cid}] has no executable checks, so nothing was proven.")

    return GateDecision(
        outcome=worst,
        reasons=reasons,
        verified=counts["verified"],
        refuted=counts["refuted"],
        unverified=counts["unverified"],
        advisory=counts["advisory"],
        stale=left_out,
    )


def goal_not_proven(decision: GateDecision, reason: str) -> GateDecision:
    """``decision`` for a goal that was just compiled into checks which do not test it: never a pass.

    ``contexer verify "<goal>"`` asks no approval, so a draft counts as it is. When no model drafted it
    the one check that gates is "the page loads without errors", which passes for any goal on any page
    that loads. Seen on 0.9.0: "PASS: 1 verified", exit 0, for a shopping cart on a page that says
    "Hello". ``reason`` says why nothing tests the goal and what to do; it comes first. What was seen
    stays counted, and an outcome that is already worse stays.
    """
    outcome = decision.outcome if _SEVERITY[decision.outcome] > _SEVERITY["needs_action"] else "needs_action"
    return decision.model_copy(update={"outcome": outcome, "reasons": [reason, *decision.reasons]})
