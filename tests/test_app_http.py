# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The HTTP layer, driven through a real server.

`app.py` is the app's least-covered file: the pure modules behind it are well
tested, but nothing exercised the routing, status codes or JSON shapes the UI
actually depends on. These bind a real server on an ephemeral port
and talk to it over the loopback — no browser, no outside network, and every
path redirected into tmp_path so a test can never touch the user's own data.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest

from insight import __version__, auth, interview_jobs, jobs, notify, paths, refresh
from insight.web.security import MAX_BODY


def rec(ticker="ABC", name="Jane Doe", d="2026-06-01", shares=100):
    return {
        "exchange": "TSE",
        "ticker": ticker,
        "issuer_name": f"{ticker} Corp",
        "insider_name": name,
        "insider_role": "CEO",
        "entity_type": "individual",
        "transaction_type": "Buy",
        "transaction_date": d,
        "shares": shares,
        "avg_price": 10.0,
        "total_value": 1000.0,
        "currency": "CAD",
        "is_issuer_buyback": False,
    }


class Client:
    """Minimal HTTP client returning (status, parsed-or-raw body)."""

    def __init__(self, base: str):
        self.base = base
        mine = auth.new_session()
        self.headers = {
            "Cookie": f"insight_session={mine.cookie}",
            "X-InSight-Key": mine.key,
            "X-InSight": "1",
        }

    def request(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={**self.headers, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, self._parse(r.headers.get("Content-Type", ""), r.read())
        except urllib.error.HTTPError as e:
            return e.code, self._parse(e.headers.get("Content-Type", ""), e.read())

    @staticmethod
    def _parse(ctype: str, raw: bytes):
        return json.loads(raw) if "json" in ctype else raw

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None):
        return self.request("POST", path, body if body is not None else {})

    def delete(self, path):
        return self.request("DELETE", path)


@pytest.fixture
def client(server_url: str, tmp_path: Path, monkeypatch) -> Iterator[Client]:
    data = tmp_path / "data"
    data.mkdir()
    (data / "insider_2026-06-30.json").write_text(
        json.dumps([rec(), rec(name="Bob Roe", shares=200)]), encoding="utf-8"
    )
    config = tmp_path / "companies.json"
    config.write_text(
        json.dumps({"companies": [{"name": "ABC Corp", "exchange": "TSE", "ticker": "ABC"}]}),
        encoding="utf-8",
    )

    # Every path the handler touches is redirected into tmp_path, so a test can
    # never read or write the developer's real app folder.
    monkeypatch.setattr(paths, "data_dir", lambda: data)
    monkeypatch.setattr(paths, "config_file", lambda: config)
    monkeypatch.setattr(paths, "notes_file", lambda: tmp_path / "notes.json")
    monkeypatch.setattr(paths, "nicknames_file", lambda: tmp_path / "nicknames.json")
    monkeypatch.setattr(paths, "settings_file", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(paths, "notify_file", lambda: tmp_path / "notify.json")
    monkeypatch.setattr(paths, "sedi_pages_dir", lambda: tmp_path / "sedi-pages")
    monkeypatch.setattr(paths, "interviews_file", lambda: tmp_path / "interviews.json")
    monkeypatch.setattr(paths, "insider_finds_file", lambda: tmp_path / "insider_finds.json")

    from insight import aggregate

    with aggregate._CACHE_LOCK:  # no view cached from another test's fixture
        aggregate._records_cache.clear()
        aggregate._view_cache.clear()

    yield Client(server_url.rstrip("/"))


class TestPageAndAssets:
    def test_serves_the_ui(self, client: Client):
        status, body = client.get("/")
        assert status == 200
        assert b"<title>InSight" in body

    def test_index_html_is_the_same_page(self, client: Client):
        assert client.get("/index.html")[0] == 200

    def test_serves_the_icon(self, client: Client):
        status, body = client.get("/favicon.ico")
        assert status == 200
        assert body[:4] == b"\x89PNG"

    def test_every_file_the_page_asks_for_is_served(self, client: Client):
        _, page = client.get("/")
        urls = re.findall(r'(?:src|href)="(/(?:js|css)/[^"]+)"', page.decode())
        assert len(urls) == 17
        for url in urls:
            assert client.get(url)[0] == 200, url

    @pytest.mark.parametrize(
        "path", ["/js/..%2Findex.html", "/js/../../app.py", "/css/%2e%2e", "/webui/index.html"]
    )
    def test_only_the_pages_own_files_are_served(self, client: Client, path: str):
        assert client.get(path)[0] == 404

    def test_unknown_paths_404(self, client: Client):
        assert client.get("/nope")[0] == 404
        assert client.get("/api/nope")[0] == 404


def test_ping_says_only_which_insight_this_is(client: Client):
    """It stays open without a session later on, so it must not say more."""
    expected = {"app": "insight", "version": __version__, "pid": os.getpid()}
    assert client.get("/api/ping") == (200, expected)


class TestDataEndpoints:
    def test_data_returns_the_company_view(self, client: Client):
        status, d = client.get("/api/data?days=3650")
        assert status == 200
        assert d["total_transactions"] == 2
        assert [c["ticker"] for c in d["companies"]] == ["ABC"]

    def test_insiders_returns_the_insider_view(self, client: Client):
        status, d = client.get("/api/insiders?days=3650")
        assert status == 200
        assert sorted(p["insider_name"] for p in d["insiders"]) == ["Bob Roe", "Jane Doe"]

    def test_the_old_people_route_still_works(self, client: Client):
        # Kept so a bookmark or a script written against the pre-rename name
        # does not break.
        _, old = client.get("/api/people?days=3650")
        _, new = client.get("/api/insiders?days=3650")
        assert old == new

    def test_the_window_is_honoured(self, client: Client):
        # the fixture's trades are older than a fortnight
        _, wide = client.get("/api/data?days=3650")
        _, narrow = client.get("/api/data?days=14")
        assert wide["total_transactions"] == 2
        assert narrow["total_transactions"] == 0

    def test_days_beats_months_when_both_are_given(self, client: Client):
        _, d = client.get("/api/data?days=14&months=240")
        assert d["range_days"] == 14
        assert d["range_months"] is None

    def test_a_nonsense_window_falls_back_to_everything(self, client: Client):
        # Better to show all history than to 500 on a stray query string.
        for qs in ("days=abc", "days=-5", "months=0", "days="):
            status, d = client.get(f"/api/data?{qs}")
            assert status == 200, qs
            assert d["total_transactions"] == 2, qs

    def test_data_carries_the_sedi_page_list(self, client: Client):
        _, d = client.get("/api/data?days=3650")
        assert isinstance(d["sedi_pages"], list)


class TestNotes:
    def test_starts_empty(self, client: Client):
        assert client.get("/api/notes") == (200, {"notes": {}})

    def test_round_trip(self, client: Client):
        status, d = client.post(
            "/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "• watch this"}
        )
        assert (status, d["saved"]) == (200, True)
        assert client.get("/api/notes")[1]["notes"] == {"TSE:ABC": "• watch this"}

    def test_clearing_removes_it(self, client: Client):
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "x"})
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": ""})
        assert client.get("/api/notes")[1]["notes"] == {}

    def test_a_note_without_a_company_is_a_400(self, client: Client):
        status, d = client.post("/api/notes", {"text": "orphan"})
        assert status == 400 and d["saved"] is False

    def test_malformed_json_is_a_400_not_a_crash(self, client: Client):
        req = urllib.request.Request(
            client.base + "/api/notes", data=b"{not json", method="POST", headers=client.headers
        )
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("expected an error status")
        except urllib.error.HTTPError as e:
            assert e.code == 400


