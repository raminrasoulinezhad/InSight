# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Shared display formatting helpers (presentation-agnostic)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

# Placeholder shown in place of sensitive monetary values when private mode is on.
PRIVATE_MASK = "••••••"


def format_quantity(quantity: Decimal, places: int | None = None) -> str:
    """Format a share quantity with thousands separators, trimming only
    *fractional* trailing zeros (so ``Decimal("10")`` stays ``"10"``, not
    ``"1"``, while ``Decimal("10.50")`` becomes ``"10.5"``).

    ``places`` caps the fractional digits, rounding half-up. Fractional share
    counts can carry a dozen decimals, which is noise in a dense table — but
    the default stays exact, since a report should not quietly round holdings.
    """
    if places is not None:
        quantity = quantity.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    text = f"{quantity:,f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


# Display overrides for asset-class labels (the value is the enum's .value).
_ASSET_CLASS_LABELS = {"fixed_income": "Cash", "etf": "ETF/Index"}


def format_asset_class(asset_class: str) -> str:
    """Human label for a holding's asset class (fixed income shown as 'Cash')."""
    return _ASSET_CLASS_LABELS.get(asset_class, asset_class.replace("_", " ").title())


# Long GICS names, shortened so the sector column does not push the chart
# icon off the right edge of the window. The full name stays on the tooltip.
_SECTOR_LABELS = {
    "Communication Services": "Comm Serv",
    "Consumer Discretionary": "Cons Disc",
    "Consumer Staples": "Cons Stap",
    "Information Technology": "Info Tech",
}


def format_sector(sector: str) -> str:
    """Short label for a sector. Empty stays an em dash."""
    if not sector:
        return "—"
    return _SECTOR_LABELS.get(sector, sector)
