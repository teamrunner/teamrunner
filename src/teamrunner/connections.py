# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Connections (D171): the MCP servers a person has connected on this computer.

A team's toolkeeper names one tool of one connection, `gmail.create_draft`
(D107, D172); this computer says what `gmail` is. The list lives under
`connections:` in `~/.teamrunner/settings.yaml` (D182) — names and addresses
only, no secrets — and is read from there alone, never from a package, so it is never in a
team's git (D171 (3)). Sign-ins are kept apart from it, in
`~/.teamrunner/sign-ins/`, readable only by their owner.

Google's servers sign in with the person's own Google client (D178): its
id and secret, and the refresh token Google gives back, are kept in
`sign-ins/google.json`. One Google sign-in serves every Google connection,
with the scopes they need together.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

SIGN_INS = "sign-ins"

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_SETUP = ("https://console.cloud.google.com/auth/overview/personal"
                "?apis=ws,wsmcp,tasksmcp&clientType=desktop&isAgent=true")
SCOPE = "https://www.googleapis.com/auth/"

# The connections TeamRunner knows how to make (D175): the panel offers these by name.
KNOWN: dict[str, dict] = {
    # D181: the full address; `/mcp/v1self` withholds mail that needs the person's approval
    "gmail": {"title": "Gmail", "url": "https://gmailmcp.googleapis.com/mcp/v1", "sign_in": "google",
              "scopes": ["gmail.readonly", "gmail.compose"],
              "about": "Google's Gmail server; Google asks you before it lets a team read mail"},
    "gcal": {"title": "Google Calendar", "url": "https://calendarmcp.googleapis.com/mcp/v1", "sign_in": "google",
             "scopes": ["calendar.events.readonly"],
             "about": "Google's Calendar server; TeamRunner asks only to read events"},
}
SIGN_IN_KINDS = ("google", "none")

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
# A connection's tool, as a toolkeeper names it: `gmail.create_draft`
TOOL = re.compile(r"([a-z][a-z0-9_]{0,39})\.([A-Za-z0-9_-]{1,100})")


class ConnectionProblem(ValueError):
    """A connection that cannot be used. The message is for the person, whole."""


@dataclass
class Connection:
    name: str
    url: str
    sign_in: str = "none"  # google | none
    key: str | None = None  # a key's name in ~/.teamrunner/.env, sent as a bearer token
    title: str = ""
    scopes: list[str] = field(default_factory=list)


def split_tool(tool: str) -> tuple[str, str] | None:
    """`gmail.create_draft` -> ("gmail", "create_draft"); None for a built-in tool's name."""
    found = TOOL.fullmatch(tool or "")
    return (found[1], found[2]) if found else None


def home() -> Path:
    place = os.environ.get("TEAMRUNNER_HOME")
    return Path(place) if place else Path.home() / ".teamrunner"


def connections_file() -> Path:
    from .settings import settings_file
    return settings_file()


def old_connections_file() -> Path:
    """The file before D182, still read while settings.yaml has no `connections:` (until 0.2 decides)."""
    return home() / "connections.yaml"


def read_connections(removing: bool = False) -> dict[str, Connection]:
    """This computer's connections: settings.yaml's `connections:`, or the older connections.yaml
    while that part is missing; none when neither is there. `removing`: an entry whose address
    is refused is still listed, so `connect --remove` can take it away (review of the fixes)."""
    from .settings import SettingsProblem, has_part, part, shown
    old = old_connections_file()
    if not has_part("connections") and old.is_file():
        path = shown(old)
        try:
            from ruamel.yaml import YAML
            data = YAML(typ="safe").load(old.read_text(encoding="utf-8")) or {}
        except Exception as e:
            raise ConnectionProblem(f"{path} could not be read as YAML: {e}") from e
    else:
        path = f"{shown()} (under `connections:`)"
        try:
            data = part("connections") or {}
        except SettingsProblem as e:
            raise ConnectionProblem(str(e)) from e
    if not isinstance(data, dict):
        raise ConnectionProblem(f"{path} should list connections by name")
    found = {}
    for name, entry in data.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise ConnectionProblem(f"`{name}` in {path} needs a `url:`")
        if not removing and not _secure(entry["url"]):  # a key or token would go out unencrypted (review TS4)
            raise ConnectionProblem(f"`{name}` in {path}: the address must start with https:// "
                                    "(http:// only for this computer, 127.0.0.1 or localhost)")
        known = KNOWN.get(name, {})
        found[str(name)] = Connection(
            str(name), entry["url"], str(entry.get("sign_in", "none")), entry.get("key"),
            str(entry.get("title") or known.get("title") or name),
            list(entry.get("scopes") or known.get("scopes") or []))
    return found


