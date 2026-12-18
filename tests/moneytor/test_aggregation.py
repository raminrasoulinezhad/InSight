# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Tests for the aggregation engine (Phase 5)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

import moneytor
from moneytor.aggregation import (
    DEFAULT_SECTORS,
    EQUIVALENT_LISTINGS,
    GICS_SECTORS,
    AssetMap,
    SectorMap,
    account_value,
    allocation_by_symbol,
    annual_dividend_income,
    annual_gic_interest,
    apply_sector_map,
    build_snapshot,
    gic_interest_rate,
    merge_holdings,
    normalize_sector,
    person_value,
    totals_by_currency,
    value_by_account_type,
)
from moneytor.aggregation.normalize import KNOWN_EXCHANGE_SUFFIXES
from moneytor.connectors import load_accounts
from moneytor.domain import (
    AccountType,
    AssetClass,
    Currency,
    Holding,
    Institution,
    Money,
    Person,
)
from moneytor.domain.models import Account
from moneytor.fx import StaticFxProvider
from moneytor.fx.convert import convert

CAD = Currency.CAD
USD = Currency.USD
FIXTURE = Path(moneytor.__file__).parent / "mock_accounts.json"

PROVIDER = StaticFxProvider(rates={(USD, CAD): Decimal("1.35"), (CAD, USD): Decimal("0.74")})


def _holding(symbol: str, exchange: str, currency: Currency, qty: str, mv: str) -> Holding:
    return Holding(
        symbol=symbol,
        exchange=exchange,
        asset_class=AssetClass.EQUITY,
        quantity=Decimal(qty),
        book_value=Money.of("0", currency),
        market_value=Money.of(mv, currency),
    )


# --------------------------------------------------------------------------- #
# Normalization
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("SHOP.TO", "SHOP"),
        ("shop.to", "SHOP"),
        ("ABC.VN", "ABC"),  # TSX Venture venue suffix stripped
        ("BRK.B", "BRK.B"),  # share-class dot preserved
        ("AAPL", "AAPL"),
        (" vfv.to ", "VFV"),
    ],
)
def test_canonical_symbol(raw: str, expected: str) -> None:
    assert AssetMap().canonical(raw) == expected


def test_asset_map_override_wins() -> None:
    amap = AssetMap(overrides={"shop.to": "SHOP", "SHOPIFY": "SHOP"})
    assert amap.canonical("SHOPIFY") == "SHOP"
    assert amap.canonical("SHOP.TO") == "SHOP"


# --------------------------------------------------------------------------- #
# Merge
# --------------------------------------------------------------------------- #


def test_merge_unifies_same_asset_across_exchanges_and_currencies() -> None:
    holdings = [
        _holding("SHOP.TO", "TSX", CAD, "10", "1000.00"),
        _holding("SHOP", "NYSE", USD, "5", "400.00"),  # 400 USD -> 540 CAD
    ]
    unified = merge_holdings(holdings, CAD, PROVIDER)
    assert len(unified) == 1
    shop = unified[0]
    assert shop.symbol == "SHOP"
    assert shop.total_quantity == Decimal("15")
    assert shop.total_market_value == Money.of("1540.00", CAD)
    assert len(shop.sources) == 2


def test_annual_dividend_income_sums_yield_times_value_in_display_currency() -> None:
    cad = replace(
        _holding("VFV", "TSX", CAD, "25", "3100.00"), dividend_yield=Decimal("0.012")
    )  # 3100 * 0.012 = 37.20 CAD
    usd = replace(
        _holding("AAPL", "NASDAQ", USD, "5", "950.75"), dividend_yield=Decimal("0.005")
    )  # 950.75 USD -> 1283.51 CAD; * 0.005 = 6.4176 CAD
    no_yield = _holding("SHOP", "TSX", CAD, "10", "1200.50")  # no dividend -> contributes 0
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(CAD),
        holdings=(cad, usd, no_yield),
    )
    snapshot = build_snapshot((Person(id="p", name="P", accounts=(account,)),), CAD, PROVIDER)
    assert annual_dividend_income(snapshot) == Money.of("43.62", CAD)


