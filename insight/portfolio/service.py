# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What the family holds, and the one job that fetches it.

The portfolio is one object, replaced in one step after a whole refresh, so no
reader sees half of one and a failed refresh leaves the last good one in place. Its
job is apart from `jobs`: a bot check SEDI waits on never holds up balances.
"""

from __future__ import annotations

import contextlib
import queue
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from moneytor.aggregation import AssetMap, SectorMap, apply_sector_map
from moneytor.config import PersonCredentials, Settings
from moneytor.connectors import AuthError, ConnectorError
from moneytor.domain import Person
from moneytor.fx import SnapshotFxProvider, StaticFxProvider, usd_cad_table
from moneytor.persistence import SnapshotCache
from moneytor.service import (
    apply_configured_names,
    demo_people,
    live_people,
    load_asset_map,
    load_sector_map,
)

from .. import errors, paths, vault
from . import logins

OTP_SECONDS = 300.0
_LAST_SIGN_IN_SECONDS = 35.0  # a little longer than one request to a broker may take
_GUESSED_USD_CAD = Decimal("1.36")  # until a real one is fetched; the page says so
_PURPOSE = "portfolio"


class Busy(errors.UserError):
    """A refresh is using the logins."""


@dataclass(frozen=True)
class Portfolio:
    people: tuple[Person, ...] = ()
    usd_cad: Decimal = _GUESSED_USD_CAD
    guessed_rate: bool = True
    as_of: str | None = None
    saved: bool = False  # from the disk, not fetched since InSight opened
    demo: bool = False

    @property
    def rates(self) -> StaticFxProvider:
        return StaticFxProvider(usd_cad_table(self.usd_cad))


@dataclass(frozen=True)
class _Question:
    """A login waiting for its code."""

    person: str
    login: str
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    answer: queue.Queue[str] = field(default_factory=lambda: queue.Queue(maxsize=1))


def folder() -> Path:
    return paths.local_dir() / "portfolio"


def cache() -> SnapshotCache:
    return SnapshotCache(
        folder() / "snapshot.enc",
        seal=lambda data: vault.seal(data, _PURPOSE),
        unseal=lambda blob: vault.unseal(blob, _PURPOSE),
    )


def _load() -> Portfolio:
    someone = bool(logins.people())  # first: it says so when the vault is locked
    saved = cache().load()
    if saved is not None:
        return Portfolio(
            saved.people,
            saved.usd_cad or _GUESSED_USD_CAD,
            saved.usd_cad is None,
            saved.as_of,
            saved=True,
        )
    if someone:
        return Portfolio()  # never invented numbers beside a real login
    return Portfolio(demo_people(), demo=True)


class Service:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._now: Portfolio | None = None
        # Held by a refresh, or while the logins change.
        self._slot = threading.Lock()
        self._signing_in = threading.Lock()
        self._job: dict[str, Any] = {"running": False, "finished": False, "ok": False}
        self._question: _Question | None = None
        self._stopping = False

    # ---- the data --------------------------------------------------------------

    def current(self) -> Portfolio:
        """The portfolio, with today's names and sectors."""
        with self._lock:
            if self._now is None:
                self._now = _load()
            now = self._now
        named = Settings(
            people=tuple(PersonCredentials(p.id, name=p.name) for p in logins.people())
        )
        people = apply_configured_names(now.people, named)
        return replace(now, people=apply_sector_map(people, self._sectors()))

    @staticmethod
    def _sectors() -> SectorMap:
        return load_sector_map(folder() / "sectors.json")

    @staticmethod
    def listings() -> AssetMap:
        return load_asset_map(folder() / "listings.json")

    @contextlib.contextmanager
    def changing_logins(self) -> Iterator[None]:
        """Not during a refresh: it would save a token for a login that has changed."""
        if not self._slot.acquire(blocking=False):
            raise Busy("Wait until the refresh finishes.")
        try:
            yield
        finally:
            with self._lock:
                self._now = None  # what the demo and the empty page are decided by
            self._slot.release()

    def remove(self, person_id: str) -> None:
        """Remove a person, their logins and what was fetched for them."""
        with self.changing_logins():
            logins.remove(person_id)
            saved = cache().load()
            if saved is None:
                return
            left = tuple(person for person in saved.people if person.id != person_id)
            if left:
                cache().save(left, saved.display_currency, saved.as_of, saved.usd_cad)
            else:
                (folder() / "snapshot.enc").unlink()

    # ---- the job ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            asked = self._question
            waiting = asked and {"id": asked.id, "person": asked.person, "login": asked.login}
            return {"done": 0, "total": 0, "label": "", "error": "", **self._job} | {
                "needs_otp": waiting
            }

    def refresh(self) -> bool:
        """Start fetching. False when a refresh is already running."""
        if self._stopping or not self._slot.acquire(blocking=False):
            return False
        with self._lock:
            self._job = {"running": True, "finished": False, "ok": False}
        threading.Thread(target=self._run, daemon=True).start()
        return True

    def _run(self) -> None:
        error = ""
        try:
            self._fetch()
        except ConnectorError as exc:
            error = vault.scrub(str(exc))
        except Exception as exc:
            error = errors.report(exc)
        finally:
            with self._lock:
                self._job.update(running=False, finished=True, ok=not error, error=error, label="")
            self._slot.release()

    def _fetch(self) -> None:
        before = self.current()
        everyone = logins.credentials()
        if not everyone:
            if before.demo:
                return
            raise errors.UserError("Add a broker login first.")
        rates = SnapshotFxProvider(before.usd_cad)
        rates.refresh()
        people = live_people(
            Settings(people=everyone),
            logins.Tokens(),
            self._code_for,
            self._report,
            self._signing_in,
        )
        if not people:
            raise errors.UserError("The brokers sent no accounts, so nothing was replaced.")
        fetched = Portfolio(
            people,
            rates.usd_cad,
            rates.is_fallback and before.guessed_rate,
            time.strftime("%Y-%m-%d %H:%M"),
        )
        with self._lock:
            self._now = fetched
        cache().save(
            people,
            logins.choices().currency,
            fetched.as_of,
            None if fetched.guessed_rate else fetched.usd_cad,
        )

    def _report(self, done: int, total: int, label: str) -> None:
        if self._stopping:
            raise ConnectorError("InSight is closing.")
        with self._lock:
            self._job.update(done=done, total=total, label=label)

    # ---- the sign-in code ------------------------------------------------------

    def _code_for(self, person: PersonCredentials) -> Callable[[], str]:
        def ask() -> str:
            question = _Question(person.display_name, person.wealthsimple_email or "")
            with self._lock:
                if self._stopping:
                    raise AuthError("InSight is closing.")
                self._question = question
            try:
                code = question.answer.get(timeout=OTP_SECONDS)
            except queue.Empty:
                minutes = int(OTP_SECONDS // 60)
                raise AuthError(f"no code was entered within {minutes} minutes.") from None
            finally:
                with self._lock:
                    self._question = None
            if not code:
                raise AuthError("the sign-in was cancelled.")
            return code

        return ask

    def answer(self, question_id: str, code: str) -> bool:
        """Pass a code on, or cancel with an empty one. False when that question was
        already answered, in this window or another, or has timed out."""
        code = "".join(code.split())
        if code and not re.fullmatch(r"[0-9A-Za-z]{4,12}", code):
            raise errors.UserError("Enter the code from your message or app, digits only.")
        with self._lock:
            asked = self._question
            if asked is None or asked.id != question_id:
                return False
            self._question = None
            asked.answer.put_nowait(code)
            return True

    def stop(self) -> None:
        """Before the program ends: let a login under way save its new token, since the
        old one is already spent, and start no other."""
        with self._lock:
            self._stopping = True
            if self._question is not None:
                self._question.answer.put_nowait("")
                self._question = None
        self._signing_in.acquire(timeout=_LAST_SIGN_IN_SECONDS)


live = Service()
