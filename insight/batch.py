# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Run one scraper over many companies: a per-company cache, stale data kept on
failure, and a stop when a site walls the whole session. SEDI and SEC EDGAR
both fetch through `scrape_many`."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import files
from .models import InsiderTransaction


class BotBlocked(RuntimeError):
    """Raised when a page is intercepted by anti-bot protection.

    `fatal` marks a block that will hit every remaining company the same way,
    because the whole session is walled rather than one page. The batch then
    stops instead of knocking on the same wall once per company, which only
    deepens the site's suspicion of this connection.
    """

    def __init__(self, msg: str, *, fatal: bool = False) -> None:
        super().__init__(msg)
        self.fatal = fatal


class BrowserGone(RuntimeError):
    """The scraper's browser closed mid-batch: its window was shut, or the app
    is shutting down. Every later fetch would fail instantly against nothing,
    so this always stops the batch."""

    fatal = True


# Blocks in a row before a batch gives up. One block can be a fluke (SEDI has
# refused single searches before and then served the next company fine), but a
# streak means the session is walled, and every further attempt is wasted.
_MAX_CONSECUTIVE_BLOCKS = 3


# ---- per-company cache --------------------------------------------------------
# One JSON file per issuer so a re-run (retry after a partial failure, or the
# app's day-to-day use) reuses still-fresh data instead of asking the site again.


def _cache_path(cache_dir: Path, key: str) -> Path:
    return cache_dir / (key.replace(":", "_") + ".json")


def _read_cache(cache_dir: Path, key: str) -> dict[str, Any] | None:
    p = _cache_path(cache_dir, key)
    if not p.exists():
        return None
    try:
        entry: dict[str, Any] = json.loads(files.read_text(p))
        return entry
    except (ValueError, OSError):
        return None


def _cache_age_hours(entry: dict[str, Any]) -> float:
    try:
        ts = datetime.fromisoformat(entry["scraped_at"])
    except (KeyError, ValueError):
        return float("inf")
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return (datetime.now(UTC) - ts).total_seconds() / 3600.0


def _write_cache(cache_dir: Path, key: str, recs: list[InsiderTransaction]) -> None:
    entry = {
        "key": key,
        "scraped_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "records": [r.to_dict() for r in recs],
    }
    files.write_json(_cache_path(cache_dir, key), entry, indent=2)


def _records_from_cache(entry: dict[str, Any]) -> list[InsiderTransaction]:
    return [InsiderTransaction(**r) for r in entry.get("records", [])]


