# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""One running InSight per user (insight/instance.py), with real processes.

Every process here gets its own throwaway app folder through the environment, so
none of them can meet the InSight the developer has open.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from insight import __version__, app, files, instance, paths, profiles
from insight.web.server import Server


def _until(check: Callable[[], Any], timeout: float = 20.0) -> Any:
    """The first truthy answer, or the last one when time runs out."""
    deadline = time.monotonic() + timeout
    while not (got := check()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return got


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Launcher:
    """Starts InSight the way a click does, in one throwaway home."""

    def __init__(self, home: Path) -> None:
        self.env = {
            **os.environ,
            "HOME": str(home),
            "XDG_DATA_HOME": str(home),
            "LOCALAPPDATA": str(home),
        }
        mac = home / "Library" / "Application Support"
        self.local = (mac if sys.platform == "darwin" else home) / "InSight"
        self.started: list[subprocess.Popen[str]] = []
        self.port = _free_port()

    def start(self, *args: str) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, "-m", "insight.app", "--port", str(self.port), *args],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.started.append(proc)
        return proc

    def url(self) -> str:
        """Where the running server says it is, once it has said so."""
        card = self.local / "server.json"
        assert _until(card.exists), "no server came up"
        return str(json.loads(card.read_text(encoding="utf-8"))["url"])

    def running(self) -> list[subprocess.Popen[str]]:
        return [p for p in self.started if p.poll() is None]


@pytest.fixture
def launcher(tmp_path: Path) -> Iterator[Launcher]:
    made = Launcher(tmp_path)
    yield made
    for proc in made.running():
        proc.kill()
    for proc in made.started:
        proc.communicate()


class TestTwoLaunches:
    def test_the_second_hands_over_to_the_first(self, launcher: Launcher):
        first = launcher.start("--no-browser")
        url = launcher.url()
        before = instance.ping(url)
        second = launcher.start("--no-browser", "--port", "1")
        out, _ = second.communicate(timeout=20)
        assert second.returncode == 0
        assert url in out
        assert first.poll() is None
        assert before is not None and instance.ping(url) == before

    def test_two_at_the_same_instant_make_one_server(self, launcher: Launcher):
        launcher.start("--no-browser")
        launcher.start("--no-browser")
        _until(lambda: len(launcher.running()) == 1)
        (gone,) = [p for p in launcher.started if p not in launcher.running()]
        assert gone.returncode == 0
        assert instance.ping(launcher.url()) is not None

    def test_a_crash_does_not_block_the_next_launch(self, launcher: Launcher):
        first = launcher.start("--no-browser")
        before = instance.ping(launcher.url())
        assert before is not None
        first.kill()
        first.wait()
        launcher.start("--no-browser")

        def answers() -> bool:  # by pid: on Windows `python` starts the real one
            running = instance.ping(launcher.url())
            return running is not None and running["pid"] != before["pid"]

        assert _until(answers)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    return tmp_path