def test_annual_dividend_income_zero_without_yields() -> None:
    holdings = (_holding("SHOP", "TSX", CAD, "10", "1200.50"),)
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(CAD),
        holdings=holdings,
    )
    snapshot = build_snapshot((Person(id="p", name="P", accounts=(account,)),), CAD, PROVIDER)
    assert annual_dividend_income(snapshot) == Money.zero(CAD)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Oaken GIC 4.50% 2027", Decimal("0.045")),
        ("GIC 3% 1yr", Decimal("0.03")),
        ("Tangerine GIC 5.25 % cashable", Decimal("0.0525")),
        ("GIC-2026", None),  # no rate encoded
        ("plain savings", None),
        ("GIC 3% bonus 4%", Decimal("0.03")),  # first percentage wins
        ("GIC\t5%\t2027", Decimal("0.05")),  # tab whitespace
        ("GIC 03% 1yr", Decimal("0.03")),  # leading zero
        ("GIC 0% promo", Decimal("0")),  # explicit zero rate
        ("", None),  # empty string
    ],
)
def test_gic_interest_rate_parsing(text: str, expected: Decimal | None) -> None:
    assert gic_interest_rate(text) == expected


def test_annual_gic_interest_sums_rate_times_value_in_display_currency() -> None:
    # Rate parsed from the name; value FX-converted to the display currency.
    cad_gic = replace(
        _holding("GIC-OAKEN", "", CAD, "1", "2000.00"),
        asset_class=AssetClass.GIC,
        name="Oaken GIC 4.50% 2027",
    )  # 2000 * 0.045 = 90.00 CAD
    usd_gic = replace(
        _holding("GIC-USD", "", USD, "1", "1000.00"),
        asset_class=AssetClass.GIC,
        name="US GIC 2.00%",
    )  # 1000 USD -> 1350 CAD; * 0.02 = 27.00 CAD
    no_rate = replace(
        _holding("GIC-PLAIN", "", CAD, "1", "500.00"), asset_class=AssetClass.GIC
    )  # no rate in name/symbol -> contributes 0
    equity = _holding("SHOP", "TSX", CAD, "10", "1200.50")  # not a GIC -> ignored
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.GIC,
        cash=Money.zero(CAD),
        holdings=(cad_gic, usd_gic, no_rate, equity),
    )
    snapshot = build_snapshot((Person(id="p", name="P", accounts=(account,)),), CAD, PROVIDER)
    assert annual_gic_interest(snapshot) == Money.of("117.00", CAD)


def test_annual_gic_interest_includes_fixed_income_gics() -> None:
    # Questrade/Wealthsimple file GICs as Bond -> FIXED_INCOME, with the rate in
    # the name. These must still count toward GIC interest.
    gic = replace(
        _holding("5VZCXB2CACAD", "", CAD, "1", "12800.00"),
        asset_class=AssetClass.FIXED_INCOME,
        name="HSLC HOME TRUST COMPANY MAT 07/08/2026 2.55% 90D",
    )  # 12800 * 0.0255 = 326.40 CAD
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.zero(CAD),
        holdings=(gic,),
    )
    snapshot = build_snapshot((Person(id="p", name="P", accounts=(account,)),), CAD, PROVIDER)
    assert annual_gic_interest(snapshot) == Money.of("326.40", CAD)


def test_merge_is_order_independent() -> None:
    a = _holding("SHOP.TO", "TSX", CAD, "10", "1000.00")
    b = _holding("SHOP", "NYSE", USD, "5", "400.00")
    forward = merge_holdings([a, b], CAD, PROVIDER)
    reverse = merge_holdings([b, a], CAD, PROVIDER)
    assert forward[0].total_market_value == reverse[0].total_market_value
    assert forward[0].total_quantity == reverse[0].total_quantity


def test_merge_collapses_venue_suffix_and_fills_missing_metadata() -> None:
    # Same asset from two sources: one carries the name, the other the sector.
    venue = replace(
        _holding("ABC.VN", "TSXV", CAD, "10", "100.00"), name="Alpha Beta Corp", sector=""
    )
    plain = replace(_holding("ABC", "TSX", CAD, "5", "50.00"), name="", sector="Energy")
    unified = merge_holdings([venue, plain], CAD, PROVIDER)
    assert len(unified) == 1
    abc = unified[0]
    assert abc.symbol == "ABC"  # .VN suffix stripped, merged with plain "ABC"
    assert abc.total_quantity == Decimal("15")
    assert abc.name == "Alpha Beta Corp"  # filled from the source that has it
    assert abc.sector == "Energy"  # filled from the other source


