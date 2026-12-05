# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Links that leave a package (D94, D183).

A link (a symbolic link, or a Windows junction) may lead out of the package,
so shared agents can live in one place. TeamRunner does not follow such a
link unless told to: `validate`, `run`, `experiment`, `explain` and the UI
look for them before they read a file, and stop, listing each with where it
really leads (D183 (1)).

With `--follow-links` (D183 (2), (4), (8)), a link is followed only if it
lands inside the teamrunner workspace, and never into a `runs/` folder or at
a `.env` file. A workspace at or above the home folder counts as none, since
it would limit nothing; with none, the flag follows nothing and says how to
set one. `teamrunner ui --follow-links` follows only the links it listed
before the page opened (D183 (10)).

Links that stay inside the package work as before.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

RUNS = "runs"
GATHER_OR_FLAG = "run `teamrunner gather` to copy it into the package, or give --follow-links to follow it"
SET_WORKSPACE = "set your workspace with `teamrunner ui <folder> --remember`"


def is_link(path: Path) -> bool:
    """A symbolic link, or a Windows junction, which `is_symlink` does not count. Before
    Python 3.12 there is no `is_junction`: on Windows, a folder that is really somewhere
    other than inside its own parent is one."""
    path = Path(path)
    if path.is_symlink():
        return True
    try:
        junction = getattr(path, "is_junction", None)  # Python 3.12 and later
        if junction is not None:
            return junction()
        if os.name == "nt" and path.is_dir():
            where = os.path.normcase(os.path.realpath(path))
            return where != os.path.normcase(os.path.join(os.path.realpath(path.parent), path.name))
    except OSError:
        pass
    return False


def real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def within(path: Path, folder: Path) -> bool:
    """`path` is `folder` or inside it; both as given (call `real` first), compared as the disk does."""
    a, b = os.path.normcase(str(path)), os.path.normcase(str(folder))
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def scan(top: Path, insides: list[Path] | None = None, start: Path | None = None,
         hidden: bool = False) -> list[tuple[Path, Path]]:
    """Every link under `start` (default `top`) that leads out of `insides` (default the
    package), with where it really leads, whatever its name: a hidden link such as a
    `.gitignore` was copied by an experiment (review 2026-12-04, TS2).

    A link to a folder inside the package is walked at its real place, wherever that is:
    `runs/`, `.git` and hidden folders included, since the team reads through it (review
    TS5; review of the fixes, PS1). Otherwise `.git`, the package's own `runs/` (its own
    entry is still looked at: a run writes into it) and, unless `hidden`, hidden folders are
    not walked: nothing reads them, and a tool's `.venv` holds links out by nature (PB1).
    `new --from` and `gather` copy hidden folders, so they pass `hidden`."""
    top = Path(top)
    insides = insides or [real(top)]
    found: list[tuple[Path, Path]] = []
    walked: set[str] = set()

    def walk(folder: Path) -> None:
        here = os.path.normcase(str(real(folder)))
        if here in walked:
            return
        walked.add(here)
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return
        for name in names:
            path = folder / name
            if is_link(path):
                target = real(path)
                if any(within(target, inside) for inside in insides):
                    if target.is_dir():
                        walk(target)  # inside, but it may hold a link out, wherever it is (PS1)
                    continue
                found.append((path, target))
                continue
            if name == ".git" or (folder == top and name == RUNS) or (name.startswith(".") and not hidden):
                continue
            if path.is_dir():
                walk(path)

    walk(Path(start) if start is not None else top)
    return found


@dataclass
class Follow:
    """`--follow-links`. `only`, when given, is every link that may be followed: the ones
    `teamrunner ui --follow-links` listed before the page opened (D183 (10))."""
    only: frozenset | None = None


_current: Follow | None = None


def current() -> Follow | None:
    return _current


@contextmanager
def following(follow: Follow | None):
    """While inside, `validate` and everything built on it follow links as `follow` says."""
    global _current
    before, _current = _current, follow
    try:
        yield
    finally:
        _current = before