class TestSummarize:
    def test_a_short_note_is_not_sent_to_a_model(self, client: Client):
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "• one\n• two"})
        status, d = client.post("/api/notes/summarize", {"exchange": "TSE", "ticker": "ABC"})
        assert status == 200 and d["ok"] is False and "fewer than 8" in d["msg"]

    def test_a_long_note_comes_back_as_a_checked_suggestion(self, client: Client, monkeypatch):
        from types import SimpleNamespace

        from insight import llm

        reply = '{"bullets": ["Drilling starts", "Target $9"]}'
        fake = SimpleNamespace(
            routes=[1], complete=lambda prompt, **kw: SimpleNamespace(text=reply)
        )
        monkeypatch.setattr(llm, "default_router", lambda: fake)
        note = "\n".join(f"• point {i}" for i in range(8))
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": note})
        status, d = client.post("/api/notes/summarize", {"exchange": "TSE", "ticker": "ABC"})
        assert status == 200 and d["ok"] is True and d["previous"] == note
        assert d["bullets"] == [
            {"text": "Drilling starts", "warn": []},
            {"text": "Target $9", "warn": ["number 9 is not in the note"]},
        ]


class TestTokenUse:
    def test_the_ai_status_carries_the_token_totals(self, client: Client):
        from insight import llm

        llm.count_tokens("groq", 1200, 300)
        totals = client.get("/api/ai")[1]["tokens"]
        assert (totals["groq"]["in"], totals["groq"]["out"]) == (1200, 300)


class TestSummarizeADraft:
    def test_a_draft_is_summarized_instead_of_the_saved_note(self, client, monkeypatch):
        from types import SimpleNamespace

        from insight import llm

        seen = []

        def complete(prompt, **kw):
            seen.append(prompt)
            return SimpleNamespace(text='{"bullets": ["short"]}')

        monkeypatch.setattr(
            llm, "default_router", lambda: SimpleNamespace(routes=[1], complete=complete)
        )
        draft = "\n".join(f"• draft point {i}" for i in range(8))
        status, d = client.post(
            "/api/notes/summarize", {"exchange": "TSE", "ticker": "ABC", "text": draft}
        )
        assert status == 200 and d["ok"] is True and d["previous"] == draft
        assert "- draft point 7" in seen[0]


class TestNicknames:
    def test_round_trip_keyed_by_the_filed_name(self, client: Client):
        status, d = client.post(
            "/api/nicknames", {"name": " 2176423  ontario ltd ", "nickname": "Eric  Sprott"}
        )
        assert (status, d["saved"]) == (200, True)
        assert client.get("/api/nicknames")[1]["nicknames"] == {
            "2176423 ONTARIO LTD": "Eric Sprott"
        }

    def test_blank_clears_it(self, client: Client):
        client.post("/api/nicknames", {"name": "Acme Holdings", "nickname": "Jane"})
        client.post("/api/nicknames", {"name": "ACME HOLDINGS", "nickname": " "})
        assert client.get("/api/nicknames")[1]["nicknames"] == {}

    def test_needs_an_insider_and_a_sane_length(self, client: Client):
        assert client.post("/api/nicknames", {"nickname": "x"})[0] == 400
        assert client.post("/api/nicknames", {"name": "A", "nickname": "x" * 101})[0] == 400


class TestSettings:
    def test_defaults(self, client: Client):
        status, d = client.get("/api/settings")
        assert status == 200
        assert d["theme"] == "dark" and d["auto"] is False

    def test_round_trip(self, client: Client):
        assert client.post("/api/settings", {"theme": "lemon"})[0] == 200
        assert client.get("/api/settings")[1]["theme"] == "lemon"

    def test_an_unknown_theme_is_rejected(self, client: Client):
        status, d = client.post("/api/settings", {"theme": "neon"})
        assert status == 400 and d["saved"] is False
        assert client.get("/api/settings")[1]["theme"] == "dark", "a bad write changed nothing"

    def test_a_light_theme_cannot_be_the_dark_pick(self, client: Client):
        assert client.post("/api/settings", {"auto_dark": "lemon"})[0] == 400


class TestAutostart:
    @pytest.fixture(autouse=True)
    def _sandbox(self, tmp_path: Path, monkeypatch):
        # Never touch the real autostart directories from a test.
        from insight import autostart

        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
        monkeypatch.setattr(autostart.shutil, "which", lambda _: "/usr/local/bin/insight")
        monkeypatch.setattr(autostart.subprocess, "run", lambda *a, **k: None)

    def test_status_reports_disabled_initially(self, client: Client):
        status, d = client.get("/api/autostart")
        assert status == 200
        assert d["enabled"] is False
        assert d["command"].endswith("--window")

    def test_enable_then_disable(self, client: Client):
        status, d = client.post("/api/autostart", {"enabled": True})
        assert (status, d["ok"], d["enabled"]) == (200, True, True)
        assert Path(d["path"]).exists()

        status, d = client.post("/api/autostart", {"enabled": False})
        assert (status, d["ok"], d["enabled"]) == (200, True, False)
        assert not Path(d["path"]).exists()

    def test_the_response_carries_fresh_status(self, client: Client):
        # So the UI can re-render from the reply instead of re-fetching.
        _, d = client.post("/api/autostart", {"enabled": True})
        assert client.get("/api/autostart")[1]["enabled"] == d["enabled"]


