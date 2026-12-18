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
    for typed in ("", "nonsense", other, vault.recovery_key()[:-1] + "2"):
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
