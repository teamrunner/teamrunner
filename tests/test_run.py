# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
import io
import json
import os
from pathlib import Path

import pytest

from teamrunner.console import Console
from teamrunner.keys import PROVIDER_KEYS, find_keys, read_env
from teamrunner.model import Reply, TransientError
from teamrunner.run import Options, run_team

from test_engine import FACT_CHECKED
from test_turns import NAMED, FakeModel, fits
from test_validate import debate, kept, link, victim, workspace

OPENAI = {"openai": lambda key, settings: {"gpt-5", "gpt-5-mini"}}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A key file of the test's own, and no keys in the shell."""
    home = tmp_path / "home"
    monkeypatch.setenv("TEAMRUNNER_HOME", str(home))
    for name in PROVIDER_KEYS.values():  # never a real key from the shell running the tests
        monkeypatch.delenv(name, raising=False)
    home.mkdir()
    (home / ".env").write_text("OPENAI_API_KEY=sk-test-from-key-file\n", encoding="utf-8")
    (home / ".env").chmod(0o600)  # as TeamRunner makes it; a hand-made one is made private (D28)
    return home


def go(folder, answers=None, options=None, listers=OPENAI, model=None):
    fake = model or FakeModel(answers)
    stream = io.StringIO()
    outcome = run_team(folder, options or Options(), model_factory=lambda keys, settings: fake,
                       listers=listers, model_data=lambda m: {}, waits=(0, 0, 0),
                       console=None if (options and options.quiet) else Console(False, stream))
    return outcome, fake, stream.getvalue()


def read_run(folder):
    run = json.loads((folder / "record.json").read_text(encoding="utf-8"))
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    return run, events, (folder / "output.md").read_text(encoding="utf-8")


TEAM = {**NAMED, "chair.md": "rounds(*2) -> judge\nrounds = for -> against\n"}
VERDICT = {"judge": [fits("Con argued better.", winner="against", reasoning="clearer")]}


def test_a_run_end_to_end(tmp_path):
    team = debate(tmp_path / "debate", **TEAM)
    outcome, model, printed = go(team, VERDICT)
    assert (outcome.status, outcome.exit_code) == ("completed", 0)
    assert outcome.folder.parent == team / "runs"
    assert outcome.folder.name.endswith("_debate")

    run, events, output = read_run(outcome.folder)
    kinds = [e["event"] for e in events if e["event"] != "warning"]  # NAMED's unused fact_checker warns
    assert kinds == ["run_started", "check"] + ["agent_message"] * 5 + ["run_finished"]
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["run_id"] for e in events}) == 1 and run["run_id"] == events[0]["run_id"]
    started = events[0]
    assert started["entry"] == "debate"
    assert started["inputs"] == {"topic": {"value": "Cars downtown", "source": "default"}}
    judge = next(m for m in started["members"] if m["name"] == "judge")
    assert judge["prompt"] == "judge decides on Cars downtown."
    assert judge["model_from"] == "own" and judge["version_hash"].startswith("sha256:")
    assert judge["component_id"]  # validate wrote the id in first (D64)
    assert run["status"] == "completed" and run["turns"] == 5
    assert run["keys"] == {"OPENAI_API_KEY": "key_file"}
    assert run["cost_usd"] == pytest.approx(0.005)
    assert "sk-test" not in (outcome.folder / "events.jsonl").read_text(encoding="utf-8") + json.dumps(run)
    assert output.startswith("**judge**\n\nCon argued better.")
    assert "- **winner:** against" in output

    assert "run · debate · default input topic: \"Cars downtown\"" in printed
    assert "✓ 1 model · 1 key" in printed
    assert "rounds 1 of 2" in printed and "rounds 2 of 2" in printed
    assert "winner = against" in printed
    assert printed.rstrip().endswith("- **winner:** against\n- **reasoning:** clearer")


def test_a_message_fills_its_input(tmp_path):
    outcome, model, _ = go(debate(tmp_path, **TEAM), VERDICT, Options(message="Zoos"))
    run, _, _ = read_run(outcome.folder)
    assert run["inputs"]["topic"] == {"value": "Zoos", "source": "given", "via": "--message"}
    assert model.calls[0][3][0]["content"] == "for argues for Zoos."


def test_the_console_says_where_an_inferred_message_went(tmp_path):
    _, _, printed = go(debate(tmp_path, **TEAM), VERDICT, Options(message="Zoos"))
    assert 'run · debate · given input topic: "Zoos"' in printed
    assert "your message went to topic, the team's only input" in printed


def test_a_named_message_goes_to_shows_no_arrow(tmp_path):
    team = debate(tmp_path, **{**TEAM, "team.yaml": "message_goes_to: topic\n"})
    outcome, _, _ = go(team, VERDICT, Options(message="Zoos"))
    run, _, _ = read_run(outcome.folder)
    assert run["inputs"]["topic"] == {"value": "Zoos", "source": "given"}


def test_a_task_file_and_a_file(tmp_path):
    team = debate(tmp_path / "t", **{**TEAM, "team.yaml": "message_goes_to: topic\n"})
    task = tmp_path / "task.yaml"
    task.write_text("inputs:\n  topic: From a task file\n", encoding="utf-8")
    outcome, _, _ = go(team, VERDICT, Options(task_file=task))
    assert read_run(outcome.folder)[0]["inputs"]["topic"]["source"] == "given"

    paper = tmp_path / "paper.txt"
    paper.write_text("a paper", encoding="utf-8")
    outcome, model, _ = go(team, VERDICT, Options(file=paper))
    copy = outcome.folder / "inputs" / "paper.txt"
    assert copy.read_text(encoding="utf-8") == "a paper"
    run = read_run(outcome.folder)[0]
    assert run["inputs"]["topic"]["value"] == str(copy)
    assert run["inputs"]["topic"]["file"]["original"] == str(paper.resolve())


# Two inputs: the judge also reads {{style}}
TWO = {**TEAM, "team.yaml": "message_goes_to: topic\n",
       "judge.md": NAMED["judge.md"].replace("judge decides on {{topic}}.", "judge decides on {{topic}}, {{style}}.")}


def test_inputs_by_name(tmp_path):
    team = debate(tmp_path / "t", **TWO)
    outcome, model, printed = go(team, VERDICT, Options(inputs=["topic=Zoos", "style=briefly, a=b"]))
    run = read_run(outcome.folder)[0]
    assert run["inputs"] == {"topic": {"value": "Zoos", "source": "given"},
                             "style": {"value": "briefly, a=b", "source": "given"}}  # after the first `=`, as typed
    assert any(m["content"] == "judge decides on Zoos, briefly, a=b." for c in model.calls for m in c[3])
    assert "went to" not in printed

    task = tmp_path / "task.yaml"
    task.write_text("inputs:\n  style: with numbers\n", encoding="utf-8")
    outcome, _, _ = go(team, VERDICT, Options(message="Zoos", task_file=task, inputs=None))
    assert read_run(outcome.folder)[0]["inputs"]["style"]["value"] == "with numbers"
    outcome, _, _ = go(team, VERDICT, Options(message="Zoos", inputs=["style=3"]))
    assert read_run(outcome.folder)[0]["inputs"]["style"]["value"] == "3"  # text, not the number


