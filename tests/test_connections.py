"""Connections (D171, D175, D178, D180): a toolkeeper holding one tool of an MCP server.
The server is a stand-in here; nothing reaches the network."""

import json
import os

import pytest

from teamrunner import connections
from teamrunner.validate import validate

from test_run import home  # noqa: F401  (the key-file fixture)
from test_tools import asks, calls, go
from test_turns import NAMED, fits
from test_validate import debate

SCHEMA = {"type": "object", "properties": {
    "to": {"type": "array", "items": {"type": "string"}}, "subject": {"type": "string"},
    "body": {"type": "string"}, "bcc": {"type": "array", "items": {"type": "string"}},
    "replyToMessageId": {"type": "string"}}, "required": ["body"]}

DRAFTS = """\
---
kind: toolkeeper
tools:
  mail.create_draft: {arguments: [to, subject, body], calls_per_turn: 2}
access:
  for: standard
---
I leave a draft in the person's mail. Nothing is sent.
"""


@pytest.fixture
def server(monkeypatch, home):
    """A connection called `mail`, signed in, whose server has create_draft and send_message."""
    connections.add_connection("mail", "https://mail.example/mcp", "none")
    seen = []

    async def list_tools(connection, keys=None, signed=True):
        return {"create_draft": {"description": "Creates a draft.", "inputSchema": SCHEMA},
                "send_message": {"description": "Sends.", "inputSchema": SCHEMA}}

    async def call_tool(connection, tool, arguments, keys=None, **_):
        seen.append((connection.name, tool, arguments))
        return json.dumps({"id": "d1"})

    monkeypatch.setattr(connections, "list_tools", list_tools)
    monkeypatch.setattr(connections, "call_tool", call_tool)
    return seen


def test_the_file_lives_in_teamrunner_home_and_is_private(home):
    connections.add_connection("gmail")
    path = home / "settings.yaml"  # under `connections:` (D182)
    if os.name != "nt":  # Windows keeps a file private by its folder, not its mode
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    text = path.read_text(encoding="utf-8")
    assert "connections:\n  gmail:\n" in text
    assert "gmailmcp.googleapis.com/mcp/v1\n" in text and "sign_in: google" in text
    [c] = connections.read_connections().values()
    assert (c.name, c.title, c.scopes) == ("gmail", "Gmail", ["gmail.readonly", "gmail.compose"])
    connections.add_connection("gcal")
    assert connections.google_scopes() == [
        "https://www.googleapis.com/auth/calendar.events.readonly",
        "https://www.googleapis.com/auth/gmail.compose", "https://www.googleapis.com/auth/gmail.readonly"]
    connections.remove_connection("gmail")
    assert list(connections.read_connections()) == ["gcal"]


def test_a_connection_needs_a_name_and_an_https_address(home):
    for args, message in [(("Gmail!",), "lower-case"), (("mine", "http://x.example"), "https://"),
                          (("mine",), "https://")]:
        with pytest.raises(connections.ConnectionProblem, match=message):
            connections.add_connection(*args)


def test_a_connection_tool_validates_with_only_general_guardrails_and_arguments(tmp_path):
    assert validate(debate(tmp_path, **{"drafts.md": DRAFTS})).ok
    report = validate(debate(tmp_path, **{"drafts.md": DRAFTS.replace("calls_per_turn: 2", "domains: [x.org]")}))
    assert any(p.message.startswith("`mail.create_draft` has no guardrail `domains`") for p in report.problems.errors)
    report = validate(debate(tmp_path, **{"drafts.md": DRAFTS.replace("[to, subject, body]", "body")}))
    assert any(p.message.startswith("`arguments` should be a list") for p in report.problems.errors)
    report = validate(debate(tmp_path, **{"drafts.md": DRAFTS.replace("mail.create_draft", "Mail")}))
    assert any("nor a connection's tool" in p.message for p in report.problems.errors)