class TestWatchlist:
    def test_removing_a_company(self, client: Client):
        status, d = client.delete("/api/watchlist?exchange=TSE&ticker=ABC")
        assert (status, d["removed"]) == (200, True)
        assert client.get("/api/data?days=3650")[1]["companies"] == []

    def test_removing_something_absent_is_a_404(self, client: Client):
        status, d = client.delete("/api/watchlist?exchange=TSE&ticker=NOPE")
        assert status == 404 and d["removed"] is False

    def test_a_malformed_candidate_is_refused_with_a_reason(self, client: Client):
        # The handler maps every "not added" to 409, so a missing-fields body
        # reports Conflict rather than Bad Request. Imprecise, but the UI branches
        # on `added` and shows `msg`, so that is the contract pinned here rather
        # than a status code no caller reads.
        status, d = client.post("/api/watchlist", {"nonsense": True})
        assert status in (400, 409)
        assert d["added"] is False
        assert "missing" in d["msg"]


class TestAlarmsAndNotify:
    def test_notify_config_starts_empty_and_masks_nothing_secret(self, client: Client):
        status, d = client.get("/api/notify/config")
        assert status == 200
        assert d["alarms"] == []
        assert "password" in d["email"]

    def test_setting_and_listing_an_alarm(self, client: Client):
        status, d = client.post(
            "/api/alarms", {"type": "company", "exchange": "TSE", "ticker": "ABC"}
        )
        assert (status, d["added"]) == (200, True)
        alarms = client.get("/api/notify/config")[1]["alarms"]
        assert len(alarms) == 1
        assert "seen" not in alarms[0], "bookkeeping must not be published"

    def test_a_duplicate_alarm_is_a_409(self, client: Client):
        spec = {"type": "person", "name": "Jane Doe"}
        assert client.post("/api/alarms", spec)[0] == 200
        assert client.post("/api/alarms", spec)[0] == 409

    def test_deleting_an_alarm(self, client: Client):
        client.post("/api/alarms", {"type": "person", "name": "Jane Doe"})
        alarm_id = client.get("/api/notify/config")[1]["alarms"][0]["id"]
        assert client.delete(f"/api/alarms?id={alarm_id}")[0] == 200
        assert client.get("/api/notify/config")[1]["alarms"] == []

    def test_deleting_an_unknown_alarm_is_a_404(self, client: Client):
        assert client.delete("/api/alarms?id=nope")[0] == 404

    def test_saving_notify_settings(self, client: Client):
        status, d = client.post("/api/notify/settings", {"ntfy": {"enabled": True, "topic": "t"}})
        assert (status, d["ok"]) == (200, True)
        assert client.get("/api/notify/config")[1]["ntfy"]["topic"] == "t"


class TestOtherSitesAreRefused:
    """Any page in the browser can send a POST to 127.0.0.1."""

    def raw(self, client: Client, method: str, path: str, headers: dict):
        req = urllib.request.Request(
            client.base + path, data=b"{}" if method == "POST" else None, method=method,
            headers={**client.headers, **headers},
        )  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_a_post_from_another_site_is_refused(self, client: Client):
        status = self.raw(
            client, "POST", "/api/notify/settings", {"Origin": "https://evil.example"}
        )
        assert status == 403

    def test_a_rebound_host_name_is_refused(self, client: Client):
        assert self.raw(client, "GET", "/api/notify/config", {"Host": "evil.example"}) == 403

    def test_the_app_itself_is_served(self, client: Client):
        host = urllib.parse.urlsplit(client.base).netloc
        origin = {"Origin": client.base.rstrip("/")}
        assert self.raw(client, "GET", "/api/notify/config", {}) == 200
        assert self.raw(client, "POST", "/api/notes", {**origin, "Host": host}) != 403


class TestHostileRequests:
    """What reaches the socket is not always what the page would send."""

    def send(self, client: Client, head: str, body: bytes = b"") -> bytes:
        where = urllib.parse.urlsplit(client.base)
        request = f"{head}\r\nHost: {where.netloc}\r\nConnection: close\r\n"
        request += "".join(f"{k}: {v}\r\n" for k, v in client.headers.items())
        if "Content-Type" not in head:
            request += "Content-Type: application/json\r\n"
        with socket.create_connection((where.hostname, where.port), timeout=5) as sock:
            sock.sendall(request.encode() + b"\r\n" + body)
            got = b""
            while part := sock.recv(65536):
                got += part
        return got

    @pytest.mark.parametrize(
        "path", ["/api/stakes", "/api/notes", "/api/storage", "/api/ai", "/api/alarms"]
    )
    def test_a_broken_body_gets_an_answer(self, client: Client, path: str):
        got = self.send(client, f"POST {path} HTTP/1.1\r\nContent-Length: 4", b"{bad")
        assert got.startswith(b"HTTP/1.1 400"), got[:80]
        assert json.loads(got.partition(b"\r\n\r\n")[2]) == {"ok": False, "msg": "bad request"}

    def test_a_negative_length_does_not_hang(self, client: Client):
        got = self.send(client, "POST /api/notes HTTP/1.1\r\nContent-Length: -1")
        assert got.startswith(b"HTTP/1.1 400")

    def test_an_announced_huge_body_is_refused_unread(self, client: Client):
        got = self.send(client, "POST /api/notes HTTP/1.1\r\nContent-Length: 2000000")
        assert got.startswith(b"HTTP/1.1 413")

    def test_a_huge_body_with_no_length_is_refused(self, client: Client):
        # One byte over, so nothing is left unread when the answer comes.
        chunk = f"{MAX_BODY + 1:x}\r\n".encode() + b"x" * (MAX_BODY + 1)
        got = self.send(client, "POST /api/notes HTTP/1.1\r\nTransfer-Encoding: chunked", chunk)
        assert got.startswith(b"HTTP/1.1 413")

    def test_the_api_is_not_described_to_strangers(self, client: Client):
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path)[0] == 404


def test_a_crash_says_what_kind_and_keeps_the_rest_in_the_log(
    client: Client, tmp_path: Path, monkeypatch, capfd
):
    def boom(*_a, **_k):
        raise RuntimeError("token-in-the-message /secret/path")

    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "recent_runs", boom)
    status, d = client.get("/api/notifications")
    assert status == 500 and d["ok"] is False
    assert "RuntimeError" in d["msg"] and "token-in-the-message" not in d["msg"]
    log = tmp_path / "insight.log"
    assert d["msg"].partition("error ")[2][:6] in log.read_text(encoding="utf-8")
    assert "token-in-the-message" in log.read_text(encoding="utf-8")
    if sys.platform != "win32":
        assert log.stat().st_mode & 0o777 == 0o600
    assert capfd.readouterr().err.count("Traceback") == 1, "uvicorn must not log it again"


