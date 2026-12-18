# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What ↻ Fetch all and ⛏ Find companies do, in a background thread.

Both drive the one SEDI browser, so both take the job slot in `jobs`.
"""

from __future__ import annotations

import contextlib
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import errors, jobs, paths
from .issuers import load_watchlist

# The insider search is a *browser* job, so it shares the refresh job slot rather
# than getting its own: SEDI is driven through one visible window with one
# profile, and two of those at once would fight over the same session. Sharing
# the slot also means the UI's existing "a job is running" handling — disabled
# buttons, progress bar, polling — covers it for free.
insider_result: dict[str, Any] = {"name": "", "companies": [], "unresolved": []}


def do_insider_search(name: str) -> None:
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

        with jobs.lock:
            jobs.job["message"] = (
                f"Opening SEDI for “{name}” — the browser pops up if a CAPTCHA appears…"
            )
        saved = finds.load(paths.insider_finds_file())
        edgar = edgar_session()
        with SediScraper(
            headless=False,
            profile_dir=paths.sedi_profile_dir(),
            capture_dir=paths.sedi_debug_dir(),
            history_path=paths.sedi_history_file(),
            on_notice=jobs.sedi_notice,
        ) as sedi:
            if edgar is not None:
                edgar.__enter__()
            kept, kept_us = search_insider(sedi, edgar, name, saved)
        for records, tag in ((kept, "sedi_people"), (kept_us, "edgar_people")):
            if records:
                by_company: dict[str, list[Any]] = {}
                for r in records:
                    by_company.setdefault(f"{r.exchange}:{r.ticker}", []).append(r)
                write_outputs(by_company, paths.data_dir(), date.today().isoformat(), source=tag)

        result = finds.load(paths.insider_finds_file()).get(name) or finds.summarize([])
        cfg = load_watchlist(paths.config_file())
        companies = [
            {**c, "on_watchlist": bool(c.get("resolved"))
             and in_watchlist(cfg, c.get("exchange", ""), c.get("ticker", ""))}
            for c in result.get("companies") or []
        ]  # fmt: skip
        insider_result.update(
            name=name, companies=companies, unresolved=result.get("unresolved") or []
        )
        filings = sum(int(c["txn_count"]) for c in companies)
        found = sum(1 for c in companies if not c["on_watchlist"] and c["resolved"])
        with jobs.lock:
            jobs.job.update(
                running=False,
                finished=True,
                ok=True,
                message=(
                    f"{name}: {filings} filings across {len(companies)} company(ies)"
                    + (f" — {found} not on your watchlist." if found else ".")
                    if companies
                    else f"No SEDI filings found for “{name}”."
                ),
                done=jobs.job["total"],
                label="",
            )
    except Exception as e:
        with jobs.lock:
            jobs.job.update(
                running=False,
                finished=True,
                ok=False,
                message=f"Insider search failed: {errors.report(e)}",
            )
    finally:
        # The browser has closed, so its caches are safe to drop; the cookie that
        # carries the solved CAPTCHA is never touched.
        with contextlib.suppress(Exception):
            from .profiles import prune_profile

            prune_profile(paths.sedi_profile_dir())


def fire_alarms() -> None:
    """Fire alarms for newly-seen transactions (never let this break a fetch)."""
    try:
        from .notify import evaluate_and_notify

        for problem in evaluate_and_notify(paths.notify_file(), paths.data_dir()).get("errors", []):
            print(f"Notification error: {problem}")
    except Exception:
        traceback.print_exc()


def refresh_summary(
    results: dict[str, Any], targets: list[Any], outcome: dict[str, Any] | None
) -> tuple[bool, str]:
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


def finish_refresh(
    results: dict[str, Any],
    targets: list[Any],
    run_date: str,
    outcome: dict[str, Any] | None = None,
) -> None:
    """Shared refresh tail: fire alarms, then mark the job done with a summary."""
    fire_alarms()
    ok, message = refresh_summary(results, targets, outcome)
    with jobs.lock:
        jobs.job.update(
            running=False,
            finished=True,
            ok=ok,
            warn=not ok,
            phase="",
            date=run_date,
            message=message,
            # Full, not cleared: the bar reads 100% for the moment before it is
            # hidden, rather than snapping back to empty on the last poll.
            done=jobs.job["total"],
            label="",
        )


# A combined fetch reuses anything fetched successfully this recently, so a
# second press (or one after a partial failure) only does the work that is
# actually missing. A failed fetch is never cached, so it is always retried.
FRESH_HOURS = 1.0


def watchlist_targets() -> list[dict[str, Any]]:
    return [
        c
        for c in load_watchlist(paths.config_file())["companies"]
        if not str(c.get("name", "")).startswith("_")
    ]


def sedi_phase(
    targets: list[dict[str, Any]],
    outcome: dict[str, Any],
    *,
    force: bool,
    max_age_hours: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch the Canadian companies from SEDI (a minimized, visible browser that
    pops up for a CAPTCHA). Returns (results, targets)."""
    from .batch import scrape_many
    from .scrape import write_outputs
    from .sedi import SEDI_PAUSE_S, SediScraper, is_canadian

    canadian = [t for t in targets if is_canadian(t)]  # SEDI is Canada-only
    results = scrape_many(
        canadian,
        cache_dir=paths.cache_dir(),
        max_age_hours=max_age_hours,
        force=force,
        on_progress=jobs.progress,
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
            on_notice=jobs.sedi_notice,
        ),
        source="sedi",
        pause_s=SEDI_PAUSE_S,
        outcome=outcome,
    )
    write_outputs(results, paths.data_dir(), date.today().isoformat(), source="sedi")
    return results, canadian