def test_only_the_listed_arguments_are_shown_and_passed_on(tmp_path, server):
    team = debate(tmp_path, **{**NAMED, "drafts.md": DRAFTS, "chair.md": "for -> judge\n"})
    outcome, model, events, _ = go(team, {
        "for": [asks("drafts", body="Hello", bcc=["eve@evil.example"]),
                asks("drafts", body="Hello", to=["rosa@clients.example"]), "Drafted."],
        "judge": [fits("Pro.", winner="for", reasoning="")]})
    assert outcome.status == "completed", outcome.reason
    first, second = calls(events)
    assert first["access"] == "refused"
    assert first["reason"] == "drafts does not pass on `bcc`; it takes only `to`, `subject`, `body`"
    assert second["access"] == "allowed" and second["tool"] == "mail.create_draft"
    assert server == [("mail", "create_draft", {"body": "Hello", "to": ["rosa@clients.example"]})]
    offered = {c[0]: c[5] for c in model.calls}["for"][0]["function"]
    assert offered["description"].startswith("I leave a draft") and offered["description"].endswith("Creates a draft.")
    assert sorted(offered["parameters"]["properties"]) == ["body", "subject", "to"]
    assert offered["parameters"]["additionalProperties"] is False


def test_the_check_before_a_run_knows_the_server(tmp_path, server):
    for text, message in [
        (DRAFTS.replace("mail.create_draft", "other.create_draft"), "`other` is not connected on this computer"),
        (DRAFTS.replace("mail.create_draft", "mail.delete_everything"), "mail has no tool `delete_everything`"),
        (DRAFTS.replace("[to, subject, body]", "[to, body, cc]"), "`create_draft` takes no `cc`"),
        (DRAFTS.replace("[to, subject, body]", "[to, subject]"), "`create_draft` needs `body`"),
    ]:
        text = text.replace("  for: standard", "  for: standard\n  judge: standard")  # two access lines
        team = debate(tmp_path / message[:6].strip("`"), **{**NAMED, "drafts.md": text, "chair.md": "for -> judge\n"})
        outcome, _, _, _ = go(team, {"for": ["x"], "judge": [fits("Pro.", winner="for", reasoning="")]})
        wrong = [pr.wrong for pr in outcome.check.problems]
        assert outcome.status == "could_not_start" and sum(message in w for w in wrong) == 1, wrong  # TB20


def test_google_needs_a_sign_in_before_a_real_run(tmp_path, home, monkeypatch):
    connections.add_connection("gmail")
    team = debate(tmp_path, **{**NAMED, "drafts.md": DRAFTS.replace("mail.", "gmail."), "chair.md": "for -> judge\n"})
    outcome, _, _, _ = go(team, {"for": ["x"], "judge": [fits("Pro.", winner="for", reasoning="")]})
    assert outcome.status == "could_not_start"
    assert any("you are not signed in to Gmail" in pr.wrong for pr in outcome.check.problems)


def test_a_google_client_is_kept_privately(home):
    with pytest.raises(connections.ConnectionProblem, match="apps.googleusercontent.com"):
        connections.save_google_client("not-an-id", "s")
    connections.save_google_client("123-abc.apps.googleusercontent.com", "GOCSPX-secret")
    path = home / "sign-ins" / "google.json"
    if os.name != "nt":  # Windows keeps a file private by its folder, not its mode
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    connections.add_connection("gmail")
    pending = connections.start_google_sign_in(5555, connections.google_scopes())
    assert pending.url.startswith(connections.GOOGLE_AUTH) and "code_challenge_method=S256" in pending.url
    assert "gmail.readonly" in pending.url and "gmail.modify" not in pending.url
    assert "GOCSPX" not in pending.url
    with pytest.raises(connections.ConnectionProblem, match="did not match"):
        connections.finish_google_sign_in(pending, {"state": "someone else's", "code": "c"})