class TestRefresh:
    def test_status_when_idle(self, client: Client):
        status, d = client.get("/api/refresh/status")
        assert status == 200 and d["running"] is False

    def test_starting_a_refresh_reports_accepted(self, client: Client, monkeypatch):
        # The real job launches a browser, so only the handshake is exercised.
        started = threading.Event()

        def fake_refresh(source):
            started.set()
            with jobs.lock:
                jobs.job.update(running=False, finished=True, ok=True)

        monkeypatch.setattr(refresh, "do_refresh", fake_refresh)
        status, d = client.post("/api/refresh")
        assert (status, d["started"]) == (202, True)
        assert started.wait(timeout=5), "the job should have been dispatched"

    def test_a_second_refresh_while_one_runs_is_a_409(self, client: Client, monkeypatch):
        release = threading.Event()
        monkeypatch.setattr(refresh, "do_refresh", lambda source: release.wait(timeout=5))
        assert client.post("/api/refresh")[0] == 202
        try:
            status, d = client.post("/api/refresh")
            assert status == 409 and d["started"] is False
        finally:
            release.set()
            with jobs.lock:
                jobs.job.update(running=False)


def _headers(client: Client, path: str):
    req = urllib.request.Request(client.base + path, headers=client.headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.headers


class TestSediPage:
    def test_missing_page_explains_itself(self, client: Client):
        status, body = client.get("/api/sedi-page?exchange=TSE&ticker=ABC")
        assert status == 404
        assert b"No saved SEDI page" in body

    def test_a_saved_page_cannot_run_scripts_as_this_app(self, client: Client, tmp_path):
        # It is sedi.ca's HTML served from this origin: unsandboxed, a script
        # in it could call the API like the app itself.
        pages = tmp_path / "sedi-pages"
        pages.mkdir(parents=True, exist_ok=True)
        (pages / "TSE_ABC.html").write_text("<html><head></head><script>x()</script></html>")
        assert (
            _headers(client, "/api/sedi-page?exchange=TSE&ticker=ABC")["Content-Security-Policy"]
            == "sandbox"
        )


class TestResponseHeaders:
    def test_no_other_site_may_frame_the_app(self, client: Client):
        h = _headers(client, "/")
        assert h["X-Frame-Options"] == "DENY"
        assert h["X-Content-Type-Options"] == "nosniff"

    def test_the_page_runs_only_its_own_scripts(self, client: Client):
        policy = _headers(client, "/")["Content-Security-Policy"]
        assert "default-src 'none'" in policy
        assert "script-src 'self';" in policy
        assert _headers(client, "/")["Referrer-Policy"] == "no-referrer"


class TestSediRefreshWiring:
    """The in-app '⛏ Fetch from SEDI' button must configure the scraper the way
    the CLI does.

    The two call sites build `SediScraper` separately, and they drifted: the
    button omitted `pages_dir`, so it scraped the data but saved no report pages.
    `_sedi_page_keys()` then stayed empty forever and the '⛏ SEDI report' link
    never appeared — a whole UI feature dead for anyone who never runs the CLI,
    which is most people. Nothing failed; the link simply was not there.
    """

    @pytest.fixture
    def spy(self, tmp_path: Path, monkeypatch) -> dict:
        """Run _do_refresh(source="sedi") against stubs, capturing the scraper's
        kwargs. No browser, no network, nothing written outside tmp_path."""
        from insight import batch, scrape, sedi

        config = tmp_path / "companies.json"
        config.write_text(
            json.dumps({"companies": [{"name": "ABC Corp", "exchange": "TSE", "ticker": "ABC"}]}),
            encoding="utf-8",
        )
        monkeypatch.setattr(paths, "config_file", lambda: config)
        monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
        monkeypatch.setattr(paths, "sedi_pages_dir", lambda: tmp_path / "sedi-pages")
        monkeypatch.setattr(paths, "interviews_file", lambda: tmp_path / "interviews.json")
        monkeypatch.setattr(paths, "insider_finds_file", lambda: tmp_path / "insider_finds.json")
        monkeypatch.setattr(paths, "sedi_profile_dir", lambda: tmp_path / "sedi-profile")
        monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)

        seen: dict = {}

        class FakeScraper:
            def __init__(self, **kw):
                seen.update(kw)

        monkeypatch.setattr(sedi, "SediScraper", FakeScraper)
        # scrape_many is what actually calls the factory, so invoke it — a
        # factory that is built but never called would prove nothing.
        monkeypatch.setattr(
            batch, "scrape_many", lambda targets, **kw: (kw["scraper_factory"](), {})[1]
        )
        monkeypatch.setattr(scrape, "write_outputs", lambda *a, **k: None)
        monkeypatch.setattr(refresh, "finish_refresh", lambda *a, **k: None)

        with jobs.lock:
            jobs.job["message"] = ""
        refresh.do_refresh(source="sedi")
        # _do_refresh swallows exceptions into job state, so an exploding stub
        # would otherwise look exactly like a pass. ("ok" is no use here —
        # _finish_refresh is what sets it, and it is stubbed.)
        assert not jobs.job["message"].startswith("Refresh failed"), jobs.job["message"]
        assert seen, "the scraper factory was never called"
        return seen

    def test_it_snapshots_the_report_pages(self, spy: dict, tmp_path: Path):
        assert spy.get("pages_dir") == tmp_path / "sedi-pages"

    def test_it_uses_the_persistent_profile(self, spy: dict, tmp_path: Path):
        # That cookie jar IS the solved CAPTCHA; a fresh profile would mean
        # solving the bot wall on every fetch.
        assert spy.get("profile_dir") == tmp_path / "sedi-profile"

    def test_it_opens_a_visible_browser(self, spy: dict):
        # Headless cannot get past the wall, and nobody can solve a challenge
        # they cannot see.
        assert spy.get("headless") is False


