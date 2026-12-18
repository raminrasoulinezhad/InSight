# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Moving the records folder.

The pointer stays in the per-OS folder. Originals are removed only after the
copy checks out, and a crash before that switch leaves them in place.
"""

from __future__ import annotations

import errno
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from insight import paths, storage


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    return tmp_path


def _seed() -> Path:
    root = paths.local_dir()
    (root / "companies.json").write_text('{"companies":[{"ticker":"ABX"}]}', encoding="utf-8")
    (root / "notes.json").write_text("secret-note", encoding="utf-8")
    os.chmod(root / "notes.json", 0o600)
    (root / "data").mkdir()
    (root / "data" / "store.json").write_text('{"version":1}\n', encoding="utf-8")
    (root / "cache" / "edgar").mkdir(parents=True)
    (root / "cache" / "edgar" / "a.xml").write_bytes(b"<form4>")
    (root / "sedi-pages").mkdir()
    (root / "chrome-profile").mkdir()
    (root / "chrome-profile" / "Cookies").write_bytes(b"cookie")
    (root / "sedi-profile").mkdir()
    (root / "sedi-debug").mkdir()
    (root / "sedi-debug" / "wall.html").write_text("debug", encoding="utf-8")
    return root


def _mega(home: Path) -> Path:
    dest = home / "MEGA" / "Apps" / "InSight"
    dest.parent.mkdir(parents=True)
    return dest


def test_records_move_profiles_stay_and_a_backup_remains(home: Path) -> None:
    root = _seed()
    dest = _mega(home)

    result = storage.relocate(dest)

    assert result["ok"] is True
    assert paths.read_storage_root() == dest.resolve()
    assert paths.app_dir() == dest.resolve()
    assert (dest / "notes.json").read_text(encoding="utf-8") == "secret-note"
    if os.name == "posix":
        assert (dest / "notes.json").stat().st_mode & 0o777 == 0o600
    assert (dest / "data" / "store.json").read_text(encoding="utf-8") == '{"version":1}\n'
    assert (dest / "cache" / "edgar" / "a.xml").read_bytes() == b"<form4>"
    assert not (dest / "chrome-profile").exists()
    assert not (dest / "sedi-profile").exists()
    assert not (dest / "sedi-debug").exists()
    assert not (dest / ".insight-transfer.json").exists()
    for name in ("notes.json", "companies.json", "data", "cache", "sedi-pages"):
        assert not (root / name).exists(), name
    assert (root / "chrome-profile" / "Cookies").read_bytes() == b"cookie"
    assert (root / "sedi-debug" / "wall.html").read_text(encoding="utf-8") == "debug"
    backup = Path(result["backup"])
    assert (backup / "notes.json").read_text(encoding="utf-8") == "secret-note"
    manifest = json.loads((backup / "MANIFEST.json").read_text(encoding="utf-8"))
    assert (backup / "BACKUP_OK").is_file()
    assert any(row["path"] == "cache/edgar/a.xml" for row in manifest["files"])

    storage.relocate(None)

    assert paths.read_storage_root() is None
    assert (root / "notes.json").read_text(encoding="utf-8") == "secret-note"
    assert not (dest / "notes.json").exists()
    assert (root / "chrome-profile" / "Cookies").read_bytes() == b"cookie"


def test_a_failed_copy_does_not_switch_and_a_retry_finishes(home: Path, monkeypatch) -> None:
    root = _seed()
    dest = _mega(home)
    real = storage._place_file
    calls = {"n": 0}

    def boom(src: Path, target: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(src, target)

    monkeypatch.setattr(storage, "_place_file", boom)
    with pytest.raises(storage.StorageError, match="Nothing was switched"):
        storage.relocate(dest)

    assert paths.read_storage_root() is None
    assert (root / "notes.json").read_text(encoding="utf-8") == "secret-note"
    assert (root / "companies.json").is_file()

    monkeypatch.setattr(storage, "_place_file", real)
    storage.relocate(dest)

    assert paths.app_dir() == dest.resolve()
    assert (dest / "notes.json").read_text(encoding="utf-8") == "secret-note"
    assert not (root / "notes.json").exists()


def test_cleanup_failure_keeps_the_new_folder_and_a_retry_removes_the_old(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _seed()
    dest = _mega(home)
    real = storage._remove_path
    state = {"n": 0}

    def flaky(path: Path) -> None:
        state["n"] += 1
        if state["n"] == 1:
            raise OSError(errno.EINVAL, "busy")
        real(path)

    monkeypatch.setattr(storage, "_remove_path", flaky)
    with pytest.raises(storage.StorageError, match="Records are in"):
        storage.relocate(dest)

    assert paths.read_storage_root() == dest.resolve()
    assert (dest / "notes.json").read_text(encoding="utf-8") == "secret-note"
    assert (root / "notes.json").is_file()

    monkeypatch.setattr(storage, "_remove_path", real)
    storage.resume()

    assert not (root / "notes.json").exists()
    assert paths.read_storage_root() == dest.resolve()
    assert storage.resume() is None


def test_backup_keeps_the_bytes_from_before_later_writes(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed()
    dest = _mega(home)
    real = storage._prepare_dest

    def change_then_prepare(job: storage.Job) -> None:
        (Path(job["source"]) / "notes.json").write_text("changed-after-backup", encoding="utf-8")
        real(job)

    monkeypatch.setattr(storage, "_prepare_dest", change_then_prepare)
    result = storage.relocate(dest)

    assert (dest / "notes.json").read_text(encoding="utf-8") == "changed-after-backup"
    backup = Path(result["backup"])
    assert (backup / "notes.json").read_text(encoding="utf-8") == "secret-note"


def test_refuses_a_folder_inside_the_records(home: Path) -> None:
    root = _seed()
    nested = root / "data" / "nested"
    nested.mkdir()
    with pytest.raises(storage.StorageError, match="overlaps"):
        storage.relocate(nested)
    assert paths.read_storage_root() is None
    assert (root / "notes.json").is_file()


def test_refuses_a_folder_that_already_has_files(home: Path) -> None:
    _seed()
    foreign = home / "box"
    foreign.mkdir()
    (foreign / "photo.jpg").write_text("x", encoding="utf-8")
    with pytest.raises(storage.StorageError, match="not empty"):
        storage.relocate(foreign)
    assert (foreign / "photo.jpg").read_text(encoding="utf-8") == "x"
    assert paths.read_storage_root() is None


def test_refuses_a_relative_path_and_a_missing_parent(home: Path) -> None:
    _seed()
    with pytest.raises(storage.StorageError, match="full path"):
        storage.relocate(Path("relative/InSight"))
    with pytest.raises(storage.StorageError, match="parent folder"):
        storage.relocate(home / "missing" / "InSight")
    assert paths.read_storage_root() is None


def test_a_symlink_is_not_moved(home: Path) -> None:
    root = _seed()
    (root / "notes.json").unlink()
    (root / "notes.json").symlink_to(root / "companies.json")
    dest = _mega(home)
    with pytest.raises(storage.StorageError, match="link"):
        storage.relocate(dest)
    assert paths.read_storage_root() is None
    assert (root / "notes.json").is_symlink()
    assert not dest.exists()


def test_not_enough_space_moves_nothing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _seed()
    dest = _mega(home)
    usage = __import__("shutil").disk_usage(home)

    monkeypatch.setattr(storage.shutil, "disk_usage", lambda _path: usage._replace(free=10))
    with pytest.raises(storage.StorageError, match="Not enough free space"):
        storage.relocate(dest)
    assert paths.read_storage_root() is None
    assert (root / "notes.json").is_file()
    assert not dest.exists()


def test_a_missing_chosen_folder_is_not_created(home: Path) -> None:
    missing = home / "gone" / "InSight"
    paths.local_dir()
    paths.storage_file().write_text(
        json.dumps({"path": str(missing), "job": None}), encoding="utf-8"
    )
    assert paths.app_dir() == missing
    assert paths.data_dir() == missing / "data"
    assert not missing.exists()
    assert not paths.config_file().exists()
    assert paths.chrome_profile_dir() == paths.local_dir() / "chrome-profile"
    assert paths.chrome_profile_dir().is_dir()


def _fail_copying_into(dest: Path, monkeypatch) -> Callable[[Path, Path], None]:
    """Fail the second file written into `dest`, after the backup is done.

    Returns the real copier for a test to put back. Not `monkeypatch.undo()`:
    that also undoes the `home` fixture, and the next relocate() would then
    write into the real user's data folder wherever XDG_DATA_HOME points."""
    real = storage._place_file
    calls = {"n": 0}

    def boom(src: Path, target: Path) -> None:
        if dest in target.parents:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
        real(src, target)

    monkeypatch.setattr(storage, "_place_file", boom)
    return real


