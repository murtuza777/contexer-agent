"""File store for contracts under ``<project>/.contexer/contracts``.

Contracts are meant to be committed next to the code they describe, so a
reviewer sees a change to "done" in the same pull request as the code. The
rest of ``.contexer/`` (runs, snapshots, the run database) stays local; the
store writes a ``.gitignore`` that keeps it that way.
"""

from __future__ import annotations

import difflib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from contexer.contract.keys import UnknownKey, unknown_keys
from contexer.contract.models import CONTRACT_VERSION, Contract, slugify

CONTEXER_DIR = ".contexer"
CONTRACTS_DIR = "contracts"

# Ignore everything in .contexer/ except this file and what says what the project should do:
# the contracts, the intent and the project skills. Runs and snapshots stay local.
_GITIGNORE = "/*\n!/.gitignore\n!/contracts/\n!/intent/\n!/skills/\n"
# What earlier versions wrote. Replaced when found unchanged; left alone when a person edited it.
_OLD_GITIGNORES = ("/*\n!/.gitignore\n!/contracts/\n",)


class ContractError(Exception):
    """A contract could not be found, read or written.

    Its text is one sentence for the person whose file it is: which file, where in it, what is there and
    what can be. Every command says it as it is, so nothing of the library that found the problem is in it.
    """

    # What to do about it, said after the error by a command that stops on one.
    next_step = "correct the file, or remove it if it is not a contract of this project, then run the command again."


class _NoSuchContract(ContractError):
    next_step = "`contexer contract list` shows the contracts of this project."


class _NothingToApprove(ContractError):
    next_step = 'write what must be true under "criteria", each with a "check", then approve it; `contexer contract show ID` prints what it holds.'


class _NotAFolder(ContractError):
    next_step = "move or rename that file: Contexer keeps the project's contracts and runs in a folder of that name."


# Who approved, when the checks were approved by --yes and no person read them. Shown wherever the approval is.
AUTOMATIC_APPROVAL = "--yes (not reviewed by a person)"


