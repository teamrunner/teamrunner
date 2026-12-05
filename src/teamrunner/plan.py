# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""`teamrunner experiment <folder> --plan` (D138 (4)): what would run, in what
order, and about what it would cost — built and checked, and nothing spent.
"""

from __future__ import annotations

import os
from pathlib import Path

from .build import _team
from .estimate import REPLY_TOKENS, WALKS, Estimate, estimate
from .experiment import (LATER, Experiment, _draw, build, differences, plan_runs, read_experiment)
from .prices import load_prices
from .problems import ERROR

# D138 (6): how the estimate is shown against the ceiling, `max_cost_usd`.
HARD_AT = 0.6  # above this share, a line says the ceiling is hard and how to raise it
WARN_AT = 0.9  # above this share, a warning that the experiment may stop incomplete
RAISE = "To allow more: --max-cost <usd>"


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return Path(os.path.relpath(path, root)).as_posix()


def _money(x: float | None) -> str:
    if x is None:
        return "unknown"
    return f"${x:,.4f}" if x < 0.1 else f"${x:,.2f}"


def report_problems(exp: Experiment, out) -> bool:
    """Print what stops the experiment; True when nothing does."""
    root, say = exp.folder, out.say
    title = exp.name or exp.folder.name
    if exp.later:
        say(out.paint.red(f"✗ {title} needs what {LATER}, so it cannot run yet:"))
        # experiment.md's own lines first, then the team's files
        for file, line, what in sorted(exp.later, key=lambda t: (t[0] != exp.path, str(t[0]), t[1] or 0)):
            where = _rel(file, root) + (f":{line}" if line else "")
            say(f"  - {what}  {out.paint.dim('(' + where + ')')}")
    errors = [p for p in exp.problems if p.level == ERROR]
    if errors:
        say(out.paint.red(f"✗ {title} has {len(errors)} problem{'s' if len(errors) != 1 else ''} to fix first:"))
        for p in sorted(errors, key=lambda p: (str(p.file), p.line or 0)):
            say(f"  {out.paint.red('✗')} {_where(p, root)}  {p.message}")
            if p.fix:
                say(f"      {out.paint.dim(p.fix)}")
    return not (exp.later or errors)


def _where(p, root: Path) -> str:
    return p.where(root) if p.file.is_relative_to(root) else _rel(p.file, root) + (f":{p.line}" if p.line else "")


def ceiling_words(limit: float, limit_from: str | None = None) -> str:
    """The ceiling as it is shown everywhere (D151 (3)): the whole experiment's."""
    return f"{_money(limit)} for the whole experiment, running and judging" + (f" ({limit_from})" if limit_from else "")


def say_estimate(out, est: float | None, limit: float | None, spent: float = 0.0,
                 lead: str = "Estimated cost", brief: bool = False, limit_from: str | None = None) -> bool:
    """The estimate against the ceiling, in one to three lines (`brief`: the first only).
    True when it is over the ceiling; the caller says what that means where it is."""
    say, paint = out.say, out.paint
    if est is None:
        say(f"{lead} unknown")
        return False
    if est <= 0:
        return False
    already = f" ({_money(spent)} already spent)" if spent else ""
    if limit is None:
        say(f"{lead} ≈ {_money(est)}{already}")
        if brief:
            return False
        say(paint.yellow("  ! no max_cost_usd: nothing caps what this spends"))
        return False
    share = est / limit
    say(f"{lead} ≈ {_money(est)}{already}. {share:.0%} of the ceiling: {ceiling_words(limit, limit_from)}")
    if share > 1 or brief:
        return share > 1
    if share > HARD_AT:
        say(f"  The ceiling is hard: runs stop before passing it. {RAISE}")
    if share > WARN_AT:
        say(paint.yellow("  ! close to the ceiling: the experiment may stop incomplete"))
    return False


def litellm_max_lines(exp: Experiment) -> list[str]:
    """One line for each model some member uses with no `max_tokens`: LiteLLM's
    maximum is what the ceiling sets aside, and what "at most" counts."""
    from .ceiling import max_reply
    found: dict[str, list[str]] = {}
    for cond in exp.conditions:
        for m in _team(cond.report).members.values():
            if m.kind == "toolkeeper":
                continue
            for choice in m.choices:
                if "max_tokens" not in choice.params:
                    names = found.setdefault(choice.model.value, [])
                    if m.name not in names:
                        names.append(m.name)
    lines = []
    for model, names in found.items():
        most = max_reply(model, {})
        what = (f"LiteLLM's maximum is used: {most:,} tokens a reply" if most else
                f"LiteLLM does not know its maximum either: counted at ≈{REPLY_TOKENS}")
        lines.append(f"{', '.join(names)} ({model}): no max_tokens, so {what}")
    return lines