def test_merge_results_sorted_by_symbol() -> None:
    holdings = [
        _holding("VFV", "TSX", CAD, "1", "10"),
        _holding("AAPL", "NASDAQ", USD, "1", "10"),
    ]
    unified = merge_holdings(holdings, CAD, PROVIDER)
    assert [u.symbol for u in unified] == ["AAPL", "VFV"]


# --------------------------------------------------------------------------- #
# Rollups & reconciliation
# --------------------------------------------------------------------------- #


def _fixture_people() -> tuple[Person, ...]:
    accounts = load_accounts(FIXTURE)
    return (Person(id="casey", name="Casey", accounts=accounts),)


def test_totals_by_currency_reconciles_to_sources() -> None:
    totals = totals_by_currency(_fixture_people())
    # CAD: cash 1500 + SHOP 1200.50 + VFV 3100 + GIC 2000 = 7800.50
    # USD: cash 300 + AAPL 950.75 = 1250.75
    assert totals[CAD] == Money.of("7800.50", CAD)
    assert totals[USD] == Money.of("1250.75", USD)


def test_account_value_cross_currency() -> None:
    accounts = load_accounts(FIXTURE)
    usd_account = accounts[1]  # margin, USD
    # (300 + 950.75) USD * 1.35 = 1688.5125 -> 1688.51
    assert account_value(usd_account, CAD, PROVIDER) == Money.of("1688.51", CAD)


def test_person_value_sums_accounts() -> None:
    person = _fixture_people()[0]
    # CAD account 5800.50 + USD account 1688.51 (converted) + GIC account 2000 = 9489.01
    assert person_value(person, CAD, PROVIDER) == Money.of("9489.01", CAD)


def test_empty_account_value_is_cash_only() -> None:
    account = Account(
        id="x",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.CASH,
        cash=Money.of("42", CAD),
    )
    assert account_value(account, CAD, PROVIDER) == Money.of("42.00", CAD)


# --------------------------------------------------------------------------- #
# Snapshot & allocation
# --------------------------------------------------------------------------- #


def test_build_snapshot_end_to_end() -> None:
    snapshot = build_snapshot(_fixture_people(), CAD, PROVIDER, as_of="2026-06-06")
    assert snapshot.display_currency is CAD
    assert snapshot.as_of == "2026-06-06"
    symbols = {u.symbol for u in snapshot.unified_holdings}
    # Account cash is a line too (TFSA: CAD, margin: USD); the GIC account holds none.
    assert symbols == {"SHOP", "VFV", "AAPL", "GIC-OAKEN-2027", "CASH:CAD", "CASH:USD"}


def test_allocation_sums_to_one() -> None:
    snapshot = build_snapshot(_fixture_people(), CAD, PROVIDER)
    allocations = allocation_by_symbol(snapshot)
    assert sum(allocations.values()) == pytest.approx(Decimal("1"), abs=Decimal("0.001"))


def test_allocation_empty_portfolio() -> None:
    snapshot = build_snapshot((), CAD, PROVIDER)
    assert allocation_by_symbol(snapshot) == {}


# --------------------------------------------------------------------------- #
# Sector mapping
# --------------------------------------------------------------------------- #


def _person_with(holding: Holding) -> Person:
    account = Account(
        id="a1",
        person_id="p1",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(CAD),
        holdings=(holding,),
    )
    return Person(id="p1", name="P", accounts=(account,))


def test_sector_map_fills_only_empty_sectors() -> None:
    sector_map = SectorMap({"shop": "Information Technology", "vfv": "Diversified"})
    no_sector = _person_with(_holding("SHOP", "TSX", CAD, "1", "10"))
    already = _person_with(replace(_holding("VFV", "TSX", CAD, "1", "10"), sector="Broker Sector"))

    filled = apply_sector_map((no_sector, already), sector_map)
    assert filled[0].accounts[0].holdings[0].sector == "Information Technology"
    assert filled[1].accounts[0].holdings[0].sector == "Broker Sector"  # not overwritten


