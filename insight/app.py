#!/usr/bin/env python3
# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""InSight desktop/web app — view insider transactions in a window.

Runs a tiny local web server and serves a single-page UI: a scrollable feed
grouped by watchlist company, each showing its individual insider transactions
(newest first) as a table plus share-activity charts — who traded, when, on
which side, and for how much.

Usage (installed via `uv tool install`, or `uv run insight` from a checkout):
    insight                 # serve on http://127.0.0.1:8765 + open browser
    insight --window        # open as a standalone desktop window (chromeless)
    insight --port 9000
    insight --no-browser    # don't auto-open a browser

Data comes from the newest data/insider_YYYY-MM-DD.json in the per-user app
folder (see insight.paths), produced by `insight-scrape`. Run the scraper to
refresh; reload the page to see updates.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from . import ai, autostart, interviews, notes, notify, paths, profiles, settings, storage
from .aggregate import load_insiders_view, load_view
from .issuers import add_to_watchlist, remove_from_watchlist, search_issuers

# The UI lives inside the package (importlib.resources) so it is available when
# installed globally with the source repo deleted.
_WEBUI = resources.files("insight").joinpath("webui")

# Editable watchlist + scrape output live in the per-user app folder.
# Rebound after a storage move so this process follows the new folder
# without a restart. `paths` itself re-reads the pointer on every call;
# these two are the copies a long-running server would otherwise keep.
DATA_DIR = paths.data_dir()
CONFIG = paths.config_file()


def _rebind_paths() -> None:
    global DATA_DIR, CONFIG
    DATA_DIR = paths.data_dir()
    CONFIG = paths.config_file()


# ---- background refresh (re-scrape) job state ----
_refresh_lock = threading.Lock()
# done/total/label drive the progress bar. total==0 means "no countable work yet"
# (starting up, discovering, or a cache-only run), and the UI shows an
# indeterminate bar rather than a misleading 0%.
_refresh = {
    "running": False,
    "message": "",
    "finished": False,
    "ok": False,
    "date": None,
    "done": 0,
    "total": 0,
    "label": "",
    # Which source a combined fetch is on, e.g. "SEDI: ". Shown before the
    # count, so "Fetching 3 of 107" says whose 107 it is.
    "phase": "",
    # One row per Fetch all stage, so the page can show all four at once.
    # Empty for a single-source job, which keeps the one progress bar.
    "phases": [],
}


_FETCH_PHASE_NAMES = ("MarketBeat", "SEDI", "SEC EDGAR", "Followed insiders")
_PHASE_BY_PREFIX = {
    "MarketBeat: ": "MarketBeat",
    "SEDI: ": "SEDI",
    "SEC EDGAR: ": "SEC EDGAR",
    "Followed insiders: ": "Followed insiders",
}


def _phase_row(name: str) -> dict[str, Any] | None:
    """Caller holds `_refresh_lock`."""
    for row in _refresh.get("phases") or []:
        if row.get("name") == name:
            return row
    return None


def _begin_fetch_phases() -> None:
    """Four rows, two of them already at work: MarketBeat and SEDI start together."""
    with _refresh_lock:
        _refresh["phases"] = [
            {
                "name": "MarketBeat",
                "state": "running",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "starting",
            },
            {
                "name": "SEDI",
                "state": "running",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "opening the browser",
            },
            {
                "name": "SEC EDGAR",
                "state": "waiting",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "",
            },
            {
                "name": "Followed insiders",
                "state": "waiting",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "",
            },
        ]


def _mark_phase_running(name: str, done: int, total: int, label: str) -> None:
    """Caller holds `_refresh_lock`. A finished row stays finished."""
    row = _phase_row(name)
    if row is None or row["state"] in ("done", "failed", "skipped"):
        return
    row.update(state="running", done=done, total=total, label=label)
    if label:
        row["detail"] = ""


def _phase_counts(out: dict[str, Any]) -> str:
    parts: list[str] = []
    for key, word in (
        ("fetched", "fetched"),
        ("cached", "already up to date"),
        ("failed", "failed"),
    ):
        n = int(out.get(key) or 0)
        if n:
            parts.append(f"{n} {word}")
    return ", ".join(parts)


def _finish_phase(name: str, out: dict[str, Any], n: int) -> None:
    """Record how a Fetch all stage ended, for its own row."""
    with _refresh_lock:
        row = _phase_row(name)
        if row is None:
            return
        err = str(out.get("error") or "")
        if err.startswith("skipped"):
            row.update(state="skipped", label="", detail="no SEC contact configured")
            return
        if err or out.get("stopped"):
            row.update(
                state="failed",
                label="",
                detail=err or str(out.get("stopped") or "failed"),
            )
            return
        detail = _phase_counts(out)
        accounted = int(out.get("fetched") or 0) + int(out.get("cached") or 0)
        failed = int(out.get("failed") or 0)
        state = "failed" if failed and not accounted else "done"
        total = max(n, accounted, int(row.get("total") or 0))
        if state == "done":
            row.update(state=state, done=total, total=total, label="", detail=detail)
        else:
            row.update(state=state, label="", detail=detail)


def _sedi_notice(message: str) -> None:
    """SEDI's scraper asking for the user (or saying it no longer needs them).
    Shown in place of the progress line, flagged so the page makes it stand out:
    a bot check waiting on a person used to read as "Fetching 1 of 190"."""
    with _refresh_lock:
        _refresh["attention"] = bool(message)
        _show_message(message or "SEDI: check cleared, continuing…")
        row = _phase_row("SEDI")
        if row is not None and row["state"] == "running":
            row["detail"] = message or "check cleared, continuing"


def _progress(done: int, total: int, label: str) -> None:
    """Publish scrape progress for /api/refresh/status."""
    with _refresh_lock:
        _refresh.update(done=done, total=total, label=label, attention=False)
        if total:
            where = f" — {label}" if label else ""
            phase = _refresh.get("phase") or ""
            _show_message(f"{phase}Fetching {min(done + 1, total)} of {total}{where}")
            name = _PHASE_BY_PREFIX.get(str(phase))
            if name:
                _mark_phase_running(name, done, total, label)


# The insider search is a *browser* job, so it shares the refresh job slot rather
# than getting its own: SEDI is driven through one visible window with one
# profile, and two of those at once would fight over the same session. Sharing
# the slot also means the UI's existing "a job is running" handling — disabled
# buttons, progress bar, polling — covers it for free.
_insider_result: dict[str, Any] = {"name": "", "companies": [], "unresolved": []}