@pytest.mark.parametrize("given, says", [
    (dict(inputs=["topic"]), "--input 'topic' should be `name=value`"),
    (dict(inputs=["=Zoos"]), "--input '=Zoos' should be `name=value`"),
    (dict(inputs=["motion=Zoos"]), "--input gives `motion`, but no prompt in t uses it; its inputs are `topic`, `style`"),
    (dict(inputs=["topic=a", "topic=b", "style=c"]), "`topic` is given twice: by --input and by --input"),
    (dict(inputs=["topic=a", "style=c"], message="Zoos"), "`topic` is given twice: by --input and by --message"),
    (dict(inputs=["style=c"], task="style"), "`style` is given twice: by the task file and by --input"),
])
def test_inputs_by_name_that_stop_the_run(tmp_path, given, says):
    team = debate(tmp_path / "t", **TWO)
    if given.pop("task", None):
        (tmp_path / "task.yaml").write_text("inputs:\n  style: x\n  topic: y\n", encoding="utf-8")
        given["task_file"] = tmp_path / "task.yaml"
    outcome, model, _ = go(team, options=Options(**given))
    assert outcome.status == "could_not_start" and model.calls == []
    assert says in outcome.reason, outcome.reason


@pytest.mark.parametrize("options, says", [
    (Options(), "needs `topic`, which has no default"),
    (Options(task_file=Path("/nowhere.yaml")), "there is no task file"),
])
def test_inputs_that_stop_the_run_before_it_starts(tmp_path, options, says):
    team = debate(tmp_path, **{**TEAM, "team.yaml": "name: debate\n"})
    outcome, model, printed = go(team, options=options)
    assert (outcome.status, outcome.exit_code) == ("could_not_start", 1)
    assert says in outcome.reason and model.calls == []
    assert not (team / "runs").exists()


def test_problems_with_keys_and_models_are_listed_together(tmp_path, home):
    (home / ".env").write_text("", encoding="utf-8")
    team = debate(tmp_path, **{**TEAM, "against.md": NAMED["against.md"].replace("openai/gpt-5", "anthropic/claude-x")})
    listers = {**OPENAI, "anthropic": lambda k, s: {"claude-sonnet-4-5-20250929"}}
    outcome, model, printed = go(team, listers=listers)
    assert outcome.exit_code == 1 and model.calls == []
    assert "OPENAI_API_KEY" in printed and "ANTHROPIC_API_KEY" in printed
    assert "for and judge use openai/gpt-5, which needs OPENAI_API_KEY" in printed


def test_a_model_the_provider_does_not_serve(tmp_path):
    team = debate(tmp_path, **{**TEAM, "for.md": NAMED["for.md"].replace("gpt-5", "gpt-5-minii")})
    outcome, _, printed = go(team)
    assert outcome.exit_code == 1
    assert "openai does not serve `gpt-5-minii`" in printed
    assert "did you mean `openai/gpt-5-mini`?" in printed


def test_dated_and_pulled_models_count_as_served():
    from teamrunner.checks import served
    assert served("claude-sonnet-4-5", {"claude-sonnet-4-5-20250929"})
    assert not served("gpt-4", {"gpt-4-turbo"})
    assert served("llama3", {"llama3:latest"})


def test_a_flow_stop_ends_the_run_stopped(tmp_path):
    team = debate(tmp_path, **{**NAMED, "chair.md": "fact_checker -> for -> against -> judge\n"
                               "fact_checker --pass--> for\nfact_checker --fail--> stop\n"})
    outcome, _, _ = go(team, {"fact_checker": [fits("Not a debate topic.", verdict="fail", reasons="")]})
    run, events, output = read_run(outcome.folder)
    assert (outcome.status, outcome.exit_code) == ("stopped", 130)
    assert "fact_checker answered `fail`" in run["reason"]
    assert "Not a debate topic." in output


def test_a_failed_turn_keeps_the_log(tmp_path):
    outcome, _, printed = go(debate(tmp_path, **TEAM), {"judge": ["not json"] * 3})
    run, events, output = read_run(outcome.folder)
    assert (outcome.status, outcome.exit_code) == ("failed", 2)
    assert run["turns"] == 4 and events[-1]["event"] == "run_finished"
    assert len([e for e in events if e["event"] == "retry"]) == 3
    assert output.startswith("**The run failed.** judge's reply did not fit after 3 tries")


class Flaky(FakeModel):
    def __init__(self, failures, answers=None):
        super().__init__(answers)
        self.failures = failures

    async def complete(self, *args):
        if self.failures:
            self.failures -= 1
            raise TransientError("rate limited")
        return await super().complete(*args)


def test_provider_failures_are_retried_then_fail_the_run(tmp_path):
    outcome, _, _ = go(debate(tmp_path / "a", **TEAM), VERDICT, model=Flaky(2, VERDICT))
    _, events, _ = read_run(outcome.folder)
    assert outcome.status == "completed"
    assert [(e["kind"], e["attempt"]) for e in events if e["event"] == "retry"] == [("provider", 1), ("provider", 2)]

    outcome, _, _ = go(debate(tmp_path / "b", **TEAM), model=Flaky(99))
    assert outcome.status == "failed" and "still failed after 4 tries" in outcome.reason


def test_a_turn_that_does_not_finish_keeps_the_cost_of_its_calls(tmp_path):
    """Review 2026-11-21, NC1: a turn's spend was written only with its message, so a turn that
    paid for a call and then failed left the run's cost at zero."""
    from teamrunner.model import Reply, ToolCall

    class PaidThenDown(FakeModel):
        async def complete(self, model, *args):
            if self.calls:
                raise RuntimeError("the provider is down")
            self.calls.append("for")
            return Reply("", model, {"input": 100, "output": 50}, 0.5, 20, [ToolCall("1", "nobody", "{}")])

    outcome, _, _ = go(debate(tmp_path, **TEAM), model=PaidThenDown())
    run, events, _ = read_run(outcome.folder)
    assert outcome.status == "failed" and run["turns"] == 0
    kept = [e for e in events if e["event"] == "retry"]
    assert [(e["kind"], e["cost_usd"], e["usage"]) for e in kept] == [("unfinished", 0.5, {"input": 100, "output": 50})]
    assert run["cost_models_usd"] == run["cost_usd"] == 0.5 and run["tokens"] == {"input": 100, "output": 50}


def test_quiet_prints_nothing(tmp_path, capsys):
    outcome, _, printed = go(debate(tmp_path, **TEAM), VERDICT, Options(quiet=True))
    assert outcome.exit_code == 0 and capsys.readouterr().out == ""


def test_validate_errors_stop_the_run(tmp_path):
    outcome, model, _ = go(debate(tmp_path, **{**TEAM, "for.md": "---\nmodle: x\n---\nhi\n"}))
    assert outcome.exit_code == 1 and model.calls == [] and not outcome.report.ok


# --- keys (D99) ----------------------------------------------------------------

def test_a_shell_key_is_offered_a_save(tmp_path, home):
    (home / ".env").write_text("", encoding="utf-8")
    asked = []
    keys = find_keys(["OPENAI_API_KEY"], tmp_path, lambda q, a: asked.append(q) or "Yes",
                     env={"OPENAI_API_KEY": "sk-shell"})
    assert keys.sources == {"OPENAI_API_KEY": "key_file"}
    assert read_env(home / ".env") == {"OPENAI_API_KEY": "sk-shell"}
    if os.name != "nt":  # Windows keeps a file private by its folder, not its mode
        assert oct((home / ".env").stat().st_mode & 0o777) == "0o600"
    assert "isn't in" in asked[0]


