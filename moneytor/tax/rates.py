# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Marginal tax rates by income bracket — combined federal + provincial.

One row per taxable-income bracket, with the rate on the *next* dollar of each
kind of investment income. Figures are the official 2026 Ontario rates as
published by TaxTips.ca (see docs/research/which-account-for-which-investment.md).

Rates are fractions of the income received: ``eligible_dividends`` applies to
the actual dividend (not the grossed-up amount) and can be negative in low
brackets, where the dividend tax credit exceeds the tax; ``capital_gains``
applies to the whole gain (half of it is taxable).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final


@dataclass(frozen=True)
class TaxBracket:
    """One taxable-income range and its marginal rates."""

    key: str  # stable id stored in preferences, e.g. "on2026-117045"
    low: int  # taxable income where the bracket starts, in dollars
    high: int | None  # where it ends; None for the top bracket
    ordinary: Decimal  # interest, salary, foreign dividends
    capital_gains: Decimal
    eligible_dividends: Decimal  # Canadian eligible dividends

    @property
    def label(self) -> str:
        """E.g. ``"Up to $53,891"``, ``"Over $258,482"``, or a range with an en dash."""
        if self.low == 0:
            return f"Up to ${self.high:,}"
        if self.high is None:
            return f"Over ${self.low:,}"
        return f"${self.low:,} \N{EN DASH} ${self.high:,}"


@dataclass(frozen=True)
class TaxTable:
    """The brackets for one province and year."""

    name: str  # "Ontario 2026"
    brackets: tuple[TaxBracket, ...]

    def get(self, key: str | None) -> TaxBracket | None:
        """The bracket stored under ``key``, or None (unset or unknown key)."""
        return next((b for b in self.brackets if b.key == key), None)


def _bracket(low: int, high: int | None, ordinary: str, gains: str, eligible: str) -> TaxBracket:
    return TaxBracket(
        key=f"on2026-{low}",
        low=low,
        high=high,
        ordinary=Decimal(ordinary) / 100,
        capital_gains=Decimal(gains) / 100,
        eligible_dividends=Decimal(eligible) / 100,
    )


ONTARIO_2026: Final = TaxTable(
    name="Ontario 2026",
    brackets=(
        _bracket(0, 53_891, "19.05", "9.53", "-8.24"),
        _bracket(53_891, 58_523, "23.15", "11.58", "-2.58"),
        _bracket(58_523, 94_907, "29.65", "14.83", "6.39"),
        _bracket(94_907, 107_785, "31.48", "15.74", "8.92"),
        _bracket(107_785, 111_814, "33.89", "16.95", "12.24"),
        _bracket(111_814, 117_045, "37.91", "18.95", "17.79"),
        _bracket(117_045, 150_000, "43.41", "21.70", "25.38"),
        _bracket(150_000, 181_440, "44.97", "22.48", "27.53"),
        _bracket(181_440, 220_000, "48.26", "24.13", "32.07"),
        _bracket(220_000, 258_482, "49.82", "24.91", "34.22"),
        _bracket(258_482, None, "53.53", "26.76", "39.34"),
    ),
)
