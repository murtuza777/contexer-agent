"""Contracts: hashing, approval status, and the on-disk store."""

import json
from pathlib import Path

import pytest

from contexer.contract import Contract, ContractError, ContractStore, slugify
from contexer.verification.checks import Check
from contexer.verification.models import AcceptanceCriterion


def _contract(cid: str = "add-task") -> Contract:
    return Contract(
        id=cid,
        goal="Users can add a task",
        criteria=[
            AcceptanceCriterion(
                id="crit-1",
                description="Adding shows the task",
                verification_method="interactive_test",
                check=Check.model_validate(
                    {
                        "steps": [{"action": "fill", "target": {"placeholder": "Task"}, "value": "Milk"}],
                        "expect": [{"kind": "css", "target": {"css": "body"}, "property": "color", "changed": True}],
                    }
                ),
            ),
            AcceptanceCriterion(id="crit-2", description="Looks tidy"),
        ],
    )


def test_status_moves_from_draft_to_approved_to_modified() -> None:
    contract = _contract()
    assert contract.status == "draft"

    approved = contract.approved_by("alice")
    assert approved.status == "approved"
    assert approved.approval is not None and approved.approval.sha256 == approved.content_hash()

    edited = approved.model_copy(update={"goal": "Users can add two tasks"})
    assert edited.status == "modified"


def test_hash_ignores_metadata_but_not_checks() -> None:
    a = _contract()
    b = a.model_copy(update={"summary": "different", "created_at": "2000-01-01T00:00:00Z"})
    assert a.content_hash() == b.content_hash()

    changed = _contract()
    assert changed.criteria[0].check is not None
    changed.criteria[0].check.steps[0].value = "Bread"
    assert changed.content_hash() != a.content_hash()


def test_store_round_trips_dsl_aliases_and_approval(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    path = store.save(_contract())

    raw = json.loads(path.read_text(encoding="utf-8"))
    expectation = raw["criteria"][0]["check"]["expect"][0]
    assert expectation["property"] == "color"  # DSL alias, not the field name
    assert "check" not in raw["criteria"][1]  # judged criteria carry no null check

    approved = store.approve("add-task", by="bob")
    reloaded = store.load("add-task")
    assert reloaded.status == "approved"
    assert reloaded.approval == approved.approval
    assert reloaded.content_hash() == _contract().content_hash()


def test_store_writes_gitignore_that_keeps_only_contracts(tmp_path: Path) -> None:
    ContractStore(tmp_path).save(_contract())
    gitignore = (tmp_path / ".contexer" / ".gitignore").read_text(encoding="utf-8")
    assert "/*" in gitignore and "!/contracts/" in gitignore


def test_unknown_contract_lists_the_known_ones(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    store.save(_contract("one"))
    with pytest.raises(ContractError, match="known: one"):
        store.load("two")


def test_unique_ids_and_slugs(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    assert slugify("Users can complete a task!") == "users-can-complete-task"
    first = store.unique_id("Add a task")
    store.save(_contract(first))
    assert store.unique_id("Add a task") == f"{first}-2"


# -- a draft nobody approved is replaced by the next draft of the same goal (DX-20) ------------------------

HELLO = "The page says hello"


def _drafted(store: ContractStore, goal: str = HELLO, source: str = "llm") -> Contract:
    """What a command that drafts from a goal does: take an id for the goal, and save the draft under it."""
    drafted = _contract(store.unique_id(goal)).model_copy(update={"goal": goal, "source": source})
    store.save(drafted)
    return drafted


@pytest.mark.parametrize("source", ["llm", "rules"])
def test_drafting_the_same_goal_again_replaces_the_draft_nobody_approved(tmp_path: Path, source: str) -> None:
    """Seen on 0.9.0: four tries of one goal left `page-says-hello`, `-2`, `-3` and `-4`, and the gate asked for each."""
    store = ContractStore(tmp_path)
    first = _drafted(store, source=source)

    assert store.unique_id(HELLO) == first.id == "page-says-hello"
    assert store.unique_id("  the page   says HELLO ") == first.id  # the same goal, typed a little differently
    assert [_drafted(store, source=source).id for _ in range(3)] == [first.id] * 3
    assert [c.id for c in store.list()] == [first.id]


def test_a_contract_somebody_approved_is_never_replaced(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    first = _drafted(store)
    store.approve(first.id, by="alice")
    assert store.unique_id(HELLO) == "page-says-hello-2"

    # Approved and edited since: a person stood behind it once, so it is theirs to look at, not to overwrite.
    edited = store.load(first.id)
    edited.goal = HELLO + " (and goodbye)"
    store.save(edited)
    assert store.load(first.id).status == "modified"
    assert store.unique_id(HELLO) == "page-says-hello-2"

    # The second draft of that goal is the one the third replaces.
    second = _drafted(store)
    assert second.id == "page-says-hello-2" and store.unique_id(HELLO) == "page-says-hello-2"
    assert {c.id for c in store.list()} == {"page-says-hello", "page-says-hello-2"}


def test_a_contract_written_by_hand_or_for_another_goal_is_never_replaced(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    by_hand = _drafted(store, source="user")  # nothing drafted it: a person wrote the file
    assert store.unique_id(HELLO) == f"{by_hand.id}-2"

    other = ContractStore(tmp_path / "other")
    other.save(_contract("page-says-hello").model_copy(update={"goal": "The page says hello to Ada", "source": "llm"}))
    assert other.unique_id(HELLO) == "page-says-hello-2"  # the same id from another goal


def test_a_contract_file_that_cannot_be_read_is_never_replaced(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    first = _drafted(store)
    store.path_for(first.id).write_text("{ not json", encoding="utf-8")
    assert store.unique_id(HELLO) == f"{first.id}-2"
