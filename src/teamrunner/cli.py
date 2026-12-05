# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""The `teamrunner` command."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

from . import __version__
from .ids import short
from .keys import KeyFileError
from .problems import ERROR
from .validate import NotATeam, Report, validate


class Style:
    def __init__(self, stream):
        on = stream.isatty()
        self.red = (lambda s: f"\033[31m{s}\033[0m") if on else str
        self.yellow = (lambda s: f"\033[33m{s}\033[0m") if on else str
        self.green = (lambda s: f"\033[32m{s}\033[0m") if on else str
        self.dim = (lambda s: f"\033[2m{s}\033[0m") if on else str


class NotFound(Exception):
    pass


def _named(text: str, kind: str) -> Path:
    """A team or experiment named alone is in your teamrunner workspace; a path is used as written."""
    from .workspace import find, not_found
    why = not_found(text, kind)
    if why:
        raise NotFound(why)
    return find(text, kind)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _summary(report: Report) -> str:
    team = report.package.team
    toolkeepers = sum(1 for m in team.members if m.kind == "toolkeeper")
    parts = [_plural(len(team.members), "member")]
    parts.append("chair.md" if team.chair else "round-robin")
    if toolkeepers:
        parts.append(_plural(toolkeepers, "toolkeeper"))
    return f"{team.name} — " + ", ".join(parts)


def print_problems(report: Report, out: Style) -> None:
    root = report.package.top
    for path, ulid in report.ids_added:
        shown = path.relative_to(root) if path.is_relative_to(root) else path
        print(f"{out.green('+')} {shown}  id added: {short(ulid)}")
    problems = sorted(report.problems, key=lambda p: (p.level != ERROR, str(p.file), p.line or 0))
    for p in problems:
        mark = out.red("✗") if p.level == ERROR else out.yellow("!")
        print(f"{mark} {p.where(root)}  {p.message}")
        if p.fix:
            print(f"    {out.dim(p.fix)}")


def _online_check(report, out, quiet: bool):
    """validate (D140): the same key and model check as `run`, and no run.
    It never asks: a key found only in the shell is used for the check, not saved."""
    from .checks import online_check
    from .console import Console
    # The check asks each provider over the network; say so while it does, as the browser
    # does. Only on a terminal, and erased once done, so piped and --json output stay the same.
    waiting = sys.stderr.isatty()
    if waiting:
        print(out.dim("Checking keys and models…"), end="", file=sys.stderr, flush=True)
    try:
        check, keys = online_check(report)
    finally:
        if waiting:
            print("\r\033[K", end="", file=sys.stderr, flush=True)
    if not quiet:
        Console(False, sys.stdout).check(check, keys, refusing="not ready to run yet")
    return check


def _say_followed(report: Report, out: Style) -> None:
    """--follow-links: each link followed, loudly, every time (D183 (2))."""
    for link, target in report.links_followed:
        shown = link.relative_to(report.package.top) if link.is_relative_to(report.package.top) else link
        print(out.yellow(f"! {shown} is a link to {target}, outside the package, followed because of "
                         "--follow-links"), file=sys.stderr)


def cmd_validate(args) -> int:
    out = Style(sys.stdout)
    try:
        report = validate(_named(args.team, "teams"), write_ids=True)
    except NotATeam as e:
        print(out.red(f"✗ {e}"), file=sys.stderr)
        return 2
    online = None  # keys and models are checked once the files are right (D140)
    if not args.offline and report.ok:
        online = _online_check(report, out, quiet=args.json)
    if args.json:
        from .explain import json_report
        data = json.loads(json_report(report))
        if online is not None:
            data["online"] = online.event()
            data["ok"] = data["ok"] and online.ok
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0 if data["ok"] else 1
    print_problems(report, out)
    for note in report.package.team.notes:  # said, not warned: notes beside the members are allowed (D91)
        if note.name.lower() != "readme.md":
            print(out.dim(f"· {note.name} has no settings block (the `---` lines at the top), so it is a "
                          "note, not a member"))
    if args.verbose:
        team = report.package.team
        for member in team.members:
            choice = report.models.get(member.path)
            if member.kind == "toolkeeper":
                tool = next(iter(member.front.data.get("tools") or {}), "?")
                print(f"  {member.name:<20} toolkeeper · {tool}")
            elif choice:
                print(f"  {member.name:<20} {choice.model}  {out.dim('from ' + choice.source)}")
            else:
                print(f"  {member.name:<20} {out.dim('no model')}")
    errors, warnings = len(report.problems.errors), len(report.problems.warnings)
    if errors:
        tail = out.red(_plural(errors, "error"))
        if warnings:
            tail += ", " + out.yellow(_plural(warnings, "warning"))
    else:
        tail = out.green("OK") + (", " + out.yellow(_plural(warnings, "warning")) if warnings else "")
        if online is not None and not online.ok:
            tail = "files " + tail + ", " + out.red(_plural(len(online.problems), "problem") + " with keys or models")
        elif args.offline:
            tail += out.dim(" · keys and models not checked (--offline)")
    print(f"{_summary(report)} · {tail}")
    if online is not None and not online.ok:
        return 1
    return 1 if errors else 0


def ask_at_keyboard(question: str, answers: list[str]) -> str:
    """A question at the terminal; the first answer is the default."""
    labels = " / ".join(f"[{a[0]}]{a[1:]}" if i == 0 else a for i, a in enumerate(answers))
    while True:
        reply = input(f"{question} {labels} ").strip().lower()
        if not reply:
            return answers[0]
        for a in answers:
            if a.lower().startswith(reply):
                return a


