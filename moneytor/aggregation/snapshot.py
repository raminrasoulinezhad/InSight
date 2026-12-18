# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Build a PortfolioSnapshot and compute rollups/allocations.

Pure transforms over domain models. The clock is *not* read here: ``as_of`` is
supplied by the imperative shell so snapshots are deterministic.

24h change is intentionally absent until connectors supply day-change/previous-
close data (Phase 8); the model carries no such field yet.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from moneytor.domain.enums import AccountType, AssetClass, Currency
from moneytor.domain.models import Account, Holding, Person, PortfolioSnapshot, UnifiedHolding
from moneytor.domain.money import Money
from moneytor.fx.convert import convert
from moneytor.fx.provider import FxProvider

from .merge import merge_holdings
from .normalize import AssetMap


def account_positions(account: Account) -> tuple[Holding, ...]:
    """The account's holdings plus its main-currency cash, as a ``CASH:`` line.

    Connectors keep an account's primary-currency cash in ``Account.cash`` and
    other currencies as ``CASH:<currency>`` holdings. Totals count both, but
    only holdings reached the table — so CAD cash was in the headline total and
    nowhere in the table, and every allocation was a share of a smaller base.
    A negative balance (margin debt) is kept negative, not hidden.
    """
    cash = account.cash
    if cash.amount == 0:
        return account.holdings
    line = Holding(
        symbol=f"CASH:{cash.currency.value}",
        exchange="",
        asset_class=AssetClass.CASH,
        quantity=cash.amount,
        book_value=cash,
        market_value=cash,
    )
    return (*account.holdings, line)


def collect_holdings(people: Sequence[Person]) -> tuple[Holding, ...]:
    """Flatten every position — holdings and cash — across people and accounts."""
    return tuple(
        position
        for person in people
        for account in person.accounts
        for position in account_positions(account)
    )


def totals_by_currency(people: Sequence[Person]) -> dict[Currency, Money]:
    """Sum holdings + cash grouped by their native currency (no conversion)."""
    totals: dict[Currency, Money] = {}

    def add(money: Money) -> None:
        current = totals.get(money.currency, Money.zero(money.currency))
        totals[money.currency] = current + money

    for person in people:
        for account in person.accounts:
            add(account.cash)
            for holding in account.holdings:
                add(holding.market_value)
    return totals


def account_value(account: Account, target: Currency, provider: FxProvider) -> Money:
    """Total value of an account in ``target`` currency (FX-converted)."""
    total = convert(account.cash, target, provider)
    for holding in account.holdings:
        total += convert(holding.market_value, target, provider)
    return total.quantize()


def person_value(person: Person, target: Currency, provider: FxProvider) -> Money:
    """Total value of a person's accounts in ``target`` currency."""
    total = Money.zero(target)
    for account in person.accounts:
        total += account_value(account, target, provider)
    return total.quantize()


def allocation_by_symbol(snapshot: PortfolioSnapshot, *, places: int = 4) -> dict[str, Decimal]:
    """Fraction of total unified market value held in each symbol (sums to ~1).

    All unified holdings are already in the snapshot's display currency.
    """
    total = sum(
        (u.total_market_value.amount for u in snapshot.unified_holdings),
        Decimal("0"),
    )
    if total == 0:
        return {u.symbol: Decimal("0") for u in snapshot.unified_holdings}
    exp = Decimal(1).scaleb(-places)
    return {
        u.symbol: (u.total_market_value.amount / total).quantize(exp)
        for u in snapshot.unified_holdings
    }


def annual_dividend_income(snapshot: PortfolioSnapshot) -> Money:
    """Rough estimated yearly dividend income, in the snapshot's display currency.

    For each unified holding with a known dividend yield, the estimate is
    ``market value * yield`` (both already in the display currency). Holdings
    whose broker did not supply a yield contribute nothing, so the figure is a
    lower-bound estimate rather than an exact forward dividend.
    """
    total = Money.zero(snapshot.display_currency)
    for holding in snapshot.unified_holdings:
        if holding.dividend_yield is None:
            continue
        total += holding.total_market_value * holding.dividend_yield
    return total.quantize()


_GIC_RATE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def gic_interest_rate(text: str) -> Decimal | None:
    """Parse a GIC's annual interest rate (as a fraction) from its name/details.

    GICs carry their rate in the holding name or symbol, e.g.
    ``"Oaken GIC 4.50% 2027"`` → ``Decimal("0.045")``. The first percentage in
    the string wins. Returns None when no percentage is present.
    """
    match = _GIC_RATE_RE.search(text)
    if match is None:
        return None
    return Decimal(match.group(1)) / Decimal("100")


