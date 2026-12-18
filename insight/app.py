#!/usr/bin/env python3
# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""InSight desktop/web app — view insider transactions in a window.

Runs a tiny local web server and serves a single-page UI: a scrollable feed
grouped by watchlist company, each showing its individual insider transactions
(newest first) as a table plus share-activity charts — who traded, when, on
which side, and for how much.

Usage (installed via `uv tool install`, or `uv run insight` from a checkout):
    insight                 # serve on http://127.0.0.1:8765 + open browser
    insight --window        # open as a standalone desktop window (chromeless)
    insight --port 9000
    insight --no-browser    # don't auto-open a browser

Data comes from the newest data/insider_YYYY-MM-DD.json in the per-user app
folder (see insight.paths), produced by `insight-scrape`. Run the scraper to
refresh; reload the page to see updates.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import (
    __version__,
    ai,
    autostart,
    instance,
    interview_jobs,
    interviews,
    jobs,
    notes,
    notify,
    paths,
    refresh,
    settings,
    storage,
    window,
)
from .aggregate import load_insiders_view, load_view
from .issuers import add_to_watchlist, load_watchlist, remove_from_watchlist, search_issuers

# The UI lives inside the package (importlib.resources) so it is available when
# installed globally with the source repo deleted.
_WEBUI = resources.files("insight").joinpath("webui")


def _sedi_page_keys() -> list[str]:
    """EXCH:TICKER for every company with a saved SEDI report snapshot, so the UI
    can show its 'SEDI report' button only where a cached page actually exists."""
    keys = []
    for f in paths.sedi_pages_dir().glob("*.html"):
        exch, sep, ticker = f.stem.partition("_")
        if sep and exch and ticker:
            keys.append(f"{exch.upper()}:{ticker.upper()}")
    return keys


def _read_sedi_page(exchange: str, ticker: str) -> bytes | None:
    """The saved SEDI report HTML for a company, with a <base> injected so its
    relative CSS/image URLs resolve back to sedi.ca. None if never snapshotted.
    The filename is derived (sanitized) from the ticker, so the query can't be
    used to read arbitrary files."""
    path = paths.sedi_pages_dir() / paths.sedi_page_filename(exchange, ticker)
    if not path.exists():
        return None
    try:
        html = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    base = '<base href="https://www.sedi.ca/sedi/">'
    i = html.lower().find("<head")
    j = html.find(">", i) if i != -1 else -1
    html = (html[: j + 1] + base + html[j + 1 :]) if j != -1 else base + html
    return html.encode("utf-8")