def test_etf_and_index_fund_names_are_classified_as_funds() -> None:
    # Wealthsimple files some ETFs as a generic type. The name is the signal,
    # and a fund is not equity: the exposure is whatever it holds.
    etf = replace(
        _holding("VTI", "NYSE", CAD, "1", "10"),
        asset_class=AssetClass.OTHER,
        name="Vanguard Total Stock Market ETF",
    )
    index = replace(
        _holding("XIC", "TSX", CAD, "1", "10"),
        name="iShares Core S&P/TSX Capped Composite Index Fund",
    )
    stock = replace(_holding("NFLX", "NASDAQ", CAD, "1", "10"), name="Netflix Inc")

    def kind(holding: Holding) -> AssetClass:
        people = apply_sector_map((_person_with(holding),), SectorMap())
        return people[0].accounts[0].holdings[0].asset_class

    assert kind(etf) is AssetClass.ETF
    assert kind(index) is AssetClass.ETF
    assert kind(stock) is AssetClass.EQUITY


def test_sector_map_unmapped_symbol_stays_empty() -> None:
    filled = apply_sector_map((_person_with(_holding("ZZZ", "TSX", CAD, "1", "10")),), SectorMap())
    assert filled[0].accounts[0].holdings[0].sector == ""


def test_sector_carried_into_unified_holding() -> None:
    holding = replace(_holding("SHOP", "TSX", CAD, "1", "10"), sector="Information Technology")
    unified = merge_holdings((holding,), CAD, PROVIDER)
    assert unified[0].sector == "Information Technology"


def test_cash_and_gic_use_distinct_synthetic_sectors() -> None:
    # Cash reports as "Cash"; GICs as the distinct "Cash-Equivalent" sector,
    # both overriding whatever (if anything) the broker supplied.
    cash = replace(
        _holding("CASH:USD", "", USD, "100", "100"),
        asset_class=AssetClass.CASH,
    )
    gic = replace(
        _holding("GIC-2026", "", CAD, "1", "5000"),
        asset_class=AssetClass.GIC,
        sector="Financials",  # broker classification is ignored
    )
    unified = {u.symbol: u for u in merge_holdings((cash, gic), CAD, PROVIDER)}
    assert unified["CASH:USD"].sector == "Cash"
    assert unified["GIC-2026"].sector == "Cash-Equivalent"


@pytest.mark.parametrize("symbol", ["GOLD", "gold", "IAUM"])
def test_bullion_symbols_classified_as_bullion(symbol: str) -> None:
    holding = replace(_holding(symbol, "", CAD, "1", "100"), sector="Materials")
    unified = merge_holdings((holding,), CAD, PROVIDER)
    assert unified[0].sector == "Bullion"


def test_sector_map_matches_exchange_suffixed_tickers() -> None:
    # The brokers report "CVE.TO" while merge_holdings groups under the
    # canonical "CVE", so an override keyed either way must hit. This silently
    # did nothing before, leaving Cenovus (and every other .TO holding whose
    # sector the user had supplied) classified as Unknown.
    sector_map = SectorMap({"CVE": "Energy", "FNV.TO": "Materials"})
    people = (
        _person_with(_holding("CVE.TO", "TSX", CAD, "1", "10")),
        _person_with(_holding("FNV", "TSX", CAD, "1", "10")),
    )

    filled = apply_sector_map(people, sector_map)
    assert filled[0].accounts[0].holdings[0].sector == "Energy"
    assert filled[1].accounts[0].holdings[0].sector == "Materials"


def test_share_class_suffix_is_not_stripped_for_lookup() -> None:
    # ".A"/".UN" denote a share class or trust unit, not a listing venue, so
    # they must stay part of the key — TECK.A and TECK.B are distinct listings.
    sector_map = SectorMap({"TECK.A": "Materials"})
    people = (_person_with(_holding("TECK.B", "TSX", CAD, "1", "10")),)
    filled = apply_sector_map(people, sector_map)
    assert filled[0].accounts[0].holdings[0].sector == ""


def test_broker_sector_propagates_to_the_same_ticker_elsewhere() -> None:
    # Questrade classifies, Wealthsimple does not. One account's broker data
    # must fill the other's gap and outrank the map, whatever the ordering —
    # merge_holdings takes the first non-empty sector among a symbol's sources.
    sector_map = SectorMap({"DOL": "Consumer Discretionary"})
    unclassified = _person_with(_holding("DOL.TO", "TSX", CAD, "1", "10"))
    reported = replace(_holding("DOL", "TSX", CAD, "1", "10"), sector="Consumer Defensive")
    classified = _person_with(reported)

    for people in ((unclassified, classified), (classified, unclassified)):
        filled = apply_sector_map(people, sector_map)
        sectors = {h.sector for p in filled for a in p.accounts for h in a.holdings}
        assert sectors == {"Consumer Staples"}  # normalized broker value, not the map


