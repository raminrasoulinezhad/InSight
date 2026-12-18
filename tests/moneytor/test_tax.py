# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""The tax-rate table and the per-holding tax-fit model.

Several expectations are the worked figures quoted in
docs/research/which-account-for-which-investment.md, so the guide and the code
cannot drift apart unnoticed.
"""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise

import pytest

from moneytor.domain.enums import AccountType, AssetClass, Currency
from moneytor.domain.money import Money
from moneytor.tax.fit import (
    AccountKind,
    Income,
    Placement,
    Priority,
    TaxKind,
    account_kind,
    classify,
    evaluate,
    gic_break_even,
    shelter_benefit,
    yearly_tax,
)
from moneytor.tax.rates import ONTARIO_2026

CAD = Currency.CAD
LOW = ONTARIO_2026.get("on2026-58523")  # $58,523 - $94,907
MID = ONTARIO_2026.get("on2026-117045")  # $117,045 - $150,000
TOP = ONTARIO_2026.get("on2026-258482")  # over $258,482
assert LOW and MID and TOP


def _pct(value: str) -> Decimal:
    return Decimal(value) / 100


# --------------------------------------------------------------------------- #
# Rates table
# --------------------------------------------------------------------------- #


def test_brackets_cover_every_income_without_gaps() -> None:
    brackets = ONTARIO_2026.brackets
    assert brackets[0].low == 0
    assert brackets[-1].high is None
    for below, above in pairwise(brackets):
        assert below.high == above.low


def test_published_2026_rates() -> None:
    assert (TOP.ordinary, TOP.capital_gains, TOP.eligible_dividends) == (
        _pct("53.53"),
        _pct("26.76"),
        _pct("39.34"),
    )
    assert (MID.ordinary, MID.capital_gains, MID.eligible_dividends) == (
        _pct("43.41"),
        _pct("21.70"),
        _pct("25.38"),
    )


def test_rates_rise_with_income_and_gains_are_half_taxed() -> None:
    brackets = ONTARIO_2026.brackets
    for below, above in pairwise(brackets):
        assert below.ordinary < above.ordinary
        assert below.eligible_dividends < above.eligible_dividends
    for b in brackets:  # half the gain is taxable, rounded to 0.01%
        assert abs(b.capital_gains - b.ordinary / 2) <= Decimal("0.0001")


def test_keys_are_unique_and_unknown_keys_are_none() -> None:
    keys = [b.key for b in ONTARIO_2026.brackets]
    assert len(set(keys)) == len(keys)
    assert ONTARIO_2026.get("nonsense") is None
    assert ONTARIO_2026.get(None) is None


def test_labels_read_naturally() -> None:
    labels = [b.label for b in ONTARIO_2026.brackets]
    assert labels[0] == "Up to $53,891"
    assert labels[6] == "$117,045 \N{EN DASH} $150,000"
    assert labels[-1] == "Over $258,482"


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("args", "kind", "income"),
    [
        (
            (AssetClass.EQUITY, "Energy", "TOO", False, _pct("4"), None),
            TaxKind.CDN_DIVIDEND,
            Income(cdn_dividends=_pct("4")),
        ),
        (
            (AssetClass.EQUITY, "Energy", "TOO", False, _pct("0.5"), None),
            TaxKind.GROWTH,
            Income(cdn_dividends=_pct("0.5")),
        ),
        (
            (AssetClass.EQUITY, "Health Care", "XYZ", True, _pct("3"), None),
            TaxKind.US_DIVIDEND,
            Income(us_dividends=_pct("3")),
        ),
        (
            (AssetClass.EQUITY, "Real Estate", "ABC.UN", False, _pct("5"), None),
            TaxKind.TRUST,
            Income(distributions=_pct("5")),
        ),
        (
            (AssetClass.FIXED_INCOME, "", "GIC1", False, None, _pct("3")),
            TaxKind.GIC,
            Income(interest=_pct("3")),
        ),
        ((AssetClass.CASH, "Cash", "CASH:CAD", False, None, None), TaxKind.CASH, Income()),
        ((AssetClass.OTHER, "Bullion", "GOLD", False, None, None), TaxKind.OTHER, Income()),
        ((AssetClass.OTHER, "Crypto", "BTC", False, None, None), TaxKind.OTHER, Income()),
        ((AssetClass.EQUITY, "Materials", "ZZZ", False, None, None), TaxKind.UNKNOWN, Income()),
    ],
)
def test_classify(args, kind: TaxKind, income: Income) -> None:
    assert classify(*args) == (kind, income)


@pytest.mark.parametrize(
    ("account_type", "kind"),
    [
        (AccountType.MARGIN, AccountKind.REGULAR),
        (AccountType.CASH, AccountKind.REGULAR),
        (AccountType.TFSA, AccountKind.TFSA),
        (AccountType.FHSA, AccountKind.FHSA),
        (AccountType.RRSP, AccountKind.RRSP),
        (AccountType.SPOUSAL_RRSP, AccountKind.RRSP),
        (AccountType.LIRA, AccountKind.RRSP),  # treaty-recognised retirement plans
        (AccountType.RRIF, AccountKind.RRSP),
        (AccountType.RESP, AccountKind.RESP),
        (AccountType.MANAGED, None),  # could be anything
        (AccountType.OTHER, None),
    ],
)
def test_account_kinds(account_type: AccountType, kind: AccountKind | None) -> None:
    assert account_kind(account_type) is kind


# --------------------------------------------------------------------------- #
# Yearly tax — the guide's "tax on each $1,000" table
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("bracket", "interest", "eligible"),
    [(LOW, "296", "64"), (MID, "434", "254"), (TOP, "535", "393")],
)
def test_tax_per_thousand_matches_the_guide(bracket, interest: str, eligible: str) -> None:
    def per_thousand(income: Income) -> Decimal:
        rate = yearly_tax(income, AccountKind.REGULAR, bracket)
        return (Decimal(1000) * rate).quantize(Decimal(1))

    assert per_thousand(Income(interest=Decimal(1))) == Decimal(interest)
    assert per_thousand(Income(us_dividends=Decimal(1))) == Decimal(interest)
    assert per_thousand(Income(cdn_dividends=Decimal(1))) == Decimal(eligible)


def test_registered_accounts() -> None:
    income = Income(cdn_dividends=_pct("4"), us_dividends=_pct("2"), interest=_pct("1"))
    assert yearly_tax(income, AccountKind.RRSP, MID) == 0
    for account in (AccountKind.TFSA, AccountKind.FHSA, AccountKind.RESP):
        assert yearly_tax(income, account, MID) == _pct("2") * Decimal("0.15")


@pytest.mark.parametrize(
    ("income", "bracket", "dollars", "level"),
    [
        # The guide's "what to shelter first" table, per $10,000 held.
        (Income(us_dividends=_pct("3")), LOW, "89", Priority.MEDIUM),
        (Income(us_dividends=_pct("3")), MID, "130", Priority.HIGH),
        (Income(us_dividends=_pct("3")), TOP, "161", Priority.HIGH),
        (Income(interest=_pct("3")), MID, "130", Priority.HIGH),
        (Income(cdn_dividends=_pct("4")), LOW, "26", Priority.LOW),
        (Income(cdn_dividends=_pct("4")), MID, "102", Priority.HIGH),
        (Income(cdn_dividends=_pct("4")), TOP, "157", Priority.HIGH),
    ],
)
def test_shelter_benefit_matches_the_guide(income, bracket, dollars: str, level) -> None:
    from moneytor.tax.fit import priority

    benefit = shelter_benefit(income, bracket)
    assert (Decimal(10_000) * benefit).quantize(Decimal(1)) == Decimal(dollars)
    assert priority(benefit) is level


def test_canadian_dividends_can_be_cheaper_outside_registered_accounts() -> None:
    # Below $58,523 the eligible-dividend rate is negative: the credit pays more
    # than the tax, so sheltering would *cost* money.
    lowest = ONTARIO_2026.brackets[0]
    assert shelter_benefit(Income(cdn_dividends=_pct("4")), lowest) < 0


# --------------------------------------------------------------------------- #
# GIC break-even — the guide's tables
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("bracket", "expected"), [(LOW, "2.25"), (MID, "2.28"), (TOP, "2.30")])
def test_gic_break_even_in_a_regular_account(bracket, expected: str) -> None:
    cdn, us = gic_break_even(_pct("3"), AccountKind.REGULAR, bracket)
    assert (cdn * 100).quantize(Decimal("0.01")) == Decimal(expected)
    assert us == _pct("3")  # US dividends are taxed like interest


def test_gic_break_even_in_registered_accounts() -> None:
    assert gic_break_even(_pct("3"), AccountKind.RRSP, MID) == (_pct("3"), _pct("3"))
    cdn, us = gic_break_even(_pct("3"), AccountKind.TFSA, MID)
    assert cdn == _pct("3")
    assert (us * 100).quantize(Decimal("0.01")) == Decimal("3.53")  # after 15% withheld


def test_break_even_dividend_really_matches_the_gic_after_tax() -> None:
    # Independent check of the formula: same after-tax income either way.
    for bracket in ONTARIO_2026.brackets:
        cdn, _us = gic_break_even(_pct("3"), AccountKind.REGULAR, bracket)
        gic_after = _pct("3") * (1 - bracket.ordinary)
        dividend_after = cdn * (1 - bracket.eligible_dividends)
        assert abs(gic_after - dividend_after) < Decimal("1e-20")


# --------------------------------------------------------------------------- #
# evaluate — several holders, chosen brackets
# --------------------------------------------------------------------------- #


def _place(person: str, account: AccountKind, value: str, bracket) -> Placement:
    return Placement(person, account, Money.of(value, CAD), bracket)


def test_without_any_bracket_only_the_kind_is_known() -> None:
    fit = evaluate(
        TaxKind.CDN_DIVIDEND,
        Income(cdn_dividends=_pct("4")),
        (_place("Alex", AccountKind.REGULAR, "10000", None),),
    )
    assert fit.kind is TaxKind.CDN_DIVIDEND
    assert fit.priority is None and fit.benefit is None and fit.tax_now is None


def test_the_highest_bracket_among_holders_sets_the_priority() -> None:
    income = Income(cdn_dividends=_pct("4"))
    fit = evaluate(
        TaxKind.CDN_DIVIDEND,
        income,
        (
            _place("Sam", AccountKind.REGULAR, "10000", LOW),
            _place("Alex", AccountKind.TFSA, "10000", TOP),
        ),
    )
    assert fit.holder == "Alex"
    assert fit.bracket is TOP
    assert fit.priority is Priority.HIGH  # Low at Sam's bracket


def test_tax_now_adds_each_placement_at_its_holders_bracket() -> None:
    income = Income(interest=_pct("3"))
    fit = evaluate(
        TaxKind.GIC,
        income,
        (
            _place("Alex", AccountKind.REGULAR, "10000", MID),  # 300 x 43.41% = 130.23
            _place("Sam", AccountKind.REGULAR, "10000", LOW),  # 300 x 29.65% = 88.95
            _place("Alex", AccountKind.RRSP, "5000", MID),  # nothing yearly
        ),
        gic_rate=_pct("3"),
    )
    assert fit.tax_now == Money.of("219.18", CAD)


def test_tax_now_is_unknown_if_any_holder_has_no_bracket() -> None:
    fit = evaluate(
        TaxKind.GIC,
        Income(interest=_pct("3")),
        (
            _place("Alex", AccountKind.REGULAR, "10000", MID),
            _place("Sam", AccountKind.REGULAR, "10000", None),
        ),
        gic_rate=_pct("3"),
    )
    assert fit.priority is Priority.HIGH  # Alex's bracket still prices it
    assert fit.tax_now is None  # but Sam's share can't be


def test_gic_comparisons_are_per_account_it_is_held_in() -> None:
    fit = evaluate(
        TaxKind.GIC,
        Income(interest=_pct("3")),
        (
            _place("Alex", AccountKind.REGULAR, "10000", MID),
            _place("Alex", AccountKind.TFSA, "5000", MID),
        ),
        gic_rate=_pct("3"),
    )
    by_account = {c.account: (c.cdn_dividend, c.us_dividend) for c in fit.gic}
    regular_cdn, _ = by_account[AccountKind.REGULAR]
    assert (regular_cdn * 100).quantize(Decimal("0.01")) == Decimal("2.28")
    assert by_account[AccountKind.TFSA][0] == _pct("3")


def test_a_gic_without_a_readable_rate_gets_no_priority() -> None:
    fit = evaluate(
        TaxKind.GIC, Income(), (_place("Alex", AccountKind.REGULAR, "1000", MID),), gic_rate=None
    )
    assert fit.priority is None and fit.gic == ()


@pytest.mark.parametrize("kind", [TaxKind.CASH, TaxKind.UNKNOWN])
def test_kinds_without_known_income_get_no_priority(kind: TaxKind) -> None:
    fit = evaluate(kind, Income(), (_place("Alex", AccountKind.REGULAR, "1000", MID),))
    assert fit.priority is None


def test_bullion_and_crypto_are_low_priority() -> None:
    # No income to tax yearly; gains are taxed only when sold.
    fit = evaluate(TaxKind.OTHER, Income(), (_place("Alex", AccountKind.REGULAR, "1000", MID),))
    assert fit.priority is Priority.LOW


def test_tax_now_is_unknown_when_an_account_type_is_unknown() -> None:
    fit = evaluate(
        TaxKind.GIC,
        Income(interest=_pct("3")),
        (
            _place("Alex", AccountKind.REGULAR, "10000", MID),
            Placement("Alex", None, Money.of("1000", CAD), MID),  # a managed account
        ),
        gic_rate=_pct("3"),
    )
    assert fit.tax_now is None
    assert [c.account for c in fit.gic] == [AccountKind.REGULAR]
