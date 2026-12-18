# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Who may use the running app: sessions, launcher tickets and the passphrase.

Opening InSight from its icon gives the window a session: the launcher reads
`control` from server.json, which only this user can read, and trades it for a
ticket that works once, for a short time. With a passphrase set, the ticket is
not enough unless the user turned "ask when InSight opens" off.

Sessions live in memory, so they end with the server. Only a salted hash of the
passphrase is stored, in `auth.json` in the per-OS folder.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import files, paths, vault
from .errors import UserError

IDLE_SECONDS = 12 * 3600
TICKET_SECONDS = 30
PRINTED_TICKET_SECONDS = 300  # for a link a person has to copy
MIN_LENGTH = 10
_MAX_LENGTH = 1000
_MAX_WAIT = 60.0

# The launcher's proof that it is this user. New at every start.
control = secrets.token_urlsafe(32)

_lock = threading.RLock()
_sessions: dict[str, tuple[float, str]] = {}  # hash -> (last used, passphrase stamp)
_tickets: dict[str, float] = {}  # hash -> when it stops working
_failures = 0
_next_try = 0.0


class WrongPassphrase(UserError):
    """Refused, with the reason to show."""


def _file() -> Path:
    return paths.local_dir() / "auth.json"


def _saved() -> dict[str, Any]:
    """The passphrase record, or {} when none is set. A damaged file raises: read
    as "no passphrase", it would open the app to anyone."""
    try:
        text = files.read_text(_file())
    except FileNotFoundError:
        return {}
    try:
        card = json.loads(text)
        bytes.fromhex(card["salt"]), bytes.fromhex(card["hash"]), bool(card["ask"])
    except (ValueError, KeyError, TypeError) as exc:
        raise WrongPassphrase(
            "The saved passphrase file is damaged. Run `insight --reset-passphrase`."
        ) from exc
    return dict(card)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---- sessions and tickets -------------------------------------------------------


def new_session() -> str:
    """A token for one browser's cookie."""
    token = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for old in [k for k, (used, _) in _sessions.items() if now - used > IDLE_SECONDS]:
            del _sessions[old]
        _sessions[_digest(token)] = (now, str(_saved().get("salt", "")))
    return token


def valid(token: str) -> bool:
    """Whether this cookie may use the app. Using it keeps it alive."""
    if not token:
        return False
    with _lock:
        name = _digest(token)
        now = time.monotonic()
        used, stamp = _sessions.get(name, (0.0, ""))
        try:
            # The salt changes with the passphrase, also from a terminal.
            good = name in _sessions and stamp == str(_saved().get("salt", ""))
        except WrongPassphrase:
            good = False
        if not good or now - used > IDLE_SECONDS:
            _sessions.pop(name, None)
            return False
        _sessions[name] = (now, stamp)
        return True


def end_sessions() -> None:
    """Lock now: every window and tab has to sign in again."""
    with _lock:
        _sessions.clear()
        _tickets.clear()


def new_ticket(seconds: float = TICKET_SECONDS) -> str:
    ticket = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for old in [k for k, ends in _tickets.items() if ends < now]:
            del _tickets[old]
        _tickets[_digest(ticket)] = now + seconds
    return ticket


def is_launcher(given: str) -> bool:
    return hmac.compare_digest(given.encode(), control.encode())


def redeem(ticket: str) -> str | None:
    """A session for a ticket, which is then spent. None when it is not good, or
    when the passphrase is wanted as well."""
    with _lock:
        ends = _tickets.pop(_digest(ticket), 0.0)
    if ends < time.monotonic():
        return None
    return None if asks() else new_session()


# ---- the passphrase -------------------------------------------------------------


def has_passphrase() -> bool:
    try:
        return bool(_saved())
    except WrongPassphrase:
        return True


def asks() -> bool:
    """Whether opening from the icon still needs the passphrase."""
    try:
        card = _saved()
    except WrongPassphrase:
        return True
    return bool(card) and bool(card["ask"])


def _hash(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)


def check(passphrase: str) -> None:
    """Raise unless it is right. Each wrong try makes the next wait longer, to a
    minute at most: the owner is never locked out for good."""
    global _failures, _next_try
    card = _saved()
    if not card:
        raise WrongPassphrase("No passphrase is set. Open InSight from its icon.")
    with _lock:
        wait = _next_try - time.monotonic()
        if wait > 0:
            raise WrongPassphrase(f"Too many tries. Wait {int(wait) + 1} seconds.")
        # Counted before the slow part, so tries at the same moment count too.
        _failures += 1
        _next_try = time.monotonic() + min(_MAX_WAIT, 2.0 ** min(_failures - 1, 6))
    right = len(passphrase) <= _MAX_LENGTH and hmac.compare_digest(
        _hash(passphrase, bytes.fromhex(card["salt"])), bytes.fromhex(card["hash"])
    )
    if not right:
        raise WrongPassphrase("That is not the passphrase.")
    with _lock:
        _failures, _next_try = 0, 0.0


def sign_in(passphrase: str) -> str:
    """A session for the right passphrase."""
    check(passphrase)
    try:
        vault.unlock(passphrase)
    except vault.VaultLocked as exc:
        print(exc)  # what needs a saved key says so itself
    return new_session()


def save_passphrase(new: str) -> None:
    """Store a new one, after `check` or from a terminal. Ends every session."""
    if not MIN_LENGTH <= len(new) <= _MAX_LENGTH:
        raise UserError(f"Use at least {MIN_LENGTH} characters.")
    vault.protect_with(new)
    try:
        ask = bool(_saved().get("ask", True))
    except WrongPassphrase:
        ask = True
    salt = secrets.token_bytes(16)
    _write({"salt": salt.hex(), "hash": _hash(new, salt).hex(), "ask": ask})
    end_sessions()


def set_ask(ask: bool) -> None:
    _write({**_saved(), "ask": ask})


def _write(card: dict[str, Any]) -> None:
    files.write_json(_file(), card)