def _secure(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        parsed.hostname  # noqa: B018 — `https://[bad` raises here (review of the fixes)
    except ValueError:
        return False
    return parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"))


def _google_host(url: str) -> bool:
    """Only Google's own servers are sent the Google sign-in's token (review 2026-12-04, TS4)."""
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.scheme == "https" and (parsed.hostname or "").endswith(".googleapis.com")
    except ValueError:  # `https://[bad`: not Google's, and a sentence, not a crash (review of the fixes)
        return False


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


def save_connections(found: dict[str, Connection]) -> None:
    """Rewrite `connections:` in settings.yaml, leaving its other parts and comments as they are."""
    from ruamel.yaml.comments import CommentedMap
    from .settings import SettingsProblem, write_part

    def change(kept):
        # Changed in place, so the person's comments and their own keys on an entry stay
        # (D182 (3); review 2026-12-04, TB31). `{}` when none is left: removing the part made the
        # older connections.yaml come back (TB17).
        data = kept if isinstance(kept, dict) else CommentedMap()
        for name in [n for n in data if n not in found]:
            del data[name]
        for c in found.values():
            entry = data.get(c.name)
            if not isinstance(entry, dict):
                entry = data[c.name] = CommentedMap()
            entry["url"], entry["sign_in"] = c.url, c.sign_in
            if c.key:
                entry["key"] = c.key
            else:
                entry.pop("key", None)
            if c.name not in KNOWN:
                entry["title"] = c.title
                if c.scopes:
                    entry["scopes"] = c.scopes
        if not data and not old_connections_file().is_file():
            return None  # nothing left, and no older file to come back: the part goes
        return data
    try:
        write_part("connections", change)
    except SettingsProblem as e:
        raise ConnectionProblem(str(e)) from e


def add_connection(name: str, url: str | None = None, sign_in: str | None = None,
                   key: str | None = None, title: str | None = None) -> Connection:
    """Add or replace one connection. A name TeamRunner knows needs nothing else."""
    if not NAME.fullmatch(name or ""):
        raise ConnectionProblem("a connection's name is lower-case letters, digits and underscores, "
                               "starting with a letter, such as `gmail`")
    known = KNOWN.get(name, {})
    if known and url and url != known.get("url"):
        raise ConnectionProblem(f"`{name}` is the name of {known.get('title', name)}, Google's own server; "
                                f"give another server a name of its own, such as `my_{name}`")
    url = url or known.get("url")
    if not url or not url.startswith("https://"):
        raise ConnectionProblem("a connection needs the server's https:// address")
    sign_in = sign_in or known.get("sign_in", "none")
    if sign_in not in SIGN_IN_KINDS:
        raise ConnectionProblem("`sign_in` is `google` or `none`")
    found = read_connections()
    found[name] = Connection(name, url, sign_in, key, title or known.get("title") or name,
                             list(known.get("scopes", [])))
    save_connections(found)
    return found[name]


def remove_connection(name: str) -> bool:
    """Take one away. When it was the last connection that uses the Google sign-in, the kept
    client and sign-in are deleted too (review 2026-12-04, TS12); returns whether they were."""
    found = read_connections(removing=True)
    gone = found.pop(name, None)
    save_connections(found)
    if gone and gone.sign_in == "google" and not any(c.sign_in == "google" for c in found.values()) \
            and google_file().exists():
        cancel_sign_in()  # a sign-in still waiting would find its client gone (review of the fixes, PB3)
        google_file().unlink()
        _ACCESS.pop("google", None)
        return True
    return False


# --- Google sign-in (D178) --------------------------------------------------------------

def google_file() -> Path:
    return home() / SIGN_INS / "google.json"


def google_sign_in() -> dict:
    path = google_file()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def save_google_client(client_id: str, client_secret: str) -> None:
    """The person's own Google client (D178). A new client forgets the old sign-in."""
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id.endswith(".apps.googleusercontent.com"):
        raise ConnectionProblem("a Google client ID ends in .apps.googleusercontent.com")
    if not client_secret or any(c.isspace() for c in client_secret):
        raise ConnectionProblem("enter the client secret Google showed, with no spaces")
    _write_private(google_file(), json.dumps({"client_id": client_id, "client_secret": client_secret}, indent=1))


def google_scopes(found: dict[str, Connection] | None = None) -> list[str]:
    """What every Google connection needs, asked for together in one sign-in."""
    found = read_connections() if found is None else found
    scopes = sorted({s for c in found.values() if c.sign_in == "google" for s in c.scopes})
    return [s if s.startswith("https://") else SCOPE + s for s in scopes]


@dataclass
class PendingSignIn:
    url: str  # where the person's browser goes
    redirect: str
    verifier: str
    state: str


def start_google_sign_in(port: int, scopes: list[str]) -> PendingSignIn:
    """Google's installed-app flow: PKCE and this computer's loopback address."""
    client = google_sign_in()
    if not client.get("client_id"):
        raise ConnectionProblem("first add your own Google client: its ID and secret")
    if not scopes:
        raise ConnectionProblem("no Google connection is set up, so there is nothing to sign in to")
    redirect = f"http://127.0.0.1:{port}"
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = GOOGLE_AUTH + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(scopes), "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "access_type": "offline", "prompt": "consent"})
    return PendingSignIn(url, redirect, verifier, state)


class GoogleRefused(ConnectionProblem):
    """Google answered, and said no; `code` is its error word (`invalid_grant`, …)."""
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def _post(url: str, fields: dict) -> dict:
    """Google's answer as data. Every way it can fail is a sentence, not a crash: offline, no
    name lookup, a proxy, certificates, a timeout, an answer that is not JSON (review TB4)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, data=urllib.parse.urlencode(fields).encode()), timeout=30) as r:
            answer = json.load(r)
    except urllib.error.HTTPError as e:
        code = ""
        try:
            body = json.loads(e.read().decode())
            code, said = body.get("error", ""), body.get("error_description") or e.reason
        except (ValueError, AttributeError):
            said = e.reason
        raise GoogleRefused(f"Google said: {said}", code) from None
    except (OSError, ValueError) as e:  # URLError and timeouts are OSErrors
        reason = getattr(e, "reason", None) or e
        raise ConnectionProblem(f"Google could not be reached: {reason}") from None
    if not isinstance(answer, dict):
        raise ConnectionProblem("Google's answer could not be read")
    return answer


def finish_google_sign_in(pending: PendingSignIn, answer: dict) -> list[str]:
    """Trade the code Google sent back for a refresh token, and keep it. Returns the scopes granted."""
    if answer.get("state") != pending.state:
        raise ConnectionProblem("the sign-in answer did not match this sign-in; start again")
    if answer.get("error"):
        raise ConnectionProblem(f"Google did not sign you in: {answer['error']}")
    client = google_sign_in()
    token = _post(GOOGLE_TOKEN, {
        "code": answer.get("code", ""), "client_id": client["client_id"],
        "client_secret": client["client_secret"], "redirect_uri": pending.redirect,
        "grant_type": "authorization_code", "code_verifier": pending.verifier})
    if not token.get("refresh_token"):
        raise ConnectionProblem("Google gave no lasting sign-in; remove TeamRunner's access in your "
                               "Google account's security settings and sign in again")
    granted = token.get("scope", "").split()
    _write_private(google_file(), json.dumps({
        **client, "refresh_token": token["refresh_token"], "scopes": granted,
        "signed_in_at": int(time.time())}, indent=1))
    _ACCESS.pop("google", None)
    return granted


# The sign-in in progress, for a page that started one and asks how it is going.
SIGN_IN: dict = {"state": "idle"}  # idle | waiting | signed_in | failed, with `error` or `granted`


_SIGN_INS = {"newest": 0, "cancelled": 0}  # the newest sign-in, and the newest one cancelled


def begin_sign_in(scopes: list[str] | None = None, wait_s: float = 300):
    """Start Google's sign-in: listen on a loopback port for Google's answer in the
    background, and return the address the person's browser opens, and the thread.

    The listener answers only the request that carries this sign-in's `state`, after the
    sign-in is finished, so the tab says what really happened; a stray request to the port is
    turned away and the wait goes on. Only the newest sign-in writes the shared state, and
    `cancel_sign_in` ends a wait (review 2026-12-04, TB6, TB14)."""
    import http.server
    import socket
    import threading
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    pending = start_google_sign_in(port, google_scopes() if scopes is None else scopes)
    _SIGN_INS["newest"] += 1
    number = _SIGN_INS["newest"]
    result: dict = {}

    def settle(**state):
        if _SIGN_INS["newest"] == number:
            SIGN_IN.clear()
            SIGN_IN.update(state, number=number)

    class Back(http.server.BaseHTTPRequestHandler):
        timeout = 5  # a connection that sends nothing is dropped, not waited on for good (PB2)

        def do_GET(self):
            query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            if query.get("state") != pending.state:
                said, code = "TeamRunner: this is not the sign-in it is waiting for.", 404
            else:
                try:
                    result["granted"] = finish_google_sign_in(pending, query)
                    said, code = "TeamRunner: signed in. You can close this tab.", 200
                except Exception as e:  # noqa: BLE001 — told in the tab and in TeamRunner, never a crash
                    result["error"] = str(e) if isinstance(e, ConnectionProblem) else f"the sign-in failed: {e}"
                    said, code = f"TeamRunner: not signed in. {result['error']}", 200
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(said.encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", port), Back)
    server.timeout = 1
    settle(state="waiting", url=pending.url)

    def ended() -> bool:  # cancelled, or a newer sign-in started: each ends its own wait (review of the fixes)
        return _SIGN_INS["cancelled"] >= number or _SIGN_INS["newest"] != number

    def wait():
        try:
            until = time.monotonic() + wait_s
            while not result and time.monotonic() < until and not ended():
                server.handle_request()
        except Exception as e:  # noqa: BLE001
            result.setdefault("error", f"the sign-in stopped: {e}")
        finally:
            server.server_close()
        if "granted" in result:
            settle(state="signed_in", granted=result["granted"])
        elif result.get("error"):
            settle(state="failed", error=result["error"])
        elif ended():
            settle(state="idle")
        else:
            settle(state="failed", error="no answer came back from Google's sign-in in time")

    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    return pending.url, thread


def cancel_sign_in() -> None:
    """Stop waiting for the newest sign-in; its listener closes within a second."""
    _SIGN_INS["cancelled"] = _SIGN_INS["newest"]
    if SIGN_IN.get("state") == "waiting":
        SIGN_IN.clear()
        SIGN_IN["state"] = "idle"


def sign_in_by_browser(scopes: list[str] | None = None, open_browser=None, wait_s: float = 300,
                       show=None) -> list[str]:
    """The whole Google sign-in from a command line: open the browser, wait for the answer.
    `show` is given the sign-in address first, so it can be copied when no browser opens (TB7)."""
    import webbrowser
    url, thread = begin_sign_in(scopes, wait_s)
    if show:
        show(url)
    opened = (open_browser or webbrowser.open)(url)
    if show and opened is False:
        show(None)
    thread.join(wait_s + 5)
    if SIGN_IN.get("state") != "signed_in":
        raise ConnectionProblem(SIGN_IN.get("error") or "no answer came back from Google's sign-in")
    return SIGN_IN["granted"]


def status() -> dict:
    """What the Connections panel shows: every connection TeamRunner knows or this computer
    has, whether it is connected and signed in, and the Google sign-in's state. No secrets."""
    try:
        found, problem = read_connections(), None
    except ConnectionProblem as e:
        found, problem = {}, str(e)
    google = google_sign_in()
    rows = []
    for name in [*KNOWN, *[n for n in found if n not in KNOWN]]:
        c = found.get(name)
        known = KNOWN.get(name, {})
        rows.append({"name": name, "title": c.title if c else known.get("title", name),
                     "about": known.get("about", c.url if c else ""), "url": c.url if c else known.get("url"),
                     "connected": c is not None, "sign_in": c.sign_in if c else known.get("sign_in", "none"),
                     "signed_in": bool(c) and signed_in(c), "known": name in KNOWN})
    return {"connections": rows, "problem": problem, "file": str(connections_file()),
            "google": {"client": bool(google.get("client_id")), "signed_in": bool(google.get("refresh_token")),
                       "scopes": [s.rsplit("/", 1)[-1] for s in google.get("scopes", [])],
                       "setup": GOOGLE_SETUP},
            "sign_in": dict(SIGN_IN), "trial": {k: v for k, v in TRIAL.items() if k != "answer"},
            "tries": sorted(TRIALS)}


_ACCESS: dict[str, tuple[str, float]] = {}  # "google" -> (access token, when it expires)


def google_access_token() -> str:
    """A fresh access token from the kept refresh token; an hour's, reused until near its end."""
    held = _ACCESS.get("google")
    if held and held[1] > time.time() + 60:
        return held[0]
    kept = google_sign_in()
    if not kept.get("refresh_token"):
        raise ConnectionProblem("you are not signed in to Google on this computer; "
                               "connect Gmail or Calendar in the Connections panel first")
    try:
        token = _post(GOOGLE_TOKEN, {"client_id": kept["client_id"], "client_secret": kept["client_secret"],
                                     "refresh_token": kept["refresh_token"], "grant_type": "refresh_token"})
    except GoogleRefused as e:
        if e.code != "invalid_grant":
            raise
        # The sign-in expired or was revoked: forget it, keep the client, so `connect` and the
        # panel offer a fresh sign-in instead of "already signed in" (review 2026-12-04, TB5).
        _write_private(google_file(), json.dumps({k: v for k, v in kept.items()
                                                   if k not in ("refresh_token", "scopes")}, indent=1))
        raise ConnectionProblem("Google no longer accepts this computer's sign-in (it expired or was "
                                "revoked); sign in again: `teamrunner connect gmail`, or Connections "
                                "in the page") from None
    if not token.get("access_token"):
        raise ConnectionProblem("Google's answer held no access token; sign in again")
    _ACCESS["google"] = (token["access_token"], time.time() + int(token.get("expires_in", 3600)))
    return token["access_token"]


def signed_in(connection: Connection) -> bool:
    """Signed in, with every scope this connection needs (Calendar added after Gmail asks again)."""
    if connection.sign_in != "google":
        return True
    kept = google_sign_in()
    granted = set(kept.get("scopes") or [])
    needed = {s if s.startswith("https://") else SCOPE + s for s in connection.scopes}
    return bool(kept.get("refresh_token")) and needed <= granted


def headers_for(connection: Connection, keys: dict | None = None) -> dict:
    if connection.sign_in == "google":
        if not _google_host(connection.url):
            raise ConnectionProblem(f"{connection.name} is at {connection.url}, which is not Google's, so "
                                    "TeamRunner does not send it your Google sign-in")
        return {"Authorization": f"Bearer {google_access_token()}"}
    if connection.key:
        from .keys import find_keys
        value = (keys or {}).get(connection.key) or find_keys([connection.key], None, None).values.get(connection.key)
        if not value:
            # A hand-typed `key:` may be the key itself: named only when it looks like a name (PS3)
            from .settings import shown
            named = (connection.key if re.fullmatch(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+", str(connection.key))
                     else f"named under `key:` in {shown()}")
            raise ConnectionProblem(f"{connection.name} needs the key {named}, "
                                   "which is not in ~/.teamrunner/.env")
        return {"Authorization": f"Bearer {value}"}
    return {}


def run_secrets(tools) -> list[str]:
    """The keys and the Google token a run's connection tools may send: hidden in its records
    like the model keys (review 2026-12-04, TS8; SECURITY.md)."""
    try:
        found = read_connections()
    except ConnectionProblem:
        return []
    values = []
    for tool in tools:
        c = found.get(str(tool).split(".", 1)[0])
        if c is None:
            continue
        if c.key:
            from .keys import find_keys
            value = find_keys([c.key], None, None).values.get(c.key)
            if value:
                values.append(value)
        if c.sign_in == "google" and _ACCESS.get("google"):
            values.append(_ACCESS["google"][0])
    return values


# --- talking to a connection's server ---------------------------------------------------

# Google's names for its approval choices (D181), in plain words when the server gives none
CHOICE_WORDS = {
    "ALLOW_ONCE": "Allow this once",
    "DENY_ONCE": "Deny",
    "ALLOW_TOOL_ALWAYS": "Always allow this tool",
    "ALLOW_RESOURCE_ALWAYS": "Always allow for this item",
    "ALLOW_AUDIENCE_ALWAYS": "Always allow for these recipients",
    "ALLOW_OWNER_ALWAYS": "Always allow for this owner",
}
NEEDS_APPROVER = -32021  # MissingRequiredClientCapability: the server wanted to ask someone
MOST_ROUNDS = 5


@dataclass
class Approval:
    """A server asking the person to approve one call (D181). TeamRunner never answers it:
    `choices` are the server's own, in its order, and the person picks one or none."""
    connection: str
    tool: str
    arguments: dict
    message: str
    choices: list[str]


# Shown an Approval, returns the choice the person picked, or None when they would not choose
Approve = Callable[[Approval], Awaitable["str | None"]]


def approver(show) -> Approve:
    """An Approve made from what a run was given: an async function (the browser page's
    dialog, which waits without holding up the run's other work) is used as it is; a plain
    one (the terminal's prompt) is called directly. Either way, one question at a time.

    While the terminal's prompt waits, Ctrl-C is Python's own again: `asyncio.run` turns the
    first Ctrl-C into a request to cancel, which cannot arrive while the prompt holds the
    loop, so the first press did nothing (review 2026-12-04, TB26)."""
    import asyncio
    import signal
    import threading
    one_at_a_time = asyncio.Lock()

    async def approve(approval: Approval):
        async with one_at_a_time:
            if asyncio.iscoroutinefunction(show):
                return await show(approval)
            if threading.current_thread() is not threading.main_thread():
                return show(approval)
            before = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, signal.default_int_handler)
            try:
                return show(approval)
            finally:
                signal.signal(signal.SIGINT, before)
    return approve


def _choices(schema: dict) -> tuple[str, list[tuple[object, str]]] | None:
    """The one question a form asks, and its choices as (value, words); None for any
    other form, which TeamRunner does not fill in."""
    props = (schema or {}).get("properties") or {}
    if len(props) != 1:
        return None
    key, prop = next(iter(props.items()))
    if prop.get("oneOf"):
        found = [(o.get("const"), o.get("title")) for o in prop["oneOf"] if "const" in o]
    elif prop.get("enum"):
        names = prop.get("enumNames") or [None] * len(prop["enum"])
        found = list(zip(prop["enum"], names))
    elif prop.get("type") == "boolean":
        found = [(True, "Yes"), (False, "No")]
    else:
        return None
    words = [(v, t or CHOICE_WORDS.get(str(v)) or str(v)) for v, t in found]
    return (key, words) if words else None


def _answerer(connection: Connection, tool: str, arguments: dict, approve: Approve, clock: dict):
    """The callback the MCP client uses for an elicitation: one form, shown to the person."""
    from mcp_types import ElicitRequestFormParams, ElicitResult

    async def answer(_context, params):
        if not isinstance(params, ElicitRequestFormParams):  # a link to open: not something a run does
            return ElicitResult(action="decline")
        found = _choices(params.requested_schema.model_dump(by_alias=True, exclude_none=True)
                         if hasattr(params.requested_schema, "model_dump") else params.requested_schema)
        if found is None:
            return ElicitResult(action="decline")
        key, words = found
        asked = Approval(connection.title or connection.name, tool, arguments, params.message,
                         [w for _, w in words])
        clock["since"] = time.monotonic()
        try:
            picked = await approve(asked)
        finally:
            clock["chose"] += time.monotonic() - clock["since"]
            clock["since"] = None
        for value, w in words:
            if w == picked:
                return ElicitResult(action="accept", content={key: value})
        return ElicitResult(action="decline")
    return answer


async def _call_with_approvals(session, tool: str, arguments: dict, answer, approving: bool):
    """tools/call; while the server answers `input_required`, its forms go to the person and
    the call is made again with their answers and the server's `requestState`."""
    from mcp_types import CLIENT_CAPABILITIES_META_KEY, ElicitRequest, ElicitResult, InputRequiredResult
    meta = {CLIENT_CAPABILITIES_META_KEY: {"elicitation": {"form": {}}}} if approving else None
    result = await session.call_tool(tool, arguments, meta=meta, allow_input_required=True)
    rounds = 0
    while isinstance(result, InputRequiredResult):
        rounds += 1
        if rounds > MOST_ROUNDS:
            raise ConnectionProblem(f"the server kept asking for approval of {tool}; stopped after {MOST_ROUNDS} rounds")
        responses = {}
        for key, request in (result.input_requests or {}).items():
            if isinstance(request, ElicitRequest) and approving:
                responses[key] = await answer(None, request.params)
            else:
                responses[key] = ElicitResult(action="decline")
        result = await session.call_tool(tool, arguments, meta=meta, allow_input_required=True,
                                         input_responses=responses or None, request_state=result.request_state)
    return result


# Google's servers ask their approval questions in the standard form only on MCP's 2026-07-28
# protocol; on the older handshake they come back as text inside an ordinary result (found
# 2026-11-30). Other servers keep the older handshake, which every server answers.
MODERN = "2026-07-28"


def _modern(connection: Connection) -> bool:
    return connection.sign_in == "google"


async def _session(connection: Connection, headers: dict, work, elicitation=None):
    """Connects and runs `work` with the client: for Google, MCP's `Client` on the 2026-07-28
    protocol, which answers `input_required` through `elicitation` and calls again by itself;
    for other servers a `ClientSession` on the older handshake."""
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    async with create_mcp_http_client(headers=headers) as http:
        if _modern(connection):
            from mcp import Client
            async with Client(streamable_http_client(connection.url, http_client=http), mode=MODERN,
                              elicitation_callback=elicitation, input_required_max_rounds=MOST_ROUNDS) as client:
                return await work(client)
        from mcp.client.session import ClientSession
        async with streamable_http_client(connection.url, http_client=http) as (read, write):
            async with ClientSession(read, write, elicitation_callback=elicitation) as session:
                await session.initialize()
                return await work(session)


def asked_lines(arguments: dict, each: int = 200) -> list[str]:
    """A call's arguments for an approval question: one per line, each long value cut on its own
    and marked, so every name and every short value shows, whatever order the model chose
    (review 2026-12-04, TS7: a long `body` hid `to` and `bcc`)."""
    lines = []
    for name, value in (arguments or {}).items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        text = _printable(" ".join(str(text).split()))
        if len(text) > each:
            text = f"{text[:each]}… ({len(text) - each} more characters)"
        lines.append(f"{_printable(' '.join(str(name).split()))}: {text}")
    return lines


def _printable(text: str) -> str:
    """Every character that does not print (an escape code, a direction override) written as
    `\\u001b`: the model chooses these strings, and a terminal would obey them, so one could
    erase the real `to:` line and print a false one (review of the fixes, 2026-12-04, PS2)."""
    import unicodedata
    return "".join(c if c == " " or unicodedata.category(c)[0] not in "CZ" else f"\\u{ord(c):04x}"
                   for c in text)


def _innermost(error: BaseException) -> BaseException:
    # An exception group's first error, by shape: `BaseExceptionGroup` is a builtin only from
    # Python 3.11, and on 3.10 the backport's groups have the same `exceptions` tuple (review TB2).
    while isinstance(getattr(error, "exceptions", None), tuple) and error.exceptions:
        error = error.exceptions[0]
    return error


def _plain(error: BaseException) -> str:
    error = _innermost(error)
    return f"{type(error).__name__}: {error}"


async def list_tools(connection: Connection, keys: dict | None = None, signed: bool = True) -> dict[str, dict]:
    """The server's tools: name -> {"description", "inputSchema"}. `signed=False` asks
    without signing in, which some servers (Google's among them) answer."""
    headers = headers_for(connection, keys) if signed else {}

    async def work(session):
        found, cursor = {}, None
        from mcp_types import PaginatedRequestParams
        while True:
            page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor) if cursor else None)
            for t in page.tools:
                found[t.name] = {"description": t.description or "", "inputSchema": t.input_schema or {}}
            cursor = page.next_cursor
            if not cursor:
                return found
    listing = Connection(connection.name, connection.url, "none")  # listing works on either handshake
    try:
        return await _session(listing, headers, work)
    except ConnectionProblem:
        raise
    except BaseException as e:  # noqa: BLE001 — reported to the person, never a crash
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        raise ConnectionProblem(f"{connection.name} ({connection.url}) did not answer: {_plain(e)}") from None


