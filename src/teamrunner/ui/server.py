# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright 2026 Kumar Muthuraman
"""Authenticated, loopback-only HTTP server. No team files are served directly."""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
import os
import sys
from threading import RLock, Thread
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

from . import api, parts, describing, diagrams, experiment_jobs, experiments, jobs, runviews, stream
from .. import crash
from ..settings import diagram_direction
from ..inputs import InputError
from ..new import NewError, examples
from ..workspace import is_workspace

STATIC = Path(__file__).with_name("static")
ASSETS = {"/app.js": "text/javascript; charset=utf-8",
          "/app.css": "text/css; charset=utf-8",
          "/vendor/editor.js": "text/javascript; charset=utf-8",
          "/vendor/editor.css": "text/css; charset=utf-8",
          "/vendor/marked.js": "text/javascript; charset=utf-8",
          "/vendor/dompurify.js": "text/javascript; charset=utf-8",
          "/runs.js": "text/javascript; charset=utf-8"}
ASSETS["/vendor/mermaid.js"] = "text/javascript; charset=utf-8"
ASSETS["/diagrams.js"] = "text/javascript; charset=utf-8"
ASSETS["/run.js"] = "text/javascript; charset=utf-8"
ASSETS["/experiments.js"] = "text/javascript; charset=utf-8"
ASSETS["/picture.js"] = "text/javascript; charset=utf-8"
ASSETS["/favicon.svg"] = "image/svg+xml"


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root: Path):
        self.root = root.expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Choose a folder to open.")
        self.token = secrets.token_urlsafe(32)
        self.files_lock = RLock()
        self.versions_cache = runviews.HistoryVersions()
        super().__init__(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.url = f"{self.origin}/?token={self.token}"
        self.jobs = jobs.Jobs(self.root, self.files_lock)
        self.experiment_jobs = experiment_jobs.ExperimentJobs(self.root, self.files_lock)
        self.describing = describing.Describing(self.root)

    def server_close(self):
        if hasattr(self, "jobs"):
            self.jobs.close()
        if hasattr(self, "experiment_jobs"):
            self.experiment_jobs.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, format, *args):
        pass  # Request URLs contain the access token; never log them.

    def send(self, status: int, data, content_type="application/json; charset=utf-8"):
        body = json.dumps(data, ensure_ascii=False).encode() if isinstance(data, dict) else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def discard_body(self, most: int = 1024 * 1024):
        """Read a refused request's body (up to 1 MB) before the connection closes. On
        Windows, closing with unread data resets the connection, and the client loses the
        403 it was sent; found by the release CI on Windows. A request refused for its size
        is read up to `most`, a piece at a time and kept nowhere: the browser took the
        reset to mean the server had stopped (review 2026-11-21, NU8)."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < length <= most:
            try:
                while length > 0:
                    piece = self.rfile.read(min(length, 65536))
                    if not piece:
                        break
                    length -= len(piece)
            except OSError:
                pass

    def plain(self, error: Exception, otherwise: str) -> str:
        """The sentence a dialog shows for `error`. An error the operating system made
        ("[Errno 17] File exists: '/…'") is in Python's words, so `otherwise` is said in its
        place; and a file is named from the opened folder down, never by its whole path
        (review 2026-11-21, NU12)."""
        if isinstance(error, OSError) and error.errno is not None:
            return otherwise
        text = str(error) or otherwise
        root = str(self.server.root)
        return text.replace(root + os.sep, "").replace(root + "/", "")

    def authorized(self, mutation=False):
        # Host checking also prevents a DNS-rebinding page from reaching this server.
        if self.headers.get("Host") != urlsplit(self.server.origin).netloc:
            self.send(403, {"error": "Open the address printed by teamrunner ui."})
            return False
        request = urlsplit(self.path)
        # The browser is opened at a file:// page that redirects here (opener_page), and
        # browsers mark that first visit cross-site. A top-level visit to the page itself
        # is let through: it still needs the token, and nothing else is.
        opening = (not mutation and request.path == "/"
                   and self.headers.get("Sec-Fetch-Mode") == "navigate"
                   and self.headers.get("Sec-Fetch-Dest") == "document")
        if (self.headers.get("Origin", self.server.origin) != self.server.origin
                or (self.headers.get("Sec-Fetch-Site") == "cross-site" and not opening)):
            self.send(403, {"error": "Open the address printed by teamrunner ui."})
            return False
        query = parse_qs(request.query)
        token = self.headers.get("X-TeamRunner-Token", "" if mutation else query.get("token", [""])[0])
        if not hmac.compare_digest(token.encode(), self.server.token.encode()):
            self.send(403, {"error": "Open the full address printed by teamrunner ui, including its token."})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        request = urlsplit(self.path)
        query = parse_qs(request.query)
        if request.path == "/api/experiment-job":  # polled while experiments run; never waits for files
            try:
                written = query.get("path", [None])[0]
                self.send(200, self.server.experiment_jobs.status(written))
            except api.OutsideRoot as error:
                self.send(403, {"error": str(error)})
            except (ValueError, OSError) as error:
                self.send(400, {"error": str(error)})
            return
        if request.path in ("/api/live-events", "/api/job"):
            try:
                job_id = query.get("id", [None])[0]
                if request.path == "/api/live-events":
                    after = max(0, int(self.headers.get("Last-Event-ID", query.get("after", ["0"])[0])))
                    stream.events(self, job_id, after)
                else:
                    if job_id:
                        self.server.jobs.get(job_id)
                    self.send(200, self.server.jobs.status(job_id))
            except FileNotFoundError as error:
                self.send(404, {"error": str(error)})
            except ValueError:
                self.send(400, {"error": "Choose a run in this server session and a valid event number."})
            return
        # /api/experiment builds generated conditions/ folders, as --plan does.
        # /api/run-estimate takes the lock itself, to read the team, and lets it go before
        # the long part (review 2026-11-21, NU5).
        if request.path not in ("/api/show", "/api/keys", "/api/explain", "/api/diagram", "/api/run-setup",
                                "/api/experiment"):
            self.read_request()
            return
        with self.server.files_lock:
            self.read_request()

    def download(self, path: Path):
        with path.open("rb") as stream:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.end_headers()
            while chunk := stream.read(65536):
                self.wfile.write(chunk)

    def read_request(self):
        request = urlsplit(self.path)
        query = parse_qs(request.query)
        try:
            if request.path == "/":
                from .. import __version__
                page = (STATIC / "index.html").read_text(encoding="utf-8")
                page = page.replace("__TOKEN__", self.server.token).replace("__VERSION__", __version__)
                self.send(200, page.encode(),
                          "text/html; charset=utf-8")
            elif request.path in {"/legal.txt", "/license.txt"}:
                # Bundled in wheels; use the canonical root files in a source checkout.
                filename = {"/legal.txt": "LEGAL.md", "/license.txt": "LICENSE"}[request.path]
                document = (Path(__file__).parents[1] / "LEGAL.md"
                            if request.path == "/legal.txt" else STATIC / "license.txt")
                if not document.is_file():
                    document = Path(__file__).parents[3] / filename
                self.send(200, document.read_bytes(), "text/plain; charset=utf-8")
            elif request.path in ASSETS:
                self.send(200, (STATIC / request.path[1:]).read_bytes(), ASSETS[request.path])
            elif request.path == "/api/info":
                self.send(200, {"name": self.server.root.name, "folder": str(self.server.root),
                                "team": (self.server.root / "team.yaml").is_file(),
                                "examples": examples(), "feedback": feedback(),
                                "workspace": is_workspace(self.server.root),
                                "experiments": (self.server.root / "experiments").is_dir(),
                                "teams": api.team_names(self.server.root),
                                "diagrams": diagram_direction()})
            elif request.path == "/api/team-contents":
                self.send(200, api.team_contents(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/files":
                self.send(200, api.files(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/file":
                read = api.file_revision if query.get("only", [""])[0] == "revision" else api.read_file
                self.send(200, read(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/show":
                self.send(200, api.show_member(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/keys":
                self.send(200, api.key_status(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/connections":
                self.send(200, api.connection_status())
            elif request.path == "/api/explain":
                self.send(200, api.explain_team(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/diagram":
                self.send(200, diagrams.author(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/compare":
                self.send(200, diagrams.compare(self.server.root, query.get("left", [""])[0], query.get("right", [""])[0], self.server.versions_cache))
            elif request.path == "/api/run-path":
                self.send(200, diagrams.path_view(runviews.detail(self.server.root, query.get("path", [""])[0], self.server.versions_cache)))
            elif request.path == "/api/runs":
                self.send(200, runviews.listing(self.server.root, query.get("path", [""])[0],
                          team=query.get("team", [""])[0], status=query.get("status", [""])[0],
                          search=query.get("search", [""])[0],
                          limit=max(1, min(200, whole(query, "limit", 50))),
                          offset=max(0, whole(query, "offset", 0)),
                          wall=query.get("wall", [""])[0] == "1"))
            elif request.path == "/api/run":
                self.send(200, runviews.detail(self.server.root, query.get("path", [""])[0], self.server.versions_cache))
            elif request.path == "/api/run-file":
                self.download(runviews.attachment(self.server.root, query.get("run", [""])[0],
                                                 query.get("file", [""])[0]))
            elif request.path == "/api/experiment-parts":
                self.send(200, parts.parts(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/experiments":
                self.send(200, experiments.listing(self.server.root))
            elif request.path == "/api/experiment":
                self.send(200, experiments.detail(self.server.root, query.get("path", [""])[0]))
            elif request.path == "/api/describe-models":
                self.send(200, self.server.describing.models())
            elif request.path == "/api/describe-status":
                self.send(200, self.server.describing.status())
            elif request.path == "/api/run-setup":
                self.send(200, self.server.jobs.setup(query.get("path", [""])[0]))
            elif request.path == "/api/run-estimate":
                self.send(200, self.server.jobs.estimate(query.get("path", [""])[0]))
            else:
                self.send(404, {"error": "That page could not be found."})
        except api.OutsideRoot as error:
            self.send(403, {"error": str(error)})
        except (FileNotFoundError, NotADirectoryError):
            self.send(404, {"error": "That folder could not be found."})
        except UnicodeError:
            self.send(400, {"error": "This file isn’t plain text. Choose a UTF-8 text file."})
        except ValueError as error:
            self.send(400, {"error": self.plain(error, "That file or folder could not be opened.")})
        except (OSError, RuntimeError):
            self.send(400, {"error": "That file or folder could not be opened."})
        except Exception as error:  # noqa: BLE001 — a crash (D165): say so, with the report button
            self.crashed(error, 500, UNEXPECTED)

    def do_POST(self):
        if not self.authorized(mutation=True):
            self.discard_body()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 12 * 1024 * 1024:
                self.discard_body(64 * 1024 * 1024)
                self.send(413, {"error": "The request is too large or empty. A file sent from this page "
                                         "can be 8 MB at most."})
                return
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Send a JSON request.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Send a JSON object.")
            if isinstance(data.get("value"), str):
                self.typed = (data["value"],)
            route = urlsplit(self.path).path
            root = self.server.root
            if route == "/api/stop":
                self.send(200, self.server.jobs.stop(data["id"]))
                return
            if route == "/api/approve":
                self.send(200, self.server.jobs.answer(data["id"], data))
                return
            if route == "/api/experiment-stop":
                self.send(200, self.server.experiment_jobs.stop(data["path"]))
                return
            with self.server.files_lock:
                if route == "/api/start":
                    result = self.server.jobs.start(data)
                elif route == "/api/experiment-start":
                    result = self.server.experiment_jobs.start(data)
                elif route == "/api/experiment-quote":
                    result = self.server.experiment_jobs.quote(data)
                elif route == "/api/save":
                    result = api.save_file(root, data["path"], data["text"], data["revision"])
                elif route == "/api/validate":
                    result = api.validate_team(root, data.get("path", ""), data.get("offline") is True,
                                               fresh=data.get("remembered") is not True)
                elif route == "/api/member":
                    result = api.create_member(root, data["path"])
                elif route == "/api/chair":
                    result = api.create_chair(root, data.get("path", ""))
                elif route == "/api/rename":
                    result = api.rename_file(root, data["path"], data["destination"], data["revision"])
                elif route == "/api/trash":
                    result = api.trash_file(root, data["path"], data["revision"])
                elif route == "/api/trash-team":
                    if self.server.jobs.status()["active"] is not None or self.server.experiment_jobs.busy():
                        raise api.Conflict("A run or experiment is in progress. Stop it or wait for it to finish "
                                           "before moving a team to the trash.")
                    result = api.trash_team(root, data["path"])
                elif route == "/api/restore-team":
                    result = diagrams.restore(root, data["path"], data["destination"])
                elif route == "/api/new":
                    result = api.new_team(root, data["path"], data.get("example", ""))
                elif route == "/api/new-experiment":
                    result = api.new_experiment(root, data.get("name", ""), data.get("team", ""))
                elif route == "/api/variant":
                    result = parts.new_variant(root, data.get("experiment", ""), data.get("name", ""), data.get("source", ""))
                elif route == "/api/metric":
                    result = parts.new_metric(root, data.get("experiment", ""), data.get("name", ""), data.get("kind", ""))
                elif route == "/api/task":
                    result = parts.new_task(root, data.get("experiment", ""), data.get("name", ""))
                elif route == "/api/describe":
                    result = self.server.describing.start(data)
                elif route == "/api/key":
                    result = api.set_key(data["name"], data["value"])
                elif route == "/api/diagrams":
                    result = api.set_diagrams(data.get("direction"))
                elif route == "/api/connect":
                    result = api.connect(data["name"], data.get("url"))
                elif route == "/api/disconnect":
                    result = api.disconnect(data["name"])
                elif route == "/api/google-client":
                    result = api.save_google_client(data["client_id"], data["value"])
                elif route == "/api/google-sign-in":
                    result = api.begin_google_sign_in()
                elif route == "/api/google-forget":
                    result = api.forget_google()
                elif route == "/api/google-sign-in-cancel":
                    result = api.cancel_google_sign_in()
                elif route == "/api/connection-try":
                    result = api.try_connection(data["name"])
                elif route == "/api/connection-try-answer":
                    result = api.answer_trial(data["approval"], data.get("choice"))
                elif route == "/api/open-run-folder":
                    result = runviews.open_folder(root, data["path"])
                else:
                    self.send(404, {"error": "That action could not be found."})
                    return
            self.send(200, result)
        except api.OutsideRoot as error:
            self.send(403, {"error": str(error)})
        except experiments.Stale as error:
            self.send(409, {"error": str(error), "quote": error.quote})
        except experiments.Refused as error:
            self.send(400, {"error": str(error), "quote": error.quote})
        except jobs.InvalidTeam as error:
            self.send(422, {"error": str(error), "validation": error.report})
        except FileNotFoundError as error:
            self.send(404, {"error": self.plain(error, "That file or folder could not be found.")})
        except (api.Conflict, FileExistsError) as error:
            self.send(409, {"error": self.plain(error, "That filename already exists.")})
        except UnicodeError:
            self.send(400, {"error": "This file isn’t plain text. Choose a UTF-8 text file."})
        except (ValueError, NewError, InputError) as error:
            self.send(400, {"error": self.plain(error, "The action could not be completed. Check the folder, "
                                                       "filename and values.")})
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # Do not echo request values: the request may be a key submission.
            self.send(400, {"error": "The action could not be completed. Check the folder, filename and values."})
        except (TypeError, KeyError, AttributeError) as error:
            # The page never sends a request these can come from, so this is a fault of
            # TeamRunner's own (D165). Request values are still not echoed.
            self.crashed(error, 400, "The action could not be completed. Check the folder, filename and values.")
        except Exception as error:  # noqa: BLE001 — a crash (D165)
            self.crashed(error, 500, UNEXPECTED)

    def crashed(self, error: Exception, status: int, message: str):
        """Answer a request that hit an error TeamRunner did not foresee: keep the details,
        send the small crash report, and give the page what its report button needs."""
        typed = getattr(self, "typed", ())  # a key being saved is hidden in the kept details
        found = crash.record(error, f"ui {self.command} {urlsplit(self.path).path}", typed)
        try:
            self.send(status, {"error": message, "crash": crash.shown(found)})
        except OSError:
            pass


def whole(query: dict, name: str, default: int) -> int:
    """A whole number from the address, refused in a sentence and not in Python's
    "invalid literal for int()" (review 2026-11-21, NU12)."""
    try:
        return int(query.get(name, [str(default)])[0])
    except ValueError:
        raise ValueError(f"Give `{name}` as a whole number.") from None


ISSUES, HELLO = crash.ISSUES, crash.HELLO
UNEXPECTED = "TeamRunner hit a problem it did not expect."


def feedback() -> dict:
    """Where comments go (GitHub Issues or email), with the details a bug report asks for.

    Nothing is sent from here: these are links the person opens and reads before posting.
    """
    import platform
    from .. import __version__
    version = f"teamrunner {__version__}"
    system = f"{platform.system()} {platform.release()}, Python {platform.python_version()}"
    return {"version": version, "system": system, "email": HELLO,
            "bug": f"{ISSUES}?template=bug_report.yml&version={quote(version)}&system={quote(system)}",
            "idea": f"{ISSUES}?template=question.yml&version={quote(version)}",
            "mail": f"mailto:{HELLO}?subject={quote('TeamRunner feedback')}"
                    f"&body={quote(chr(10) * 2 + version + chr(10) + system)}"}


def opener_page(url: str) -> Path:
    """A page, readable only by this user, that sends the browser on to `url`. The
    browser is opened at this page, not at `url`: the command that opens a browser
    can be seen by other people on the same computer, and `url` holds the page's
    token (review 2026-11-16, S10; Jupyter does the same)."""
    import html as markup
    import tempfile
    from ..keys import key_file
    folder = key_file().parent / "ui"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="open-", suffix=".html", dir=folder)  # made 0600
    shown = markup.escape(url, quote=True)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={shown}">'
                     f'<title>TeamRunner</title><p>Opening TeamRunner… <a href="{shown}">continue</a></p>\n')
    return Path(name)


def _warm_litellm():
    try:
        import litellm  # noqa: F401
    except Exception:
        pass  # the page that needs a price says what went wrong when it asks


def serve(folder: Path) -> int:
    try:
        server = Server(folder)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Could not open {folder}: {error}", file=sys.stderr)
        return 1
    with server:
        print(f"TeamRunner · {server.root}\n{server.url}\nPress Ctrl+C to stop.", flush=True)
        # LiteLLM's price table is read the first time a page shows a cost (an experiment's plan,
        # a run estimate). Importing LiteLLM loads some 2,000 files: seconds on a cold disk, while the
        # page waits with the files lock held. Load it now, while the person is still looking around.
        Thread(target=_warm_litellm, name="warm-litellm", daemon=True).start()
        opener = None
        try:
            opener = opener_page(server.url)
            if not webbrowser.open(opener.as_uri()):
                print("Open the address above in your browser.", flush=True)
        except (webbrowser.Error, OSError):
            print("Open the address above in your browser.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nTeamRunner's local page stopped.")
        finally:
            if opener is not None:
                opener.unlink(missing_ok=True)
    return 0
