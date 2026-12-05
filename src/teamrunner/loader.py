# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Read a package from disk: team folders, member files, model profiles.

Loading only reads and records what is there, with line numbers; deciding
whether it is right is validate's job. YAML is read as YAML 1.2, so `no`
and `on` stay strings (D21), and no tag ever constructs an object.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

from .problems import Problems

TEAM_FILE = "team.yaml"
CHAIR_FILE = "chair.md"
MANAGER_FILE = "manager.md"
WHITEBOARD_FILE = "whiteboard.yaml"
# Reserved folders at the top of a package (D66, D69, D93).
TOOLS_DIR, MODELS_DIR, RUNS_DIR = "tools", "models", "runs"

TAB_PROBLEM = "found character '\\t' that cannot start any token"


class IndentingTab(Exception):
    """A tab that indents a line: YAML cannot tell how deep it goes, so it is not guessed."""

    def __init__(self, line: int, text: str):
        super().__init__(f"line {line + 1} is indented with a tab")
        self.line, self.text = line, text  # 0-based, as ruamel counts; the line as written


def load_tabs_as_spaces(load, text: str):
    """`load(text)`, reading a tab between words or tokens as a space. YAML allows a
    tab there (after `key:`, inside a plain value, at a line's end), but ruamel stops
    at it; editors put them in without showing them. A tab in quotes or block text
    never reaches here, and stays a tab. A tab that indents a line raises IndentingTab."""
    for _ in range(text.count("\t") + 1):
        try:
            return load(text)
        except YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            if (getattr(e, "problem", None) != TAB_PROBLEM or mark is None
                    or not 0 <= mark.index < len(text) or text[mark.index] != "\t"):
                raise
            start = text.rfind("\n", 0, mark.index) + 1
            end = text.find("\n", mark.index)
            line = text[start:end if end >= 0 else len(text)]
            if not text[start:mark.index].strip() and line.strip():
                raise IndentingTab(mark.line, line) from e
            text = text[:mark.index] + " " + text[mark.index + 1:]
    return load(text)


class ThreadYAML:
    """A round-trip YAML reader and writer, one per thread. ruamel's parser keeps
    its state on the YAML object, so one shared by an experiment's runs, which
    read their files at the same time, mixes their parses up."""

    def __init__(self, **settings):
        self._settings = settings
        self._local = threading.local()

    def _own(self) -> YAML:
        mine = getattr(self._local, "yaml", None)
        if mine is None:
            mine = YAML(typ="rt")
            for name, value in self._settings.items():
                setattr(mine, name, value)
            self._local.yaml = mine
        return mine

    def load(self, text):
        return load_tabs_as_spaces(self._own().load, text)

    def dump(self, data, stream) -> None:
        self._own().dump(data, stream)


_yaml = ThreadYAML()


@dataclass
class Doc:
    """A YAML mapping read from a file, with a way to find its lines."""

    path: Path
    data: CommentedMap
    line_offset: int  # file line of the YAML's first line, 1-based

    def line(self, *keys) -> int | None:
        """The file line of a key (or a nested key path), 1-based."""
        node, line = self.data, None
        for key in keys:
            if isinstance(node, CommentedMap) and key in node:
                line = node.lc.key(key)[0]
                node = node[key]
            elif isinstance(node, CommentedSeq) and isinstance(key, int) and key < len(node):
                line = node.lc.item(key)[0]
                node = node[key]
            else:
                break
        return None if line is None else line + self.line_offset


@dataclass
class Member:
    path: Path
    name: str
    front: Doc
    body: str
    body_line: int  # file line where the body starts

    @property
    def kind(self) -> str:
        return self.front.data.get("kind", "llm")


@dataclass
class Team:
    folder: Path
    doc: Doc | None  # team.yaml; None when it could not be read
    members: list[Member] = field(default_factory=list)
    chair: Path | None = None
    manager: Path | None = None
    whiteboard: Path | None = None
    subteams: list["Team"] = field(default_factory=list)
    retired_files: list[Path] = field(default_factory=list)
    broken: list[Path] = field(default_factory=list)  # member files that could not be read
    notes: list[Path] = field(default_factory=list)  # .md files with no settings block: not members (D91)

    @property
    def name(self) -> str:
        if self.doc and isinstance(self.doc.data.get("name"), str):
            return self.doc.data["name"]
        return self.folder.name


@dataclass
class Package:
    top: Path
    team: Team  # the team that was asked for (the package top or a subteam)
    top_team: Team
    models: dict[str, Doc]  # profile filename -> its doc
    links_outside: list[tuple[Path, Path]]  # (link, where it points): the ones followed (D183)
    has_tools_dir: bool


def member_name(path: Path) -> str:
    """A member's name is its file stem without a numeric prefix (D59, D87)."""
    return re.sub(r"^[0-9_]+", "", path.stem)


def _walk_up(folder: Path) -> Path:
    while (folder.parent / TEAM_FILE).is_file() and folder.parent != folder:
        folder = folder.parent
    return folder


def find_top(folder: Path) -> Path:
    """Walk up while the parent folder is a team too (D69).

    A subteam that is itself a link out of its package is reached through the package, as
    written: its top is the package's, so the link counts as one that leaves it (D183).
    Otherwise the folder is walked up where it really is."""
    written = _walk_up(Path(os.path.abspath(folder))).resolve()
    real = Path(folder).resolve()
    if not real.is_relative_to(written):
        return written
    return _walk_up(real)


