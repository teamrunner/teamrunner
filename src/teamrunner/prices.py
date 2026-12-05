# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Prices (D118, D120): what a run's tokens and tool calls are counted at.

Providers report tokens, never prices, so every cost is an estimate: exact
counts times a list price. The price comes from, in order:

1. the `price_overrides:` part of `~/.teamrunner/settings.yaml` (D182), which the
   person edits (a negotiated rate, a new model, a changed list price); an
   older `~/.teamrunner/prices.yaml` is still read while settings.yaml has
   no `price_overrides:`, with a note to move it;
2. for models, the price table of the installed LiteLLM (never downloaded:
   see `__init__`); for tools, TeamRunner's built-in price.

Every run records which price it used for what, and where it came from.

    # ~/.teamrunner/settings.yaml
    price_overrides:              # US dollars
      models:                     # per million tokens
        openai/gpt-6-luna: {input: 0.10, output: 0.50}
      tools:                      # per call
        web_search_brave: 0.005
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .keys import key_file


def prices_file() -> Path:
    """The older file, read only while settings.yaml has no `price_overrides:` (D182)."""
    return key_file().parent / "prices.yaml"


@dataclass
class Prices:
    models: dict[str, tuple[float, float]] = field(default_factory=dict)  # per million tokens: in, out
    tools: dict[str, float] = field(default_factory=dict)  # per call
    problems: list[str] = field(default_factory=list)
    path: Path | None = None
    notes: list[str] = field(default_factory=list)  # said, but not in the way of a run
    part: bool = False  # read from settings.yaml's `price_overrides:`, not a file of prices alone

    @property
    def shown(self) -> str:
        from .settings import settings_file, shown
        if self.part or self.path is None:
            return f"{shown(self.path or settings_file())} (under `price_overrides:`)"
        return shown(self.path)


def _number(value) -> bool:
    import math  # `.inf` is a float in YAML: as a price it would make every estimate infinite
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and math.isfinite(value)


def load_prices(path: Path | None = None) -> Prices:
    """The person's prices: settings.yaml's `price_overrides:`, or the older prices.yaml while that part
    is missing; `path` reads a file of prices alone, as prices.yaml was."""
    from .settings import SettingsProblem, has_part, part, settings_file, shown
    if path is None and has_part("price_overrides"):
        prices = Prices(path=settings_file(), part=True)
        try:
            data = part("price_overrides")
        except SettingsProblem as e:
            prices.problems.append(str(e))
            return prices
        return _read(data, prices)
    old = path is None
    path = path or prices_file()
    if not path.is_file():
        return Prices() if old else Prices(path=path)
    prices = Prices(path=path)
    if old:
        prices.notes.append(f"price overrides now belong in {shown()}, under `price_overrides:`; {prices.shown} is still read "
                            "until you move them there (indent its lines under `price_overrides:`)")
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except YAMLError as e:
        prices.problems.append(f"{prices.shown} is not valid YAML: {e}")
        return prices
    return _read(data, prices)


def _read(data, prices: Prices) -> Prices:
    where = prices.shown
    data = data or {}
    if not isinstance(data, dict) or set(data) - {"models", "tools"}:
        prices.problems.append(f"{where} holds `models:` and `tools:`, and nothing else")
        return prices
    for part in ("models", "tools"):
        if not isinstance(data.get(part) or {}, dict):
            prices.problems.append(f"{where}: under `{part}:` write one `name: price` line each")
            return prices
    for model, price in (data.get("models") or {}).items():
        if (isinstance(price, dict) and set(price) == {"input", "output"}
                and _number(price["input"]) and _number(price["output"]) and "/" in str(model)):
            prices.models[str(model)] = (float(price["input"]), float(price["output"]))
        else:
            prices.problems.append(f"{where}: `{model}` should be `provider/name: {{input: 0.10, output: 0.50}}`, "
                                   "dollars per million tokens")
    for tool, price in (data.get("tools") or {}).items():
        if _number(price):
            prices.tools[str(tool)] = float(price)
        else:
            prices.problems.append(f"{where}: `{tool}` should be a price per call in dollars, such as 0.005")
    return prices


def litellm_version() -> str:
    try:
        return version("litellm")
    except Exception:
        return "?"


def model_price(model: str, prices: Prices) -> dict:
    """The price a model's tokens will be counted at, and where it comes from."""
    if model == "teamrunner/demoLLM":
        return {"input_per_million": 0.0, "output_per_million": 0.0,
                "source": "TeamRunner-sponsored demo (free to you)"}
    if model in prices.models:
        i, o = prices.models[model]
        return {"input_per_million": i, "output_per_million": o, "source": prices.shown}
    if model.startswith("ollama/"):
        return {"input_per_million": 0.0, "output_per_million": 0.0, "source": "a local model"}
    import litellm
    name = model.split("/", 1)[1]
    row = litellm.model_cost.get(model) or litellm.model_cost.get(name) or {}
    if "input_cost_per_token" not in row:
        return {"input_per_million": None, "output_per_million": None,
                "source": f"not in LiteLLM {litellm_version()}'s table; add it to {prices.shown}"}
    return {"input_per_million": round(row["input_cost_per_token"] * 1e6, 6),
            "output_per_million": round(row.get("output_cost_per_token", 0) * 1e6, 6),
            "source": f"LiteLLM {litellm_version()}'s price table"}


def unpriced_note(models: list[str], prices: Prices) -> str:
    """What to say when a model has no list price: its cost is unknown, and how the person
    adds the price themselves. One wording everywhere it is said."""
    names = ", ".join(models)
    return (f"{names} {'has' if len(models) == 1 else 'have'} no list price, so its cost shows as unknown "
            f"($?); what the provider charges is still recorded when it says. To count it, add the price to "
            f"{prices.shown}, in US dollars per million tokens: "
            + (f"`models: {{{models[0]}: {{input: …, output: …}}}}`" if prices.path and not prices.part
               else f"`price_overrides: {{models: {{{models[0]}: {{input: …, output: …}}}}}}`"))


def tool_price(tool: str, built_in: float, prices: Prices) -> dict:
    if tool in prices.tools:
        return {"per_call": prices.tools[tool], "source": prices.shown}
    return {"per_call": built_in, "source": "TeamRunner's built-in price"}