def test_existing_sectors_are_renormalized() -> None:
    # Questrade emits both "Industrial" and "Industrials", which split one
    # sector across two donut slices. Cached snapshots hold the raw value, so
    # the fix has to reach non-empty sectors too, not just fill blanks.
    stale = _person_with(replace(_holding("WCN", "TSX", CAD, "1", "10"), sector="Industrial"))
    filled = apply_sector_map((stale,), SectorMap())
    assert filled[0].accounts[0].holdings[0].sector == "Industrials"


@pytest.mark.parametrize(
    ("asset_class", "expected"),
    [
        (AssetClass.CASH, "Cash"),
        (AssetClass.GIC, "Cash-Equivalent"),
        # Neither broker exposes a GIC type; both file GICs as a bond.
        (AssetClass.FIXED_INCOME, "Cash-Equivalent"),
        (AssetClass.CRYPTO, "Crypto"),
    ],
)
def test_non_equity_classes_get_a_synthetic_sector(asset_class: AssetClass, expected: str) -> None:
    holding = replace(_holding("XYZ", "", CAD, "1", "100"), asset_class=asset_class)
    assert merge_holdings((holding,), CAD, PROVIDER)[0].sector == expected


@pytest.mark.parametrize("symbol", ["BTC", "btc", "ETH"])
def test_coins_filed_as_other_are_classified_as_crypto(symbol: str) -> None:
    # Wealthsimple hands Bitcoin over as a plain "other" security.
    holding = replace(_holding(symbol, "", CAD, "1", "100"), asset_class=AssetClass.OTHER)
    assert merge_holdings((holding,), CAD, PROVIDER)[0].sector == "Crypto"


def test_bundled_defaults_are_canonical_gics_or_known_synthetics() -> None:
    allowed = set(GICS_SECTORS) | {"Commodities", "Bullion", "Crypto"}
    unknown = {s for s in DEFAULT_SECTORS.values() if s not in allowed}
    assert unknown == set()


def test_bundled_default_keys_carry_no_exchange_suffix() -> None:
    # SectorMap strips venue suffixes before lookup, so a key like "CVE.TO"
    # would be unreachable whenever the broker reports the bare ticker.
    suffixed = {k for k in DEFAULT_SECTORS if k.rpartition(".")[2] in KNOWN_EXCHANGE_SUFFIXES}
    assert suffixed == set()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("FinancialServices", "Financials"),
        ("BasicMaterials", "Materials"),
        ("ConsumerDefensive", "Consumer Staples"),
        ("Healthcare", "Health Care"),
        ("Technology", "Information Technology"),
        ("Energy", "Energy"),  # already canonical
        ("Information Technology", "Information Technology"),  # GICS passes through
        ("", ""),
        ("Something Novel", "Something Novel"),  # unknown passes through
    ],
)
def test_normalize_sector_maps_to_gics(raw: str, expected: str) -> None:
    assert normalize_sector(raw) == expected


# --------------------------------------------------------------------------- #
# Merge — additional numerical edge cases
# --------------------------------------------------------------------------- #


def test_merge_same_symbol_same_currency_sums_across_accounts() -> None:
    # The same security held in two accounts (same currency) must aggregate.
    unified = merge_holdings(
        [
            _holding("SHOP", "TSX", CAD, "10", "1000.00"),
            _holding("SHOP", "TSX", CAD, "15", "1500.00"),
        ],
        CAD,
        PROVIDER,
    )
    assert len(unified) == 1
    assert unified[0].total_quantity == Decimal("25")
    assert unified[0].total_market_value == Money.of("2500.00", CAD)


def test_merge_empty_input_returns_empty() -> None:
    assert merge_holdings([], CAD, PROVIDER) == ()


def test_merge_keeps_first_non_none_dividend_yield() -> None:
    # When sources disagree, the first non-None yield (in input order) wins.
    first_blank = replace(_holding("X", "TSX", CAD, "1", "10"), dividend_yield=None)
    has_yield = replace(_holding("X", "NYSE", USD, "1", "10"), dividend_yield=Decimal("0.03"))
    assert merge_holdings([first_blank, has_yield], CAD, PROVIDER)[0].dividend_yield == Decimal(
        "0.03"
    )
    conflicting_first = replace(
        _holding("X", "TSX", CAD, "1", "10"), dividend_yield=Decimal("0.02")
    )
    assert merge_holdings([conflicting_first, has_yield], CAD, PROVIDER)[
        0
    ].dividend_yield == Decimal("0.02")


