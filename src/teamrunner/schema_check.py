# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Check a file's values against its JSON Schema, in plain words (D26).

The schemas in `schemas/` are the machine-checkable form of SPEC.md. Each
node that can fail carries an `x-expect` phrase ("a whole number, 1 or
more"), which becomes the error message; a person never sees JSON Schema's
own wording.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files

from jsonschema import Draft202012Validator

from .loader import Doc


@cache
def validator(name: str) -> Draft202012Validator:
    schema = json.loads(files("teamrunner.schemas").joinpath(f"{name}.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def plain(value):
    """ruamel's round-trip types as plain Python, for the schema checker."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    # YAML reads an unquoted `2026-01-01` as a date, which cannot be written to a record or
    # put in a prompt as it stands (review 2026-11-21, NC3): it is the text the person wrote.
    return value if isinstance(value, (bytes, tuple, set)) else str(value)


def _shown(value) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 60 else text[:57] + "..."


_TYPE_WORDS = {"string": "text", "integer": "a whole number", "number": "a number",
               "boolean": "`true` or `false`", "array": "a list", "object": "settings in braces"}


def _setting(path) -> str:
    return ".".join(str(p) for p in path)


def check_schema(doc: Doc, schema: str, problems, only: set[str] | None = None) -> bool:
    """Report every value that does not fit. `only` limits it to these words
    (the ones check_words let through). Returns True if all fit."""
    data = plain(doc.data)
    if only is not None:
        data = {k: v for k, v in data.items() if k in only}
    ok = True
    for err in sorted(validator(schema).iter_errors(data), key=lambda e: list(map(str, e.path))):
        ok = False
        path = list(err.path)
        expect = err.schema.get("x-expect") if isinstance(err.schema, dict) else None
        if expect is None and err.validator == "enum":  # in words, not "'html' is not one of ['pdf']" (ND8)
            allowed = [f"`{v}`" for v in err.schema["enum"]]
            expect = allowed[0] if len(allowed) == 1 else "one of " + ", ".join(allowed)
        if "propertyNames" in err.schema_path:
            # a key that does not fit: err.instance is the key itself
            problems.error(doc.path, f"`{err.instance}` under `{_setting(path)}` should be "
                           f"{expect or 'one word'}",
                           line=doc.line(*path, err.instance), value=str(err.instance))
        elif path and isinstance(path[-1], int):  # an item of a list, not `types.0` (review 2026-12-04, ND8)
            if expect is None and err.validator == "type":
                expect = _TYPE_WORDS.get(str(err.validator_value), "something else")
            item = err.instance if isinstance(err.instance, str) else _shown(err.instance)
            problems.error(doc.path, f"`{item}` in `{_setting(path[:-1])}` should be "
                           f"{expect or err.message}", line=doc.line(*path[:-1]), value=_shown(err.instance))
        elif err.validator == "required" and not path:
            missing = err.message.split("'")[1]
            problems.error(doc.path, f"`{missing}:` is missing", line=1,
                           fix=f"add a `{missing}:` line")
        else:
            problems.error(doc.path,
                           f"`{_setting(path)}` should be {expect or err.message}",
                           line=doc.line(*path), value=_shown(err.instance))
    return ok
