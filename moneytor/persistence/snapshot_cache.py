# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Persist fetched portfolio data for offline viewing and fast cold starts.

Caches the normalized people/accounts (the expensive-to-fetch inputs) as JSON;
aggregation re-runs cheaply on load. A corrupt or missing cache yields ``None``
so the app simply falls back to a live fetch.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any  # the cache is JSON on disk, so nodes are untyped until rebuilt and checked

from moneytor.domain.enums import AccountType, AssetClass, Currency, Institution
from moneytor.domain.models import Account, Holding, Person
from moneytor.domain.money import Money

from ._private_file import write_private

# Version stamped into every cache we write.
_SCHEMA_VERSION = 5
# Oldest cache version this code can still read. Bump this ONLY for a *breaking*
# change (a renamed or removed field). Purely additive, optional fields (read
# below with ``.get(...)`` defaults) stay backward-compatible, so a user's
# cached values keep loading instantly across upgrades instead of being
# discarded — older caches simply show the new field as empty until the next
# live fetch repopulates it.
# v5 fixed the currency Wealthsimple's 52-week high is tagged with: it was
# labelled with the position's currency (always CAD, because positions are
# requested in CAD) while the value is the security's own. A v4 cache therefore
# holds USD highs labelled CAD, which no amount of conversion can recover, so
# those caches are dropped and refetched rather than shown wrong.
_MIN_SUPPORTED_VERSION = 5


@dataclass(frozen=True)
class CachedPortfolio:
    """The deserialized contents of a snapshot cache."""

    people: tuple[Person, ...]
    display_currency: Currency
    as_of: str | None = field(default=None)
    # The USD->CAD rate the cached prices were valued at, so a cached launch
    # converts at that rate rather than a hard-coded fallback.
    usd_cad: Decimal | None = field(default=None)
    # Logins whose accounts are older than ``as_of``: "person/institution" -> when
    # they were fetched, or "" when they never were.
    behind: dict[str, str] = field(default_factory=dict)


def _money_dict(money: Money) -> dict[str, str]:
    return {"amount": str(money.amount), "currency": money.currency.value}


def _holding_dict(holding: Holding) -> dict[str, Any]:
    return {
        "symbol": holding.symbol,
        "name": holding.name,
        "sector": holding.sector,
        "exchange": holding.exchange,
        "asset_class": holding.asset_class.value,
        "quantity": str(holding.quantity),
        "book_value": _money_dict(holding.book_value),
        "market_value": _money_dict(holding.market_value),
        "high_52w": _money_dict(holding.high_52w) if holding.high_52w is not None else None,
        "dividend_yield": (
            str(holding.dividend_yield) if holding.dividend_yield is not None else None
        ),
    }


def _account_dict(account: Account) -> dict[str, Any]:
    return {
        "id": account.id,
        "person_id": account.person_id,
        "institution": account.institution.value,
        "account_type": account.account_type.value,
        "cash": _money_dict(account.cash),
        "holdings": [_holding_dict(h) for h in account.holdings],
        "joint_with": list(account.joint_with),
    }


def _person_dict(person: Person) -> dict[str, Any]:
    return {
        "id": person.id,
        "name": person.name,
        "accounts": [_account_dict(a) for a in person.accounts],
    }


def _money(node: Any) -> Money:
    return Money(Decimal(str(node["amount"])), Currency(node["currency"]))


def _holding(node: Any) -> Holding:
    return Holding(
        symbol=str(node["symbol"]),
        name=str(node.get("name", "")),
        sector=str(node.get("sector", "")),
        exchange=str(node["exchange"]),
        asset_class=AssetClass(node["asset_class"]),
        quantity=Decimal(str(node["quantity"])),
        book_value=_money(node["book_value"]),
        market_value=_money(node["market_value"]),
        high_52w=_money(node["high_52w"]) if node.get("high_52w") else None,
        dividend_yield=Decimal(str(node["dividend_yield"])) if node.get("dividend_yield") else None,
    )


def _account(node: Any) -> Account:
    return Account(
        id=str(node["id"]),
        person_id=str(node["person_id"]),
        institution=Institution(node["institution"]),
        account_type=AccountType(node["account_type"]),
        cash=_money(node["cash"]),
        holdings=tuple(_holding(h) for h in node["holdings"]),
        joint_with=tuple(str(p) for p in node.get("joint_with") or ()),
    )


def _person(node: Any) -> Person:
    return Person(
        id=str(node["id"]),
        name=str(node["name"]),
        accounts=tuple(_account(a) for a in node["accounts"]),
    )


def _rate(node: Any) -> Decimal | None:
    """A cached FX rate, or None when absent (caches written before v1.7)."""
    if node is None:
        return None
    rate = Decimal(str(node))
    if not rate.is_finite() or rate <= 0:
        raise ValueError(f"Invalid cached USD->CAD rate: {node!r}.")
    return rate


class SnapshotCache:
    """Reads/writes a portfolio cache, encrypted by the app.

    ``seal`` and ``unseal`` are the app's encryption. Both are required, so a
    portfolio cannot reach the disk readable because someone left them out.
    """

    def __init__(
        self, path: Path, *, seal: Callable[[bytes], bytes], unseal: Callable[[bytes], bytes]
    ) -> None:
        self._path = path
        self._seal = seal
        self._unseal = unseal

    def save(
        self,
        people: tuple[Person, ...],
        display_currency: Currency,
        as_of: str | None = None,
        usd_cad: Decimal | None = None,
        behind: Mapping[str, str] | None = None,
    ) -> None:
        """Serialize ``people`` and metadata to the cache file.

        ``as_of`` is when the data was fetched and ``usd_cad`` the rate it was
        valued at; both are shown again on a cached launch.
        """
        data = {
            "version": _SCHEMA_VERSION,
            "display_currency": display_currency.value,
            "as_of": as_of,
            "usd_cad": str(usd_cad) if usd_cad is not None else None,
            "people": [_person_dict(p) for p in people],
            "behind": dict(behind or {}),
        }
        # Holds full portfolio data: owner-only, and never left half-written.
        write_private(self._path, self._seal(json.dumps(data).encode()))

    def load(self) -> CachedPortfolio | None:
        """Return the cached portfolio, or ``None`` if missing/corrupt."""
        if not self._path.exists():
            return None
        try:
            data = json.loads(self._unseal(self._path.read_bytes()))
            version = data.get("version")
            if not isinstance(version, int) or version < _MIN_SUPPORTED_VERSION:
                return None  # missing or pre-breaking-change schema — refetch
            return CachedPortfolio(
                people=tuple(_person(p) for p in data["people"]),
                display_currency=Currency(data["display_currency"]),
                as_of=data.get("as_of"),
                usd_cad=_rate(data.get("usd_cad")),
                behind={str(k): str(v) for k, v in dict(data.get("behind") or {}).items()},
            )
        except (
            OSError,
            json.JSONDecodeError,
            KeyError,
            ValueError,
            InvalidOperation,
            TypeError,
        ):
            return None
