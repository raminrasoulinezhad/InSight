# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""SEDI (sedi.ca) insider-transactions scraper — Canada's authoritative source.

SEDI carries *every* Canadian insider filing, including TSX-V and CSE
micro-caps, so it is the source for every Canadian company.

The catch: SEDI's query controller (SVTItdController) sits behind a ShieldSquare
/ PerfDrive bot wall that serves an hCaptcha to automated / datacenter-IP
traffic. So this scraper runs **headful** with a **persistent browser profile**
(see paths.sedi_profile_dir): you solve the challenge once in the visible window,
the session cookie persists, and subsequent runs reuse it. If the wall is up and
nobody can solve it (headless), the fetch raises BotBlocked and the batch falls
back to cache.

Two ways in, sharing one form and one parser:
  * `fetch(exchange, ticker)` — search by issuer name (SELECT_TYPE=8). One
    company's report, grouped by insider. This is what a normal scrape uses.
  * `fetch_insider(name)` — search by insider (person or company) name
    (SELECT_TYPE=5). One person's filings across EVERY issuer, which is the only
    way to discover a company you are not already tracking: the rest of the app
    is company-first, so a person trading off-watchlist is otherwise invisible.
    Records come back without tickers (SEDI reports legal names), so run
    `resolve_tickers` over them.

Design split:
  * Pure, unit-tested parsing — `_parse_report_rows`, `_report_row_to_record`,
    `_transaction_type`, `_parse_sedi_date` — turns the ITD results grid into
    `InsiderTransaction`s. Rows are anchored by their transaction id and grouped
    by "Label: value" header rows, so one parser reads both report shapes.
  * Browser glue — `SediScraper` — drives the public ITD wizard. Its selectors
    are best-effort (SEDI is a legacy Struts app); run once with `capture_dir`
    set to dump the live HTML if a selector needs adjusting.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

from . import paths, profiles
from .batch import BotBlocked, BrowserGone
from .models import InsiderTransaction, parse_int, parse_money, price_is_share_count
from .paths import sedi_page_filename

# ---- pure parsing (unit-tested; no network) -----------------------------------

# SEDI "nature of transaction" is a numeric code + descriptive text, e.g.
# "10 - Acquisition or disposition in the public market" or "50 - Grant of
# options". We trust SEDI's own text (never a hand-kept code map, which is
# error-prone), collapsing only the "Acquisition or disposition …" natures to
# Buy/Sell by direction so the UI's net-buyer/seller filter works.
_MARKET_CODES = {"10", "11"}  # public-market / private acquisition-or-disposition
# "Acquisition or disposition" natures that are not a decision to buy or sell:
# a takeover tender, a payroll or dividend-reinvestment plan, a gift, writing a
# derivative. As "Buy" they sent alerts like 329 Cenovus shares at 0.22.
_NOT_TRADE_CODES = {"22", "30", "47", "70"}

_DATE_FMTS = ("%Y-%m-%d", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%B %d, %Y")


def _parse_sedi_date(text: str) -> str | None:
    """SEDI dates vary by view; normalize to ISO yyyy-mm-dd or None."""
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"\d{4}-\d{2}-\d{2}", s)
    if m:
        return m.group(0)
    for fmt in _DATE_FMTS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _nature_code(nature: str) -> str:
    """'10 - Acquisition ...' -> '10'."""
    m = re.match(r"\s*(\d{1,3})", nature or "")
    return m.group(1) if m else ""


_SUFFIX_RE = re.compile(
    r"[\s,]*\b(inc|incorporated|ltd|limited|corp|corporation|co|company|plc|sa|nv|lp)\b\.?$",
    re.I,
)


def _search_query(name: str) -> str:
    """Trim trailing corporate suffixes ('Ltd.', 'Corporation', …) so a SEDI
    'starts with' issuer search matches the stored legal name. Idempotently
    strips stacked suffixes, e.g. 'Foo Holdings Co Ltd.' -> 'Foo Holdings'."""
    q = (name or "").strip()
    prev = None
    while prev != q:
        prev = q
        q = _SUFFIX_RE.sub("", q).strip()
    return q or (name or "").strip()


# ---- turning a display name into a SEDI insider search ------------------------

# Words that mark an insider as an organisation rather than a person. SEDI
# searches the two separately ("Insider company name" vs "Insider family name"),
# and a person search for "Sprott Mining Inc." finds nothing.
_ORG_WORDS = frozenset(
    {
        "inc", "incorporated", "ltd", "limited", "corp", "corporation", "co", "company",
        "llc", "lp", "l.p", "ulc", "plc", "s.a.r.l", "sarl", "s.a", "sa", "gmbh", "ag",
        "nv", "trust", "fund", "holdings", "holding", "partnership", "partners",
        "capital", "ventures", "group", "investments", "investment", "management",
        "foundation",
    }
)  # fmt: skip
_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})

# Given-name forms that refer to the same person. SEDI files the legal name;
# the app often knows the everyday one (MarketBeat's "Mike" for SEDI's "Michael").
_NICKNAMES = {
    "mike": "michael", "bob": "robert", "rob": "robert", "bill": "william",
    "will": "william", "jim": "james", "dave": "david", "tom": "thomas",
    "dan": "daniel", "joe": "joseph", "tony": "anthony", "steve": "stephen",
    "chris": "christopher", "rick": "richard", "dick": "richard", "ted": "edward",
    "ed": "edward", "ken": "kenneth", "greg": "gregory", "jeff": "jeffrey",
    "matt": "matthew", "pat": "patrick", "sam": "samuel", "andy": "andrew",
    "ben": "benjamin", "nick": "nicholas", "pete": "peter", "ron": "ronald",
    "don": "donald", "doug": "douglas", "fred": "frederick", "larry": "lawrence",
}  # fmt: skip


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())


def is_organisation(name: str) -> bool:
    """True if an insider's name is a company, trust or fund, not a person."""
    tokens = [t.strip(".") for t in re.split(r"[\s,]+", (name or "").lower()) if t]
    return any(t in _ORG_WORDS or f"{t}." in _ORG_WORDS for t in tokens)


def person_parts(name: str) -> tuple[str, str]:
    """(family, given) from "Eric Sprott", "Sprott, Eric" or a bare "Sprott".

    The app shows names given-name first; SEDI files them family-name first and
    searches on the family name alone, so the full name finds nobody.
    """
    name = (name or "").strip()
    if "," in name:
        family, rest = name.split(",", 1)
        given = rest.split()[0] if rest.split() else ""
        return family.strip(), given.strip(".")
    words = [w for w in name.split() if _letters(w) not in _NAME_SUFFIXES]
    if not words:
        return "", ""
    return words[-1].strip("."), (words[0].strip(".") if len(words) > 1 else "")


def insider_query(name: str) -> tuple[str, str]:
    """(SELECT_TYPE, search text) for an insider's display name."""
    if is_organisation(name):
        return _SELECT_TYPE_INSIDER_COMPANY, _search_query(name)
    return _SELECT_TYPE_INSIDER, person_parts(name)[0]


def _same_given_name(a: str, b: str) -> bool:
    x, y = _letters(a), _letters(b)
    if not x or not y:
        return False
    return x == y or _NICKNAMES.get(x, x) == _NICKNAMES.get(y, y)


def pick_insider_row(rows: list[str], name: str, known_issuers: Iterable[str] = ()) -> int | None:
    """Which of SEDI's 'Select insider' rows is the person (or company) we mean.

    A row reads "View ID Family, Given Middle City Issuer...". A "starts with"
    search for Rose lists 29 people, Rosen and Rosenthal among them, so nothing
    here ever falls back to "the first row": a wrong pick files a stranger's
    trades under someone the user follows. No confident match returns None.

    Several exact matches (two people with one name) are told apart by the
    companies the user has already seen this insider trade, which a row names.
    """
    org = is_organisation(name)
    family, given = ("", "") if org else person_parts(name)
    target = _letters(_search_query(name)) if org else ""
    matches: list[int] = []
    for i, raw in enumerate(rows):
        words = " ".join((raw or "").split()).split(" ")
        if words and words[0].lower() == "view":
            words = words[2:]  # the "View" link and SEDI's insider ID
        body = " ".join(words)
        if org:
            ok = bool(target) and _letters(body).startswith(target)
        else:
            row_family, _, rest = body.partition(",")
            row_given = rest.split()[0] if rest.split() else ""
            ok = _letters(row_family) == _letters(family) and (
                not given or _same_given_name(given, row_given)
            )
        if ok:
            matches.append(i)
    if len(matches) > 1:
        known = [_letters(_search_query(k)) for k in known_issuers if k]
        for i in matches:
            row = _letters(rows[i])
            if any(k and k in row for k in known):
                return i
    return matches[0] if matches else None