class ContractStore:
    """Loads and saves the contracts of one project."""

    def __init__(self, project_dir: str | Path) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.contexer_dir = self.project_dir / CONTEXER_DIR
        self.root = self.contexer_dir / CONTRACTS_DIR

    def path_for(self, contract_id: str) -> Path:
        return self.root / f"{contract_id}.json"

    def _entry(self, contract_id: str) -> Path | None:
        """The project's file for this id as the folder names it, or None.

        Windows and macOS open ``todo-basics.json`` for ``Todo-Basics``. The file was then judged by a name it
        does not have: called unreadable, and removed without a question under ``--yes``. So the id is
        matched against the folder's own entries: the exact name first, then the one name that differs
        only in case.
        """
        try:
            names = [entry.name for entry in self.root.iterdir() if entry.suffix == ".json"]
        except OSError:
            return None
        wanted = f"{contract_id}.json"
        if wanted in names:
            return self.root / wanted
        alike = [name for name in names if name.casefold() == wanted.casefold()]
        return self.root / alike[0] if len(alike) == 1 else None

    def exists(self, contract_id: str) -> bool:
        return self.path_for(contract_id).is_file()

    # Above ``list``: below it, ``list[...]`` in a signature would name the method.
    def readable(self) -> tuple[list[Contract], list[ContractError]]:
        """The contracts that can be read, and why each of the others cannot: for a command that shows both."""
        contracts: list[Contract] = []
        problems: list[ContractError] = []
        for path in self._files():
            try:
                contracts.append(self._read(path))
            except ContractError as exc:
                problems.append(exc)
        return contracts, problems

    def _files(self) -> list[Path]:
        for folder in (self.contexer_dir, self.root):
            _must_be_a_folder(folder)
        return sorted(self.root.glob("*.json")) if self.root.is_dir() else []

    def list(self) -> list[Contract]:
        """Every contract of the project. One that cannot be read is an error: a gate that left it out would pass without it."""
        return [self._read(path) for path in self._files()]

    def load(self, ref: str) -> Contract:
        """Load by id, or by a path to a contract file."""
        return self._read(self._file_of(ref))

    def _file_of(self, ref: str) -> Path:
        """The file ``ref`` names: a path to a contract file, else the project's contract of that id."""
        candidate = Path(ref)
        if candidate.suffix == ".json" and candidate.is_file():
            return candidate
        path = self._entry(ref) if _is_an_id(ref) else None
        if path is None or not path.is_file():
            known = ", ".join(c.id for c in self.readable()[0]) or "none"
            raise _NoSuchContract(f"No contract '{ref}' in {self.root} (known: {known})")
        return path

    def save(self, contract: Contract) -> Path:
        ensure_contexer_dir(self.project_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.path_for(contract.id)
        _write(contract, path)
        return path

    def unique_id(self, text: str) -> str:
        """An id for a contract drafted from the goal ``text`` that no contract of the project has.

        A second draft of one goal is numbered (``page-says-hello-2``), never written over the first: nothing
        in a file says whether a person has edited it since Contexer wrote it, and the note under a weak draft
        asks them to. A draft nobody wants is removed with ``contexer contract remove``.
        """
        base = slugify(text)
        candidate, n = base, 2
        while self.exists(candidate):
            candidate, n = f"{base}-{n}", n + 1
        return candidate

    def contract_file(self, contract_id: str) -> Path:
        """The file of the project's contract of this id, whether or not it can be read. An id is a name, never a path."""
        path = self._entry(contract_id) if _is_an_id(contract_id) else None
        if path is None or not path.is_file():
            known = ", ".join(c.id for c in self.readable()[0]) or "none"
            raise _NoSuchContract(f"No contract '{contract_id}' in {self.root} (known: {known})")
        return path

    def remove(self, contract_id: str) -> Path:
        """Delete the project's contract of this id, readable or not; the file that is gone. Asking first is the caller's."""
        path = self.contract_file(contract_id)
        path.unlink()
        return path

    def approve(self, ref: str, by: str | None = None) -> Contract:
        """Approve at the current content. ``by`` defaults to the git user; ``AUTOMATIC_APPROVAL`` when nobody read it."""
        # Written to the file it was read from. It used to be written to the file its "id" names, so approving
        # a copy that still carried the id of its original replaced the original's approved checks.
        path = self._file_of(ref)
        contract = self._read(path)
        if not contract.criteria:
            # An approval of nothing: every replay of it ended "ERROR: 0 verified" with no word about why.
            raise _NothingToApprove(f"Contract '{contract.id}' has no criteria, so there is nothing to approve in {path}")
        contract = contract.approved_by(by or current_user(self.project_dir))
        _write(contract, path)
        return contract

    def _read(self, path: Path) -> Contract:
        data: Any = None
        try:
            data = json.loads(_text(path.read_bytes()))
            unknown = unknown_keys(data)
            if unknown and _newer(data):
                raise ContractError(
                    f"Invalid contract file {path}: it was written by a newer Contexer (contract version "
                    f"{data['version']}; this one reads version {CONTRACT_VERSION}). Upgrade Contexer to read it"
                )
            if unknown:  # said first: a misspelt key is also why the key it was meant to be is "missing"
                raise ContractError(f"Invalid contract file {path}: {_not_keys(unknown, data)}")
            contract = Contract.model_validate(data)
        except OSError as exc:
            raise ContractError(f"Invalid contract file {path}: it could not be read ({exc.strerror or exc})") from exc
        except UnicodeDecodeError as exc:
            raise ContractError(f"Invalid contract file {path}: {_not_utf_8(exc.object)}") from exc
        except json.JSONDecodeError as exc:
            why = f"it is not valid JSON at line {exc.lineno}, column {exc.colno} ({_lower_first(exc.msg)})"
            raise ContractError(f"Invalid contract file {path}: {why}. A file that stops there was cut off") from exc
        except ValidationError as exc:
            raise ContractError(f"Invalid contract file {path}: {_problems(exc, data)}") from exc
        if contract.id != path.stem and path.resolve().parent == self.root:
            raise ContractError(f"Invalid contract file {path}: {_not_its_file_name(contract.id, path)}")
        return contract


def _newer(data: Any) -> bool:
    version = data.get("version") if isinstance(data, dict) else None
    return isinstance(version, int) and not isinstance(version, bool) and version > CONTRACT_VERSION


def _file_text(contract: Contract) -> str:
    return json.dumps(contract.to_file_dict(), indent=2, ensure_ascii=False) + "\n"


def _write(contract: Contract, path: Path) -> None:
    path.write_text(_file_text(contract), encoding="utf-8")


def _text(raw: bytes) -> str:
    """A contract file's text. A byte-order mark before it is read past: Windows tools write one, and JSON has none.

    UTF-16 with no mark decodes as UTF-8 (every other byte is a NUL) and would then be "not valid JSON at
    line 1, column 1" for a file that looks right in an editor, so it is refused as what it is.
    """
    if _looks_utf_16(raw):
        raise UnicodeDecodeError("utf-8", raw, 0, min(len(raw), 2), "this is UTF-16")
    return raw.decode("utf-8-sig")


def _looks_utf_16(raw: bytes) -> bool:
    return raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:64]


def _not_utf_8(raw: bytes) -> str:
    """Why a file in another encoding is refused, and the one thing to do. Nothing of the decoder's own text."""
    what = "it is saved as UTF-16, which Windows PowerShell's `>` writes" if _looks_utf_16(raw) else "it is not saved as UTF-8"
    return f"{what}, and a contract is read as UTF-8. Save it as UTF-8"


# The lists of a contract file, as a person counts what is in them.
_LISTED = {"criteria": "criterion", "steps": "step", "expect": "expectation", "unchecked": "unchecked sentence", "unobservable": "unobservable part"}