def ceiling_of(exp: Experiment, max_cost: float | None) -> tuple[float | None, str | None]:
    """The ceiling and where it was set: `--max-cost` replaces `max_cost_usd`."""
    if max_cost is not None:
        return max_cost, "--max-cost"
    limit = exp.limits.get("max_cost_usd")
    return limit, ("experiment.md" if limit is not None else None)


def plan(folder: Path, out, prices=None, walks: int = WALKS, max_cost: float | None = None) -> int:
    """Print the plan. Returns the exit code: 0 ready, 1 not."""
    exp = read_experiment(folder)
    build(exp)  # even with problems in experiment.md, so every one is found at once
    root = exp.folder
    say = out.say
    title = exp.name or exp.folder.name
    if not report_problems(exp, out):
        return 1
    warnings = [p for p in exp.problems if p.level != ERROR]

    n_cond, reps = len(exp.conditions), exp.replications
    factors = ""
    if exp.factors:
        factors = " (" + " × ".join(f"{f}: {len(levels)}" for f, levels in exp.factors.items()) + ")"
    say(f"{title} · {n_cond} conditions{factors} × {reps} replications = {exp.runs} runs · seed {exp.seed}")
    say("")

    say("Conditions")
    width = max(len(c.name) for c in exp.conditions)
    for c in exp.conditions:
        if c.generated:
            n = len(c.changes)
            where = f"{_rel(c.folder, root)}/  built from {_rel(c.base, root)}, {n} change{'s' if n != 1 else ''}"
        else:
            where = f"{_rel(c.folder, root)}  as written (the folder is not changed)"
        say(f"  {c.name:<{width}}  {where}")
        say(f"  {'':<{width}}  {out.paint.dim('study hash ' + c.study_hash[:19] + '…')}")
    say("")

    say("Differences, file by file")
    first = exp.conditions[0]
    for c in exp.conditions[1:]:
        diffs = differences(first, c)
        say(f"  {first.name} → {c.name}:" + ("" if diffs else "  none — the same team"))
        for d in diffs:
            say(f"    {d.file:<24} {d.kind:<8} {out.paint.dim(d.detail)}".rstrip())
    say("")

    say(f"Order of runs: permuted rounds from seed {exp.seed}, each round one run of every condition")
    slots = plan_runs(exp)
    rounds = {}
    for s in slots:
        rounds.setdefault(s.round, []).append(s)
    for r, row in rounds.items():
        say(f"  round {r:>3}  " + " · ".join(s.condition for s in row))
    say("")

    prices = prices if prices is not None else load_prices()
    _estimate(exp, out, prices, walks, *ceiling_of(exp, max_cost))
    for problem in prices.problems:  # the estimate above used list prices instead (review 2026-12-04, TB16)
        say(out.paint.red(f"✗ {prices.shown}  {problem}"))
        say(out.paint.yellow("! the estimate uses list prices; a real run will not start until this is fixed"))
    for w in warnings:
        say(out.paint.yellow(f"! {_where(w, root)}  {w.message}"))
    needed = keys_needed(exp)
    if needed:  # so a missing key is known before the first real run, not at it
        say("Keys needed: " + ", ".join(f"{name} ({'found' if e['found'] else 'missing'})"
                                        for name, e in needed.items()))
        if say_missing_keys(out, needed):
            say(out.paint.yellow("! a real run will not start until every key is found; "
                                 "--rehearse needs none"))
    say(out.paint.dim("Nothing was run and nothing was spent."))
    return 0


def keys_needed(exp: Experiment, members: bool = True, evaluators: bool = True) -> dict[str, dict]:
    """Every key the experiment's runs and evaluations need, each once: who needs it (the
    conditions, the evaluators) and whether it is found, looked up as a run looks it up.
    One place for `--plan`, the check before round 1 and the page (review 2026-11-21, ND7)."""
    from .checks import needed_keys
    from .keys import PROVIDER_KEYS, find_keys
    from .loader import find_top
    from .metrics import Evaluator
    found: dict[str, dict] = {}
    if members:
        for c in exp.conditions:
            if c.report is None or not c.report.ok or c.folder is None:
                continue
            names = needed_keys(_team(c.report))
            missing = set(find_keys(names, find_top(c.folder), None).missing)
            for name in names:
                entry = found.setdefault(name, {"who": [], "found": True})
                entry["who"].append(c.name)
                entry["found"] = entry["found"] and name not in missing
    if evaluators:
        for ev in [m for m in exp.measures if isinstance(m, Evaluator)]:
            name = PROVIDER_KEYS.get(ev.model.split("/", 1)[0])
            if name:
                entry = found.setdefault(name, {"who": [], "found": name not in find_keys([name], None, None).missing})
                entry["who"].append(f"the evaluator {ev.name}")
    return found


