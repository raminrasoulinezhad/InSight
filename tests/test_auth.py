# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Who gets in: sessions, launcher tickets, the passphrase, and every route."""

from __future__ import annotations

import http.client
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

import pytest
from fastapi import FastAPI

from insight import app, auth, instance, paths, vault, window
from insight.web import create_app, peer
from insight.web.security import _OPEN

PASS = "correct horse battery"
REAL_COST = vault.COST  # before conftest lowers it


class Browser:
    """Keeps cookies and follows nothing, so a test sees each answer."""

    def __init__(self, url: str) -> None:
        self.at = urllib.parse.urlsplit(url).netloc
        self.cookies: dict[str, str] = {}
        self.key = ""

    def ask(self, method: str, path: str, body: object = None, **headers: str):
        sent = {
            "X-InSight": "1",
            "Content-Type": "application/json",
            **{k.replace("_", "-"): v for k, v in headers.items()},
        }
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if self.key:
            sent.setdefault("X-InSight-Key", self.key)
        conn = http.client.HTTPConnection(self.at, timeout=10)
        conn.request(method, path, json.dumps(body) if body is not None else None, sent)
        answer = conn.getresponse()
        raw = answer.read()
        for line in answer.headers.get_all("set-cookie") or []:
            name, _, value = line.partition(";")[0].partition("=")
            self.cookies[name] = value
        conn.close()
        is_json = "json" in (answer.getheader("content-type") or "")
        said = json.loads(raw) if is_json else raw.decode(errors="replace")
        kept = said.get("key") if is_json else re.search(r'data-key="([^"]+)"', said)
        if kept:
            self.key = kept if isinstance(kept, str) else kept[1]
        return answer, said

    def inside(self) -> bool:
        return self.ask("GET", "/api/security")[0].status == 200