def _do_insider_search(name: str) -> None:
    """Ask SEDI which companies one insider has filed against (⛏ Find companies).

    Their trades are stored, in every company, the same way a Fetch all stores
    them for followed insiders: the Insiders tab is not gated by the watchlist,
    so it shows the person's whole activity, while the Companies tab still shows
    only watchlist companies. The panel lists what was found, with + Add.
    """
    try:
        from . import finds
        from .issuers import in_watchlist, load_watchlist
        from .scrape import write_outputs
        from .sedi import SediScraper

        with _refresh_lock:
            _refresh["message"] = (
                f"Opening SEDI for “{name}” — the browser pops up if a CAPTCHA appears…"
            )
        saved = finds.load(paths.insider_finds_file())
        edgar = _edgar_session()
        with SediScraper(
            headless=False,
            profile_dir=paths.sedi_profile_dir(),
            capture_dir=paths.sedi_debug_dir(),
            history_path=paths.sedi_history_file(),
            on_notice=_sedi_notice,
        ) as sedi:
            if edgar is not None:
                edgar.__enter__()
            kept, kept_us = _search_insider(sedi, edgar, name, saved)
        for records, tag in ((kept, "sedi_people"), (kept_us, "edgar_people")):
            if records:
                by_company: dict[str, list[Any]] = {}
                for r in records:
                    by_company.setdefault(f"{r.exchange}:{r.ticker}", []).append(r)
                write_outputs(by_company, DATA_DIR, date.today().isoformat(), source=tag)

        result = finds.load(paths.insider_finds_file()).get(name) or finds.summarize([])
        cfg = load_watchlist(CONFIG)
        companies = [
            {**c, "on_watchlist": bool(c.get("resolved"))
             and in_watchlist(cfg, c.get("exchange", ""), c.get("ticker", ""))}
            for c in result.get("companies") or []
        ]  # fmt: skip
        _insider_result.update(
            name=name, companies=companies, unresolved=result.get("unresolved") or []
        )
        filings = sum(int(c["txn_count"]) for c in companies)
        found = sum(1 for c in companies if not c["on_watchlist"] and c["resolved"])
        with _refresh_lock:
            _refresh.update(
                running=False,
                finished=True,
                ok=True,
                message=(
                    f"{name}: {filings} filings across {len(companies)} company(ies)"
                    + (f" — {found} not on your watchlist." if found else ".")
                    if companies
                    else f"No SEDI filings found for “{name}”."
                ),
                done=_refresh["total"],
                label="",
            )
    except Exception as e:
        with _refresh_lock:
            _refresh.update(
                running=False,
                finished=True,
                ok=False,
                message=f"Insider search failed: {type(e).__name__}: {e}",
            )
        traceback.print_exc()
    finally:
        # The browser has closed, so its caches are safe to drop; the cookie that
        # carries the solved CAPTCHA is never touched.
        with contextlib.suppress(Exception):
            from .profiles import prune_profile

            prune_profile(paths.sedi_profile_dir())


def _sedi_page_keys() -> list[str]:
    """EXCH:TICKER for every company with a saved SEDI report snapshot, so the UI
    can show its 'SEDI report' button only where a cached page actually exists."""
    keys = []
    for f in paths.sedi_pages_dir().glob("*.html"):
        exch, sep, ticker = f.stem.partition("_")
        if sep and exch and ticker:
            keys.append(f"{exch.upper()}:{ticker.upper()}")
    return keys


def _read_sedi_page(exchange: str, ticker: str) -> bytes | None:
    """The saved SEDI report HTML for a company, with a <base> injected so its
    relative CSS/image URLs resolve back to sedi.ca. None if never snapshotted.
    The filename is derived (sanitized) from the ticker, so the query can't be
    used to read arbitrary files."""
    path = paths.sedi_pages_dir() / paths.sedi_page_filename(exchange, ticker)
    if not path.exists():
        return None
    try:
        html = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    base = '<base href="https://www.sedi.ca/sedi/">'
    i = html.lower().find("<head")
    j = html.find(">", i) if i != -1 else -1
    html = (html[: j + 1] + base + html[j + 1 :]) if j != -1 else base + html
    return html.encode("utf-8")


def _fire_alarms() -> None:
    """Fire alarms for newly-seen transactions (never let this break a fetch)."""
    try:
        from .notify import evaluate_and_notify

        evaluate_and_notify(paths.notify_file(), DATA_DIR)
    except Exception:
        traceback.print_exc()


def _refresh_summary(results, targets, outcome: dict[str, Any] | None) -> tuple[bool, str]:
    """(ok, message) for the end of a refresh.

    Counted from `outcome`, not from the results: a company that failed comes
    back with its cached records, so a run that fetched nothing used to report
    "Done" over a screen of old data.
    """
    covered = sum(1 for v in results.values() if v)
    total = sum(len(v) for v in results.values())
    done = f"Done — {total} transactions across {covered}/{len(targets)} companies."
    if not outcome:
        return True, done
    fetched, failed = int(outcome.get("fetched", 0)), int(outcome.get("failed", 0))
    stopped = str(outcome.get("stopped") or "")
    if stopped:
        return False, (
            f"Stopped after {fetched + failed} of {len(targets)} companies: {stopped}. "
            "Cached data was kept for the rest."
        )
    if failed and not fetched:
        return False, f"Nothing fetched: all {failed} companies failed. Cached data was kept."
    if failed:
        return True, f"{done[:-1]} ({failed} failed, shown from cache)."
    return True, done


def _finish_refresh(results, targets, run_date: str, outcome=None) -> None:
    """Shared refresh tail: fire alarms, then mark the job done with a summary."""
    _fire_alarms()
    ok, message = _refresh_summary(results, targets, outcome)
    with _refresh_lock:
        _refresh.update(
            running=False,
            finished=True,
            ok=ok,
            warn=not ok,
            phase="",
            date=run_date,
            message=message,
            # Full, not cleared: the bar reads 100% for the moment before it is
            # hidden, rather than snapping back to empty on the last poll.
            done=_refresh["total"],
            label="",
        )


# A combined fetch reuses anything fetched successfully this recently, so a
# second press (or one after a partial failure) only does the work that is
# actually missing. A failed fetch is never cached, so it is always retried.
_FRESH_HOURS = 1.0


def _watchlist_targets() -> list[dict[str, Any]]:
    return [
        c
        for c in json.loads(CONFIG.read_text())["companies"]
        if not str(c.get("name", "")).startswith("_")
    ]


# MarketBeat runs beside the SEDI company pass (its own headless browser, not
# the SEDI profile). The bar stays on SEDI, which is the phase that can ask
# for a person; MarketBeat's place in line is a short suffix on that message.
# `base_message` is the foreground line without that suffix, so a later
# MarketBeat tick can refresh the suffix alone.
# Mixed bool/int/str values. Left unannotated, mypy types this as
# dict[str, object] and then rejects int() on the counts.
_mb_bg: dict[str, Any] = {"running": False, "done": 0, "total": 0, "label": ""}
_status_base = ""


def _marketbeat_clause() -> str:
    """Caller holds `_refresh_lock`. Empty when MarketBeat owns the bar itself."""
    if not _mb_bg.get("running") or not _mb_bg.get("total"):
        return ""
    if str(_refresh.get("phase") or "").startswith("MarketBeat"):
        return ""
    done = min(int(_mb_bg["done"]) + 1, int(_mb_bg["total"]))
    return f" · MarketBeat {done} of {_mb_bg['total']}"


def _show_message(base: str) -> None:
    """Caller holds `_refresh_lock`. A bot-check notice is never given a suffix:
    that line is the one the user has to see."""
    global _status_base
    _status_base = base
    extra = "" if _refresh.get("attention") else _marketbeat_clause()
    _refresh["message"] = base + extra


def _set_phase(phase: str, message: str) -> None:
    with _refresh_lock:
        _refresh.update(phase=phase, done=0, total=0, label="", attention=False)
        _show_message(message)
        name = _PHASE_BY_PREFIX.get(phase)
        row = _phase_row(name) if name else None
        if row is not None and row["state"] == "waiting":
            row.update(state="running", detail=message)


def _reset_marketbeat_background() -> None:
    global _status_base
    with _refresh_lock:
        _mb_bg.update(running=False, done=0, total=0, label="")
        _status_base = ""


