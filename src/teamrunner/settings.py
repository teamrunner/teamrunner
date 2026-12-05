# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Settings (D182): this computer's TeamRunner settings, in one file the person
can read and edit, `~/.teamrunner/settings.yaml`. No secrets: keys stay in
`.env` (D99) and sign-ins in `sign-ins/` (D171), and the notes TeamRunner keeps
for itself (install id, version check, crash reports) stay in their own files.

    # ~/.teamrunner/settings.yaml
    diagrams: down            # or: across
    price_overrides:          # US dollars; replace LiteLLM's list prices or the built-in ones (D120)
      models:                 # per million tokens
        openai/gpt-6-luna: {input: 0.10, output: 0.50}
      tools:                  # per call
        web_search_brave: 0.005
    connections:              # D171
      gmail: {url: https://gmailmcp.googleapis.com/mcp/v1, sign_in: google}

Each part is read on its own, so a mistake under `price_overrides:` never stops the
connections. TeamRunner writes one part at a time and keeps the person's
comments and the other parts; it refuses to write while the file cannot be
read, so a half-typed edit is never overwritten.
"""

from __future__ import annotations

import os
from io import StringIO
from pathlib import Path

FILE = "settings.yaml"
PARTS = ("diagrams", "price_overrides", "connections")
DIAGRAMS = ("down", "across")

HEADER = ("# This computer's TeamRunner settings. No secrets: keys are in .env and\n"
          "# sign-ins in sign-ins/. TeamRunner keeps your comments when it changes a part.\n")


class SettingsProblem(ValueError):
    """The settings file cannot be read. The message is for the person, whole."""


def home() -> Path:
    place = os.environ.get("TEAMRUNNER_HOME")
    return Path(place) if place else Path.home() / ".teamrunner"


def settings_file() -> Path:
    return home() / FILE


def shown(path: Path | None = None) -> str:
    """The file as the person would type it: `~/.teamrunner/settings.yaml`."""
    path = path or settings_file()
    try:
        return f"~/{path.relative_to(Path.home()).as_posix()}"
    except ValueError:
        return str(path)


def _yaml():
    from ruamel.yaml import YAML
    yaml = YAML()  # round trip: comments and order survive a write
    yaml.default_flow_style = False
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _load(path: Path):
    from ruamel.yaml.comments import CommentedMap
    if not path.is_file():
        return CommentedMap()
    try:
        data = _yaml().load(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise SettingsProblem(f"{shown(path)} is not valid YAML: {e}") from e
    if data is None:
        return CommentedMap()
    if not isinstance(data, dict):
        raise SettingsProblem(f"{shown(path)} should hold named parts, such as `price_overrides:` and `connections:`")
    return data


def part(name: str):
    """One part of the file, or None when it is not there."""
    return _load(settings_file()).get(name)


def has_part(name: str) -> bool:
    try:
        return name in _load(settings_file())
    except SettingsProblem:
        return True  # it may be there: never fall back to an older file over a broken one


def unknown_parts() -> list[str]:
    """Names at the top of the file that TeamRunner does not read, such as a misspelt `diagram:`."""
    try:
        return [str(k) for k in _load(settings_file()) if k not in PARTS]
    except SettingsProblem:
        return []


def write_part(name: str, value) -> None:
    """Set one part, or remove it with None, keeping everything else in the file. `value` may
    be a function: it is given the part as it is (with its comments, or None) and returns the
    part to keep, so a part can be changed in place (review 2026-12-04, TB31)."""
    if name not in PARTS:
        raise SettingsProblem(f"`{name}` is not a part of {shown()}")
    path = settings_file()
    try:
        data = _load(path)
    except SettingsProblem as e:  # never write over an edit that cannot be read
        raise SettingsProblem(f"{e}\nFix it first, so TeamRunner does not write over your edit.") from e
    if callable(value):
        value = value(data.get(name))
    if value is None:
        data.pop(name, None)
    else:
        data[name] = value
    out = StringIO()
    if data:
        _yaml().dump(data, out)
    _write_private(path, (HEADER if not path.is_file() else "") + out.getvalue())


def _write_private(path: Path, text: str) -> None:
    """Written whole and readable only by its owner, as the key file is (keys.save_key)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    os.replace(temporary, path)
    path.chmod(0o600)


# --- diagrams -----------------------------------------------------------------------------

def diagram_direction() -> str:
    """`down` (the default) or `across`: which way flow diagrams are drawn, everywhere."""
    try:
        value = part("diagrams")
    except SettingsProblem:
        return "down"
    return value if value in DIAGRAMS else "down"


def set_diagram_direction(value: str) -> None:
    if value not in DIAGRAMS:
        raise SettingsProblem(f"`diagrams:` is `down` or `across`, not `{value}`")
    write_part("diagrams", value)


def notes() -> list[str]:
    """What the person should know about the file that would otherwise pass silently."""
    found = [f"{shown()}: TeamRunner does not read `{name}:`; it reads "
             + ", ".join(f"`{p}:`" for p in PARTS) for name in unknown_parts()]
    try:
        value = part("diagrams")
    except SettingsProblem as e:
        return [str(e)]
    if value is not None and value not in DIAGRAMS:
        found.append(f"{shown()}: `diagrams:` is `down` or `across`; drawing them down")
    old = home() / "connections.yaml"
    if old.is_file() and not has_part("connections"):
        found.append(f"connections now belong in {shown()}, under `connections:`; {shown(old)} is still read "
                     "until you move them there (indent its lines under `connections:`)")
    return found
