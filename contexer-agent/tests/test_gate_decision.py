"""Gate outcomes are fail-safe: only proven verdicts pass, anything undecided blocks."""


from contexer.contract import Contract
from contexer.gate import ContractOutcome, decide
from contexer.gate.decision import goal_not_proven
from contexer.verification.checks import CheckResult
from contexer.verification.models import AcceptanceCriterion, CriterionResult, VerificationResult


def _result(cid: str, passed: bool, method: str = "assertion", blocked: bool = False) -> CriterionResult:
    check = CheckResult(criterion_id=cid, passed=passed, blocked=blocked) if method == "assertion" else None
    return CriterionResult(
        criterion_id=cid, description=cid, passed=passed, method=method, check_result=check  # type: ignore[arg-type]
    )


def _outcome(results: list[CriterionResult], approved: bool = True, error: str | None = None) -> ContractOutcome:
    contract = Contract(
        id="c", goal="g", criteria=[AcceptanceCriterion(id=r.criterion_id, description="d") for r in results]
    )
    if approved:
        contract = contract.approved_by("tester")
    verification = VerificationResult(passed=all(r.passed for r in results), criteria_results=results)
    return ContractOutcome(contract=contract, verification=None if error else verification, error=error)


def test_all_proven_verified_passes() -> None:
    decision = decide([_outcome([_result("a", True), _result("b", True)])])
    assert decision.outcome == "pass"
    assert decision.exit_code == 0
    assert decision.verified == 2


def test_a_refuted_proven_check_fails() -> None:
    decision = decide([_outcome([_result("a", True), _result("b", False)])])
    assert decision.outcome == "fail"
    assert decision.exit_code == 1
    assert decision.refuted == 1


def test_blocked_check_needs_action_never_passes() -> None:
    decision = decide([_outcome([_result("a", True), _result("b", False, blocked=True)])])
    assert decision.outcome == "needs_action"
    assert decision.unverified == 1


def test_fail_outranks_needs_action() -> None:
    decision = decide([_outcome([_result("a", False), _result("b", False, blocked=True)])])
    assert decision.outcome == "fail"


def test_judged_results_are_advisory_by_default() -> None:
    outcome = _outcome([_result("a", True), _result("b", False, method="judgment")])
    assert decide([outcome]).outcome == "pass"
    assert decide([outcome]).advisory == 1
    assert decide([outcome], judged_policy="block").outcome == "fail"


def test_under_block_a_criterion_that_nothing_decided_does_not_pass() -> None:
    """With no model a criterion with no check is matched against keywords. That decides nothing, so `block` blocks it."""
    outcome = _outcome([_result("a", True), _result("b", True, method="heuristic")])
    assert decide([outcome]).outcome == "pass" and decide([outcome]).advisory == 1  # advice, as before

    blocked = decide([outcome], judged_policy="block")
    assert blocked.outcome == "needs_action" and blocked.exit_code == 2
    assert (blocked.verified, blocked.unverified, blocked.advisory) == (1, 1, 0)
    assert blocked.reasons[0].startswith("[c/b] has no check")


def test_contract_with_only_judged_criteria_proves_nothing() -> None:
    decision = decide([_outcome([_result("a", True, method="judgment")])])
    assert decision.outcome == "needs_action"


def test_drafts_block_in_gate_mode_but_not_ad_hoc() -> None:
    outcome = _outcome([_result("a", True)], approved=False)
    assert decide([outcome]).outcome == "needs_action"
    assert decide([outcome], require_approval=False).outcome == "pass"


def test_modified_contract_needs_reapproval() -> None:
    outcome = _outcome([_result("a", True)])
    outcome.contract.goal = "edited after approval"
    decision = decide([outcome])
    assert decision.outcome == "needs_action"
    assert "re-approve" in decision.reasons[0]


def test_app_error_and_contract_errors_are_errors() -> None:
    assert decide([], app_error="unreachable").outcome == "error"
    assert decide([_outcome([], error="boom")]).exit_code == 3
    assert decide([]).outcome == "needs_action"


# -- a goal just compiled into checks no model drafted (REL-29) ----------------------------------------


def test_a_goal_nothing_tested_is_never_a_pass_and_says_why_first() -> None:
    passed = decide([_outcome([_result("crit-runtime", True)], approved=False)], require_approval=False)
    assert passed.outcome == "pass"  # as it was: the page loaded without errors

    decision = goal_not_proven(passed, "[c] no model drafted checks for this goal")

    assert decision.outcome == "needs_action" and decision.exit_code == 2
    assert decision.reasons == ["[c] no model drafted checks for this goal"]
    assert decision.verified == 1  # what was seen is still counted: the page did load clean


def test_a_goal_nothing_tested_keeps_a_worse_outcome_and_its_reasons() -> None:
    failed = decide([_outcome([_result("crit-runtime", False)], approved=False)], require_approval=False)

    decision = goal_not_proven(failed, "no model drafted checks")

    assert decision.outcome == "fail" and decision.exit_code == 1
    assert decision.reasons[0] == "no model drafted checks" and len(decision.reasons) == 2
