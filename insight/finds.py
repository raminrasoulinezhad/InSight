# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What followed insiders trade, company by company.

The app is company-first: an insider only appears once a company they traded in
has been fetched. Following a person turns that around. A SEDI insider search
returns every company they filed against, and the ones not on the watchlist
are exactly the companies the user may want to add. This module keeps the last
search per insider and turns them into one list of suggestions.

State is a single JSON object keyed by the insider's name as the app shows it
(see paths.insider_finds_file()). Whether a company is on the watchlist is not
stored: it changes the moment the user clicks + Add, so it is worked out when
the suggestions are read.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import InsiderTransaction

_WRITE_LOCK = threading.Lock()
_CANADIAN_EXCHANGES = frozenset({"TSE", "TSX", "TSXV", "CSE", "NEO", "CNSX"})


def _rec_field(r: InsiderTransaction | Mapping[str, Any], key: str) -> str:
    if isinstance(r, Mapping):
        return str(r.get(key) or "")
    return str(getattr(r, key, "") or "")


def summarize(
    records: Iterable[InsiderTransaction | Mapping[str, Any]], unresolved: Iterable[str] = ()
) -> dict[str, Any]:
    """One insider's search as {searched_at, companies, unresolved}.

    `companies` holds one row per issuer, most active first. A row whose issuer
    could not be matched to a ticker keeps its name and has `resolved` False:
    those obscure venture names are exactly what the search exists to surface.
    """
    grouped: dict[str, dict[str, Any]] = {}
    for r in records:
        issuer = _rec_field(r, "issuer_name") or "(unnamed issuer)"
        exchange = _rec_field(r, "exchange").upper()
        ticker = _rec_field(r, "ticker").upper()
        gkey = f"{exchange}:{ticker}" if ticker and exchange else issuer
        row = grouped.get(gkey)
        if row is None:
            row = grouped[gkey] = {
                "issuer_name": issuer,
                "exchange": exchange,
                "ticker": ticker,
                "txn_count": 0,
                "latest_date": "",
                "resolved": bool(ticker),
            }
        row["txn_count"] += 1
        row["latest_date"] = max(row["latest_date"], _rec_field(r, "transaction_date"))
    return {
        "searched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "companies": sorted(grouped.values(), key=lambda c: -int(c["txn_count"])),
        "unresolved": list(dict.fromkeys(unresolved)),
    }


def merge(
    old: dict[str, Any] | None, new: dict[str, Any], *, exact_resolved: bool = False
) -> dict[str, Any]:
    """Fold an incremental insider search (`new`) into a prior summary (`old`).

    Preserves companies and unresolved names from the earlier full search that
    did not appear in a short follow-up window. When `exact_resolved` is True,
    resolved rows in `new` already reflect the deduplicated store + new slice,
    so their `txn_count` is authoritative.
    """
    if not old:
        return new
    from .sedi import same_listing_name

    def _ckey(c: Mapping[str, Any]) -> tuple[str, str]:
        if c.get("resolved") and c.get("ticker") and c.get("exchange"):
            return ("ticker", f"{str(c['exchange']).upper()}:{str(c['ticker']).upper()}")
        return ("name", str(c.get("issuer_name") or "").strip().lower())

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    resolved_names: list[str] = []
    for c in new.get("companies") or []:
        row = dict(c)
        merged[_ckey(row)] = row
        if row.get("resolved") and row.get("issuer_name"):
            resolved_names.append(str(row["issuer_name"]))

    for c in old.get("companies") or []:
        old_row = dict(c)
        key = _ckey(old_row)
        if not old_row.get("resolved") and any(
            same_listing_name(str(old_row.get("issuer_name") or ""), rn) for rn in resolved_names
        ):
            continue
        cur = merged.get(key)
        if cur is None:
            merged[key] = old_row
            if old_row.get("resolved") and old_row.get("issuer_name"):
                resolved_names.append(str(old_row["issuer_name"]))
        else:
            cur["latest_date"] = max(
                str(cur.get("latest_date") or ""), str(old_row.get("latest_date") or "")
            )
            if not (exact_resolved and cur.get("resolved")):
                cur["txn_count"] = max(
                    int(cur.get("txn_count") or 0), int(old_row.get("txn_count") or 0)
                )

    unresolved_seen: list[str] = []
    for name in [*(new.get("unresolved") or []), *(old.get("unresolved") or [])]:
        if name not in unresolved_seen and not any(
            same_listing_name(name, rn) for rn in resolved_names
        ):
            unresolved_seen.append(name)

    return {
        "searched_at": new.get("searched_at") or datetime.now(UTC).isoformat(timespec="seconds"),
        "companies": sorted(merged.values(), key=lambda c: -int(c.get("txn_count") or 0)),
        "unresolved": unresolved_seen,
    }


