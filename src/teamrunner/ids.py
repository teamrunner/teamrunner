# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Ids: ULIDs (D33), written into hand-written files that lack one (D64).

The id line goes in as text, just before the file's first setting, so
everything else in the file — comments, order, quoting — stays as written:

    id: 01JZY4D5E6F7G8H9JAKBMCNDPE  # added by teamrunner — keeps this agent's history together

A person reads an id by its last 8 characters after an ellipsis (D88).

A team.yaml may open with `---` (and `%YAML` lines), as many editors write
it; the id goes below them. After writing, the file is read back: if it no
longer reads, or the id is not in it, the file is put back exactly as it was
and `IdNotWritten` is raised, so adding an id never breaks a file.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

class IdNotWritten(OSError):
    """The id could not be added without breaking the file; the file is unchanged."""

    def __init__(self, path: Path):
        super().__init__(f"TeamRunner could not add its `id:` line to {path.name} without breaking it, "
                         "so the file is unchanged; add `id: …` as its first setting yourself")
        self.strerror = str(self)


_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid() -> str:
    """48 bits of milliseconds, then 80 random bits, in Crockford base 32."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))


def short(ulid: str) -> str:
    return "…" + ulid[-8:]


def _line(ulid: str, what: str) -> str:
    return f"id: {ulid}  # added by teamrunner — keeps this {what}'s history together\n"


def _first_setting(lines: list[str], start: int, end: int, document_start: bool = False) -> int:
    """The first line that is a setting. With `document_start`, a `%` directive or a
    `---` before it is not one: the id goes below them."""
    for i in range(start, end):
        text = lines[i].strip()
        if not text or text.startswith("#"):
            continue
        if document_start and (text.startswith("%") or text == "---" or text.startswith("--- #")):
            continue
        return i
    return end


def insert_at_top(text: str, block: str) -> str:
    """`block` (whole lines) placed before the first setting of a YAML file's text."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += "\r\n" if "\r\n" in text else "\n"
    lines.insert(_first_setting(lines, 0, len(lines), document_start=True), block)
    return "".join(lines)


def reads_with_id(text: str, ulid: str, member: bool = False) -> bool:
    """Whether `text` still reads as settings, holding `id: <ulid>`."""
    from ruamel.yaml import YAML
    from .loader import load_tabs_as_spaces, split_frontmatter
    if member:
        parts = split_frontmatter(text)
        if parts is None or parts[1] is None:
            return False
        text = parts[0]
    try:
        data = load_tabs_as_spaces(YAML(typ="safe").load, text)
    except Exception:  # noqa: BLE001 — any failure to read means the id did not go in cleanly
        return False
    return isinstance(data, dict) and str(data.get("id")) == ulid


def write_member_id(path: Path, what: str, ulid: str | None = None, *, within: Path) -> str:
    """Add an id to a member file's frontmatter — a new one, or `ulid`. Returns the id.
    `within` is the folder the file must really be in: the package's top (D183 (6))."""
    ulid = ulid or new_ulid()
    text, eol = _read(path)
    bom, text = (BOM, text[1:]) if text.startswith(BOM) else ("", text)
    lines = text.splitlines(keepends=True)
    close = next(i for i in range(1, len(lines)) if lines[i].rstrip() == "---")
    lines.insert(_first_setting(lines, 1, close), _line(ulid, what).replace("\n", eol))
    _write_checked(path, text, "".join(lines), ulid, member=True, bom=bom, within=within)
    return ulid


def write_team_id(path: Path, *, within: Path) -> str:
    """Add an id to a team.yaml. Returns the id."""
    ulid = new_ulid()
    text, eol = _read(path)
    bom, text = (BOM, text[1:]) if text.startswith(BOM) else ("", text)
    _write_checked(path, text, insert_at_top(text, _line(ulid, "team").replace("\n", eol)), ulid, bom=bom,
                   within=within)
    return ulid


def _read(path: Path) -> tuple[str, str]:
    """A file's text as written, and its line ending: an id line matches the file's
    own endings, and a file's endings are never changed, on any system."""
    with path.open(encoding="utf-8", newline="") as stream:
        text = stream.read()
    return text, "\r\n" if "\r\n" in text else "\n"


BOM = "\ufeff"  # a byte-order mark, as Windows Notepad writes: kept, but not read as text


def _write_checked(path: Path, before: str, after: str, ulid: str, member: bool = False,
                   bom: str = "", *, within: Path) -> None:
    """Write `after` only if it reads back with the id; never leave a broken file."""
    if not reads_with_id(after, ulid, member):
        raise IdNotWritten(path)
    _write(path, bom + after, within)


class OutsideFolder(OSError):
    """The file is really somewhere else: TeamRunner writes ids only inside the package (D183 (6))."""

    def __init__(self, path: Path, within: Path):
        super().__init__(f"{path.name} is really {os.path.realpath(path)}, outside {within}, "
                         "and TeamRunner writes only inside it")
        self.strerror = str(self)


def inside(path: Path, folder: Path) -> bool:
    """`path` is `folder` or in it, both taken as the disk really has them (links resolved)."""
    real, limit = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return real == limit or real.startswith(limit.rstrip(os.sep) + os.sep)


def _write(path: Path, text: str, within: Path) -> None:
    """Written beside the file and moved into place, so another run starting at the same
    moment reads the file whole, before or after, never half-written (review 2026-11-21,
    NC10: of eight first runs at once, one read an empty team.yaml).

    Only a file that is really inside `within` is written: a file reached through a link
    out of the package is never written (D183 (6)). The temporary file is made new, with a
    random name, and written through its own handle, so a link waiting at some name in the
    folder is never written through (D183 (7))."""
    import stat
    real = Path(os.path.realpath(path))  # a link inside the package keeps its link; the file it names is written
    if not inside(real, within):
        raise OutsideFolder(path, within)
    write_beside(real, text, stat.S_IMODE(real.stat().st_mode))


def write_beside(real: Path, text: str, mode: int, newline: str | None = "") -> None:
    """Replace the file `real` (no link) with `text`: a new temporary file with a random
    name in the same folder, given `mode` through its handle, then moved into place."""
    import tempfile
    handle, temporary = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.", suffix=".new")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline=newline) as stream:
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), mode)
            stream.write(text)
        if not hasattr(os, "fchmod"):
            os.chmod(temporary, mode)
        os.replace(temporary, real)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)  # not on Windows, where links need rights most people lack


def open_no_link(path: Path, mode: str = "a"):
    """Open a log or lock file to add to, never through a link waiting at its name (D183 (7)):
    a link there is an error (OSError), not a file written somewhere else."""
    flags = os.O_CREAT | os.O_APPEND | NO_FOLLOW | (os.O_RDWR if "+" in mode else os.O_WRONLY)
    return os.fdopen(os.open(path, flags, 0o644), mode, encoding="utf-8")
