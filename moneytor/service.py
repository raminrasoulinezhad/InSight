# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Fetching everyone's accounts, and the files that adjust how they are shown."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from importlib import resources
from pathlib import Path

from moneytor.aggregation import DEFAULT_SECTORS, EQUIVALENT_LISTINGS, AssetMap, SectorMap
from moneytor.config import PersonCredentials, Settings
from moneytor.connectors import (
    Connector,
    ConnectorError,
    FetchError,
    QuestradeConnector,
    TokenStore,
    WealthsimpleConnector,
    accounts_from_payload,
)
from moneytor.connectors.wealthsimple import OtpProvider
from moneytor.domain import Account, Institution, Person

_LOG = logging.getLogger(__name__)

ProgressFn = Callable[[int, int, str], None]
OtpFor = Callable[[PersonCredentials], OtpProvider]


def load_sector_map(path: Path) -> SectorMap:
    """The bundled ticker->sector defaults, overlaid with the user's file.

    The user's entries win, so a wrong or outdated default can always be
    corrected locally without editing the package.
    """
    overrides: Mapping[str, str] = {}
    if path.exists():
        try:
            overrides = SectorMap.from_file(path).sectors
        except (OSError, ValueError) as exc:
            _LOG.warning("Ignoring invalid sector map %s: %s", path, exc)
    return SectorMap({**DEFAULT_SECTORS, **overrides})


def load_asset_map(path: Path) -> AssetMap:
    """The bundled one-company-two-tickers groups, plus the user's own.

    The bundled groups come first, so a ticker the user lists again keeps its
    bundled grouping rather than being split off.
    """
    groups: list[list[str]] = [list(g) for g in EQUIVALENT_LISTINGS]
    if path.exists():
        try:
            groups.extend(AssetMap.groups_from_file(path))
        except (OSError, ValueError) as exc:
            _LOG.warning("Ignoring invalid listing groups %s: %s", path, exc)
    return AssetMap.from_groups(groups)


def apply_configured_names(people: tuple[Person, ...], settings: Settings) -> tuple[Person, ...]:
    """Rename each person to the ``NAME`` configured for them.

    The snapshot cache stores whatever name was current when it was written, so
    without this a cached launch keeps showing the old one — a placeholder like
    "Person1" — until the next live fetch. People without a configured name,
    and the demo portfolio, are left as they are.
    """
    names = {creds.person_id: creds.name for creds in settings.people if creds.name}
    return tuple(
        replace(person, name=names[person.id]) if person.id in names else person
        for person in people
    )


def demo_people() -> tuple[Person, ...]:
    """Load the bundled invented portfolio as one or more demo people."""
    raw = resources.files("moneytor").joinpath("mock_accounts.json").read_text(encoding="utf-8")
    accounts = accounts_from_payload(json.loads(raw))

    people_accounts: dict[str, list[Account]] = {}
    for account in accounts:
        people_accounts.setdefault(account.person_id, []).append(account)

    return tuple(
        Person(
            id=person_id,
            name=f"Demo {person_id.capitalize()}",
            accounts=tuple(person_accounts),
        )
        for person_id, person_accounts in sorted(people_accounts.items())
    )


def _connectors_for(
    creds: PersonCredentials,
    token_store: TokenStore,
    otp_for: OtpFor | None = None,
) -> list[Connector]:
    """Build the live connectors a person has credentials for."""
    connectors: list[Connector] = []
    if creds.questrade_refresh_token is not None:
        connectors.append(
            QuestradeConnector(
                person_id=creds.person_id,
                seed_refresh_token=creds.questrade_refresh_token.reveal(),
                token_store=token_store,
            )
        )
    if creds.wealthsimple_email is not None and creds.wealthsimple_password is not None:
        connectors.append(
            WealthsimpleConnector(
                person_id=creds.person_id,
                email=creds.wealthsimple_email,
                password=creds.wealthsimple_password,
                otp_provider=None if otp_for is None else otp_for(creds),
                token_store=token_store,
            )
        )
    return connectors


def _fetch(
    creds: PersonCredentials, connector: Connector, signing_in: AbstractContextManager[object]
) -> tuple[Account, ...]:
    """Log in and fetch one person's accounts at one broker.

    A failure is re-raised as the same error type, prefixed with whose login it
    was: with two people at one broker, "Questrade rejected the refresh token"
    alone does not say which token to renew.
    """
    try:
        with signing_in:
            try:
                connector.authenticate()
            except json.JSONDecodeError as exc:
                raise FetchError("sent an answer that is not JSON.") from exc
        try:
            accounts = connector.fetch_accounts()
        except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError) as exc:
            raise FetchError(f"sent an answer of another shape ({type(exc).__name__}).") from exc
        if not accounts:
            raise FetchError("sent no accounts.")
        return accounts
    except ConnectorError as exc:
        institution = connector.institution.value.capitalize()
        raise type(exc)(f"{creds.display_name}'s {institution}: {exc}") from exc


def live_people(
    settings: Settings,
    token_store: TokenStore,
    otp_for: OtpFor | None = None,
    report: ProgressFn | None = None,
    signing_in: AbstractContextManager[object] | None = None,
    failures: dict[tuple[str, Institution], ConnectorError] | None = None,
) -> tuple[Person, ...]:
    """Authenticate and fetch every configured person's accounts.

    Connector failures (auth/rate-limit/transport) propagate as ``ConnectorError``
    so the caller can show them. Wealthsimple 2FA is satisfied by ``otp_for``, which
    is given the person so the prompt can say whose code is needed.

    ``report(done, total, label)`` is called before each person/institution
    fetch (and once more on completion) so a page can show a loading bar. Every
    connector is built up front so ``total`` is known before the first network
    call.

    ``signing_in`` is held around each login until its new token is saved, so the
    app can wait for that before it closes: a Questrade token works only once.

    With ``failures``, a login that fails is noted there and the others go on. The
    result is then not everything, and the caller must say so.
    """
    # Flatten to (person, connector) jobs up front so the progress total is the
    # full count of fetches before any I/O begins.
    jobs = [
        (creds, connector)
        for creds in settings.people
        for connector in _connectors_for(creds, token_store, otp_for)
    ]
    total = len(jobs)

    found: dict[tuple[Institution, str], Account] = {}
    names = {creds.person_id: creds.display_name for creds in settings.people}
    for done, (creds, connector) in enumerate(jobs):
        if report is not None:
            institution = connector.institution.value.capitalize()
            report(done, total, f"Fetching {creds.display_name} — {institution}")
        try:
            accounts = _fetch(creds, connector, signing_in or nullcontext())
        except ConnectorError as exc:
            if failures is None:
                raise
            failures[creds.person_id, connector.institution] = exc
            continue
        for account in accounts:
            # A joint account shows up in both holders' logins with the same
            # number; counting it under each would double it in every total.
            key = (account.institution, account.id)
            first = found.get(key)
            if first is None:
                found[key] = account
            elif creds.person_id not in (first.person_id, *first.joint_with):
                found[key] = replace(first, joint_with=(*first.joint_with, creds.person_id))
    if report is not None:
        report(total, total, "Finalizing")

    return people_of(found.values(), names)


def people_of(accounts: Iterable[Account], names: Mapping[str, str]) -> tuple[Person, ...]:
    """Each person with their accounts, in the order of ``names``."""
    theirs: dict[str, list[Account]] = {person_id: [] for person_id in names}
    for account in accounts:
        theirs[account.person_id].append(account)
    return tuple(
        Person(id=person_id, name=names[person_id], accounts=tuple(held))
        for person_id, held in theirs.items()
        if held
    )