def _marketbeat_progress(done: int, total: int, label: str) -> None:
    """MarketBeat's progress while SEDI (or a later phase) owns the bar.

    Counts stay on the foreground phase. Once that phase has finished and
    MarketBeat is the only work left, this takes the bar over.
    """
    with _refresh_lock:
        _mb_bg.update(running=True, done=done, total=total, label=label)
        _mark_phase_running("MarketBeat", done, total, label)
        if _refresh.get("attention"):
            return
        phase = str(_refresh.get("phase") or "")
        # Any other named phase (SEDI, EDGAR, followed insiders) keeps the bar.
        # An empty phase, or one already handed to MarketBeat, shows its count.
        if phase and not phase.startswith("MarketBeat"):
            _show_message(_status_base)
            return
        _refresh.update(phase="MarketBeat: ", done=done, total=total, label=label, attention=False)
        where = f" — {label}" if label else ""
        if total:
            _show_message(f"MarketBeat: Fetching {min(done + 1, total)} of {total}{where}")


def _marketbeat_finished() -> None:
    with _refresh_lock:
        _mb_bg["running"] = False
        if _refresh.get("attention") or not _status_base:
            return
        _show_message(_status_base)


def _adopt_marketbeat_bar() -> None:
    """SEDI is done and MarketBeat is still fetching: point the bar at it."""
    with _refresh_lock:
        if not _mb_bg.get("running"):
            return
        done, total = int(_mb_bg["done"]), int(_mb_bg["total"])
        label = str(_mb_bg["label"])
        _refresh.update(phase="MarketBeat: ", done=done, total=total, label=label, attention=False)
        where = f" — {label}" if label else ""
        if total:
            _show_message(f"MarketBeat: Fetching {min(done + 1, total)} of {total}{where}")


