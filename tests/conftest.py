# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Shared fixtures."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

from moneytor.fx import SnapshotFxProvider

# The user's folders point at a throwaway one before any test imports insight: a
# test that forgets to isolate itself must never reach the real records, the
# per-OS folder or the storage pointer. Linux and Windows; on macOS the folders
# follow Path.home(), which tests patch per test.
_THROWAWAY = Path(tempfile.mkdtemp(prefix="insight-tests-"))
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "LOCALAPPDATA", "APPDATA"):
    os.environ[_var] = str(_THROWAWAY / _var.lower())
# An InSight started by a test gets no keychain at all, rather than the real one.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    shutil.rmtree(_THROWAWAY, ignore_errors=True)


@pytest.fixture(autouse=True)
def _token_counts_stay_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every LLM or Claude Code call is counted on disk; a test's calls must not
    land in the developer's own token_usage.json."""
    from insight import llm

    monkeypatch.setattr(llm, "tokens_file", lambda: tmp_path / "token_usage.json")


class MemoryKeychain(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.kept: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.kept.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.kept[service, username] = password


@pytest.fixture(autouse=True)
def keychain(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> MemoryKeychain:
    """Every test gets an empty vault and a keychain in memory, never the real ones."""
    from insight import vault

    folder = tmp_path_factory.mktemp("vault")
    monkeypatch.setattr(vault, "_file", lambda: folder / "secrets.enc")
    monkeypatch.setattr(vault, "_wrapped_file", lambda: folder / "vault-key.json")
    monkeypatch.setattr(vault, "_keys", {})
    monkeypatch.setattr(vault, "COST", 2**4)  # the real one is slow on purpose
    monkeypatch.setattr(vault, "_revealed", set())
    chain = MemoryKeychain()
    keyring.set_keyring(chain)
    return chain


@pytest.fixture(autouse=True)
def portfolio_folder(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Every test starts with the invented portfolio and no exchange rate to fetch."""
    from insight.portfolio import logins, service
    from moneytor.fx import FxError

    def offline() -> None:
        raise FxError("no network in tests")

    folder = tmp_path_factory.mktemp("portfolio")
    monkeypatch.setattr(service, "folder", lambda: folder)
    monkeypatch.setattr(service, "live", service.Service())
    monkeypatch.setattr(logins, "_unsaved", {})
    monkeypatch.setattr(
        service, "SnapshotFxProvider", lambda rate: SnapshotFxProvider(rate, offline)
    )
    return folder


@pytest.fixture(autouse=True)
def _nobody_signed_in(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> None:
    from insight import auth

    folder = tmp_path_factory.mktemp("auth")
    monkeypatch.setattr(auth, "_file", lambda: folder / "auth.json")
    waits = {True: auth._Wait(), False: auth._Wait()}
    for name, empty in (
        ("_sessions", {}),
        ("_tickets", {}),
        ("_launched", set()),
        ("_waits", waits),
    ):
        monkeypatch.setattr(auth, name, empty)


@pytest.fixture(scope="session")
def server_url() -> Iterator[str]:
    """The real server, once for the whole run: it keeps nothing between requests
    but the job state, and looks every folder up when asked."""
    from insight.web.server import Server

    server = Server()
    assert server.start()
    yield server.url
    server.stop()