def approve_at_keyboard(approval) -> str | None:
    """A connection's server asks the person to approve one call (D181). The choices are the
    server's own; there is no default, and pressing Enter alone chooses nothing (refused)."""
    out = Style(sys.stdout)
    print()
    print(out.yellow(f"{approval.connection} asks you to approve {approval.tool}"))
    if approval.message:
        print("  " + approval.message)
    if approval.arguments:
        from .connections import asked_lines
        print("  The team asked for:")
        for line in asked_lines(approval.arguments):
            print("    " + line)
    for number, choice in enumerate(approval.choices, 1):
        print(f"  {number}. {choice}")
    print("  Enter alone: choose nothing, and the call is refused")
    while True:
        reply = input("Your choice (a number): ").strip()
        if not reply:
            return None
        if reply.isdigit() and 1 <= int(reply) <= len(approval.choices):
            return approval.choices[int(reply) - 1]


def cmd_run(args) -> int:
    from .run import EXIT, Options, run_team
    out = Style(sys.stdout)
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not args.quiet
    options = Options(message=args.message, file=args.file, task_file=args.task_file, inputs=args.input,
                      runs_dir=args.runs_dir, verbose=args.verbose, quiet=args.quiet,
                      ask=ask_at_keyboard if interactive else None, rehearse=args.rehearse,
                      approve=approve_at_keyboard if interactive else None,
                      max_cost=args.max_cost, max_cost_from="--max-cost" if args.max_cost is not None else None)
    try:
        outcome = run_team(_named(args.team, "teams"), options)
    except NotATeam as e:
        if not args.quiet:
            print(out.red(f"✗ {e}"), file=sys.stderr)
        return EXIT["could_not_start"]
    if outcome.status == "could_not_start" and outcome.report and not outcome.report.ok and not args.quiet:
        print_problems(outcome.report, out)
        print(f"{_summary(outcome.report)} · " + out.red("cannot run until these are fixed"))
    return outcome.exit_code


def cmd_runs(args) -> int:
    from .console import Console
    from .runs import NoRuns, all_runs, pick, print_list, replay, runs_folder
    from .workspace import find
    out = Console(args.verbose)
    folder, when = Path("."), None
    for given in args.args:
        named = next((p for p in (find(given, "teams"), find(given, "experiments"))
                      if p.is_dir() and any((p / f).is_file() for f in ("team.yaml", "experiment.md"))), None)
        if named:
            folder = named
        else:
            when = given if when is None else f"{when} {given}"
    try:
        top, runs = runs_folder(folder, args.runs_dir)
    except NoRuns as e:
        print(Style(sys.stderr).red(f"✗ {e}"), file=sys.stderr)
        return 1
    records = all_runs(runs)
    if args.team:
        records = [r for r in records if r.team == args.team]
    if args.status:
        records = [r for r in records if r.run.get("status") == args.status]
    if when is None:
        print_list(top, records, records if args.all else records[:20], out)
        return 0
    matches = pick(records, when)
    if len(matches) == 1:
        replay(matches[0], out)
        return 0
    if not matches:
        out.say(out.paint.red(f"✗ no run matches “{when}”"))
        return 1
    out.say(f"{len(matches)} runs match “{when}”; give more of it, or the folder name:")
    print_list(top, records, matches, out)
    return 1


def cmd_show(args) -> int:
    from .show import NotAMember, show
    out = Style(sys.stdout)
    try:
        text, report = show(args.member, Path.cwd())
    except NotAMember as e:
        print(out.red(f"✗ {e}"), file=sys.stderr)
        return 1
    if text is None:
        print_problems(report, out)
        print(f"{_summary(report)} · " + out.red("fix these first; `show` reads a team that validates"))
        return 1
    _say_followed(report, out)  # never followed silently (review 2026-12-04, TB27)
    print(text)
    return 0


def cmd_gather(args) -> int:
    """D94, D183 (5), (9), (11): each link is asked about, showing where it really leads;
    Enter means no. `--yes` answers yes to each, and still prints each."""
    from .gather import envs, in_workspace, keys_in, outside_links, refusal, replace
    out = Style(sys.stdout)
    folder = _named(args.team, "teams")
    if not (folder / "team.yaml").is_file():
        print(out.red(f"✗ {folder} is not a team folder: it has no team.yaml"), file=sys.stderr)
        return 1
    top, links = outside_links(folder)
    for env in envs(top):
        print(out.yellow(f"! {env.relative_to(top.parent)} holds settings or keys; it is not needed "
                         "and anyone you send the package to gets it — remove it before handing over"))
    if not links:
        print(f"{top.name} · " + out.green("nothing points outside the package"))
        return 0
    print(f"{top.name} · {len(links)} link{'s' if len(links) != 1 else ''} point{'s' if len(links) == 1 else ''} "
          "outside the package:")
    gone = [link for link, target in links if not target.exists()]
    if gone:  # before any is replaced: stopping part-way left some links copied and some not
        for link, target in links:
            print(f"  {link.relative_to(top.parent)}  →  {target}")
        for link in gone:
            print(out.red(f"✗ {link.relative_to(top.parent)} leads to something that is not there"),
                  file=sys.stderr)
        print(out.dim("nothing changed; remove or fix those links, then run gather again"))
        return 1
    asking = not args.yes and sys.stdin.isatty() and sys.stdout.isatty()
    copied, left = [], 0
    for link, target in links:
        shown = link.relative_to(top.parent)
        note = "" if in_workspace(target) else out.yellow("  (outside your teamrunner workspace)")
        print(f"  {shown}  →  {target}{note}")
        why = refusal(link, target)
        if why:
            print(f"    {out.red('✗')} not gathered: {why}")
            left += 1
            continue
        if args.yes:
            answer = True
        elif not asking:
            left += 1
            continue
        else:
            try:
                answer = input("    Copy it into the package? [y/N] ").strip().lower() in ("y", "yes")
            except (EOFError, KeyboardInterrupt):
                print()
                print(out.dim("stopped; the links not yet answered are left as they are"))
                left += len(links) - links.index((link, target))
                break
        if not answer:
            print(out.dim("    left as a link"))
            left += 1
            continue
        copied += replace(link, target)
        print(f"    {out.green('✓')} {shown} is now a copy")
    if not args.yes and not asking:
        print(out.dim("nothing changed; run at a terminal to be asked about each, or with --yes"))
        return 1
    for path, line in keys_in(copied):  # D183 (9): right after copying
        print(out.red(f"✗ {path.relative_to(top.parent)}:{line} looks like it holds a key; "
                      "remove it before you hand the package over"))
    return 0 if not left else 1