def say_missing_keys(out, needed: dict[str, dict]) -> bool:
    """Name every missing key and who needs it, as `validate` words it. True when any is missing."""
    missing = {name: e for name, e in needed.items() if not e["found"]}
    for name, entry in missing.items():
        out.say(f"  {name}: needed by {', '.join(entry['who'])}; not found in ~/.teamrunner/.env, "
                "your shell or the package")
    if missing:
        out.say("  add each to ~/.teamrunner/.env as NAME=value, or with Set up keys in `teamrunner ui`")
    return bool(missing)


def per_run(exp: Experiment, prices, walks: int = WALKS, reply_tokens: int | None = REPLY_TOKENS
            ) -> dict[str, Estimate]:
    """Each condition's estimate for one run, from rehearsal walks of its flow."""
    out = {}
    for c in exp.conditions:
        seeds = [_draw("teamrunner/estimate/v1", exp.seed, c.name, i) % (2 ** 32) for i in range(walks)]
        out[c.name] = estimate(_team(c.report), c.inputs, seeds if reply_tokens else seeds[:2], prices, reply_tokens)
    return out


def costs(exp: Experiment, prices, walks: int = WALKS) -> dict:
    """The estimate's figures: each condition's typical run, the whole experiment typically
    and at most, and evaluating. What `--plan` prints and the browser page shows."""
    typical = per_run(exp, prices, walks)
    worst = per_run(exp, prices, walks, reply_tokens=None)
    reps = exp.replications

    def total(table):
        costs = [e.per_run_usd for e in table.values()]
        return None if any(x is None for x in costs) else sum(costs) * reps

    est, most = total(typical), total(worst)
    from .evaluate import estimate_one
    from .metrics import Evaluator
    evaluators = [m for m in exp.measures if isinstance(m, Evaluator)]
    evaluating = 0.0
    for ev in evaluators:
        for name, e in typical.items():
            one = estimate_one(ev, e.tokens_out, prices)
            evaluating = None if one is None or evaluating is None else evaluating + one * ev.evaluations * reps
    if est is not None:
        est = None if evaluating is None else est + evaluating
    return {"typical": typical, "estimate": est, "most": most, "evaluating": evaluating,
            "evaluators": evaluators, "evaluations": sum(ev.evaluations for ev in evaluators) * exp.runs,
            "unpriced": sorted({m for e in typical.values() for m in e.unpriced})}


def _estimate(exp: Experiment, out, prices, walks: int, ceiling: float | None, ceiling_from: str | None = None) -> None:
    say = out.say
    c = costs(exp, prices, walks)
    typical, est, most, evaluating, evaluators = (c["typical"], c["estimate"], c["most"], c["evaluating"],
                                                  c["evaluators"])
    reps = exp.replications
    if say_estimate(out, est, ceiling, limit_from=ceiling_from):
        say(out.paint.yellow(f"  ! over the ceiling: a run would not start. {RAISE}"))
    width = max(len(n) for n in typical)
    for name, e in typical.items():
        say(f"  {name:<{width}}  ≈ {_money(e.per_run_usd)} a run × {reps}"
            f"   {out.paint.dim(f'{e.calls:.0f} calls, ≈ {e.tokens_in:,} tokens in, {e.tokens_out:,} out')}")
    if evaluators:
        n = c["evaluations"]
        say(f"  {'evaluating':<{width}}  ≈ {_money(evaluating)}   "
            + out.paint.dim(f"{n} evaluations: {', '.join(ev.name for ev in evaluators)}"))
    say(out.paint.dim(f"  from {walks} rehearsal walks of each flow, prompts as they "
                      f"would be sent, ≈{REPLY_TOKENS} tokens a reply, at list prices;"))
    say(out.paint.dim("  it is made again from real costs after round 1"))
    say(f"  at most ≈ {_money(most)} if every reply ran to its max_tokens"
        + (out.paint.dim(" — above the ceiling, but no real run comes near it: the ceiling stops "
                         "new calls before then") if ceiling is not None and most is not None and most > ceiling else ""))
    for line in litellm_max_lines(exp):
        say(f"    {line}")
    unpriced = c["unpriced"]
    if unpriced:
        say(out.paint.yellow(f"! no list price for {', '.join(unpriced)}; add it to {prices.shown}"))
    say("")
