# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Tests for the pure dashboard view-models (Phase 6, no Qt)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

import moneytor
from moneytor.aggregation import AssetMap, build_snapshot, merge_holdings
from moneytor.connectors import load_accounts
from moneytor.domain import AccountType, AssetClass, Currency, Institution, Money, Person
from moneytor.domain.models import Account, Holding, UnifiedHolding
from moneytor.fx import StaticFxProvider
from moneytor.presentation.viewmodels import (
    AccountBucket,
    HoldingRow,
    _account_mix,
    _avg_cost_is_partial,
    _high_52w_pct,
    _native_avg_cost,
    _native_unit_price,
    account_bucket,
    build_dashboard_view_model,
    view_model_for,
)

CAD = Currency.CAD
USD = Currency.USD
FIXTURE = Path(moneytor.__file__).parent / "mock_accounts.json"
PROVIDER = StaticFxProvider(rates={(USD, CAD): Decimal("1.35"), (CAD, USD): Decimal("0.74")})


def _people() -> tuple[Person, ...]:
    return (Person(id="casey", name="Casey", accounts=load_accounts(FIXTURE)),)


def test_view_model_kpis_and_total() -> None:
    snapshot = build_snapshot(_people(), CAD, PROVIDER)
    vm = build_dashboard_view_model(snapshot, PROVIDER)
    assert len(vm.kpis) == 6
    assert vm.kpis[0].title == "Total Portfolio Value"
    assert vm.kpis[0].value.startswith("$")  # number only
    assert "CAD" not in vm.kpis[0].value  # currency code lives in the subtitle
    assert vm.kpis[0].subtitle == "in CAD"
    assert vm.holding_count == 6  # 4 securities + CAD and USD cash lines
    assert vm.account_count == 3


def test_income_kpis_dividends_gic_and_sum() -> None:
    snapshot = build_snapshot(_people(), CAD, PROVIDER)
    vm = build_dashboard_view_model(snapshot, PROVIDER)
    dividends, gic, income = vm.kpis[1], vm.kpis[2], vm.kpis[3]
    assert dividends.title == "Est. Annual Dividends"
    assert dividends.value == "$43.62"  # VFV 1.2% + AAPL 0.5% (FX-converted)
    assert dividends.subtitle.endswith("yield · in CAD")
    assert gic.title == "Est. GIC Interest"
    assert gic.value == "$90.00"  # GIC 2000 CAD * 4.50%
    assert income.title == "Est. Annual Income"
    assert income.value == "$133.62"  # 43.62 + 90.00
    assert income.subtitle == "dividends + GIC interest"


def test_rows_sorted_by_value_desc() -> None:
    snapshot = build_snapshot(_people(), CAD, PROVIDER)
    vm = build_dashboard_view_model(snapshot, PROVIDER)
    values = [r.value.amount for r in vm.rows]
    assert values == sorted(values, reverse=True)
    assert vm.rows[0].symbol == "VFV"  # 3100 CAD is the largest


def test_allocation_percent_formatting() -> None:
    snapshot = build_snapshot(_people(), CAD, PROVIDER)
    vm = build_dashboard_view_model(snapshot, PROVIDER)
    assert vm.rows[0].allocation_pct.endswith("%")


def test_sidebar_lists_all_accounts() -> None:
    snapshot = build_snapshot(_people(), CAD, PROVIDER)
    vm = build_dashboard_view_model(snapshot, PROVIDER)
    assert len(vm.sidebar.people) == 1
    assert len(vm.sidebar.people[0].accounts) == 3


def test_filtering_by_account_reduces_rows_but_keeps_full_sidebar() -> None:
    people = _people()
    only_tfsa = view_model_for(people, CAD, PROVIDER, account_ids=frozenset({"qt-tfsa-casey"}))
    assert only_tfsa.account_count == 1
    assert {r.symbol for r in only_tfsa.rows} == {"SHOP", "VFV", "CASH:CAD"}
    # Sidebar still shows all accounts even when filtered.
    assert len(only_tfsa.sidebar.people[0].accounts) == 3


def test_empty_selection_via_none_shows_all() -> None:
    people = _people()
    vm = view_model_for(people, CAD, PROVIDER, account_ids=None)
    assert vm.holding_count == 6  # 4 securities + CAD and USD cash lines