def test_merge_takes_asset_class_from_first_member() -> None:
    equity = _holding("X", "TSX", CAD, "1", "10")  # EQUITY
    bond = replace(_holding("X", "TSX", CAD, "1", "10"), asset_class=AssetClass.FIXED_INCOME)
    assert merge_holdings([equity, bond], CAD, PROVIDER)[0].asset_class is AssetClass.EQUITY
    assert merge_holdings([bond, equity], CAD, PROVIDER)[0].asset_class is AssetClass.FIXED_INCOME


# --------------------------------------------------------------------------- #
# Allocation — division-by-zero, single symbol, precision
# --------------------------------------------------------------------------- #


def _snapshot_of(*holdings: Holding):
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(CAD),
        holdings=holdings,
    )
    return build_snapshot((Person(id="p", name="P", accounts=(account,)),), CAD, PROVIDER)


def test_allocation_single_symbol_is_one() -> None:
    alloc = allocation_by_symbol(_snapshot_of(_holding("AAA", "TSX", CAD, "1", "500")))
    assert alloc == {"AAA": Decimal("1.0000")}


def test_allocation_all_zero_values_returns_zeros_not_div_by_zero() -> None:
    alloc = allocation_by_symbol(
        _snapshot_of(_holding("AAA", "TSX", CAD, "1", "0"), _holding("BBB", "TSX", CAD, "1", "0"))
    )
    assert alloc == {"AAA": Decimal("0"), "BBB": Decimal("0")}


def test_allocation_respects_places_parameter() -> None:
    snapshot = _snapshot_of(
        _holding("AAA", "TSX", CAD, "1", "1"), _holding("BBB", "TSX", CAD, "1", "2")
    )
    alloc = allocation_by_symbol(snapshot, places=2)
    # 1/3 and 2/3 rounded to 2 places.
    assert alloc == {"AAA": Decimal("0.33"), "BBB": Decimal("0.67")}


# --------------------------------------------------------------------------- #
# Dividend / GIC interest — extra branches
# --------------------------------------------------------------------------- #


def test_annual_dividend_income_explicit_zero_yield_contributes_zero() -> None:
    holding = replace(_holding("AAA", "TSX", CAD, "1", "1000"), dividend_yield=Decimal("0"))
    assert annual_dividend_income(_snapshot_of(holding)) == Money.zero(CAD)


def test_annual_dividend_income_empty_snapshot_is_zero() -> None:
    assert annual_dividend_income(build_snapshot((), CAD, PROVIDER)) == Money.zero(CAD)


def test_annual_gic_interest_falls_back_to_rate_in_symbol() -> None:
    # Rate absent from the name but present in the symbol -> still counted.
    gic = replace(
        _holding("GIC 3% 2026", "", CAD, "1", "1000.00"),
        asset_class=AssetClass.GIC,
        name="Generic GIC",
    )
    assert annual_gic_interest(_snapshot_of(gic)) == Money.of("30.00", CAD)


def test_annual_gic_interest_empty_snapshot_is_zero() -> None:
    assert annual_gic_interest(build_snapshot((), CAD, PROVIDER)) == Money.zero(CAD)


# --------------------------------------------------------------------------- #
# Account / person / totals — extra rollup cases
# --------------------------------------------------------------------------- #


def test_account_value_converts_mixed_currency_holdings() -> None:
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.of("100", CAD),
        holdings=(_holding("C", "TSX", CAD, "1", "500"), _holding("U", "NYSE", USD, "1", "300")),
    )
    # 100 CAD + 500 CAD + (300 USD * 1.35 = 405) = 1005.00 CAD
    assert account_value(account, CAD, PROVIDER) == Money.of("1005.00", CAD)


def test_person_value_with_no_accounts_is_zero() -> None:
    person = Person(id="p", name="P", accounts=())
    assert person_value(person, CAD, PROVIDER) == Money.zero(CAD)


def test_totals_by_currency_empty_people_is_empty() -> None:
    assert totals_by_currency(()) == {}


