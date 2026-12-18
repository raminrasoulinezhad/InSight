# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Passwords, API keys and tokens, encrypted on this computer.

`secrets.enc` is one AES-256-GCM file in the per-OS folder. Its key is random and
lives in the OS keychain, so a copy of the folder is useless by itself. Every
encrypted file starts with its key's id: a missing or wrong key is told apart
from a damaged file, and a new key is never made while the old one is needed.

There is no plain-text fallback. Without a usable keychain the key is kept in
`vault-key.json`, wrapped with the app's passphrase, and opened at sign-in.

It does not protect against a program already running as this user.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import keyring
import keyring.errors
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import files, paths
from .errors import UserError

# Not the app's name: renaming the app must not lose the key.
_SERVICE = "com.raminrasoulinezhad.vault"
_PURPOSE = "secrets"
_VERSION = b"\x01"
_ID, _NONCE, _TAG = 8, 12, 16
_KEYCHAIN_SECONDS = 60.0  # long enough for a person to answer its prompt

_lock = threading.RLock()
_keys: dict[bytes, bytes] = {}  # id -> key, once the keychain has given it
_revealed: set[str] = set()


class VaultLocked(UserError):
    """The secrets are there, but their key cannot be had right now."""


class DamagedFile(ValueError):
    """The contents are not what was written."""


@dataclass(frozen=True, repr=False)
class Secret:
    """Text that prints as ***. `reveal` is the only way to the real value."""

    _value: str

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"


def _file() -> Path:
    return paths.local_dir() / "secrets.enc"


def _wrapped_file() -> Path:
    return paths.local_dir() / "vault-key.json"


# ---- the key ------------------------------------------------------------------


def _id_of(key: bytes) -> bytes:
    return hashlib.sha256(b"key id" + key).digest()[:_ID]


def _keychain[T](action: Callable[[], T]) -> T:
    """Ask the OS keychain, which may put a prompt on screen and wait for it."""
    result: list[T] = []
    problem: list[BaseException] = []

    def ask() -> None:
        try:
            result.append(action())
        except Exception as exc:
            problem.append(exc)

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(_KEYCHAIN_SECONDS)
    if not result:
        raise VaultLocked(
            "This computer's keychain is locked or missing, so saved passwords and keys "
            "cannot be used. Unlock it and try again."
        ) from (problem[0] if problem else None)
    return result[0]


def _to_keychain(key: bytes) -> None:
    name, text = _id_of(key).hex(), base64.b64encode(key).decode()

    def save() -> bool:
        keyring.set_password(_SERVICE, name, text)
        return keyring.get_password(_SERVICE, name) == text

    if not _keychain(save):
        raise VaultLocked("This computer's keychain did not keep the key. Nothing was saved.")


def _key(key_id: bytes) -> bytes:
    if key_id not in _keys:
        if is_wrapped():
            raise VaultLocked("Open InSight and enter your passphrase to use saved keys.")
        text = _keychain(lambda: keyring.get_password(_SERVICE, key_id.hex()))
        if text is None:
            raise VaultLocked(
                "The key for your saved passwords is not in this computer's keychain. "
                "Run `insight --recovery-key` and enter your recovery key."
            )
        key = base64.b64decode(text)
        if _id_of(key) != key_id:
            raise VaultLocked("The keychain holds a different key than the saved passwords need.")
        _keys[key_id] = key
    return _keys[key_id]


def _own_key() -> bytes:
    """The key of `secrets.enc`, made along with the file the first time."""
    if not _file().exists():
        if is_wrapped():
            # The wrapped key outlived the file: it may still open other ones.
            return _key(bytes.fromhex(json.loads(files.read_text(_wrapped_file()))["id"]))
        key = secrets.token_bytes(32)
        _to_keychain(key)
        _start_with(key)
    return _key(_key_id(_file().read_bytes()))


def _start_with(key: bytes) -> None:
    _keys[_id_of(key)] = key
    files.write_bytes(_file(), _encrypt(key, b"{}", _PURPOSE))


# ---- encryption ---------------------------------------------------------------


def _key_id(blob: bytes) -> bytes:
    if len(blob) < 1 + _ID + _NONCE + _TAG:
        raise DamagedFile("too short")
    if blob[:1] != _VERSION:
        raise DamagedFile("not a file this version can read")
    return blob[1 : 1 + _ID]


def _encrypt(key: bytes, data: bytes, purpose: str) -> bytes:
    head, nonce = _VERSION + _id_of(key), secrets.token_bytes(_NONCE)
    return head + nonce + AESGCM(key).encrypt(nonce, data, head + purpose.encode())


def _decrypt(blob: bytes, purpose: str) -> bytes:
    key = _key(_key_id(blob))
    head, rest = blob[: 1 + _ID], blob[1 + _ID :]
    try:
        return AESGCM(key).decrypt(rest[:_NONCE], rest[_NONCE:], head + purpose.encode())
    except InvalidTag as exc:
        raise DamagedFile("does not match its key") from exc


def seal(data: bytes, purpose: str) -> bytes:
    """Encrypt `data`. `purpose` must be given again to open it, so one kind of
    file cannot be put in another's place."""
    with _changing():
        return _encrypt(_own_key(), data, purpose)


def unseal(blob: bytes, purpose: str) -> bytes:
    """What `seal` was given. Raises DamagedFile or VaultLocked."""
    with _lock:
        return _decrypt(blob, purpose)


# ---- named secrets ------------------------------------------------------------