def issuer_queries(name: str) -> list[str]:
    """Search texts to try, in order, for one company.

    SEDI's "starts with" compares the text literally, and the watchlist and
    SEDI often word a name differently: the watchlist's "Metalla Royalty &
    Streaming" is SEDI's "Metalla Royalty and Streaming Ltd.", so the first try
    found nothing. Each later text is only tried when the one before found no
    issuer: "&" and "and" swapped, then the first two words.
    """
    # "(formerly Fireweed Zinc Ltd.)", "(British Columbia)", ", formerly X":
    # history and qualifiers SEDI's name does not start with.
    plain = re.sub(r"\s*\([^)]*\)", "", name or "")
    plain = re.split(r"[\s,-]+formerly\b", plain, maxsplit=1, flags=re.I)[0]
    base = _search_query(plain) or _search_query(name)
    tries = [base]
    if " & " in base:
        tries.append(base.replace(" & ", " and "))
    if re.search(r"\band\b", base, re.I):
        tries.append(re.sub(r"\band\b", "&", base, flags=re.I))
    words = base.split()
    if len(words) > 2:
        tries.append(" ".join(words[:2]))
    # Last, the first word alone, split at a hyphen too: the watchlist's
    # "Alimentation-Couche Tard" is SEDI's "Alimentation Couche-Tard". Short
    # first words ("Gold", "Rio") would list half the register, so not those.
    first = re.split(r"[\s-]+", base)[0]
    if len(first) >= 6:
        tries.append(first)
    return list(dict.fromkeys(t for t in tries if t))


def pick_issuer_row(rows: list[str], name: str, strict: bool) -> int | None:
    """Which of SEDI's 'Select issuer' rows is the company.

    A row reads "View ID Legal Name". The row whose name is the company's
    (`same_listing_name`) wins. With the full name as the search, SEDI's list
    can only hold companies starting with it, so the first row is a safe
    fallback; after a shortened search ("Metalla Royalty") it is not, and
    `strict` returns None instead of a stranger.
    """
    for i, raw in enumerate(rows):
        words = " ".join((raw or "").split()).split(" ")
        body = " ".join(words[2:] if words and words[0].lower() == "view" else words)
        if same_listing_name(name, body):
            return i
    return None if strict or not rows else 0


def _nature_text(nature: str) -> str:
    """'50 - Grant of options' -> 'Grant of options'."""
    return re.sub(r"^\s*\d+\s*-\s*", "", nature or "").strip()


def _transaction_type(nature: str, acquired: int | None, disposed: int | None) -> str:
    """Buy/Sell for market acquisitions-or-dispositions (by direction); otherwise
    SEDI's own nature wording (Grant of options, Exercise of rights, …)."""
    text = _nature_text(nature)
    code = _nature_code(nature)
    is_market = code not in _NOT_TRADE_CODES and (
        text.lower().startswith("acquisition or disposition") or code in _MARKET_CODES
    )
    if is_market:
        if acquired:
            return "Buy"
        if disposed:
            return "Sell"
    return text or "Other"


# SEDI's ITD report (an Actuate document) is not one clean grid: it's a long,
# in-DOM-order stream of rows where an insider's identity is a *group header*
# ("Insider name: Billan, Jason") that applies to the transaction rows beneath
# it, until the next header. Each transaction row has a fixed shape anchored by
# a numeric Transaction ID, with the columns following it:
#   [ID] [txn date] [filing date] [ownership] [nature] [signed amount] [price]
#   [currency, often blank] [closing balance] …
# The amount is a single signed field (+acquired / -disposed).

_TXN_ID_RE = re.compile(r"^\d{6,}$")  # SEDI transaction IDs are 7-ish digit numbers
_LABEL_INSIDER = "insider name"
_LABEL_RELATION = "insider's relationship to issuer"
# An issuer search groups by insider; an insider search groups by issuer. Both
# grids use the same "Label: value" header rows, so tracking all three labels
# lets one parser read either report.
_LABEL_ISSUER = "issuer name"
_LABEL_SECURITY = "security designation"
# Debt is reported in dollars of face value at a price per 100 (Cardinal's
# "Debentures 8.25%": +$55,000 at 102), so its rows are not shares at all.
_DEBT_RE = re.compile(r"debenture|\bnotes?\b|\bbonds?\b", re.IGNORECASE)


_CA_EXCHANGES = {"TSE", "TSX", "TSXV", "CSE", "NEO", "CNSX"}


# Exchanges that say a listing is not Canadian. Checked before the entry's
# country field, which proved unreliable: nine US and Australian companies on
# one watchlist carried country "CA", so every run searched SEDI for them.
_NON_CA_EXCHANGES = frozenset(
    {"NYSE", "NASDAQ", "NYSEAMERICAN", "AMEX", "NYSEARCA", "ARCA", "BATS", "CBOE", "OTC",
     "ASX", "LSE", "AIM", "XETRA", "FWB", "GETTEX", "BMV", "TASE", "BX"}
)  # fmt: skip


def is_canadian(target: dict) -> bool:
    """SEDI only lists Canadian issuers. The exchange decides when it is a known
    one; the entry's country only settles an unknown exchange. A wrongly
    "Canadian" US listing costs a SEDI search per run, and a loose pick could
    file an unrelated Canadian issuer that starts with the same words."""
    exchange = (target.get("exchange") or "").upper()
    if exchange in _CA_EXCHANGES:
        return True
    if exchange in _NON_CA_EXCHANGES:
        return False
    return (target.get("country") or "").upper() == "CA"


def _flip_name(name: str) -> str:
    """SEDI files names 'Last, First'; render 'First Last' to match other sources."""
    parts = [p.strip() for p in (name or "").split(",")]
    if len(parts) == 2 and parts[0] and parts[1]:
        return f"{parts[1]} {parts[0]}"
    return (name or "").strip()


def _clean_relationship(value: str) -> str:
    """'5 - Senior Officer of Issuer' -> 'Senior Officer of Issuer'."""
    return re.sub(r"^\s*\d+\s*-\s*", "", value or "").strip()


def _group_label(row: list[str]) -> tuple[str, str] | None:
    """A 'Label: value' header row -> (label_lower, value); else None."""
    if len(row) >= 2 and row[0].strip().endswith(":"):
        return row[0].strip().rstrip(":").strip().lower(), row[1].strip()
    return None


def _report_row_to_record(
    row: list[str],
    insider: str,
    role: str,
    issuer: str,
    exchange: str,
    ticker: str,
    url: str,
    now: str,
) -> InsiderTransaction | None:
    """Map one transaction row (anchored by its Transaction ID) to a record, or
    None if it isn't a transaction row / has no share movement."""
    j = next((k for k, c in enumerate(row) if _TXN_ID_RE.match((c or "").strip())), -1)
    if j < 0 or j + 5 >= len(row):
        return None
    date_iso = _parse_sedi_date(row[j + 1])
    if not date_iso:
        return None
    nature = (row[j + 4] or "").strip()
    signed = parse_int(row[j + 5])  # parse_int keeps the '-' sign, drops '+'
    if not signed:
        return None  # opening balance / expiry / no movement
    acquired = signed if signed > 0 else None
    disposed = -signed if signed < 0 else None
    price, _ = parse_money(row[j + 6]) if j + 6 < len(row) else (None, "")
    shares = abs(signed)
    # The cell after the price is the currency ("USD") or blank. Blank means CAD.
    unit = (row[j + 7] if j + 7 < len(row) else "").strip().upper()
    currency = unit if unit in {"USD", "CAD"} else "CAD"
    if price_is_share_count(price, shares):
        price = None
    total = (shares * price) if price else None
    return InsiderTransaction(
        issuer_name=issuer,
        exchange=exchange.upper(),
        ticker=ticker.upper(),
        insider_name=_flip_name(insider) or ticker.upper(),
        insider_role=role,
        transaction_date=date_iso,
        transaction_type=_transaction_type(nature, acquired, disposed),
        shares=shares,
        avg_price=price,
        total_value=total,
        currency=currency,
        source="sedi",
        source_url=url,
        scraped_at=now,
    )


