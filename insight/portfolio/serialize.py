# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The portfolio as the page gets it: text to show, already sorted and searched.

Private mode is for working where others can see the screen. It is kept here, not in
the page: what it hides is never sent, so no tab, tooltip or menu can show it.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from moneytor.domain import AssetClass
from moneytor.formatting import format_asset_class, format_quantity, format_sector
from moneytor.presentation import search, slices, sorting, tax_view
from moneytor.presentation.viewmodels import DashboardViewModel, HoldingRow, KpiModel

if TYPE_CHECKING:
    from .service import Portfolio

# Often held as one piece, so its "price" is what the owner has in it. A GIC of a type
# the broker has no name for arrives as "other".
_PRICE_IS_AMOUNT = frozenset(
    {AssetClass.GIC.value, AssetClass.FIXED_INCOME.value, AssetClass.OTHER.value}
)


def share(fraction: Decimal) -> str:
    """A part of the whole, rounded: amounts are whole cents, so an exact one gives
    them back."""
    return str(fraction.quantize(Decimal("0.0001")))


def _gain(row: HoldingRow) -> str | None:
    """With a sign, so that it does not depend on its colour. Cash has none to show."""
    change = None if row.asset_class == AssetClass.CASH.value else slices.gain(row)
    return None if change is None else f"{change * 100:+.1f}%"


def _row(rank: int, row: HoldingRow, private: bool) -> dict[str, Any]:
    hide_price = private and row.asset_class in _PRICE_IS_AMOUNT
    return {
        "rank": rank,
        "symbol": row.symbol,
        "listings": row.listings,
        "name": row.name,
        "sector": {"name": row.sector, "text": format_sector(row.sector)},
        "asset_class": format_asset_class(row.asset_class),
        "quantity": None if private else format_quantity(row.quantity, places=4),
        "value": None if private else {"amount": str(row.value.amount), "text": row.value.format()},
        "allocation": {"fraction": share(row.allocation), "text": row.allocation_pct},
        "high_52w_gap": row.high_52w_text,
        "price": None if hide_price else row.unit_price_text,
        "avg_cost": None
        if hide_price
        else {"text": row.avg_cost_text, "partial": row.avg_cost_partial},
        "gain": _gain(row),
        "accounts": [
            {"bucket": bucket.value, "fraction": share(part)} for bucket, part in row.account_mix
        ],
        "tax_fit": {
            "text": tax_view.cell_text(row.tax_fit),
            "detail": tax_view.detail(row.tax_fit, row.value, private=private),
        },
        "chart_url": row.chart_url,
    }


def _card(card: KpiModel, private: bool) -> dict[str, Any]:
    return {
        "title": card.title,
        "value": None if private and card.sensitive else card.value,
        "subtitle": card.subtitle,
    }


def dashboard(
    model: DashboardViewModel,
    portfolio: Portfolio,
    behind: Sequence[str] = (),
    *,
    private: bool,
    query: str = "",
    column: str = "value",
    descending: bool = True,
) -> dict[str, Any]:
    # Ranked before the search, so a row keeps its place in the whole portfolio.
    ranked = enumerate(sorting.ordered(model.rows, column, descending=descending), 1)
    return {
        "private": private,
        "kpis": [_card(card, private) for card in model.kpis],
        "rows": [_row(n, row, private) for n, row in ranked if search.matches(row, query)],
        "people": [
            {
                "id": person.id,
                "name": person.name,
                "accounts": [{"id": a.id, "label": a.label} for a in person.accounts],
            }
            for person in model.sidebar.people
        ],
        "freshness": {
            "as_of": portfolio.as_of,
            "behind": list(behind),
            "saved": portfolio.saved,
            "demo": portfolio.demo,
            "usd_cad": str(portfolio.usd_cad),
            "guessed_rate": portfolio.guessed_rate,
        },
    }
