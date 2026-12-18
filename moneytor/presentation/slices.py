# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""How the portfolio divides up, for the donut charts.

Fractions and names only, never an amount: private mode must not be undone by a
chart. Drawing is the page's job.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import NamedTuple

from moneytor.presentation.viewmodels import HoldingRow

# Names shown in each chart panel's selector, in menu order.
MODES: tuple[str, ...] = (
    "Holdings",
    "Sectors",
    "Asset class",
    "Accounts",
    "Listing market",
    "Gain or loss",
    "52-week gap",
    "Income type",
    "Concentration",
)

# Slices below these fractions of the total are grouped into a catch-all.
_HOLDINGS_THRESHOLD = Decimal("0.01")  # holdings pie: < 1% -> "Others"
_SECTOR_THRESHOLD = Decimal("0.02")  # sector pie: < 2% -> "Other"
_UNKNOWN_SECTOR = "Unknown"


class Slice(NamedTuple):
    """One part of a donut. Only positive parts exist: a pie cannot show debt."""

    label: str
    fraction: Decimal
    detail: str = ""  # an extra line to show on hover


def _grouped(
    totals: dict[str, Decimal], threshold: Decimal, other_label: str
) -> tuple[list[str], list[Decimal]]:
    """Order slices by value desc, rolling those under ``threshold`` into one.

    Non-positive totals (margin debt) are left out first: summed into the
    catch-all they would cancel real holdings out of it.
    """
    totals = {k: v for k, v in totals.items() if v > 0}
    grand = sum(totals.values(), Decimal("0"))
    cutoff = grand * threshold
    kept = sorted(
        ((k, v) for k, v in totals.items() if grand == 0 or v >= cutoff),
        key=lambda kv: kv[1],
        reverse=True,
    )
    other = sum((v for v in totals.values() if grand > 0 and v < cutoff), Decimal("0"))
    labels = [k for k, _ in kept]
    values = [v for _, v in kept]
    if other > 0:
        labels.append(other_label)
        values.append(other)
    return labels, values


def _sector_details(rows: Sequence[HoldingRow], labels: Sequence[str]) -> list[str]:
    """How many holdings each sector slice contains."""
    counts: dict[str, int] = {}
    for row in rows:
        if row.value.amount > 0:
            sector = row.sector or _UNKNOWN_SECTOR
            key = sector if sector in labels else "Other"
            counts[key] = counts.get(key, 0) + 1
    return [_holdings_count(counts.get(label, 0)) for label in labels]


def _holdings_count(count: int) -> str:
    return f"{count} holding" if count == 1 else f"{count} holdings"


# A move smaller than this versus cost is "about flat" (cash, and rounding).
_FLAT = Decimal("0.005")

# Chart labels. Fixed income stays separate from cash: the table folds the two
# together, but an allocation chart is where that difference matters.
_ASSET_LABELS = {
    "equity": "Equity",
    "etf": "ETF/Index",
    "cash": "Cash",
    "gic": "GIC",
    "fixed_income": "Fixed income",
    "crypto": "Crypto",
    "other": "Other",
}


def _add(totals: dict[str, Decimal], key: str, amount: Decimal) -> None:
    if amount > 0:
        totals[key] = totals.get(key, Decimal("0")) + amount


def _by_row(rows: Sequence[HoldingRow], key_of: Callable[[HoldingRow], str]) -> dict[str, Decimal]:
    """Sum market value by ``key_of(row)``. Non-positive rows are left out."""
    totals: dict[str, Decimal] = {}
    for row in rows:
        _add(totals, key_of(row), row.value.amount)
    return totals


def _asset_class(row: HoldingRow) -> str:
    return _ASSET_LABELS.get(row.asset_class, row.asset_class.replace("_", " ").title())


