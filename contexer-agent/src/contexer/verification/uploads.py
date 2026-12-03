"""The file an ``upload`` step may set on a file input: one that is already in the project, and small.

A check is also written by a model, from a goal that can come from an issue. A step that could name any
file could send the machine's keys, or the project's ``.env``, to the app under test. So the value is a
path inside the project and nothing else, read here, once, and what was read is what the browser is given.

The rules about the words of the path (:func:`upload_value`) need no project and are applied when a
contract is read. The rules about the file (:func:`upload_file`) are applied where the project folder is
known: before a check starts, and again when the step runs.
"""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from pathlib import Path

from contexer.checkpoint.shadow import left_out

# Twice the 10 MB a health app in a field test accepts, so a check can show that the app refuses a file
# over its own limit; and well under the 50 MB Playwright takes for a file passed to it from memory.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class UploadRefused(ValueError):
    """An ``upload`` step names a file a check may not send, or there is no project folder to look in."""


def upload_value(value: str) -> str:
    """The path of an ``upload`` step as it is kept, or :class:`UploadRefused` naming the rule it breaks."""
    path = value.strip()
    if not path:
        raise UploadRefused("an upload names no file: its value is a path in the project, such as tests/fixtures/report.pdf")
    if "${" in path:
        raise UploadRefused("an upload path may not contain ${...}: it names a file of the project as it is written")
    if "\\" in path:
        raise UploadRefused("an upload path is relative to the project and written with forward slashes, never a backslash")
    if any(ord(ch) < 0x20 or ch == "\x7f" for ch in path):
        raise UploadRefused("an upload path may not contain a control character")
    if path.startswith("/"):
        raise UploadRefused("an upload path must be relative to the project, not one from the root of the disk")
    if ":" in path:
        raise UploadRefused("an upload path may not contain ':': no drive letter and no address, only a path in the project")
    parts = path.split("/")
    if ".." in parts:
        raise UploadRefused("an upload path may not contain '..': it names a file inside the project")
    if any(part.endswith((".", " ")) for part in parts):
        # Windows drops them when it opens the file, so `.env.` is `.env`.
        raise UploadRefused("a part of an upload path may not end with a dot or a space")
    if left_out(path):
        raise UploadRefused(_SECRET)
    return path


_SECRET = (
    "a check may not upload a file that holds a secret or local data (.env, a database, a folder of installed "
    "code or of Contexer's own)"
)


def upload_file(project_root: Path | None, value: str) -> tuple[Path, str]:
    """The file ``value`` names and its path in the project, or :class:`UploadRefused`. Nothing is read."""
    path_in_project = upload_value(value)
    if project_root is None:
        raise UploadRefused("this replay was not given the project folder, so it cannot upload a file from it")
    try:
        root = Path(project_root).resolve()
        file = (root / path_in_project).resolve()  # follows every link on the way
    except (OSError, ValueError) as exc:
        raise UploadRefused("there is no such file in the project") from exc
    if file == root or not file.is_relative_to(root):
        raise UploadRefused("the upload path resolves outside the project (a link that points out of it)")
    if not file.exists():
        raise UploadRefused("there is no such file in the project; a check uploads a file that is already there")
    if not file.is_file():
        raise UploadRefused("the upload path is not a regular file")
    resolved = file.relative_to(root).as_posix()
    if left_out(resolved):  # a link inside the project to its .env
        raise UploadRefused(_SECRET)
    if file.stat().st_size > MAX_UPLOAD_BYTES:
        raise UploadRefused(f"the file is larger than the {size_text(MAX_UPLOAD_BYTES)} a check may upload")
    return file, path_in_project


@dataclass(frozen=True)
class Upload:
    """A file read for an ``upload`` step."""

    path_in_project: str
    name: str
    content: bytes
    mime_type: str

    @property
    def size(self) -> int:
        return len(self.content)

    def describe(self) -> str:
        """What the evidence says of it: the path and the size, never the content."""
        return f"{self.path_in_project} ({size_text(self.size)})"


def read_upload(project_root: Path | None, value: str) -> Upload:
    """Check the path again and read the file. What is returned is what the browser is given."""
    file, path_in_project = upload_file(project_root, value)
    try:
        with file.open("rb") as handle:
            content = handle.read(MAX_UPLOAD_BYTES + 1)
    except OSError as exc:
        raise UploadRefused(f"the file could not be read ({type(exc).__name__})") from exc
    if len(content) > MAX_UPLOAD_BYTES:  # it grew after it was measured
        raise UploadRefused(f"the file is larger than the {size_text(MAX_UPLOAD_BYTES)} a check may upload")
    mime_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    return Upload(path_in_project=path_in_project, name=file.name, content=content, mime_type=mime_type)


def size_text(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"
