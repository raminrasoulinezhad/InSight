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

import pytest

# The user's folders point at a throwaway one before any test imports insight: a
# test that forgets to isolate itself must never reach the real records, the
# per-OS folder or the storage pointer. Linux and Windows; on macOS the folders
# follow Path.home(), which tests patch per test.
_THROWAWAY = Path(tempfile.mkdtemp(prefix="insight-tests-"))
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "LOCALAPPDATA", "APPDATA"):
    os.environ[_var] = str(_THROWAWAY / _var.lower())


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    shutil.rmtree(_THROWAWAY, ignore_errors=True)


@pytest.fixture(autouse=True)
def _token_counts_stay_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every LLM or Claude Code call is counted on disk; a test's calls must not
    land in the developer's own token_usage.json."""
    from insight import llm

    monkeypatch.setattr(llm, "tokens_file", lambda: tmp_path / "token_usage.json")


@pytest.fixture(scope="session")
def server_url() -> Iterator[str]:
    """The real server, once for the whole run: it keeps nothing between requests
    but the job state, and looks every folder up when asked."""
    from insight.web.server import Server

    server = Server()
    assert server.start()
    yield server.url
    server.stop()