def test_high_52w_pct_computed_in_native_currency() -> None:
    from dataclasses import replace

    from moneytor.domain import Account, AccountType, AssetClass, Holding, Institution, Money

    # AAPL: 2 shares worth $300 USD total -> $150/share; 52w high $200 USD.
    # 52WHG = (200 - 150) / 200 = 25% below the high.
    holding = Holding(
        symbol="AAPL",
        exchange="NASDAQ",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("2"),
        book_value=Money.of("250", USD),
        market_value=Money.of("300", USD),
        high_52w=Money.of("200", USD),
    )
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.zero(USD),
        holdings=(holding,),
    )
    people = (Person(id="p", name="P", accounts=(account,)),)
    vm = build_dashboard_view_model(build_snapshot(people, CAD, PROVIDER), PROVIDER)
    row = next(r for r in vm.rows if r.symbol == "AAPL")
    assert row.high_52w_pct == Decimal("0.25")
    assert row.high_52w_text == "25.0%"

    # A holding without a 52-week high reports None / "—".
    bare = replace(holding, symbol="ZZZ", high_52w=None)
    account2 = replace(account, holdings=(bare,))
    vm2 = build_dashboard_view_model(
        build_snapshot((Person(id="p", name="P", accounts=(account2,)),), CAD, PROVIDER), PROVIDER
    )
    assert vm2.rows[0].high_52w_pct is None
    assert vm2.rows[0].high_52w_text == "—"


def test_unit_price_in_native_currency_with_sub_cent_precision() -> None:
    from moneytor.domain import Account, AccountType, AssetClass, Holding, Institution, Money

    # 3 shares worth $100 USD total -> $33.3333.../share. The display currency is
    # CAD, but the unit price must stay in the security's native USD and keep
    # more than cent precision.
    holding = Holding(
        symbol="AAPL",
        exchange="NASDAQ",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("3"),
        book_value=Money.of("90", USD),
        market_value=Money.of("100", USD),
    )
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.zero(USD),
        holdings=(holding,),
    )
    people = (Person(id="p", name="P", accounts=(account,)),)
    vm = build_dashboard_view_model(build_snapshot(people, CAD, PROVIDER), PROVIDER)
    row = next(r for r in vm.rows if r.symbol == "AAPL")
    assert row.unit_price_native is not None
    assert row.unit_price_native.currency is USD  # native, not the CAD display currency
    # Unrounded Decimal kept on the model; formatted to 2 places for the table.
    assert row.unit_price_native.amount == Decimal("100") / Decimal("3")
    assert row.unit_price_text == "$33.33 USD"


# --------------------------------------------------------------------------- #
# Edge cases for the numbers shown to users
# --------------------------------------------------------------------------- #


def test_empty_portfolio_renders_zeroed_kpis_without_crashing() -> None:
    # The yield computation guards against division by zero (total == 0).
    vm = build_dashboard_view_model(build_snapshot((), CAD, PROVIDER), PROVIDER)
    assert len(vm.kpis) == 6
    assert vm.kpis[0].value == "$0.00"  # Total Portfolio Value
    assert vm.kpis[1].value == "$0.00"  # dividends
    assert "0.0% yield" in vm.kpis[1].subtitle  # the else-branch, not a ZeroDivisionError
    assert vm.kpis[5].value == "—"  # Top Position: no holdings
    assert vm.kpis[5].subtitle == "no holdings"
    assert vm.rows == ()


def _single_holding_vm(**holding_kwargs):
    from moneytor.domain import Account, AccountType, AssetClass, Holding, Institution, Money

    base = Holding(
        symbol="AAA",
        exchange="NYSE",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("2"),
        book_value=Money.of("100", USD),
        market_value=Money.of("300", USD),
    )
    from dataclasses import replace

    holding = replace(base, **holding_kwargs)
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.zero(USD),
        holdings=(holding,),
    )
    people = (Person(id="p", name="P", accounts=(account,)),)
    return build_dashboard_view_model(build_snapshot(people, CAD, PROVIDER), PROVIDER)


def test_high_52w_pct_is_none_when_high_is_zero() -> None:
    from moneytor.domain import Money

    row = _single_holding_vm(high_52w=Money.of("0", USD)).rows[0]
    assert row.high_52w_pct is None
    assert row.high_52w_text == "—"