def _describe(args, out) -> int:
    from .build import load_team
    from .describe import check_description, describe, offered_models, read_description
    from .explain import explain
    from .keys import PROVIDER_KEYS, extra_settings, find_keys
    from .new import NewError
    try:  # before any model is chosen or called (D162)
        description = (read_description(Path(args.describe_file)) if args.describe_file
                       else check_description(args.describe))
    except NewError as e:
        print(out.red(f"✗ {e}"), file=sys.stderr)
        return 1
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    model = args.model
    if model is None:
        offered = offered_models()
        if not offered:
            print(out.red("✗ no model key found; add one to ~/.teamrunner/.env, or give --model"),
                  file=sys.stderr)
            return 1
        if not interactive:
            print(out.red(f"✗ give --model; for example --model {offered[0]}"), file=sys.stderr)
            return 1
        model = ask_at_keyboard("Which model should write the team?", offered)
    provider = model.split("/", 1)[0]
    name = PROVIDER_KEYS.get(provider)
    keys = find_keys([name] if name else [], None, ask_at_keyboard if interactive else None)
    if keys.missing:
        print(out.red(f"✗ {model} needs {name}; not found in ~/.teamrunner/.env or your shell"),
              file=sys.stderr)
        return 1
    if args.model_factory is None:
        from .litellm_model import LiteLLMModel
        writer = LiteLLMModel(keys.values, extra_settings())
    else:
        writer = args.model_factory(keys.values, {})
    print(out.dim(f"{model} is writing the team…"))
    try:
        result = describe(Path(args.name), description, model, writer)
    except NewError as e:
        from .keys import hide
        print(out.red(f"✗ {hide(str(e), list(keys.values.values()))}"), file=sys.stderr)
        return 1
    cost = f"cost unknown: {model} has no list price; add it under `price_overrides:` in ~/.teamrunner/settings.yaml to count it" \
        if result.cost_usd is None else f"${result.cost_usd:.4f}"
    tries = f"{result.rounds} tr{'y' if result.rounds == 1 else 'ies'}"
    if not result.ok:
        print(out.red(f"✗ the model could not write a team that validates in {tries} ({cost})"))
        if result.report is not None:
            print_problems(result.report, out)
        else:
            for problem in result.problems:
                print(out.red(f"  {problem}"))
        print(out.dim(f"what it wrote is in {result.folder}" if result.folder.exists() else "nothing was written"))
        return 1
    print(f"{out.green('✓')} {result.folder} written by {model} in {tries} · {cost}")
    if result.notes:
        print(out.dim(f"its choices: {result.notes}"))
    team, _ = load_team(result.folder)
    print()
    print(explain(team))
    return 0


def cmd_new(args) -> int:
    from .new import NewError, copy_experiment, copy_from, create, find_experiment, find_source
    from .workspace import shown
    out = Style(sys.stdout)
    describing = args.describe is not None or args.describe_file is not None
    if args.describe is not None and args.describe_file is not None:
        print(out.red("✗ give either --describe or --describe-file, not both"), file=sys.stderr)
        return 1
    experiment = find_experiment(args.source) if args.source and not describing else None
    if experiment is not None:
        place = _new_place(args.name, "experiments")
        if place is None:
            return 1
        try:
            folder, warnings, teams = copy_experiment(experiment, place)
        except NewError as e:
            print(out.red(f"✗ {e}"), file=sys.stderr)
            return 1
        for team in teams:
            print(f"{out.green('✓')} {shown(team.resolve())} copied from {team.name}, the team the experiment runs")
        for w in warnings:
            print(out.yellow(f"! {w}"))
        print(f"{out.green('✓')} {shown(folder.resolve())} copied from {args.source}; "
              f"`teamrunner experiment {folder.name} --plan` shows what it would do")
        return 0
    place = _new_place(args.name)
    if place is None:
        return 1
    args.name = str(place)
    if describing and args.source:
        flag = "--describe" if args.describe is not None else "--describe-file"
        print(out.red(f"✗ give either --from or {flag}, not both"), file=sys.stderr)
        return 1
    if describing:
        return _describe(args, out)
    try:
        if args.source:
            folder, warnings = copy_from(find_source(args.source), Path(args.name))
            for w in warnings:
                print(out.yellow(f"! {w}"))
        else:
            folder = create(Path(args.name))
    except NewError as e:
        print(out.red(f"✗ {e}"), file=sys.stderr)
        return 1
    report = validate(folder)
    print_problems(report, out)
    made = "copied from " + str(args.source) if args.source else "made"
    print(f"{out.green('✓')} {shown(folder) if folder.is_absolute() else folder} {made} · {_summary(report)}")
    return 0


def cmd_explain(args) -> int:
    import webbrowser
    from .build import load_team
    from .explain import diagram_page, explain, mermaid
    out = Style(sys.stdout)
    try:
        team, report = load_team(_named(args.team, "teams"))
    except NotATeam as e:
        print(out.red(f"✗ {e}"), file=sys.stderr)
        return 1
    if team is None:
        print_problems(report, out)
        print(f"{_summary(report)} · " + out.red("fix these first; `explain` reads a team that validates"))
        return 1
    _say_followed(report, out)
    if args.save and not args.diagram:  # silently ignored before (C10)
        print(out.red("✗ `--save` keeps the `--diagram` page; add `--diagram`"), file=sys.stderr)
        return 1
    if args.text:
        print(mermaid(team))
    elif args.diagram:
        if args.save:
            page = team.folder / f"{team.folder.name}_flow.html"
            if page.is_symlink():  # a link planted under that name: the page replaces the link,
                page.unlink()      # never the file it leads to (review 2026-11-21, NS11)
            page.write_text(diagram_page(team), encoding="utf-8")
        else:  # a new name each time, made only for this user: nothing else can write it first
            import os
            import tempfile
            handle, name = tempfile.mkstemp(prefix=f"teamrunner_{team.folder.name}_", suffix="_flow.html")
            page = Path(name)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(diagram_page(team, offline=True))
        print(f"{out.green('✓')} the flow is drawn in {page}")
        webbrowser.open(page.as_uri())
    else:
        print(explain(team))
    return 0