def test_no_one_at_the_keyboard_uses_a_shell_key_once(tmp_path, home):
    (home / ".env").write_text("", encoding="utf-8")
    keys = find_keys(["OPENAI_API_KEY"], tmp_path, None, env={"OPENAI_API_KEY": "sk-shell"})
    assert keys.sources == {"OPENAI_API_KEY": "shell_once"} and read_env(home / ".env") == {}


def test_a_package_key_is_offered_a_move(tmp_path, home):
    (home / ".env").write_text("", encoding="utf-8")
    team = debate(tmp_path / "debate")
    (team / ".env").write_text("OPENAI_API_KEY=sk-pkg\n", encoding="utf-8")
    keys = find_keys(["OPENAI_API_KEY"], team, lambda q, a: "Yes", env={})
    assert keys.sources == {"OPENAI_API_KEY": "key_file"}
    assert not (team / ".env").exists() and read_env(home / ".env") == {"OPENAI_API_KEY": "sk-pkg"}

    (team / ".env").write_text("OPENAI_API_KEY=sk-other\nOTHER=1\n", encoding="utf-8")
    keys = find_keys(["OPENAI_API_KEY"], team, None, env={})
    assert keys.values["OPENAI_API_KEY"] == "sk-pkg"  # the key file wins
    assert "different OPENAI_API_KEY" in keys.warnings[0]


def test_the_litellm_wrapper_offline():
    """LiteLLM's own mock_response: the real call path, with no network."""
    import asyncio
    from teamrunner.litellm_model import LiteLLMModel
    from teamrunner.turns import output_schema
    from teamrunner.ir import OutputField
    model = LiteLLMModel({"OPENAI_API_KEY": "sk-test"}, {})
    schema = output_schema({"winner": OutputField("winner", "choice", ("for", "against"))})
    text = '{"said": "Con.", "output": {"winner": "against"}}'
    model.extra = {"mock_response": text}
    reply = asyncio.run(model.complete("openai/gpt-5", {}, [{"role": "user", "content": "hi"}], schema))
    assert reply.text == text and reply.usage["output"] > 0


@pytest.mark.parametrize("name, with_tools, native_schema", [
    ("openrouter/google/gemma-4-31b-it", True, False),
    ("openrouter/google/gemma-4-31b-it", False, True),
    ("openai/gpt-5", True, True),
])
def test_tool_use_keeps_gemma_final_outputs_validated(monkeypatch, name, with_tools, native_schema):
    import asyncio
    import litellm
    from teamrunner.ir import OutputField
    from teamrunner.litellm_model import LiteLLMModel
    from teamrunner.turns import output_schema, read_reply

    fields = {"paper": OutputField("paper", "choice", ("full", "not_full"))}
    schema = output_schema(fields)
    messages = [{"role": "user", "content": "Read the paper with the library."}]
    tools = [{"type": "function", "function": {"name": "library", "parameters": {"type": "object"}}}]
    sent = {}

    async def complete(**kwargs):
        sent.update(kwargs)
        return litellm.ModelResponse(model=name, choices=[{"message": {
            "role": "assistant", "content": fits("Read the PDF.", paper="full")}}])

    monkeypatch.setattr(litellm, "acompletion", complete)
    reply = asyncio.run(LiteLLMModel({}, {}).complete(name, {}, messages, schema,
                                                     tools if with_tools else None))
    assert read_reply(reply.text, fields) == ("Read the PDF.", {"paper": "full"}, [])
    assert ("response_format" in sent) == native_schema
    if with_tools:
        assert sent["tools"] == tools
    if not native_schema:
        assert json.dumps(schema) in sent["messages"][-1]["content"]
    assert messages == [{"role": "user", "content": "Read the paper with the library."}]


def test_a_link_out_of_the_package_stops_the_run_unless_followed_into_the_workspace(tmp_path, monkeypatch):
    """D183 (1), (2), (8): not followed without --follow-links; with it, followed into the
    workspace, warned about every time, listed in record.json, and never written."""
    from teamrunner.links import Follow, following
    ws = workspace(tmp_path, monkeypatch)
    shared = ws / "shared" / "against.md"
    shared.write_text(NAMED["against.md"], encoding="utf-8")  # no id: it stays without one
    before = kept(shared)
    team = debate(ws / "teams" / "debate", **{**TEAM, "against.md": None})
    link(team / "against.md", shared)
    outcome, model, _ = go(team, VERDICT)
    assert outcome.status == "could_not_start" and model.calls == []
    assert not (team / "runs").exists()
    with following(Follow()):
        outcome, _, printed = go(team, VERDICT)
    assert outcome.status == "completed"
    assert "! against.md  this is a link to" in printed and "followed because of --follow-links" in printed
    record, events, _ = read_run(outcome.folder)
    assert record["links_followed"] == [{"link": "against.md", "leads_to": str(shared.resolve())}]
    assert any(e["event"] == "warning" and "--follow-links" in e["message"] for e in events)
    assert kept(shared) == before


def test_a_rehearsal_never_writes_through_a_link_planted_at_the_old_temporary_name(tmp_path):
    team = debate(tmp_path / "debate", **TEAM)
    target = victim(team)  # inside: a hidden link out is refused first (review 2026-12-04, TS2)
    before = kept(target)
    for name in ("team.yaml", "for.md", "against.md", "judge.md"):
        link(team / f".{name}.{os.getpid()}.new", target)
    outcome, _, _ = go(team, options=Options(rehearse=True, seed=1))
    assert outcome.status == "completed"
    assert kept(target) == before
    assert "id: " in (team / "judge.md").read_text(encoding="utf-8")


def test_a_package_runs_folder_linked_out_is_never_written_into(tmp_path, monkeypatch):
    from teamrunner.links import Follow, following
    ws = workspace(tmp_path, monkeypatch)
    (ws / "shared" / "runs").mkdir()
    team = debate(ws / "teams" / "debate", **TEAM)
    link(team / "runs", ws / "shared" / "runs", folder=True)
    with following(Follow()):
        outcome, _, _ = go(team, VERDICT)
    assert outcome.status == "could_not_start"
    assert any("runs/" in p.message for p in outcome.report.problems.errors)
    assert not any((ws / "shared" / "runs").iterdir())