def test_unit_price_is_none_for_zero_quantity() -> None:
    from moneytor.domain import Money

    row = _single_holding_vm(quantity=Decimal("0"), market_value=Money.of("0", USD)).rows[0]
    assert row.unit_price_native is None
    assert row.unit_price_text == "—"


def test_allocation_pct_rounds_to_one_decimal() -> None:
    from moneytor.domain import Money
    from moneytor.presentation.viewmodels import HoldingRow

    row = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", CAD),
        allocation=Decimal("0.001234"),  # 0.1234% -> "0.1%"
    )
    assert row.allocation_pct == "0.1%"


# --------------------------------------------------------------------------- #
# Unit price across brokers reporting different currencies
# --------------------------------------------------------------------------- #


def _mixed_source(exchange: str, qty: str, value: str, currency: Currency) -> Holding:
    """One position as a broker reports it."""
    return Holding(
        symbol="ABC",
        name="Example Corp",
        sector="Energy",
        exchange=exchange,
        asset_class=AssetClass.EQUITY,
        quantity=Decimal(qty),
        book_value=Money.of("1", currency),
        market_value=Money(Decimal(value), currency),
        high_52w=Money.of("55.00", Currency.USD),
    )


# Invented figures: one stock held in several accounts, Questrade reporting USD and
# Wealthsimple pre-converting to CAD. 50 USD/share and 68.80 CAD/share are the
# same price at 1.376.
_MIXED = (
    _mixed_source("", "10", "500.00", Currency.USD),
    _mixed_source("", "20", "1000.50", Currency.USD),
    _mixed_source("NYSE", "5", "344.00", Currency.CAD),
    _mixed_source("NYSE", "30", "2064.00", Currency.CAD),
    _mixed_source("NYSE", "2", "137.60", Currency.CAD),
)
_FX = StaticFxProvider(
    rates={
        (Currency.USD, Currency.CAD): Decimal("1.376"),
        (Currency.CAD, Currency.USD): Decimal("0.72674"),
    }
)


def test_unit_price_does_not_average_across_currencies() -> None:
    # Summing the raw amounts gave (500+1000.50+344+2064+137.60)/67
    # = 60.39 tagged USD — a USD/CAD blend that is neither price.
    unified = merge_holdings(_MIXED, Currency.CAD, _FX)[0]
    price = _native_unit_price(unified, _FX)

    assert price is not None
    assert price.currency is Currency.USD  # NYSE quotes in USD
    assert price.amount == pytest.approx(Decimal("50.02"), abs=Decimal("0.01"))


def test_unit_price_ignores_the_broker_converted_sources() -> None:
    # The USD sources need no FX, so the price is exact rather than rate-dependent.
    unified = merge_holdings(_MIXED, Currency.CAD, _FX)[0]
    exact = Decimal("500.00") + Decimal("1000.50")
    assert _native_unit_price(unified, _FX).amount == exact / Decimal("30")


def test_unit_price_converts_when_no_source_is_native() -> None:
    # A US listing held only through Wealthsimple: everything arrives in CAD, so
    # the price is converted into USD rather than dropped.
    ws_only = tuple(h for h in _MIXED if h.market_value.currency is Currency.CAD)
    unified = merge_holdings(ws_only, Currency.CAD, _FX)[0]
    price = _native_unit_price(unified, _FX)

    assert price is not None
    assert price.currency is Currency.USD
    assert price.amount == pytest.approx(Decimal("50.00"), abs=Decimal("0.05"))


def test_unit_price_uses_the_reported_currency_for_unknown_exchanges() -> None:
    # No venue we recognise: trust what the broker said instead of guessing.
    holding = _mixed_source("SOME-EXCHANGE", "10", "610.00", Currency.USD)
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    price = _native_unit_price(unified, _FX)

    assert price == Money(Decimal("61"), Currency.USD)


def test_52_week_gap_is_positive_for_a_mixed_currency_holding() -> None:
    # The blended 60.39 sat above the 55.00 high, reporting a negative gap.
    unified = merge_holdings(_MIXED, Currency.CAD, _FX)[0]
    pct = _high_52w_pct(unified, _FX)

    assert pct is not None
    assert pct > 0
    assert pct == pytest.approx(Decimal("0.090"), abs=Decimal("0.005"))