def cmd_skill(args) -> int:
    from .authoring import NotOurs, install_skill, write_agents_md
    out = Style(sys.stdout)
    failed = False
    for assistant, path, what in install_skill():
        shown = f"~/{path.relative_to(Path.home()).as_posix()}" if path.is_relative_to(Path.home()) else str(path)
        if what.startswith("left alone"):
            failed = True
            print(f"{out.yellow('!')} {assistant}: {what}")
        else:
            print(f"{out.green('✓')} {assistant}: {what} · {shown}")
    if args.agents_md:
        try:
            path, what = write_agents_md(Path(args.agents_md))
            print(f"{out.green('✓')} AGENTS.md: {what} · {path}")
        except NotOurs as e:
            failed = True
            print(f"{out.yellow('!')} AGENTS.md: {e}")
    return 1 if failed else 0


def cmd_connect(args) -> int:
    """`teamrunner connect [name]` (D171, D178): list this computer's connections, or add
    one and sign in. Google asks for the person's own client once, then opens its sign-in."""
    from .connections import (KNOWN, ConnectionProblem, add_connection, connections_file,
                              read_connections, remove_connection, signed_in)
    out = Style(sys.stdout)
    if not args.name and (args.remove or args.url or args.key):
        print(f"{out.yellow('!')} name the connection, such as `teamrunner connect gmail --remove`")
        return 1  # review 2026-12-04, TB30
    if args.key and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.key):
        print(f"{out.yellow('!')} --key takes the name of a key in ~/.teamrunner/.env, such as NOTES_API_KEY, "
              "never the key itself; put the key in that file")
        return 1  # review 2026-12-04, TS9: a pasted key was saved in settings.yaml and written into runs
    if args.key and not args.remove:
        from .keys import find_keys
        if not find_keys([args.key], None, None).values.get(args.key):
            # A key of letters and digits passes the test above; only a name found in .env or
            # the shell is a name, and an unknown one is not repeated (review of the fixes, PS3).
            print(f"{out.yellow('!')} --key takes the name of a key already in ~/.teamrunner/.env "
                  "(or the shell), and no key by that name was found. Put the key in that file as "
                  "NAME=value first, then give --key NAME; never the key itself")
            return 1
    try:
        found = read_connections(removing=bool(args.remove))
        if args.remove:
            if args.name not in found:
                print(f"{out.yellow('!')} `{args.name}` is not connected")
                return 1
            forgot = remove_connection(args.name)
            print(f"{out.green('✓')} {args.name} removed from {connections_file()}")
            if forgot:
                print(f"{out.green('✓')} no connection uses Google any more, so your Google client and "
                      "sign-in were deleted from this computer")
            return 0
        if not args.name:
            for name, c in found.items():
                if signed_in(c):
                    print(f"{out.green('✓')} {name}: {c.title} · {c.url}")
                else:  # a failed sign-in looked connected (review 2026-12-04, TB8)
                    print(f"{out.yellow('!')} {name}: {c.title}, connected, not signed in · "
                          f"`teamrunner connect {name}` signs in")
            for name, k in KNOWN.items():
                if name not in found:
                    print(f"  {name}: {k['title']}, not connected · `teamrunner connect {name}`")
            return 0
        if args.name not in KNOWN and not args.url:
            print(f"{out.yellow('!')} TeamRunner does not know `{args.name}`; give its address with --url")
            return 1
        connection = add_connection(args.name, args.url, "google" if args.name in KNOWN and
                                    KNOWN[args.name]["sign_in"] == "google" else "none", args.key)
        print(f"{out.green('✓')} {args.name} added: {connection.title}, at its server's address "
              f"{connection.url} (for TeamRunner; not a page to open)")
        if connection.sign_in == "google" and signed_in(connection):
            print(f"{out.green('✓')} already signed in to Google with what {args.name} needs")
        elif connection.sign_in == "google":
            _google_sign_in(out)
        return _try(connection, out)
    except ConnectionProblem as e:
        print(f"{out.yellow('!')} {e}")
        return 1


def _try(connection, out) -> int:
    """D181: connect ends by trying the reads the examples make, so Google asks now, about a
    real read, and the answer, once or always, means something. Only counts are shown."""
    import asyncio
    from .connections import TRIALS, approver, try_connection
    trial = TRIALS.get(connection.name)
    if not trial:
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"  Not tried: nobody at the keyboard to answer Google. `teamrunner connect {connection.name}` "
              "again in a terminal tries it.")
        return 0
    print(f"\nTrying it: TeamRunner will {', then '.join(what for _, _, what in trial)}.")
    print("Google may ask you to approve each. Nothing found is shown or kept; only whether it worked.")
    steps = asyncio.run(try_connection(connection, approver(approve_at_keyboard)))
    for step in steps:
        mark = out.green("✓") if step["ok"] else out.yellow("!")
        chose = [a["chosen"] or "nothing" for a in step.get("approvals", [])]
        print(f"{mark} {step['tool']}: {step['said']}" + (f" (you chose: {', '.join(chose)})" if chose else ""))
    if all(step["ok"] for step in steps):
        print(f"{out.green('✓')} {connection.title} works. Teams that read it will ask again only where you "
              "did not choose \"always\".")
        return 0
    print(f"{out.yellow('!')} {connection.title} is connected, but the trial did not get through. "
          "Teams that read it will meet the same answer.")
    return 0