def test_choosing_another_folder_cleans_only_its_own_partial_copy(home: Path, monkeypatch) -> None:
    root = _seed()
    first = _mega(home)
    real = _fail_copying_into(first, monkeypatch)
    with pytest.raises(storage.StorageError):
        storage.relocate(first)
    assert (first / storage.MARKER).is_file()  # a partial copy, marked as ours

    monkeypatch.setattr(storage, "_place_file", real)
    second = home / "Dropbox"
    storage.relocate(second)

    assert paths.app_dir() == second.resolve()
    assert (second / "notes.json").read_text(encoding="utf-8") == "secret-note"
    # Its partial copy is gone, marker and all.
    assert not first.exists() or not any(first.iterdir())
    assert not (root / "notes.json").exists()


def test_abandoning_never_deletes_a_folder_marked_by_someone_else(home: Path, monkeypatch) -> None:
    _seed()
    first = _mega(home)
    real = _fail_copying_into(first, monkeypatch)
    with pytest.raises(storage.StorageError):
        storage.relocate(first)
    # Another transfer has since claimed that folder: its marker is not ours.
    (first / storage.MARKER).write_text('{"id": "someone-else"}', encoding="utf-8")
    (first / "theirs.txt").write_text("keep me", encoding="utf-8")

    monkeypatch.setattr(storage, "_place_file", real)
    storage.relocate(home / "Dropbox")

    assert (first / "theirs.txt").read_text(encoding="utf-8") == "keep me"
    assert (first / storage.MARKER).is_file()