class TestInsiderSearchRoute:
    """The in-app front end for SEDI's person search.

    It shares the refresh job slot deliberately: both drive the one visible SEDI
    browser against one profile, and two at once would fight over the session.
    """

    @pytest.fixture(autouse=True)
    def _quiet(self, monkeypatch):
        with jobs.lock:
            jobs.job.update(running=False, finished=False, ok=False, message="")
        # Never launch a browser from a test.
        monkeypatch.setattr(refresh, "do_insider_search", lambda name: None)

    def test_a_name_starts_a_job(self, client: Client):
        status, d = client.post("/api/insider-search", {"name": "Sprott"})
        assert (status, d["started"], d["name"]) == (202, True, "Sprott")

    def test_a_missing_name_is_refused(self, client: Client):
        status, d = client.post("/api/insider-search", {})
        assert status == 400 and d["started"] is False

    def test_a_blank_name_is_refused(self, client: Client):
        # " " would otherwise open a browser and search SEDI for nothing.
        status, d = client.post("/api/insider-search", {"name": "   "})
        assert status == 400 and d["started"] is False

    def test_it_will_not_run_alongside_a_refresh(self, client: Client, monkeypatch):
        release = threading.Event()
        monkeypatch.setattr(refresh, "do_refresh", lambda source: release.wait(timeout=5))
        assert client.post("/api/refresh")[0] == 202
        try:
            status, d = client.post("/api/insider-search", {"name": "Sprott"})
            assert status == 409 and d["started"] is False
        finally:
            release.set()
            with jobs.lock:
                jobs.job.update(running=False)

    def test_the_result_starts_empty_for_a_new_search(self, client: Client):
        refresh.insider_result.update(name="Old", companies=[{"issuer_name": "stale"}])
        client.post("/api/insider-search", {"name": "Sprott"})
        status, d = client.get("/api/insider-search")
        assert status == 200
        assert (d["name"], d["companies"]) == ("Sprott", []), "a new search showed the old result"

    def test_the_result_is_readable_after_the_job_ends(self, client: Client):
        # Served separately from the job status so a reload still finds it.
        refresh.insider_result.update(
            name="Sprott", companies=[{"issuer_name": "West Red Lake", "ticker": "WRLG"}]
        )
        status, d = client.get("/api/insider-search")
        assert status == 200 and d["companies"][0]["ticker"] == "WRLG"