def _google_sign_in(out) -> None:
    import getpass
    from .connections import (GOOGLE_SETUP, ConnectionProblem, google_sign_in, save_google_client,
                              sign_in_by_browser)
    if not sys.stdin.isatty():  # review 2026-12-04, TB8: no terminal was a crash
        raise ConnectionProblem("Google's sign-in needs you at the keyboard: run `teamrunner connect` "
                                "in a terminal, or use Connections in the page")
    if not google_sign_in().get("client_id"):
        print("\nGoogle needs your own sign-in client, made once (about 5 minutes):\n"
              f"  1. Open {GOOGLE_SETUP}\n"
              "  2. Create a new project; keep the type Desktop app, with \"Use this client for an\n"
              "     AI-powered agent\" ticked; read and accept Google's User Data Policy.\n"
              "  3. Copy the Client ID and Client Secret it shows, and paste them here.\n")
        try:
            save_google_client(input("Client ID: "), getpass.getpass("Client secret (hidden): "))
        except EOFError:
            print()
            raise ConnectionProblem("no client was given, so Google's sign-in did not start") from None

    def show(url):  # review 2026-12-04, TB7: the address, to copy when no browser opens
        if url is None:
            print(out.yellow("! No browser opened. Open the address above in one."))
        else:
            print(f"Opening Google's sign-in in your browser. If it does not open, go to:\n  {url}")
    granted = sign_in_by_browser(show=show)
    print(f"{out.green('✓')} signed in to Google: " + ", ".join(g.rsplit("/", 1)[-1] for g in granted))


def cmd_update(args) -> int:
    """Update TeamRunner the way it was installed (uv tool, pipx, uv pip or pip)."""
    import subprocess
    import tempfile
    from .version_check import SAFE_PATH, how_installed
    out, err = Style(sys.stdout), Style(sys.stderr)
    command, how = how_installed()
    if command is None:
        print(err.yellow(f"! {how}."), file=sys.stderr)
        return 1
    if command[0] in {"uv", "pipx"}:  # not found on PATH
        print(err.red(f"✗ TeamRunner was installed with {how}, but `{command[0]}` is not on your PATH. "
                      f"Run `{' '.join(command)}` where it is."), file=sys.stderr)
        return 1
    print(out.dim(f"Updating TeamRunner {__version__} with {how}: {' '.join(command)}"), flush=True)
    # Both commands run from an empty folder, never the one you are in: Python would import a
    # `pip.py` or `teamrunner.py` lying there, and uv would read a `uv.toml` (review 2026-11-21, NS3).
    with tempfile.TemporaryDirectory(prefix="teamrunner-update-") as empty:
        try:
            done = subprocess.run(command, cwd=empty)
        except OSError as e:
            print(err.red(f"✗ Could not run {command[0]}: {e}"), file=sys.stderr)
            return 1
        if done.returncode != 0:
            print(err.red(f"✗ The update did not finish ({how} stopped with code {done.returncode}); "
                          "TeamRunner is unchanged."), file=sys.stderr)
            return 1
        try:  # the version now installed, asked of the updated copy rather than this running one
            now = subprocess.run([sys.executable, *SAFE_PATH, "-c",
                                  "import teamrunner; print(teamrunner.__version__)"], cwd=empty,
                                 capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            now = ""
    if now and now == __version__:
        print(f"{out.green('✓')} TeamRunner is still {now}: {how} found nothing newer to install.")
    else:
        print(f"{out.green('✓')} TeamRunner updated{f' from {__version__} to {now}' if now else ''}.")
    return 0


def _usd(text: str) -> float:
    try:
        value = float(text.lstrip("$"))
    except ValueError:
        value = -1
    import math
    if not value > 0 or not math.isfinite(value):  # `inf` would switch the ceiling off (C10)
        raise argparse.ArgumentTypeError(f"{text!r}: give an amount in US dollars above 0, such as 40 or 2.50")
    return value


def cmd_experiment(args) -> int:
    from .console import Console
    from .experiment import NotAnExperiment
    out = Console(False)
    try:
        if args.plan:
            from .plan import plan
            return plan(_named(args.folder, "experiments"), out, max_cost=args.max_cost)
        if args.summary:
            from .experiment_run import print_summary
            return print_summary(_named(args.folder, "experiments"), out)
        if args.export is not None:
            from .experiment_run import export_experiment
            return export_experiment(_named(args.folder, "experiments"), args.export, out, completed=args.completed)
        if args.completed:
            print(Style(sys.stderr).red("✗ --completed goes with --export <dir>"), file=sys.stderr)
            return 1
        from .experiment_run import run_experiment
        change = "restart" if args.restart else "keep_unchanged" if args.keep_unchanged else None
        evaluating = "only" if args.evaluate else "none" if args.no_evaluate else "both"
        return run_experiment(_named(args.folder, "experiments"), out, rehearse=args.rehearse, max_cost=args.max_cost,
                              change=change, evaluating=evaluating)
    except NotAnExperiment as e:
        print(Style(sys.stderr).red(f"✗ {e}"), file=sys.stderr)
        return 1


def _packages(root: Path) -> list[Path]:
    """The top folder of every package under `root`; hidden folders and runs/ are not looked in."""
    from .links import is_link
    tops = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        here = Path(folder)
        if "team.yaml" in names and not (here.parent / "team.yaml").is_file():
            tops.append(here)
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "runs" and not is_link(here / d))
    return tops