def edgar_session() -> Any:
    """An EDGAR session, or None when no SEC contact email is configured (the
    SEC refuses anonymous clients, so there is nothing to try)."""
    from .edgar import EdgarScraper, contact

    if not contact():
        return None
    return EdgarScraper(paths.cache_dir() / "edgar")


def edgar_since_for(prior: dict[str, Any] | None) -> str | None:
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


def fetch_edgar_insider(edgar: Any, name: str, since: str | None) -> list[Any]:
    if since:
        try:
            return list(edgar.fetch_insider(name, since=since))
        except TypeError:
            pass
    return list(edgar.fetch_insider(name))


def search_insider(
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
    from .batch import BotBlocked, BrowserGone
    from .issuers import load_watchlist
    from .sedi import align_to_watchlist, resolve_tickers

    if watchlist is None:
        watchlist = load_watchlist(paths.config_file()).get("companies") or []
    prior = saved.get(name) if name in saved and saved.get(name) else None
    known = [c.get("issuer_name", "") for c in (prior or {}).get("companies") or []]
    edgar_since = edgar_since_for(prior)

    edgar_pool: ThreadPoolExecutor | None = None
    edgar_future = None
    if edgar is not None:
        edgar_pool = ThreadPoolExecutor(max_workers=1)
        edgar_future = edgar_pool.submit(fetch_edgar_insider, edgar, name, edgar_since)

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
                for r in load_all_records(paths.data_dir())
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


def people_phase(outcome: dict[str, Any], *, max_age_hours: float) -> list[str]:
    """Search SEDI and EDGAR for every followed insider (everyone with a 🔔
    alarm) and store their trades in *every* company, watchlist or not.

    That is what makes the Insiders tab show a person's whole activity, and what
    feeds the suggestions of companies to add. Returns the followed names.
    """
    from . import finds, notify
    from .aggregate import _person_key, load_all_records
    from .batch import BotBlocked, BrowserGone
    from .issuers import load_watchlist
    from .scrape import write_outputs
    from .sedi import SediScraper

    names = notify.followed_insiders(paths.notify_file())
    saved = finds.load(paths.insider_finds_file())
    due = [n for n in names if finds.age_hours(saved.get(n, {})) >= max_age_hours]
    outcome.update(fetched=0, failed=0, cached=len(names) - len(due), untouched=0, stopped="")
    if not due:
        return names

    watchlist = load_watchlist(paths.config_file()).get("companies") or []
    known_tickers = finds.known_tickers(saved)
    unresolved_session: set[str] = set()
    by_person: dict[str, list[dict[str, Any]]] | None = None
    if any(n in saved and saved.get(n) for n in due):
        by_person = {}
        for r in load_all_records(paths.data_dir()):
            pkey = _person_key(str(r.get("insider_name") or ""))
            if pkey:
                by_person.setdefault(pkey, []).append(r)

    canada: dict[str, list[Any]] = {}
    us: dict[str, list[Any]] = {}
    edgar = edgar_session()
    with SediScraper(
        headless=False,
        profile_dir=paths.sedi_profile_dir(),
        capture_dir=paths.sedi_debug_dir(),
        history_path=paths.sedi_history_file(),
        on_notice=jobs.sedi_notice,
    ) as sedi:
        if edgar is not None:
            edgar.__enter__()
        for i, name in enumerate(due):
            jobs.progress(i, len(due), name)
            existing = by_person.get(_person_key(name), []) if by_person is not None else None
            try:
                found, found_us = search_insider(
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
    jobs.progress(len(due), len(due), "")
    today = date.today().isoformat()
    if canada:
        write_outputs(canada, paths.data_dir(), today, source="sedi_people")
    if us:
        write_outputs(us, paths.data_dir(), today, source="edgar_people")
    return names


def edgar_phase(
    targets: list[dict[str, Any]],
    outcome: dict[str, Any],
    *,
    force: bool,
    max_age_hours: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch the US companies from SEC EDGAR. Returns (results, targets).

    A company's first EDGAR fetch brings in two years of filings, most of which
    the app never had, so those are folded into
    the alarms' baselines rather than announced as new.
    """
    from . import notify
    from .aggregate import load_all_records
    from .batch import scrape_many
    from .edgar import EdgarClient, EdgarScraper, contact, never_fetched, sec_registrants
    from .scrape import write_outputs

    cache = paths.cache_dir() / "edgar"
    on_sedi = {
        f"{r.get('exchange')}:{r.get('ticker')}"
        for r in load_all_records(paths.data_dir())
        if r.get("source") == "sedi"
    }
    us = sec_registrants(targets, EdgarClient(contact(), cache).listings(), on_sedi)
    first = never_fetched(cache, us)
    results = scrape_many(
        us,
        cache_dir=paths.cache_dir(),
        max_age_hours=max_age_hours,
        force=force,
        on_progress=jobs.progress,
        scraper_factory=lambda: EdgarScraper(cache),
        source="edgar",
        outcome=outcome,
    )
    new = [r.to_dict() for key in first for r in results.get(key) or []]
    if new:
        notify.absorb_into_baselines(paths.notify_file(), new)
    write_outputs(results, paths.data_dir(), date.today().isoformat(), source="edgar")
    return results, us


def do_refresh(source: str = "all") -> None:
    """Re-scrape and write a new dated snapshot.

    Runs in a background thread so the HTTP request returns immediately; the
    UI polls /api/refresh/status. Imports are local so a missing scraper dep
    (e.g. Playwright not installed) surfaces as a job error, not an app crash.

    `source="all"` is what the UI's one Fetch button runs: SEDI for the
    Canadian companies, then EDGAR (which skips any company SEDI already
    covers, so it waits for SEDI's snapshot), then the followed insiders.
    Anything fetched successfully within `FRESH_HOURS` is reused rather than
    fetched again. Each phase writes its own snapshot, so a failure keeps what
    the earlier phases saved.

    `source="sedi"` runs SEDI alone, always fresh.
    """
    try:
        targets = watchlist_targets()
        run_date = date.today().isoformat()

        if source == "all":
            from .edgar import contact

            sedi_out: dict[str, Any] = {}
            edgar_out: dict[str, Any] = {}
            people_out: dict[str, Any] = {}
            sedi_targets: list[dict[str, Any]] = []
            edgar_targets: list[dict[str, Any]] = []
            people: list[str] = []
            sec_ready = bool(contact())
            jobs.begin_fetch_phases()
            jobs.set_phase(
                "SEDI: ",
                "Opening SEDI… a browser runs minimized; it pops up if a CAPTCHA needs solving.",
            )
            try:
                _results, sedi_targets = sedi_phase(
                    targets, sedi_out, force=False, max_age_hours=FRESH_HOURS
                )
            except Exception as e:
                sedi_out["error"] = errors.report(e)
            jobs.finish_phase("SEDI", sedi_out, len(sedi_targets))
            # EDGAR reads which companies SEDI covers, so it waits until that
            # snapshot is written.
            jobs.set_phase("SEC EDGAR: ", "Fetching US companies from SEC EDGAR…")
            if not sec_ready:
                edgar_out["error"] = "skipped: add a contact email in Settings, Data sources"
            else:
                try:
                    _results, edgar_targets = edgar_phase(
                        targets, edgar_out, force=False, max_age_hours=FRESH_HOURS
                    )
                except Exception as e:
                    edgar_out["error"] = errors.report(e)
            jobs.finish_phase("SEC EDGAR", edgar_out, len(edgar_targets))
            jobs.set_phase(
                "Followed insiders: ", "Searching SEDI and EDGAR for the insiders you follow…"
            )
            try:
                people = people_phase(people_out, max_age_hours=FRESH_HOURS)
            except Exception as e:
                people_out["error"] = errors.report(e)
            jobs.finish_phase("Followed insiders", people_out, len(people))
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
                        load_watchlist(paths.config_file()).get("companies") or [],
                        paths.notify_file(),
                    )
            except Exception:
                traceback.print_exc()
            ok, warn, message = fetch_all_summary(
                [
                    ("SEDI", sedi_out, len(sedi_targets)),
                    ("SEC EDGAR", edgar_out, len(edgar_targets)),
                    ("Followed insiders", people_out, len(people)),
                ]
            )
            message += suggestion_note()
            fire_alarms()
            with jobs.lock:
                jobs.job.update(
                    running=False,
                    finished=True,
                    ok=ok,
                    warn=warn,
                    date=run_date,
                    message=message,
                    phase="",
                    done=jobs.job["total"],
                    label="",
                )
            return

        outcome: dict[str, Any] = {}
        jobs.set_phase(
            "",
            "Opening a browser for SEDI — solve the CAPTCHA in that window if it appears…",
        )
        results, canadian = sedi_phase(targets, outcome, force=True, max_age_hours=0)
        finish_refresh(results, canadian, run_date, outcome)
    except Exception as e:
        with jobs.lock:
            jobs.job.update(
                running=False,
                finished=True,
                ok=False,
                phase="",
                message=f"Refresh failed: {errors.report(e)}",
            )


def suggestions() -> list[dict[str, Any]]:
    from . import finds
    from .issuers import in_watchlist, load_watchlist

    cfg = load_watchlist(paths.config_file())
    return finds.suggestions(
        finds.load(paths.insider_finds_file()), lambda e, t: in_watchlist(cfg, e, t)
    )


def suggestion_note() -> str:
    """' 12 companies your followed insiders trade are not on your list.'"""
    try:
        n = len(suggestions())
    except Exception:
        return ""
    if not n:
        return ""
    noun = "company" if n == 1 else "companies"
    return f" {n} {noun} your followed insiders trade are not on your list (Insiders tab)."


def fetch_all_summary(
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


def start(source: str) -> bool:
    """Run a fetch in the background. False when the browser is taken."""
    if not jobs.take("Starting…"):
        return False
    threading.Thread(target=do_refresh, args=(source,), daemon=True).start()
    return True


def start_insider_search(name: str) -> bool:
    """Look one person up on SEDI in the background. False when the browser is taken."""
    if not jobs.take(f"Starting SEDI search for “{name}”…"):
        return False
    insider_result.update(name=name, companies=[], unresolved=[])
    threading.Thread(target=do_insider_search, args=(name,), daemon=True).start()
    return True