class TestClaim:
    @pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a program at once")
    @pytest.mark.parametrize("first", ["SIGTERM", "SIGINT", "SIGHUP", "SIGTERM SIGHUP"])
    def test_closing_lets_a_broker_login_finish(self, launcher: Launcher, first: str):
        # Logging out (which can send two together), Ctrl+C, closing the terminal; then
        # more, from someone in a hurry. Nobody reads what it prints any more.
        saved = launcher.local / "saved"
        program = f"""
import pathlib, threading, time
from insight import app
from insight.portfolio import service
began = threading.Event()
def sign_in():
    with service.live._signing_in:
        began.set()
        while not service.live._stopping:
            time.sleep(0.01)
        time.sleep(1.5)
        pathlib.Path({str(saved)!r}).write_text("token")
threading.Thread(target=sign_in, daemon=True).start()
began.wait()
raise SystemExit(app.main(["--no-browser"]))
"""
        heard, said = os.pipe()
        proc = subprocess.Popen([sys.executable, "-c", program], env=launcher.env, stdout=said)
        os.close(said)
        launcher.started.append(proc)
        assert _until(lambda: instance.ping(launcher.url()))
        os.close(heard)
        for name in first.split():
            proc.send_signal(getattr(signal, name))
        assert _until(lambda: not (launcher.local / "server.json").exists())
        for again in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            proc.send_signal(again)
            time.sleep(0.1)
        proc.wait(20)
        assert saved.read_text() == "token"

    def test_a_copy_that_never_answers_is_reported(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ):
        monkeypatch.setattr(instance, "WAIT_SECONDS", 0.3)
        lock = instance.claim()
        instance.publish(f"http://127.0.0.1:{_free_port()}/")
        assert app.main(["--no-browser"]) == 1
        assert "not answering" in capsys.readouterr().err
        assert not isinstance(lock, instance.Running) and lock is not None
        lock.close()

    def test_the_lock_outlives_main(self, home: Path, monkeypatch: pytest.MonkeyPatch):
        """A fetch's worker threads can still be writing after main returns."""
        monkeypatch.setattr(app, "_serve", lambda args: 0)
        assert app.main(["--no-browser"]) == 0
        assert files.try_lock(home / "instance.lock") is None
        assert instance._held is not None
        instance._held.close()

    def test_a_second_copy_never_touches_the_records(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        running = instance.Running("http://127.0.0.1:9/", __version__)
        monkeypatch.setattr(instance, "claim", lambda: running)
        monkeypatch.setattr(app.storage, "resume", lambda: pytest.fail("touched the records"))
        assert app.main(["--no-browser"]) == 0

    def test_a_card_left_by_a_crash_is_cleared(self, home: Path):
        instance.publish("http://127.0.0.1:9/")
        lock = instance.claim()
        assert not isinstance(lock, instance.Running) and lock is not None
        assert not (home / "server.json").exists()
        lock.close()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
    def test_the_card_is_private(self, home: Path):
        instance.publish("http://127.0.0.1:9/")
        assert (home / "server.json").stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("text", ["", "[]", "{}", '{"url": "http://127.0.0.1:9/"}'])
    def test_a_damaged_card_is_not_an_address(self, home: Path, text: str):
        (home / "server.json").write_text(text, encoding="utf-8")
        assert instance.find_running() is None


def test_an_older_server_is_opened_with_a_note(home: Path, monkeypatch: pytest.MonkeyPatch):
    opened: list[str] = []
    monkeypatch.setattr(app.webbrowser, "open", opened.append)
    monkeypatch.setattr(app.window, "doorway", lambda url: url)
    for version in ("0.0.1", __version__):
        running = instance.Running("http://127.0.0.1:9/", version)
        monkeypatch.setattr(instance, "claim", lambda running=running: running)
        assert app.main([]) == 0
    assert opened == ["http://127.0.0.1:9/?updated=1", "http://127.0.0.1:9/"]


def test_each_start_has_an_address_of_its_own(monkeypatch: pytest.MonkeyPatch):
    # A service worker another program left in the browser for a fixed address would
    # sit between the page and InSight, and read the session.
    asked: list[int] = []
    monkeypatch.setattr(instance, "claim", lambda: object())
    monkeypatch.setattr(app, "_serve", lambda args: asked.append(args.port) or 0)
    assert app.main([]) == 0
    assert asked == [0]
    first, second = Server(asked[0]), Server(asked[0])
    try:
        assert first.url != second.url
    finally:
        first._sock.close()
        second._sock.close()


def test_a_busy_port_is_never_shared():
    """On Windows, address reuse would let two servers hold one port."""
    first, second = Server(), None
    try:
        port = int(first.url.rstrip("/").rpartition(":")[2])
        second = Server(port=port)
        assert second.url != first.url
    finally:
        first._sock.close()
        if second:
            second._sock.close()


@pytest.mark.skipif(
    not (sys.platform == "linux" and shutil.which("google-chrome")),
    reason="needs Google Chrome on Linux",
)
class TestRealWindows:
    """The gray window itself: a page whose server is gone."""

    @pytest.fixture
    def debug_port(self, launcher: Launcher, tmp_path: Path) -> Iterator[int]:
        port = _free_port()
        wrapper = tmp_path / "bin" / "google-chrome"
        wrapper.parent.mkdir()
        wrapper.write_text(
            f"#!/bin/sh\nexec {shutil.which('google-chrome')} --ozone-platform=headless "
            f'--remote-debugging-port={port} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        launcher.env["PATH"] = f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}"
        yield port
        self._quit_chrome(launcher)

    @staticmethod
    def _quit_chrome(launcher: Launcher) -> None:
        """Ends only the Chrome holding this test's own profile."""
        profile = launcher.local / "chrome-profile"
        if profiles.in_use(profile):
            os.kill(int(os.readlink(profile / "SingletonLock").rpartition("-")[2]), 15)
            _until(lambda: not profiles.in_use(profile))

    @staticmethod
    def _windows(port: int) -> list[str]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
                return [p["url"] for p in json.load(r) if p["type"] == "page"]
        except OSError:
            return []

    def _assert_windows_work(self, port: int, count: int) -> None:
        assert _until(lambda: len(self._windows(port)) == count), self._windows(port)
        time.sleep(1.5)  # long enough for a server that is about to stop
        for url in self._windows(port):
            with urllib.request.urlopen(url, timeout=2) as r:
                assert r.status == 200

    def test_both_windows_have_a_live_server(self, launcher: Launcher, debug_port: int):
        first = launcher.start("--window")
        assert _until(lambda: len(self._windows(debug_port)) == 1)
        second = launcher.start("--window")
        self._assert_windows_work(debug_port, 2)
        assert second.wait(timeout=20) == 0
        assert first.poll() is None
        self._quit_chrome(launcher)
        assert first.wait(timeout=20) == 0
        assert not (launcher.local / "server.json").exists()

    def test_a_window_that_outlived_a_crash_does_not_stop_the_next_server(
        self, launcher: Launcher, debug_port: int
    ):
        """The new window joins the old Chrome, so the one just started exits at once."""
        first = launcher.start("--window")
        assert _until(lambda: len(self._windows(debug_port)) == 1)
        first.kill()
        first.wait()
        second = launcher.start("--window")
        self._assert_windows_work(debug_port, 2)
        assert second.poll() is None
        self._quit_chrome(launcher)
        assert second.wait(timeout=20) == 0