def _ui_follow_links(root: Path):
    """`teamrunner ui --follow-links` (D183 (3), (10)): every link in the opened folder that
    leaves its package, listed before the page opens, and a pause for Enter; the page follows
    only these. None to stop."""
    from .links import Follow, check, workspace_limit
    out = Style(sys.stdout)
    limit, why = workspace_limit()
    if limit is None:
        print(out.red(f"✗ {why}"), file=sys.stderr)
        print(out.dim("  set your workspace with `teamrunner ui <folder> --remember`"), file=sys.stderr)
        return None
    followed, refused = [], []
    # Every package in the workspace, not only the opened folder: an experiment opened on its own
    # runs a team that lives elsewhere in the workspace (D183 (3); review 2026-12-04, TB28).
    opened = Path(root).expanduser().resolve()
    tops = _packages(limit) + [t for t in _packages(opened) if not t.is_relative_to(limit)]
    for top in tops:
        found = check(top, Follow())
        followed += found.followed
        refused += found.refused
    if followed:
        print(out.yellow(f"! these links leave their package and will be followed (--follow-links):"))
        for link, target in followed:
            print(f"  {link}  →  {target}")
    else:
        print("No link leaves its package for --follow-links to follow.")
    if refused:
        print(out.dim("not followed, even with --follow-links:"))
        for r in refused:
            print(out.dim(f"  {r.link}  →  {r.target}: {r.why.removeprefix('not followed, even with --follow-links: ')}"))
    print(out.dim("Links made after the page opens are not followed until TeamRunner is started again."))
    if sys.stdin.isatty():
        try:
            input("Press Enter to open the page, or Ctrl-C to stop. ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
    return Follow(only=frozenset(link for link, _ in followed))


def cmd_ui(args) -> int:
    """A named folder is opened once; with none, the workspace is opened from anywhere (D143, D144)."""
    from . import workspace
    from .links import following
    from .ui.server import serve as open_page

    def serve(folder) -> int:
        if not getattr(args, "follow_links", False):
            return open_page(folder)
        follow = _ui_follow_links(folder)
        if follow is None:
            return 1
        with following(follow):
            return open_page(folder)
    change = "`teamrunner ui <folder> --remember` chooses another"
    if args.folder is not None:
        folder = Path(args.folder).expanduser()
        if workspace.is_name(args.folder) and not folder.is_dir():
            # a name alone, as the other commands take it: a team, else an experiment, in the workspace
            folder = next((workspace.find(args.folder, kind) for kind in ("teams", "experiments")
                           if workspace.find(args.folder, kind).is_dir()), folder)
        if args.remember:
            if not folder.is_dir():
                print(f"Could not remember {folder}: it is not a folder.", file=sys.stderr)
                return 1
            workspace.remember(folder.resolve())
            print(f"Your teamrunner workspace is now {workspace.shown(folder.resolve())}; "
                  "`teamrunner ui` opens it from anywhere.")
        return serve(folder)
    if args.remember:
        print("Name the folder to remember: `teamrunner ui <folder> --remember`.", file=sys.stderr)
        return 1
    found = workspace.remembered()
    if found:
        folder, where = found
        if not folder.is_dir():
            print(f"Your teamrunner workspace, {workspace.shown(folder)}, could not be found "
                  f"({workspace.NAME} in {where}). {change[0].upper() + change[1:]}.", file=sys.stderr)
            return 1
        return serve(folder)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):  # no one to ask: today's folder, not remembered
        print(f"No teamrunner workspace is remembered yet, so this folder is opened. {change[0].upper() + change[1:]}.",
              file=sys.stderr)
        return serve(Path("."))
    folder = _ask_workspace()
    return 1 if folder is None else serve(folder)