# GICs reach us under either asset class: a broker that exposes a dedicated GIC
# type maps to ``GIC``, but Questrade/Wealthsimple file GICs as ``Bond`` →
# ``FIXED_INCOME`` (e.g. "HOME TRUST … MAT 07/08/2026 2.55% 90D"). Both carry the
# annual rate in the holding name, so both are candidates for interest.
_INTEREST_BEARING: frozenset[AssetClass] = frozenset({AssetClass.GIC, AssetClass.FIXED_INCOME})


def annual_gic_interest(snapshot: PortfolioSnapshot) -> Money:
    """Rough estimated yearly GIC/fixed-income interest, in the display currency.

    Covers both ``GIC`` holdings and the ``FIXED_INCOME`` holdings brokers use
    for GICs/bonds. For each whose name (or symbol) encodes an annual rate, the
    estimate is ``market value * rate`` (already in the display currency).
    Holdings with no parseable rate contribute nothing, so this is a lower-bound
    estimate.
    """
    total = Money.zero(snapshot.display_currency)
    for holding in snapshot.unified_holdings:
        if holding.asset_class not in _INTEREST_BEARING:
            continue
        rate = gic_interest_rate(holding.name) or gic_interest_rate(holding.symbol)
        if rate is None:
            continue
        total += holding.total_market_value * rate
    return total.quantize()


Holder = tuple[str, AccountType]  # (person id, account type)


def value_by_holder(
    people: Sequence[Person],
    target: Currency,
    provider: FxProvider,
    asset_map: AssetMap | None = None,
) -> dict[str, dict[Holder, Money]]:
    """Each canonical symbol's market value per (person, account type), in ``target``.

    Keyed exactly as :func:`merge_holdings` keys its rows, so the two line up.
    Holdings, unlike their merged form, still know whose account they sit in —
    which is why this walks ``people`` rather than the unified holdings. Tax is
    personal, so the tax model needs the person as well as the account type.
    """
    asset_map = asset_map or AssetMap()
    result: dict[str, dict[Holder, Money]] = {}
    for person in people:
        for account in person.accounts:
            key = (person.id, account.account_type)
            for holding in account_positions(account):
                values = result.setdefault(asset_map.canonical(holding.symbol), {})
                value = convert(holding.market_value, target, provider)
                values[key] = values.get(key, Money.zero(target)) + value
    return result


def value_by_account_type(
    people: Sequence[Person],
    target: Currency,
    provider: FxProvider,
    asset_map: AssetMap | None = None,
) -> dict[str, dict[AccountType, Money]]:
    """Each canonical symbol's market value per account type, in ``target``."""
    result: dict[str, dict[AccountType, Money]] = {}
    for symbol, holders in value_by_holder(people, target, provider, asset_map).items():
        values = result.setdefault(symbol, {})
        for (_person, account_type), value in holders.items():
            values[account_type] = values.get(account_type, Money.zero(target)) + value
    return result


def build_snapshot(
    people: Sequence[Person],
    display_currency: Currency,
    provider: FxProvider,
    asset_map: AssetMap | None = None,
    as_of: str | None = None,
) -> PortfolioSnapshot:
    """Aggregate people's portfolios into a :class:`PortfolioSnapshot`."""
    holdings = collect_holdings(people)
    unified = merge_holdings(holdings, display_currency, provider, asset_map)
    # Same map as the merge, so a merged row (CCO + CCJ) counts both listings.
    by_holder = value_by_holder(people, display_currency, provider, asset_map)
    unified = tuple(_with_holders(u, by_holder.get(u.symbol, {})) for u in unified)
    return PortfolioSnapshot(
        display_currency=display_currency,
        totals_by_currency=totals_by_currency(people),
        people=tuple(people),
        unified_holdings=unified,
        as_of=as_of,
    )


def _with_holders(unified: UnifiedHolding, holders: dict[Holder, Money]) -> UnifiedHolding:
    by_type: dict[AccountType, Money] = {}
    for (_person, account_type), value in holders.items():
        by_type[account_type] = by_type.get(account_type, Money.zero(value.currency)) + value
    return replace(unified, value_by_holder=holders, value_by_account_type=by_type)
