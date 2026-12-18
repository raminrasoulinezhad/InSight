# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Who has which broker login, and what the owner chose, all in the vault.

Passwords and tokens can be saved and removed here but never shown again. Only a
refresh reads them.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import threading
import time
from typing import Any, NamedTuple

from moneytor.config import PersonCredentials
from moneytor.config import Secret as EngineSecret
from moneytor.domain import Currency, Institution
from moneytor.tax.rates import ONTARIO_2026

from .. import vault
from ..errors import UserError

_PEOPLE, _CHOICES = "portfolio/people", "portfolio/choices"
_QUESTRADE, _WEALTHSIMPLE = Institution.QUESTRADE.value, Institution.WEALTHSIMPLE.value
TAX_TABLE = ONTARIO_2026
_lock = threading.Lock()  # around each read, change and write of the choices


class Login(NamedTuple):
    """One person. `email` is their Wealthsimple one, or empty."""

    id: str
    name: str
    email: str
    questrade: bool


def _name(institution: str, person_id: str, what: str) -> str:
    return f"broker/{institution}/{person_id}/{what}"


def _read(name: str, empty: Any) -> Any:
    saved = vault.get(name)
    return empty if saved is None else json.loads(saved.reveal())


# ---- people --------------------------------------------------------------------


def people() -> tuple[Login, ...]:
    return tuple(Login(**card) for card in _read(_PEOPLE, []))


def _write(everyone: list[Login]) -> None:
    vault.put(_PEOPLE, json.dumps([person._asdict() for person in everyone]))


def save(
    person_id: str,
    *,
    name: str,
    email: str | None = None,
    password: str = "",
    questrade: str | None = None,
) -> str:
    """Add a person (with a new id), or change one. Returns the id.

    What is None stays as it was and an empty text removes that login. Another
    email needs its password typed again: the saved one belongs to the old email.
    """
    everyone = {person.id: person for person in people()}
    old = everyone.get(person_id, Login(person_id or secrets.token_hex(4), "", "", False))
    name, password = name.strip(), password.strip("\r\n")
    email = old.email if email is None else email.strip()
    token = None if questrade is None else questrade.strip()
    new = Login(old.id, name, email, old.questrade if token is None else bool(token))
    if not name or len(name) > 80:
        raise UserError("Enter a name, up to 80 characters.")
    if not new.email and not new.questrade:
        raise UserError("Enter a Wealthsimple login, a Questrade token, or both.")
    if new.email != old.email and new.email and not password:
        raise UserError("Enter the Wealthsimple password for this email.")
    if password and not new.email:
        raise UserError("Enter the Wealthsimple email too.")

    if new.email != old.email or password:  # a typed password starts a new session
        _drop_token(_WEALTHSIMPLE, new.id)
    if not new.email:
        vault.delete(_name(_WEALTHSIMPLE, new.id, "password"))
    elif password:
        vault.put(_name(_WEALTHSIMPLE, new.id, "password"), password)
    if token is not None:
        if token:
            vault.put(_name(_QUESTRADE, new.id, "seed"), token)
        else:
            vault.delete(_name(_QUESTRADE, new.id, "seed"))
        # The one in use came from the old seed. The new seed takes over.
        _drop_token(_QUESTRADE, new.id)
    # Last, so nobody is listed with a login that was not saved.
    _write(list({**everyone, new.id: new}.values()))
    return new.id


def remove(person_id: str) -> None:
    _write([person for person in people() if person.id != person_id])
    vault.delete(_name(_WEALTHSIMPLE, person_id, "password"))
    vault.delete(_name(_QUESTRADE, person_id, "seed"))
    _drop_token(_WEALTHSIMPLE, person_id)
    _drop_token(_QUESTRADE, person_id)
    choose(tax={person_id: None})


def _engine_secret(name: str) -> EngineSecret | None:
    saved = vault.get(name)
    return None if saved is None else EngineSecret(saved.reveal())


def credentials() -> tuple[PersonCredentials, ...]:
    """Everyone's logins, for a refresh only."""
    return tuple(
        PersonCredentials(
            person_id=person.id,
            name=person.name,
            questrade_refresh_token=_engine_secret(_name(_QUESTRADE, person.id, "seed")),
            wealthsimple_email=person.email or None,
            wealthsimple_password=_engine_secret(_name(_WEALTHSIMPLE, person.id, "password")),
        )
        for person in people()
    )


# Tokens the disk refused. The ones they replaced are spent, so until they are saved
# these are the only way in.
_unsaved: dict[str, str] = {}


def _drop_token(institution: str, person_id: str) -> None:
    name = _name(institution, person_id, "token")
    _unsaved.pop(name, None)
    vault.delete(name)


class Tokens:
    """The brokers' rotating tokens. The vault lets one change through at a time, also
    between programs, and reads each back from the disk before it says it is saved."""

    def get(self, institution: str, person_id: str) -> str | None:
        """The token to sign in with. Fails while nothing can be saved, because using
        it spends it and the next one would be lost."""
        name = _name(institution, person_id, "token")
        if name in _unsaved:
            self.save(institution, person_id, _unsaved[name])
        else:
            self._put("broker/last sign-in", time.strftime("%Y-%m-%d %H:%M:%S"))
        saved = vault.get(name)
        return None if saved is None else saved.reveal()

    def save(self, institution: str, person_id: str, token: str) -> None:
        name = _name(institution, person_id, "token")
        _unsaved[name] = token
        self._put(name, token)
        del _unsaved[name]

    @staticmethod
    def save_waiting() -> None:
        """The last chance for a token the disk refused, as InSight closes."""
        for name, token in _unsaved.copy().items():
            with contextlib.suppress(OSError, UserError):
                vault.put(name, token)
                del _unsaved[name]

    @staticmethod
    def _put(name: str, value: str) -> None:
        try:
            vault.put(name, value)
        except OSError as exc:
            raise UserError(
                "InSight cannot save to this computer's disk, so it did not sign in further. "
                "Keep InSight open, make some space, and refresh again."
            ) from exc


# ---- choices -------------------------------------------------------------------


class Choices(NamedTuple):
    currency: Currency
    private: bool  # amounts are not sent to any page
    tax: dict[str, str]  # person id -> the key of their income range


def choices() -> Choices:
    card = _read(_CHOICES, {})
    return Choices(
        Currency(card.get("currency", Currency.CAD)),
        card.get("private", False),
        card.get("tax", {}),
    )


def choose(
    *,
    currency: str | None = None,
    private: bool | None = None,
    tax: dict[str, str | None] | None = None,
) -> None:
    """Change what is given and keep the rest."""
    with _lock:
        now = choices()
        ranges = {**now.tax, **(tax or {})}
        card = {
            "currency": now.currency.value if currency is None else currency,
            "private": now.private if private is None else private,
            "tax": {person: key for person, key in ranges.items() if key},
        }
        if card["currency"] not in {c.value for c in Currency}:
            raise UserError("Choose CAD or USD.")
        if any(TAX_TABLE.get(key) is None for key in (tax or {}).values() if key):
            raise UserError("Choose an income range from the list.")
        vault.put(_CHOICES, json.dumps(card))