def test_a_password_in_plain_text_is_never_copied_to_a_chosen_folder(home: Path) -> None:
    _seed()
    record = paths.local_dir() / "notify.json"
    record.write_text('{"email": {"password": "old-mail-word"}}', encoding="utf-8")
    dest = _mega(home)
    with pytest.raises(storage.StorageError, match="passphrase"):
        storage.relocate(dest)
    assert not dest.exists() and not paths.backup_root().exists()
    record.write_text('{"email": {}}', encoding="utf-8")
    assert storage.relocate(dest)["ok"]


def test_an_unfinished_move_is_not_resumed_with_a_readable_password(home: Path, monkeypatch):
    _seed()
    dest = _mega(home)
    with monkeypatch.context() as broken:
        broken.setattr(storage, "_assert_match", lambda *_: (_ for _ in ()).throw(OSError("cut")))
        with pytest.raises(storage.StorageError):
            storage.relocate(dest)
    record = paths.local_dir() / "notify.json"
    record.write_text('{"email": {"password": "old-mail-word"}}', encoding="utf-8")
    with pytest.raises(storage.StorageError, match="passphrase"):
        storage.resume()
    assert not (dest / "notify.json").exists()


@pytest.mark.parametrize("phase", ["copy", "switch"])
def test_secrets_are_encrypted_around_an_unfinished_move(home: Path, monkeypatch, phase) -> None:
    import argparse

    from insight import app, vault

    _seed()
    dest = _mega(home)
    real = storage._set_phase

    def stop(job, new):
        real(job, new)
        if new == phase:
            raise OSError("power cut")

    with monkeypatch.context() as broken:
        broken.setattr(storage, "_set_phase", stop)
        with pytest.raises(storage.StorageError):
            storage.relocate(dest)
    plain = '{"email": {"password": "old-mail-word"}}'
    (paths.local_dir() / "notify.json").write_text(plain, encoding="utf-8")
    if phase == "switch":  # checked already: both sides have it
        (dest / "notify.json").write_text(plain, encoding="utf-8")

    class NoServer:
        def __init__(self, port: int) -> None: ...
        def start(self) -> bool:
            return False

    monkeypatch.setattr(app, "Server", NoServer)
    app._serve(argparse.Namespace(port=0, window=False, no_browser=True))
    assert paths.app_dir() == dest
    secret = vault.get("smtp/password")
    assert secret and secret.reveal() == "old-mail-word"
    left = [p for p in home.rglob("*") if p.is_file() and b"old-mail-word" in p.read_bytes()]
    assert left == []