def _problems(exc: ValidationError, data: Any) -> str:
    """What is wrong in a contract file, in the file's own words: ``criterion 1 (add-task), step 2, action: ...``.

    As ``config/project.py`` does for ``contexer.toml``. The library's text counts from 0, names its own
    classes and error types, and ends with a link to its documentation.
    """
    said: list[str] = []
    for error in exc.errors()[:5]:
        why = _lower_first(str(error["msg"]).removeprefix("Value error, ")) or "is not valid"
        given = error.get("input")
        quotable = isinstance(given, (str, int, float, bool)) and len(str(given)) <= 60
        said.append(f"{_where(error['loc'], data)}: {why}" + (f" (it is {given!r})" if quotable else ""))
    more = len(exc.errors()) - len(said)
    return "; ".join(said) + (f"; and {more} more" if more > 0 else "")


def _not_keys(unknown: list[UnknownKey], data: Any) -> str:
    """Each key of a contract file that nothing reads, where it is, and the key it was probably meant to be.

    ``criterion 6 (delete-task): "chek" is not a key of a criterion (did you mean "check"?)``. With no key
    near it, the keys that can be there.
    """
    said: list[str] = []
    for item in unknown[:5]:
        where = f"{_where(item.loc, data)}: " if item.loc else ""
        near = difflib.get_close_matches(item.key, item.known, n=1, cutoff=0.7)
        hint = f' (did you mean "{near[0]}"?)' if near else f"; its keys are {', '.join(item.known)}"
        said.append(f'{where}"{item.key}" is not a key of {item.part}{hint}')
    more = len(unknown) - len(said)
    return "; ".join(said) + (f"; and {more} more" if more > 0 else "")


def _where(loc: tuple[int | str, ...], data: Any) -> str:
    """``("criteria", 0, "check", "steps", 1, "action")`` as ``criterion 1 (add-task), step 2, action``."""
    parts: list[str] = []
    at = 0
    while at < len(loc):
        part = loc[at]
        number = loc[at + 1] if at + 1 < len(loc) else None
        if part in _LISTED and isinstance(number, int):
            name = f"{_LISTED[str(part)]} {number + 1}"
            if part == "criteria" and at == 0:
                name += _criterion_id(data, number)
            parts.append(name)
            at += 2
            continue
        if part != "check":  # a criterion has one check: "criterion 1, step 2" says where
            parts.append(str(part))
        at += 1
    return ", ".join(parts) or "the file"


def _criterion_id(data: Any, number: int) -> str:
    """`` (add-task)`` for the criterion at ``number``, when the file gives it an id: a number alone is hard to find."""
    try:
        cid = data["criteria"][number]["id"]
    except (KeyError, IndexError, TypeError):
        return ""
    return f" ({cid})" if isinstance(cid, str) and 0 < len(cid) <= 60 else ""


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _must_be_a_folder(path: Path) -> None:
    if path.exists() and not path.is_dir():
        raise _NotAFolder(f"{path} is a file, and Contexer needs a folder there")


def _not_its_file_name(contract_id: str, path: Path) -> str:
    """Why a contract of the project whose ``id`` is not its file name is refused, and what to write.

    In the project a contract is found, saved and committed by its id, so two files with one id are one
    contract twice: a replay ran it twice, and every write went to the file the id names. It is how a
    contract made by copying another one looks until its id is changed.
    """
    said = f'its "id" is "{contract_id}", and the id of a contract is the name of its file'
    if _is_an_id(path.stem):
        return f'{said}. If this is a new contract, write "id": "{path.stem}" in it'
    return f"{said}. Name the file after its id ({contract_id}.json), or give it a plain name and write that name as its id"


def _is_an_id(name: str) -> bool:
    try:
        Contract(id=name, goal="")
    except ValidationError:
        return False
    return True


def ensure_contexer_dir(project_dir: str | Path) -> Path:
    """Create ``.contexer/`` with its ``.gitignore``; return the directory."""
    root = Path(project_dir).resolve() / CONTEXER_DIR
    _must_be_a_folder(root)  # mkdir would say FileExistsError, which no command expects
    root.mkdir(parents=True, exist_ok=True)
    gitignore = root / ".gitignore"
    if not gitignore.exists() or gitignore.read_text(encoding="utf-8").replace("\r\n", "\n") in _OLD_GITIGNORES:
        gitignore.write_text(_GITIGNORE, encoding="utf-8", newline="\n")
    return root


def current_user(project_dir: str | Path | None = None) -> str:
    """The approver's name: git ``user.name``, else the OS user."""
    try:
        out = subprocess.run(
            ["git", "config", "user.name"],
            cwd=str(project_dir) if project_dir else None,
            capture_output=True,
            text=True,
            timeout=5,
        )
        name = out.stdout.strip()
        if name:
            return name
    except (OSError, subprocess.SubprocessError):
        pass
    return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