def _ask_workspace() -> Path | None:
    """The first-time question (D143, D144): make the workspace, with teams/ and experiments/, and remember it."""
    from . import workspace
    suggested = workspace.default()
    try:
        answer = input(f"Where should your teamrunner workspace be? [{workspace.shown(suggested)}] ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    folder = Path(answer).expanduser().absolute() if answer else suggested
    try:
        workspace.make(folder)
        workspace.remember(folder.resolve())
    except OSError as error:
        print(f"Could not use {folder}: {error}", file=sys.stderr)
        return None
    print(f"Your teamrunner workspace is {workspace.shown(folder.resolve())}. `teamrunner ui` opens it from anywhere; "
          "`teamrunner ui <folder>` opens another folder once, and `teamrunner ui <folder> --remember` chooses another.")
    return folder


def _new_place(name: str, kind: str = "teams") -> Path | None:
    """A team named alone goes in your teamrunner workspace's teams/ (an experiment in its
    experiments/); a path is used as written. With no workspace yet, the first-time question
    is asked; with no one to ask, it is made here."""
    from . import workspace
    if not workspace.is_name(name):
        return Path(name).expanduser()
    found = workspace.remembered()
    if found:
        root = found[0]
    elif sys.stdin.isatty() and sys.stdout.isatty():
        root = _ask_workspace()
        if root is None:
            return None
    else:
        return workspace.team_place(Path("."), name) if kind == "teams" else Path(name)
    (root / kind).mkdir(parents=True, exist_ok=True)
    return root / kind / name


FOLLOW_HELP = ("follow links that leave the package, but only into your teamrunner workspace, never into a "
               "runs/ folder or to a .env file; each is printed as a warning")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows sends piped output in its old code page, without ✓ or ≈
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="teamrunner",
                                     description="Run teams of agents from text files.",
                                     epilog="Author: Kumar Muthuraman. Publisher: Serenity Partners LLC. "
                                     "Provided without warranty under GPL-3.0-or-later (designated templates: MIT-0). "
                                     "All costs are estimates; actual charges may exceed budgets. "
                                     "Provider charges and overrun liability are disclaimed to the extent permitted by law. "
                                     "Notices: https://github.com/teamrunner/teamrunner/blob/main/LEGAL.md")
    parser.add_argument("--version", action="version", version=f"teamrunner {__version__}")
    parser.add_argument("--update", action="store_true",
                        help="update TeamRunner the way it was installed (uv tool, pipx or pip)")
    commands = parser.add_subparsers(dest="command")

    ui = commands.add_parser("ui", aliases=["gui"], help="open your teamrunner workspace in the local browser interface")
    ui.add_argument("folder", nargs="?", default=None,
                    help="another folder to open, this once (default: your teamrunner workspace)")
    ui.add_argument("--remember", action="store_true",
                    help="make the named folder your teamrunner workspace from now on")
    ui.add_argument("--follow-links", action="store_true",
                    help="follow links that leave their package, only into your teamrunner workspace: "
                    "they are listed before the page opens, and the page follows only those")
    ui.set_defaults(func=cmd_ui)

    v = commands.add_parser("validate", help="check a team's files, keys and models before running it")
    v.add_argument("team", nargs="?", default=".", help="a team in your teamrunner workspace by name, or a team folder (default: this folder)")
    v.add_argument("-v", "--verbose", action="store_true",
                   help="also list each member and where its model comes from")
    v.add_argument("--offline", action="store_true",
                   help="check the files only: skip the keys and do not ask providers about their models")
    v.add_argument("--online", action="store_true", help=argparse.SUPPRESS)  # the default since D140
    v.add_argument("--json", action="store_true",
                   help="every problem as JSON, with its file, line, value and fix (for assistants)")
    v.add_argument("--follow-links", action="store_true", help=FOLLOW_HELP)
    v.set_defaults(func=cmd_validate)

    r = commands.add_parser("run", help="run a team")
    r.add_argument("team", nargs="?", default=".", help="a team in your teamrunner workspace by name, or a team folder (default: this folder)")
    given = r.add_mutually_exclusive_group()
    given.add_argument("--message", "-m", help="text for the input `message_goes_to:` names")
    given.add_argument("--file", type=Path, help="a file for the input `message_goes_to:` names")
    r.add_argument("--task-file", type=Path, help="a YAML file of inputs, under `inputs:`")
    r.add_argument("--input", "-i", action="append", metavar="NAME=VALUE",
                   help="one input by name, as plain text; repeat it for several")
    r.add_argument("--runs-dir", type=Path, help="keep the run somewhere other than the package's runs/")
    r.add_argument("--rehearse", action="store_true",
                   help="no model: placeholder words and random answers, to check the flow for free")
    r.add_argument("--max-cost", type=_usd, metavar="USD",
                   help="a ceiling on the run's estimated cost: a model call that could take the estimate "
                        "past it is not sent. An estimate at list prices, not a cap on your bill")
    shown = r.add_mutually_exclusive_group()
    shown.add_argument("-v", "--verbose", action="store_true",
                       help="everything said in full, tokens, models, decisions and retries")
    shown.add_argument("-q", "--quiet", action="store_true",
                       help="print nothing; the exit code says what happened")
    r.add_argument("--follow-links", action="store_true", help=FOLLOW_HELP)
    r.set_defaults(func=cmd_run)

    rs = commands.add_parser("runs", help="list a package's runs, or replay one",
                             description="With no run named, list the runs, newest first. Name one by "
                             "`latest`, by when it ran as the list shows it (`14:32`, `1 Nov 14:32`) "
                             "or by its folder name, to replay what it printed.")
    rs.add_argument("args", nargs="*", metavar="[team folder] [when]")
    rs.add_argument("--team", help="only the runs of this team")
    rs.add_argument("--status", choices=["completed", "failed", "stopped"], help="only runs that ended so")
    rs.add_argument("--all", action="store_true", help="every run, not only the last 20")
    rs.add_argument("--runs-dir", type=Path, help="look here instead of the package's runs/")
    rs.add_argument("-v", "--verbose", action="store_true", help="replay with everything said in full")
    rs.set_defaults(func=cmd_runs)

    sh = commands.add_parser("show", help="one member exactly as it will run, and where each value comes from")
    sh.add_argument("member", help="its file (judge.md, debate/judge.md) or its name in this folder")
    sh.add_argument("--follow-links", action="store_true", help=FOLLOW_HELP)
    sh.set_defaults(func=cmd_show)

    g = commands.add_parser("gather", help="replace links that point outside the package with real copies")
    g.add_argument("team", nargs="?", default=".", help="any team folder in the package (default: this folder)")
    g.add_argument("--yes", "-y", action="store_true",
                   help="answer yes for every link, without asking; each is still printed")
    g.set_defaults(func=cmd_gather)

    n = commands.add_parser("new", help="make a new team folder, empty or copied from another team; "
                            "or copy an example experiment")
    n.add_argument("name", help="the new team's name. A name alone goes in your teamrunner workspace's "
                   "teams/ folder, from wherever you type it; a path (./name, ~/x/name) is used as written")
    n.add_argument("--from", dest="source", metavar="TEAM",
                   help="copy a team folder, or an example by name (fact_checked, reference_check, …), "
                        "with fresh ids; an example experiment (leader_vs_flat) goes in experiments/, "
                        "with its team")
    n.add_argument("--describe", metavar="TEXT", help="have a model write the team from this description")
    n.add_argument("--describe-file", metavar="PATH",
                   help="have a model write the team from the description in this text file")
    n.add_argument("--model", help="with --describe or --describe-file: the model that writes it, as provider/name")
    n.set_defaults(func=cmd_new, model_factory=None)

    sk = commands.add_parser("skill", help="install or update the authoring skill for Claude Code and Codex",
                             description="Gives AI assistants TeamRunner's instructions for writing a team. "
                             "The skill goes in each assistant's own folder in your home directory, so it "
                             "works in every project; run this again to update it.")
    sk.add_argument("--agents-md", metavar="FOLDER", help="also write AGENTS.md into this folder, "
                    "for assistants that read that file")
    sk.set_defaults(func=cmd_skill)

    x = commands.add_parser("explain", help="what a team will do, in plain words, or its flow as a picture")
    x.add_argument("team", nargs="?", default=".", help="a team in your teamrunner workspace by name, or a team folder (default: this folder)")
    shape = x.add_mutually_exclusive_group()
    shape.add_argument("--diagram", action="store_true", help="draw the flow on a page and open it in the browser")
    shape.add_argument("--text", action="store_true", help="print the flow as Mermaid, to paste into GitHub or Notion")
    x.add_argument("--save", action="store_true", help="with --diagram: keep the page in the team folder")
    x.add_argument("--follow-links", action="store_true", help=FOLLOW_HELP)
    x.set_defaults(func=cmd_explain)

    e = commands.add_parser("experiment", help="run versions of a team side by side, many times each",
                            description="The folder holds experiment.md. Runs every condition, replication by "
                            "replication, in permuted rounds; running it again skips slots already completed. "
                            "--plan builds and checks every condition and shows the order of runs and the cost "
                            "estimate, spending nothing.")
    e.add_argument("folder", nargs="?", default=".", help="an experiment in your teamrunner workspace by name, or an experiment folder (default: this folder)")
    e.add_argument("--plan", action="store_true",
                   help="show the conditions, their differences, the order of runs and the estimate; run nothing")
    e.add_argument("--rehearse", action="store_true",
                   help="every run with no model: placeholder words and random answers; kept, never counted")
    e.add_argument("--max-cost", type=_usd, metavar="USD",
                   help="the ceiling on estimated cost for this session, in place of max_cost_usd in "
                        "experiment.md. An estimate at list prices, not a cap on your bill")
    doing = e.add_mutually_exclusive_group()
    doing.add_argument("--evaluate", action="store_true",
                       help="only evaluate the runs already made, with every evaluator's current version; "
                       "start no run")
    doing.add_argument("--no-evaluate", action="store_true", help="only run; call no evaluator")
    doing.add_argument("--summary", action="store_true",
                       help="print the summary of the runs that count; call nothing")
    doing.add_argument("--export", type=Path, metavar="DIR",
                       help="write runs.csv, turns.csv, outputs.csv, metrics.csv and evaluations.csv into DIR; "
                       "call nothing")
    e.add_argument("--completed", action="store_true", help="with --export: only the runs that count")
    changed = e.add_mutually_exclusive_group()
    changed.add_argument("--restart", action="store_true",
                         help="when the study has changed: start it from round 1; earlier runs are kept, not counted")
    changed.add_argument("--keep-unchanged", action="store_true",
                         help="when the study has changed: keep the runs of conditions that did not change")
    e.add_argument("--follow-links", action="store_true", help=FOLLOW_HELP)
    e.set_defaults(func=cmd_experiment)

    cn = commands.add_parser("connect", help="connect Gmail, Google Calendar or another MCP server on this "
                             "computer, and sign in; with no name, list what is connected")
    cn.add_argument("name", nargs="?", help="the connection's name, such as gmail or gcal")
    cn.add_argument("--url", help="the server's https:// address, for a server TeamRunner does not know")
    cn.add_argument("--key", help="the name of a key in ~/.teamrunner/.env the server takes as a bearer token")
    cn.add_argument("--remove", action="store_true", help="remove this connection from this computer")
    cn.set_defaults(func=cmd_connect)

    rp = commands.add_parser("report", help="report a problem: opens a bug report in your browser, filled in "
                             "with the last crash; nothing is posted until you press Submit")
    rp.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    rp.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    if args.update:  # before the version check, so a copy that refuses to run can still update itself
        if args.command:
            parser.error("--update takes no command")
        return cmd_update(args)
    if not args.command:
        parser.error("the following arguments are required: command")
    from . import version_check  # before anything else is done (D148 (5))
    refused = version_check.check(quiet=getattr(args, "quiet", False))
    if refused is not None:
        return refused
    from .links import Follow, following
    # --follow-links (D183 (2)): typing the flag is the consent. `ui` decides its own (D183 (3)).
    follow = Follow() if getattr(args, "follow_links", False) and args.func is not cmd_ui else None
    try:
        with _stopped_like_ctrl_c(), following(follow):
            return args.func(args)
    except NotFound as e:
        print(Style(sys.stderr).red(f"✗ {e}"), file=sys.stderr)
        return 2 if args.func is cmd_validate else 1  # what each command gave for a missing folder before
    except KeyFileError as e:  # a key file no command can read: say which, and how to save it (NC2)
        print(Style(sys.stderr).red(f"✗ {e}"), file=sys.stderr)
        return 1
    except Exception as e:  # the last resort: one plain line, never a traceback (review 2026-11-16, C5)
        return _unexpected(e)