def _marketbeat_phase(
    targets: list[dict[str, Any]],
    discover: bool,
    outcome: dict[str, Any],
    *,
    force: bool,
    max_age_hours: float,
    on_progress: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch from MarketBeat (headless, unattended). Returns (results, targets)."""
    from .marketbeat import discover_tickers, scrape_many
    from .scrape import write_outputs

    targets = list(targets)
    if discover:
        if on_progress is None:
            # Only when MarketBeat is the job on screen. Alongside SEDI this
            # would replace the line that says a check needs solving.
            with _refresh_lock:
                _show_message("Discovering ticker universe…")
        seen = {f"{t.get('exchange', '').upper()}:{t.get('ticker', '').upper()}" for t in targets}
        for d in discover_tickers(["TSE"]):
            key = f"{d['exchange']}:{d['ticker']}"
            if key not in seen:
                targets.append(d)
                seen.add(key)
    results = scrape_many(
        targets,
        headless=True,
        cache_dir=paths.cache_dir(),
        max_age_hours=max_age_hours,
        force=force,
        delisted_path=paths.delisted_file(),
        on_progress=on_progress or _progress,
        outcome=outcome,
    )
    write_outputs(results, DATA_DIR, date.today().isoformat())
    return results, targets


def _sedi_phase(
    targets: list[dict[str, Any]],
    outcome: dict[str, Any],
    *,
    force: bool,
    max_age_hours: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch the Canadian companies from SEDI (a minimized, visible browser that
    pops up for a CAPTCHA). Returns (results, targets)."""
    from .marketbeat import scrape_many
    from .scrape import write_outputs
    from .sedi import SEDI_PAUSE_S, SediScraper, is_canadian

    canadian = [t for t in targets if is_canadian(t)]  # SEDI is Canada-only
    results = scrape_many(
        canadian,
        cache_dir=paths.cache_dir(),
        max_age_hours=max_age_hours,
        force=force,
        on_progress=_progress,
        scraper_factory=lambda: SediScraper(
            headless=False,
            profile_dir=paths.sedi_profile_dir(),
            # Snapshot each company's report page. Without this the button
            # scrapes the data but saves no pages, so the "⛏ SEDI report" link
            # never appears for anyone who never runs the CLI.
            pages_dir=paths.sedi_pages_dir(),
            # dump HTML for any company that yields no rows, so an empty result
            # can be diagnosed rather than being silent.
            capture_dir=paths.sedi_debug_dir(),
            # after a company's first full fetch, ask only for what is new
            history_path=paths.sedi_history_file(),
            on_notice=_sedi_notice,
        ),
        source="sedi",
        pause_s=SEDI_PAUSE_S,
        outcome=outcome,
    )
    write_outputs(results, DATA_DIR, date.today().isoformat(), source="sedi")
    return results, canadian


def _edgar_session() -> Any:
    """An EDGAR session, or None when no SEC contact email is configured (the
    SEC refuses anonymous clients, so there is nothing to try)."""
    from .edgar import EdgarScraper, contact

    if not contact():
        return None
    return EdgarScraper(paths.cache_dir() / "edgar")


def _edgar_since_for(prior: dict[str, Any] | None) -> str | None:
    """Overlap start date for an incremental EDGAR insider search, or None for full."""
    if not prior:
        return None
    try:
        then = datetime.fromisoformat(str(prior.get("searched_at")))
    except (TypeError, ValueError):
        return None
    if (datetime.now(UTC) - then).days >= 90:
        return None
    return (then.date() - timedelta(days=30)).isoformat()


def _fetch_edgar_insider(edgar: Any, name: str, since: str | None) -> list[Any]:
    if since:
        try:
            return edgar.fetch_insider(name, since=since)
        except TypeError:
            pass
    return edgar.fetch_insider(name)


def _search_insider(
    sedi: Any,
    edgar: Any,
    name: str,
    saved: dict[str, Any],
    *,
    watchlist: list[dict[str, Any]] | None = None,
    known_tickers: dict[str, tuple[str, str]] | None = None,
    unresolved_session: set[str] | None = None,
    existing_records: list[dict[str, Any]] | None = None,
) -> tuple[list[Any], list[Any]]:
    """One followed insider, in Canada (SEDI) and the US (EDGAR): match issuers
    to tickers, save what was found, and return (sedi, edgar) records that have
    a ticker (the store is keyed on one). The first search for someone is folded
    into their alarm's baseline: it brings in trades in companies the alarm never
    watched, and the recent ones are not news just because the app had not seen
    them. An EDGAR failure never costs the SEDI result; a SEDI block raises."""
    from . import edgar as sec
    from . import finds, notify
    from .aggregate import _person_key, _txn_key, load_all_records
    from .issuers import load_watchlist
    from .marketbeat import BotBlocked, BrowserGone
    from .sedi import align_to_watchlist, resolve_tickers

    if watchlist is None:
        watchlist = load_watchlist(CONFIG).get("companies") or []
    prior = saved.get(name) if name in saved and saved.get(name) else None
    known = [c.get("issuer_name", "") for c in (prior or {}).get("companies") or []]
    edgar_since = _edgar_since_for(prior)

    edgar_pool: ThreadPoolExecutor | None = None
    edgar_future = None
    if edgar is not None:
        edgar_pool = ThreadPoolExecutor(max_workers=1)
        edgar_future = edgar_pool.submit(_fetch_edgar_insider, edgar, name, edgar_since)

    def _collect_edgar() -> list[Any]:
        if edgar_future is None:
            return []
        try:
            return sec.align_to_watchlist(edgar_future.result(), watchlist)
        except Exception as e:  # EDGAR down or slow: SEDI's answer still stands
            print(f"  [insider:{name}] EDGAR: {type(e).__name__}: {e}")
            return []

    us: list[Any] = []
    try:
        try:
            try:
                records = sedi.fetch_insider(name, known, full=not prior)
            except TypeError:
                records = sedi.fetch_insider(name, known)
        except LookupError:
            us = _collect_edgar()
            if not us:
                raise
            records = []
        else:
            us = _collect_edgar()
    except (BotBlocked, BrowserGone):
        if edgar_pool is not None:
            edgar_pool.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        if edgar_pool is not None:
            edgar_pool.shutdown(wait=False)

    if records:
        try:
            records, unresolved = resolve_tickers(
                records,
                watchlist=watchlist,
                known=known_tickers,
                skip_unresolved=unresolved_session,
            )
        except TypeError:
            records, unresolved = resolve_tickers(records)
        align_to_watchlist(records, watchlist)
    else:
        unresolved = []

    kept = [r for r in records if r.ticker]
    kept_us = [r for r in us if r.ticker]
    if prior:
        if existing_records is None:
            pkey = _person_key(name)
            base_recs = [
                r
                for r in load_all_records(DATA_DIR)
                if _person_key(str(r.get("insider_name") or "")) == pkey
            ]
        else:
            base_recs = list(existing_records)
        seen_keys: set[tuple[Any, ...]] = set()
        merged_recs: list[Any] = []
        for r in [*base_recs, *[x.to_dict() for x in kept + kept_us]]:
            k = _txn_key(r)
            if k not in seen_keys:
                seen_keys.add(k)
                merged_recs.append(r)
        unresolved_recs = [r for r in records if not r.ticker]
        summary = finds.summarize([*merged_recs, *unresolved_recs], unresolved)
        summary = finds.merge(prior, summary, exact_resolved=bool(base_recs))
    else:
        summary = finds.summarize(records + us, unresolved)
    finds.save(paths.insider_finds_file(), name, summary)
    if name not in saved:
        notify.absorb_into_baselines(paths.notify_file(), [r.to_dict() for r in kept + kept_us])
    return kept, kept_us


def _people_phase(outcome: dict[str, Any], *, max_age_hours: float) -> list[str]:
    """Search SEDI and EDGAR for every followed insider (everyone with a 🔔
    alarm) and store their trades in *every* company, watchlist or not.

    That is what makes the Insiders tab show a person's whole activity, and what
    feeds the suggestions of companies to add. Returns the followed names.
    """
    from . import finds, notify
    from .aggregate import _person_key, load_all_records
    from .issuers import load_watchlist
    from .marketbeat import BotBlocked, BrowserGone
    from .scrape import write_outputs
    from .sedi import SediScraper

    names = notify.followed_insiders(paths.notify_file())
    saved = finds.load(paths.insider_finds_file())
    due = [n for n in names if finds.age_hours(saved.get(n, {})) >= max_age_hours]
    outcome.update(fetched=0, failed=0, cached=len(names) - len(due), untouched=0, stopped="")
    if not due:
        return names

    watchlist = load_watchlist(CONFIG).get("companies") or []
    known_tickers = finds.known_tickers(saved)
    unresolved_session: set[str] = set()
    by_person: dict[str, list[dict[str, Any]]] | None = None
    if any(n in saved and saved.get(n) for n in due):
        by_person = {}
        for r in load_all_records(DATA_DIR):
            pkey = _person_key(str(r.get("insider_name") or ""))
            if pkey:
                by_person.setdefault(pkey, []).append(r)

    canada: dict[str, list[Any]] = {}
    us: dict[str, list[Any]] = {}
    edgar = _edgar_session()
    with SediScraper(
        headless=False,
        profile_dir=paths.sedi_profile_dir(),
        capture_dir=paths.sedi_debug_dir(),
        history_path=paths.sedi_history_file(),
        on_notice=_sedi_notice,
    ) as sedi:
        if edgar is not None:
            edgar.__enter__()
        for i, name in enumerate(due):
            _progress(i, len(due), name)
            existing = by_person.get(_person_key(name), []) if by_person is not None else None
            try:
                found, found_us = _search_insider(
                    sedi,
                    edgar,
                    name,
                    saved,
                    watchlist=watchlist,
                    known_tickers=known_tickers,
                    unresolved_session=unresolved_session,
                    existing_records=existing,
                )
                for r in found:
                    canada.setdefault(f"{r.exchange}:{r.ticker}", []).append(r)
                for r in found_us:
                    us.setdefault(f"{r.exchange}:{r.ticker}", []).append(r)
                outcome["fetched"] += 1
                print(f"  [insider:{name}] searched")
            except (BotBlocked, BrowserGone) as e:
                outcome["failed"] += 1
                outcome["untouched"] = len(due) - i - 1
                outcome["stopped"] = str(e)
                print(f"  [insider:{name}] BLOCKED: {e}")
                break
            except Exception as e:  # one person failing never costs the others
                outcome["failed"] += 1
                print(f"  [insider:{name}] ERROR: {type(e).__name__}: {e}")
    _progress(len(due), len(due), "")
    today = date.today().isoformat()
    if canada:
        write_outputs(canada, DATA_DIR, today, source="sedi_people")
    if us:
        write_outputs(us, DATA_DIR, today, source="edgar_people")
    return names


def _edgar_phase(
    targets: list[dict[str, Any]],
    outcome: dict[str, Any],
    *,
    force: bool,
    max_age_hours: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch the US companies from SEC EDGAR. Returns (results, targets).

    A company's first EDGAR fetch brings in two years of filings, most of which
    the app never had (MarketBeat carries a fraction), so those are folded into
    the alarms' baselines rather than announced as new.
    """
    from . import notify
    from .aggregate import load_all_records
    from .edgar import EdgarClient, EdgarScraper, contact, never_fetched, sec_registrants
    from .marketbeat import scrape_many
    from .scrape import write_outputs

    cache = paths.cache_dir() / "edgar"
    on_sedi = {
        f"{r.get('exchange')}:{r.get('ticker')}"
        for r in load_all_records(DATA_DIR)
        if r.get("source") == "sedi"
    }
    us = sec_registrants(targets, EdgarClient(contact(), cache).listings(), on_sedi)
    first = never_fetched(cache, us)
    results = scrape_many(
        us,
        cache_dir=paths.cache_dir(),
        max_age_hours=max_age_hours,
        force=force,
        on_progress=_progress,
        scraper_factory=lambda: EdgarScraper(cache),
        source="edgar",
        outcome=outcome,
    )
    new = [r.to_dict() for key in first for r in results.get(key) or []]
    if new:
        notify.absorb_into_baselines(paths.notify_file(), new)
    write_outputs(results, DATA_DIR, date.today().isoformat(), source="edgar")
    return results, us


def _do_refresh(discover: bool = False, source: str = "marketbeat"):
    """Re-scrape and write a new dated snapshot.

    Runs in a background thread so the HTTP request returns immediately; the
    UI polls /api/refresh/status. Imports are local so a missing scraper dep
    (e.g. Playwright not installed) surfaces as a job error, not an app crash.

    `source="all"` is what the UI's one Fetch button runs: MarketBeat for the
    watchlist (plus the ~215-company TSE universe when `discover` is set) at
    the same time as SEDI for the Canadian companies. They use different
    browsers, so the overlap is safe; the SEDI profile is still only ever
    opened once. EDGAR waits until SEDI has written, because it skips any
    company SEDI already covers. Both company sources, because neither is
    complete on its own: SEDI's report for a large issuer can miss officers
    MarketBeat lists, and MarketBeat misses most small TSX-V names. Trades
    both report are shown once (`aggregate.drop_cross_source_twins`). Anything
    fetched successfully within `_FRESH_HOURS` is reused rather than fetched
    again. Each phase writes its own snapshot, so a SEDI failure keeps
    whatever MarketBeat already saved.

    `source="marketbeat"` / `"sedi"` run one source alone, always fresh.
    """
    try:
        targets = _watchlist_targets()
        run_date = date.today().isoformat()

        if source == "all":
            from .edgar import contact, is_us

            mb_out: dict[str, Any] = {}
            sedi_out: dict[str, Any] = {}
            edgar_out: dict[str, Any] = {}
            people_out: dict[str, Any] = {}
            mb_targets: list[dict[str, Any]] = []
            sedi_targets: list[dict[str, Any]] = []
            edgar_targets: list[dict[str, Any]] = []
            people: list[str] = []
            mb_age = 12.0 if discover else _FRESH_HOURS  # the universe is ~215 deep
            # EDGAR is the official record for US companies and a superset of
            # MarketBeat's (which also mixes in Congress members' trades), so
            # MarketBeat only covers them when there is no SEC contact to use.
            sec_ready = bool(contact())
            mb_list = [t for t in targets if not (sec_ready and is_us(t))]
            fetched_mb: dict[str, list[dict[str, Any]]] = {}

            def _run_marketbeat() -> None:
                try:
                    _results, fetched_mb["targets"] = _marketbeat_phase(
                        mb_list,
                        discover,
                        mb_out,
                        force=False,
                        max_age_hours=mb_age,
                        on_progress=_marketbeat_progress,
                    )
                except Exception as e:  # SEDI's result still stands
                    mb_out["error"] = f"{type(e).__name__}: {e}"
                    traceback.print_exc()
                finally:
                    _finish_phase("MarketBeat", mb_out, len(fetched_mb.get("targets") or []))
                    _marketbeat_finished()

            _reset_marketbeat_background()
            _begin_fetch_phases()
            _set_phase(
                "SEDI: ",
                "Opening SEDI… a browser runs minimized; it pops up if a CAPTCHA needs solving.",
            )
            mb_thread = threading.Thread(target=_run_marketbeat, name="marketbeat", daemon=True)
            mb_thread.start()
            try:
                _results, sedi_targets = _sedi_phase(
                    targets, sedi_out, force=False, max_age_hours=_FRESH_HOURS
                )
            except Exception as e:
                sedi_out["error"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            _finish_phase("SEDI", sedi_out, len(sedi_targets))
            # EDGAR reads which companies SEDI covers, so it waits until that
            # snapshot is written. MarketBeat does not, and may still be going.
            _adopt_marketbeat_bar()
            mb_thread.join()
            mb_targets = list(fetched_mb.get("targets") or [])
            _set_phase("SEC EDGAR: ", "Fetching US companies from SEC EDGAR…")
            if not sec_ready:
                edgar_out["error"] = "skipped: set INSIGHT_SEC_CONTACT in .env"
            else:
                try:
                    _results, edgar_targets = _edgar_phase(
                        targets, edgar_out, force=False, max_age_hours=_FRESH_HOURS
                    )
                except Exception as e:
                    edgar_out["error"] = f"{type(e).__name__}: {e}"
                    traceback.print_exc()
            _finish_phase("SEC EDGAR", edgar_out, len(edgar_targets))
            _set_phase(
                "Followed insiders: ", "Searching SEDI and EDGAR for the insiders you follow…"
            )
            try:
                people = _people_phase(people_out, max_age_hours=_FRESH_HOURS)
            except Exception as e:
                people_out["error"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            _finish_phase("Followed insiders", people_out, len(people))
            try:
                from .edgar import EdgarClient
                from .edgar import contact as sec_contact
                from .issuers import load_watchlist
                from .stakes import refresh as refresh_stakes

                # Named 13F filers, not the watchlist. No new progress row: a
                # saved list is a handful of SEC reads, and an empty list is nothing.
                if sec_contact():
                    refresh_stakes(
                        paths.stakes_file(),
                        EdgarClient(sec_contact(), paths.cache_dir() / "edgar"),
                        load_watchlist(CONFIG).get("companies") or [],
                        paths.notify_file(),
                    )
            except Exception:
                traceback.print_exc()
            ok, warn, message = _fetch_all_summary(
                [
                    ("MarketBeat", mb_out, len(mb_targets)),
                    ("SEDI", sedi_out, len(sedi_targets)),
                    ("SEC EDGAR", edgar_out, len(edgar_targets)),
                    ("Followed insiders", people_out, len(people)),
                ]
            )
            message += _suggestion_note()
            _fire_alarms()
            with _refresh_lock:
                _refresh.update(
                    running=False,
                    finished=True,
                    ok=ok,
                    warn=warn,
                    date=run_date,
                    message=message,
                    phase="",
                    done=_refresh["total"],
                    label="",
                )
            return

        outcome: dict[str, Any] = {}
        if source == "sedi":
            _set_phase(
                "",
                "Opening a browser for SEDI — solve the CAPTCHA in that window if it appears…",
            )
            results, canadian = _sedi_phase(targets, outcome, force=True, max_age_hours=0)
            _finish_refresh(results, canadian, run_date, outcome)
            return

        with _refresh_lock:
            _refresh["message"] = f"Scraping {len(targets)} companies…"
        # A watchlist-only refresh is an explicit "get fresh data" action, so it
        # bypasses the cache (force=True). A discover run scrapes ~215 companies,
        # so it relies on the cache (force=False) to stay tractable on repeats.
        results, scraped = _marketbeat_phase(
            targets, discover, outcome, force=not discover, max_age_hours=12.0
        )
        _finish_refresh(results, scraped, run_date, outcome)
    except Exception as e:
        with _refresh_lock:
            _refresh.update(
                running=False,
                finished=True,
                ok=False,
                phase="",
                message=f"Refresh failed: {type(e).__name__}: {e}",
            )
        traceback.print_exc()


def _suggestions() -> list[dict[str, Any]]:
    from . import finds
    from .issuers import in_watchlist, load_watchlist

    cfg = load_watchlist(CONFIG)
    return finds.suggestions(
        finds.load(paths.insider_finds_file()), lambda e, t: in_watchlist(cfg, e, t)
    )


def _suggestion_note() -> str:
    """' 12 companies your followed insiders trade are not on your list.'"""
    try:
        n = len(_suggestions())
    except Exception:
        return ""
    if not n:
        return ""
    noun = "company" if n == 1 else "companies"
    return f" {n} {noun} your followed insiders trade are not on your list (Insiders tab)."


def _fetch_all_summary(
    phases: list[tuple[str, dict[str, Any], int]],
) -> tuple[bool, bool, str]:
    """(ok, warn, message) for a combined fetch, one clause per source.

    `ok` means something was fetched (or was already fresh), so the UI should
    reload; `warn` means some part failed, so the UI keeps the message up
    instead of letting it fade, since "SEDI stopped" is the part that matters.
    """
    clauses: list[str] = []
    got_any = warn = False
    for name, out, n in phases:
        if out.get("error"):
            clauses.append(f"{name} failed ({out['error']})")
            warn = True
            continue
        fetched, failed = int(out.get("fetched", 0)), int(out.get("failed", 0))
        cached, stopped = int(out.get("cached", 0)), str(out.get("stopped") or "")
        got_any = got_any or bool(fetched or cached)
        if stopped:
            clauses.append(f"{name} stopped after {fetched + failed} of {n}: {stopped}")
            warn = True
            continue
        parts = [f"{fetched} fetched"]
        if cached:
            parts.append(f"{cached} already up to date")
        if failed:
            parts.append(f"{failed} failed")
            warn = True
        clauses.append(f"{name}: {', '.join(parts)}")
    head = "Done" if got_any else "Nothing fetched"
    return got_any, warn, f"{head}. {'; '.join(clauses)}."


def _do_interview(url: str) -> None:
    """Fetch one interview's transcript and extract it, on the shared job slot.

    Runs on a thread so the UI keeps its progress bar. Every failure is reported
    through `_refresh` rather than raised: this is a user-initiated fetch of a
    third-party page, and the ways it can fail (no captions, no AI key, every
    route rate-limited) are all ordinary.
    """
    from .llm import NoRouteAvailable, default_router

    try:
        vid = interviews.video_id(url)
        with _refresh_lock:
            _refresh.update(message="Fetching the transcript…", done=0, total=3, label="")
        title = interviews.fetch_title(vid)
        published = interviews.fetch_published(vid)
        transcript = interviews.fetch_transcript(vid)
        if not transcript.strip():
            raise ValueError("this video has no captions to read")

        router = default_router()
        if not router.routes:
            raise ValueError("no AI key is turned on. Open Settings, then AI, and add one.")

        with _refresh_lock:
            _refresh.update(
                message=f"Reading “{title or vid}”…", done=1, total=3, label=title or vid
            )
        extraction = interviews.extract(
            router,
            transcript,
            watchlist=interviews.load_watchlist(CONFIG),
            url=url,
            vid=vid,
            title=title,
            published=published,
        )
        interviews.save_extraction(interviews.as_dict(extraction))
        found = len(extraction.mentions)
        with _refresh_lock:
            _refresh.update(
                running=False,
                finished=True,
                ok=True,
                done=3,
                total=3,
                message=f"{found} companies found in “{title or vid}”",
            )
    except NoRouteAvailable as e:
        _finish_interview(f"every LLM route declined: {str(e).splitlines()[0]}")
    except Exception as e:
        _finish_interview(f"{type(e).__name__}: {e}")


def _finish_interview(msg: str) -> None:
    with _refresh_lock:
        _refresh.update(running=False, finished=True, ok=False, message=msg, label="")


def _apply_bullets(video_id: str, company: str) -> tuple[bool, str]:
    """Append one company's interview bullets to its notes.

    Appended, never replacing: the notes are the user's own writing, and an
    interview is one more voice in them rather than the last word.
    """
    for row in interviews.load_saved():
        if row.get("video_id") != video_id:
            continue
        for c in row.get("companies") or []:
            if c.get("name") != company:
                continue
            bullets = [str(b) for b in (c.get("bullets") or [])]
            if not bullets:
                return False, "nothing to add"
            exchange, ticker = c.get("exchange", ""), c.get("ticker", "")
            if c.get("matched_name"):
                # The watchlist entry is the authority on where the note goes.
                for w in interviews.load_watchlist(CONFIG):
                    if w.get("name") == c["matched_name"]:
                        exchange, ticker = w.get("exchange", ""), w.get("ticker", "")
                        break
            if not (exchange and ticker):
                return False, "no exchange/ticker to file this under"
            existing = notes.load_notes(paths.notes_file()).get(
                notes.note_key(exchange, ticker), ""
            )
            fresh = [b for b in bullets if b not in existing]
            text = (existing.rstrip() + "\n" if existing.strip() else "") + "\n".join(fresh)
            saved, msg = notes.save_note(paths.notes_file(), exchange, ticker, text)
            if saved:
                interviews.mark_applied(video_id, company)
            return saved, msg
    return False, "interview or company not found"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quieter console
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            try:
                html = _WEBUI.joinpath("index.html").read_bytes()
            except (FileNotFoundError, OSError):
                self._send(500, b"UI file webui/index.html not found", "text/plain; charset=utf-8")
                return
            self._send(200, html, "text/html; charset=utf-8")
        elif path in ("/icon.png", "/favicon.ico", "/favicon.png"):
            try:
                png = _WEBUI.joinpath("icon.png").read_bytes()
            except (FileNotFoundError, OSError):
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            self._send(200, png, "image/png")
        elif path in ("/api/data", "/api/insiders", "/api/people"):
            qs = urllib.parse.parse_qs(parsed.query)
            m = qs.get("months", [""])[0]
            months = int(m) if m.isdigit() and int(m) > 0 else None
            d = qs.get("days", [""])[0]
            days = int(d) if d.isdigit() and int(d) > 0 else None
            # /api/people is the pre-rename name, kept working so a bookmark
            # or a script written against it does not break.
            insiders = path in ("/api/insiders", "/api/people")
            view = (load_insiders_view if insiders else load_view)(
                DATA_DIR, CONFIG, months=months, days=days
            )
            if path == "/api/data":
                view["sedi_pages"] = _sedi_page_keys()
            self._send_json(200, view)
        elif path == "/api/sedi-page":
            qs = urllib.parse.parse_qs(parsed.query)
            body = _read_sedi_page(qs.get("exchange", [""])[0], qs.get("ticker", [""])[0])
            if body is None:
                self._send(
                    404,
                    "<h2>No saved SEDI page for this company yet</h2>"
                    "<p>Use “⛏ Fetch from SEDI” to snapshot it, then try again.</p>".encode(),
                    "text/html; charset=utf-8",
                )
            else:
                self._send(200, body, "text/html; charset=utf-8")
        elif path == "/api/search":
            q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
            try:
                self._send_json(200, {"query": q, "candidates": search_issuers(q)})
            except Exception as e:
                self._send_json(502, {"error": f"resolver failed: {e}"})
        elif path == "/api/insider-finds":
            # Companies the followed insiders trade that are not on the
            # watchlist, worked out now so a fresh + Add is reflected at once.
            try:
                from . import finds

                self._send_json(
                    200,
                    {
                        "suggestions": _suggestions(),
                        "unmatched": finds.unmatched(finds.load(paths.insider_finds_file())),
                    },
                )
            except Exception as e:
                self._send_json(500, {"suggestions": [], "unmatched": [], "error": str(e)})
        elif path == "/api/insider-search":
            # The result of the last search. Served separately from the job
            # status so a reload can still see it after the job ended.
            self._send_json(200, dict(_insider_result))
        elif path == "/api/refresh/status":
            with _refresh_lock:
                payload = dict(_refresh)
                payload["phases"] = [dict(p) for p in (_refresh.get("phases") or [])]
            self._send_json(200, payload)
        elif path == "/api/interviews":
            self._send_json(200, {"videos": interviews.load_saved()})
        elif path == "/api/notes":
            self._send_json(200, {"notes": notes.load_notes(paths.notes_file())})
        elif path == "/api/stakes":
            from .stakes import load as load_stakes
            from .stakes import public_view

            self._send_json(200, public_view(load_stakes(paths.stakes_file())))
        elif path == "/api/settings":
            self._send_json(200, settings.load_settings(paths.settings_file()))
        elif path == "/api/storage":
            self._send_json(200, storage.status())
        elif path == "/api/ai":
            self._send_json(200, ai.public_status())
        elif path == "/api/autostart":
            self._send_json(200, autostart.status())
        elif path == "/api/notifications":
            self._send_json(200, {"runs": notify.recent_runs(paths.notify_file())})
        elif path == "/api/notify/config":
            self._send_json(200, notify.public_config(paths.notify_file()))
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/watchlist":
            length = int(self.headers.get("Content-Length", 0) or 0)
            try:
                candidate = json.loads(self.rfile.read(length) or b"{}")
                added, msg = add_to_watchlist(CONFIG, candidate)
                self._send_json(200 if added else 409, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/refresh":
            qs = urllib.parse.parse_qs(parsed.query)
            discover = qs.get("discover", ["0"])[0].lower() in ("1", "true", "yes")
            asked = qs.get("source", [""])[0].lower()
            source = asked if asked in ("sedi", "all") else "marketbeat"
            with _refresh_lock:
                if _refresh["running"]:
                    self._send_json(409, {"started": False, **_refresh})
                    return
                _refresh.update(
                    running=True,
                    finished=False,
                    ok=False,
                    warn=False,
                    attention=False,
                    phase="",
                    message="Starting…",
                    date=None,
                    # without this the new run inherits the last one's bar and
                    # opens at 100%
                    done=0,
                    total=0,
                    label="",
                    phases=[],
                )
            threading.Thread(target=_do_refresh, args=(discover, source), daemon=True).start()
            self._send_json(202, {"started": True})
        elif parsed.path == "/api/insider-search":
            try:
                name = str(self._read_json().get("name", "")).strip()
            except Exception as e:
                self._send_json(400, {"started": False, "msg": f"bad request: {e}"})
                return
            if not name:
                self._send_json(400, {"started": False, "msg": "an insider name is required"})
                return
            with _refresh_lock:
                # Shares the refresh slot: both drive the one SEDI browser.
                if _refresh["running"]:
                    self._send_json(409, {"started": False, **_refresh})
                    return
                _refresh.update(
                    running=True,
                    finished=False,
                    ok=False,
                    message=f"Starting SEDI search for “{name}”…",
                    date=None,
                    done=0,
                    total=0,
                    label="",
                    phases=[],
                )
            _insider_result.update(name=name, companies=[], unresolved=[])
            threading.Thread(target=_do_insider_search, args=(name,), daemon=True).start()
            self._send_json(202, {"started": True, "name": name})
        elif parsed.path == "/api/interviews":
            try:
                url = str(self._read_json().get("url", "")).strip()
                interviews.video_id(url)  # reject a non-YouTube link before starting
            except Exception as e:
                self._send_json(400, {"started": False, "msg": f"bad request: {e}"})
                return
            with _refresh_lock:
                # Shares the refresh slot, like the insider search: one long job
                # at a time keeps the single progress bar honest.
                if _refresh["running"]:
                    self._send_json(409, {"started": False, **_refresh})
                    return
                _refresh.update(
                    running=True,
                    finished=False,
                    ok=False,
                    warn=False,
                    attention=False,
                    phase="",
                    message="Starting…",
                    date=None,
                    done=0,
                    total=0,
                    label="",
                    phases=[],
                )
            threading.Thread(target=_do_interview, args=(url,), daemon=True).start()
            self._send_json(202, {"started": True})
        elif parsed.path == "/api/interviews/apply":
            try:
                body = self._read_json()
                ok, msg = _apply_bullets(
                    str(body.get("video_id", "")), str(body.get("company", ""))
                )
                self._send_json(200 if ok else 400, {"saved": ok, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/interviews/add":
            # Add the suggested company, then file its bullets in one go: the
            # two halves are useless apart, and a half-done add is confusing.
            try:
                body = self._read_json()
                added, msg = add_to_watchlist(
                    CONFIG,
                    {
                        "legal_name": str(body.get("name", "")),
                        "exchange": str(body.get("exchange", "")),
                        "ticker": str(body.get("ticker", "")),
                        "country": str(body.get("country", "CA")),
                    },
                )
                if added:
                    _, msg2 = _apply_bullets(
                        str(body.get("video_id", "")), str(body.get("company", ""))
                    )
                    msg = f"{msg}; {msg2}"
                self._send_json(200 if added else 400, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notes":
            try:
                body = self._read_json()
                saved, msg = notes.save_note(
                    paths.notes_file(),
                    body.get("exchange", ""),
                    body.get("ticker", ""),
                    body.get("text", ""),
                )
                self._send_json(200 if saved else 400, {"saved": saved, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/autostart":
            try:
                want = bool(self._read_json().get("enabled"))
                ok, msg = autostart.enable() if want else autostart.disable()
                self._send_json(200 if ok else 400, {"ok": ok, "msg": msg, **autostart.status()})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/settings":
            try:
                saved, msg = settings.save_settings(paths.settings_file(), self._read_json())
                self._send_json(200 if saved else 400, {"saved": saved, "msg": msg})
            except Exception as e:
                self._send_json(400, {"saved": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/storage":
            self._post_storage()
        elif parsed.path == "/api/ai":
            try:
                ok, msg, status = ai.update(self._read_json())
                self._send_json(200 if ok else 400, {"ok": ok, "msg": msg, **status})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notify/settings":
            try:
                notify.save_settings(paths.notify_file(), self._read_json())
                self._send_json(200, {"ok": True, "msg": "Settings saved."})
            except Exception as e:
                self._send_json(400, {"ok": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/notify/test":
            try:
                ok, msg = notify.send_test(paths.notify_file())
                self._send_json(200 if ok else 502, {"ok": ok, "msg": msg})
            except Exception as e:
                self._send_json(502, {"ok": False, "msg": f"{type(e).__name__}: {e}"})
        elif parsed.path == "/api/alarms":
            try:
                added, msg = notify.add_alarm(paths.notify_file(), self._read_json(), DATA_DIR)
                self._send_json(200 if added else 409, {"added": added, "msg": msg})
            except Exception as e:
                self._send_json(400, {"added": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/stakes":
            self._post_stakes()
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def _post_stakes(self) -> None:
        from .edgar import EdgarClient, EdgarNotConfigured
        from .edgar import contact as sec_contact
        from .issuers import load_watchlist
        from .stakes import add_holder, public_view, refresh, remove_holder
        from .stakes import load as load_stakes

        body = self._read_json()
        try:
            companies = load_watchlist(CONFIG).get("companies") or []
            if body.get("remove"):
                ok, msg = remove_holder(str(body.get("remove") or ""), paths.stakes_file())
                code = 200 if ok else 404
            elif body.get("refresh"):
                updated, failed = refresh(
                    paths.stakes_file(),
                    EdgarClient(sec_contact(), paths.cache_dir() / "edgar"),
                    companies,
                    paths.notify_file(),
                )
                ok = failed == 0
                view = public_view(load_stakes(paths.stakes_file()))
                msg = f"Updated {updated}."
                if failed:
                    msg += f" {failed} could not be read."
                filers = view.get("filers") or []
                period = view.get("filer_period") or ""
                if filers:
                    msg += f" {len(filers)} filers for the quarter ended {period}."
                code = 200 if ok else 502
            else:
                ok, msg = add_holder(
                    str(body.get("name") or ""),
                    paths.stakes_file(),
                    EdgarClient(sec_contact(), paths.cache_dir() / "edgar"),
                    companies,
                )
                code = 200 if ok else 400
            view = public_view(load_stakes(paths.stakes_file()))
            self._send_json(code, {"ok": ok, "msg": msg, **view})
        except EdgarNotConfigured:
            self._send_json(400, {"ok": False, "msg": "Set INSIGHT_SEC_CONTACT in .env first."})
        except Exception as exc:
            self._send_json(400, {"ok": False, "msg": f"{type(exc).__name__}: {exc}"})

    def _post_storage(self) -> None:
        with _refresh_lock:
            if _refresh["running"]:
                self._send_json(
                    409,
                    {"ok": False, "msg": "Wait until the current fetch finishes."},
                )
                return
            _refresh["running"] = True
            _refresh["message"] = "Moving records…"
        try:
            dest = _storage_destination(self._read_json())
            result = storage.relocate(dest)
            _rebind_paths()
            self._send_json(200, result)
        except storage.StorageBusy as exc:
            self._send_json(409, {"ok": False, "msg": str(exc)})
        except storage.StorageError as exc:
            self._send_json(400, {"ok": False, "msg": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "msg": f"Move stopped: {type(exc).__name__}: {exc}"})
        finally:
            with _refresh_lock:
                _refresh["running"] = False
                _refresh["message"] = ""

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def do_DELETE(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/interviews":
            vid = urllib.parse.parse_qs(parsed.query).get("video", [""])[0]
            removed = interviews.forget(vid)
            self._send_json(200 if removed else 404, {"removed": removed})
        elif parsed.path == "/api/watchlist":
            qs = urllib.parse.parse_qs(parsed.query)
            exchange = qs.get("exchange", [""])[0]
            ticker = qs.get("ticker", [""])[0]
            try:
                removed, msg = remove_from_watchlist(CONFIG, exchange, ticker)
                self._send_json(200 if removed else 404, {"removed": removed, "msg": msg})
            except Exception as e:
                self._send_json(400, {"removed": False, "msg": f"bad request: {e}"})
        elif parsed.path == "/api/alarms":
            alarm_id = urllib.parse.parse_qs(parsed.query).get("id", [""])[0]
            try:
                removed, msg = notify.remove_alarm(paths.notify_file(), alarm_id)
                self._send_json(200 if removed else 404, {"removed": removed, "msg": msg})
            except Exception as e:
                self._send_json(400, {"removed": False, "msg": f"bad request: {e}"})
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")


# ---- desktop "app window" support -------------------------------------------
# A dedicated Chrome profile (its lifetime controls the server) so the window
# runs as its own browser process and never disturbs the user's main browser.


def _playwright_cache() -> Path:
    """Where Playwright downloads its browsers, per OS."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        return Path(base) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _find_chrome() -> str | None:
    """Locate a Chromium-family binary for chromeless --app windows, on any OS.

    Prefers a system Chrome/Chromium/Edge; falls back to the Chromium that
    Playwright downloaded for the scraper so no extra install is needed.
    """
    # 1) anything on PATH (covers Linux, and Windows/macOS when installers add it)
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "brave-browser",
        "microsoft-edge",
        "chrome",
        "msedge",
    ):
        found = shutil.which(name)
        if found:
            return found

    # 2) well-known install locations per OS
    candidates: list[Path] = []
    if sys.platform == "win32":
        prog = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")),
        ]
        for p in prog:
            candidates += [
                Path(p) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(p) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(p) / "Chromium" / "Application" / "chrome.exe",
            ]
    elif sys.platform == "darwin":
        candidates += [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
        ]
    for c in candidates:
        if c.exists():
            return str(c)

    # 3) fall back to Playwright's bundled Chromium (per-OS binary layout)
    cache = _playwright_cache()
    if cache.is_dir():
        for pattern in (
            "chromium-*/chrome-linux*/chrome",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
            "chromium-*/chrome-win*/chrome.exe",
        ):
            hits = sorted(cache.glob(pattern))
            if hits:
                return str(hits[-1])
    return None