def _accounts(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    """Value split by the account-type mix already on each row."""
    totals: dict[str, Decimal] = {}
    for row in rows:
        amount = row.value.amount
        if amount <= 0:
            continue
        if not row.account_mix:
            _add(totals, "Unsplit", amount)
            continue
        for bucket, share in row.account_mix:
            _add(totals, bucket.value, amount * share)
    return totals


def _cash_market(row: HoldingRow) -> str:
    """Cash split by the currency named in a ``CASH:USD`` symbol."""
    if row.symbol.startswith("CASH:") and ":" in row.symbol:
        return "Cash " + row.symbol.split(":", 1)[1]
    if row.unit_price_native is not None:
        return "Cash " + row.unit_price_native.currency.value
    return "Cash"


def _listing_market(row: HoldingRow) -> str:
    """Where the position is quoted, from its price currency.

    This is the listing venue, not the company's home country. That country
    is not in the data.
    """
    if row.asset_class == "cash" or row.symbol.startswith("CASH:"):
        return _cash_market(row)
    price = row.unit_price_native
    if price is None:
        return "Unknown"
    return {"USD": "United States", "CAD": "Canada"}.get(price.currency.value, price.currency.value)


def gain(row: HoldingRow) -> Decimal | None:
    """The change from what was paid, as a part of it. None when the cost is unknown.

    In the holding's own currency: the converted prices are rounded to the cent, which
    for a cheap holding is a large part of them.
    """
    price, cost = row.unit_price_native, row.avg_cost_native
    if price is None or cost is None or cost.amount <= 0 or price.currency != cost.currency:
        return None
    return (price.amount - cost.amount) / cost.amount


def _gain_or_loss(row: HoldingRow) -> str:
    """In profit, at a loss, flat, or cost unknown — versus average cost."""
    change = gain(row)
    if change is None:
        return "Cost unknown"
    if change > _FLAT:
        return "In profit"
    if change < -_FLAT:
        return "At a loss"
    return "About flat"


def _gap_bucket(row: HoldingRow) -> str:
    """How far the price sits under its 52-week high. ``high_52w_pct`` is that gap."""
    gap = row.high_52w_pct
    if gap is None:
        return "No high"
    if gap <= Decimal("0.05"):
        return "Near high"
    if gap <= Decimal("0.15"):
        return "Off 5-15%"
    if gap <= Decimal("0.30"):
        return "Off 15-30%"
    return "Off 30%+"


def _income_type(row: HoldingRow) -> str:
    if row.tax_fit is None:
        return "Unknown"
    return row.tax_fit.kind.value


def _concentration(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    """Largest holding, the next few, and everything else."""
    ordered = sorted(
        (row for row in rows if row.value.amount > 0),
        key=lambda row: row.value.amount,
        reverse=True,
    )
    totals: dict[str, Decimal] = {}
    if not ordered:
        return totals
    top, *rest = ordered
    _add(totals, top.symbol, top.value.amount)
    nxt, tail = rest[:4], rest[4:]
    if nxt:
        label = "Next 4" if tail else f"Next {len(nxt)}"
        _add(totals, label, sum((row.value.amount for row in nxt), Decimal("0")))
    if tail:
        _add(totals, "The rest", sum((row.value.amount for row in tail), Decimal("0")))
    return totals


def _sector_totals(rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for row in rows:
        _add(totals, row.sector or _UNKNOWN_SECTOR, row.value.amount)
    return totals


_ROW_KEYS: dict[str, Callable[[HoldingRow], str]] = {
    "Asset class": _asset_class,
    "Listing market": _listing_market,
    "Gain or loss": _gain_or_loss,
    "52-week gap": _gap_bucket,
    "Income type": _income_type,
}


def _totals_for(mode: str, rows: Sequence[HoldingRow]) -> dict[str, Decimal]:
    if mode == "Accounts":
        return _accounts(rows)
    if mode == "Concentration":
        return _concentration(rows)
    key_of = _ROW_KEYS.get(mode)
    if key_of is None:
        return {}
    return _by_row(rows, key_of)


def slices(mode: str, rows: Sequence[HoldingRow]) -> list[Slice]:
    """The donut for a selector mode, largest first. Unknown modes show holdings."""
    if mode == "Sectors":
        labels, values = _grouped(_sector_totals(rows), _SECTOR_THRESHOLD, "Other")
        details = _sector_details(rows, labels)
    else:
        if mode == "Holdings" or mode not in MODES:
            totals = {row.symbol: row.value.amount for row in rows}
            labels, values = _grouped(totals, _HOLDINGS_THRESHOLD, "Others")
        else:
            labels, values = _grouped(_totals_for(mode, rows), Decimal("0"), "Other")
        details = [""] * len(labels)
    whole = sum(values, Decimal("0"))
    return [
        Slice(label, value / whole, detail)
        for label, value, detail in zip(labels, values, details, strict=True)
    ]