@contextmanager
def _stopped_like_ctrl_c():
    """While a command runs, being asked to end (`kill`, or the terminal closing) stops it as
    Ctrl-C does: runs in progress write their records, so what they spent is counted the next
    time (review 2026-11-21, NE13). Before, such runs were left with no record at all."""
    import signal
    import threading

    def stop(number, frame):
        raise KeyboardInterrupt

    before = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None:
                try:
                    before[number] = signal.signal(number, stop)
                except (ValueError, OSError):
                    pass
    try:
        yield
    finally:
        for number, handler in before.items():
            try:
                signal.signal(number, handler)
            except (ValueError, OSError, TypeError):
                pass


def _unexpected(error: Exception) -> int:
    """Say plainly that something unforeseen went wrong (a crash, D165): keep the details for
    a bug report in ~/.teamrunner/last-error.txt, with any key hidden, send the small crash
    report, and name the command that files a bug report."""
    from . import crash
    from .keys import hide, stored_secrets
    found = crash.record(error, " ".join(sys.argv[1:]))
    where = f"; the details are in {found['kept']}" if found["kept"] else ""
    message = hide(str(error).splitlines()[0] if str(error) else type(error).__name__, stored_secrets())
    err = Style(sys.stderr)
    print(err.red(f"✗ TeamRunner hit a problem it did not expect: {message}{where}. "
                  "To report it: teamrunner report"), file=sys.stderr)
    if found["sent"]:
        print(f"  {crash.SENT}", file=sys.stderr)
    return 3


def cmd_report(args) -> int:
    """Open a bug report in the browser, filled in with the last crash (D165 (7)). Nothing is
    posted from here: the person reads the page and presses Submit themselves."""
    import webbrowser
    from . import crash
    found = crash.last()
    url = crash.report_url(found)
    print(f"A bug report on GitHub, filled in with: teamrunner {__version__} · {crash.system()}"
          + (f" · {crash.what(found)}" if found else ""))
    print("Nothing is posted until you press Submit.")
    if found and crash.details_path().is_file():
        print(f"The full details are in {crash.details_path()}: read it, and paste only what you are "
              "happy to make public. Never paste a key.")
    try:
        opened = not args.no_browser and webbrowser.open(url)
    except (webbrowser.Error, OSError):
        opened = False
    print("Opened in your browser." if opened else f"Open this address in your browser:\n{url}")
    print(f"No GitHub account? Write to {crash.HELLO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
