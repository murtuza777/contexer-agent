"""The keys a contract file may hold.

The models that read a contract ignore a key they do not know, and they have to: what a model drafts is
read by the same models, and a draft may carry a note of its own. In a file a person wrote, a key nobody
reads is a misspelling. ``"criterias"`` left a contract with no criteria, ``"chek"`` a criterion nothing
checked and ``"maxx"`` a count with no upper bound, and each was approved and replayed without a word.

So a file is compared with the models before it is read (``contract/store.py``), and a model's draft is
not. The keys come from the models themselves: a field added to one is a key of the file from then on.
"""

from __future__ import annotations

from typing import Any, NamedTuple, get_args

from pydantic import BaseModel

from contexer.contract.models import Approval, Contract, Unchecked, Unobservable
from contexer.verification.checks import _LOCATOR_KEY_ALIASES, Check, Expectation, Locator, Step
from contexer.verification.models import AcceptanceCriterion

# What each part of a contract is called where a key of it is refused.
_PARTS: dict[type[BaseModel], str] = {
    Contract: "a contract",
    AcceptanceCriterion: "a criterion",
    Check: "a check",
    Step: "a step",
    Expectation: "an expectation",
    Locator: "a target",
    Approval: "an approval",
    Unchecked: "an unchecked sentence",
    Unobservable: "an unobservable part",
}


# How a key that is a note begins: "_comment", "$schema", "//". Such a key is nobody's misspelling.
_NOTE_KEYS = ("_", "$", "//")


class UnknownKey(NamedTuple):
    """A key no model reads: where it is (as the validation library gives places), and what could be there."""

    loc: tuple[int | str, ...]
    key: str
    part: str
    known: list[str]


def unknown_keys(data: Any, model: type[BaseModel] = Contract, loc: tuple[int | str, ...] = ()) -> list[UnknownKey]:
    """Every key in ``data``, a contract file as parsed JSON, that ``model`` and the models inside it do not have.

    Only keys are looked at. A value of the wrong kind (a list where an object belongs) is left to the
    models, which say so.
    """
    if not isinstance(data, dict):
        return []
    keys = _keys(model)
    found: list[UnknownKey] = []
    for key, value in data.items():
        if str(key).startswith(_NOTE_KEYS):
            continue  # a note of the person's own, which every earlier version read past
        if key not in keys:
            found.append(UnknownKey(loc, str(key), _PARTS.get(model, "that part of a contract"), _names(model)))
            continue
        inner = keys[key]
        if inner is None:
            continue
        if isinstance(value, list):
            for position, item in enumerate(value):
                found += unknown_keys(item, inner, (*loc, key, position))
        else:
            found += unknown_keys(value, inner, (*loc, key))
    return found


def _keys(model: type[BaseModel]) -> dict[str, type[BaseModel] | None]:
    """Each key ``model`` reads, by field name and by alias, with the model of what it holds when that is one."""
    keys: dict[str, type[BaseModel] | None] = {}
    for name, field in model.model_fields.items():
        inner = _model_in(field.annotation)
        keys[name] = inner
        if field.alias:
            keys[field.alias] = inner
    if model is Locator:
        keys.update(dict.fromkeys(_LOCATOR_KEY_ALIASES))  # "selector", "testid": names a target has always taken
    return keys


def _names(model: type[BaseModel]) -> list[str]:
    """The keys of ``model`` as a file writes them: ``property``, not the field it is an alias of."""
    return sorted(field.alias or name for name, field in model.model_fields.items())


def _model_in(annotation: Any) -> type[BaseModel] | None:
    """The model in ``Check | None`` or ``list[Step]``, or None for a plain value."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for inner in get_args(annotation):
        found = _model_in(inner)
        if found is not None:
            return found
    return None