def _parse_report_rows(
    rows: list[list[str]],
    issuer: str,
    exchange: str,
    ticker: str,
    url: str,
    now: str,
) -> list[InsiderTransaction]:
    """Walk the report's rows in order, carrying the current issuer/insider/role
    from group-header rows onto the transaction rows beneath them.

    `issuer`/`exchange`/`ticker` are *fallbacks*, used until (or unless) the grid
    names an issuer itself. That is what lets one parser read both reports:

      * an **issuer search** returns one company grouped by insider, and names no
        issuer in the body — so the passed-in company stands for every row;
      * an **insider search** returns one person across many companies, grouped by
        issuer — so each "Issuer name:" header switches the company mid-report.

    A row's exchange/ticker are only carried over while the issuer still matches
    the one passed in. Once the grid moves to a different company, they are
    cleared rather than guessed: SEDI reports issuer *names*, not tickers, and
    stamping company A's ticker onto company B's trades would silently corrupt
    the data. `resolve_tickers` fills them in afterwards.
    """
    insider = ""
    role = ""
    current_issuer = issuer
    debt = False
    out: list[InsiderTransaction] = []
    for row in rows:
        label = _group_label(row)
        if label:
            key, value = label
            if key == _LABEL_INSIDER:
                insider = value
                debt = False
            elif key == _LABEL_SECURITY:
                debt = bool(_DEBT_RE.search(value))
            elif key == _LABEL_RELATION:
                role = _clean_relationship(value)
            elif key == _LABEL_ISSUER and value:
                current_issuer = value
            continue
        if debt:
            continue
        same = _same_issuer(current_issuer, issuer)
        rec = _report_row_to_record(
            row,
            insider,
            role,
            current_issuer,
            exchange if same else "",
            ticker if same else "",
            url,
            now,
        )
        if rec:
            out.append(rec.classify())
    return out


def _pick_canadian_candidate(
    name: str, candidates: Iterable[dict[str, Any]]
) -> tuple[str, str] | None:
    """First Canadian listing whose name matches `name`."""
    pick = next(
        (
            c
            for c in candidates
            if (c.get("country") or "").upper() == "CA"
            and same_listing_name(name, str(c.get("legal_name") or c.get("name") or ""))
        ),
        None,
    )
    if pick and pick.get("ticker") and pick.get("exchange"):
        return str(pick["exchange"]).upper(), str(pick["ticker"]).upper()
    return None


def resolve_tickers(
    records: list[InsiderTransaction],
    resolver: Callable[[str], list[dict[str, Any]]] | None = None,
    *,
    watchlist: Iterable[dict[str, Any]] = (),
    known: dict[str, tuple[str, str]] | None = None,
    skip_unresolved: set[str] | None = None,
) -> tuple[list[InsiderTransaction], list[str]]:
    """Fill in exchange/ticker on records that only carry an issuer name.

    An insider search gives legal names ('West Red Lake Gold Mines Ltd.') where
    the rest of the app is keyed on EXCH:TICKER, so each distinct name is looked
    up once through the same resolver the "Add a company by name" box uses.

    Watchlist Canadian companies, `known` mappings (e.g. previously resolved
    finds), and `skip_unresolved` names are checked before hitting the network;
    remaining unknown names are looked up in parallel when using the default
    network resolver.

    Returns `(records, unresolved_names)`. Records whose issuer could not be
    resolved are **returned unchanged, not dropped** — a name that TradingView
    does not carry is exactly the obscure venture company this whole feature
    exists to surface, and silently discarding it would defeat the point. The
    caller reports them so they can be added by hand.

    Only Canadian listings are accepted: SEDI is a Canadian system, and a
    same-named US issuer would be the wrong company.
    """
    unique_names = list(
        dict.fromkeys(r.issuer_name for r in records if r.issuer_name and not r.ticker)
    )
    if not unique_names:
        return records, []

    wl_entries = [
        (
            _listing_words(str(c.get("name") or "")),
            str(c.get("exchange") or "").upper(),
            str(c.get("ticker") or "").upper(),
        )
        for c in watchlist
        if is_canadian(c) and c.get("ticker") and c.get("exchange") and c.get("name")
    ]
    wl_entries = [w for w in wl_entries if w[0]]

    def _from_watchlist(issuer_name: str) -> tuple[str, str] | None:
        a = _listing_words(issuer_name)
        if not a:
            return None
        for b, exch, ticker in wl_entries:
            if a == b:
                return exch, ticker
            short, long_ = (a, b) if len(a) <= len(b) else (b, a)
            if len(short) >= 2 and long_[: len(short)] == short:
                return exch, ticker
        return None

    resolved: dict[str, tuple[str, str]] = {}
    already_unresolved: set[str] = set()
    pending: list[str] = []
    for name in unique_names:
        wl_hit = _from_watchlist(name)
        if wl_hit is not None:
            resolved[name] = wl_hit
        elif known is not None and name in known:
            resolved[name] = known[name]
        elif skip_unresolved is not None and name in skip_unresolved:
            already_unresolved.add(name)
        else:
            pending.append(name)

    if pending:
        parallel = resolver is None and len(pending) > 1
        lookup_fn: Callable[[str], list[dict[str, Any]]]
        if resolver is None:
            from .issuers import search_issuers  # imported late: it does network I/O

            lookup_fn = search_issuers
        else:
            lookup_fn = resolver

        def _lookup_one(name: str) -> tuple[str, tuple[str, str] | None]:
            try:
                candidates = lookup_fn(name)
            except Exception:
                candidates = []
            return name, _pick_canadian_candidate(name, candidates)

        if parallel:
            with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
                lookups = list(pool.map(_lookup_one, pending))
        else:
            lookups = [_lookup_one(n) for n in pending]

        for name, hit in lookups:
            if hit is not None:
                resolved[name] = hit
                if known is not None:
                    known[name] = hit
            elif skip_unresolved is not None:
                skip_unresolved.add(name)

    unresolved = [n for n in unique_names if n not in resolved or n in already_unresolved]
    for rec in records:
        if rec.ticker or rec.issuer_name not in resolved:
            continue
        rec.exchange, rec.ticker = resolved[rec.issuer_name]
    return records, unresolved


# Words that differ between how SEDI and a market data site write one company.
_LISTING_NOISE = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "ltd", "limited", "co", "company",
        "plc", "the", "sa", "nv", "lp", "ulc", "llc", "registered", "shs", "shares",
        "common", "class", "a", "new",
    }
)  # fmt: skip


def _listing_words(name: str) -> list[str]:
    name = re.sub(r"\([^)]*\)", " ", (name or "").lower())  # "(formerly Genius ...)"
    name = name.replace("&", " and ")
    return [w for w in re.sub(r"[^a-z0-9 ]", " ", name).split() if w not in _LISTING_NOISE]


def same_listing_name(sedi_name: str, listing_name: str) -> bool:
    """True if a listing's name is the company SEDI names.

    Equal once legal suffixes, punctuation and "&"/"and" are set aside, or one
    a whole-word prefix of the other of at least two words ("International
    Petroleum" for "International Petroleum Corporation (British Columbia)").
    Deliberately strict: an unmatched company is shown as unmatched, while a
    loose match files its trades under a stranger.
    """
    a, b = _listing_words(sedi_name), _listing_words(listing_name)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 2 and long_[: len(short)] == short


_CANADIAN_EXCHANGES = frozenset({"TSE", "TSX", "TSXV", "CSE", "NEO", "CNSX"})


