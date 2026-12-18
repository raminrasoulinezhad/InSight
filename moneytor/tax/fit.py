# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""How each holding is taxed, and how much sheltering it is worth.

The model in docs/research/which-account-for-which-investment.md, kept to what
the data supports: it prices a holding's *income* (interest, dividends) in each
account type at a given bracket. Capital gains are left out on purpose — taxing
them needs a guess at future growth and at when you'll sell, and the estimate
would look more precise than it is. The hover text explains them instead.

All rates are yearly tax as a fraction of the holding's value.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from moneytor.domain.enums import AccountType, AssetClass
from moneytor.domain.money import Money

from .rates import TaxBracket

US_WITHHOLDING = Decimal("0.15")
# A yield below this is a growth stock that happens to pay a little.
_DIVIDEND_PAYER = Decimal("0.015")
# Shelter-priority cut-offs, as yearly tax avoided per dollar held.
_HIGH = Decimal("0.010")
_MEDIUM = Decimal("0.004")
_NON_GICS_SECTORS = frozenset({"Bullion", "Crypto", "Commodities"})


class TaxKind(StrEnum):
    """What kind of income a holding produces, for tax purposes."""

    CDN_DIVIDEND = "Cdn dividend"
    US_DIVIDEND = "US dividend"
    GROWTH = "Growth"
    TRUST = "Trust / REIT"
    GIC = "GIC"
    CASH = "Cash"
    OTHER = "Other"  # bullion, crypto, commodity funds
    UNKNOWN = "Yield unknown"


class Priority(StrEnum):
    """How much a holding gains from a registered account."""

    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class AccountKind(StrEnum):
    """Account types that tax income differently."""

    REGULAR = "Margin & Cash"
    TFSA = "TFSA"
    FHSA = "FHSA"
    RRSP = "RRSP"
    RESP = "RESP"


# Treaty-recognised retirement plans (RRSP, RRIF, LIRA) pay no US withholding;
# the rest of the registered family does. Managed and unrecognised accounts
# could be any of these, so they are left out of estimates.
_ACCOUNT_KINDS: dict[AccountType, AccountKind] = {
    AccountType.MARGIN: AccountKind.REGULAR,
    AccountType.CASH: AccountKind.REGULAR,
    AccountType.TFSA: AccountKind.TFSA,
    AccountType.FHSA: AccountKind.FHSA,
    AccountType.RRSP: AccountKind.RRSP,
    AccountType.SPOUSAL_RRSP: AccountKind.RRSP,
    AccountType.LIRA: AccountKind.RRSP,
    AccountType.RRIF: AccountKind.RRSP,
    AccountType.RESP: AccountKind.RESP,
}


def account_kind(account_type: AccountType) -> AccountKind | None:
    """How ``account_type`` taxes income, or None when it can't be known."""
    return _ACCOUNT_KINDS.get(account_type)


@dataclass(frozen=True)
class Income:
    """A holding's yearly income, as fractions of its value."""

    interest: Decimal = Decimal(0)
    cdn_dividends: Decimal = Decimal(0)
    us_dividends: Decimal = Decimal(0)
    # Trust and REIT distributions mix income, gains and return of capital;
    # taxing them all as income overstates the tax, which errs on the side of
    # sheltering them.
    distributions: Decimal = Decimal(0)


def classify(
    asset_class: AssetClass,
    sector: str,
    symbol: str,
    quoted_in_usd: bool,
    dividend_yield: Decimal | None,
    gic_rate: Decimal | None,
) -> tuple[TaxKind, Income]:
    """A holding's tax kind and yearly income, from what the broker reports."""
    if asset_class is AssetClass.CASH:
        return TaxKind.CASH, Income()
    if asset_class in (AssetClass.GIC, AssetClass.FIXED_INCOME):
        return TaxKind.GIC, Income(interest=gic_rate or Decimal(0))
    if sector in _NON_GICS_SECTORS or asset_class is AssetClass.CRYPTO:
        return TaxKind.OTHER, Income()
    if dividend_yield is None:
        return TaxKind.UNKNOWN, Income()
    return _classify_security(symbol, quoted_in_usd, dividend_yield)


def _classify_security(
    symbol: str, quoted_in_usd: bool, dividend_yield: Decimal
) -> tuple[TaxKind, Income]:
    """A stock or fund with a known yield: who pays it decides the tax."""
    if quoted_in_usd:
        kind = TaxKind.US_DIVIDEND if dividend_yield >= _DIVIDEND_PAYER else TaxKind.GROWTH
        return kind, Income(us_dividends=dividend_yield)
    if symbol.upper().endswith(".UN"):
        return TaxKind.TRUST, Income(distributions=dividend_yield)
    kind = TaxKind.CDN_DIVIDEND if dividend_yield >= _DIVIDEND_PAYER else TaxKind.GROWTH
    return kind, Income(cdn_dividends=dividend_yield)