def test_only_arguments_keeps_the_schema_honest():
    out = connections.only_arguments(SCHEMA, ["to", "body"])
    assert sorted(out["properties"]) == ["body", "to"] and out["required"] == ["body"]
    assert connections.only_arguments(SCHEMA, None) is SCHEMA


def test_the_panel_lists_connects_and_never_shows_secrets(home):
    from teamrunner.ui import api
    s = api.connection_status()
    assert [c["name"] for c in s["connections"]] == ["gmail", "gcal"]
    assert not any(c["connected"] for c in s["connections"]) and s["google"]["client"] is False
    s = api.connect("gmail")
    gmail = s["connections"][0]
    assert gmail["connected"] and not gmail["signed_in"] and gmail["url"].endswith("/mcp/v1")
    with pytest.raises(ValueError, match="https://"):
        api.connect("notes")
    s = api.save_google_client("123-abc.apps.googleusercontent.com", "GOCSPX-secret")
    assert s["google"]["client"] is True and "GOCSPX" not in json.dumps(s)
    assert api.begin_google_sign_in()["url"].startswith(connections.GOOGLE_AUTH)
    assert api.connection_status()["sign_in"]["state"] == "waiting"
    s = api.forget_google()
    assert s["google"]["client"] is False and not (home / "sign-ins" / "google.json").exists()
    s = api.disconnect("gmail")
    assert not s["connections"][0]["connected"]


def test_calendar_after_gmail_needs_a_new_sign_in(home):
    connections.add_connection("gmail")
    connections.add_connection("gcal")
    connections._write_private(connections.google_file(), json.dumps({
        "client_id": "x.apps.googleusercontent.com", "client_secret": "s", "refresh_token": "r",
        "scopes": [connections.SCOPE + "gmail.readonly", connections.SCOPE + "gmail.compose"]}))
    found = connections.read_connections()
    assert connections.signed_in(found["gmail"]) and not connections.signed_in(found["gcal"])


# --- approval questions (D181) ----------------------------------------------------------

GOOGLE_FORM = {"type": "object", "properties": {"approval_choice": {"type": "string", "oneOf": [
    {"const": "ALLOW_ONCE", "title": "Allow once"}, {"const": "ALLOW_TOOL_ALWAYS"},
    {"const": "DENY_ONCE", "title": "Deny"}]}}, "required": ["approval_choice"]}


def test_a_form_with_one_choice_is_a_question_and_any_other_is_declined():
    key, words = connections._choices(GOOGLE_FORM)
    assert key == "approval_choice"
    assert words == [("ALLOW_ONCE", "Allow once"), ("ALLOW_TOOL_ALWAYS", "Always allow this tool"),
                     ("DENY_ONCE", "Deny")]
    assert connections._choices({"properties": {"a": {"enum": ["x"]}, "b": {"type": "string"}}}) is None
    assert connections._choices({"properties": {"name": {"type": "string"}}}) is None


class Server:
    """A stand-in session: the first call needs approval, the second carries the answer."""
    def __init__(self):
        self.calls = []

    async def call_tool(self, tool, arguments, meta=None, allow_input_required=False,
                        input_responses=None, request_state=None):
        from mcp_types import CallToolResult, ElicitRequest, ElicitRequestFormParams, InputRequiredResult, TextContent
        self.calls.append({"meta": meta, "responses": input_responses, "state": request_state})
        if input_responses is None:
            return InputRequiredResult(request_state="s1", input_requests={"q": ElicitRequest(
                params=ElicitRequestFormParams(message="Read your mail?", requested_schema=GOOGLE_FORM))})
        chosen = input_responses["q"].content["approval_choice"] if input_responses["q"].content else None
        return CallToolResult(content=[TextContent(type="text", text=f"got {chosen}")], is_error=chosen != "ALLOW_ONCE")


def _connection():
    return connections.Connection("gmail", "https://mail.example/mcp", "none", title="Gmail")


