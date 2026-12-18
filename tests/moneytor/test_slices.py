# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Tests for Plotly chart HTML generation (Phase 7, no Qt)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from moneytor.domain import Currency, Money
from moneytor.presentation.slices import MODES, slices
from moneytor.presentation.viewmodels import AccountBucket, HoldingRow
from moneytor.tax.fit import Income, TaxFit, TaxKind

CAD = Currency.CAD


def _row(  # pylint: disable=too-many-arguments
    symbol: str,
    value: str,
    allocation: str,
    sector: str = "",
    *,
    asset_class: str = "equity",
    quantity: str = "1",
    currency: Currency = CAD,
    cost: str | None = None,
    gap: Decimal | None = None,
    mix: tuple[tuple[AccountBucket, Decimal], ...] = (),
    kind: TaxKind | None = None,
) -> HoldingRow:
    units = Decimal(quantity)
    price = Money(Decimal(value) / units if units else Decimal(1), currency)
    paid = Money.of(cost, currency) if cost is not None else None
    return HoldingRow(
        symbol=symbol,
        asset_class=asset_class,
        quantity=Decimal(quantity),
        value=Money.of(value, CAD),
        allocation=Decimal(allocation),
        sector=sector,
        unit_price_native=price,
        avg_cost_native=paid,
        high_52w_pct=gap,
        account_mix=mix,
        tax_fit=None if kind is None else TaxFit(kind=kind, income=Income()),
    )


def _rows() -> tuple[HoldingRow, ...]:
    return (
        _row("SHOP", "1200.50", "0.4", "Technology"),
        _row("VFV", "1800.25", "0.6", "Financials"),
    )


def _labels(mode: str, rows: tuple[HoldingRow, ...]) -> list[str]:
    return [part.label for part in slices(mode, rows)]


def test_fractions_are_shares_of_the_whole() -> None:
    parts = slices("Holdings", _rows())
    assert [part.label for part in parts] == ["VFV", "SHOP"]
    assert sum(part.fraction for part in parts) == pytest.approx(Decimal("1"))
    assert parts[0].fraction == Decimal("1800.25") / Decimal("3000.75")


def test_holdings_pie_groups_small_positions_into_others() -> None:
    rows = (
        _row("BIG", "9000", "0.90"),
        _row("MID", "900", "0.09"),
        _row("TINY", "50", "0.005"),  # below 1% -> Others
        _row("DUST", "50", "0.005"),  # below 1% -> Others
    )
    labels = _labels("Holdings", rows)
    assert "BIG" in labels and "MID" in labels
    assert "Others" in labels
    assert "TINY" not in labels and "DUST" not in labels


def test_sector_pie_aggregates_by_sector() -> None:
    rows = (
        _row("AAPL", "100", "0.5", sector="Information Technology"),
        _row("MSFT", "100", "0.3", sector="Information Technology"),
        _row("XOM", "50", "0.2", sector="Energy"),
        _row("MYSTERY", "10", "0.0"),  # no sector -> Unknown
    )
    labels = _labels("Sectors", rows)
    assert "Information Technology" in labels
    assert "Energy" in labels
    assert "Unknown" in labels


def test_sector_pie_groups_small_sectors_into_other() -> None:
    rows = (
        _row("A", "9800", "0.0", sector="Information Technology"),
        _row("B", "100", "0.0", sector="Energy"),  # 1% -> Other
        _row("C", "100", "0.0", sector="Utilities"),  # 1% -> Other
    )
    labels = _labels("Sectors", rows)
    assert "Information Technology" in labels
    assert "Other" in labels
    assert "Energy" not in labels and "Utilities" not in labels


def test_sector_pie_hover_counts_holdings() -> None:
    rows = (
        _row("SMALL", "100", "0.0", sector="Energy"),
        _row("BIG", "500", "0.0", sector="Energy"),
        _row("TINY", "10", "0.0", sector="Utilities"),  # < 2% -> Other
    )
    assert [(part.label, part.detail) for part in slices("Sectors", rows)] == [
        ("Energy", "2 holdings"),
        ("Other", "1 holding"),
    ]


def test_no_amount_ever_reaches_a_chart() -> None:
    """Private mode must not be undone by a slice: shares and names only."""
    for mode in MODES:
        for part in slices(mode, _portfolio()):
            assert 0 < part.fraction <= 1
            assert "$" not in part.label + part.detail


def _portfolio() -> tuple[HoldingRow, ...]:
    mix = ((AccountBucket.TFSA, Decimal("1")),)
    return (
        _row(
            "SHOP",
            "500",
            "0.5",
            currency=Currency.USD,
            cost="20",
            gap=Decimal("0.02"),
            mix=mix,
            kind=TaxKind.GROWTH,
        ),
        _row("RY", "300", "0.3", cost="40", gap=Decimal("0.20"), kind=TaxKind.CDN_DIVIDEND),
        _row("CASH:USD", "100", "0.1", asset_class="cash", kind=TaxKind.CASH),
        _row("GIC1", "100", "0.1", asset_class="gic", cost="100", kind=TaxKind.GIC),
    )


def test_new_modes_are_in_the_selector_list() -> None:
    for name in (
        "Asset class",
        "Accounts",
        "Listing market",
        "Gain or loss",
        "52-week gap",
        "Income type",
        "Concentration",
    ):
        assert name in MODES