def test_tsx_listing_prices_in_cad() -> None:
    holding = _mixed_source("TSX", "10", "2500.00", Currency.CAD)
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    price = _native_unit_price(unified, _FX)

    assert price is not None
    assert price.currency is Currency.CAD
    assert price.amount == Decimal("250.00")


# --------------------------------------------------------------------------- #
# Average price paid (book value / quantity)
# --------------------------------------------------------------------------- #


def _cost_source(exchange: str, qty: str, cost: str, currency: Currency) -> Holding:
    """A position where only the book value matters."""
    return Holding(
        symbol="XYZ",
        exchange=exchange,
        asset_class=AssetClass.EQUITY,
        quantity=Decimal(qty),
        book_value=Money(Decimal(cost), currency),
        market_value=Money(Decimal(qty) * 200, currency),
    )


def test_avg_cost_is_book_value_over_quantity() -> None:
    holding = _cost_source("NASDAQ", "40", "1234.567891", Currency.USD)
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    cost = _native_avg_cost(unified, _FX)
    assert cost == Money(Decimal("1234.567891") / 40, Currency.USD)


def test_avg_cost_weights_by_shares_across_native_accounts() -> None:
    # 30 @ 40 and 10 @ 20: the share-weighted mean (35), not the mean of means (30).
    sources = (
        _cost_source("NASDAQ", "30", "1200", Currency.USD),
        _cost_source("NASDAQ", "10", "200", Currency.USD),
    )
    unified = merge_holdings(sources, Currency.CAD, _FX)[0]
    cost = _native_avg_cost(unified, _FX)
    assert cost is not None
    assert cost.amount == Decimal("35")


def test_avg_cost_covers_the_whole_position_across_currencies() -> None:
    # Unlike price, cost differs per broker. 10 USD shares at $50 plus 90 shares
    # bought through Wealthsimple (booked in CAD at $137.60 = $100 USD) must
    # blend to ~$95, not report the 10-share Questrade lot alone as $50.
    sources = (
        _cost_source("", "10", "500", Currency.USD),
        _cost_source("NASDAQ", "90", "12384", Currency.CAD),  # 90 x 137.60
    )
    unified = merge_holdings(sources, Currency.CAD, _FX)[0]
    cost = _native_avg_cost(unified, _FX)

    assert cost is not None
    assert cost.currency is Currency.USD
    assert cost.amount == pytest.approx(Decimal("95"), abs=Decimal("0.05"))


def test_avg_cost_without_fx_refuses_rather_than_reporting_a_partial_lot() -> None:
    sources = (
        _cost_source("", "10", "500", Currency.USD),
        _cost_source("NASDAQ", "90", "12384", Currency.CAD),
    )
    unified = merge_holdings(sources, Currency.CAD, _FX)[0]
    assert _native_avg_cost(unified, None) is None


def test_avg_cost_is_none_for_zero_quantity() -> None:
    holding = _cost_source("NASDAQ", "0", "0", Currency.USD)
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    assert _native_avg_cost(unified, _FX) is None


def test_row_formats_avg_cost_in_its_own_currency() -> None:
    row = HoldingRow(
        symbol="XYZ",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", CAD),
        allocation=Decimal("0"),
        avg_cost_native=Money(Decimal("12.3456"), Currency.USD),
    )
    assert row.avg_cost_text == "$12.35 USD"
    no_cost = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", CAD),
        allocation=Decimal("0"),
    )
    assert no_cost.avg_cost_text == "—"


def test_view_model_rows_carry_avg_cost_in_both_currencies() -> None:
    vm = view_model_for(_people(), CAD, PROVIDER)
    priced = [r for r in vm.rows if r.avg_cost_native is not None]
    assert priced  # the fixture has book values
    for row in priced:
        assert row.avg_cost_display is not None
        assert row.avg_cost_display.currency is CAD


# --------------------------------------------------------------------------- #
# Merged interlistings (CCO on the TSX + CCJ on the NYSE)
# --------------------------------------------------------------------------- #


def _listing(symbol: str, exchange: str, qty: str, value: str, currency: Currency) -> Holding:
    return Holding(
        symbol=symbol,
        exchange=exchange,
        asset_class=AssetClass.EQUITY,
        quantity=Decimal(qty),
        book_value=Money(Decimal(value), currency),
        market_value=Money(Decimal(value), currency),
        high_52w=Money(Decimal(value) / Decimal(qty) * 2, currency),
    )


