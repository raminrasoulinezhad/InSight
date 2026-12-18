# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""How the Tax fit column words a :class:`~moneytor.tax.fit.TaxFit`.

Pure string-building, kept apart from the view-model so the wording can be
read (and tested) in one place. Tooltips are rich text; anything user-supplied
(person names) is escaped.
"""

from __future__ import annotations

from decimal import Decimal
from html import escape

from moneytor.domain.money import Money
from moneytor.tax.fit import (
    AccountKind,
    Income,
    Priority,
    TaxFit,
    TaxKind,
    yearly_tax,
)

HEADER_TIP = (
    "How each holding's income is taxed, and how much keeping it in a registered "
    "account would save — at the income range chosen in Settings → Taxes."
)
_SET_BRACKET = "Choose an income range in Settings → Taxes to see priorities."
_GAINS = "Capital gains: taxed only in Margin &amp; Cash, on half the gain, when sold."
_NO_SORT = Decimal(-1)
_SHOWN_ACCOUNTS = (
    (AccountKind.REGULAR, "Margin &amp; Cash"),
    (AccountKind.TFSA, "TFSA / FHSA"),
    (AccountKind.RRSP, "RRSP"),
)
_KIND_NAMES = {
    TaxKind.CDN_DIVIDEND: "Canadian dividend payer",
    TaxKind.US_DIVIDEND: "US dividend payer",
    TaxKind.GROWTH: "Growth (little or no dividend)",
    TaxKind.TRUST: "Trust or REIT",
    TaxKind.GIC: "GIC",
    TaxKind.CASH: "Cash",
    TaxKind.OTHER: "Bullion, crypto or commodity",
    TaxKind.UNKNOWN: "Dividend yield unknown",
}


def cell_text(fit: TaxFit | None) -> str:
    """The short label in the cell, e.g. ``"Cdn dividend · High"``."""
    if fit is None:
        return "—"
    if fit.kind is TaxKind.GIC:
        comparison = _headline_gic(fit)
        if comparison is None:
            return "GIC"
        return f"GIC · Cdn div > {comparison:.2%}"
    if fit.priority is None:
        return fit.kind.value
    text = f"{fit.kind.value} · {fit.priority.value}"
    if fit.kind is TaxKind.US_DIVIDEND:
        text += " · RRSP"
    return text


def sort_key(fit: TaxFit | None) -> Decimal:
    """Sheltering benefit, so a descending sort puts the most worth sheltering first."""
    if fit is None or fit.benefit is None:
        return _NO_SORT
    return fit.benefit


def tooltip_html(fit: TaxFit | None, value: Money, *, private: bool) -> str:
    """The hover text: the reasoning behind the cell, with figures.

    In private mode dollar amounts are left out; rates and yields stay.
    """
    if fit is None:
        return ""
    lines = [f"<b>{_KIND_NAMES[fit.kind]}</b>{_income_note(fit)}"]
    if fit.kind is TaxKind.GIC:
        lines += _gic_lines(fit)
    elif fit.kind is TaxKind.UNKNOWN:
        lines.append("Your broker didn't report a dividend yield, so this can't be assessed yet.")
    elif fit.kind is TaxKind.CASH:
        lines.append("Interest earned on cash balances isn't reported by the brokers.")
    elif fit.bracket is not None and fit.priority is not None:
        lines += _priced_lines(fit, value, private=private)
    if fit.kind is TaxKind.TRUST:
        lines.append(
            "Distributions are treated as income here, which overstates the tax "
            "when part of them is a return of capital."
        )
    if fit.kind in (
        TaxKind.CDN_DIVIDEND,
        TaxKind.US_DIVIDEND,
        TaxKind.GROWTH,
        TaxKind.TRUST,
        TaxKind.OTHER,
    ):
        lines.append(_GAINS)
    if fit.tax_now is not None and fit.kind not in (TaxKind.CASH, TaxKind.UNKNOWN) and not private:
        lines.append(f"Estimated yearly tax as held today: ≈ {fit.tax_now.format()}")
    if fit.bracket is None and fit.kind not in (TaxKind.CASH, TaxKind.UNKNOWN):
        lines.append(_SET_BRACKET)
    return "<br>".join(lines)


# --------------------------------------------------------------------------- #


def _income_note(fit: TaxFit) -> str:
    income = fit.income
    if fit.kind is TaxKind.GIC:
        return f" — {fit.gic_rate:.2%} interest" if fit.gic_rate is not None else ""
    paid = income.cdn_dividends + income.us_dividends + income.distributions
    return f" — yield {paid:.2%}" if paid else ""


def _priced_lines(fit: TaxFit, value: Money, *, private: bool) -> list[str]:
    assert fit.bracket is not None and fit.benefit is not None and fit.priority is not None
    who = escape(fit.holder or "")
    income_range = fit.bracket.label[0].lower() + fit.bracket.label[1:]
    lines = [f"Yearly tax on its income at {who}'s income ({income_range}):"]
    for account, name in _SHOWN_ACCOUNTS:
        rate = yearly_tax(fit.income, account, fit.bracket)
        if rate == 0:
            lines.append(f"&nbsp;&nbsp;{name}: none")
            continue
        amount = "" if private else f" (≈ {(value * rate).quantize().format()})"
        lines.append(f"&nbsp;&nbsp;{name}: {rate:.2%} of value{amount}")
    lines.append(_verdict(fit.benefit, fit.priority, fit.income))
    return lines


def _verdict(benefit: Decimal, level: Priority, income: Income) -> str:
    if benefit < 0:
        return (
            "Cheaper outside registered accounts at this income: the dividend "
            f"tax credit exceeds the tax. Priority {level.value}."
        )
    text = f"A registered account saves ≈ {benefit:.2%} a year — {level.value} priority."
    if income.us_dividends:
        text += " The RRSP is the only account where the US withholds nothing."
    return text


def _headline_gic(fit: TaxFit) -> Decimal | None:
    """The Canadian-dividend break-even shown in the cell: the regular account's
    if the GIC is held in one (the only place tax changes it), else any."""
    regular = [c for c in fit.gic if c.account is AccountKind.REGULAR]
    chosen = regular or list(fit.gic)
    return chosen[0].cdn_dividend if chosen else None


def _gic_lines(fit: TaxFit) -> list[str]:
    if fit.gic_rate is None:
        return ["Its interest rate couldn't be read from its name."]
    if not fit.gic:
        if fit.bracket is None:
            return []  # the "choose an income range" hint follows
        return ["Its account type is unknown, so the after-tax comparison can't be made."]
    lines = ["A dividend beats it after tax, in the same account, above:"]
    for c in fit.gic:
        account = "Margin &amp; Cash" if c.account is AccountKind.REGULAR else c.account.value
        lines.append(
            f"&nbsp;&nbsp;{escape(c.person)}'s {account}: Canadian {c.cdn_dividend:.2%}"
            f" · US {c.us_dividend:.2%}"
        )
    if any(c.account is AccountKind.REGULAR for c in fit.gic):
        lines.append("Interest is taxed every year, at the full rate, in Margin &amp; Cash.")
    return lines
