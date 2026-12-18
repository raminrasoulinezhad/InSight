# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The encrypted secrets file. Every value here is invented."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import keyring
import pytest
from keyring.backends.fail import Keyring as NoKeychain

from insight import errors, vault


def forget_keys() -> None:
    """As after a restart."""
    vault._keys.clear()


def value(name: str) -> str | None:
    secret = vault.get(name)
    return secret and secret.reveal()


def test_a_secret_survives_a_restart_and_is_not_in_the_file():
    vault.put("smtp/password", "made-up-password")
    forget_keys()
    assert value("smtp/password") == "made-up-password"
    assert b"made-up" not in vault._file().read_bytes()
    if sys.platform != "win32":
        assert vault._file().stat().st_mode & 0o777 == 0o600


def test_nothing_saved_never_asks_the_keychain(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(vault, "_keychain", lambda _: pytest.fail("asked"))
    assert vault.get("ai/groq") is None
    vault.delete("ai/groq")


def test_deleting_one_keeps_the_others():
    vault.put("a", "first-secret")
    vault.put("b", "second-secret")
    vault.delete("a")
    assert (value("a"), value("b")) == (None, "second-secret")


def test_saves_at_the_same_moment_lose_none():
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(lambda i: vault.put(f"person/{i}", f"token-{i}"), range(20)))
    assert [value(f"person/{i}") for i in range(20)] == [f"token-{i}" for i in range(20)]


def test_the_same_text_is_never_encrypted_the_same_way():
    assert vault.seal(b"x", "test") != vault.seal(b"x", "test")


def test_a_file_cannot_stand_in_for_another_kind():
    blob = vault.seal(b"holdings", "portfolio")
    assert vault.unseal(blob, "portfolio") == b"holdings"
    with pytest.raises(vault.DamagedFile):
        vault.unseal(blob, "history")


@pytest.mark.parametrize("at", [0, 1, 9, 21, -1])
def test_a_changed_byte_is_noticed(at: int):
    blob = bytearray(vault.seal(b"holdings", "portfolio"))
    blob[at] ^= 1
    with pytest.raises((vault.DamagedFile, vault.VaultLocked)):
        vault.unseal(bytes(blob), "portfolio")


def test_a_damaged_file_is_kept_aside_and_the_key_stays_the_same():
    vault.put("a", "first-secret")
    sealed = vault.seal(b"holdings", "portfolio")
    damaged = vault._file().read_bytes()[:-1] + b"?"
    vault._file().write_bytes(damaged)
    assert vault.get("a") is None
    (aside,) = vault._file().parent.glob("secrets.enc.unreadable-*")
    assert aside.read_bytes() == damaged
    vault.put("a", "again-secret")
    forget_keys()
    assert vault.unseal(sealed, "portfolio") == b"holdings"


def test_a_lost_key_stops_instead_of_starting_over(keychain):
    vault.put("a", "first-secret")
    before = vault._file().read_bytes()
    recovery = vault.recovery_key()
    keychain.kept.clear()
    forget_keys()
    for act in (lambda: vault.get("a"), lambda: vault.put("b", "other-secret")):
        with pytest.raises(vault.VaultLocked, match="recovery"):
            act()
    assert vault._file().read_bytes() == before
    vault.restore(recovery.lower().replace("-", " "))
    forget_keys()
    assert value("a") == "first-secret"


def test_a_wrong_recovery_key_changes_nothing(keychain):
    vault.put("a", "first-secret")
    kept = dict(keychain.kept)
    other = "-".join(["AAAA"] * 14)
    real = vault.recovery_key()
    typo = real[:-1] + ("3" if real[-1] == "2" else "2")
    for typed in ("", "nonsense", other, typo):
        with pytest.raises(errors.UserError):
            vault.restore(typed)
    assert keychain.kept == kept


def test_without_a_keychain_nothing_is_written_in_the_clear():
    keyring.set_keyring(NoKeychain())
    with pytest.raises(vault.VaultLocked):
        vault.put("a", "first-secret")
    assert not vault._file().exists()


def test_without_a_keychain_the_passphrase_opens_it():
    keyring.set_keyring(NoKeychain())
    vault.protect_with("a long passphrase")
    vault.put("a", "first-secret")
    forget_keys()
    with pytest.raises(vault.VaultLocked, match="passphrase"):
        vault.get("a")
    with pytest.raises(vault.VaultLocked):
        vault.unlock("a wrong passphrase")
    vault.unlock("a long passphrase")
    assert value("a") == "first-secret"
    vault.protect_with("another passphrase")  # it was changed
    forget_keys()
    vault.unlock("another passphrase")
    assert value("a") == "first-secret"


