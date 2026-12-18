# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""Ordering the holdings by each column."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from moneytor.domain import Currency, Money
from moneytor.presentation.sorting import COLUMNS, ordered
from moneytor.presentation.viewmodels import AccountBucket, HoldingRow

CAD, USD = Currency.CAD, Currency.USD
A = HoldingRow("AAA", "equity", Decimal(5), Money.of("100", CAD), Decimal("0.1"))
B = HoldingRow("BBB", "etf", Decimal(1), Money.of("900", CAD), Decimal("0.9"))


def _symbols(rows, column, descending=False):
    return [r.symbol for r in ordered(rows, column, descending=descending)]


def test_every_column_can_be_sorted_with_values_missing() -> None:
    for column in COLUMNS:
        assert len(ordered([A, B], column, descending=True)) == 2, column
    assert _symbols([A, B], "quantity") == ["BBB", "AAA"]
    assert _symbols([B, A], "value") == ["AAA", "BBB"]


def test_an_unknown_column_sorts_by_value() -> None:
    assert _symbols([A, B], "nonsense", descending=True) == ["BBB", "AAA"]


def test_prices_in_two_currencies_are_compared_converted() -> None:
    cad = replace(
        A, unit_price_native=Money.of("120", CAD), unit_price_display=Money.of("120", CAD)
    )
    usd = replace(
        B, unit_price_native=Money.of("100", USD), unit_price_display=Money.of("136", CAD)
    )
    assert _symbols([cad, usd], "price", descending=True) == ["BBB", "AAA"]


def test_accounts_group_by_the_main_one_then_by_how_much_of_it() -> None:
    half = replace(A, account_mix=((AccountBucket.TFSA, Decimal("0.6")),))
    whole = replace(B, account_mix=((AccountBucket.TFSA, Decimal(1)),))
    none = replace(A, symbol="CCC")
    assert _symbols([none, half, whole], "accounts") == ["BBB", "AAA", "CCC"]