_CAMECO = AssetMap.from_groups([["CCO", "CCJ"]])
_CCO = _listing("CCO.TO", "TSX", "10", "1100", Currency.CAD)  # 110 CAD/share
_CCJ = _listing("CCJ", "NYSE", "4", "320", Currency.USD)  # 80 USD/share


@pytest.mark.parametrize("order", [(_CCO, _CCJ), (_CCJ, _CCO)])
def test_merged_row_prices_in_its_own_listings_currency(order: tuple[Holding, ...]) -> None:
    # Whichever listing a broker returns first, the CCO row quotes in CAD.
    unified = merge_holdings(order, Currency.CAD, _FX, _CAMECO)[0]
    assert unified.symbol == "CCO"
    assert _native_unit_price(unified, _FX) == Money(Decimal("110"), Currency.CAD)


@pytest.mark.parametrize("order", [(_CCO, _CCJ), (_CCJ, _CCO)])
def test_merged_row_52_week_gap_uses_the_matching_listings_high(
    order: tuple[Holding, ...],
) -> None:
    # Each listing's high is twice its price, so the gap is exactly 50% when the
    # CAD high is used — converting the USD one would drift with the FX rate.
    unified = merge_holdings(order, Currency.CAD, _FX, _CAMECO)[0]
    assert _high_52w_pct(unified, _FX) == Decimal("0.5")


def test_merged_row_lists_its_tickers_own_first() -> None:
    vm = view_model_for(_people_with(_CCJ, _CCO), Currency.CAD, _FX, asset_map=_CAMECO)
    (row,) = vm.rows
    assert row.listings == ("CCO", "CCJ")


def test_ordinary_row_lists_only_itself() -> None:
    vm = view_model_for(_people_with(_CCO), Currency.CAD, _FX)
    assert vm.rows[0].listings == ("CCO",)


def _people_with(*holdings: Holding) -> tuple[Person, ...]:
    account = Account(
        id="a1",
        person_id="p1",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(Currency.CAD),
        holdings=holdings,
    )
    return (Person(id="p1", name="P", accounts=(account,)),)


# --------------------------------------------------------------------------- #
# Account split (the Accounts column)
# --------------------------------------------------------------------------- #


def _split(**values: str) -> UnifiedHolding:
    by_type = {AccountType[k.upper()]: Money.of(v, Currency.CAD) for k, v in values.items()}
    total = sum(by_type.values(), Money.zero(Currency.CAD))
    return UnifiedHolding(
        symbol="X",
        asset_class=AssetClass.EQUITY,
        total_quantity=Decimal("1"),
        total_market_value=total,
        value_by_account_type=by_type,
    )


@pytest.mark.parametrize(
    ("account_type", "bucket"),
    [
        (AccountType.TFSA, AccountBucket.TFSA),
        (AccountType.RRSP, AccountBucket.RRSP),
        (AccountType.SPOUSAL_RRSP, AccountBucket.RRSP),
        (AccountType.FHSA, AccountBucket.FHSA),
        (AccountType.MARGIN, AccountBucket.NON_REGISTERED),
        (AccountType.CASH, AccountBucket.NON_REGISTERED),
        (AccountType.MANAGED, AccountBucket.OTHER),
        (AccountType.GIC, AccountBucket.OTHER),
    ],
)
def test_every_account_type_has_a_bucket(account_type: AccountType, bucket: AccountBucket) -> None:
    assert account_bucket(account_type) is bucket


def test_account_mix_is_fractions_largest_first() -> None:
    mix = _account_mix(_split(tfsa="25", rrsp="50", margin="25"))
    assert mix == (
        (AccountBucket.RRSP, Decimal("0.5")),
        (AccountBucket.TFSA, Decimal("0.25")),  # ties keep the fixed group order
        (AccountBucket.NON_REGISTERED, Decimal("0.25")),
    )
    assert sum(share for _, share in mix) == 1


def test_spousal_and_regular_rrsp_share_one_slice() -> None:
    mix = _account_mix(_split(rrsp="30", spousal_rrsp="30", tfsa="40"))
    assert dict(mix) == {AccountBucket.RRSP: Decimal("0.6"), AccountBucket.TFSA: Decimal("0.4")}


