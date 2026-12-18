# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Address of a holding's price chart on stockanalysis.com.

The site has no chart for cash, and it spells venues its
own way: a US listing is the bare ticker (``AAPL``), Toronto is ``TSX:PNE``,
the venture exchange is ``TSXV:``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from moneytor.aggregation.normalize import base_ticker

_CHART = "https://stockanalysis.com/chart/{}/"
# The site answers 403 when this is missing, including for charts it does publish.
CHART_USER_AGENT = "MoneyTor"

# Broker venue spellings -> the prefix stockanalysis expects. A US venue has
# no prefix. "CBOE CANADA" is the NEO exchange under another name.
_PREFIX_BY_EXCHANGE = {
    "TSX": "TSX",
    "TSX V": "TSXV",
    "TSXV": "TSXV",
    "TSX VENTURE": "TSXV",
    "CSE": "CSE",
    "NEO": "NEO",
    "AEQUITAS NEO": "NEO",
    "CBOE CANADA": "NEO",
}
_US_EXCHANGES = frozenset(
    {
        "NYSE",
        "NASDAQ",
        "BATS",
        "AMEX",
        "ARCA",
        "NYSE ARCA",
        "NYSE AMERICAN",
        "OTC",
    }
)
# Suffix on the ticker when the broker left the exchange blank (``PNE.TO``).
_PREFIX_BY_SUFFIX = {
    "TO": "TSX",
    "V": "TSXV",
    "VN": "TSXV",
    "CN": "CSE",
    "NE": "NEO",
    "TSX": "TSX",
    "TSXV": "TSXV",
    "US": "",
}


def chart_is_missing(status: int | None) -> bool:
    """True only when the site itself says the symbol has no chart.

    A 403 is not that. With no user agent the site returns 403 for TSX:SCR and
    TSX:TOU, both of which it publishes.
    """
    return status == 404


def chart_url(symbol: str, listings: Sequence[tuple[str, str]] = ()) -> str | None:
    """Chart URL for ``symbol``, or None when the venue is unknown.

    ``listings`` is ``(raw symbol, exchange)`` for each lot merged into the
    row. The row's own ticker wins; another listing of the same company is
    used only when the own ticker carries no venue.
    """
    ticker = base_ticker(symbol)
    if not ticker or ticker.startswith("CASH:"):
        return None
    own: str | None = None
    other: str | None = None
    pairs = listings or ((symbol, ""),)
    for raw, exchange in pairs:
        url = _one(raw, exchange)
        if url is None:
            continue
        if base_ticker(raw) == ticker and own is None:
            own = url
        elif other is None:
            other = url
    return own or other or _us_fallback(ticker, pairs)


def _one(raw: str, exchange: str) -> str | None:
    ticker = base_ticker(raw)
    if not ticker or ticker.startswith("CASH:"):
        return None
    prefix = _prefix(raw, exchange)
    if prefix is None:
        return None
    code = f"{prefix}:{ticker}" if prefix else ticker
    return _CHART.format(code)


def _us_fallback(ticker: str, listings: Sequence[tuple[str, str]]) -> str | None:
    """A bare ticker with no venue is usually a US listing (Wealthsimple).

    A symbol that already carries a venue suffix is not guessed: ``PNE.TO`` is
    Toronto, and a failed read of it must not be sent to the US chart.
    """
    for raw, _exchange in listings:
        head, dot, tail = raw.strip().upper().rpartition(".")
        if head and dot and tail in _PREFIX_BY_SUFFIX:
            return None
    return _CHART.format(ticker)


def _prefix(raw: str, exchange: str) -> str | None:
    """Venue prefix, ``""`` for a US listing, None when the venue is unknown."""
    key = re.sub(r"[^A-Z0-9]+", " ", exchange.upper()).strip()
    if key in _PREFIX_BY_EXCHANGE:
        return _PREFIX_BY_EXCHANGE[key]
    if key in _US_EXCHANGES:
        return ""
    head, dot, tail = raw.strip().upper().rpartition(".")
    if head and dot:
        return _PREFIX_BY_SUFFIX.get(tail)
    return None