def align_to_watchlist(
    records: list[InsiderTransaction], watchlist: Iterable[dict[str, Any]]
) -> list[InsiderTransaction]:
    """Give a found company the exchange code it has on the watchlist.

    The listing lookup and the watchlist can disagree on where one Canadian
    company trades (Blackrock Silver: TSE:BRC from the lookup, TSXV:BRC on the
    list, after a move between boards). Keyed apart, the same trades showed up
    under a second company and the watchlist one was suggested as "not on your
    list". Same ticker, a Canadian board on both sides and the same name is the
    same company; the watchlist's code wins, since that is what the app shows.
    """
    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for c in watchlist:
        if str(c.get("exchange") or "").upper() in _CANADIAN_EXCHANGES:
            by_ticker.setdefault(str(c.get("ticker") or "").upper(), []).append(c)
    for r in records:
        if not r.ticker or r.exchange.upper() not in _CANADIAN_EXCHANGES:
            continue
        for c in by_ticker.get(r.ticker.upper(), []):
            if same_listing_name(r.issuer_name, str(c.get("name") or "")):
                r.exchange = str(c["exchange"]).upper()
                break
    return records


def _same_issuer(a: str, b: str) -> bool:
    """Loose issuer-name equality, for deciding whether a passed-in ticker still
    applies. SEDI writes the full legal name ('Athabasca Oil Corporation') where
    the watchlist may hold a shorter one ('Athabasca Oil'), so compare on the
    normalized search form and accept either being a prefix of the other.

    Wording differences count as the same name too: the watchlist's "Metalla
    Royalty & Streaming" is SEDI's "Metalla Royalty and Streaming Ltd.", and
    treating those as two companies stripped the ticker from 278 of Metalla's
    366 rows."""
    x, y = _search_query(a).lower(), _search_query(b).lower()
    if not x or not y:
        return False
    return x.startswith(y) or y.startswith(x) or same_listing_name(a, b)


# ---- browser glue (best-effort selectors; confirm live with capture_dir) ------

_ITD_URL = "https://www.sedi.ca/sedi/SVTItdController?locale=en_CA"

# SELECT_TYPE values, read off the live ITD form. "5 = Insider family name" is
# what makes a person-first search possible at all: it spans every issuer the
# person has filed against, including the TSX-V/CSE micro-caps MarketBeat does
# not list. (The form also offers "4 = Insider company name", unused here.)
# SEDI stops a report near this many rows and says so with this banner.
_ROW_CAP = 500
_TRUNCATED_MARKER = "returned more results than can be displayed"
# Halvings before giving up on a window (two years / 2**6 is about 11 days).
_MAX_SPLITS = 6
# A follow-up fetch re-reads this much before where the last one ended, for
# filings that arrive late (insiders have days to file, and some file later).
_OVERLAP_DAYS = 30
# How often a company gets a full fetch again (re-learning its SEDI name).
_FULL_REFRESH_DAYS = 90
# Before this day a SEDI row's currency was not read, so every price was stamped
# CAD (Shopify's USD sales among them). A full fetch from before it does not
# count: one new full fetch replaces those rows with the currency SEDI shows.
_CURRENCY_READ_SINCE = date(2026, 12, 4)
# How long a SEDI page may take to show the next control. The wait returns as
# soon as that control (or the bot check) is on screen; this only bounds a page
# that never arrives. There is no fixed pause after it, and none between
# companies: the company search and the insider search share these waits.
# SEDI's check is handled when it appears, not by idling on every page.
_READY_TIMEOUT_MS = 15000
_POLL_MS = 50
SEDI_PAUSE_S = 0.0
_HISTORY_LOCK = threading.Lock()

# Read once per poll. `has_form` / `field_enabled` / `has_picker` are the
# controls the next step needs; the body text distinguishes a report, a picker,
# an error and a page that is still blank mid-navigation.
_PAGE_SNAP_JS = r"""
() => {
  const field = document.querySelector("input[name='SELECT_TYPE_VALUE']");
  const picker = document.querySelector(
    "a[href*='SVTItdSelectIssuer'], a[href*='SVTItdSelectInsider']"
  );
  return {
    title: document.title || '',
    url: location.href || '',
    body: document.body ? document.body.innerText : '',
    has_form: !!document.querySelector("select[name='SELECT_TYPE']"),
    field_enabled: !!field && !field.disabled,
    has_picker: !!picker,
  };
}
"""


def _snap_ready(kind: str, snap: dict[str, Any]) -> bool:
    """True when the page is far enough along for `kind` to proceed.

    A bot wall counts for every kind, so the caller can hand it to the person
    instead of waiting out the timeout. A blank document (the moment between
    two pages) is never ready: treating it as the results page is what used to
    save an empty report over a good one.
    """
    title = str(snap.get("title") or "")
    url = str(snap.get("url") or "")
    body = str(snap.get("body") or "")
    if _is_bot_wall(title, url, body):
        return True
    if kind == "form":
        return bool(snap.get("has_form"))
    if kind == "field":
        return bool(snap.get("field_enabled"))
    low = body.lower()
    if kind == "answer":
        # Still the criteria form, unless SEDI rejected the query on it.
        if _is_search_form(body):
            return bool(re.search(r"Error:", body))
        if not low.strip():
            return False
        return any(
            marker in low
            for marker in (
                "issuer name",
                "insider name",
                "select issuer",
                "select insider",
                "found no results",
            )
        )
    if kind == "report":
        # The picker is the page before the report. Leave it once its links
        # are gone and the report (or an empty answer) is what is showing.
        if snap.get("has_picker") or not low.strip():
            return False
        return any(
            marker in low for marker in ("issuer name", "insider name", "found no results")
        ) or bool(re.search(r"Error:", body))
    return False


class _WindowFailed(Exception):
    """A date window's search could not be run (form not drivable)."""


_SELECT_TYPE_ISSUER = "8"
_SELECT_TYPE_INSIDER = "5"
_SELECT_TYPE_INSIDER_COMPANY = "4"

# SEDI sits behind Radware Bot Manager (formerly ShieldSquare / PerfDrive). When
# it decides the browser is a bot it serves a hard "403 Forbidden" block page
# carrying a hex "Transaction ID:" reference — NOT a solvable hCaptcha. We match
# the block by page *title* (the 403) and by the Radware block-copy in the
# *body*, so it is recognized as a wall instead of being mistaken for a normal
# page (which made the scraper barrel into the form, fail to find it, and return
# an empty result silently). Body markers are Radware-specific phrasing so they
# don't collide with SEDI's own "Transaction ..." result columns.
_WALL_TITLE_MARKERS = (
    "shieldsquare",
    "captcha",
    "just a moment",
    "access denied",
    "403 forbidden",
    "forbidden",
)
_WALL_BODY_MARKERS = (
    "access to this page has been denied",
    "you are using automation tools",
    "why did this happen",
    "radware",
)


# Said when the wall cannot be cleared by anyone: SEDI sends the browser to
# Radware's validator, and the validator never answers.
_DEAD_WALL = (
    "SEDI's bot check (validate.perfdrive.com) is not responding, so SEDI is "
    "refusing this browser. There is nothing to solve: try again later, or from "
    "another network"
)


def _is_dead_wall(title: str, url: str) -> bool:
    """True if a page that never finished loading was stuck on Radware's
    validator. Only meaningful after a navigation has already failed: a
    validator that *answers* is the normal CAPTCHA case, handled by waiting."""
    u = (url or "").lower()
    return "perfdrive" in f"{title} {u}".lower() or u.startswith("chrome-error://")


def _is_search_form(body: str) -> bool:
    """True if the page is still SEDI's search-criteria form.

    After Search, this means the search never went through. Real report pages
    carry the criteria as fields too, so the field names are no use here; the
    heading is (checked against 135 saved reports, none of which has it).
    """
    return "enter search criteria" in (body or "").lower()


def _is_solvable_check(title: str, html: str) -> bool:
    """A wall page with a CAPTCHA widget on it (Radware serves hCaptcha), which a
    person can solve, unlike a bare "403 Forbidden" block."""
    h = (html or "").lower()
    return "hcaptcha" in h or "g-recaptcha" in h or "data-sitekey" in h


def _is_bot_wall(title: str, url: str, body: str = "") -> bool:
    """True if the current page is the Radware/ShieldSquare bot wall. Pure so it
    can be unit-tested; `_walled()` supplies the live title/url/body."""
    t = (title or "").lower()
    u = (url or "").lower()
    b = (body or "").lower()
    if "perfdrive" in u:
        return True
    if any(m in t for m in _WALL_TITLE_MARKERS):
        return True
    return any(m in b for m in _WALL_BODY_MARKERS)