_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quieter console
        pass

    def _refused(self) -> bool:
        """Answer 403 to a request another website made through the browser.

        Any page can POST to 127.0.0.1, so without this a site could point the
        alerts at its own ntfy topic or move the records folder. The Host check
        stops DNS rebinding (a site's name pointed at this machine) reading data.
        """
        host_header = self.headers.get("Host") or ""
        host = urllib.parse.urlsplit("//" + host_header).hostname or ""
        origin = self.headers.get("Origin")
        bound = str(self.server.server_address[0])  # type: ignore[index]
        foreign = (host not in _LOCAL_HOSTS and host != bound) or (
            origin is not None and urllib.parse.urlsplit(origin).netloc != host_header
        )
        if foreign:
            self._send(403, b"forbidden", "text/plain; charset=utf-8")
        return foreign

    def _send(self, code: int, body: bytes, ctype: str, sandbox: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # No other site may frame this app and steer clicks inside it.
        self.send_header("X-Frame-Options", "DENY")
        if sandbox:
            # Third-party HTML served from this origin: shown, but its scripts
            # cannot run as InSight and call the API.
            self.send_header("Content-Security-Policy", "sandbox")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        if self._refused():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            try:
                html = _WEBUI.joinpath("index.html").read_bytes()
            except (FileNotFoundError, OSError):
                self._send(500, b"UI file webui/index.html not found", "text/plain; charset=utf-8")
                return
            self._send(200, html, "text/html; charset=utf-8")
        elif path in ("/icon.png", "/favicon.ico", "/favicon.png"):
            try:
                png = _WEBUI.joinpath("icon.png").read_bytes()
            except (FileNotFoundError, OSError):
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            self._send(200, png, "image/png")
        elif path == "/api/ping":
            # How a second launch knows this is InSight (see instance.py).
            self._send_json(200, {"app": "insight", "version": __version__, "pid": os.getpid()})
        elif path in ("/api/data", "/api/insiders", "/api/people"):
            qs = urllib.parse.parse_qs(parsed.query)
            m = qs.get("months", [""])[0]
            months = int(m) if m.isdigit() and int(m) > 0 else None
            d = qs.get("days", [""])[0]
            days = int(d) if d.isdigit() and int(d) > 0 else None
            # /api/people is the pre-rename name, kept working so a bookmark
            # or a script written against it does not break.
            insiders = path in ("/api/insiders", "/api/people")
            view = (load_insiders_view if insiders else load_view)(
                paths.data_dir(), paths.config_file(), months=months, days=days
            )
            if path == "/api/data":
                view["sedi_pages"] = _sedi_page_keys()
            self._send_json(200, view)
        elif path == "/api/sedi-page":
            qs = urllib.parse.parse_qs(parsed.query)
            body = _read_sedi_page(qs.get("exchange", [""])[0], qs.get("ticker", [""])[0])
            if body is None:
                self._send(
                    404,
                    "<h2>No saved SEDI page for this company yet</h2>"
                    "<p>Use “⛏ Fetch from SEDI” to snapshot it, then try again.</p>".encode(),
                    "text/html; charset=utf-8",
                )
            else:
                self._send(200, body, "text/html; charset=utf-8", sandbox=True)
        elif path == "/api/search":
            q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
            try:
                self._send_json(200, {"query": q, "candidates": search_issuers(q)})
            except Exception as e:
                self._send_json(502, {"error": f"resolver failed: {e}"})
        elif path == "/api/insider-finds":
            # Companies the followed insiders trade that are not on the
            # watchlist, worked out now so a fresh + Add is reflected at once.
            try:
                from . import finds

                self._send_json(
                    200,
                    {
                        "suggestions": refresh.suggestions(),
                        "unmatched": finds.unmatched(finds.load(paths.insider_finds_file())),
                    },
                )
            except Exception as e:
                self._send_json(500, {"suggestions": [], "unmatched": [], "error": str(e)})
        elif path == "/api/insider-search":
            # The result of the last search. Served separately from the job
            # status so a reload can still see it after the job ended.
            self._send_json(200, dict(refresh.insider_result))
        elif path == "/api/refresh/status":
            with jobs.lock:
                payload = dict(jobs.job)
                payload["phases"] = [dict(p) for p in (jobs.job.get("phases") or [])]
            self._send_json(200, payload)
        elif path == "/api/interviews":
            self._send_json(
                200,
                {
                    "videos": interviews.load_saved(),
                    "queue": interview_jobs.listing(),
                    "engines": interview_jobs.engines(),
                },
            )
        elif path == "/api/notes":
            self._send_json(200, {"notes": notes.load_notes(paths.notes_file())})
        elif path == "/api/nicknames":
            self._send_json(200, {"nicknames": notes.load_notes(paths.nicknames_file())})
        elif path == "/api/stakes":
            from .stakes import load as load_stakes
            from .stakes import public_view

            self._send_json(200, public_view(load_stakes(paths.stakes_file())))
        elif path == "/api/settings":
            self._send_json(200, settings.load_settings(paths.settings_file()))
        elif path == "/api/storage":
            self._send_json(200, storage.status())
        elif path == "/api/ai":
            from .llm import token_totals

            self._send_json(200, {**ai.public_status(), "tokens": token_totals()})
        elif path == "/api/autostart":
            self._send_json(200, autostart.status())
        elif path == "/api/notifications":
            self._send_json(200, {"runs": notify.recent_runs(paths.notify_file())})
        elif path == "/api/notify/config":
            self._send_json(200, notify.public_config(paths.notify_file()))
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):
        if self._refused():
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/watchlist":
            length = int(self.headers.get("Content-Length", 0) or 0)
            try:
                candidate = json.loads(self.rfile.read(length) or b"{}")
                added, msg = add_to_watchlist(paths.config_file(), candidate)
                self._send_json(200 if added else 409, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/refresh":
            qs = urllib.parse.parse_qs(parsed.query)
            source = "sedi" if qs.get("source", [""])[0].lower() == "sedi" else "all"
            with jobs.lock:
                if jobs.job["running"]:
                    self._send_json(409, {"started": False, **jobs.job})
                    return
                jobs.job.update(
                    running=True,
                    finished=False,
                    ok=False,
                    warn=False,
                    attention=False,
                    phase="",
                    message="Starting…",
                    date=None,
                    # without this the new run inherits the last one's bar and
                    # opens at 100%
                    done=0,
                    total=0,
                    label="",
                    phases=[],
                )
            threading.Thread(target=refresh.do_refresh, args=(source,), daemon=True).start()
            self._send_json(202, {"started": True})
        elif parsed.path == "/api/insider-search":
            try:
                name = str(self._read_json().get("name", "")).strip()
            except Exception as e:
                self._send_json(400, {"started": False, "msg": f"bad request: {e}"})
                return
            if not name:
                self._send_json(400, {"started": False, "msg": "an insider name is required"})
                return
            with jobs.lock:
                # Shares the refresh slot: both drive the one SEDI browser.
                if jobs.job["running"]:
                    self._send_json(409, {"started": False, **jobs.job})
                    return
                jobs.job.update(
                    running=True,
                    finished=False,
                    ok=False,
                    message=f"Starting SEDI search for “{name}”…",
                    date=None,
                    done=0,
                    total=0,
                    label="",
                    phases=[],
                )
            refresh.insider_result.update(name=name, companies=[], unresolved=[])
            threading.Thread(target=refresh.do_insider_search, args=(name,), daemon=True).start()
            self._send_json(202, {"started": True, "name": name})
        elif parsed.path == "/api/interviews":
            try:
                body = self._read_json()
                url = str(body.get("url", "")).strip()
                engine, model = str(body.get("engine") or ""), str(body.get("model") or "")
                interviews.video_id(url)  # reject a non-YouTube link before starting
                if engine and engine not in settings.ENGINES:
                    raise ValueError(f"unknown engine {engine!r}")
            except Exception as e:
                self._send_json(400, {"started": False, "msg": f"bad request: {e}"})
                return
            job = interview_jobs.queue(url, engine, model)
            self._send_json(202, {"started": True, "job": job, "queue": interview_jobs.listing()})
        elif parsed.path == "/api/interviews/apply":
            try:
                body = self._read_json()
                ok, msg = interview_jobs.apply_bullets(
                    str(body.get("video_id", "")),
                    str(body.get("company", "")),
                    body.get("text"),
                    body.get("previous"),
                )
                self._send_json(200 if ok else 400, {"saved": ok, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/interviews/preview":
            try:
                body = self._read_json()
                ok, out = interview_jobs.preview_bullets(
                    str(body.get("video_id", "")), str(body.get("company", ""))
                )
                self._send_json(200 if ok else 400, {"ok": ok, **out})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/interviews/add":
            # Add the suggested company, then file its bullets in one go: the
            # two halves are useless apart, and a half-done add is confusing.
            try:
                body = self._read_json()
                added, msg = add_to_watchlist(
                    paths.config_file(),
                    {
                        "legal_name": str(body.get("name", "")),
                        "exchange": str(body.get("exchange", "")),
                        "ticker": str(body.get("ticker", "")),
                        "country": str(body.get("country", "CA")),
                    },
                )
                if added:
                    _, msg2 = interview_jobs.apply_bullets(
                        str(body.get("video_id", "")),
                        str(body.get("company", "")),
                        body.get("text"),
                        body.get("previous"),
                    )
                    msg = f"{msg}; {msg2}"
                self._send_json(200 if added else 400, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notes":
            try:
                body = self._read_json()
                saved, msg = notes.save_note(
                    paths.notes_file(),
                    body.get("exchange", ""),
                    body.get("ticker", ""),
                    body.get("text", ""),
                    body.get("previous"),
                )
                self._send_json(200 if saved else 400, {"saved": saved, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notes/summarize":
            try:
                body = self._read_json()
                key = notes.note_key(body.get("exchange", ""), body.get("ticker", ""))
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
                return
            draft = body.get("text")
            ok, out = interview_jobs.summarize_note(
                key, str(body.get("name") or key), draft if isinstance(draft, str) else None
            )
            self._send_json(200, {"ok": True, **out} if ok else {"ok": False, "msg": out["msg"]})
        elif parsed.path == "/api/nicknames":
            try:
                body = self._read_json()
                saved, msg = notes.save_nickname(
                    paths.nicknames_file(), str(body.get("name", "")), str(body.get("nickname", ""))
                )
                self._send_json(200 if saved else 400, {"saved": saved, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/autostart":
            try:
                want = bool(self._read_json().get("enabled"))
                ok, msg = autostart.enable() if want else autostart.disable()
                self._send_json(200 if ok else 400, {"ok": ok, "msg": msg, **autostart.status()})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/settings":
            try:
                saved, msg = settings.save_settings(paths.settings_file(), self._read_json())
                self._send_json(200 if saved else 400, {"saved": saved, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/storage":
            self._post_storage()
        elif parsed.path == "/api/ai":
            try:
                ok, msg, status = ai.update(self._read_json())
                self._send_json(200 if ok else 400, {"ok": ok, "msg": msg, **status})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notify/settings":
            try:
                notify.save_settings(paths.notify_file(), self._read_json())
                self._send_json(200, {"ok": True, "msg": "Settings saved."})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notify/test":
            try:
                ok, msg = notify.send_test(paths.notify_file())
                self._send_json(200 if ok else 502, {"ok": ok, "msg": msg})
            except Exception as e:
                self._send_json(502, {"ok": False, "msg": f"{type(e).__name__}: {e}"})
        elif parsed.path == "/api/alarms":
            try:
                added, msg = notify.add_alarm(
                    paths.notify_file(), self._read_json(), paths.data_dir()
                )
                self._send_json(200 if added else 409, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/stakes":
            self._post_stakes()
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def _post_stakes(self) -> None:
        from .edgar import EdgarClient, EdgarNotConfigured
        from .edgar import contact as sec_contact
        from .stakes import add_holder, public_view, refresh, remove_holder
        from .stakes import load as load_stakes

        body = self._read_json()
        try:
            companies = load_watchlist(paths.config_file()).get("companies") or []
            if body.get("remove"):
                ok, msg = remove_holder(str(body.get("remove") or ""), paths.stakes_file())
                code = 200 if ok else 404
            elif body.get("refresh"):
                updated, failed = refresh(
                    paths.stakes_file(),
                    EdgarClient(sec_contact(), paths.cache_dir() / "edgar"),
                    companies,
                    paths.notify_file(),
                )
                ok = failed == 0
                view = public_view(load_stakes(paths.stakes_file()))
                msg = f"Updated {updated}."
                if failed:
                    msg += f" {failed} could not be read."
                filers = view.get("filers") or []
                period = view.get("filer_period") or ""
                if filers:
                    msg += f" {len(filers)} filers for the quarter ended {period}."
                code = 200 if ok else 502
            else:
                ok, msg = add_holder(
                    str(body.get("name") or ""),
                    paths.stakes_file(),
                    EdgarClient(sec_contact(), paths.cache_dir() / "edgar"),
                    companies,
                )
                code = 200 if ok else 400
            view = public_view(load_stakes(paths.stakes_file()))
            self._send_json(code, {"ok": ok, "msg": msg, **view})
        except EdgarNotConfigured:
            self._send_json(400, {"ok": False, "msg": "Set INSIGHT_SEC_CONTACT in .env first."})
        except Exception as exc:
            self._send_json(400, {"ok": False, "msg": f"{type(exc).__name__}: {exc}"})

    def _post_storage(self) -> None:
        with jobs.lock:
            if jobs.job["running"]:
                self._send_json(
                    409,
                    {"ok": False, "msg": "Wait until the current fetch finishes."},
                )
                return
            jobs.job["running"] = True
            jobs.job["message"] = "Moving records…"
        try:
            dest = _storage_destination(self._read_json())
            result = storage.relocate(dest)
            self._send_json(200, result)
        except storage.StorageBusy as exc:
            self._send_json(409, {"ok": False, "msg": str(exc)})
        except storage.StorageError as exc:
            self._send_json(400, {"ok": False, "msg": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "msg": f"Move stopped: {type(exc).__name__}: {exc}"})
        finally:
            with jobs.lock:
                jobs.job["running"] = False
                jobs.job["message"] = ""

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def do_DELETE(self):
        if self._refused():
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/interviews":
            vid = urllib.parse.parse_qs(parsed.query).get("video", [""])[0]
            removed = interview_jobs.dismiss(vid) | interviews.forget(vid)
            self._send_json(200 if removed else 404, {"removed": removed})
        elif parsed.path == "/api/watchlist":
            qs = urllib.parse.parse_qs(parsed.query)
            exchange = qs.get("exchange", [""])[0]
            ticker = qs.get("ticker", [""])[0]
            try:
                removed, msg = remove_from_watchlist(paths.config_file(), exchange, ticker)
                self._send_json(200 if removed else 404, {"removed": removed, "msg": msg})
            except Exception as e:
                self._send_json(400, {"removed": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/alarms":
            alarm_id = urllib.parse.parse_qs(parsed.query).get("id", [""])[0]
            try:
                removed, msg = notify.remove_alarm(paths.notify_file(), alarm_id)
                self._send_json(200 if removed else 404, {"removed": removed, "msg": msg})
            except Exception as e:
                self._send_json(400, {"removed": False, "msg": f"bad request: {e}"})
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")


class _Server(ThreadingHTTPServer):
    # On Windows this option lets two programs hold one port, so the second
    # would never fall back to a free one. Elsewhere it only skips the wait
    # after a restart.
    allow_reuse_address = sys.platform != "win32"


def _bind_server(host: str, port: int) -> ThreadingHTTPServer:
    """Bind the HTTP server, falling back to an OS-chosen free port if busy."""
    try:
        return _Server((host, port), Handler)
    except OSError:
        return _Server((host, 0), Handler)


def _wait_until_up(url: str, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except Exception:
            time.sleep(0.1)
    return False


def _open_running(running: instance.Running, args: argparse.Namespace) -> int:
    """Show the InSight that is already open, instead of starting another."""
    print(f"InSight is already running at {running.url}")
    if args.no_browser:
        return 0
    # The page turns this into "InSight was updated. Restart to finish."
    url = running.url if running.version == __version__ else f"{running.url}?updated=1"
    chrome = window.find_chrome() if args.window else None
    if chrome:
        window.open_app_window(chrome, url)
    else:
        webbrowser.open(url)
    return 0


def _storage_destination(body: dict) -> Path | None:
    if not isinstance(body, dict) or "path" not in body:
        raise storage.StorageError("Missing path.")
    raw = body["path"]
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise storage.StorageError("Enter a folder path, or choose this computer.")
    return Path(raw.strip())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="InSight insider-transaction app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--window",
        action="store_true",
        help="open as a standalone desktop window (chromeless); closing the last window quits "
        "the app, also for a browser tab using it",
    )
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    # Before anything reads or writes records: a second copy must not.
    claimed = instance.claim()
    if claimed is None:
        print(
            "InSight is already running but not answering. Close it (or end its process), "
            "then try again.",
            file=sys.stderr,
        )
        return 1
    if isinstance(claimed, instance.Running):
        return _open_running(claimed, args)
    try:
        return _serve(args)
    finally:
        instance.withdraw()


def _serve(args: argparse.Namespace) -> int:
    """Run the server until its window closes or Ctrl+C. The caller holds the lock."""
    # Finish a move a crash interrupted before this process reads or writes
    # records. A failure here does not stop the app: the pointer still names
    # the last folder that was fully checked.
    try:
        storage.resume()
    except storage.StorageBusy as exc:
        print(exc, file=sys.stderr)
        return 1
    except storage.StorageError as exc:
        print(f"Storage move is unfinished: {exc}", file=sys.stderr)
    # An install from before the split kept the email password in notify.json,
    # which moves with the records (often into a synced folder).
    with contextlib.suppress(Exception):
        if notify.move_password_out(paths.notify_file()):
            print("Moved the email password out of notify.json, to this computer only.")

    httpd = _bind_server(args.host, args.port)
    actual_port = httpd.server_address[1]
    url = f"http://{args.host}:{actual_port}/"

    # Desktop "app window" mode: run as a real application whose window owns the
    # server lifecycle — when the window closes, the server stops and we exit.
    if args.window:
        chrome = window.find_chrome()
        if not chrome:
            print(
                "No Chrome/Chromium found for --window mode; falling back to the default browser.",
                file=sys.stderr,
            )
            args.window = False
        else:
            print(f"InSight app serving at {url}")
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            if not _wait_until_up(url):
                print("Server did not come up in time.", file=sys.stderr)
                httpd.shutdown()
                return 1
            instance.publish(url)
            proc = window.open_app_window(chrome, url)
            try:
                window.wait_for_windows(proc)
            except KeyboardInterrupt:
                proc.terminate()
            # First, so a launch from here on waits for this copy to end and
            # starts its own server, rather than opening a window on this one.
            instance.withdraw()
            print("Window closed — shutting down.")
            # The browser has exited, so its caches are safe to drop. Doing it
            # here keeps the profile self-managing: nobody has to discover a
            # cleanup command for disk they never knew was being used.
            window.prune_window_profile()
            httpd.shutdown()
            return 0

    print(f"InSight app serving at {url}")
    print("Press Ctrl+C to stop.")
    instance.publish(url)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