def _bind_server(host: str, port: int) -> ThreadingHTTPServer:
    """Bind the HTTP server, falling back to an OS-chosen free port if busy."""
    try:
        return ThreadingHTTPServer((host, port), Handler)
    except OSError:
        return ThreadingHTTPServer((host, 0), Handler)


def _wait_until_up(url: str, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except Exception:
            time.sleep(0.1)
    return False


def _open_app_window(chrome: str, url: str):
    """Open `url` as a chromeless desktop window and return the process."""
    profile = paths.chrome_profile_dir()
    cmd = [
        chrome,
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--class=InSight",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,TranslateUI",
        # This window only ever shows a local page, so it has no use for a large
        # HTTP cache or for Chromium's background component downloads (ML model
        # stores, TTS engine, Safe Browsing lists) — those alone had reached
        # ~110 MB in this profile.
        *profiles.cache_args(component_updates=False),
        "--window-size=1300,880",
    ]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _prune_window_profile() -> None:
    """Drop the app window's browser caches. Best-effort — never fails an exit."""
    try:
        removed, freed = profiles.prune_profile(paths.chrome_profile_dir())
        if freed > 1_000_000:
            print(f"Reclaimed {freed / 1e6:.0f} MB of browser cache ({len(removed)} entries).")
    except Exception as e:
        print(f"Browser-cache cleanup skipped: {type(e).__name__}: {e}", file=sys.stderr)


def _storage_destination(body: dict) -> Path | None:
    if not isinstance(body, dict) or "path" not in body:
        raise storage.StorageError("Missing path.")
    raw = body["path"]
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise storage.StorageError("Enter a folder path, or choose this computer.")
    return Path(raw.strip())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="InSight insider-transaction app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--window",
        action="store_true",
        help="open as a standalone desktop window (chromeless); closing the window quits the app",
    )
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    # Finish a move a crash interrupted before this process reads or writes
    # records. A failure here does not stop the app: the pointer still names
    # the last folder that was fully checked.
    try:
        storage.resume()
    except storage.StorageBusy as exc:
        print(exc, file=sys.stderr)
        return 1
    except storage.StorageError as exc:
        print(f"Storage move is unfinished: {exc}", file=sys.stderr)
    _rebind_paths()

    httpd = _bind_server(args.host, args.port)
    actual_port = httpd.server_address[1]
    url = f"http://{args.host}:{actual_port}/"

    # Desktop "app window" mode: run as a real application whose window owns the
    # server lifecycle — when the window closes, the server stops and we exit.
    if args.window:
        chrome = _find_chrome()
        if not chrome:
            print(
                "No Chrome/Chromium found for --window mode; falling back to the default browser.",
                file=sys.stderr,
            )
            args.window = False
        else:
            print(f"InSight app serving at {url}")
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            if not _wait_until_up(url):
                print("Server did not come up in time.", file=sys.stderr)
                httpd.shutdown()
                return 1
            proc = _open_app_window(chrome, url)
            try:
                proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
            print("Window closed — shutting down.")
            # The browser has exited, so its caches are safe to drop. Doing it
            # here keeps the profile self-managing: nobody has to discover a
            # cleanup command for disk they never knew was being used.
            _prune_window_profile()
            httpd.shutdown()
            return 0

    print(f"InSight app serving at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