def known_tickers(finds: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[str, str]]:
    """Canadian issuer_name -> (EXCHANGE, TICKER) already resolved in saved finds."""
    out: dict[str, tuple[str, str]] = {}
    for result in finds.values():
        for c in result.get("companies") or []:
            if not c.get("resolved"):
                continue
            issuer = str(c.get("issuer_name") or "").strip()
            exch = str(c.get("exchange") or "").upper()
            ticker = str(c.get("ticker") or "").upper()
            if issuer and ticker and exch in _CANADIAN_EXCHANGES and issuer not in out:
                out[issuer] = (exch, ticker)
    return out


def load(path: Path) -> dict[str, dict[str, Any]]:
    """Every saved search; {} when unset or unreadable (never blocks the app)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return (
        {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
    )


def save(path: Path, name: str, result: dict[str, Any]) -> None:
    """Replace one insider's saved search. Locked read-modify-write, then an
    atomic rename with a unique temp name, since the server is threaded."""
    with _WRITE_LOCK:
        finds = load(path)
        finds[name] = result
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(finds, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def age_hours(result: dict[str, Any], now: datetime | None = None) -> float:
    """How long ago a saved search ran; infinite when it never did."""
    try:
        then = datetime.fromisoformat(str(result.get("searched_at")))
    except (TypeError, ValueError):
        return float("inf")
    return ((now or datetime.now(UTC)) - then).total_seconds() / 3600


def suggestions(
    finds: dict[str, dict[str, Any]], on_watchlist: Callable[[str, str], bool]
) -> list[dict[str, Any]]:
    """Companies followed insiders trade that are not on the watchlist.

    One row per company, naming which of the followed insiders trade it, most
    recently active first: a company two followed insiders both bought into last
    week says more than one with a single filing from last year.
    """
    rows: dict[str, dict[str, Any]] = {}
    for name, result in finds.items():
        for c in result.get("companies") or []:
            if not c.get("resolved"):
                continue
            exchange, ticker = str(c.get("exchange") or ""), str(c.get("ticker") or "")
            if on_watchlist(exchange, ticker):
                continue
            key = f"{exchange.upper()}:{ticker.upper()}"
            row = rows.setdefault(
                key,
                {
                    "issuer_name": c.get("issuer_name") or ticker,
                    "exchange": exchange,
                    "ticker": ticker,
                    "insiders": [],
                    "txn_count": 0,
                    "latest_date": "",
                },
            )
            if name not in row["insiders"]:
                row["insiders"].append(name)
            row["txn_count"] += int(c.get("txn_count") or 0)
            row["latest_date"] = max(row["latest_date"], str(c.get("latest_date") or ""))
    return sorted(
        rows.values(),
        key=lambda r: (r["latest_date"], len(r["insiders"]), r["txn_count"]),
        reverse=True,
    )


def unmatched(finds: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Companies followed insiders trade that no listing could be matched to.

    Mostly renamed companies (SEDI keeps the name a company filed under:
    "Discovery Silver" is now "Discovery Mining") or unlisted ones. They cannot
    be added with one click, but they are still worth knowing about.
    """
    rows: dict[str, dict[str, Any]] = {}
    for name, result in finds.items():
        for c in result.get("companies") or []:
            if c.get("resolved"):
                continue
            issuer = str(c.get("issuer_name") or "")
            row = rows.setdefault(issuer, {"issuer_name": issuer, "insiders": []})
            if name not in row["insiders"]:
                row["insiders"].append(name)
    return sorted(rows.values(), key=lambda r: r["issuer_name"].lower())
