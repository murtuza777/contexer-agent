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


# -- a second draft of one goal is numbered, never written over the first ------------------------------------

HELLO = "The page says hello"


def _drafted(store: ContractStore, goal: str = HELLO, source: str = "llm") -> Contract:
    """What a command that drafts from a goal does: take an id for the goal, and save the draft under it."""
    drafted = _contract(store.unique_id(goal)).model_copy(update={"goal": goal, "source": source})
    store.save(drafted)
    return drafted


# -- drafts are numbered, never replaced; ids and notes (found in the review of this batch) -----------------


def test_a_draft_a_person_edited_is_never_replaced(tmp_path: Path) -> None:
    """The weak-draft note tells the person to edit the file; the next draft of the goal then wrote over it."""
    store = ContractStore(tmp_path)
    first = _drafted(store, source="rules")
    path = store.path_for(first.id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["criteria"][0]["description"] = "The heading says hello, as I want it"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    assert store.unique_id(HELLO) == f"{first.id}-2"
    assert "as I want it" in path.read_text(encoding="utf-8")


def test_a_draft_a_model_wrote_is_never_replaced(tmp_path: Path) -> None:
    """Drafting again while the model is unreachable falls back to fixed rules: that must not replace a model's draft."""
    store = ContractStore(tmp_path)
    first = _drafted(store, source="llm")
    assert store.unique_id(HELLO) == f"{first.id}-2"


def test_an_id_typed_in_another_case_finds_the_contract_and_never_another_file(tmp_path: Path) -> None:
    """On Windows and macOS `Todo-Basics` opened `todo-basics.json`, was called unreadable, and `remove --yes` deleted it."""
    store = ContractStore(tmp_path)
    store.save(_contract("add-task"))
    assert store.load("Add-Task").id == "add-task"
    assert store.contract_file("Add-Task").name == "add-task.json"


def test_a_key_that_is_a_note_is_not_a_misspelling(tmp_path: Path) -> None:
    """Every earlier version read a file with a note of the person's own in it; one such key stopped the whole project."""
    store = ContractStore(tmp_path)
    path = store.save(_contract("add-task"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["_comment"] = "why this contract exists"
    data["criteria"][0]["//"] = "a note"
    data["$schema"] = "https://example.com/contract.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    assert store.load("add-task").id == "add-task"


def test_a_contract_from_a_newer_contexer_is_said_to_be_that(tmp_path: Path) -> None:
    store = ContractStore(tmp_path)
    path = store.save(_contract("add-task"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = int(data.get("version", 1)) + 1
    data["something_new"] = True
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(ContractError, match="newer Contexer"):
        store.load("add-task")
