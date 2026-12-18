# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Opening a folder that InSight 0.4 left behind: nothing lost, nothing in plain text."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from insight import app, instance, notify, paths, vault
from insight.portfolio import service
from insight.web import server

MAIL, KEY = "invented-mail-pass", "invented-ai-key"

# As 0.4 wrote them.
RECORDS = {
    "notes.json": {"TSE:ABC": "• a note é\n• two"},
    "nicknames.json": {"JANE DOE": "JD"},
    "companies.json": {"companies": [{"name": "ABC Corp", "exchange": "TSE", "ticker": "ABC"}]},
    "settings.json": {"theme": "sage"},
    "notify.json": {
        "email": {"enabled": False, "smtp_host": "smtp.example.com", "username": "me@example.com"},
        "alarms": [{"id": "a1", "type": "person", "name": "Jane Doe", "seen": ["x"]}],
    },
    "data/insider_2026-12-01.json": [{"exchange": "TSE", "ticker": "ABC"}],
}
SECRETS = {
    "notify-secrets.json": {"email_password": MAIL},
    "ai.json": {"providers": {"gemini": {"enabled": True, "key": KEY}}},
}


@pytest.mark.parametrize("synced", [False, True])
def test_a_folder_from_0_4(synced: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local, records = tmp_path / "InSight", tmp_path / ("cloud" if synced else "InSight")
    monkeypatch.setattr(paths, "local_dir", lambda: local)
    for root, kept in ((records, RECORDS), (local, SECRETS)):
        for name, content in kept.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(json.dumps(content), encoding="utf-8")
            (root / name).chmod(0o664)
    if synced:
        (local / "storage.json").write_text(json.dumps({"path": str(records)}), encoding="utf-8")
    monkeypatch.setattr(server.Server, "wait", lambda self: None)

    for start in ("first", "second"):
        monkeypatch.setattr(service, "live", service.Service())  # as a new process has
        assert app.main(["--no-browser"]) == 0
        assert instance._held is not None
        instance._held.close()
        assert notify.password(paths.notify_file()) == MAIL, start
        key = vault.get("ai/gemini")
        assert key and key.reveal() == KEY, start
        for name, content in RECORDS.items():
            assert json.loads((records / name).read_text(encoding="utf-8")) == content, name
        for file in tmp_path.rglob("*"):
            if file.is_file():
                for secret in (MAIL, KEY):
                    assert secret.encode() not in file.read_bytes(), file
        if sys.platform != "win32":
            assert not stat.S_IMODE((records / "notify.json").stat().st_mode) & 0o077
