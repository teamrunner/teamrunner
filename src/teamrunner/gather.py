# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""`teamrunner gather` (D94, D183): make a package safe to hand over.

Links (symbolic links) may point outside the package while you work; a
copy of the package would break. `gather` lists every such link, asks for
each, then replaces it with a real copy of what it points to, in place.
Links inside the package travel with it and are left alone. A `.env` in the
package is warned about: it is not needed and carries keys (D99).

Only team files are gathered (D183 (11)): a file ending in `.md` or `.yaml`,
or a folder holding nothing else but a `.gitignore`. The copy is made under
a new random name beside the link and swapped in, so nothing is ever written
through a link waiting at a known name (D183 (7)). Every file that came in is
then scanned for keys (D183 (9)).
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

from .keys import package_envs
from .links import is_link, real, scan, within
from .loader import find_top

TEAM_FILES = (".md", ".yaml")  # not `.yml`, which TeamRunner does not read; grows with tools/ (D183 (11))


def outside_links(folder: Path) -> tuple[Path, list[tuple[Path, Path]]]:
    top = find_top(Path(folder))
    return top, scan(top, hidden=True)


LITTER = {".DS_Store", "Thumbs.db", "desktop.ini"}  # the system's, left behind (D183 (11), review TB21)


def _team_file(name: str) -> bool:
    return not name.startswith(".") and name.endswith(TEAM_FILES)


def refusal(link: Path, target: Path, first: bool = False) -> str | None:
    """Why this link cannot be gathered; None when it can. With `first`, only whether: the
    walk stops at the first file it would refuse, as a link to the home folder would otherwise
    be walked whole on every check (review of the fixes, PB4)."""
    if not target.exists():
        return "it leads to something that is not there"
    if target.is_dir():
        others = []
        for folder, dirs, names in os.walk(target, followlinks=False):
            for name in sorted(dirs + names):
                path = Path(folder) / name
                if is_link(path):
                    others.append(f"{path.relative_to(target).as_posix()} (a link)")
                elif path.is_file() and not (_team_file(name) or name == ".gitignore" or name in LITTER):
                    others.append(path.relative_to(target).as_posix())
                if first and others:
                    break
            if first and others:
                break
            dirs[:] = [d for d in dirs if not is_link(Path(folder) / d)]
        if others:
            return ("the folder holds files that are not team files (.md or .yaml), so none of it is "
                    "copied: " + ", ".join(others))
        return None
    if not (_team_file(link.name) and _team_file(target.name)):
        return "it is not a team file: only a .md or .yaml file is gathered"
    return None


def replace(link: Path, target: Path) -> list[Path]:
    """Swap a link for a real copy of what it points to; the files that came in.

    The copy is made in a new folder or file with a random name beside the link, never
    through a link, then moved into the link's place."""
    parent = link.parent
    if target.is_dir():
        temporary = Path(tempfile.mkdtemp(dir=parent, prefix=f".{link.name}.", suffix=".gathering"))
        try:
            shutil.copytree(target, temporary / "copy", symlinks=True,  # refusal() found no links inside
                            ignore=lambda folder, names: [n for n in names if n in LITTER])
            link.unlink()
            os.replace(temporary / "copy", link)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        return sorted(p for p in link.rglob("*") if p.is_file())
    handle, name = tempfile.mkstemp(dir=parent, prefix=f".{link.name}.", suffix=".gathering")
    try:
        with os.fdopen(handle, "wb") as stream, open(target, "rb") as source:
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), stat.S_IMODE(os.stat(target).st_mode))
            shutil.copyfileobj(source, stream)
        link.unlink()
        os.replace(name, link)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return [link]


def in_workspace(target: Path) -> bool:
    from .workspace import remembered
    found = remembered()
    return bool(found) and within(target, real(found[0]))


def keys_in(paths: list[Path]) -> list[tuple[Path, int]]:
    """Every gathered file that looks like it holds a key, whatever its name (D183 (11))."""
    from .validate import key_lines
    hits = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, _ in key_lines(text):
            hits.append((path, number))
    return hits


def envs(top: Path) -> list[Path]:
    return package_envs(top)