class TestInterviews:
    """The Interviews tab's endpoints. No YouTube, no LLM: only the routing,
    the storage and the two ways an extraction reaches a company's notes."""

    def saved(self, tmp_path, applied=False, **over):
        from insight import interviews

        entry = {
            "video_id": "vid123",
            "url": "https://youtu.be/vid123",
            "title": "Rick Rule on gold",
            "speaker": "Rick Rule",
            "companies": [
                {
                    "name": "ABC Corp",
                    "matched_name": "ABC Corp",
                    "exchange": "TSE",
                    "ticker": "ABC",
                    "on_watchlist": True,
                    "applied": applied,
                    "bullets": ["[Rick Rule] Cheap.", "[Rick Rule] Execution superb."],
                },
                {
                    "name": "New Venture Ltd",
                    "exchange": "TSXV",
                    "ticker": "NEW",
                    "on_watchlist": False,
                    "resolved": True,
                    "applied": False,
                    "bullets": ["[Rick Rule] Worth a look."],
                },
            ],
            **over,
        }
        interviews.save_extraction(entry, tmp_path / "interviews.json")

    def test_the_list_is_empty_before_anything_is_added(self, client):
        status, body = client.get("/api/interviews")
        assert (status, body["videos"], body["queue"]) == (200, [], [])

    def test_it_says_which_engines_can_run_here(self, client, monkeypatch):
        from insight import claude_code

        monkeypatch.setattr(claude_code, "executable", lambda: "")
        engines = client.get("/api/interviews")[1]["engines"]
        assert engines["claude_agent"]["ok"] is False
        assert "not installed" in engines["claude_agent"]["why"]

    @pytest.fixture
    def held(self, monkeypatch):
        """The worker blocks until released, so a test can see the queue."""
        import threading

        gate, seen = threading.Event(), []

        def fake(job):
            seen.append(job["video_id"])
            gate.wait(5)
            with interview_jobs.lock:
                interview_jobs.jobs[:] = [j for j in interview_jobs.jobs if j is not job]

        monkeypatch.setattr(interview_jobs, "read_one", fake)
        monkeypatch.setattr(interview_jobs, "jobs", [])
        yield gate, seen
        gate.set()

    def test_links_queue_up_instead_of_being_refused(self, client, held):
        import time

        gate, seen = held
        a = client.post("/api/interviews", {"url": "https://youtu.be/aaaaaaaaaaa"})
        b = client.post("/api/interviews", {"url": "https://youtu.be/bbbbbbbbbbb"})
        assert (a[0], b[0]) == (202, 202)
        queue = client.get("/api/interviews")[1]["queue"]
        assert [j["video_id"] for j in queue] == ["aaaaaaaaaaa", "bbbbbbbbbbb"]
        gate.set()
        for _ in range(100):  # both are read, one after the other
            if not client.get("/api/interviews")[1]["queue"]:
                break
            time.sleep(0.02)
        assert seen == ["aaaaaaaaaaa", "bbbbbbbbbbb"]

    def test_a_link_keeps_the_engine_it_was_queued_with(self, client, held):
        status, body = client.post(
            "/api/interviews",
            {"url": "https://youtu.be/aaaaaaaaaaa", "engine": "claude_agent", "model": "opus"},
        )
        assert status == 202
        assert (body["job"]["engine"], body["job"]["model"]) == ("claude_agent", "opus")

    def test_an_unknown_engine_is_refused(self, client, held):
        status, _ = client.post(
            "/api/interviews", {"url": "https://youtu.be/aaaaaaaaaaa", "engine": "gpt"}
        )
        assert status == 400

    def test_a_link_is_stored_rebuilt_from_its_id(self, client, held):
        # The pasted text only has to contain an id; as given it could be a
        # javascript: link that the card would render.
        evil = "javascript:fetch('/api/x')//?v=aaaaaaaaaaa"
        status, body = client.post("/api/interviews", {"url": evil})
        assert status == 202
        assert body["job"]["url"] == "https://www.youtube.com/watch?v=aaaaaaaaaaa"

    def test_the_same_link_twice_is_queued_once(self, client, held):
        client.post("/api/interviews", {"url": "https://youtu.be/aaaaaaaaaaa"})
        client.post("/api/interviews", {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"})
        assert len(client.get("/api/interviews")[1]["queue"]) == 1

    def test_a_failed_link_stays_until_dismissed(self, client, monkeypatch):

        monkeypatch.setattr(
            interview_jobs, "jobs", [{"video_id": "ccccccccccc", "state": "failed", "message": "x"}]
        )
        assert client.get("/api/interviews")[1]["queue"][0]["state"] == "failed"
        assert client.delete("/api/interviews?video=ccccccccccc")[0] == 200
        assert client.get("/api/interviews")[1]["queue"] == []

    def test_a_link_that_is_not_a_youtube_video_is_refused(self, client):
        status, body = client.post("/api/interviews", {"url": "https://example.com/x"})
        assert status == 400 and body["started"] is False

    def test_a_saved_run_is_served_back(self, client, tmp_path):
        self.saved(tmp_path)
        status, body = client.get("/api/interviews")
        assert status == 200
        assert [v["video_id"] for v in body["videos"]] == ["vid123"]

    def test_bullets_land_in_the_notes_of_a_followed_company(self, client, tmp_path):
        self.saved(tmp_path)
        assert (
            client.post("/api/interviews/apply", {"video_id": "vid123", "company": "ABC Corp"})[0]
            == 200
        )
        note = client.get("/api/notes")[1]["notes"]["TSE:ABC"]
        assert "[Rick Rule] Cheap." in note and "[Rick Rule] Execution superb." in note

    def test_applying_appends_rather_than_replacing_what_the_user_wrote(self, client, tmp_path):
        # The notes are the user's own writing; an interview is one more voice
        # in them, not the last word.
        self.saved(tmp_path)
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "My own thesis."})
        client.post("/api/interviews/apply", {"video_id": "vid123", "company": "ABC Corp"})
        note = client.get("/api/notes")[1]["notes"]["TSE:ABC"]
        assert note.startswith("My own thesis.") and "[Rick Rule] Cheap." in note

    def test_applying_twice_does_not_duplicate_the_bullets(self, client, tmp_path):
        self.saved(tmp_path)
        for _ in range(2):
            client.post("/api/interviews/apply", {"video_id": "vid123", "company": "ABC Corp"})
        assert client.get("/api/notes")[1]["notes"]["TSE:ABC"].count("[Rick Rule] Cheap.") == 1

    def test_applying_marks_it_so_the_ui_stops_offering(self, client, tmp_path):
        self.saved(tmp_path)
        client.post("/api/interviews/apply", {"video_id": "vid123", "company": "ABC Corp"})
        companies = client.get("/api/interviews")[1]["videos"][0]["companies"]
        assert companies[0]["applied"] is True

    def test_an_unknown_company_is_a_400_not_a_crash(self, client, tmp_path):
        self.saved(tmp_path)
        status, body = client.post(
            "/api/interviews/apply", {"video_id": "vid123", "company": "Nope"}
        )
        assert status == 400 and body["saved"] is False

    def test_adding_a_suggestion_puts_it_on_the_watchlist_with_its_comments(self, client, tmp_path):
        # The two halves are useless apart, so one call does both.
        self.saved(tmp_path)
        status, body = client.post(
            "/api/interviews/add",
            {
                "video_id": "vid123",
                "company": "New Venture Ltd",
                "name": "New Venture Ltd",
                "exchange": "TSXV",
                "ticker": "NEW",
            },
        )
        assert status == 200 and body["added"] is True
        cfg = json.loads((tmp_path / "companies.json").read_text())
        assert "New Venture Ltd" in [c["name"] for c in cfg["companies"]]
        assert "[Rick Rule] Worth a look." in client.get("/api/notes")[1]["notes"]["TSXV:NEW"]

    def test_a_preview_shows_the_note_today_and_the_new_bullets(self, client, tmp_path):
        self.saved(tmp_path)
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "• Mine."})
        status, d = client.post(
            "/api/interviews/preview", {"video_id": "vid123", "company": "ABC Corp"}
        )
        assert status == 200 and (d["exchange"], d["ticker"], d["existing"]) == (
            "TSE",
            "ABC",
            "• Mine.",
        )
        assert d["bullets"] == ["[Rick Rule] Cheap.", "[Rick Rule] Execution superb."]

    def test_a_reviewed_note_replaces_it_and_marks_the_interview(self, client, tmp_path):
        self.saved(tmp_path)
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "• Mine."})
        status, d = client.post(
            "/api/interviews/apply",
            {
                "video_id": "vid123",
                "company": "ABC Corp",
                "text": "• Mine.\n• [Rick Rule] Cheap.",
                "previous": "• Mine.",
            },
        )
        assert (status, d["saved"]) == (200, True)
        assert client.get("/api/notes")[1]["notes"]["TSE:ABC"] == "• Mine.\n• [Rick Rule] Cheap."
        assert client.get("/api/interviews")[1]["videos"][0]["companies"][0]["applied"] is True

    def test_a_reviewed_note_is_refused_if_the_note_changed_meanwhile(self, client, tmp_path):
        self.saved(tmp_path)
        client.post("/api/notes", {"exchange": "TSE", "ticker": "ABC", "text": "• Mine, edited."})
        status, d = client.post(
            "/api/interviews/apply",
            {"video_id": "vid123", "company": "ABC Corp", "text": "• x", "previous": "• Mine."},
        )
        assert status == 400 and d["saved"] is False
        assert client.get("/api/interviews")[1]["videos"][0]["companies"][0]["applied"] is False

    def test_a_suggestion_can_be_added_with_its_reviewed_comments(self, client, tmp_path):
        self.saved(tmp_path)
        body = {
            "video_id": "vid123",
            "company": "New Venture Ltd",
            "name": "New Venture Ltd",
            "exchange": "TSXV",
            "ticker": "NEW",
            "text": "• [Rick Rule] Worth a look, trimmed.",
            "previous": "",
        }
        assert client.post("/api/interviews/add", body)[1]["added"] is True
        note = client.get("/api/notes")[1]["notes"]["TSXV:NEW"]
        assert note == "• [Rick Rule] Worth a look, trimmed."

    def test_an_interview_can_be_forgotten(self, client, tmp_path):
        self.saved(tmp_path)
        assert client.delete("/api/interviews?video=vid123")[0] == 200
        assert client.get("/api/interviews")[1]["videos"] == []

    def test_forgetting_something_that_is_not_there_is_a_404(self, client):
        assert client.delete("/api/interviews?video=nope")[0] == 404