def test_totals_by_currency_sums_duplicate_currency_across_accounts() -> None:
    def cad_account(id_: str, cash: str) -> Account:
        return Account(
            id=id_,
            person_id="p",
            institution=Institution.QUESTRADE,
            account_type=AccountType.TFSA,
            cash=Money.of(cash, CAD),
            holdings=(_holding("AAA", "TSX", CAD, "1", "100"),),
        )

    person = Person(id="p", name="P", accounts=(cad_account("a", "10"), cad_account("b", "20")))
    totals = totals_by_currency((person,))
    # cash 10 + 20 + holdings 100 + 100 = 230
    assert totals[CAD] == Money.of("230", CAD)


# --------------------------------------------------------------------------- #
# Snapshot — asset map applied during merge
# --------------------------------------------------------------------------- #


def test_asset_map_from_file_loads_overrides(tmp_path: Path) -> None:
    path = tmp_path / "assets.json"
    path.write_text('{"SHOP.TO": "SHOP", "shopify": "SHOP"}', encoding="utf-8")
    amap = AssetMap.from_file(path)
    assert amap.canonical("SHOPIFY") == "SHOP"
    assert amap.canonical("SHOP.TO") == "SHOP"


def test_asset_map_from_file_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "assets.json"
    path.write_text('["not", "an", "object"]', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a JSON object"):
        AssetMap.from_file(path)


def test_sector_map_from_file_loads_and_normalizes(tmp_path: Path) -> None:
    path = tmp_path / "sectors.json"
    path.write_text('{"AAPL": "Technology"}', encoding="utf-8")
    smap = SectorMap.from_file(path)
    assert smap.get("aapl") == "Information Technology"  # normalized to GICS


def test_sector_map_from_file_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "sectors.json"
    path.write_text('"just a string"', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a JSON object"):
        SectorMap.from_file(path)


def test_build_snapshot_applies_asset_map_override() -> None:
    account = Account(
        id="a",
        person_id="p",
        institution=Institution.QUESTRADE,
        account_type=AccountType.TFSA,
        cash=Money.zero(CAD),
        holdings=(
            _holding("SHOPIFY", "TSX", CAD, "1", "10"),
            _holding("SHOP", "TSX", CAD, "1", "10"),
        ),
    )
    snapshot = build_snapshot(
        (Person(id="p", name="P", accounts=(account,)),),
        CAD,
        PROVIDER,
        asset_map=AssetMap({"SHOPIFY": "SHOP"}),
    )
    assert [u.symbol for u in snapshot.unified_holdings] == ["SHOP"]
    assert snapshot.unified_holdings[0].total_quantity == Decimal("2")


# --------------------------------------------------------------------------- #
# One company, two tickers (interlisted under different symbols)
# --------------------------------------------------------------------------- #


def test_groups_map_every_ticker_onto_the_first() -> None:
    asset_map = AssetMap.from_groups([["CCO", "CCJ"]])
    assert {asset_map.canonical(s) for s in ("CCO", "CCO.TO", "ccj", "CCJ.US")} == {"CCO"}


def test_group_tickers_may_be_written_with_a_suffix() -> None:
    asset_map = AssetMap.from_groups([["CCO.TO", "CCJ"]])
    assert asset_map.canonical("CCJ") == "CCO"
    assert asset_map.canonical("CCO") == "CCO"


def test_single_ticker_and_blank_groups_are_ignored() -> None:
    asset_map = AssetMap.from_groups([["SHOP"], [], ["  ", "CVE"]])
    assert asset_map.overrides == {}


def test_a_ticker_in_two_groups_keeps_its_first() -> None:
    # A later (user) group must not silently pull CCJ away from Cameco.
    asset_map = AssetMap.from_groups([["CCO", "CCJ"], ["XYZ", "CCJ"]])
    assert asset_map.canonical("CCJ") == "CCO"
    assert asset_map.canonical("XYZ") == "XYZ"


def test_groups_from_file_reads_a_list_of_lists(tmp_path: Path) -> None:
    path = tmp_path / "listings.json"
    path.write_text('[["CCO", "CCJ"], ["FVI", "FSM"]]', encoding="utf-8")
    assert AssetMap.groups_from_file(path) == [["CCO", "CCJ"], ["FVI", "FSM"]]


@pytest.mark.parametrize("content", ['{"CCO": "CCJ"}', '["CCO", "CCJ"]', "[[1, 2]]", '[["A"], 3]'])
def test_groups_from_file_rejects_other_shapes(tmp_path: Path, content: str) -> None:
    path = tmp_path / "listings.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="list of lists"):
        AssetMap.groups_from_file(path)


def test_interlisted_merge_sums_shares_and_converted_value() -> None:
    cco = _holding("CCO.TO", "TSX", CAD, "10", "1100.00")  # 110 CAD/share
    ccj = _holding("CCJ", "NYSE", USD, "4", "320.00")  # 80 USD/share
    unified = merge_holdings((cco, ccj), CAD, PROVIDER, AssetMap.from_groups([["CCO", "CCJ"]]))

    assert len(unified) == 1
    cameco = unified[0]
    assert cameco.symbol == "CCO"
    assert cameco.total_quantity == Decimal("14")
    expected = Money.of("1100.00", CAD) + convert(Money.of("320.00", USD), CAD, PROVIDER)
    assert cameco.total_market_value == expected.quantize()


def test_interlisted_merge_never_changes_the_portfolio_total() -> None:
    holdings = (
        _holding("CCO.TO", "TSX", CAD, "10", "1100.00"),
        _holding("CCJ", "NYSE", USD, "4", "320.00"),
        _holding("FVI", "TSX", CAD, "100", "1284.00"),
        _holding("FSM", "NYSE", USD, "50", "458.50"),
        _holding("SHOP", "TSX", CAD, "2", "300.00"),
    )
    groups = AssetMap.from_groups(EQUIVALENT_LISTINGS)

    def total(asset_map: AssetMap) -> Money:
        merged = merge_holdings(holdings, CAD, PROVIDER, asset_map)
        return sum((u.total_market_value for u in merged), Money.zero(CAD))

    assert total(groups) == total(AssetMap())
    assert len(merge_holdings(holdings, CAD, PROVIDER, groups)) == 3


def test_bundled_listing_groups_are_well_formed() -> None:
    seen: set[str] = set()
    for group in EQUIVALENT_LISTINGS:
        assert len(group) >= 2
        for ticker in group:
            # Written bare: a venue suffix would make the display ticker "CCO.TO".
            assert ticker == ticker.strip().upper()
            assert ticker.rpartition(".")[2] not in KNOWN_EXCHANGE_SUFFIXES
            assert ticker not in seen, f"{ticker} appears in two groups"
            seen.add(ticker)


# --------------------------------------------------------------------------- #
# Value per account type (the Accounts column's input)
# --------------------------------------------------------------------------- #


def _account(account_id: str, account_type: AccountType, *holdings: Holding) -> Account:
    return Account(
        id=account_id,
        person_id="p1",
        institution=Institution.QUESTRADE,
        account_type=account_type,
        cash=Money.zero(CAD),
        holdings=holdings,
    )


def test_value_by_account_type_sums_each_type_in_the_target_currency() -> None:
    people = (
        Person(
            id="p1",
            name="P",
            accounts=(
                _account("a", AccountType.TFSA, _holding("SHOP", "TSX", CAD, "1", "100")),
                _account("b", AccountType.TFSA, _holding("SHOP.TO", "TSX", CAD, "1", "50")),
                _account("c", AccountType.RRSP, _holding("SHOP", "NYSE", USD, "1", "100")),
            ),
        ),
    )
    values = value_by_account_type(people, CAD, PROVIDER)
    assert values["SHOP"][AccountType.TFSA] == Money.of("150", CAD)
    assert values["SHOP"][AccountType.RRSP] == convert(Money.of("100", USD), CAD, PROVIDER)


def test_value_by_account_type_follows_listing_merges() -> None:
    people = (
        Person(
            id="p1",
            name="P",
            accounts=(
                _account("a", AccountType.TFSA, _holding("CCO.TO", "TSX", CAD, "1", "110")),
                _account("b", AccountType.MARGIN, _holding("CCJ", "NYSE", USD, "1", "80")),
            ),
        ),
    )
    values = value_by_account_type(people, CAD, PROVIDER, AssetMap.from_groups([["CCO", "CCJ"]]))
    assert set(values) == {"CCO"}
    assert set(values["CCO"]) == {AccountType.TFSA, AccountType.MARGIN}


def test_snapshot_holdings_carry_a_split_that_sums_to_their_value() -> None:
    snapshot = build_snapshot(_fixture_people(), CAD, PROVIDER)
    for unified in snapshot.unified_holdings:
        split = sum(unified.value_by_account_type.values(), Money.zero(CAD))
        assert split.quantize() == unified.total_market_value