# SEDI's report is table-soup (hundreds of nested tables). Collect every leaf
# row (a <tr> with no nested table) in DOM order, so the group-header rows and
# transaction rows arrive in the same sequence the report presents them.
_SEDI_ROWS_JS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const tr of document.querySelectorAll('tr')) {
    if (tr.querySelector('table')) continue;   // skip layout rows wrapping nested tables
    const cells = Array.from(tr.children)
      .filter(c => c.tagName === 'TD' || c.tagName === 'TH')
      .map(c => norm(c.innerText));
    if (cells.some(Boolean)) out.push(cells);
  }
  return out;
}
"""


_PICKER_ROWS_JS = r"""
(selector) => Array.from(document.querySelectorAll(selector)).map(a => {
  const tr = a.closest('tr');
  return tr ? (tr.innerText || '').replace(/\s+/g, ' ').trim() : '';
})
"""


def _insider_history_key(name: str) -> str:
    return f"insider:{' '.join((name or '').lower().split())}"


class SediScraper:
    """Headful, persistent-profile session driving SEDI's public ITD wizard."""

    def __init__(
        self,
        headless: bool = False,
        profile_dir: Path | None = None,
        months: int = 24,
        capture_dir: Path | None = None,
        pages_dir: Path | None = None,
        manual_wait_s: int = 240,
        channel: str | None = "chrome",
        start_minimized: bool = True,
        history_path: Path | None = None,
        on_notice: Callable[[str], None] | None = None,
    ):
        self._headless = headless
        self._profile_dir = profile_dir
        self._months = months
        # Where a company's full history was last fetched up to (see fetch).
        # None: every fetch asks for the whole window, as the CLI default does.
        self._history_path = history_path
        self._today: date | None = None  # SEDI's own date, read off the form
        # Tells the app something needs the user ("" when it no longer does).
        # A check waiting for a human used to show nothing but "Fetching 1 of
        # 190", so nobody knew to look for the SEDI window.
        self._on_notice = on_notice
        self._working_query: dict[str, str] = {}  # issuer -> the text SEDI matched
        self._capture_dir = capture_dir
        self._pages_dir = pages_dir  # snapshot each company's report HTML here
        self._manual_wait_s = manual_wait_s
        # Prefer real Google Chrome over bundled Chromium: its fingerprint is far
        # less bot-like, which is often the difference between passing Radware's
        # check and getting a hard 403. Falls back to Chromium if Chrome isn't
        # installed (see __enter__).
        self._channel = channel
        # The window is only worth looking at when a CAPTCHA is up, and a scrape
        # takes minutes — so it gets out of the way and comes back on its own.
        self._start_minimized = start_minimized
        self._pw = None
        self._ctx = None
        self._page = None
        self._window = None  # cached (CDP session, windowId)

    def _launch(self, channel: str | None):
        # No user_agent override. It used to claim Chrome 124 while the real
        # browser is whatever Chrome has auto-updated to (155 by Oct 2026), and
        # the browser's own client hints and JS features report the real
        # version. A browser contradicting itself is a classic bot signal to
        # Radware. Headful Chrome's own UA carries no "Headless" tell, so there
        # is nothing to hide.
        return self._pw.chromium.launch_persistent_context(
            str(self._profile_dir) if self._profile_dir else "",
            headless=self._headless,
            channel=channel,
            # When SEDI re-checks a visitor, it answers the *search* (a form
            # POST) with a redirect to its bot check, and the page's CSP
            # (form-action 'self') forbids a form from landing off-site. Chrome
            # then silently stays on the form: no check page, nothing to click,
            # and the run reported "blocked" with the window never shown.
            # Ignoring the page's CSP in this one browser lets it follow SEDI's
            # own redirect, so the check runs, clears or asks for a human.
            bypass_csp=True,
            locale="en-CA",
            viewport={"width": 1366, "height": 900},
            # The cache cap keeps this persistent profile from growing without
            # bound (it reached 301 MB before). Component updates are left on:
            # this profile faces a bot wall, so it should look ordinary.
            args=[
                "--disable-blink-features=AutomationControlled",
                # A minimized window is a backgrounded one, and Chrome throttles
                # those hard — background timers drop to about one tick a minute.
                # Radware's challenge and SEDI's own scripts run on timers, so
                # without these the hidden window would crawl or stall outright.
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                *profiles.cache_args(),
            ],
        )

    def __enter__(self) -> SediScraper:
        self._stealth_cm = Stealth().use_sync(sync_playwright())
        self._pw = self._stealth_cm.__enter__()
        # A persistent context keeps the solved-challenge cookie between runs.
        try:
            self._ctx = self._launch(self._channel)
        except Exception as e:
            if self._channel:
                print(
                    f"  SEDI: '{self._channel}' channel unavailable ({e}); using bundled Chromium."
                )
                self._ctx = self._launch(None)
            else:
                raise
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self.hide_window()
        return self

    def __exit__(self, *exc):
        try:
            if self._ctx:
                self._ctx.close()
        finally:
            self._stealth_cm.__exit__(*exc)

    # ------------------------------------------------------------------
    # Window state. Asking Chrome to minimize itself, rather than asking the
    # desktop to minimize Chrome: there is no portable way to move another
    # program's window. X11 needs wmctrl or xdotool installed, Wayland forbids
    # it outright, and macOS and Windows each want their own API. Chrome moving
    # its own window works the same way everywhere.
    def _set_window_state(self, state: str) -> None:
        """Best-effort `minimized` / `normal`. A window that will not move is
        never a reason to fail a scrape, so every failure here is swallowed."""
        if self._headless or not self._ctx or not self._page:
            return
        with contextlib.suppress(Exception):
            if self._window is None:
                cdp = self._ctx.new_cdp_session(self._page)
                self._window = (cdp, cdp.send("Browser.getWindowForTarget")["windowId"])
            cdp, window_id = self._window
            cdp.send(
                "Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": state}}
            )

    def hide_window(self) -> None:
        """Drop the browser out of the way. It comes back if a human is needed."""
        if self._start_minimized:
            self._set_window_state("minimized")

    def show_window(self) -> None:
        """Put the browser back in front — something needs a pair of hands."""
        self._set_window_state("normal")
        if self._page:
            with contextlib.suppress(Exception):
                self._page.bring_to_front()

    def _hidden(self) -> bool:
        """True when the window is deliberately out of sight."""
        return self._start_minimized and not self._headless

    def _click(self, target: Any, timeout: int = 8000) -> None:
        """Click without dragging the window back to the front.

        Chrome restores a minimized window the moment it receives an Input-domain
        event, and a real `click()` is one. The scrape clicks up to twice per
        company, so the window was popping up again and again for a whole batch.

        Dispatching the event on the element never touches that domain. Measured:
        it still follows an `<a href>` and still submits a form, with the window
        staying minimized throughout. `select_option`, `fill`, `press`,
        `screenshot` and `evaluate` were measured too and none of them raise the
        window, so clicks are the only thing that needs this.

        When the window is on show anyway (`--sedi-window`, or headless where
        there is no window at all) a real click costs nothing and is the more
        faithful input, so that path is left alone.
        """
        if self._hidden():
            target.dispatch_event("click", timeout=timeout)
        else:
            target.click(timeout=timeout)

    # ------------------------------------------------------------------
    def _walled(self) -> bool:
        title = self._page.title() or ""
        url = self._page.url or ""
        body = ""
        with contextlib.suppress(Exception):
            body = self._page.inner_text("body")
        return _is_bot_wall(title, url, body)

    def _notice(self, message: str) -> None:
        if self._on_notice is not None:
            with contextlib.suppress(Exception):
                self._on_notice(message)

    def _is_puzzle(self) -> bool:
        """True when the wall is a CAPTCHA a person can solve (an hCaptcha or
        reCAPTCHA widget), as opposed to a bare block page."""
        with contextlib.suppress(Exception):
            return _is_solvable_check(self._page.title(), self._page.content())
        return False

    def _clear_wall_or_raise(self, ctx: str) -> bool:
        """If the bot wall is up: headless -> BotBlocked; headful -> wait for a
        human to solve it in the visible window (poll until it clears). Returns
        whether there was a wall to get past."""
        if not self._walled():
            return False
        if self._headless:
            raise BotBlocked(f"SEDI bot wall while {ctx} (headless — cannot solve)")
        # The window has been sitting minimized. This is the one thing it exists
        # for, so un-minimize it — otherwise the scrape waits four minutes for a
        # CAPTCHA nobody can see, then fails.
        self.show_window()
        minutes = max(1, round(self._manual_wait_s / 60))
        self._notice(
            "SEDI needs you: solve the 'I am not a robot' check in the SEDI browser "
            f"window (waiting up to {minutes} min)"
        )
        print(f"  SEDI: bot check while {ctx}; waiting for it to clear or be solved…")
        waited = 0
        step = 3000
        # Reloading nudges Radware to re-run its check on a bare block page. On
        # a puzzle it wipes whatever the person has clicked so far, every time,
        # which made the check close to unsolvable; so a puzzle is left alone.
        reload_every = 15000
        while waited < self._manual_wait_s * 1000:
            self._page.wait_for_timeout(step)
            waited += step
            if not self._walled():
                print("  SEDI: wall cleared, continuing.")
                self._notice("")
                self.hide_window()  # thanks — back out of the way
                return True
            if waited % reload_every < step and not self._is_puzzle():
                with contextlib.suppress(Exception):
                    self._page.reload(wait_until="domcontentloaded", timeout=30000)
        self._notice("")
        # Keep what SEDI showed: "why was it blocked?" should have an answer.
        self._dump(f"wall_timeout_{re.sub(r'[^A-Za-z0-9]+', '_', ctx)}")
        raise BotBlocked(f"SEDI bot wall not cleared within {self._manual_wait_s}s while {ctx}")

    def _relaunch(self) -> None:
        """Close this browser and open a fresh one on the same profile.

        On 2026-10-27 the first session sat on the bot check for three
        companies (4 minutes each) and the SEDI phase stopped, yet a new session
        two minutes later ran nine searches straight through. A stuck session is
        worth one fresh start before a company counts as blocked.
        """
        with contextlib.suppress(Exception):
            if self._ctx:
                self._ctx.close()
        self._window = None
        try:
            self._ctx = self._launch(self._channel)
        except Exception:
            self._ctx = self._launch(None)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self.hide_window()

    def _with_one_fresh_start(self, run: Callable[[], Any], label: str) -> Any:
        """Run a fetch; if SEDI's check blocks it, start a fresh browser and run
        it once more. A fatal block (the check's server not answering) is not
        retried: a new session reaches the same dead server."""
        try:
            return run()
        except BotBlocked as e:
            if e.fatal or self._headless:
                raise
            print(f"  SEDI [{label}] blocked ({e}); trying once more in a fresh browser")
            self._relaunch()
            return run()

    def _browser_gone(self) -> bool:
        with contextlib.suppress(Exception):
            return bool(self._page.is_closed())
        return True

    def _wait_ready(self, kind: str) -> None:
        """Poll until `_snap_ready` says this step can run, then return.

        Used by the company search and the insider search. A page that never
        arrives falls through after `_READY_TIMEOUT_MS`; the caller already
        treats "still on the form" and "could not read the report" as failures
        rather than as empty trades.
        """
        deadline = time.monotonic() + _READY_TIMEOUT_MS / 1000
        while True:
            if self._browser_gone():
                raise BrowserGone("the SEDI browser window was closed")
            snap = None
            with contextlib.suppress(Exception):
                snap = self._page.evaluate(_PAGE_SNAP_JS)
            if isinstance(snap, dict) and _snap_ready(kind, snap):
                return
            if time.monotonic() >= deadline:
                return
            self._page.wait_for_timeout(_POLL_MS)

    def _open_search(self) -> None:
        """Load the ITD search form, telling a dead bot wall from a slow page,
        and both from a browser that is no longer there."""
        page = self._page
        if self._browser_gone():
            raise BrowserGone("the SEDI browser window was closed")
        try:
            page.goto(_ITD_URL, wait_until="domcontentloaded", timeout=60000)
        except PlaywrightError as e:
            if self._browser_gone():
                raise BrowserGone("the SEDI browser window was closed") from e
            title = url = ""
            with contextlib.suppress(Exception):
                title, url = page.title(), page.url
            if _is_dead_wall(title, url):
                raise BotBlocked(_DEAD_WALL, fatal=True) from e
            raise
        self._wait_ready("form")
        self._clear_wall_or_raise("opening ITD search")

    def _submitted(self) -> bool:
        """True once Search has actually taken the page somewhere.

        SEDI's bot check can let the form load and then intercept the submit,
        leaving the page on the form. Read as "no rows", that looked like a
        company with no insider trades, overwrote its good cache with nothing,
        and saved the blank form as its SEDI page. A SEDI validation error also
        leaves the form up, but with an "Error:" banner: that is an answer.
        """
        body = ""
        with contextlib.suppress(Exception):
            body = self._page.inner_text("body")
        return not _is_search_form(body) or bool(re.search(r"Error:", body))

    def _search(
        self,
        select_type: str,
        query: str,
        label: str,
        start: date | None = None,
        end: date | None = None,
    ) -> bool:
        """Open the form and run one search, seeing it through SEDI's bot check.

        When the check holds the first attempt it gets its page (see
        `bypass_csp` in `_launch`): the window comes up, the check clears by
        itself or a human ticks the box, and the search runs again with the
        fresh pass. Only a second hold is a block. Returns False when the form
        could not be driven at all (logged and dumped); raises BotBlocked when
        the check never lets a search through.
        """
        for attempt in range(2):
            self._open_search()
            try:
                self._fill_search(select_type, query, start, end)
            except Exception as e:
                # The check can arrive a moment after the form loads, so the
                # form vanishes mid-fill. That is the check, not a broken form:
                # see it through (window up, a human if needed), then retry.
                if self._walled():
                    self._clear_wall_or_raise("filling the ITD search")
                    continue
                print(f"  SEDI [{label}] could not drive the search form: {e}")
                self._dump(f"itd_form_error_{label}")
                return False
            self._wait_ready("answer")
            self._clear_wall_or_raise("running ITD search")
            if self._submitted():
                return True
            if attempt == 0:
                print(f"  SEDI [{label}] the bot check held the search; searching again")
        self._dump(f"itd_not_submitted_{label}")
        raise BotBlocked("SEDI did not accept the search (its bot check intercepted it)")

    def _dump(self, label: str) -> None:
        if not self._capture_dir:
            return
        self._capture_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", label)
        (self._capture_dir / f"{safe}.html").write_text(self._page.content(), encoding="utf-8")
        if self._hidden():
            return
        with contextlib.suppress(Exception):
            # Bounded: a minimized window has no on-screen surface to capture, so
            # this can sit on the default 30s timeout for every dumped page.
            self._page.screenshot(
                path=str(self._capture_dir / f"{safe}.png"), full_page=True, timeout=10000
            )

    def _save_page(self, exchange: str, ticker: str) -> None:
        """Snapshot the currently-rendered report HTML so the app can serve it as
        this company's SEDI page. Best-effort — never let it break a scrape."""
        if not self._pages_dir:
            return
        with contextlib.suppress(Exception):
            self._pages_dir.mkdir(parents=True, exist_ok=True)
            path = self._pages_dir / sedi_page_filename(exchange, ticker)
            path.write_text(self._page.content(), encoding="utf-8")

    # ------------------------------------------------------------------
    def fetch(self, exchange: str, ticker: str, issuer_hint: str = "") -> list[InsiderTransaction]:
        """Run the ITD 'issuer name' search for one company and parse results.

        The first fetch of a company asks for the whole window. Once that has
        gone through, later fetches ask only for the time since, less a month
        of overlap for late filings (`_OVERLAP_DAYS`): the store keeps every
        trade already fetched, so asking SEDI for two years again is wasted
        searching against a bot-walled site. Either way, a report SEDI cuts
        short is fetched again in halves (`_split_fetch`).

        On a parse of zero rows the results HTML is dumped (when capture_dir is
        set) and any SEDI error banner is logged, so an empty result is
        diagnosable rather than silent. Failures never abort the batch.
        """
        return self._with_one_fresh_start(
            lambda: self._fetch_company(exchange, ticker, issuer_hint), f"{exchange}:{ticker}"
        )

    def _fetch_company(
        self, exchange: str, ticker: str, issuer_hint: str
    ) -> list[InsiderTransaction]:
        issuer = issuer_hint or ticker
        key = f"{exchange.upper()}:{ticker.upper()}"
        since = self._resumes_from(key)
        # SEDI says "no results" both for a name it does not know and for a
        # known company with no trades in the dates asked. A follow-up month is
        # often quiet, and reading that as a wrong name cost up to four extra
        # searches per quiet company, the kind of volume that brings on the bot
        # check. A follow-up tries one text only: the one that worked last time,
        # else the plain name. Name variants are for full fetches.
        if since is not None:
            self._working_query[issuer] = self._known_query(key) or issuer_queries(issuer)[0]

        def window(start: date | None, end: date | None, first: bool) -> list[InsiderTransaction]:
            records = self._issuer_report(exchange, ticker, issuer, start, end, save=first)
            if records is None:
                raise _WindowFailed
            return records

        records, complete = self._split_fetch(window, since, None, key)
        if complete:
            self._remember(key, self._working_query.get(issuer, ""), full=since is None)
        elif not records:
            # Nothing came back because the search could not be run, which is
            # not "no insider trades". Raising lets the batch count it as failed
            # and keep the company's last good cache instead of overwriting it
            # with an empty one.
            raise RuntimeError("SEDI search could not be run for this company")
        return records

    def _issuer_report(
        self,
        exchange: str,
        ticker: str,
        issuer: str,
        start: date | None,
        end: date | None,
        *,
        save: bool,
    ) -> list[InsiderTransaction] | None:
        """One issuer search over one date window, parsed. None when the search
        could not be run at all, which is not the same as finding nothing."""
        label = f"{exchange}:{ticker}"
        known = self._working_query.get(issuer)
        full_name = issuer_queries(issuer)[0]
        queries = [known] if known else issuer_queries(issuer)
        for attempt, query in enumerate(queries):
            if not self._search(_SELECT_TYPE_ISSUER, query, label, start, end):
                return None
            if not self._found_nothing():
                self._working_query[issuer] = query  # later windows go straight to it
                break
            if attempt == len(queries) - 1:
                break
            print(f"  SEDI [{label}] no issuer starts with {query!r}; retrying")
        if known and self._found_nothing():
            return []  # a known company with no trades in these dates: nothing new

        # An issuer-name search lands on a "Select issuer" picker; click through
        # to the matching issuer's actual transaction report. After a retry the
        # list is wider than the name, so only a matching name is taken.
        self._select_issuer_if_needed(issuer, strict=query != full_name)

        now = datetime.now(UTC).isoformat(timespec="seconds")
        rows = self._extract_rows()  # settles the report DOM before we snapshot it
        if save:
            self._save_page(exchange, ticker)  # snapshot the report page for the UI
        records = _parse_report_rows(rows, issuer, exchange, ticker, _ITD_URL, now)
        if not records:
            self._log_page_error(exchange, ticker)
            self._dump(f"itd_results_{ticker}")  # leave HTML so parsing can be fixed
        return records

    def _truncated(self, records: list[InsiderTransaction]) -> bool:
        """SEDI showed only part of the answer. It says so ("Your search
        returned more results than can be displayed"), and stops near 500 rows;
        either is enough."""
        body = ""
        with contextlib.suppress(Exception):
            body = self._page.inner_text("body")
        return _TRUNCATED_MARKER in body.lower() or len(records) >= _ROW_CAP

    def _split_fetch(
        self,
        window: Callable[[date | None, date | None, bool], list[InsiderTransaction]],
        start: date | None,
        end: date | None,
        label: str,
        depth: int = 0,
    ) -> tuple[list[InsiderTransaction], bool]:
        """Fetch a date window, halving it while SEDI cuts the report short.

        SEDI returns at most ~500 rows per search: 36 of 163 companies came back
        with exactly 501 trades, silently missing part of the two years (the
        reason CNQ "lacked" officers MarketBeat lists). Windows are disjoint, so
        the halves never repeat a trade. Returns (records, complete): complete
        is False when even the smallest window was still cut short.
        """
        try:
            records = window(start, end, depth == 0)
        except _WindowFailed:
            # A window that could not be searched is a gap, not an empty
            # stretch: the company is not marked complete, so the next fetch
            # asks for the whole window again.
            return [], False
        if not self._truncated(records):
            return records, True
        today = self._today or date.today()
        lo, hi = start or self._full_start(today), end or today
        if depth >= _MAX_SPLITS or (hi - lo).days < 2:
            print(f"  SEDI [{label}] still cut short for {lo}..{hi}; some trades are missing")
            return records, False
        mid = lo + (hi - lo) / 2
        print(f"  SEDI [{label}] report cut short; fetching {lo}..{mid} and {mid}..{hi} apart")
        older, ok_old = self._split_fetch(window, lo, mid, label, depth + 1)
        newer, ok_new = self._split_fetch(window, mid + timedelta(days=1), hi, label, depth + 1)
        return older + newer, ok_old and ok_new

    # -- where each company's full history reaches -----------------------------------
    def _history(self) -> dict[str, dict[str, str]]:
        """{EXCH:TICKER: {"until": date, "query": search text}}. Older files hold
        a bare date per company, read as {"until": date}."""
        if not self._history_path:
            return {}
        # read_json moves a damaged file aside: read as empty, the next save
        # would erase every company's history and hand-stored search query.
        raw = paths.read_json(self._history_path)
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                out[str(k)] = {str(a): str(b) for a, b in v.items()}
            elif v:
                out[str(k)] = {"until": str(v)}
        return out

    def _resumes_from(self, key: str, today: date | None = None) -> date | None:
        """Where a fetch of this company starts: None (the whole window) until a
        full fetch has gone through, then a month before where it ended. Every
        `_FULL_REFRESH_DAYS` it is None again: one full fetch re-learns the name
        SEDI knows the company by and catches anything a follow-up missed."""
        entry = self._history().get(key, {})
        try:
            until = date.fromisoformat(entry["until"])
            full = date.fromisoformat(entry.get("full") or entry["until"])
        except (KeyError, ValueError):
            return None
        if full < _CURRENCY_READ_SINCE:
            return None
        if ((today or self._today or date.today()) - full).days >= _FULL_REFRESH_DAYS:
            return None
        return until - timedelta(days=_OVERLAP_DAYS)

    def _known_query(self, key: str) -> str:
        return self._history().get(key, {}).get("query", "")

    def _remember(self, key: str, query: str = "", full: bool = False) -> None:
        """Record that this company's trades are fetched up to SEDI's today, the
        search text SEDI knows it by, and (for a full fetch) when that was."""
        if not self._history_path or self._today is None:
            return
        with _HISTORY_LOCK:
            history = self._history()
            old = history.get(key, {})
            today = self._today.isoformat()
            entry = {
                "until": today,
                "full": today if full else old.get("full", old.get("until", today)),
            }
            if query or old.get("query"):
                entry["query"] = query or old["query"]
            history[key] = entry
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                dir=self._history_path.parent, prefix=self._history_path.name + ".", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(history, fh, indent=1, sort_keys=True)
            os.replace(tmp, self._history_path)

    # ------------------------------------------------------------------
    def fetch_insider(
        self, name: str, known_issuers: Iterable[str] = (), *, full: bool = False
    ) -> list[InsiderTransaction]:
        """Every filing by one insider, across every issuer — the company-first
        model turned around.

        This is the search that finds companies you are not already tracking. The
        rest of the app can only surface an insider because a company they traded
        in was scraped first, so a person trading somewhere off your watchlist is
        invisible — there is no signal to act on. SEDI's insider search is the one
        place that signal exists.

        Once a full fetch has gone through (and `history_path` is configured),
        later fetches ask only for the time since, less `_OVERLAP_DAYS` of overlap
        for late filings — matching `fetch` so repeat runs do not re-pull and
        split two years of filings for every person.

        `name` is the name as the app shows it ("Eric Sprott", "Nemesia
        S.a.r.l."); `insider_query` turns it into SEDI's family-name or
        company-name search, and `pick_insider_row` picks that insider out of the
        matches. Raises LookupError when SEDI lists candidates but none is them.

        Records come back with `issuer_name` set but **no exchange/ticker**: SEDI
        reports legal names, not tickers. Run `resolve_tickers` over the result to
        fill those in before writing a snapshot.
        """
        slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:40] or "insider"
        select_type, query = insider_query(name)
        hist_key = _insider_history_key(name)
        since = None if full else self._resumes_from(hist_key)

        def window(start: date | None, end: date | None, first: bool) -> list[InsiderTransaction]:
            if not self._search(select_type, query, f"insider:{slug}", start, end):
                raise _WindowFailed
            if self._found_nothing():
                return []
            self._select_insider_if_needed(name, known_issuers)
            if self._found_nothing():
                return []
            now = datetime.now(UTC).isoformat(timespec="seconds")
            rows = self._extract_rows()
            # No issuer/exchange/ticker fallback: every company must come from
            # the grid's own "Issuer name:" headers. Passing one in would stamp
            # it on rows belonging to other companies.
            records = _parse_report_rows(rows, "", "", "", _ITD_URL, now)
            if not records:
                self._log_page_error("insider", name)
                self._dump(f"itd_insider_results_{slug}")
            return records

        def run() -> tuple[list[InsiderTransaction], bool]:
            return self._split_fetch(window, since, None, f"insider:{name}")

        records, complete = self._with_one_fresh_start(run, f"insider:{name}")
        if complete:
            self._remember(hist_key, full=since is None)
        return records

    def _picker_rows(self, selector: str, views: Any, n: int) -> list[str]:
        """Read all picker row texts in one DOM evaluate instead of N IPC calls."""
        with contextlib.suppress(Exception):
            rows = self._page.evaluate(_PICKER_ROWS_JS, selector)
            if isinstance(rows, list) and len(rows) == n:
                return [str(r or "") for r in rows]
        rows = []
        for i in range(n):
            text = ""
            with contextlib.suppress(Exception):
                text = views.nth(i).locator("xpath=ancestor::tr[1]").inner_text()
            rows.append(text)
        return rows

    def _select_insider_if_needed(self, name: str, known_issuers: Iterable[str] = ()) -> None:
        """An insider search lands on a 'Select insider' picker when more than
        one insider matches. Open the one `pick_insider_row` names; a no-op when
        SEDI went straight to the report. Never guesses (see pick_insider_row)."""
        page = self._page
        selector = "a[href*='SVTItdSelectInsider']"
        views = page.locator(selector)
        n = views.count()
        if n == 0:
            return
        rows = self._picker_rows(selector, views, n)
        pick = pick_insider_row(rows, name, known_issuers)
        if pick is None:
            raise LookupError(f"SEDI lists {n} insiders for that search, but none is {name}")
        self._click(views.nth(pick))
        self._wait_ready("report")
        self._clear_wall_or_raise("opening insider report")

    def _extract_rows(self) -> list[list[str]]:
        """Read the report's rows, tolerating a still-settling navigation (the
        large reports can destroy the JS context mid-evaluate)."""
        for _ in range(3):
            with contextlib.suppress(Exception):
                self._page.wait_for_load_state("domcontentloaded", timeout=_READY_TIMEOUT_MS)
            try:
                return self._page.evaluate(_SEDI_ROWS_JS)
            except Exception:
                # The report replaced the page under the read. The next try
                # waits until a row is back, instead of a fixed pause.
                with contextlib.suppress(Exception):
                    self._page.wait_for_selector("tr", timeout=_READY_TIMEOUT_MS)
        return []

    def _found_nothing(self) -> bool:
        """SEDI's banner for a search that matched no issuer or insider."""
        with contextlib.suppress(Exception):
            return "found no results" in self._page.inner_text("body").lower()
        return False

    def _select_issuer_if_needed(self, issuer: str, strict: bool = False) -> None:
        """SEDI's issuer search returns a picker page with a 'View' link per
        matching issuer. Open the one `pick_issuer_row` names; a no-op if there
        is no picker. When nothing qualifies (a strict pick found no matching
        name) the picker is left alone, and the empty result says so."""
        page = self._page
        selector = "a[href*='SVTItdSelectIssuer']"
        views = page.locator(selector)
        n = views.count()
        if n == 0:
            return  # already on the report (or no matches)
        rows = self._picker_rows(selector, views, n)
        pick = pick_issuer_row(rows, issuer, strict)
        if pick is None:
            print(f"  SEDI: none of {n} issuers listed is {issuer!r}")
            return
        with contextlib.suppress(Exception):
            self._click(views.nth(pick))
            self._wait_ready("report")
            self._clear_wall_or_raise("opening issuer report")

    def _log_page_error(self, exchange: str, ticker: str) -> None:
        """Surface a SEDI validation banner (e.g. 'Date cannot be future dated')."""
        with contextlib.suppress(Exception):
            body = self._page.inner_text("body")
            m = re.search(r"Error:\s*(.+)", body)
            if m:
                print(f"  SEDI [{exchange}:{ticker}] page error: {m.group(1).strip()[:80]}")

    def _full_start(self, today: date) -> date:
        """Start of the full window: Jan 1, at least two years back (more if a
        larger --months was asked for)."""
        return date(today.year - max(2, (self._months + 11) // 12), 1, 1)

    def _fill_search(
        self, select_type: str, value: str, start: date | None = None, end: date | None = None
    ) -> None:
        """Drive SEDI's public ITD form over a wide date window, then submit.

        The form is the same for every search type — only SELECT_TYPE and the
        value box change. Real field names from the live form: SELECT_TYPE_VALUE
        is the shared name box, DATE_RANGE_TYPE=0 is transaction date, months are
        0-indexed, and the day <option>s carry no value attribute (so they're
        chosen by label). The "to" date is pinned to today — SEDI rejects any
        future end date.
        """
        page = self._page
        # Use SEDI's OWN current date as the end of the range. The server runs on
        # Eastern time and rejects any future date; deriving "today" from the
        # local/UTC clock can be a day ahead and trip "Date cannot be future
        # dated". At least 2 years back (more if a larger --months was requested).
        today = self._sedi_today()
        self._today = today
        start = start or self._full_start(today)
        end = min(end or today, today)

        page.select_option("select[name='SELECT_TYPE']", select_type, timeout=8000)
        self._wait_ready("field")  # onchange enables the value box
        page.fill("input[name='SELECT_TYPE_VALUE']", value, timeout=8000)
        # "Starts with" rather than exact: SEDI stores full legal names, so an
        # exact match fails on the shortened names people actually type.
        with contextlib.suppress(Exception):
            page.select_option("select[name='SELECT_TYPE_VALUE_SEARCH_TYPE']", "3", timeout=4000)

        # Mandatory date range: Jan 1 (>= 2 years back) .. today, by transaction
        # date. The day <option>s carry no value attribute, so they must be
        # chosen by their visible label, not by value/index (index didn't stick,
        # leaving the day empty -> SEDI defaulted to month-end -> "future dated").
        page.select_option("select[name='DATE_RANGE_TYPE']", "0")  # date of transaction
        page.select_option("select[name='MONTH_FROM_PUBLIC']", str(start.month - 1))
        page.fill("input[name='YEAR_FROM_PUBLIC']", str(start.year))
        page.select_option("select[name='DAY_FROM_PUBLIC']", label=str(start.day))
        page.select_option("select[name='MONTH_TO_PUBLIC']", str(end.month - 1))
        page.fill("input[name='YEAR_TO_PUBLIC']", str(end.year))
        page.select_option("select[name='DAY_TO_PUBLIC']", label=str(end.day))

        self._click(page.locator("input[name='Search']"))

    def _sedi_today(self) -> date:
        """SEDI prints its current (Eastern-time) date on every page, e.g.
        'July 1, 2026'. Use it as the range end so we never request a future
        date; fall back to the local clock if it can't be read."""
        with contextlib.suppress(Exception):
            body = self._page.inner_text("body")
            m = re.search(
                r"(?:January|February|March|April|May|June|July|August|September|"
                r"October|November|December)\s+\d{1,2},\s+\d{4}",
                body,
            )
            if m:
                return datetime.strptime(m.group(0), "%B %d, %Y").date()
        return datetime.now().date()
