# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Holdings search: plain text, or ``column: value`` filters.

Plain text matches a holding's symbol (any merged listing) or name. A
``column: value`` filter matches that column only, and runs until the next
filter, so ``sector: health care class: etf`` is two filters. Every part must
match. Case is ignored and a value matches anywhere in the cell. An unknown
column name is not a filter, so it stays part of the plain text.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from moneytor.formatting import format_asset_class, format_sector
from moneytor.presentation import tax_view
from moneytor.presentation.viewmodels import HoldingRow

# Column name -> the texts a filter on it searches.
_COLUMNS: dict[str, Callable[[HoldingRow], tuple[str, ...]]] = {
    # Every merged ticker counts, so "CCJ" finds Cameco's CCO row.
    "symbol": lambda r: r.listings or (r.symbol,),
    "name": lambda r: (r.name,),
    "sector": lambda r: (r.sector, format_sector(r.sector)),
    "class": lambda r: (format_asset_class(r.asset_class),),
    "accounts": lambda r: tuple(bucket.value for bucket, _ in r.account_mix),
    "tax fit": lambda r: (tax_view.cell_text(r.tax_fit),),
}
_FILTER = re.compile(r"\b(" + "|".join(_COLUMNS) + r")\s*:", re.IGNORECASE)

COLUMN_NAMES: tuple[str, ...] = tuple(_COLUMNS)


def parse_query(query: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Split ``query`` into its plain text and its ``(column, value)`` filters."""
    found = list(_FILTER.finditer(query))
    plain = query[: found[0].start()] if found else query
    filters = []
    for i, match in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(query)
        value = query[match.end() : end].strip().casefold()
        if value:
            filters.append((match.group(1).casefold(), value))
    return plain.strip().casefold(), tuple(filters)


def matches(row: HoldingRow, query: str) -> bool:
    """Whether ``row`` passes every part of ``query``. Empty matches all."""
    plain, filters = parse_query(query)
    if plain and not any(plain in text.casefold() for text in (*_COLUMNS["symbol"](row), row.name)):
        return False
    return all(
        any(value in text.casefold() for text in _COLUMNS[column](row)) for column, value in filters
    )