class TestARefreshThatFetchedNothingSaysSo:
    """Failed companies come back with cached records, so counting the results
    reported "Done" for a run that reached the site zero times."""

    results: ClassVar = {"TSE:A": ["r1", "r2"], "TSE:B": ["r3"]}
    targets: ClassVar = [{"ticker": "A"}, {"ticker": "B"}]

    def test_a_stopped_run_is_a_failure_with_its_reason(self):
        ok, msg = refresh.refresh_summary(
            self.results,
            self.targets,
            {
                "fetched": 0,
                "failed": 1,
                "untouched": 1,
                "stopped": "the SEDI browser window was closed",
            },
        )
        assert ok is False
        assert "Stopped after 1 of 2 companies" in msg
        assert "the SEDI browser window was closed" in msg
        assert "Done" not in msg

    def test_all_failed_is_a_failure(self):
        out = {"fetched": 0, "failed": 2, "untouched": 0, "stopped": ""}
        ok, msg = refresh.refresh_summary(self.results, self.targets, out)
        assert ok is False and "Nothing fetched" in msg

    def test_partial_failure_is_done_but_says_how_many(self):
        out = {"fetched": 1, "failed": 1, "untouched": 0, "stopped": ""}
        ok, msg = refresh.refresh_summary(self.results, self.targets, out)
        assert ok is True and "1 failed" in msg

    def test_a_clean_run_reads_as_before(self):
        out = {"fetched": 2, "failed": 0, "untouched": 0, "stopped": ""}
        ok, msg = refresh.refresh_summary(self.results, self.targets, out)
        assert ok is True
        assert msg == "Done — 3 transactions across 2/2 companies."