@pytest.fixture
def browser_(server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Browser:
    for name in ("notify_file", "ai_file"):
        monkeypatch.setattr(paths, name, lambda name=name: tmp_path / f"{name}.json")
    return Browser(server_url)


def forget_wrong_tries() -> None:
    for wait in auth._waits.values():
        wait.until = 0.0


def from_icon(b: Browser) -> None:
    b.ask("GET", f"/?ticket={auth.new_ticket()}")


# ---- every route ---------------------------------------------------------------


def _routes() -> list[tuple[str, str]]:
    inner = create_app()._app  # type: ignore[attr-defined]
    assert isinstance(inner, FastAPI)
    found = [
        (method.upper(), path)
        for path, methods in inner.openapi()["paths"].items()
        for method in methods
    ]
    assert len(found) > 40, "the route table moved; this test no longer sees it"
    return found


def test_every_route_but_the_few_open_ones_needs_a_session(browser_: Browser):
    for method, path in _routes():
        if path in _OPEN or path in ("/css/{name}", "/js/{name}"):
            continue
        assert browser_.ask(method, path)[0].status == 401, f"{method} {path}"


def test_the_open_list_is_only_what_signing_in_needs():
    api = {p for p in _OPEN if p.startswith("/api/")}
    assert api == {"/api/ping", "/api/login", "/api/ticket"}


def test_an_unknown_address_says_nothing_to_a_stranger(browser_: Browser):
    assert browser_.ask("GET", "/api/nothing")[0].status == 401
    assert browser_.ask("GET", "//api/notes")[0].status == 401


@pytest.mark.parametrize("path", ["/api/lock", "/api/login", "/api/notes"])
def test_a_change_must_say_where_it_came_from(browser_: Browser, path: str):
    from_icon(browser_)
    assert browser_.ask("POST", path, {}, X_InSight="")[0].status == 403
    other = {"Origin": "http://127.0.0.1:1"}  # another program's page on this computer
    assert browser_.ask("POST", path, {}, **other)[0].status == 403


# ---- opening from the icon -------------------------------------------------------


def test_the_icon_opens_it_once_per_ticket(browser_: Browser, server_url: str):
    ticket = auth.new_ticket()
    answer, _ = browser_.ask("GET", f"/?ticket={ticket}")
    for cookie in answer.headers.get_all("set-cookie"):
        assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    assert browser_.inside()
    late = Browser(server_url)
    late.ask("GET", f"/?ticket={ticket}")
    assert not late.inside()


def test_a_made_up_ticket_learns_nothing(browser_: Browser, tmp_path: Path, monkeypatch):
    saved = tmp_path / "settings.json"
    saved.write_text('{"theme": "light", "sec_contact": "me@example.com"}', encoding="utf-8")
    monkeypatch.setattr(paths, "settings_file", lambda: saved)
    page = browser_.ask("GET", "/?ticket=guess")[1]
    assert "light" not in page and "example.com" not in page
    page = browser_.ask("GET", f"/?ticket={auth.new_ticket()}")[1]
    assert "light" in page and "example.com" not in page


def test_a_ticket_goes_stale(monkeypatch: pytest.MonkeyPatch):
    ticket = auth.new_ticket()
    later = time.monotonic() + auth.TICKET_SECONDS + 1
    monkeypatch.setattr(auth.time, "monotonic", lambda: later)
    assert auth.redeem(ticket) is None


def test_only_the_launcher_gets_tickets(browser_: Browser):
    assert browser_.ask("POST", "/api/ticket")[0].status == 403
    assert browser_.ask("POST", "/api/ticket", X_InSight_Control="guess")[0].status == 403
    answer, body = browser_.ask("POST", "/api/ticket", X_InSight_Control=auth.control)
    assert answer.status == 200
    assert auth.redeem(body["ticket"])


def test_a_second_launch_gets_in(server_url: str, browser_: Browser):
    running = instance.Running(server_url, "x", auth.control)
    browser_.ask("GET", running.entry().removeprefix(server_url.rstrip("/")))
    assert browser_.inside()
    assert auth.control not in running.entry()
    assert instance.Running(server_url, "x", "wrong").entry() == server_url


def test_a_stranger_sees_the_sign_in_page_and_no_app(browser_: Browser):
    page = browser_.ask("GET", "/")[1]
    assert "signin.js" in page and "main.js" not in page
    from_icon(browser_)
    assert "main.js" in browser_.ask("GET", "/")[1]


# ---- the passphrase ---------------------------------------------------------------


def test_setting_it_asks_from_then_on(browser_: Browser, server_url: str):
    from_icon(browser_)
    other = Browser(server_url)
    from_icon(other)
    url = "/api/security/passphrase"
    assert browser_.ask("POST", url, {"new": "short"})[0].status == 403
    answer, body = browser_.ask("POST", url, {"new": PASS})
    assert answer.status == 200 and len(body["recovery"]) > 50
    assert browser_.inside() and not other.inside()

    from_icon(other)
    assert not other.inside()
    assert other.ask("POST", "/api/login", {"passphrase": "wrong one"})[0].status == 403
    forget_wrong_tries()
    assert other.ask("POST", "/api/login", {"passphrase": PASS})[0].status == 200
    assert other.inside()

    assert PASS not in auth._file().read_text(encoding="utf-8")
    if sys.platform != "win32":
        assert auth._file().stat().st_mode & 0o777 == 0o600


def test_changing_it_needs_the_current_one(browser_: Browser):
    auth.save_passphrase(PASS)
    browser_.ask("POST", "/api/login", {"passphrase": PASS})
    body = {"current": "wrong one", "new": "another long one"}
    assert browser_.ask("POST", "/api/security/passphrase", body)[0].status == 403
    forget_wrong_tries()
    answer, said = browser_.ask("POST", "/api/security/passphrase", {**body, "current": PASS})
    assert answer.status == 200 and said["recovery"] == ""
    auth.check("another long one")


def test_not_asking_at_open_is_a_choice_that_needs_the_passphrase(browser_: Browser):
    auth.save_passphrase(PASS)
    browser_.ask("POST", "/api/login", {"passphrase": PASS})
    url = "/api/security/ask"
    assert browser_.ask("POST", url, {"ask": False, "passphrase": "no"})[0].status == 403
    forget_wrong_tries()
    assert browser_.ask("POST", url, {"ask": False, "passphrase": PASS})[0].status == 200
    entry = auth.redeem(auth.new_ticket())
    assert entry and entry.session


def test_lock_now_ends_every_session(browser_: Browser, server_url: str):
    other = Browser(server_url)
    for b in (browser_, other):
        from_icon(b)
    waiting = auth.new_ticket()
    assert browser_.ask("POST", "/api/lock")[0].status == 200
    assert not browser_.inside() and not other.inside()
    assert auth.redeem(waiting) is None


def test_wrong_tries_wait_longer_up_to_a_minute(monkeypatch: pytest.MonkeyPatch):
    auth.save_passphrase(PASS)
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    waits = []
    for _ in range(9):
        with pytest.raises(auth.WrongPassphrase, match="not the passphrase"):
            auth.check("wrong one")
        waits.append(auth._waits[False].until - now[0])
        with pytest.raises(auth.WrongPassphrase, match="Wait"):
            auth.check(PASS)  # even the right one waits
        now[0] = auth._waits[False].until
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    auth.check(PASS)
    assert auth._waits[False].failures == 0


def test_a_session_ends_after_twelve_idle_hours(monkeypatch: pytest.MonkeyPatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    token = auth.new_session()
    now[0] += auth.IDLE_SECONDS - 1
    assert auth.valid(*token)
    now[0] += auth.IDLE_SECONDS - 1
    assert auth.valid(*token), "using it starts the count again"
    now[0] += auth.IDLE_SECONDS + 1
    assert not auth.valid(*token)


def test_a_damaged_passphrase_file_keeps_everyone_out():
    auth.save_passphrase(PASS)
    auth.set_ask(False)
    token = auth.new_session()
    for text in ("", "{}", "[]", '{"salt": "zz", "hash": "", "ask": true}'):
        auth._file().write_text(text, encoding="utf-8")
        assert not auth.valid(*token)
        entry = auth.redeem(auth.new_ticket())
        assert entry and entry.session is None
        with pytest.raises(auth.WrongPassphrase):
            auth.sign_in(PASS)
    auth._file().write_bytes(b"\xff\xfe not text")
    assert auth.has_passphrase()
    auth.save_passphrase("a new long one")  # what --reset-passphrase does
    auth.check("a new long one")


def test_a_session_does_not_last_forever_however_much_it_is_used(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    mine = auth.new_session()
    for _ in range(auth.MAX_AGE_SECONDS // 3600):
        now[0] += 3600
        assert auth.valid(*mine)
    now[0] += 1
    assert not auth.valid(*mine)


def test_a_page_left_open_does_not_keep_itself_signed_in(browser_: Browser):
    from_icon(browser_)
    (held,) = auth._sessions.values()
    held.used -= 100
    before = held.used
    assert browser_.ask("GET", "/api/session", X_InSight_Poll="1")[0].status == 200
    assert held.used == before
    assert browser_.ask("GET", "/api/session")[0].status == 200
    assert held.used > before


def test_the_cookie_alone_opens_nothing(browser_: Browser, server_url: str):
    # The browser sends it to every port here, so another program's page can have it.
    from_icon(browser_)
    thief = Browser(server_url)
    thief.cookies = dict(browser_.cookies)
    assert not thief.inside()
    thief.key = "guess"
    assert not thief.inside()
    assert browser_.inside()


def test_a_stranger_guessing_does_not_hold_up_the_owners_window(browser_: Browser, server_url):
    auth.save_passphrase(PASS)
    from_icon(browser_)  # asks for the passphrase, but knows the owner opened it
    stranger = Browser(server_url)
    for _ in range(3):
        stranger.ask("POST", "/api/login", {"passphrase": "wrong one"})
    assert "Wait" in stranger.ask("POST", "/api/login", {"passphrase": PASS})[1]["msg"]
    assert browser_.ask("POST", "/api/login", {"passphrase": PASS})[0].status == 200


@pytest.mark.parametrize("meanwhile", [auth.end_sessions, lambda: auth.save_passphrase(PASS)])
def test_a_login_on_its_way_does_not_outlive_a_lock(monkeypatch, meanwhile):
    auth.save_passphrase(PASS)
    monkeypatch.setattr(vault, "unlock", lambda _: None)
    real = auth.check

    def slow(*args, **kwargs):
        stamp = real(*args, **kwargs)
        meanwhile()
        return stamp

    monkeypatch.setattr(auth, "check", slow)
    with pytest.raises(auth.WrongPassphrase, match="locked meanwhile"):
        auth.sign_in(PASS)


def test_a_passphrase_change_cut_short_leaves_the_old_one_working(monkeypatch):
    import keyring
    from keyring.backends.fail import Keyring

    keyring.set_keyring(Keyring())
    auth.save_passphrase(PASS)
    vault.put("a", "first-secret")
    with monkeypatch.context() as broken:
        broken.setattr(auth, "_write", lambda _: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            auth.save_passphrase("a new long one")
    vault._keys.clear()
    auth.sign_in(PASS)
    secret = vault.get("a")
    assert secret and secret.reveal() == "first-secret"

    auth.save_passphrase("a new long one")  # and trying again works
    vault._keys.clear()
    auth.sign_in("a new long one")
    assert vault.get("a")
    with pytest.raises(vault.VaultLocked):  # the old one no longer opens anything
        vault.unlock(PASS)


def test_guessing_a_passphrase_is_slow():
    assert REAL_COST >= 2**17
    auth.save_passphrase(PASS)
    assert json.loads(auth._file().read_text(encoding="utf-8"))["n"] == vault.COST


def test_the_first_passphrase_is_not_saved_without_its_recovery_key(browser_: Browser, keychain):
    vault.put("a", "first-secret")
    vault._keys.clear()
    keychain.kept.clear()
    from_icon(browser_)
    answer, _ = browser_.ask("POST", "/api/security/passphrase", {"new": PASS})
    assert answer.status == 403
    assert not auth.has_passphrase() and browser_.inside()


# ---- other users and programs on this computer ---------------------------------------


@pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="only Linux says who connects")
def test_another_user_is_refused_before_anything_else(browser_: Browser, monkeypatch):
    from_icon(browser_)
    assert browser_.inside()
    me = peer.os.getuid()
    monkeypatch.setattr(peer.os, "getuid", lambda: me + 1)
    for path in ("/", "/api/ping", "/api/security"):
        assert browser_.ask("GET", path)[0].status == 403


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such table")
def test_a_connection_the_kernel_does_not_list_is_refused(monkeypatch, tmp_path: Path):
    tables = (tmp_path / "tcp", tmp_path / "tcp6")
    monkeypatch.setattr(peer, "_TABLES", tables)
    client, server = ("127.0.0.1", 4000), ("127.0.0.1", 8765)
    assert not peer.is_someone_else(client, server)  # no such table on this system
    tables[0].write_text("header\n")
    assert peer.is_someone_else(client, server)


def test_a_page_on_another_port_can_load_nothing(browser_: Browser):
    from_icon(browser_)
    other = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"}
    assert browser_.ask("GET", "/icon.png", **other)[0].status == 403
    answer, _ = browser_.ask("GET", "/", **{**other, "Sec-Fetch-Mode": "navigate"})
    assert answer.status == 200  # a link here is fine
    assert answer.getheader("cross-origin-resource-policy") == "same-origin"
    assert "frame-ancestors 'none'" in answer.getheader("content-security-policy")


def test_on_a_mac_the_ticket_stays_off_the_command_line(monkeypatch, tmp_path: Path):
    url = "http://127.0.0.1:8765/?ticket=abc"
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    monkeypatch.setattr(window.sys, "platform", "linux")
    assert window.doorway(url) == url
    monkeypatch.setattr(window.sys, "platform", "darwin")
    started: list[list[str]] = []
    monkeypatch.setattr(window.subprocess, "Popen", lambda cmd, **_: started.append(cmd))
    window.open_app_window("chrome", url)
    assert not any("ticket=" in part for part in started[0])
    assert url in (tmp_path / "open.html").read_text(encoding="utf-8")


# ---- from a terminal ----------------------------------------------------------------


def _type(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    left = list(answers)
    monkeypatch.setattr(app.getpass, "getpass", lambda _: left.pop(0))


def test_a_forgotten_passphrase_is_replaced_in_a_terminal(monkeypatch: pytest.MonkeyPatch):
    auth.save_passphrase(PASS)
    vault.put("a", "first-secret")
    token = auth.new_session()
    _type(monkeypatch, "a new long one", "a new long one")
    assert app.main(["--reset-passphrase"]) == 0
    auth.check("a new long one")
    mine = auth.new_session()  # in a server still running with the old one
    auth._sessions[auth._digest(mine.cookie)].stamp = "old salt"
    assert not auth.valid(*mine)
    assert not auth.valid(*token)
    secret = vault.get("a")
    assert secret and secret.reveal() == "first-secret"


def test_without_a_keychain_the_reset_needs_the_recovery_key(monkeypatch: pytest.MonkeyPatch):
    import keyring
    from keyring.backends.fail import Keyring

    keyring.set_keyring(Keyring())
    auth.save_passphrase(PASS)
    vault.put("a", "first-secret")
    recovery = vault.recovery_key()
    vault._keys.clear()
    _type(monkeypatch, recovery, "a new long one", "a new long one")
    assert app.main(["--reset-passphrase"]) == 0
    vault._keys.clear()
    auth.sign_in("a new long one")
    secret = vault.get("a")
    assert secret and secret.reveal() == "first-secret"


def test_two_different_new_ones_change_nothing(monkeypatch: pytest.MonkeyPatch, capsys):
    _type(monkeypatch, "a new long one", "a new long typo")
    assert app.main(["--reset-passphrase"]) == 1
    assert not auth.has_passphrase()


def test_there_is_no_way_to_serve_other_computers(capsys):
    with pytest.raises(SystemExit):
        app.main(["--host", "0.0.0.0"])