def scrape_many(
    targets: Iterable[dict[str, Any]],
    cache_dir: Path | None = None,
    max_age_hours: float = 12.0,
    force: bool = False,
    *,
    scraper_factory: Callable[[], Any],
    source: str,
    on_progress: Callable[[int, int, str], None] | None = None,
    outcome: dict[str, Any] | None = None,
    pause_s: float = 1.0,
) -> dict[str, list[InsiderTransaction]]:
    """targets: iterable of {name, exchange, ticker}. Returns {key: [...]}.

    When `cache_dir` is given, a company whose cached data is younger than
    `max_age_hours` is served from cache instead of being re-fetched (unless
    `force`). The browser is only launched if at least one company needs
    fetching. One target failing (block / not covered) never aborts the rest,
    and a failed fetch falls back to any stale cache so data is not lost.

    `scraper_factory` supplies the session: any context manager exposing
    `.fetch(exchange, ticker, name) -> list[InsiderTransaction]`. `source` names
    the data source, and its cache lives in a sub-folder of that name so keys
    from different sources never collide.

    `on_progress(done, total, label)` is called before each fetch and once more
    when the batch ends, so a caller can drive a progress bar. It counts only
    companies actually fetched, not cache hits — a run that serves 200 of 215
    from cache does ~15 companies of work, and a bar counting the other 200 as
    progress would sit at 93% before the slow part even began. `label` names the
    company being fetched *now* (empty at the end). Exceptions from the callback
    are never allowed to break a scrape.

    `outcome`, when given, is filled with what actually happened: `fetched`
    (companies that answered), `failed` (blocked or errored, served from stale
    cache), `cached` (fresh enough that no fetch was needed), `untouched`
    (skipped after a stop) and `stopped` (why the batch gave up early, else "").
    The results alone cannot say this: a failed company is returned with its
    *cached* records, so a run that fetched nothing at all looks the same as one
    that fetched everything.
    """
    tally: dict[str, Any] = {
        "fetched": 0,
        "failed": 0,
        "cached": 0,
        "untouched": 0,
        "stopped": "",
    }
    if outcome is not None:
        outcome.clear()
        outcome.update(tally)
        tally = outcome
    targets = list(targets)
    results: dict[str, list[InsiderTransaction]] = {}
    to_fetch: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []

    if cache_dir is not None:
        cache_dir = cache_dir / source
        cache_dir.mkdir(parents=True, exist_ok=True)

    for t in targets:
        key = f"{t['exchange'].upper()}:{t['ticker'].upper()}"
        entry = _read_cache(cache_dir, key) if cache_dir else None
        if entry is not None and not force and _cache_age_hours(entry) < max_age_hours:
            recs = _records_from_cache(entry)
            results[key] = recs
            age = _cache_age_hours(entry)
            print(f"  [{key}] {t.get('name', '')}: cached ({len(recs)} txns, {age:.1f}h old)")
            tally["cached"] += 1
        else:
            to_fetch.append((key, t, entry))

    def progress(done: int, label: str) -> None:
        """Report, but never let a reporting bug take the scrape down with it."""
        if on_progress is None:
            return
        with contextlib.suppress(Exception):
            on_progress(done, len(to_fetch), label)

    if not to_fetch:
        progress(0, "")
        return results

    blocked_in_a_row = 0
    with scraper_factory() as scraper:
        for done, (key, t, entry) in enumerate(to_fetch):
            # Announced before the fetch, not after: a bar that only moves on
            # completion shows nothing at all for the first (slowest) company,
            # which is exactly when the user is wondering if it hung.
            progress(done, str(t.get("name") or key))
            stop = ""
            try:
                recs = scraper.fetch(t["exchange"], t["ticker"], t.get("name", ""))
                results[key] = recs
                if cache_dir:
                    _write_cache(cache_dir, key, recs)
                status = f"{len(recs)} transactions" if recs else "no trades"
                print(f"  [{key}] {t.get('name', '')}: {status}")
                tally["fetched"] += 1
                blocked_in_a_row = 0
            except BotBlocked as e:
                results[key] = _records_from_cache(entry) if entry else []
                note = " (using stale cache)" if entry else ""
                print(f"  [{key}] BLOCKED: {e}{note}")
                tally["failed"] += 1
                blocked_in_a_row += 1
                if e.fatal:
                    stop = str(e)
                elif blocked_in_a_row >= _MAX_CONSECUTIVE_BLOCKS:
                    stop = f"blocked {blocked_in_a_row} times in a row"
            except Exception as e:  # keep the batch alive, unless it cannot live
                results[key] = _records_from_cache(entry) if entry else []
                note = " (using stale cache)" if entry else ""
                print(f"  [{key}] ERROR: {type(e).__name__}: {str(e)[:120]}{note}")
                tally["failed"] += 1
                if getattr(e, "fatal", False):
                    stop = str(e)
            if stop:
                rest = to_fetch[done + 1 :]
                for rkey, _rt, rentry in rest:
                    results[rkey] = _records_from_cache(rentry) if rentry else []
                tally["untouched"] = len(rest)
                tally["stopped"] = stop
                print(
                    f"  Stopping early ({stop}): {len(rest)} companies left untouched, "
                    "their cached data kept."
                )
                break
            if pause_s:
                time.sleep(pause_s)  # be polite between requests

    progress(len(to_fetch), "")
    return results
