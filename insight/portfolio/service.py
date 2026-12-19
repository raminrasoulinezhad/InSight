# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What the family holds, and the one job that fetches it.

The portfolio is one object, replaced in one step after a refresh, so no reader sees
half of one. A login that fails keeps its last accounts, and the page and the reports
say how old they are; when every login fails nothing is replaced. The
job is apart from `jobs`: a bot check SEDI waits on never holds up balances.
"""

from __future__ import annotations

import contextlib
import json
import queue
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from moneytor.aggregation import AssetMap, SectorMap, apply_sector_map
from moneytor.config import PersonCredentials, Settings
from moneytor.connectors import AuthError, ConnectorError
from moneytor.domain import Institution, Person
from moneytor.fx import SnapshotFxProvider, StaticFxProvider, usd_cad_table
from moneytor.persistence import SnapshotCache
from moneytor.presentation.viewmodels import DashboardViewModel, view_model_for
from moneytor.service import (
    apply_configured_names,
    demo_people,
    live_people,
    load_asset_map,
    load_sector_map,
    people_of,
)

from .. import errors, paths, vault
from . import logins, serialize

OTP_SECONDS = 300.0
# Two tokens may be tried, each with 30 seconds to connect and 30 to answer.
_LAST_SIGN_IN_SECONDS = 130.0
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
    # "person/institution" -> when its accounts are from, for those older than `as_of`.
    behind: dict[str, str] = field(default_factory=dict)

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
            behind=saved.behind,
        )
    if someone:
        return Portfolio()  # never invented numbers beside a real login
    return Portfolio(demo_people(), demo=True)


def behind(portfolio: Portfolio) -> list[str]:
    """What the totals have from an earlier day, or do not have at all."""
    names = {person.id: person.name for person in logins.people()}
    said = []
    for login, when in portfolio.behind.items():
        person, _, institution = login.rpartition("/")
        if person in names:
            whose = f"{names[person]}'s {institution.capitalize()}"
            said.append(f"{whose} is from {when}" if when else f"{whose} is not included")
    return said


def _with_last_accounts(
    fetched: tuple[Person, ...],
    failed: Iterable[tuple[str, Institution]],
    before: Portfolio,
    names: dict[str, str],
) -> tuple[tuple[Person, ...], dict[str, str]]:
    """The fetched people, plus what was last known of each login that failed."""
    accounts = {(a.institution, a.id): a for person in fetched for a in person.accounts}
    fresh = set(accounts)  # a joint one may have come through the other holder's login
    old: dict[str, str] = {}
    for person_id, institution in failed:
        login = f"{person_id}/{institution.value}"
        had = {
            (a.institution, a.id): a
            for person in before.people
            for a in person.accounts
            if a.institution is institution and person_id in (a.person_id, *a.joint_with)
        }
        for key, account in had.items():
            now = accounts.get(key)
            if now is None:
                accounts[key] = replace(account, person_id=person_id, joint_with=())
            elif person_id not in (now.person_id, *now.joint_with):
                accounts[key] = replace(now, joint_with=(*now.joint_with, person_id))
        if not had:
            old[login] = ""
        elif had.keys() - fresh:
            old[login] = before.behind.get(login) or before.as_of or "an unknown day"
    return people_of(accounts.values(), names), old


def _without(
    people: tuple[Person, ...], person_id: str, institution: Institution | None = None
) -> tuple[Person, ...]:
    """The people without one login's accounts, or all of a person's. A joint account
    goes to the next holder."""
    accounts = []
    for account in (a for person in people for a in person.accounts):
        if institution in (None, account.institution):
            holders = [p for p in (account.person_id, *account.joint_with) if p != person_id]
            if not holders:
                continue
            account = replace(account, person_id=holders[0], joint_with=tuple(holders[1:]))
        accounts.append(account)
    # Someone new here has only joint accounts. Their name comes from the logins when shown.
    names = {a.person_id: a.person_id for a in accounts} | {p.id: p.name for p in people}
    return people_of(accounts, names)


def listings() -> AssetMap:
    return load_asset_map(folder() / "listings.json")


def chosen(portfolio: Portfolio, accounts: str) -> frozenset[str] | None:
    """The ticked accounts. Nothing ticked means all of them, and so does a choice
    that is gone since the last refresh."""
    there = {account.id for person in portfolio.people for account in person.accounts}
    return (frozenset(accounts.split(",")) & there) or None


def model(portfolio: Portfolio, choices: logins.Choices, accounts: str = "") -> DashboardViewModel:
    # In private mode no income range goes in, so nothing that comes out can show one:
    # not the priority, not the order of the tax column, not a search on it.
    ranges = {} if choices.private else choices.tax
    return view_model_for(
        portfolio.people,
        choices.currency,
        portfolio.rates,
        chosen(portfolio, accounts),
        portfolio.as_of,
        listings(),
        {person: rate for person, key in ranges.items() if (rate := logins.TAX_TABLE.get(key))},
    )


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
            self._forget(person_id)

    def change(self, person_id: str, **login: Any) -> None:
        """Add or change a person. The balances of another Wealthsimple login, or of one
        that was removed, are not theirs any more."""
        with self.changing_logins():
            was = {p.id: p for p in logins.people()}.get(person_id)
            logins.save(person_id, **login)
            now = {p.id: p for p in logins.people()}.get(person_id)
            if was and now and was.email and was.email != now.email:
                self._forget(person_id, Institution.WEALTHSIMPLE)
            if was and now and was.questrade and not now.questrade:
                self._forget(person_id, Institution.QUESTRADE)

    @staticmethod
    def _forget(person_id: str, institution: Institution | None = None) -> None:
        saved = cache().load()
        left = _without(saved.people, person_id, institution) if saved else ()
        if saved and left:
            theirs = f"{person_id}/{institution.value if institution else ''}"
            old = {k: v for k, v in saved.behind.items() if not k.startswith(theirs)}
            cache().save(left, saved.display_currency, saved.as_of, saved.usd_cad, old)
        else:  # also one that cannot be read: theirs may be in it
            (folder() / "snapshot.enc").unlink(missing_ok=True)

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
        try:
            threading.Thread(target=self._run, daemon=True).start()
        except BaseException:
            with self._lock:
                self._job["running"] = False
            self._slot.release()
            raise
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
        failures: dict[tuple[str, Institution], ConnectorError] = {}
        people = live_people(
            Settings(people=everyone),
            logins.Tokens(),
            self._code_for,
            self._report,
            self._signing_in,
            failures,
        )
        problem = ConnectorError(" ".join(str(exc) for exc in failures.values()))
        if not people:
            raise problem
        with self._lock:
            last = self._now or before  # without today's names and sectors, as it was saved
        people, old = _with_last_accounts(
            people, failures, last, {person.person_id: person.display_name for person in everyone}
        )
        fetched = Portfolio(
            people,
            rates.usd_cad,
            rates.is_fallback and before.guessed_rate,
            time.strftime("%Y-%m-%d %H:%M"),
            behind=old,
        )
        choices = logins.choices()
        # Data that cannot be shown must not take the place of data that can.
        # With everything private mode would leave out, since it can be turned off.
        shown = model(fetched, choices._replace(private=False))
        page = serialize.dashboard(shown, fetched, private=False)
        json.dumps(page, ensure_ascii=False).encode()
        with self._lock:
            self._now = fetched
        cache().save(
            people,
            choices.currency,
            fetched.as_of,
            None if fetched.guessed_rate else fetched.usd_cad,
            old,
        )
        if failures:
            raise problem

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
        code = re.sub(r"[\s-]", "", code)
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
        if not self._signing_in.acquire(blocking=False):
            with contextlib.suppress(OSError):  # nobody may be listening any more
                print("Finishing a broker sign-in before closing.", flush=True)
            self._signing_in.acquire(timeout=_LAST_SIGN_IN_SECONDS)
        logins.Tokens().save_waiting()


live = Service()
