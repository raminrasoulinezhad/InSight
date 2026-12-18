# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Holdings search: plain text and ``column: value`` filters."""

from __future__ import annotations

from decimal import Decimal

from moneytor.domain import Currency, Money
from moneytor.presentation.search import matches, parse_query
from moneytor.presentation.viewmodels import AccountBucket, HoldingRow


def _row(symbol: str, name: str, sector: str = "", asset_class: str = "equity") -> HoldingRow:
    return HoldingRow(
        symbol=symbol,
        asset_class=asset_class,
        quantity=Decimal("1"),
        value=Money.of("100", Currency.CAD),
        allocation=Decimal("0.1"),
        sector=sector,
        name=name,
        account_mix=((AccountBucket.TFSA, Decimal("1")),),
    )


JNJ = _row("JNJ", "Johnson & Johnson", "Health Care")
XEG = _row("XEG", "iShares Energy ETF", "Energy", asset_class="etf")


def test_parse_splits_plain_text_and_filters() -> None:
    assert parse_query("abc SECTOR: Health Care class:etf") == (
        "abc",
        (("sector", "health care"), ("class", "etf")),
    )


def test_plain_text_searches_symbol_and_name_only() -> None:
    assert matches(JNJ, "johnson") and matches(JNJ, "jnj")
    assert not matches(JNJ, "health")  # sector needs the filter


def test_column_filter_matches_that_column() -> None:
    assert matches(JNJ, "sector: health")
    assert not matches(XEG, "sector: health")
    assert matches(XEG, "name: energy")
    assert matches(JNJ, "accounts: tfsa")


def test_every_part_must_match() -> None:
    assert matches(XEG, "sector: energy class: etf")
    assert not matches(XEG, "sector: energy class: equity")
    assert not matches(XEG, "johnson sector: energy")


def test_unknown_column_and_empty_value() -> None:
    assert not matches(JNJ, "foo: bar")  # searched as plain text
    assert matches(JNJ, "sector:")  # no value yet: nothing filtered
    assert matches(JNJ, "")