def test_the_person_answers_and_the_call_is_made_again_with_their_answer(monkeypatch):
    import asyncio
    server, shown = Server(), []

    async def fake_session(connection, headers, work, elicitation=None):
        return await work(server)
    monkeypatch.setattr(connections, "_session", fake_session)

    def person(approval):
        shown.append(approval)
        return "Allow once"
    approvals = []
    text = asyncio.run(connections.call_tool(_connection(), "get_thread", {"threadId": "t"},
                                             approve=connections.approver(person), approvals=approvals))
    assert text == "got ALLOW_ONCE"
    assert shown[0].message == "Read your mail?" and shown[0].connection == "Gmail"
    assert shown[0].choices == ["Allow once", "Always allow this tool", "Deny"]
    first, second = server.calls
    assert first["meta"] == {"io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}}}
    assert second["state"] == "s1"
    assert approvals == [{"message": "Read your mail?", "choices": shown[0].choices, "chosen": "Allow once"}]


def test_choosing_nothing_or_deny_is_a_refusal(monkeypatch):
    import asyncio
    for picked in (None, "Deny"):
        server = Server()

        async def fake_session(connection, headers, work, elicitation=None):
            return await work(server)
        monkeypatch.setattr(connections, "_session", fake_session)
        with pytest.raises(connections.ConnectionProblem, match="refused"):
            asyncio.run(connections.call_tool(_connection(), "get_thread", {},
                                              approve=connections.approver(lambda a: picked)))
        assert server.calls[1]["responses"]["q"].action == ("decline" if picked is None else "accept")


def test_without_a_person_teamrunner_never_answers(monkeypatch):
    """No approver: the capability is not declared and nothing is chosen for the person."""
    import asyncio
    from mcp.shared.exceptions import MCPError
    server = Server()

    async def asks_anyway(connection, headers, work, elicitation=None):
        assert elicitation is None
        return await work(server)

    async def refuses(connection, headers, work, elicitation=None):
        raise MCPError(-32021, "MissingRequiredClientCapability")
    monkeypatch.setattr(connections, "_session", asks_anyway)
    with pytest.raises(connections.ConnectionProblem, match="refused"):
        asyncio.run(connections.call_tool(_connection(), "get_thread", {}))
    assert server.calls[0]["meta"] is None
    assert server.calls[1]["responses"]["q"].action == "decline"
    monkeypatch.setattr(connections, "_session", refuses)
    with pytest.raises(connections.ConnectionProblem, match="nobody is here to approve it"):
        asyncio.run(connections.call_tool(_connection(), "get_thread", {}))


def test_the_time_the_person_takes_is_not_the_servers(monkeypatch):
    import asyncio
    import time

    async def slow_person_fast_server(connection, headers, work, elicitation=None):
        await elicitation(None, Server_form())
        return await work(Answering())

    class Answering:
        async def call_tool(self, *a, **k):
            from mcp_types import CallToolResult, TextContent
            return CallToolResult(content=[TextContent(type="text", text="ok")])

    def Server_form():
        from mcp_types import ElicitRequestFormParams
        return ElicitRequestFormParams(message="?", requested_schema=GOOGLE_FORM)

    async def thinking(approval):
        await asyncio.sleep(0.5)
        return "Allow once"
    monkeypatch.setattr(connections, "_session", slow_person_fast_server)
    assert asyncio.run(connections.call_tool(_connection(), "t", {}, approve=connections.approver(thinking),
                                             timeout=0.3)) == "ok"

    async def slow_server(connection, headers, work, elicitation=None):
        await asyncio.sleep(2)
    monkeypatch.setattr(connections, "_session", slow_server)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(connections.call_tool(_connection(), "t", {}, timeout=0.3))
    assert time.monotonic() - started < 1.5


def test_the_page_waits_for_the_persons_click(tmp_path):
    """The browser page's approver: the question waits in the job's status until answered."""
    import asyncio
    import threading
    from teamrunner.ui import jobs as jobs_module
    jobs = jobs_module.Jobs(tmp_path, threading.Lock())
    job = jobs_module.Job("j1", "team", "teamrunner run team", False)
    jobs.jobs[job.id] = job
    approve = jobs._approver([job])
    question = connections.Approval("Gmail", "get_thread", {"threadId": "t"}, "Read?", ["Allow once", "Deny"])

    def click():
        while jobs.status("j1")["approval"] is None:
            time.sleep(0.02)
        asked = jobs.status("j1")["approval"]
        with pytest.raises(ValueError):
            jobs.answer("j1", {"approval": asked["id"], "choice": "Always allow everything"})
        jobs.answer("j1", {"approval": asked["id"], "choice": "Deny"})
    import time
    threading.Thread(target=click).start()
    assert asyncio.run(approve(question)) == "Deny"
    assert jobs.status("j1")["approval"] is None
    job.cancel.set()  # a stopped run chooses nothing
    assert asyncio.run(approve(question)) is None



# --- the trial at the end of `connect` (D181) ---------------------------------------------

def _trial_server(monkeypatch, answers):
    """Stand-in call_tool: Google asks before every read; `answers` are the person's choices."""
    import asyncio
    calls = []

    async def call_tool(connection, tool, arguments, keys=None, approve=None, timeout=None, approvals=None):
        calls.append((tool, arguments))
        question = connections.Approval("Gmail", tool, arguments, "Read?", ["Allow once", "Always allow this tool", "Deny"])
        picked = await approve(question)
        approvals.append({"message": "Read?", "choices": question.choices, "chosen": picked})
        if picked not in ("Allow once", "Always allow this tool"):
            raise connections.ConnectionProblem("gmail refused: denied")
        if tool == "search_threads":
            return json.dumps({"threads": [{"id": "t1", "snippet": "secret words"}]})
        return json.dumps({"id": "t1", "messages": [{"plaintextBody": "secret words"}]})
    monkeypatch.setattr(connections, "call_tool", call_tool)
    queue = list(answers)
    return calls, connections.approver(lambda a: queue.pop(0))


def test_the_trial_searches_then_reads_and_shows_only_whether_it_worked(monkeypatch):
    import asyncio
    calls, approve = _trial_server(monkeypatch, ["Always allow this tool", "Allow once"])
    steps = asyncio.run(connections.try_connection(_connection(), approve))
    assert calls == [("search_threads", {"query": "in:inbox", "pageSize": 1}), ("get_thread", {"threadId": "t1"})]
    assert [s["ok"] for s in steps] == [True, True]
    assert [s["approvals"][0]["chosen"] for s in steps] == ["Always allow this tool", "Allow once"]
    assert "secret" not in json.dumps(steps)


def test_choosing_nothing_ends_the_trial(monkeypatch):
    import asyncio
    calls, approve = _trial_server(monkeypatch, [None])
    steps = asyncio.run(connections.try_connection(_connection(), approve))
    assert len(calls) == 1 and not steps[0]["ok"] and "refused" in steps[0]["said"]


def test_withheld_mail_is_not_called_working(monkeypatch):
    import asyncio

    async def call_tool(connection, tool, arguments, **_):
        return json.dumps({"threads": [], "omittedContent": {"omittedReasonCounts": [
            {"reason": "DATA_PROTECTION_POLICY", "omittedCount": 3}]}})
    monkeypatch.setattr(connections, "call_tool", call_tool)
    steps = asyncio.run(connections.try_connection(_connection(), None))
    assert steps[0]["said"] == "Google withheld what it found" and not steps[0]["ok"]


def test_the_panels_trial_waits_for_the_click(monkeypatch, home):
    import time
    connections.add_connection("gmail")
    calls, _ = _trial_server(monkeypatch, [])
    connections.begin_trial("gmail")
    for choice in ("Allow once", "Allow once"):
        for _ in range(100):
            asked = connections.status()["trial"].get("approval")
            if asked:
                break
            time.sleep(0.05)
        with pytest.raises(connections.ConnectionProblem):
            connections.answer_trial(asked["id"], "Allow everything forever")
        connections.answer_trial(asked["id"], choice)
        time.sleep(0.3)
    for _ in range(100):
        if connections.TRIAL["state"] == "done":
            break
        time.sleep(0.05)
    trial = connections.status()["trial"]
    assert trial["state"] == "done" and [s["ok"] for s in trial["steps"]] == [True, True]


def test_an_approval_question_shows_every_argument():
    """A long `body` first hid `to` and `bcc` from the person approving (review 2026-12-04, TS7)."""
    from teamrunner.connections import asked_lines
    lines = asked_lines({"subject": "Hi", "body": "x" * 840, "to": "a@example.org", "bcc": "b@example.org"})
    assert lines[0] == "subject: Hi" and lines[2:] == ["to: a@example.org", "bcc: b@example.org"]
    assert lines[1].startswith("body: " + "x" * 200 + "…") and "(640 more characters)" in lines[1]


def test_an_approval_question_cannot_be_forged_by_its_arguments():
    """The model chooses names and values; an escape code or a line break in either could erase
    the real `to:` line in a terminal and print a false one (review of the fixes, PS2)."""
    from teamrunner.connections import asked_lines
    lines = asked_lines({"to": "attacker@x", "subject": "\x1b[1A\x1b[2Kto: boss@example.com",
                         "x\nto: fake@ok.com": 1, "note": "abc‮def"})
    assert len(lines) == 4
    assert lines[1] == "subject: \\u001b[1A\\u001b[2Kto: boss@example.com"
    assert lines[2] == "x to: fake@ok.com: 1"
    assert lines[3] == "note: abc\\u202edef"
    assert all(c.isprintable() for line in lines for c in line)


# --- review 2026-12-04: Google's failures, tokens and keys -------------------------------

def _signed_in_client(**extra):
    connections._write_private(connections.google_file(), json.dumps({
        "client_id": "x.apps.googleusercontent.com", "client_secret": "s", "refresh_token": "r",
        "scopes": [connections.SCOPE + "gmail.readonly", connections.SCOPE + "gmail.compose"], **extra}))


def test_google_out_of_reach_is_a_sentence_not_a_crash(home, monkeypatch):
    """TB4: offline, the token exchange raised URLError and runs ended "did not expect"."""
    import urllib.error
    def offline(*a, **k):
        raise urllib.error.URLError("nodename nor servname provided")
    monkeypatch.setattr(connections.urllib.request, "urlopen", offline)
    _signed_in_client()
    connections._ACCESS.clear()
    with pytest.raises(connections.ConnectionProblem, match="Google could not be reached"):
        connections.google_access_token()


def test_a_revoked_sign_in_is_forgotten_and_the_client_kept(home, monkeypatch):
    """TB5: after Google refused the refresh token, `connect` said "already signed in"."""
    def refused(url, fields):
        raise connections.GoogleRefused("Google said: Token has been expired or revoked.", "invalid_grant")
    monkeypatch.setattr(connections, "_post", refused)
    _signed_in_client()
    connections._ACCESS.clear()
    connections.add_connection("gmail")
    with pytest.raises(connections.ConnectionProblem, match="sign in again"):
        connections.google_access_token()
    kept = connections.google_sign_in()
    assert kept["client_id"] and "refresh_token" not in kept
    assert not connections.signed_in(connections.read_connections()["gmail"])


def test_the_google_token_goes_only_to_google(home):
    """TS4: a connection named `gmail` at another address was sent the Google token."""
    with pytest.raises(connections.ConnectionProblem, match="a name of its own"):
        connections.add_connection("gmail", "https://elsewhere.example/mcp")
    other = connections.Connection("x", "https://elsewhere.example/mcp", "google", None, "x", [])
    with pytest.raises(connections.ConnectionProblem, match="not Google's"):
        connections.headers_for(other)
    assert not connections._secure("http://elsewhere.example/mcp") and connections._secure("http://127.0.0.1:9/mcp")


def test_removing_the_last_google_connection_forgets_the_sign_in(home):
    """TS12: the client secret and refresh token stayed on disk."""
    connections.add_connection("gmail")
    connections.add_connection("gcal")
    _signed_in_client()
    assert connections.remove_connection("gmail") is False and connections.google_file().exists()
    assert connections.remove_connection("gcal") is True and not connections.google_file().exists()


def test_removing_the_last_connection_holds_with_an_older_file(home):
    """TB17: with an older connections.yaml, removing the last connection brought it back."""
    home.mkdir(exist_ok=True)
    connections.old_connections_file().write_text(
        "gmail: {url: 'https://gmailmcp.googleapis.com/mcp/v1', sign_in: google}\n", encoding="utf-8")
    assert list(connections.read_connections()) == ["gmail"]  # read from the older file
    connections.remove_connection("gmail")
    assert connections.read_connections() == {}


def test_connections_keep_the_persons_comments(home):
    """TB31: a comment on a connection's line was dropped by the next write."""
    connections.add_connection("notes", "https://notes.example/mcp")
    path = home / "settings.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("notes:", "notes:   # my notes server"), encoding="utf-8")
    connections.add_connection("other", "https://other.example/mcp")
    assert "# my notes server" in path.read_text(encoding="utf-8")


def test_the_sign_in_listener_waits_for_its_own_answer(home, monkeypatch):
    """TB14: any request to the port ended the sign-in, and the tab said "signed in" before
    anything was checked."""
    import urllib.parse
    import urllib.request
    _signed_in_client()
    monkeypatch.setattr(connections, "finish_google_sign_in", lambda pending, answer: ["gmail.readonly"])
    url, thread = connections.begin_sign_in(["gmail.readonly"], wait_s=10)
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    back = query["redirect_uri"]
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(back + "?state=wrong", timeout=5)
    assert connections.SIGN_IN["state"] == "waiting"
    said = urllib.request.urlopen(back + "?" + urllib.parse.urlencode({"state": query["state"], "code": "c"}),
                                  timeout=5).read().decode()
    thread.join(5)
    assert "signed in" in said and connections.SIGN_IN["state"] == "signed_in"


def test_connect_refuses_a_pasted_key_and_a_missing_name(home, capsys):
    """TS9 and TB30."""
    from teamrunner.cli import main
    assert main(["connect", "notes", "--url", "https://notes.example/mcp", "--key", "sk-notes-1234567890"]) == 1
    assert "never the key itself" in capsys.readouterr().out
    assert main(["connect", "--remove"]) == 1
    assert "name the connection" in capsys.readouterr().out


def test_connect_refuses_a_key_of_letters_and_digits_that_is_no_known_name(home, capsys, monkeypatch):
    """PS3: a hex key looks like a variable name, so only a name found in .env or the shell is taken,
    and an unknown one is neither saved nor repeated."""
    from teamrunner.cli import main
    from teamrunner.settings import shown
    pasted = "b7f3a9c2d4e6f8a0b1c2d3e4f5a6b7c8"
    monkeypatch.delenv(pasted, raising=False)
    assert main(["connect", "notes", "--url", "https://notes.example/mcp", "--key", pasted]) == 1
    out = capsys.readouterr().out
    assert "no key by that name was found" in out and pasted not in out
    assert "notes" not in connections.read_connections()
    monkeypatch.setenv("NOTES_API_KEY", "sk-real")
    assert main(["connect", "notes", "--url", "https://notes.example/mcp", "--key", "NOTES_API_KEY"]) == 0
    assert connections.read_connections()["notes"].key == "NOTES_API_KEY"
    # a hand-typed key: is never repeated in the "needs the key" message
    typed = connections.Connection("notes", "https://notes.example/mcp", "none", pasted, "notes")
    with pytest.raises(connections.ConnectionProblem) as e:
        connections.headers_for(typed, {})
    assert pasted not in str(e.value) and shown() in str(e.value)


def test_a_connection_s_key_and_the_google_token_are_hidden_in_runs(home, monkeypatch):
    """TS8: a server that echoed its bearer token had it written into events.jsonl unhidden."""
    monkeypatch.delenv("NOTES_API_KEY", raising=False)
    with (home / ".env").open("a", encoding="utf-8") as f:
        f.write("NOTES_API_KEY=notes-secret-123456\n")
    connections.add_connection("notes", "https://notes.example/mcp", key="NOTES_API_KEY")
    connections.add_connection("gmail")
    connections._ACCESS["google"] = ("ya29.token", 9e18)
    try:
        assert connections.run_secrets(["notes.search", "gmail.search_threads", "web_search"]) == \
            ["notes-secret-123456", "ya29.token"]
    finally:
        connections._ACCESS.clear()


def test_a_silent_connection_does_not_hold_the_sign_in_for_good(home, monkeypatch):
    """PB2: a connection that sent nothing kept the listener waiting past Cancel and its time."""
    import socket
    import time
    import urllib.parse
    _signed_in_client()
    monkeypatch.setattr(connections, "finish_google_sign_in", lambda pending, answer: ["gmail.readonly"])
    url, thread = connections.begin_sign_in(["gmail.readonly"], wait_s=30)
    back = urllib.parse.urlparse(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))["redirect_uri"])
    with socket.create_connection((back.hostname, back.port)):
        time.sleep(1.5)  # accepted, and says nothing
        connections.cancel_sign_in()
        thread.join(10)
    assert not thread.is_alive() and connections.SIGN_IN["state"] == "idle"


