# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""Putting the holdings in order by any column, hidden amounts included."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any  # a column's keys compare with each other, never with another column's

from moneytor.domain.enums import Currency
from moneytor.domain.money import Money
from moneytor.formatting import format_asset_class
from moneytor.presentation import tax_view
from moneytor.presentation.viewmodels import AccountBucket, HoldingRow

_NO_VALUE = Decimal(-1)
_NO_MONEY = Money(_NO_VALUE, Currency.CAD)
_BUCKETS = tuple(AccountBucket)


def _by_accounts(row: HoldingRow) -> tuple[int, Decimal]:
    """Rows together by their main account group, the most concentrated first."""
    if not row.account_mix:
        return (len(_BUCKETS), Decimal(0))
    bucket, share = row.account_mix[0]
    return (_BUCKETS.index(bucket), -share)


_KEYS: dict[str, Callable[[HoldingRow], Any]] = {
    "symbol": lambda r: r.symbol.casefold(),
    "name": lambda r: r.name.casefold(),
    "sector": lambda r: r.sector.casefold(),
    "class": lambda r: format_asset_class(r.asset_class).casefold(),
    "quantity": lambda r: r.quantity,
    "value": lambda r: r.value.amount,
    "allocation": lambda r: r.allocation,
    "gap": lambda r: r.high_52w_pct if r.high_52w_pct is not None else _NO_VALUE,
    # By the converted price, not the shown one: the column mixes currencies.
    "price": lambda r: (r.unit_price_display or r.unit_price_native or _NO_MONEY).amount,
    "cost": lambda r: (r.avg_cost_display or r.avg_cost_native or _NO_MONEY).amount,
    "accounts": _by_accounts,
    "tax": lambda r: tax_view.sort_key(r.tax_fit),
}

COLUMNS: tuple[str, ...] = tuple(_KEYS)


def ordered(rows: Iterable[HoldingRow], column: str, *, descending: bool) -> list[HoldingRow]:
    """``rows`` by one of ``COLUMNS``; an unknown one sorts by value."""
    return sorted(rows, key=_KEYS.get(column, _KEYS["value"]), reverse=descending)