async def call_tool(connection: Connection, tool: str, arguments: dict, keys: dict | None = None,
                    approve: Approve | None = None, timeout: float | None = None,
                    approvals: list | None = None) -> str:
    """One call; what came back, as text the asker reads. A server's own error is a refusal.

    When the server asks the person to approve the call (D181), `approve` shows them its
    question and returns their choice; without it nobody can answer and the call is refused.
    `timeout` is the server's time: the time the person takes to choose is not counted.
    What the person chose is added to `approvals`, for the run log."""
    import asyncio
    from mcp.shared.exceptions import MCPError
    headers = headers_for(connection, keys)
    clock = {"start": time.monotonic(), "since": None, "chose": 0.0}  # the person's time is not the server's
    asked = approvals if approvals is not None else []

    async def recorded(approval: Approval):
        picked = await approve(approval)
        asked.append({"message": approval.message, "choices": approval.choices, "chosen": picked})
        return picked
    answer = _answerer(connection, tool, arguments, recorded, clock) if approve else None

    async def work(session):
        if _modern(connection):  # the client answers `input_required` itself, through `answer`
            return await session.call_tool(tool, arguments)
        return await _call_with_approvals(session, tool, arguments, answer, approve is not None)

    async def timed():
        task = asyncio.ensure_future(_session(connection, headers, work, answer))
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.1)
                if done:
                    return task.result()
                now = time.monotonic()
                choosing = now - clock["since"] if clock["since"] is not None else 0.0
                if timeout is not None and now - clock["start"] - clock["chose"] - choosing > timeout:
                    raise TimeoutError()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    try:
        result = await timed()
    except ConnectionProblem:
        raise
    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError, KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:  # noqa: BLE001
        inner = _innermost(e)
        if isinstance(inner, ConnectionProblem):
            raise inner from None
        if isinstance(inner, MCPError) and inner.code == NEEDS_APPROVER:
            raise ConnectionProblem(f"{connection.title or connection.name} asks the person to approve {tool}, "
                                    "and nobody is here to approve it. Run the team from the terminal "
                                    "or the browser page") from None
        raise ConnectionProblem(f"{connection.name} did not answer: {_plain(e)}") from None
    texts = [getattr(c, "text", None) for c in result.content]
    text = "\n".join(t for t in texts if t)
    if not text and result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    if result.is_error:
        raise ConnectionProblem(f"{connection.name} refused: {text[:500] or 'no reason given'}")
    return text or "(the tool returned nothing)"