def workspace_limit() -> tuple[Path | None, str | None]:
    """The real folder links may lead into with --follow-links, or why there is none."""
    from .workspace import remembered
    found = remembered()
    if not found:
        return None, "no teamrunner workspace is set, and --follow-links follows links only into it"
    folder = real(found[0])
    if within(real(Path.home()), folder):
        return None, (f"your teamrunner workspace, {folder}, is your home folder or holds it, so it would "
                      "limit nothing; --follow-links follows links only into a workspace inside your home folder")
    if not folder.is_dir():
        return None, f"your teamrunner workspace, {folder}, could not be found"
    return folder, None


def never(link: Path, target: Path, top: Path, workspace: Path) -> str | None:
    """Why a link is never followed, flag or not (D183 (4), (8)); None when it may be."""
    if not within(target, workspace):
        return "it leads outside your teamrunner workspace"
    # Names compared case-folded: on a disk that ignores case, `RUNS/` is `runs/` (review TS6).
    inside = [p.casefold() for p in Path(os.path.relpath(link, top)).parts]
    if RUNS in [p.casefold() for p in Path(os.path.relpath(target, workspace)).parts] or (inside and inside[0] == RUNS):
        return "it leads into a runs/ folder, and runs hold whole prompts and tool results"
    if target.name.casefold() == ".env" or link.name.casefold() == ".env":
        return "it leads to a .env file, which holds keys"
    return None


@dataclass
class Refused:
    link: Path
    target: Path
    why: str
    fix: str


@dataclass
class Found:
    followed: list[tuple[Path, Path]] = field(default_factory=list)
    refused: list[Refused] = field(default_factory=list)

    @property
    def skip(self) -> frozenset:
        """The links not to read through."""
        return frozenset(r.link for r in self.refused)

    def skipped(self, path: Path) -> bool:
        return any(path == link or path.is_relative_to(link) for link in self.skip)


def _gatherable(link: Path, target: Path) -> bool:
    """`gather` would take it: the same test gather makes, so the advice never sends a person
    to a refusal (review 2026-12-04, TD2)."""
    from .gather import refusal
    return refusal(link, target, first=True) is None


_UNSET = object()


def check(top: Path, follow=_UNSET) -> Found:
    """The links that leave the package at `top`: the ones followed and the ones not,
    each with why. `follow` defaults to what the command was given (`following`)."""
    follow = _current if follow is _UNSET else follow
    top = Path(top)
    insides = [real(top)]
    found = Found()
    todo = scan(top, insides)
    workspace, none_why = workspace_limit() if follow else (None, None)
    seen = set()
    while todo:
        link, target = todo.pop(0)
        if not follow:
            found.refused.append(Refused(link, target, "TeamRunner does not follow a link out of the package "
                                         "unless you give --follow-links", GATHER_OR_FLAG))
            continue
        if workspace is None:
            found.refused.append(Refused(link, target, none_why, SET_WORKSPACE))
            continue
        why = never(link, target, top, workspace)
        if why:  # said before the `ui` list below, whose "restart" could never help (review TB29)
            fix = ("run `teamrunner gather` to copy it into the package" if _gatherable(link, target)
                   else "remove the link, or put a copy of what it leads to in the package yourself")
            found.refused.append(Refused(link, target, f"not followed, even with --follow-links: {why}", fix))
            continue
        if follow.only is not None and link not in follow.only:
            found.refused.append(Refused(link, target, "it was not there when `teamrunner ui --follow-links` "
                                         "started, so it is not followed",
                                         "restart `teamrunner ui --follow-links` to follow it, or run "
                                         "`teamrunner gather` to copy it into the package"))
            continue
        found.followed.append((link, target))
        if target.is_dir() and target not in seen:
            seen.add(target)
            insides.append(target)
            todo += scan(top, insides, start=link)  # a link in a shared folder may lead anywhere
    return found


def loops_back(top: Path, path: Path) -> bool:
    """A folder link whose real folder is one of the folders it sits in: walking it never ends."""
    if not path.is_dir():
        return False
    real = os.path.realpath(path)
    parts = path.parent.relative_to(top).parts
    return any(os.path.realpath(top.joinpath(*parts[:i])) == real for i in range(len(parts) + 1))
