# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""D182: one settings file, ~/.teamrunner/settings.yaml, for prices, connections and
diagrams; keys and sign-ins stay apart."""

import os

import pytest

from teamrunner import connections, settings
from teamrunner.prices import load_prices, model_price

from test_run import TEAM, go, home  # noqa: F401
from test_validate import debate

WRITTEN = """\
# my settings
diagrams: across   # wide screen
price_overrides:
  models:
    openai/gpt-5: {input: 1.0, output: 10.0}   # our rate
"""


def test_a_write_keeps_the_persons_comments_and_other_parts(home):
    home.mkdir(exist_ok=True)
    (home / "settings.yaml").write_text(WRITTEN, encoding="utf-8")
    connections.add_connection("gmail")
    text = (home / "settings.yaml").read_text(encoding="utf-8")
    assert text.startswith("# my settings\ndiagrams: across   # wide screen\n")
    assert "{input: 1.0, output: 10.0}   # our rate" in text and "connections:\n  gmail:\n" in text
    if os.name != "nt":  # Windows keeps a file private by its folder, not its mode
        assert oct((home / "settings.yaml").stat().st_mode & 0o777) == "0o600"
    connections.remove_connection("gmail")
    assert (home / "settings.yaml").read_text(encoding="utf-8") == WRITTEN  # the part goes, the rest stays


def test_a_file_that_cannot_be_read_is_never_written_over(home):
    home.mkdir(exist_ok=True)
    half = "price_overrides:\n  models: {openai/gpt-5: {input: 1.0\n"
    (home / "settings.yaml").write_text(half, encoding="utf-8")
    with pytest.raises(connections.ConnectionProblem, match="not valid YAML"):
        connections.add_connection("gmail")
    with pytest.raises(settings.SettingsProblem, match="Fix it first"):
        settings.set_diagram_direction("across")
    assert (home / "settings.yaml").read_text(encoding="utf-8") == half
    assert settings.diagram_direction() == "down"


def test_a_mistake_in_one_part_does_not_stop_another(home):
    home.mkdir(exist_ok=True)
    (home / "settings.yaml").write_text("price_overrides:\n  models: [oops]\n", encoding="utf-8")
    connections.add_connection("gcal")
    assert list(connections.read_connections()) == ["gcal"]
    prices = load_prices()
    assert prices.problems and "settings.yaml (under `price_overrides:`)" in prices.problems[0]


def test_prices_come_from_settings_and_say_so(home):
    home.mkdir(exist_ok=True)
    (home / "settings.yaml").write_text(WRITTEN, encoding="utf-8")
    (home / "prices.yaml").write_text("models:\n  openai/gpt-5: {input: 9.0, output: 9.0}\n", encoding="utf-8")
    prices = load_prices()
    assert prices.models["openai/gpt-5"] == (1.0, 10.0) and not prices.notes  # settings win; old file unread
    assert model_price("openai/gpt-5", prices)["source"].endswith("settings.yaml (under `price_overrides:`)")


def test_an_older_prices_file_is_still_read_with_a_note(tmp_path, home):
    home.mkdir(exist_ok=True)
    (home / ".env").write_text("OPENAI_API_KEY=sk-test\n", encoding="utf-8")
    (home / "prices.yaml").write_text("models:\n  openai/gpt-5: {input: 1.0, output: 10.0}\n", encoding="utf-8")
    prices = load_prices()
    assert prices.models["openai/gpt-5"] == (1.0, 10.0)
    [note] = prices.notes
    assert "settings.yaml, under `price_overrides:`" in note and "prices.yaml is still read" in note
    _, _, printed = go(debate(tmp_path, **TEAM))
    assert "price overrides now belong in" in printed


def test_no_prices_anywhere_points_to_settings(home):
    prices = load_prices()
    assert not prices.problems and not prices.notes
    assert prices.shown.endswith("settings.yaml (under `price_overrides:`)")


def test_diagram_direction(home):
    assert settings.diagram_direction() == "down"
    settings.set_diagram_direction("across")
    assert settings.diagram_direction() == "across"
    assert (home / "settings.yaml").read_text(encoding="utf-8").startswith("# This computer's TeamRunner settings")
    with pytest.raises(settings.SettingsProblem, match="`down` or `across`"):
        settings.set_diagram_direction("sideways")
    (home / "settings.yaml").write_text("diagram: across\ndiagrams: sideways\n", encoding="utf-8")
    assert settings.diagram_direction() == "down"
    said = " ".join(settings.notes())
    assert "does not read `diagram:`" in said and "`diagrams:` is `down` or `across`" in said


def test_diagrams_follow_the_setting_everywhere(tmp_path, home):
    from teamrunner.build import load_team
    from teamrunner.explain import mermaid
    from teamrunner.flowgraph import mermaid_graph
    from teamrunner.ui import api
    team, _ = load_team(debate(tmp_path, **TEAM))
    graph = {"nodes": [{"id": "a", "label": "a"}, {"id": "b", "label": "b"}], "edges": [{"source": "a", "target": "b"}]}
    down = mermaid(team)
    assert down.startswith("flowchart TD") and "direction TB" in down and "LR" not in down
    assert api.set_diagrams("across") == {"diagrams": "across"}
    across = mermaid(team)
    assert across.startswith("flowchart LR") and "direction LR" in across and "TD" not in across and "TB" not in across
    assert mermaid_graph(graph, counts=False).startswith("flowchart LR")
    with pytest.raises(ValueError):
        api.set_diagrams("sideways")


def test_an_older_connections_file_is_still_read_with_a_note(home):
    # Backwards compatible until 0.2 decides (Kumar, 2026-12-01).
    home.mkdir(exist_ok=True)
    (home / "connections.yaml").write_text(
        "gmail:\n  sign_in: google\n  url: https://gmailmcp.googleapis.com/mcp/v1\n", encoding="utf-8")
    assert list(connections.read_connections()) == ["gmail"]
    assert any("connections.yaml is still read" in n for n in settings.notes())
    connections.add_connection("gcal")  # a change writes both into settings.yaml, which is read from then on
    assert "connections:\n  gmail:\n" in (home / "settings.yaml").read_text(encoding="utf-8")
    assert list(connections.read_connections()) == ["gmail", "gcal"]
    assert not any("connections.yaml" in n for n in settings.notes())