def test_account_mix_is_empty_with_nothing_to_split() -> None:
    assert _account_mix(_split()) == ()
    assert _account_mix(_split(tfsa="0")) == ()


def test_account_mix_text() -> None:
    row = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("1"),
        value=Money.of("1", CAD),
        allocation=Decimal("0"),
        account_mix=(
            (AccountBucket.TFSA, Decimal("0.625")),
            (AccountBucket.RRSP, Decimal("0.375")),
        ),
    )
    assert row.account_mix_text == "TFSA 62% · RRSP 38%"
    assert replace(row, account_mix=()).account_mix_text == "—"


def test_account_mix_follows_the_sidebar_selection() -> None:
    tfsa_lot = replace(_CCO, symbol="CCO.TO")
    people = (
        Person(
            id="p1",
            name="P",
            accounts=(
                Account(
                    id="tfsa",
                    person_id="p1",
                    institution=Institution.QUESTRADE,
                    account_type=AccountType.TFSA,
                    cash=Money.zero(Currency.CAD),
                    holdings=(tfsa_lot,),
                ),
                Account(
                    id="rrsp",
                    person_id="p1",
                    institution=Institution.QUESTRADE,
                    account_type=AccountType.RRSP,
                    cash=Money.zero(Currency.CAD),
                    holdings=(tfsa_lot,),
                ),
            ),
        ),
    )
    both = view_model_for(people, Currency.CAD, _FX)
    assert dict(both.rows[0].account_mix) == {
        AccountBucket.TFSA: Decimal("0.5"),
        AccountBucket.RRSP: Decimal("0.5"),
    }
    only_tfsa = view_model_for(people, Currency.CAD, _FX, account_ids=frozenset({"tfsa"}))
    assert only_tfsa.rows[0].account_mix == ((AccountBucket.TFSA, Decimal("1")),)


# --------------------------------------------------------------------------- #
# Lots with no cost on record (book value 0)
# --------------------------------------------------------------------------- #


def test_no_cost_on_record_shows_a_dash_not_zero() -> None:
    # Shares transferred in from another broker often arrive with no book value.
    holding = _cost_source("NASDAQ", "10", "0", Currency.USD)
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    assert _native_avg_cost(unified, _FX) is None
    assert not _avg_cost_is_partial(unified)  # nothing is known, so nothing is partial


def test_lots_without_a_cost_do_not_drag_the_average_down() -> None:
    sources = (
        _cost_source("NASDAQ", "10", "500", Currency.USD),  # $50/share, on record
        _cost_source("NASDAQ", "30", "0", Currency.USD),  # transferred in, no cost
    )
    unified = merge_holdings(sources, Currency.CAD, _FX)[0]
    # $50, not 500 / 40 = $12.50 as if 30 shares had been free.
    assert _native_avg_cost(unified, _FX) == Money(Decimal("50"), Currency.USD)
    assert _avg_cost_is_partial(unified)


def test_partial_average_is_marked_in_the_text() -> None:
    row = HoldingRow(
        symbol="X",
        asset_class="equity",
        quantity=Decimal("40"),
        value=Money.of("1", CAD),
        allocation=Decimal("0"),
        avg_cost_native=Money(Decimal("50"), Currency.USD),
        avg_cost_partial=True,
    )
    assert row.avg_cost_text == "$50.00 USD *"


def test_fully_costed_position_is_not_partial() -> None:
    sources = (
        _cost_source("NASDAQ", "10", "500", Currency.USD),
        _cost_source("NASDAQ", "30", "1200", Currency.USD),
    )
    unified = merge_holdings(sources, Currency.CAD, _FX)[0]
    assert not _avg_cost_is_partial(unified)


@pytest.mark.parametrize(
    "account_type", [AccountType.RESP, AccountType.LIRA, AccountType.RRIF, AccountType.OTHER]
)
def test_newer_account_types_fall_in_the_other_slice(account_type: AccountType) -> None:
    assert account_bucket(account_type) is AccountBucket.OTHER