def yearly_tax(income: Income, account: AccountKind, bracket: TaxBracket) -> Decimal:
    """Yearly tax on ``income`` in ``account``, as a fraction of value.

    Regular accounts tax interest, US dividends and distributions as ordinary
    income (the US 15% comes back as a credit) and Canadian dividends at the
    lower eligible-dividend rate. TFSA, FHSA and RESP lose the 15% US
    withholding for good. RRSPs pay nothing yearly: the treaty exempts US
    dividends, and withdrawals are taxed later at a rate unknown today — with
    the same rate going in and coming out, that is a wash with a TFSA.
    """
    if account is AccountKind.REGULAR:
        ordinary = income.interest + income.us_dividends + income.distributions
        return ordinary * bracket.ordinary + income.cdn_dividends * bracket.eligible_dividends
    if account is AccountKind.RRSP:
        return Decimal(0)
    return income.us_dividends * US_WITHHOLDING


def shelter_benefit(income: Income, bracket: TaxBracket) -> Decimal:
    """Yearly tax avoided by holding this in the best registered account.

    Negative when a regular account is *cheaper* — Canadian dividends in the
    lowest brackets, where the credit exceeds the tax.
    """
    regular = yearly_tax(income, AccountKind.REGULAR, bracket)
    best = min(yearly_tax(income, a, bracket) for a in (AccountKind.TFSA, AccountKind.RRSP))
    return regular - best


def priority(benefit: Decimal) -> Priority:
    """Bucket a shelter benefit: High from 1%/yr, Medium from 0.4%/yr."""
    if benefit >= _HIGH:
        return Priority.HIGH
    if benefit >= _MEDIUM:
        return Priority.MEDIUM
    return Priority.LOW


def gic_break_even(
    gic_rate: Decimal, account: AccountKind, bracket: TaxBracket
) -> tuple[Decimal, Decimal]:
    """The (Canadian, US) dividend yields that match a GIC after tax, in ``account``.

    In a regular account a Canadian eligible dividend is taxed less than
    interest, so a lower yield matches it; a US dividend is taxed the same, so
    it must equal the rate. Inside TFSA/FHSA/RESP the GIC is untaxed but a US
    dividend loses 15%, so it must be higher. In an RRSP everything is equal.
    """
    if account is AccountKind.REGULAR:
        cdn = gic_rate * (1 - bracket.ordinary) / (1 - bracket.eligible_dividends)
        return cdn, gic_rate
    if account is AccountKind.RRSP:
        return gic_rate, gic_rate
    return gic_rate, gic_rate / (1 - US_WITHHOLDING)


@dataclass(frozen=True)
class Placement:
    """Part of a holding: what one person holds of it in one kind of account."""

    person: str  # display name
    account: AccountKind | None  # None: an account whose tax treatment is unknown
    value: Money
    bracket: TaxBracket | None  # that person's chosen bracket, if any


@dataclass(frozen=True)
class GicComparison:
    """For a GIC held by ``person`` in ``account``: the dividends that beat it."""

    person: str
    account: AccountKind
    bracket: TaxBracket
    cdn_dividend: Decimal
    us_dividend: Decimal


@dataclass(frozen=True)
class TaxFit:
    """Everything the Tax fit column shows for one holding."""

    kind: TaxKind
    income: Income
    gic_rate: Decimal | None = None
    # Set once a holder of this holding has chosen a bracket. When several
    # have, the highest bracket decides: it is where sheltering saves most.
    bracket: TaxBracket | None = None
    holder: str | None = None
    benefit: Decimal | None = None
    priority: Priority | None = None
    # Yearly tax on the income as the holding is placed today; None unless
    # every placement has a known account kind and a chosen bracket.
    tax_now: Money | None = None
    gic: tuple[GicComparison, ...] = ()


_PRICED = frozenset({TaxKind.CDN_DIVIDEND, TaxKind.US_DIVIDEND, TaxKind.GROWTH, TaxKind.TRUST})


def evaluate(
    kind: TaxKind,
    income: Income,
    placements: tuple[Placement, ...],
    gic_rate: Decimal | None = None,
) -> TaxFit:
    """Price a holding's income at its holders' brackets."""
    known = [p for p in placements if p.bracket is not None]
    top = max(known, key=lambda p: p.bracket.low if p.bracket else -1, default=None)
    if top is None or top.bracket is None:
        return TaxFit(kind=kind, income=income, gic_rate=gic_rate)

    bracket = top.bracket
    benefit: Decimal | None = None
    level: Priority | None = None
    if kind in _PRICED or (kind is TaxKind.GIC and gic_rate is not None):
        benefit = shelter_benefit(income, bracket)
        level = priority(benefit)
    elif kind is TaxKind.OTHER:
        benefit, level = Decimal(0), Priority.LOW

    tax_now: Money | None = None
    if placements and all(p.bracket is not None and p.account is not None for p in placements):
        total = Money.zero(placements[0].value.currency)
        for p in placements:
            assert p.bracket is not None and p.account is not None  # checked just above
            total += p.value * yearly_tax(income, p.account, p.bracket)
        tax_now = total.quantize()

    gic: tuple[GicComparison, ...] = ()
    if kind is TaxKind.GIC and gic_rate is not None:
        gic = tuple(
            GicComparison(
                p.person, p.account, p.bracket, *gic_break_even(gic_rate, p.account, p.bracket)
            )
            for p in known
            if p.bracket is not None and p.account is not None
        )
    return TaxFit(
        kind=kind,
        income=income,
        gic_rate=gic_rate,
        bracket=bracket,
        holder=top.person,
        benefit=benefit,
        priority=level,
        tax_now=tax_now,
        gic=gic,
    )
