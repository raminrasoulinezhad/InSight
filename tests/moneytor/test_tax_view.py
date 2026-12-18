# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""The Tax fit column's wording."""

from __future__ import annotations

from decimal import Decimal

from moneytor.domain.enums import Currency
from moneytor.domain.money import Money
from moneytor.presentation import tax_view
from moneytor.tax.fit import AccountKind, Income, Placement, TaxKind, evaluate
from moneytor.tax.rates import ONTARIO_2026

CAD = Currency.CAD
MID = ONTARIO_2026.get("on2026-117045")
VALUE = Money.of("10000", CAD)


def _fit(kind, income, account=AccountKind.REGULAR, bracket=MID, gic_rate=None, person="Alex"):
    return evaluate(kind, income, (Placement(person, account, VALUE, bracket),), gic_rate)


def _detail(fit, value, *, private):
    return "\n".join(tax_view.detail(fit, value, private=private))


def test_cell_shows_kind_and_priority() -> None:
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")))
    assert tax_view.cell_text(fit) == "Cdn dividend · High"


def test_us_dividend_cell_points_at_the_rrsp() -> None:
    fit = _fit(TaxKind.US_DIVIDEND, Income(us_dividends=Decimal("0.03")))
    assert tax_view.cell_text(fit) == "US dividend · High · RRSP"


def test_without_a_bracket_the_cell_shows_only_the_kind() -> None:
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")), bracket=None)
    assert tax_view.cell_text(fit) == "Cdn dividend"
    assert "Settings → Taxes" in _detail(fit, VALUE, private=False)


def test_gic_cell_shows_the_dividend_that_beats_it_in_its_account() -> None:
    fit = _fit(TaxKind.GIC, Income(interest=Decimal("0.03")), gic_rate=Decimal("0.03"))
    assert tax_view.cell_text(fit) == "GIC · Cdn div > 2.28%"
    tip = _detail(fit, VALUE, private=False)
    assert "Alex's Margin & Cash: Canadian 2.28% · US 3.00%" in tip


def test_gic_in_a_tfsa_needs_a_higher_us_dividend() -> None:
    fit = _fit(
        TaxKind.GIC,
        Income(interest=Decimal("0.03")),
        account=AccountKind.TFSA,
        gic_rate=Decimal("0.03"),
    )
    assert tax_view.cell_text(fit) == "GIC · Cdn div > 3.00%"
    assert "Canadian 3.00% · US 3.53%" in _detail(fit, VALUE, private=False)


def test_gic_without_a_bracket_or_rate() -> None:
    no_bracket = _fit(
        TaxKind.GIC, Income(interest=Decimal("0.03")), bracket=None, gic_rate=Decimal("0.03")
    )
    assert tax_view.cell_text(no_bracket) == "GIC"
    no_rate = _fit(TaxKind.GIC, Income(), gic_rate=None)
    assert "couldn't be read" in _detail(no_rate, VALUE, private=False)


def test_tooltip_explains_the_numbers() -> None:
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")))
    tip = _detail(fit, VALUE, private=False)
    assert "yield 4.00%" in tip
    assert "Alex's income ($117,045" in tip
    assert "Margin & Cash: 1.02% of value (≈ $101.52 CAD)" in tip
    assert "TFSA / FHSA: none" in tip
    assert "High priority" in tip
    assert "Capital gains" in tip


def test_private_mode_says_only_what_kind_of_income_it_is() -> None:
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")))
    assert tax_view.detail(fit, VALUE, private=True) == [
        "Canadian dividend payer — yield 4.00%",
        "Tax figures are hidden in private mode.",
    ]


def test_low_bracket_canadian_dividends_say_so() -> None:
    lowest = ONTARIO_2026.brackets[0]
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")), bracket=lowest)
    assert "Cheaper outside registered accounts" in _detail(fit, VALUE, private=False)


def test_it_is_plain_text() -> None:
    fit = _fit(TaxKind.CDN_DIVIDEND, Income(cdn_dividends=Decimal("0.04")), person="A & B")
    text = _detail(fit, VALUE, private=False)
    assert "A & B's income" in text
    assert "<" not in text and "&nbsp;" not in text
    assert tax_view.detail(None, VALUE, private=False) == []


def test_sort_key_puts_the_most_worth_sheltering_first() -> None:
    high = _fit(TaxKind.US_DIVIDEND, Income(us_dividends=Decimal("0.03")))
    low = _fit(TaxKind.GROWTH, Income(cdn_dividends=Decimal("0.005")))
    unknown = _fit(TaxKind.UNKNOWN, Income())
    keys = [tax_view.sort_key(f) for f in (high, low, unknown, None)]
    assert keys == sorted(keys, reverse=True)
    assert tax_view.sort_key(unknown) == tax_view.sort_key(None)


def test_unknown_and_cash_explain_themselves() -> None:
    assert "didn't report a dividend yield" in _detail(
        _fit(TaxKind.UNKNOWN, Income()), VALUE, private=False
    )
    assert "cash balances" in _detail(_fit(TaxKind.CASH, Income()), VALUE, private=False)
    assert tax_view.cell_text(None) == "—"


def test_trust_tooltip_warns_about_return_of_capital() -> None:
    from moneytor.tax.fit import TaxFit

    fit = TaxFit(kind=TaxKind.TRUST, income=Income())
    text = _detail(fit, Money.of("100", Currency.CAD), private=False)
    assert "return of capital" in text