def test_52_week_gap_for_a_penny_stock_is_not_rounded_to_the_cent() -> None:
    # A CAD-priced row whose only high is in USD (an old cache, or a merged
    # interlisting): converting the high to whole cents first skewed the gap.
    holding = Holding(
        symbol="PENNY",
        exchange="TSX-V",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("1000"),
        book_value=Money.of("500", Currency.CAD),
        market_value=Money.of("500", Currency.CAD),  # 0.50 CAD/share
        high_52w=Money.of("0.4999", Currency.USD),  # x1.376 = 0.68786 CAD
    )
    unified = merge_holdings((holding,), Currency.CAD, _FX)[0]
    exact = (Decimal("0.4999") * Decimal("1.376") - Decimal("0.5")) / (
        Decimal("0.4999") * Decimal("1.376")
    )
    assert _high_52w_pct(unified, _FX) == exact  # 27.31%, not 27.54% via 0.69


# --------------------------------------------------------------------------- #
# Tax fit: each person's income range applies to their own holdings
# --------------------------------------------------------------------------- #


def test_each_person_is_taxed_at_their_own_range() -> None:
    from moneytor.tax.fit import Priority
    from moneytor.tax.rates import ONTARIO_2026

    def person(pid: str, name: str) -> Person:
        stock = Holding(
            symbol=f"DIV{pid.upper()}",
            exchange="TSX",
            asset_class=AssetClass.EQUITY,
            quantity=Decimal("100"),
            book_value=Money.of("10000", Currency.CAD),
            market_value=Money.of("10000", Currency.CAD),
            dividend_yield=Decimal("0.04"),
        )
        account = Account(
            id=f"m-{pid}",
            person_id=pid,
            institution=Institution.QUESTRADE,
            account_type=AccountType.MARGIN,
            cash=Money.zero(Currency.CAD),
            holdings=(stock,),
        )
        return Person(id=pid, name=name, accounts=(account,))

    brackets = {
        "high": ONTARIO_2026.get("on2026-258482"),
        "low": ONTARIO_2026.get("on2026-58523"),
    }
    vm = view_model_for(
        (person("high", "Alex"), person("low", "Sam")), Currency.CAD, _FX, tax_brackets=brackets
    )
    fits = {r.symbol: r.tax_fit for r in vm.rows}
    assert fits["DIVHIGH"].priority is Priority.HIGH  # 4% x 39.34%
    assert fits["DIVLOW"].priority is Priority.LOW  # 4% x 6.39%
    assert fits["DIVHIGH"].holder == "Alex"


def test_rows_carry_a_tax_fit_even_without_brackets() -> None:
    vm = view_model_for(_people(), CAD, PROVIDER)
    assert all(r.tax_fit is not None for r in vm.rows)
    assert all(r.tax_fit.priority is None for r in vm.rows)


# --------------------------------------------------------------------------- #
# Prices and 52-week highs when a rate or a price is missing
# --------------------------------------------------------------------------- #


def test_a_price_only_reported_in_cad_needs_a_provider() -> None:
    # An NYSE listing (native USD) reported only in CAD can't be priced without FX.
    unified = merge_holdings((_mixed_source("NYSE", "2", "100", CAD),), CAD, _FX)[0]
    assert _native_unit_price(unified, None) is None
    assert _native_unit_price(unified, _FX) is not None


def test_no_gap_without_a_price() -> None:
    unified = merge_holdings((_mixed_source("NYSE", "0", "0", USD),), CAD, _FX)[0]
    assert _high_52w_pct(unified, _FX) is None


def test_a_high_in_another_currency_needs_a_provider() -> None:
    source = replace(_mixed_source("", "2", "100", CAD), high_52w=Money.of("80", USD))
    unified = merge_holdings((source,), CAD, _FX)[0]
    assert _high_52w_pct(unified, None) is None
    zero_rate = StaticFxProvider(rates={(USD, CAD): Decimal("0")})
    assert _high_52w_pct(unified, zero_rate) is None  # converts to zero: no gap


def test_a_person_with_no_selected_accounts_is_left_out() -> None:
    from moneytor.presentation.viewmodels import filter_people

    other = Person(id="sam", name="Sam", accounts=_people()[0].accounts[:1])
    people = (*_people(), replace(other, accounts=()))
    kept = filter_people(people, frozenset({"qt-tfsa-casey"}))
    assert [p.id for p in kept] == ["casey"]