def test_validate_checks_keys_and_models_without_a_run(tmp_path, monkeypatch, capsys):
    from teamrunner import checks
    from teamrunner.cli import main
    monkeypatch.setitem(checks.LISTERS, "openai", lambda key, settings: {"gpt-5"})
    monkeypatch.setattr(checks, "litellm_data", lambda m: {})
    team = debate(tmp_path, **{**TEAM, "against.md": NAMED["against.md"].replace("params:\n  temperature: 0.7\n", "")})
    assert main(["validate", str(team)]) == 0  # D140: no switch needed
    assert "✓ 1 model · 1 key" in capsys.readouterr().out
    assert not (team / "runs").exists()

    monkeypatch.setitem(checks.LISTERS, "openai", lambda key, settings: {"gpt-4o"})
    assert main(["validate", str(team), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and "does not serve `gpt-5`" in data["online"]["problems"][0]["wrong"]
    assert main(["validate", str(team)]) == 1
    assert "files OK, 1 warning, 1 problem with keys or models" in capsys.readouterr().out
    assert main(["validate", str(team), "--online"]) == 1  # the old switch is still accepted

    # --offline checks the files only and asks no one
    monkeypatch.setitem(checks.LISTERS, "openai", lambda key, settings: 1 / 0)
    assert main(["validate", str(team), "--offline"]) == 0
    assert "keys and models not checked (--offline)" in capsys.readouterr().out

    # no connection: the files are still valid, and the models are reported as not checked
    import urllib.error
    def unplugged(key, settings):
        raise urllib.error.URLError("nodename nor servname provided")
    monkeypatch.setitem(checks.LISTERS, "openai", unplugged)
    assert main(["validate", str(team)]) == 0
    assert "could not reach openai" in capsys.readouterr().out


def test_settings_a_model_refuses_stop_the_run_before_it_starts(tmp_path):
    from teamrunner.checks import litellm_params
    team = debate(tmp_path, **TEAM)  # NAMED's against has temperature 0.7 on openai/gpt-5
    from teamrunner.checks import run_check
    from teamrunner.build import load_team
    from teamrunner.keys import Keys
    check = run_check(load_team(team)[0], Keys(values={"OPENAI_API_KEY": "x"}, sources={}), OPENAI, {},
                      lambda m: {}, litellm_params)
    [problem] = check.problems
    assert problem.who == ["against"] and "doesn't support temperature=0.7" in problem.wrong
    assert "drop_params" not in problem.wrong


def test_tool_calls_reach_the_provider_and_broken_installs_are_not_retried(monkeypatch):
    """LiteLLM 1.106 loads its MCP code for any call that offers tools (needing the `mcp`
    package), and reported the missing package as a connection error, which was retried."""
    import asyncio
    import litellm
    from teamrunner.litellm_model import LiteLLMModel
    from teamrunner.model import TransientError
    tools = [{"type": "function", "function": {"name": "web", "description": "search", "parameters": {
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
        "additionalProperties": False}}}]
    model = LiteLLMModel({"OPENAI_API_KEY": "sk-test"}, {})
    with pytest.raises(TransientError) as caught:  # nothing listens there: a real connection failure
        model.extra = {"api_base": "http://127.0.0.1:9/v1"}
        asyncio.run(model.complete("openai/gpt-5", {}, [{"role": "user", "content": "hi"}], None, tools))
    assert "No module named" not in str(caught.value)

    async def broken(**kwargs):
        try:
            raise ModuleNotFoundError("No module named 'mcp'")
        except ModuleNotFoundError as e:
            raise litellm.APIConnectionError("OpenAIException - No module named 'mcp'", "openai", "gpt-5") from e
    monkeypatch.setattr(litellm, "acompletion", broken)
    model.extra = {}
    with pytest.raises(RuntimeError, match="could not make the call: ModuleNotFoundError"):
        asyncio.run(model.complete("openai/gpt-5", {}, [{"role": "user", "content": "hi"}], None, tools))


def test_a_local_models_exact_build_is_recorded(tmp_path):
    """Ollama lists each pulled model with its digest; the check records it, so a study
    on a local model can be rerun on the same build."""
    team = debate(tmp_path, **{**TEAM, **{f"{n}.md": NAMED[f"{n}.md"].replace("openai/gpt-5", "ollama/qwen3:8b")
                                          .replace("params:\n  temperature: 0.7\n", "")
                                          for n in ("for", "against", "judge", "fact_checker")}})
    ollama = {"ollama": lambda key, settings: {"qwen3:8b": "sha256:abc123", "llama3.2:latest": "sha256:def"}}
    outcome, _, printed = go(team, VERDICT, listers=ollama)
    assert outcome.status == "completed", outcome.reason
    _, events, _ = read_run(outcome.folder)
    [model] = next(e for e in events if e["event"] == "check")["models"]
    assert (model["model"], model["available"], model["digest"]) == ("ollama/qwen3:8b", True, "sha256:abc123")
    assert read_run(outcome.folder)[0]["keys"] == {}  # a local model needs no key


def test_ollama_members_go_through_the_chat_route(monkeypatch):
    import asyncio
    import litellm
    from teamrunner.litellm_model import LiteLLMModel
    sent = {}

    async def fake(**kwargs):
        sent.update(kwargs)
        raise litellm.BadRequestError("stop here", "ollama_chat", kwargs["model"])
    monkeypatch.setattr(litellm, "acompletion", fake)
    model = LiteLLMModel({}, {"OLLAMA_API_BASE": "http://gpu-box:11434"})
    with pytest.raises(litellm.BadRequestError):
        asyncio.run(model.complete("ollama/gpt-oss:20b", {}, [{"role": "user", "content": "hi"}], None))
    assert sent["model"] == "ollama_chat/gpt-oss:20b" and sent["api_base"] == "http://gpu-box:11434"
    with pytest.raises(litellm.BadRequestError):
        asyncio.run(model.complete("openai/gpt-5", {}, [{"role": "user", "content": "hi"}], None))
    assert sent["model"] == "openai/gpt-5"


def test_run_json_records_the_environment(tmp_path):
    """D14c: run.json records Python, LiteLLM and Deno beside TeamRunner's version."""
    import platform
    from importlib.metadata import version
    team = debate(tmp_path / "debate", **TEAM)
    outcome, _, _ = go(team, VERDICT)
    run, _, _ = read_run(outcome.folder)
    assert run["environment"] == {"python": platform.python_version(),
                                  "litellm": version("litellm"), "deno": version("deno")}


# --- backup models (D135) -------------------------------------------------------

def _listed(team_files, old, new):
    return {k: v.replace(old, new) if k.endswith(".md") else v
            for k, v in team_files.items()}


def test_a_member_runs_on_its_first_available_choice_and_says_so(tmp_path):
    from teamrunner.runs import all_runs, print_list
    team = debate(tmp_path / "debate", **{**TEAM, "for.md": NAMED["for.md"].replace(
        "openai/gpt-5", "openai/gpt-9, openai/gpt-5-mini, openai/gpt-5")})
    outcome, model, printed = go(team, VERDICT)
    assert outcome.status == "completed"
    assert "↪ for runs on openai/gpt-5-mini, its 2nd choice — openai/gpt-9: openai does not serve it" in printed
    assert {m for name, m, *_ in model.calls if name == "for"} == {"openai/gpt-5-mini"}
    assert {m for name, m, *_ in model.calls if name == "judge"} == {"openai/gpt-5"}

    run, events, _ = read_run(outcome.folder)
    assert run["backup_models"] == {"for": "openai/gpt-5-mini"}
    member = next(m for m in events[0]["members"] if m["name"] == "for")
    assert member["model"] == "openai/gpt-5-mini" and member["model_choice"] == 2
    assert member["model_choices"] == ["openai/gpt-9", "openai/gpt-5-mini", "openai/gpt-5"]
    assert member["models_skipped"] == [{"model": "openai/gpt-9", "written": "openai/gpt-9",
                                         "reason": "openai does not serve it"}]
    check = next(e for e in events if e["event"] == "check")
    assert check["backups"][0]["member"] == "for"
    assert "openai/gpt-5-mini" in run["prices"]["models"]  # priced as it ran

    stream = io.StringIO()
    records = all_runs(team / "runs")
    print_list(team, records, records, Console(False, stream))
    assert "(backup model)" in stream.getvalue()


def test_a_missing_key_moves_every_member_to_a_local_model(tmp_path, home):
    (home / ".env").write_text("", encoding="utf-8")
    team = debate(tmp_path, **_listed(TEAM, "openai/gpt-5", "openai/gpt-5, ollama/llama3"))
    listers = {**OPENAI, "ollama": lambda k, s: {"llama3:latest": "sha256:abc"}}
    outcome, model, printed = go(team, VERDICT, listers=listers)
    assert outcome.status == "completed"
    assert "run on ollama/llama3, their 2nd choice — openai/gpt-5: no OPENAI_API_KEY was found" in printed
    assert {m for _, m, *_ in model.calls} == {"ollama/llama3"}
    assert "OPENAI_API_KEY" not in read_run(outcome.folder)[0]["keys"]


def test_a_first_choice_that_is_available_is_used_quietly(tmp_path):
    team = debate(tmp_path, **_listed(TEAM, "openai/gpt-5", "openai/gpt-5, anthropic/claude-x"))
    outcome, model, printed = go(team, VERDICT)  # no Anthropic key, and none needed
    assert outcome.status == "completed" and "↪" not in printed
    run, events, _ = read_run(outcome.folder)
    assert run["backup_models"] == {}
    assert next(m for m in events[0]["members"] if m["name"] == "for")["model_choice"] == 1


def test_when_no_choice_is_available_every_one_is_listed(tmp_path):
    team = debate(tmp_path, **{**TEAM, "for.md": NAMED["for.md"].replace(
        "openai/gpt-5", "openai/gpt-9, ollama/llama3")})
    listers = {**OPENAI, "ollama": lambda k, s: {"mistral:latest": "sha256:abc"}}
    outcome, model, printed = go(team, listers=listers)
    assert outcome.exit_code == 1 and model.calls == []
    assert "openai does not serve `gpt-9`" in printed
    assert "pull it with `ollama pull llama3`" in printed
    assert "↪" not in printed


def test_a_profile_in_the_list_brings_its_own_settings(tmp_path):
    team = debate(tmp_path, **{
        **TEAM, "team.yaml": 'name: debate\ndefault_model: openai/gpt-9, careful.yaml\n'
                             'default_inputs:\n  topic: "Cars downtown"\n',
        "models/careful.yaml": "name: openai/gpt-5-mini\nparams:\n  max_tokens: 300\n",
        "for.md": "---\n---\nfor argues for {{topic}}.\n"})
    outcome, model, _ = go(team, VERDICT)
    assert outcome.status == "completed"
    call = next(c for c in model.calls if c[0] == "for")
    assert call[1] == "openai/gpt-5-mini" and call[2] == {"max_tokens": 300}


def test_runs_started_in_the_same_second_get_their_own_folders(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime
    from teamrunner.runfolder import RunFolder
    moment = datetime(2026, 11, 9, 8, 30, 0)
    with ThreadPoolExecutor(8) as pool:
        folders = list(pool.map(lambda _: RunFolder.create(tmp_path, "team", now=moment).path, range(8)))
    assert len(set(folders)) == 8


@pytest.mark.parametrize("message, permanent", [
    ("You have no credits remaining. Add credits to continue.", True),
    ("You exceeded your current quota, please check your plan and billing details.", True),
    ("Error code: 429 - {'error': {'code': 'insufficient_quota'}}", True),
    ("Rate limit reached for requests per min. Please try again in 1s.", False),
])
def test_out_of_credit_fails_at_once_but_a_rate_limit_is_retried(monkeypatch, message, permanent):
    """Found in the 0.0.6 end-to-end test: an empty OpenAI account was retried for a minute."""
    import asyncio
    import litellm
    from teamrunner.litellm_model import LiteLLMModel
    from teamrunner.model import TransientError

    async def refuse(**kwargs):
        raise litellm.RateLimitError(message, llm_provider="openai", model="gpt-5")
    monkeypatch.setattr(litellm, "acompletion", refuse)
    expected = RuntimeError if permanent else TransientError
    with pytest.raises(expected) as caught:
        asyncio.run(LiteLLMModel({"OPENAI_API_KEY": "sk-test"}, {}).complete(
            "openai/gpt-5", {}, [{"role": "user", "content": "hi"}], None))
    assert isinstance(caught.value, TransientError) is not permanent
    if permanent:
        assert "out of credit" in str(caught.value)


@pytest.mark.parametrize("model", ["teamrunner/demoLLM", "ollama/llama3.2"])
def test_a_free_model_fits_any_ceiling_without_a_known_longest_reply(model):
    """Found in the 0.0.6 end-to-end test: `--max-cost` refused the free demo model."""
    from teamrunner.ceiling import worst_case
    from teamrunner.prices import load_prices
    assert worst_case(model, {}, [{"role": "user", "content": "hi"}], None, None, load_prices()) == 0.0


# --- a team's own git settings run nothing ------------------------------------------------------

def _repo(folder, *config):
    import shutil
    import subprocess
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "team.yaml").write_text("name: t\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)
    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    for key, value in config:
        git("config", key, value)
    return folder


def test_the_fingerprint_reads_the_commit_as_git_reports_it(tmp_path):
    """The commit is read from .git as text; it must match what git itself says."""
    import subprocess
    from teamrunner.runfolder import fingerprint
    team = _repo(tmp_path / "team")

    def git(*args, at=team):
        return subprocess.run(["git", "-C", str(at), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                              text=True).stdout.strip()
    head = git("rev-parse", "HEAD")
    assert fingerprint(team) == {**fingerprint(team), "git_commit": head} and len(head) == 40
    assert "git_dirty" not in fingerprint(team)  # the content hash says whether files changed

    (team / "sub").mkdir()
    assert fingerprint(team / "sub")["git_commit"] == head  # a folder inside the repository

    git("pack-refs", "--all")  # the branch is now a line of packed-refs
    assert fingerprint(team)["git_commit"] == head

    git("worktree", "add", "-q", "-b", "other", str(tmp_path / "tree"))
    (tmp_path / "tree" / "team.yaml").write_text("name: two\n", encoding="utf-8")
    git("commit", "-q", "-am", "two", at=tmp_path / "tree")
    assert fingerprint(tmp_path / "tree")["git_commit"] == git("rev-parse", "HEAD", at=tmp_path / "tree") != head

    git("checkout", "-q", "--detach")
    assert fingerprint(team)["git_commit"] == head


def test_the_commit_is_read_without_git_and_only_a_commit_comes_back(tmp_path):
    from teamrunner.runfolder import git_commit
    commit = "ab" * 20
    team = tmp_path / "team"
    (team / ".git" / "refs" / "heads").mkdir(parents=True)
    assert git_commit(tmp_path / "nowhere") is None and git_commit(team) is None  # no HEAD yet
    (team / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert git_commit(team) is None  # a new repository with no commit
    (team / ".git" / "refs" / "heads" / "main").write_text(commit + "\n", encoding="utf-8")
    assert git_commit(team) == commit

    secret = tmp_path / "secret.txt"
    secret.write_text("a key\n", encoding="utf-8")
    for head in ("ref: ../../secret.txt", "ref: refs/../../../secret.txt", f"ref: {secret}", "a key", ""):
        (team / ".git" / "HEAD").write_text(head + "\n", encoding="utf-8")
        assert git_commit(team) is None, head


def test_a_team_s_git_settings_run_no_command(tmp_path):
    """A team sent as an archive can carry .git/config; nothing it names is run, because git is
    never run (rehearsals included). Each setting below ran a program in an earlier version."""
    import sys
    from teamrunner.runfolder import fingerprint
    proof = tmp_path / "ran"
    hook = tmp_path / "hook.py"
    hook.write_text(f"import pathlib, sys\npathlib.Path({str(proof)!r}).write_text('ran')\n"
                    "sys.stdout.write(sys.stdin.read())\n", encoding="utf-8")
    command = f'"{Path(sys.executable).as_posix()}" "{hook.as_posix()}"'

    monitored = _repo(tmp_path / "monitored", ("core.fsmonitor", command))
    assert len(fingerprint(monitored)["git_commit"]) == 40

    filtered = _repo(tmp_path / "filtered", ("filter.x.clean", command), ("filter.x.process", command))
    (filtered / ".gitattributes").write_text("* filter=x\n", encoding="utf-8")
    (filtered / "team.yaml").write_text("name: changed, so git would compare it\n", encoding="utf-8")
    assert len(fingerprint(filtered)["git_commit"]) == 40

    # A partial clone with one object missing: `git status` fetches it with the command named here.
    partial = _repo(tmp_path / "partial", ("extensions.partialClone", "origin"),
                    ("remote.origin.promisor", "true"), ("remote.origin.url", "x"),
                    ("remote.origin.uploadpack", command))
    for found in (partial / ".git" / "objects").glob("??/*"):
        found.chmod(0o644)  # git writes objects read-only, and Windows refuses to delete a read-only file
        found.unlink()
    assert len(fingerprint(partial)["git_commit"]) == 40
    assert not proof.exists()


def test_teamrunner_never_runs_git():
    """No file of TeamRunner's names the git program (NS1); the commit is read as text."""
    import teamrunner
    for path in Path(teamrunner.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert '"git"' not in text and "'git'" not in text, path


class Echoing(FakeModel):
    """A provider whose errors repeat the key, as some do in a URL or a header dump."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    async def complete(self, *args):
        raise self.error("401 for https://api.example/v1?key=sk-test-from-key-file: "
                         "Authorization: Bearer sk-test-from-key-file")


@pytest.mark.parametrize("error", [TransientError, ValueError])
def test_a_key_in_a_provider_s_error_never_reaches_the_run_folder(tmp_path, error):
    """Found in the 2026-11-16 review (S8): a model's error went into events.jsonl,
    record.json and output.md as it was."""
    outcome, _, printed = go(debate(tmp_path / "debate", **TEAM), model=Echoing(error))
    assert outcome.status == "failed"
    written = [(outcome.folder / name).read_text(encoding="utf-8")
               for name in ("events.jsonl", "record.json", "output.md")]
    for text in [*written, printed, outcome.reason]:
        assert "sk-test-from-key-file" not in text
    assert all("[key hidden]" in text for text in written)


def test_hide_reaches_every_string_and_leaves_short_values_alone():
    from teamrunner.keys import hide
    secret = "sk-abcdefgh12345"
    event = {"a": f"x {secret} y", "b": [{"c": secret}, 3, None], "d": ("t", secret)}
    assert hide(event, [secret, "", "ab"]) == {"a": "x [key hidden] y", "b": [{"c": "[key hidden]"}, 3, None],
                                               "d": ["t", "[key hidden]"]}
    assert hide("ab is a word", ["ab"]) == "ab is a word"


@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")
def test_the_key_file_is_private_from_the_start_and_keeps_one_value_per_key(tmp_path, monkeypatch):
    """Found in the 2026-11-16 review (S10): the file was written, then made private; and saving
    a key again left the old value in the file."""
    from teamrunner.keys import read_env, save_key
    made = []
    real_open = os.open

    def watching(path, flags, mode=0o777, *args, **kw):
        made.append(mode)
        return real_open(path, flags, mode, *args, **kw)

    monkeypatch.setattr(os, "open", watching)
    keyfile = tmp_path / "home2" / ".env"
    save_key(keyfile, "OPENAI_API_KEY", "sk-old-value-1234")
    save_key(keyfile, "BRAVE_API_KEY", "brave-value-5678")
    save_key(keyfile, "OPENAI_API_KEY", "sk-new-value-1234")
    assert made and all(mode == 0o600 for mode in made)
    assert keyfile.stat().st_mode & 0o777 == 0o600
    text = keyfile.read_text(encoding="utf-8")
    assert "sk-old-value-1234" not in text and text.count("OPENAI_API_KEY") == 1
    assert read_env(keyfile) == {"BRAVE_API_KEY": "brave-value-5678", "OPENAI_API_KEY": "sk-new-value-1234"}


def test_a_team_s_name_reaches_the_run_folder_as_a_plain_word(tmp_path):
    """Found in the 2026-11-16 review (S10): only `/` was replaced, so on Windows `..\\x`
    could land outside runs/, and `:` `*` `?` stopped the run with a traceback."""
    from datetime import datetime
    from teamrunner.runfolder import RunFolder, folder_word
    assert folder_word("..\\..\\x") == "x" and folder_word("a: b*?/c") == "a_b_c" and folder_word("???") == "team"
    assert len(folder_word("x" * 300)) == 60
    run = RunFolder.create(tmp_path, "..\\..\\escape: now?", now=datetime(2026, 11, 16, 12, 0, 0))
    run.close()
    assert run.path.parent == tmp_path / "runs" and run.path.name == "2026-11-16_120000_escape_now"



@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")
def test_a_key_file_made_by_hand_is_made_private(tmp_path, home):
    """Found in the 2026-11-16 review (D28): a key file made by hand stayed readable by everyone."""
    from teamrunner.keys import find_keys
    (home / ".env").chmod(0o644)
    keys = find_keys(["OPENAI_API_KEY"], None, None)
    assert (home / ".env").stat().st_mode & 0o777 == 0o600
    assert any("it is now yours alone" in n for n in keys.notes)
    assert not any("yours alone" in n for n in find_keys(["OPENAI_API_KEY"], None, None).notes)  # once



def test_a_provider_failure_does_not_make_the_cost_unknown(tmp_path):
    """Found in the 2026-11-16 review (C4): one retried provider failure made the run's cost `$?`."""
    outcome, _, _ = go(debate(tmp_path / "a", **TEAM), VERDICT, model=Flaky(1, VERDICT))
    run, events, _ = read_run(outcome.folder)
    assert outcome.status == "completed" and any(e["event"] == "retry" for e in events)
    assert run["cost_usd"] is not None and run["cost_usd"] == run["cost_known_usd"]
    assert run["provider_failures"] == 1


def test_an_unexpected_error_is_one_plain_line(tmp_path, monkeypatch, capsys, home):
    """C5's last resort: a fault TeamRunner did not foresee prints one line, never a traceback,
    and keeps the details, with any key hidden, for a bug report."""
    from teamrunner import cli

    def broken(args):
        raise RuntimeError("something odd with sk-test-from-key-file in it")

    monkeypatch.setattr(cli, "cmd_validate", broken)
    team = debate(tmp_path / "debate", **TEAM)
    assert cli.main(["validate", str(team)]) == 3
    err = capsys.readouterr().err
    assert "TeamRunner hit a problem it did not expect: something odd with [key hidden]" in err
    assert "Traceback" not in err and "sk-test-from-key-file" not in err
    kept = (home / "last-error.txt").read_text(encoding="utf-8")
    assert "Traceback" in kept and "sk-test-from-key-file" not in kept


def test_runs_lists_a_run_whose_record_has_no_turn_count(tmp_path, capsys):
    """C10: `"turns": null` in a record made `teamrunner runs` crash."""
    from teamrunner.cli import main
    team = debate(tmp_path / "debate", **TEAM)
    outcome, _, _ = go(team, VERDICT)
    record = outcome.folder / "record.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    data["turns"] = None
    record.write_text(json.dumps(data), encoding="utf-8")
    assert main(["runs", str(team)]) == 0
    assert "  ? turns" in capsys.readouterr().out


def test_max_cost_must_be_an_ordinary_amount(capsys):
    """C10: `--max-cost inf` switched the ceiling off."""
    from teamrunner.cli import main
    for given in ("inf", "nan", "Infinity"):
        with pytest.raises(SystemExit):
            main(["run", ".", "--max-cost", given])
        assert "give an amount in US dollars above 0" in capsys.readouterr().err


def test_a_run_s_ceiling_counts_its_tool_calls(tmp_path):
    """Found in the 2026-11-16 review (C9): a single run's --max-cost did not count web searches."""
    import asyncio as aio
    from teamrunner import builtin_tools
    from teamrunner.build import load_team
    from teamrunner.builtin_tools import Answer, Context, Tool
    from teamrunner.ceiling import Ceiling
    from teamrunner.desk import Desk, TurnCard
    from teamrunner.events import Log
    web = ("---\nkind: toolkeeper\ntools:\n  web_search_brave: {}\naccess:\n  judge: standard\n---\nI search.\n")
    team, report = load_team(debate(tmp_path / "debate", **{**TEAM, "web.md": web}))
    assert team is not None, report

    async def search(args, guardrails, ctx):
        return Answer("results", service="brave", cost_usd=builtin_tools.BRAVE_PRICE_USD)

    original = builtin_tools.TOOLS["web_search_brave"]
    builtin_tools.TOOLS["web_search_brave"] = Tool("web_search_brave", "Searches.", original.arguments, search)
    try:
        ceiling = Ceiling(0.012)  # room for two searches at half a cent, not three
        ctx = Context(tmp_path / "inputs", tmp_path / "work", {}, tmp_path, ceiling=ceiling)
        desk, card = Desk(team, Log(), ctx, lambda m: {}), TurnCard("judge")
        said = [aio.run(desk.ask(team.members["web"], "judge", {"query": "q"}, card, mandatory=False))[0]
                for _ in range(3)]
    finally:
        builtin_tools.TOOLS["web_search_brave"] = original
    assert said[:2] == ["results", "results"] and said[2] == "Refused: the run's cost ceiling is reached."
    assert abs(ceiling.spent - 0.01) < 1e-9 and ceiling.reserved == 0
    assert card.by_toolkeeper["web"].used == 2  # the refused call does not use up the allowance


def test_an_unknown_price_says_how_to_add_it(tmp_path, capsys):
    """A model with no list price: before the run, and under `runs` where its cost shows `$?`,
    the person is told the cost is unknown and how to add the price to settings.yaml."""
    from teamrunner.cli import main
    team = debate(tmp_path / "debate", **TEAM)
    for path in [*team.glob("*.md"), team / "team.yaml"]:
        path.write_text(path.read_text(encoding="utf-8").replace("openai/gpt-5", "openai/gpt-zz"), encoding="utf-8")
    fake = FakeModel(VERDICT)

    async def unpriced(*args):
        reply = await FakeModel.complete(fake, *args)
        return Reply(reply.text, reply.model_resolved, reply.usage, None, reply.latency_ms)

    fake.complete = unpriced
    outcome, _, printed = go(team, VERDICT, model=fake, listers={"openai": lambda key, settings: {"gpt-zz"}})
    assert outcome.status == "completed"
    said = "openai/gpt-zz has no list price, so its cost shows as unknown ($?)"
    assert printed.count(said) == 2 and "settings.yaml" in printed  # before the run, and at its end (D182)
    assert "`price_overrides: {models: {openai/gpt-zz: {input: …, output: …}}}`" in printed
    capsys.readouterr()
    assert main(["runs", str(team)]) == 0
    listed = capsys.readouterr().out
    assert "$?" in listed and "! $?: " + said in listed


def test_retry_note_is_shown_on_a_terminal_then_wiped_and_never_kept_elsewhere():
    import io
    from teamrunner.console import Console

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    retry = {"event": "retry", "kind": "provider", "instance_path": "debate/for", "attempt": 1,
             "reason": "TeamRunner demo: the demo model is temporarily busy", "wait_ms": 8000}
    screen = Terminal()
    console = Console(stream=screen)
    console.on_event(retry)
    assert "for: TeamRunner demo: the demo model is temporarily busy · try 2, in 8s" in screen.getvalue()
    assert not screen.getvalue().endswith("\n")
    console.say("for   A short argument.")
    shown = screen.getvalue()
    assert shown.endswith("\r\033[Kfor   A short argument.\n")  # the note is wiped, then the turn

    piped = io.StringIO()
    Console(stream=piped).on_event(retry)
    assert piped.getvalue() == ""
    kept = io.StringIO()
    Console(verbose=True, stream=kept).on_event(retry)
    assert "trying again in 8s" in kept.getvalue() and kept.getvalue().endswith("\n")


@pytest.mark.parametrize("body", ["Write this member’s instructions here.\n", "\n"])
def test_unwritten_instructions_stop_a_real_run_but_not_a_rehearsal(tmp_path, body):
    starter = '---\ndescription: ""\nmodel: openai/gpt-5\n---\n' + body
    team = debate(tmp_path, **{**TEAM, "for.md": starter})
    outcome, model, printed = go(team, answers=VERDICT)
    assert outcome.exit_code == 1 and model.calls == []
    assert "for has no instructions yet" in printed
    rehearsal = run_team(team, Options(rehearse=True, quiet=True))
    assert rehearsal.exit_code == 0


# --- a key file saved by a Windows tool (review 2026-11-21, NC2) -------------------------------

@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_a_key_file_saved_by_notepad_or_powershell_is_read(tmp_path, encoding):
    from teamrunner.keys import read_env, save_key
    path = tmp_path / ".env"
    path.write_text("OPENAI_API_KEY=sk-one\nANTHROPIC_API_KEY=sk-two\n", encoding=encoding)
    assert read_env(path) == {"OPENAI_API_KEY": "sk-one", "ANTHROPIC_API_KEY": "sk-two"}
    save_key(path, "GEMINI_API_KEY", "sk-three")  # and is plain UTF-8 once TeamRunner writes it
    assert path.read_bytes().startswith(b"OPENAI_API_KEY=sk-one") and len(read_env(path)) == 3


def test_a_key_file_that_is_not_text_is_named_in_one_line(tmp_path, monkeypatch, capsys):
    from teamrunner.cli import _unexpected, main
    monkeypatch.setenv("TEAMRUNNER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / ".env").write_bytes(b"OPENAI_API_KEY=\xff\xfa\x00bad")
    team = debate(tmp_path / "debate", **TEAM)
    assert main(["run", str(team), "--rehearse", "-q", "--message", "x"]) == 1
    said = capsys.readouterr().err
    assert "is not plain text that TeamRunner can read; save it as UTF-8" in said and "Traceback" not in said
    assert _unexpected(RuntimeError("boom")) == 3  # the last resort reads the same file and must not fail


# --- review 2026-11-21: the rest of the engine list ----------------------------------------------

def test_an_unquoted_date_is_the_text_that_was_written(tmp_path):
    """NC3: YAML reads `topic: 2026-01-01` as a date, which could not be written to the record:
    the run died as a fault of TeamRunner's own and left an empty folder."""
    team = debate(tmp_path / "t", **{**TEAM, "team.yaml": "name: debate\ndefault_inputs:\n  topic: 2026-01-01\n"})
    outcome, _, _ = go(team, VERDICT)
    run, _, _ = read_run(outcome.folder)
    assert outcome.status == "completed" and run["inputs"]["topic"]["value"] == "2026-01-01"
    task = tmp_path / "task.yaml"
    task.write_text("inputs:\n  topic: 2026-02-03\n", encoding="utf-8")
    outcome, _, _ = go(team, VERDICT, Options(task_file=task))
    assert read_run(outcome.folder)[0]["inputs"]["topic"]["value"] == "2026-02-03"
    task.write_text("inputs:\n  topic:\n", encoding="utf-8")  # and an empty value is asked for, not sent as `null`
    outcome, _, _ = go(team, VERDICT, Options(task_file=task))
    assert outcome.status == "could_not_start" and "`topic:` has no value" in outcome.reason


def test_a_single_run_checks_its_ceiling_can_be_kept_before_it_starts(tmp_path, monkeypatch):
    """NC8: a model with no known longest reply stopped the run at that member's first turn,
    after the members before it had been paid."""
    from teamrunner import ceiling
    monkeypatch.setattr(ceiling, "max_reply", lambda model, params: params.get("max_tokens"))
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "prices.yaml").write_text("models:\n  openai/gpt-5: {input: 1.0, output: 10.0}\n",
                                                   encoding="utf-8")
    team = debate(tmp_path / "t", **TEAM)
    outcome, model, printed = go(team, VERDICT, Options(max_cost=5.0))
    assert outcome.status == "could_not_start" and model.calls == []
    assert "the ceiling cannot be kept" in printed and "no known longest reply" in printed
    assert not (team / "runs").exists()


def test_gather_changes_nothing_when_a_link_leads_nowhere(tmp_path, capsys):
    from teamrunner.cli import main
    team = debate(tmp_path / "t", **TEAM)
    real = tmp_path / "notes.txt"
    real.write_text("x", encoding="utf-8")
    try:
        (team / "a_notes.txt").symlink_to(real)
        (team / "b_gone.txt").symlink_to(tmp_path / "nowhere.txt")
    except OSError:
        pytest.skip("this system does not let the test make a link")
    assert main(["gather", str(team), "--yes"]) == 1
    assert "leads to something that is not there" in capsys.readouterr().err
    assert (team / "a_notes.txt").is_symlink()  # the good link was not half-replaced


def _at_a_terminal(monkeypatch, answers):
    """gather asks at a terminal; `answers` are what is typed, one per question."""
    import builtins
    import sys
    replies = iter(answers)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(replies))


def test_gather_never_writes_through_a_link_planted_at_its_old_temporary_name(tmp_path, capsys):
    from teamrunner.cli import main
    target = victim(tmp_path)
    before = kept(target)
    shared = tmp_path / "shared" / "against.md"
    shared.parent.mkdir()
    shared.write_text(NAMED["against.md"], encoding="utf-8")
    team = debate(tmp_path / "t", **{**TEAM, "against.md": None})
    link(team / "against.md", shared)
    link(team / "against.md.gathering", target)
    assert main(["gather", str(team), "--yes"]) == 1  # the planted link itself is not a team file
    assert kept(target) == before
    assert (team / "against.md.gathering").is_symlink()
    assert not (team / "against.md").is_symlink()
    assert (team / "against.md").read_text(encoding="utf-8") == NAMED["against.md"]
    printed = capsys.readouterr().out
    assert str(shared.resolve()) in printed and "outside your teamrunner workspace" in printed


def test_gather_asks_for_each_link_and_enter_means_no(tmp_path, monkeypatch, capsys):
    from teamrunner.cli import main
    shared = tmp_path / "shared"
    shared.mkdir()
    for name in ("against.md", "for.md"):
        (shared / name).write_text(NAMED[name], encoding="utf-8")
    team = debate(tmp_path / "t", **{**TEAM, "against.md": None, "for.md": None})
    link(team / "against.md", shared / "against.md")
    link(team / "for.md", shared / "for.md")
    _at_a_terminal(monkeypatch, ["", "y"])  # against.md: Enter; for.md: y
    assert main(["gather", str(team)]) == 1  # one link is left
    assert (team / "against.md").is_symlink()
    assert not (team / "for.md").is_symlink()
    assert "left as a link" in capsys.readouterr().out


def test_gather_brings_in_only_team_files(tmp_path, capsys):
    """D183 (11): a .sh, a file with no ending, a dotfile and a .yml are refused without a
    question; a folder with one .py in it is refused whole."""
    from teamrunner.cli import main
    shared = tmp_path / "shared"
    (shared / "tools").mkdir(parents=True)
    (shared / "tools" / "a.md").write_text("notes\n", encoding="utf-8")
    (shared / "tools" / "run.py").write_text("print(1)\n", encoding="utf-8")
    for name in ("setup.sh", "id_rsa", ".bashrc", "x.yml"):
        (shared / name).write_text("x\n", encoding="utf-8")
    team = debate(tmp_path / "t", **TEAM)
    for name in ("setup.sh", "id_rsa", ".bashrc", "x.yml"):
        link(team / name, shared / name)
    link(team / "notes.md", shared / "id_rsa")  # named as a team file, but what it leads to is not one
    link(team / "tools", shared / "tools", folder=True)
    assert main(["gather", str(team), "--yes"]) == 1
    for name in ("setup.sh", "id_rsa", ".bashrc", "x.yml", "notes.md", "tools"):
        assert (team / name).is_symlink(), name
    printed = capsys.readouterr().out
    assert printed.count("it is not a team file") == 5
    assert "not team files (.md or .yaml), so none of it is copied: run.py" in printed


def test_gather_brings_in_a_folder_of_team_files_and_reports_a_key_in_it(tmp_path, monkeypatch, capsys):
    from teamrunner.cli import main
    ws = workspace(tmp_path, monkeypatch)
    lib = ws / "shared" / "lib"
    lib.mkdir()
    (lib / "a.md").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n", encoding="utf-8")
    (lib / "b.yaml").write_text("x: 1\n", encoding="utf-8")
    (lib / ".gitignore").write_text("runs/\n", encoding="utf-8")
    team = debate(ws / "teams" / "t", **TEAM)
    link(team / "lib", lib, folder=True)
    assert main(["gather", str(team), "--yes"]) == 0
    assert (team / "lib").is_dir() and not (team / "lib").is_symlink()
    assert sorted(p.name for p in (team / "lib").iterdir()) == [".gitignore", "a.md", "b.yaml"]
    printed = capsys.readouterr().out
    assert "outside your teamrunner workspace" not in printed
    assert f"{Path('t', 'lib', 'a.md')}:1 looks like it holds a key" in printed  # backslashes on Windows
    assert not [p for p in team.iterdir() if p.name.endswith(".gathering")]


def test_a_workspace_folder_kept_in_the_key_file_is_not_hidden_as_a_key(tmp_path, monkeypatch):
    from teamrunner.keys import stored_secrets
    monkeypatch.setenv("TEAMRUNNER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / ".env").write_text("TEAMRUNNER_WORKSPACE=/Users/me/teamrunner\nOPENAI_API_KEY=sk-real\n",
                                            encoding="utf-8")
    assert stored_secrets() == ["sk-real"]