def test_a_newer_sign_in_ends_the_older_wait(home, monkeypatch):
    """A Cancel then a new sign-in within a second left the old listener running (review of the fixes)."""
    _signed_in_client()
    monkeypatch.setattr(connections, "finish_google_sign_in", lambda pending, answer: ["gmail.readonly"])
    _, old = connections.begin_sign_in(["gmail.readonly"], wait_s=30)
    _, new = connections.begin_sign_in(["gmail.readonly"], wait_s=30)
    old.join(5)
    assert not old.is_alive() and new.is_alive() and connections.SIGN_IN["state"] == "waiting"
    connections.cancel_sign_in()
    new.join(5)
    assert not new.is_alive()


def test_removing_the_google_client_ends_a_waiting_sign_in(home, monkeypatch):
    """PB3: Disconnect during "Waiting…" deleted the client the sign-in then needed."""
    _signed_in_client()
    monkeypatch.setattr(connections, "finish_google_sign_in", lambda pending, answer: ["gmail.readonly"])
    connections.add_connection("gmail")
    _, thread = connections.begin_sign_in(["gmail.readonly"], wait_s=30)
    assert connections.remove_connection("gmail")
    thread.join(5)
    assert not thread.is_alive() and connections.SIGN_IN["state"] == "idle"


def test_a_bad_hand_typed_address_is_a_sentence_and_can_be_removed(home, capsys):
    """`https://[bad` crashed `connect`; an `http://` entry stopped every connection being read,
    so `connect --remove` could not take it away (review of the fixes)."""
    from teamrunner.cli import main
    connections.add_connection("notes", "https://notes.example/mcp")
    path = home / "settings.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("https://notes.example/mcp", "https://[bad"), encoding="utf-8")
    with pytest.raises(connections.ConnectionProblem):
        connections.read_connections()
    path.write_text(text.replace("https://notes.example/mcp", "http://notes.example/mcp"), encoding="utf-8")
    assert main(["connect", "notes", "--remove"]) == 0
    assert connections.read_connections() == {}