@contextlib.contextmanager
def _changing() -> Iterator[None]:
    """One change at a time, also across the app and the daily fetch."""
    deadline = time.monotonic() + 10
    with _lock:
        while (held := files.try_lock(paths.local_dir() / "vault.lock")) is None:
            if time.monotonic() > deadline:
                raise VaultLocked("Another InSight program is saving passwords. Try again.")
            time.sleep(0.02)
        try:
            yield
        finally:
            held.close()


def _load() -> dict[str, str]:
    try:
        blob = _file().read_bytes()
    except FileNotFoundError:
        return {}
    try:
        values = json.loads(_decrypt(blob, _PURPOSE))
    except DamagedFile:
        # Kept, not overwritten. The replacement uses the same key when the
        # damaged file still names it, since other files may need that key.
        aside = _file().with_name(f"secrets.enc.unreadable-{time.strftime('%Y%m%dT%H%M%S')}")
        _file().replace(aside)
        with contextlib.suppress(DamagedFile):
            _start_with(_key(_key_id(blob)))
        return {}
    return {str(k): str(v) for k, v in values.items()}


def get(name: str) -> Secret | None:
    """The secret saved as `name`. The keychain is asked only if there is a file."""
    with _lock:
        value = _load().get(name)
    if value is None:
        return None
    remember(value)
    return Secret(value)


def put(name: str, value: str) -> None:
    """Save a secret, and make sure it can be read back."""
    remember(value)
    with _changing():
        key = _own_key()
        values = {**_load(), name: value}
        files.write_bytes(_file(), _encrypt(key, json.dumps(values).encode(), _PURPOSE))
        if _load() != values:
            raise VaultLocked("The password could not be read back after saving it.")


def delete(name: str) -> None:
    with _changing():
        values = _load()
        if values.pop(name, None) is not None:
            blob = _encrypt(_own_key(), json.dumps(values).encode(), _PURPOSE)
            files.write_bytes(_file(), blob)


def remember(value: str) -> None:
    """Keep `value` out of the error log from now on."""
    if len(value) >= 6:
        _revealed.add(value)


def scrub(text: str) -> str:
    """`text` without any secret this process has used."""
    for value in sorted(_revealed.copy(), key=len, reverse=True):
        text = text.replace(value, "***")
    return text


# ---- without a keychain, and on another computer ------------------------------


def _wrapping_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26, dklen=32)


def keychain_works() -> bool:
    """Whether this computer can keep the key."""
    try:
        _keychain(lambda: keyring.set_password(_SERVICE, "check", "ok"))
        return _keychain(lambda: keyring.get_password(_SERVICE, "check")) == "ok"
    except VaultLocked:
        return False


def protect_with(passphrase: str) -> None:
    """Where there is no keychain, keep the key wrapped with the passphrase."""
    with _changing():
        if not is_wrapped():
            if keychain_works():
                return
            if not _file().exists():
                _start_with(secrets.token_bytes(32))
        key = _own_key()
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(_NONCE)
        sealed = nonce + AESGCM(_wrapping_key(passphrase, salt)).encrypt(nonce, key, b"key")
        files.write_json(
            _wrapped_file(),
            {"id": _id_of(key).hex(), "salt": salt.hex(), "key": sealed.hex()},
        )


def unlock(passphrase: str) -> None:
    """At sign-in: open a key `protect_with` wrapped. Nothing to do without one."""
    if not is_wrapped():
        return
    card = json.loads(files.read_text(_wrapped_file()))
    sealed = bytes.fromhex(card["key"])
    wrapping = _wrapping_key(passphrase, bytes.fromhex(card["salt"]))
    try:
        key = AESGCM(wrapping).decrypt(sealed[:_NONCE], sealed[_NONCE:], b"key")
    except InvalidTag as exc:
        raise VaultLocked("Saved keys were locked with a different passphrase.") from exc
    with _lock:
        _keys[_id_of(key)] = key


def recovery_key() -> str:
    """The key itself, to write down: the only way to the secrets on another
    computer, or here if the keychain is lost."""
    with _changing():
        key = _own_key()
    text = base64.b32encode(key + hashlib.sha256(key).digest()[:3]).decode()
    return "-".join(text[i : i + 4] for i in range(0, len(text), 4))


def restore(typed: str) -> None:
    """Use a written-down key again, and put it back into the keychain. Where the
    passphrase keeps it, `protect_with` must follow."""
    try:
        raw = base64.b32decode("".join(typed.upper().replace("-", " ").split()))
    except ValueError:
        raw = b""
    key, check = raw[:32], raw[32:]
    if len(key) != 32 or hashlib.sha256(key).digest()[:3] != check:
        raise UserError("That is not a recovery key. Check it for a typing mistake.")
    with _changing():
        if _file().exists() and _key_id(_file().read_bytes()) != _id_of(key):
            raise UserError("That recovery key belongs to other saved passwords, not these.")
        if not is_wrapped():
            _to_keychain(key)
        _keys[_id_of(key)] = key
        if not _file().exists():
            _start_with(key)


def is_wrapped() -> bool:
    """Whether the key is kept with the passphrase, for want of a keychain."""
    return _wrapped_file().exists()


def move_old_secrets() -> bool:
    """Encrypt what version 0.4 kept in plain text. True if there was any.

    Left where it is, and still used, when this raises VaultLocked.
    """
    from . import ai, notify  # they keep their secrets here

    return notify.move_password_out(paths.notify_file()) | ai.move_keys_out()