# --- trying a connection (D181) ----------------------------------------------------------

# What `connect` tries at its end: the reads the examples make, each once. Google asks the person
# to approve where it would in a run, so their answer, "once" or "always", is about a real read.
# What comes back is counted and thrown away: no subject, sender or text is shown or kept.
TRIALS: dict[str, list[tuple[str, dict, str]]] = {
    "gmail": [("search_threads", {"query": "in:inbox", "pageSize": 1}, "search your inbox for one email"),
              ("get_thread", {"threadId": "{thread}"}, "read that email")],
    "gcal": [("list_events", {"pageSize": 1}, "look for one event on your calendar")],
}
TRIAL: dict = {"state": "idle"}  # the panel's trial: idle | running | asking | done, with `steps`, `approval`


def _found_ids(text: str, key: str) -> list[str]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    items = data.get(key) if isinstance(data, dict) else None
    return [str(i.get("id") or i.get("threadId")) for i in items or [] if isinstance(i, dict)
            and (i.get("id") or i.get("threadId"))]


def _withheld(text: str) -> bool:
    return "omittedContent" in text or "DATA_PROTECTION_POLICY" in text


async def try_connection(connection: Connection, approve: Approve | None) -> list[dict]:
    """The connection's trial reads, one after another: each step says what was tried and how it
    went, in counts only. A refusal (the person chose nothing, or Deny) ends the trial."""
    steps, found = [], {}
    for tool, arguments, what in TRIALS.get(connection.name, []):
        if any("{thread}" == v for v in arguments.values()):
            if not found.get("thread"):
                steps.append({"tool": tool, "what": what, "ok": False,
                              "said": "skipped: the search found no email to read"})
                break
            arguments = {k: found["thread"] if v == "{thread}" else v for k, v in arguments.items()}
        approvals: list = []
        try:
            text = await call_tool(connection, tool, arguments, approve=approve, timeout=60, approvals=approvals)
        except (ConnectionProblem, TimeoutError, asyncio.TimeoutError) as e:
            steps.append({"tool": tool, "what": what, "ok": False, "approvals": approvals,
                          "said": str(e) or "the server took longer than 60 seconds"})
            break
        if tool == "search_threads":
            ids = _found_ids(text, "threads")
            found["thread"] = ids[0] if ids else None
            said = "found one" if ids else "found nothing to read"
        elif tool == "list_events":
            said = "found one" if _found_ids(text, "events") else "worked; no events found"
        else:
            said = "worked"
        if _withheld(text):
            said = "Google withheld what it found"
        steps.append({"tool": tool, "what": what, "ok": not _withheld(text), "approvals": approvals, "said": said})
    return steps