def test_with_a_keychain_the_passphrase_wraps_nothing():
    vault.protect_with("a long passphrase")
    assert not vault._wrapped_file().exists()


def test_a_keychain_that_never_answers_is_a_locked_one(monkeypatch: pytest.MonkeyPatch):
    vault.put("a", "first-secret")
    forget_keys()
    release = threading.Event()
    monkeypatch.setattr(vault, "_KEYCHAIN_SECONDS", 0.05)
    monkeypatch.setattr(keyring, "get_password", lambda *_: release.wait(5))
    with pytest.raises(vault.VaultLocked):
        vault.get("a")
    release.set()


def test_secrets_stay_out_of_text_and_of_the_error_log(tmp_path, monkeypatch, capsys):
    from insight import paths

    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    vault.put("a", "first-secret")
    secret = vault.get("a")
    assert "first" not in f"{secret} {secret!r} {[secret]}"
    try:
        raise RuntimeError("refused: first-secret")
    except RuntimeError as exc:
        shown = errors.report(exc)
    assert "first-secret" not in shown + capsys.readouterr().err
    log = (tmp_path / "insight.log").read_text(encoding="utf-8")
    assert "refused: ***" in log and "first-secret" not in log


def test_a_file_from_a_newer_version_is_left_alone():
    vault.put("a", "first-secret")
    newer = b"\x02" + vault._file().read_bytes()[1:]
    vault._file().write_bytes(newer)
    with pytest.raises(vault.VaultLocked, match="newer InSight"):
        vault.get("a")
    with pytest.raises(vault.VaultLocked):
        vault.put("b", "second-secret")
    assert vault._file().read_bytes() == newer


def test_a_save_that_did_not_land_is_reported(monkeypatch: pytest.MonkeyPatch):
    vault.put("a", "first-secret")
    monkeypatch.setattr(vault.files, "write_bytes", lambda *_: None)
    with pytest.raises(vault.VaultLocked, match="could not be read back"):
        vault.put("b", "second-secret")


def test_a_secret_is_scrubbed_in_the_forms_it_travels_in():
    import base64
    import urllib.parse

    secret = "a+b/c=d&e f?"
    vault.remember(secret)
    forms = [
        secret,
        urllib.parse.quote(secret),
        urllib.parse.quote(secret, safe=""),
        urllib.parse.urlencode({"t": secret}),
        base64.b64encode(secret.encode()).decode(),
        base64.urlsafe_b64encode(secret.encode()).decode(),
    ]
    for form in forms:
        assert "***" in vault.scrub(f"GET /token?x={form} failed"), form


def test_copies_made_before_encryption_lose_the_secrets(tmp_path, monkeypatch):
    from insight import paths

    home, backups = tmp_path / "InSight", tmp_path / "InSight-backups"
    (backups / "1").mkdir(parents=True)
    home.mkdir()
    monkeypatch.setattr(paths, "local_dir", lambda: home)
    monkeypatch.setattr(paths, "app_dir", lambda: home)
    monkeypatch.setattr(paths, "notify_file", lambda: home / "notify.json")
    monkeypatch.setattr(paths, "ai_file", lambda: home / "ai.json")
    (home / "notify.json").write_text('{"email": {"password": "old-mail-word"}, "alarms": []}')
    backup = backups / "1" / "notify.json"
    backup.write_text('{"email": {"password": "old-mail-word", "to": "a@example.com"}}')
    earlier = backups / "1" / "notify-secrets.json"
    earlier.write_text('{"email_password": "one before \\" that"}')
    aside = home / "notify.json.unreadable-20260101T000000"
    aside.write_text('{"email": {"password": "old-mail-word", <<<< sync conflict')
    notes = home / "notes.json.unreadable-20260101T000000"
    notes.write_text("{ my notes")

    assert vault.move_old_secrets()
    assert backup.read_text() == '{"email": {"password": "", "to": "a@example.com"}}'
    assert earlier.read_text() == '{"email_password": ""}'
    assert aside.read_text() == '{"email": {"password": "", <<<< sync conflict'
    assert notes.read_text() == "{ my notes"
