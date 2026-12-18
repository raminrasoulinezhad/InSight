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

A session has two halves. The browser sends the cookie to every port of this
computer, so whoever runs another server here can read it; the page's key stays
with this address. Only both together open anything.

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from . import files, paths, vault
from .errors import UserError

IDLE_SECONDS = 12 * 3600
MAX_AGE_SECONDS = 7 * 24 * 3600  # however much it is used
TICKET_SECONDS = 30
PRINTED_TICKET_SECONDS = 300  # for a link a person has to copy
MIN_LENGTH = 10
_MAX_LENGTH = 1000
_MAX_WAIT = 60.0

# The launcher's proof that it is this user. New at every start.
control = secrets.token_urlsafe(32)

_lock = threading.RLock()
_sessions: dict[str, _Held] = {}  # by the cookie's hash
_tickets: dict[str, float] = {}  # hash -> when it stops working
_launched: set[str] = set()  # hashes of browsers that once had a good ticket
_locks = 0  # how many times everything was locked


class _Wait:
    """Wrong tries so far, and when the next one counts."""

    def __init__(self) -> None:
        self.failures = 0
        self.until = 0.0


# Apart, so a stranger who keeps guessing cannot hold up the owner's own window.
_waits = {True: _Wait(), False: _Wait()}


class Session(NamedTuple):
    """What one browser gets: a cookie, and a key only this address's pages hold."""

    cookie: str
    key: str


@dataclass
class _Held:
    key: str  # its hash
    began: float
    used: float
    stamp: str  # the passphrase's salt: a new passphrase ends the session


class WrongPassphrase(UserError):
    """Refused, with the reason to show."""


def _file() -> Path:
    return paths.local_dir() / "auth.json"


def _saved() -> dict[str, Any]:
    """The passphrase record, or {} when none is set. A damaged file raises: read
    as "no passphrase", it would open the app to anyone."""
    try:
        card = json.loads(files.read_text(_file()))
        bytes.fromhex(card["salt"]), bytes.fromhex(card["hash"]), bool(card["ask"]), int(card["n"])
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError) as exc:
        raise WrongPassphrase(
            "The saved passphrase file is damaged. Run `insight --reset-passphrase`."
        ) from exc
    return dict(card)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---- sessions and tickets -------------------------------------------------------


def new_session() -> Session:
    return _begin(str(_saved().get("salt", "")), _locks)


def _begin(stamp: str, locks: int) -> Session:
    """A session, unless everything was locked or the passphrase changed since the
    caller looked: a login already on its way must not outlive either."""
    made = Session(secrets.token_urlsafe(32), secrets.token_urlsafe(32))
    with _lock:
        if locks != _locks or stamp != str(_saved().get("salt", "")):
            raise WrongPassphrase("InSight was locked meanwhile. Try again.")
        now = time.monotonic()
        for old in [k for k, held in _sessions.items() if _over(held, now)]:
            del _sessions[old]
        _sessions[_digest(made.cookie)] = _Held(_digest(made.key), now, now, stamp)
    return made


def _over(held: _Held, now: float) -> bool:
    return now - held.used > IDLE_SECONDS or now - held.began > MAX_AGE_SECONDS


def _find(cookie: str) -> _Held | None:
    """The session of this cookie, if it has not ended. The caller holds the lock."""
    held = _sessions.get(_digest(cookie))
    if held is None:
        return None
    try:
        # The salt changes with the passphrase, also from a terminal.
        good = held.stamp == str(_saved().get("salt", ""))
    except WrongPassphrase:
        good = False
    if good and not _over(held, time.monotonic()):
        return held
    del _sessions[_digest(cookie)]
    return None


def valid(cookie: str, key: str, *, using: bool = True) -> bool:
    """Whether these two open the app. Using it keeps it alive; a page that only
    asks for news on a timer is not using it."""
    with _lock:
        held = _find(cookie)
        if held is None or not hmac.compare_digest(held.key, _digest(key)):
            return False
        if using:
            held.used = time.monotonic()
        return True


def known(cookie: str) -> bool:
    """Whether a session has this cookie. Enough for the empty page, never for data."""
    with _lock:
        return _find(cookie) is not None


def end_sessions() -> None:
    """Lock now: every window and tab has to sign in again."""
    global _locks
    with _lock:
        _locks += 1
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


class Entry(NamedTuple):
    """What a good ticket gives: a session unless the passphrase is wanted too, and
    a mark that this browser was opened by the owner."""

    session: Session | None
    mark: str


def redeem(ticket: str) -> Entry | None:
    """None when the ticket is not good. It is spent either way."""
    with _lock:
        ends = _tickets.pop(_digest(ticket), 0.0)
        if ends < time.monotonic():
            return None
        mark = secrets.token_urlsafe(32)
        _launched.add(_digest(mark))
    return Entry(None if asks() else new_session(), mark)


def is_launched(mark: str) -> bool:
    return _digest(mark) in _launched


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


def check(passphrase: str, *, launched: bool = False) -> str:
    """Raise unless it is right; returns the salt it was checked with. Each wrong
    try makes the next wait longer, to a minute at most. `launched` browsers wait
    only for their own wrong tries."""
    card = _saved()
    if not card:
        raise WrongPassphrase("No passphrase is set. Open InSight from its icon.")
    wait = _waits[launched]
    with _lock:
        left = wait.until - time.monotonic()
        if left > 0:
            raise WrongPassphrase(f"Too many tries. Wait {int(left) + 1} seconds.")
        # Counted before the slow part, so tries at the same moment count too.
        wait.failures += 1
        wait.until = time.monotonic() + min(_MAX_WAIT, 2.0 ** min(wait.failures - 1, 6))
    right = len(passphrase) <= _MAX_LENGTH and hmac.compare_digest(
        vault.stretch(passphrase, bytes.fromhex(card["salt"]), int(card["n"])),
        bytes.fromhex(card["hash"]),
    )
    if not right:
        raise WrongPassphrase("That is not the passphrase.")
    with _lock:
        wait.failures, wait.until = 0, 0.0
    return str(card["salt"])


def sign_in(passphrase: str, *, launched: bool = False) -> Session:
    """A session for the right passphrase."""
    locks = _locks
    stamp = check(passphrase, launched=launched)
    try:
        vault.unlock(passphrase)
    except vault.VaultLocked as exc:
        print(exc)  # what needs a saved key says so itself
    return _begin(stamp, locks)


def save_passphrase(new: str, *, first: bool = False) -> str:
    """Store a new one, after `check` or from a terminal. Ends every session. The
    `first` one comes with the recovery key, to write down."""
    if not MIN_LENGTH <= len(new) <= _MAX_LENGTH:
        raise UserError(f"Use at least {MIN_LENGTH} characters.")
    vault.protect_with(new)
    recovery = vault.recovery_key() if first else ""
    try:
        ask = bool(_saved().get("ask", True))
    except WrongPassphrase:
        ask = True
    salt, n = secrets.token_bytes(16), vault.COST
    _write({"salt": salt.hex(), "hash": vault.stretch(new, salt, n).hex(), "n": n, "ask": ask})
    end_sessions()
    # Until here the old passphrase still opened the vault, in case this stopped.
    vault.unlock(new)
    return recovery


def set_ask(ask: bool) -> None:
    _write({**_saved(), "ask": ask})


def _write(card: dict[str, Any]) -> None:
    files.write_json(_file(), card)