def begin_trial(name: str) -> None:
    """The panel's trial, run in the background: Google's questions wait in TRIAL["approval"]
    for the person's click (`answer_trial`); closing nothing chooses for them."""
    import asyncio
    import secrets as _secrets
    import threading
    connection = read_connections().get(name)
    if connection is None or name not in TRIALS:
        raise ConnectionProblem(f"there is nothing to try for {name}")
    if TRIAL.get("state") in ("running", "asking"):
        raise ConnectionProblem("a trial is already running")
    TRIAL.clear()
    TRIAL.update({"state": "running", "name": name, "steps": []})

    async def ask(approval: Approval):
        asked = {"id": _secrets.token_urlsafe(8), "connection": approval.connection, "tool": approval.tool,
                 "message": approval.message, "choices": list(approval.choices),
                 "arguments": json.dumps(approval.arguments, ensure_ascii=False)[:600]}
        TRIAL.update({"state": "asking", "approval": asked, "answer": None})
        until = time.monotonic() + 600  # ten minutes unanswered chooses nothing
        try:
            while time.monotonic() < until:
                answer = TRIAL.get("answer")
                if answer is not None and answer.get("id") == asked["id"]:
                    choice = answer.get("choice")
                    return choice if choice in asked["choices"] else None
                await asyncio.sleep(0.2)
            return None
        finally:
            TRIAL.update({"state": "running", "approval": None, "answer": None})

    def work():
        try:
            TRIAL["steps"] = asyncio.run(try_connection(connection, approver(ask)))
        except Exception as e:  # noqa: BLE001 — told in the panel
            TRIAL["steps"] = [{"tool": "", "what": "try the connection", "ok": False, "said": _plain(e)}]
        TRIAL["state"] = "done"
    threading.Thread(target=work, daemon=True).start()


def answer_trial(approval_id: str, choice) -> None:
    asked = TRIAL.get("approval")
    if not asked or asked["id"] != approval_id:
        raise ConnectionProblem("that question is no longer waiting for an answer")
    if choice is not None and choice not in asked["choices"]:
        raise ConnectionProblem("choose one of the choices shown")
    TRIAL["answer"] = {"id": approval_id, "choice": choice}


def only_arguments(schema: dict, allowed: list[str] | None) -> dict:
    """The tool's schema with only the arguments `arguments:` lists (D180)."""
    if allowed is None:
        return schema or {"type": "object", "properties": {}}
    props = {k: v for k, v in (schema.get("properties") or {}).items() if k in allowed}
    out = {**schema, "properties": props, "additionalProperties": False}
    if "required" in schema:
        out["required"] = [r for r in schema["required"] if r in allowed]
    return out
