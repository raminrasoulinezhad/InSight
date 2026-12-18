# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Tests for shared display formatting helpers."""

from __future__ import annotations

from decimal import Decimal

import pytest

from moneytor.formatting import format_asset_class, format_quantity, format_sector


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10", "10"),  # regression: whole numbers keep trailing zeros
        ("100", "100"),
        ("25", "25"),
        ("10.50", "10.5"),  # fractional trailing zeros trimmed
        ("10.00", "10"),
        ("1234.5", "1,234.5"),  # thousands separator
        ("0.125", "0.125"),
        ("0", "0"),
    ],
)
def test_format_quantity(value: str, expected: str) -> None:
    assert format_quantity(Decimal(value)) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("fixed_income", "Cash"),  # the #20 relabel
        ("equity", "Equity"),
        ("etf", "ETF/Index"),
        ("crypto", "Crypto"),
        ("cash", "Cash"),
    ],
)
def test_format_asset_class(value: str, expected: str) -> None:
    assert format_asset_class(value) == expected


def test_long_sectors_are_shortened_and_short_ones_stay() -> None:
    assert format_sector("Communication Services") == "Comm Serv"
    assert format_sector("Consumer Discretionary") == "Cons Disc"
    assert format_sector("Consumer Staples") == "Cons Stap"
    assert format_sector("Information Technology") == "Info Tech"
    assert format_sector("Energy") == "Energy"
    assert format_sector("") == "—"