def test_listing_market_follows_the_quote_currency() -> None:
    labels = _labels("Listing market", _portfolio())
    assert "United States" in labels
    assert "Canada" in labels
    assert "Cash USD" in labels


def test_asset_class_keeps_gic_apart_from_equity() -> None:
    labels = _labels("Asset class", _portfolio())
    assert "Equity" in labels
    assert "GIC" in labels
    assert "Cash" in labels


def test_accounts_weight_each_holding_by_its_mix() -> None:
    rows = (
        _row(
            "RY",
            "100",
            "1",
            mix=(
                (AccountBucket.TFSA, Decimal("0.25")),
                (AccountBucket.RRSP, Decimal("0.75")),
            ),
        ),
    )
    labels = _labels("Accounts", rows)
    assert "RRSP" in labels and "TFSA" in labels


def test_gain_or_loss_compares_value_with_average_cost() -> None:
    rows = (
        _row("UP", "150", "0.5", cost="100"),
        _row("DOWN", "50", "0.5", cost="100"),
        _row("GIFT", "40", "0", cost=None),
    )
    assert set(_labels("Gain or loss", rows)) == {"In profit", "At a loss", "Cost unknown"}


def test_gap_buckets_use_the_52_week_distance() -> None:
    rows = (
        _row("NEAR", "10", "0.25", gap=Decimal("0.01")),
        _row("MID", "10", "0.25", gap=Decimal("0.10")),
        _row("FAR", "10", "0.25", gap=Decimal("0.40")),
        _row("CASH:CAD", "10", "0.25", asset_class="cash"),
    )
    labels = set(_labels("52-week gap", rows))
    assert labels == {"Near high", "Off 5-15%", "Off 30%+", "No high"}


def test_income_type_uses_the_tax_kind() -> None:
    labels = _labels("Income type", _portfolio())
    assert "Growth" in labels
    assert "Cdn dividend" in labels
    assert "Cash" in labels
    assert "GIC" in labels


def test_concentration_isolates_the_largest_name() -> None:
    rows = tuple(_row(symbol, "100", "0.1") for symbol in ("A", "B", "C", "D", "E", "F"))
    rows = (_row("BIG", "500", "0.5"), *rows)
    labels = _labels("Concentration", rows)
    assert labels[0] == "BIG"
    assert "Next 4" in labels
    assert "The rest" in labels


# --------------------------------------------------------------------------- #
# Grouping helpers on odd rows
# --------------------------------------------------------------------------- #


def test_non_positive_rows_are_left_out_of_every_grouping() -> None:
    from moneytor.presentation.slices import _accounts, _add

    rows = (_row("A", "100", "1.0", "Energy"), _row("DEBT", "-50", "0.0", "Energy"))
    totals: dict[str, Decimal] = {}
    _add(totals, "x", Decimal("0"))
    assert totals == {}
    assert _accounts(rows) == {"Unsplit": Decimal("100")}
    assert slices("Sectors", rows)[0].detail == "1 holding"  # the debt row isn't counted


def test_cash_and_listing_labels_fall_back_sensibly() -> None:
    from moneytor.presentation.slices import _cash_market, _listing_market

    usd_cash = _row("CASH", "10", "0.1", asset_class="cash", currency=Currency.USD)
    assert _cash_market(usd_cash) == "Cash USD"
    plain = HoldingRow(
        symbol="CASH",
        asset_class="cash",
        quantity=Decimal("1"),
        value=Money.of("1", Currency.CAD),
        allocation=Decimal("0"),
    )
    assert _cash_market(plain) == "Cash"
    no_price = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", Currency.CAD),
        allocation=Decimal("0"),
    )
    assert _listing_market(no_price) == "Unknown"


def test_gain_income_and_unknown_mode_labels() -> None:
    from moneytor.presentation.slices import _gain_or_loss, _income_type, _totals_for

    free = _row("GIFT", "100", "1.0", cost="0")
    assert _gain_or_loss(free) == "Cost unknown"
    assert _income_type(free) == "Unknown"
    assert _totals_for("No such mode", (free,)) == {}


def test_concentration_with_none_or_one_holding() -> None:
    from moneytor.presentation.slices import _concentration

    assert _concentration(()) == {}
    assert _concentration((_row("ONLY", "100", "1.0"),)) == {"ONLY": Decimal("100")}


def test_an_unknown_mode_shows_holdings_and_nothing_gives_no_slices() -> None:
    assert slices("No such mode", _rows()) == slices("Holdings", _rows())
    assert all(slices(mode, ()) == [] for mode in MODES)


def test_gain_of_a_cheap_holding_is_not_rounded_away() -> None:
    """10,000 shares bought for US$40, now US$60: in CAD both prices round to a cent."""
    from moneytor.presentation.slices import gain

    usd = Currency.USD
    row = replace(
        _row("PENNY", "81.60", "1", quantity="10000"),
        unit_price_native=Money.of("0.006", usd),
        unit_price_display=Money.of("0.01", CAD),
        avg_cost_native=Money.of("0.004", usd),
        avg_cost_display=Money.of("0.01", CAD),
    )
    assert gain(row) == Decimal("0.5")
    assert gain(replace(row, avg_cost_native=Money.of("0.004", CAD))) is None, "two currencies"