class TestOneFetchButtonForBothSources:
    """The UI's single Fetch button: SEDI, EDGAR and followed insiders, in one job."""

    @pytest.fixture
    def run(self, tmp_path: Path, monkeypatch):
        from insight import batch, scrape, sedi

        config = tmp_path / "companies.json"
        config.write_text(
            json.dumps(
                {
                    "companies": [
                        {"name": "ABC Corp", "exchange": "TSE", "ticker": "ABC"},
                        {"name": "Apple", "exchange": "NASDAQ", "ticker": "AAPL"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(paths, "config_file", lambda: config)
        monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
        monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
        monkeypatch.setattr(scrape, "write_outputs", lambda *a, **k: None)
        monkeypatch.setattr(refresh, "fire_alarms", lambda: None)
        monkeypatch.setattr(sedi, "SediScraper", lambda **kw: None)
        calls: list[dict] = []

        def fake_scrape_many(targets, **kw):
            source = kw["source"]
            calls.append({"source": source, "tickers": [t["ticker"] for t in targets], **kw})
            out = kw["outcome"]
            out.update(fetched=len(targets), failed=0, cached=0, untouched=0, stopped="")
            if source == "sedi" and self.sedi_stops:
                out.update(fetched=0, failed=1, untouched=0, stopped="SEDI's bot check is down")
            return {}

        monkeypatch.setattr(batch, "scrape_many", fake_scrape_many)
        self.sedi_stops = False

        def fake_people(outcome, *, max_age_hours):
            calls.append({"source": "people", "max_age_hours": max_age_hours})
            outcome.update(fetched=2, failed=0, cached=1, untouched=0, stopped="")
            return ["Eric Sprott", "Frank Giustra", "Ross J. Beaty"]

        monkeypatch.setattr(refresh, "people_phase", fake_people)
        monkeypatch.setattr(refresh, "suggestion_note", lambda: " 4 companies to consider.")

        from insight import edgar

        # Never the real .env: with a contact email in it, this test would reach
        # the live SEC site.
        monkeypatch.setattr(edgar, "contact", lambda *a, **k: self.sec_contact)
        self.sec_contact = ""

        def fake_edgar(targets, outcome, *, force, max_age_hours):
            us = [t for t in targets if edgar.is_us(t)]
            calls.append(
                {
                    "source": "edgar",
                    "tickers": [t["ticker"] for t in us],
                    "force": force,
                    "max_age_hours": max_age_hours,
                }
            )
            outcome.update(fetched=len(us), failed=0, cached=0, untouched=0, stopped="")
            return {}, us

        monkeypatch.setattr(refresh, "edgar_phase", fake_edgar)
        # The 13F step would otherwise reach the live SEC site.
        from insight import stakes

        monkeypatch.setattr(stakes, "refresh", lambda *a, **k: None)

        def go(**kw):
            refresh.do_refresh(source="all", **kw)
            return calls, dict(jobs.job)

        return go

    def test_without_an_sec_contact_the_us_companies_are_skipped(self, run):
        calls, state = run()
        by = {c["source"]: c for c in calls}
        assert set(by) == {"sedi", "people"}
        assert by["sedi"]["tickers"] == ["ABC"], "SEDI is Canada-only"
        assert (
            "SEC EDGAR failed (skipped: add a contact email in Settings, Data sources)"
            in state["message"]
        )
        rows = {p["name"]: p for p in state["phases"]}
        assert rows["SEC EDGAR"]["state"] == "skipped"
        assert rows["SEDI"]["state"] == "done"

    def test_sedi_then_edgar_then_followed_insiders(self, run):
        self.sec_contact = "someone@example.com"
        calls, state = run()
        assert [c["source"] for c in calls] == ["sedi", "edgar", "people"]
        assert {c["source"]: c for c in calls}["edgar"]["tickers"] == ["AAPL"]
        assert "SEC EDGAR: 1 fetched" in state["message"] and state["warn"] is False
        assert [p["name"] for p in state["phases"]] == ["SEDI", "SEC EDGAR", "Followed insiders"]
        assert [p["state"] for p in state["phases"]] == ["done", "done", "done"]

    def test_recent_fetches_are_reused_not_repeated(self, run):
        calls, _state = run()
        for c in calls:
            assert c.get("force", False) is False
            assert c["max_age_hours"] == refresh.FRESH_HOURS

    def test_a_clean_run_reports_every_source(self, run):
        self.sec_contact = "someone@example.com"
        _calls, state = run()
        assert state["ok"] is True and state["warn"] is False
        assert state["message"] == (
            "Done. SEDI: 1 fetched; SEC EDGAR: 1 fetched; "
            "Followed insiders: 2 fetched, 1 already up to date. 4 companies to consider."
        )

    def test_a_sedi_stop_keeps_the_rest_and_says_so(self, run):
        self.sec_contact = "someone@example.com"
        self.sedi_stops = True
        _calls, state = run()
        assert state["ok"] is True, "EDGAR's data is real; the page should reload"
        assert state["warn"] is True, "and the SEDI failure must stay on screen"
        assert "SEDI stopped after 1 of 1: SEDI's bot check is down" in state["message"]
        rows = {p["name"]: p for p in state["phases"]}
        assert rows["SEDI"]["state"] == "failed"
        assert "bot check" in rows["SEDI"]["detail"]

    def test_the_endpoint_accepts_the_combined_source(self, client: Client, monkeypatch):
        got = {}
        # The stub must end the job, or every later test inherits a running one.
        monkeypatch.setattr(
            refresh, "do_refresh", lambda s: (got.update(source=s), jobs.job.update(running=False))
        )
        status, _ = client.post("/api/refresh?source=all")
        assert status == 202
        for _ in range(50):
            if got:
                break
            threading.Event().wait(0.02)
        assert got == {"source": "all"}


class TestABotCheckWaitingOnTheUserIsSaid:
    def test_the_notice_replaces_the_progress_line_and_is_flagged(self):
        jobs.sedi_notice("SEDI needs you: solve the check")
        assert jobs.job["attention"] is True
        assert jobs.job["message"].startswith("SEDI needs you")
        jobs.progress(3, 10, "Next Co")
        assert jobs.job["attention"] is False, "progress resumes unflagged"

    def test_clearing_says_so(self):
        jobs.sedi_notice("")
        assert jobs.job["attention"] is False
        assert "cleared" in jobs.job["message"]


class TestPeoplePhaseOptimizations:
    def test_people_phase_passes_history_and_merges_incremental_finds(
        self, tmp_path: Path, monkeypatch
    ):
        from datetime import UTC, datetime, timedelta

        from insight import finds, notify, paths, sedi
        from insight.models import InsiderTransaction

        cfg_path = tmp_path / "companies.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "companies": [
                        {
                            "name": "West Red Lake Gold Mines",
                            "exchange": "TSXV",
                            "ticker": "WRLG",
                        }
                    ]
                }
            )
        )
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        notify_path = tmp_path / "notify.json"
        notify.save_config(
            notify_path,
            {"alarms": [{"type": "person", "name": "Eric Sprott", "seen": []}]},
        )
        finds_path = tmp_path / "insider_finds.json"
        old_time = (datetime.now(UTC) - timedelta(hours=5)).isoformat(timespec="seconds")
        finds.save(
            finds_path,
            "Eric Sprott",
            {
                "searched_at": old_time,
                "companies": [
                    {
                        "issuer_name": "Older Gold Corp.",
                        "exchange": "TSE",
                        "ticker": "OLD",
                        "txn_count": 3,
                        "latest_date": "2026-01-10",
                        "resolved": True,
                    }
                ],
                "unresolved": ["Unlisted Co."],
            },
        )
        hist_path = tmp_path / "sedi_history.json"
        monkeypatch.setattr(paths, "config_file", lambda: cfg_path)
        monkeypatch.setattr(paths, "data_dir", lambda: data_dir)
        monkeypatch.setattr(paths, "notify_file", lambda: notify_path)
        monkeypatch.setattr(paths, "insider_finds_file", lambda: finds_path)
        monkeypatch.setattr(paths, "sedi_history_file", lambda: hist_path)
        monkeypatch.setattr(paths, "sedi_profile_dir", lambda: tmp_path / "profile")
        monkeypatch.setattr(paths, "sedi_debug_dir", lambda: tmp_path / "debug")
        monkeypatch.setattr(refresh, "edgar_session", lambda: None)

        seen_init: list[dict] = []
        seen_full: list[bool] = []

        class FakeSedi:
            def __init__(self, **kw):
                seen_init.append(kw)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def fetch_insider(self, name, known=(), *, full=False):
                seen_full.append(full)
                return [
                    InsiderTransaction(
                        issuer_name="West Red Lake Gold Mines Ltd.",
                        exchange="",
                        ticker="",
                        insider_name=name,
                        insider_role="10% Holder",
                        transaction_date="2026-10-20",
                        transaction_type="Buy",
                        shares=500,
                        source="sedi",
                    )
                ]

        monkeypatch.setattr(sedi, "SediScraper", FakeSedi)

        from insight import issuers

        monkeypatch.setattr(
            issuers,
            "search_issuers",
            lambda *a, **k: pytest.fail("watchlist match must avoid TradingView"),
        )

        out: dict = {}
        refresh.people_phase(out, max_age_hours=1.0)
        assert out["fetched"] == 1
        assert seen_init[0]["history_path"] == hist_path
        assert seen_full == [False]

        updated = finds.load(finds_path)["Eric Sprott"]
        tickers = {c["ticker"] for c in updated["companies"]}
        assert tickers == {"OLD", "WRLG"}
        assert updated["unresolved"] == ["Unlisted Co."]

    def test_search_insider_keeps_edgar_when_sedi_raises_lookup_error(
        self, tmp_path: Path, monkeypatch
    ):
        from insight import finds, notify, paths
        from insight.models import InsiderTransaction

        cfg_path = tmp_path / "companies.json"
        cfg_path.write_text(json.dumps({"companies": []}))
        finds_path = tmp_path / "insider_finds.json"
        notify_path = tmp_path / "notify.json"
        notify.save_config(notify_path, {"alarms": []})
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(paths, "config_file", lambda: cfg_path)
        monkeypatch.setattr(paths, "data_dir", lambda: data_dir)
        monkeypatch.setattr(paths, "insider_finds_file", lambda: finds_path)
        monkeypatch.setattr(paths, "notify_file", lambda: notify_path)

        class FakeSedi:
            def fetch_insider(self, name, known=(), *, full=False):
                raise LookupError("no match on SEDI")

        class FakeEdgar:
            def fetch_insider(self, name, *, since=None):
                return [
                    InsiderTransaction(
                        issuer_name="Newmont Corp",
                        exchange="NYSE",
                        ticker="NEM",
                        insider_name=name,
                        insider_role="CEO",
                        transaction_date="2026-10-15",
                        transaction_type="Buy",
                        shares=100,
                        source="edgar",
                    )
                ]

        kept, kept_us = refresh.search_insider(FakeSedi(), FakeEdgar(), "Jane Doe", {})
        assert kept == []
        assert len(kept_us) == 1 and kept_us[0].ticker == "NEM"
        assert finds.load(finds_path)["Jane Doe"]["companies"][0]["ticker"] == "NEM"
