# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""One way to write a file (insight/files.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from insight import app, files, paths, web

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_a_crash_mid_write_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "notes.json"
    files.write_json(path, {"old": 1})

    def pull_the_plug(_fd: int) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(files.os, "fsync", pull_the_plug)
    with pytest.raises(OSError, match="disk gone"):
        files.write_json(path, {"new": 2})
    assert path.read_text(encoding="utf-8") == '{"old": 1}\n'
    assert [p.name for p in tmp_path.iterdir()] == ["notes.json"], "no temp file left behind"


def test_a_reader_never_sees_half_a_file(tmp_path: Path):
    path = tmp_path / "big.json"
    texts = {"a" * 300_000, "b" * 300_000}
    files.write_text(path, "a" * 300_000)
    stop = threading.Event()

    def write() -> None:
        while not stop.is_set():
            for text in texts:
                files.write_text(path, text)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert all(files.read_text(path) in texts for _ in range(200))
    finally:
        stop.set()
        writer.join()


@posix
def test_new_files_and_logs_are_private_whatever_the_umask(tmp_path: Path):
    before = os.umask(0o002)
    try:
        files.write_json(tmp_path / "a.json", {})
        files.append(tmp_path / "a.log", "line\n")
    finally:
        os.umask(before)
    assert mode(tmp_path / "a.json") == mode(tmp_path / "a.log") == 0o600


@posix
def test_an_older_install_is_tightened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Made 0775 and 0664 by versions before 0.5; found at the next start."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    home = tmp_path / "InSight"
    home.mkdir()
    home.chmod(0o775)
    (home / "companies.json").write_text('{"companies": []}', encoding="utf-8")
    (home / "companies.json").chmod(0o664)
    monkeypatch.setattr(app.Server, "start", lambda self: False)
    assert app.main(["--no-browser"]) == 1
    assert paths.local_dir() == home and mode(home) == 0o700
    assert mode(home / "companies.json") == 0o600


def test_a_lock_is_free_again_when_its_holder_dies(tmp_path: Path):
    path = tmp_path / "x.lock"
    code = f"""
import sys
from pathlib import Path
from insight import files
held = files.try_lock(Path({str(path)!r}))
print("held", flush=True)
sys.stdin.read()
"""
    holder = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert holder.stdout is not None and holder.stdout.readline() == "held\n"
    assert files.try_lock(path) is None
    holder.kill()
    holder.communicate()
    lock = files.try_lock(path)
    assert lock is not None
    lock.close()


def test_nothing_writes_a_record_in_place():
    """Only files.py may open a file to write it; these few are not records."""
    allowed = {
        "files.py": 99,
        "autostart.py": 1,  # the login entry, in a folder of the desktop's own
        "interviews.py": 3,  # the dry run's report, and the agent's temp folder
        "sedi.py": 2,  # saved report pages, rewritten by the next fetch
        "storage.py": 1,  # the checked copy of a move, through its own temp name
    }
    root = Path(web.__file__).parent.parent
    for source in root.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        writes = text.count(".write_text(") - text.count("files.write_text(")
        writes += text.count('open("w') + text.count('open("a')
        assert writes <= allowed.get(source.name, 0), source.name


@posix
def test_a_file_that_cannot_be_opened_is_not_read_as_empty(tmp_path: Path):
    """The caller would save its one change over everything in it."""
    if os.geteuid() == 0:
        pytest.skip("root opens anything")
    path = tmp_path / "notes.json"
    files.write_json(path, {"TSE:ABC": "keep"})
    path.chmod(0)
    with pytest.raises(PermissionError):
        paths.read_json(path)