def read_file(path: Path, problems: Problems) -> str | None:
    """A team file's text, or None with a problem line saying why not (review 2026-11-16,
    C5, C6). UTF-8, with a leading byte-order mark dropped: Windows Notepad writes one,
    and it would hide a member file's opening `---`. Line endings become `\n`, as
    `read_text` makes them, so a file saved on Windows reads the same everywhere."""
    try:
        data = path.read_bytes()
    except OSError as e:
        problems.error(path, f"{path.name} cannot be read: {e.strerror or e}",
                       fix="check that the file is there and that you may read it")
        return None
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as e:
        problems.error(path, f"{path.name} is not UTF-8 text", line=data[:e.start].count(b"\n") + 1,
                       fix="save it as UTF-8 (in Notepad: Save as, then Encoding: UTF-8)")
        return None


def read_yaml(path: Path, problems: Problems, text: str | None = None, line_offset: int = 1):
    """Parse YAML into a mapping Doc, or record why not and return None."""
    if text is None:
        text = read_file(path, problems)
        if text is None:
            return None
    try:
        data = _yaml.load(text)
    except IndentingTab as e:
        problems.error(path, "this line is indented with a tab; YAML needs spaces to indent",
                       line=e.line + line_offset,
                       fix="replace the tab at the start of the line with spaces, as many as the lines around it use")
        return None
    except YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        line = mark.line + line_offset if mark else None
        problems.error(path, f"this is not valid YAML: {getattr(e, 'problem', None) or e}",
                       line=line, fix="check the indentation and quoting on this line")
        return None
    if data is None:
        data = CommentedMap()
    if not isinstance(data, CommentedMap):
        problems.error(path, "this file should hold `name: value` lines, one per setting",
                       line=line_offset)
        return None
    return Doc(path, data, line_offset)


def split_frontmatter(text: str):
    """Return (frontmatter text, body, body's first line), or None if there is
    no block. An unclosed block comes back with a body of None."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return "".join(lines[1:i]), "".join(lines[i + 1:]), i + 2
    return "".join(lines[1:]), None, len(lines) + 1


def read_member(path: Path, problems: Problems) -> Member | None:
    text = read_file(path, problems)
    if text is None:
        return None
    parts = split_frontmatter(text)
    if parts is None:
        return None  # a .md without frontmatter is a note, not a member (D91)
    front_text, body, body_line = parts
    if body is None:
        problems.error(path, "the settings block at the top is never closed",
                       line=1, fix="add a line with just `---` after the settings")
        return None
    doc = read_yaml(path, problems, front_text, line_offset=2)
    if doc is None:
        return None
    return Member(path, member_name(path), doc, body, body_line)


def _skipped(path: Path, skip: frozenset) -> bool:
    """`path` is one of the refused links in `skip`, by the disk's own idea of sameness: on a disk
    that ignores case, `team.yaml` opens the link listed as `Team.yaml` (review of the fixes, PS5)."""
    if path in skip:
        return True
    try:
        mine = os.lstat(path)
    except OSError:
        return False
    for other in skip:
        try:
            if os.path.samestat(mine, os.lstat(other)):
                return True
        except OSError:
            continue
    return False


def read_team(folder: Path, problems: Problems, is_top: bool, above: frozenset = frozenset(),
              skip: frozenset = frozenset()) -> Team:
    # A team.yaml that is a refused link is not read either (review 2026-12-04, TS10).
    doc = None if _skipped(folder / TEAM_FILE, skip) else read_yaml(folder / TEAM_FILE, problems)
    team = Team(folder, doc)
    above = above | {folder.resolve()}
    for entry in sorted(folder.iterdir()):
        name = entry.name
        if name.startswith(".") or (is_top and name in (TOOLS_DIR, MODELS_DIR, RUNS_DIR)) or entry in skip:
            continue  # a link out of the package that is not followed is not read (D183)
        if entry.is_dir():
            if (entry / TEAM_FILE).is_file():
                if entry.resolve() in above:  # a link back up: followed, it never ends (NC7)
                    problems.error(entry, "this is a link to a folder this team is inside, so the team "
                                   "would contain itself", fix="remove the link")
                else:
                    team.subteams.append(read_team(entry, problems, is_top=False, above=above, skip=skip))
            continue
        if name == CHAIR_FILE:
            team.chair = entry
        elif name == MANAGER_FILE:
            team.manager = entry
        elif name == WHITEBOARD_FILE:
            team.whiteboard = entry
        elif name in ("pathways.yaml", "state.yaml"):
            team.retired_files.append(entry)
        elif entry.suffix == ".md":
            before = len(problems)
            member = read_member(entry, problems)
            if member:
                team.members.append(member)
            elif len(problems) > before:
                team.broken.append(entry)
            else:
                team.notes.append(entry)
    return team


def _find_team(team: Team, folder: Path) -> Team | None:
    if team.folder.resolve() == folder:
        return team
    for sub in team.subteams:
        hit = _find_team(sub, folder)
        if hit:
            return hit
    return None


def load_package(folder: Path, problems: Problems, skip: frozenset = frozenset(),
                 followed: list[tuple[Path, Path]] | None = None) -> Package:
    """Load the package holding `folder`, which must be a team folder. The links in `skip`
    lead out of the package and are not followed, so nothing is read through them (D183);
    `followed` are the ones that are."""
    top = find_top(folder)
    folder = folder.resolve()
    top_team = read_team(top, problems, is_top=True, skip=skip)
    models = {}
    models_dir = top / MODELS_DIR
    if models_dir.is_dir() and not _skipped(models_dir, skip):
        for path in sorted(models_dir.glob("*.yaml")):
            if path in skip:
                continue
            doc = read_yaml(path, problems)
            if doc is not None:
                models[path.name] = doc
    return Package(
        top=top,
        team=_find_team(top_team, folder) or top_team,
        top_team=top_team,
        models=models,
        links_outside=list(followed or []),
        has_tools_dir=(top / TOOLS_DIR).is_dir(),
    )
