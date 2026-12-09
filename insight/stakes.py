# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Quarter-end holdings of named SEC filers (Form 13F).

A holder is a firm or a person, the same two kinds an insider can be. A 13F is
not a trade: it is the share count they reported at a quarter end. The first
save is the baseline. A later quarter that changes a share count, for a holder
who has a bell, is the alarm.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from .paths import read_json
from .sedi import is_organisation, same_listing_name

_LOCK = threading.Lock()
_13F_FORMS = frozenset({"13F-HR", "13F-HR/A"})
_SEARCH = "https://efts.sec.gov/LATEST/search-index"
_PAGE = 100
_SEARCH_CAP = 10000
_CIK_SUFFIX = re.compile(r"\s*\(CIK\s+\d+\)\s*$", re.IGNORECASE)


class SecClient(Protocol):
    def find_entities(self, name: str) -> list[tuple[int, str]]: ...

    def get_json(self, url: str) -> Any: ...

    def get(self, url: str) -> bytes: ...


def _person_key(name: str) -> str:
    return " ".join((name or "").split()).lower()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def filing_rows(submissions: dict[str, Any]) -> list[dict[str, str]]:
    """The recent-page filings as plain rows. Older pages are not read."""
    filings = submissions.get("filings")
    recent = filings.get("recent") if isinstance(filings, dict) else None
    if not isinstance(recent, dict):
        return []
    forms = recent.get("form") or []
    filed = recent.get("filingDate") or []
    periods = recent.get("reportDate") or []
    accessions = recent.get("accessionNumber") or []
    rows: list[dict[str, str]] = []
    for i, form in enumerate(forms):
        rows.append(
            {
                "form": str(form or ""),
                "filed": str(filed[i] if i < len(filed) else ""),
                "period": str(periods[i] if i < len(periods) else ""),
                "accession": str(accessions[i] if i < len(accessions) else ""),
            }
        )
    return rows


def pick_13f(rows: list[dict[str, str]]) -> dict[str, str] | None:
    """The latest quarter's 13F: its latest original, an amendment only when no
    original exists.

    Most 13F-HR/A filings add a few holdings to the original rather than
    restate it, so reading one as the whole report showed every other holding
    as sold. shortcut: a restating amendment is missed until the next quarter;
    read `amendmentType` from its primary_doc.xml if that ever matters.
    """
    filed = [
        r for r in rows if r.get("form") in _13F_FORMS and r.get("period") and r.get("accession")
    ]
    if not filed:
        return None
    period = max(str(r.get("period") or "") for r in filed)
    same = [r for r in filed if r.get("period") == period]
    same.sort(key=lambda r: (r.get("form") != "13F-HR/A", str(r.get("filed") or "")))
    return same[-1]


def info_table_name(items: list[dict[str, Any]]) -> str:
    """The holdings XML in a filing directory. The cover sheet is primary_doc.xml."""
    names = [str(it.get("name") or "") for it in items if isinstance(it, dict)]
    xmls = [n for n in names if n.lower().endswith(".xml") and n.lower() != "primary_doc.xml"]
    if len(xmls) == 1:
        return xmls[0]
    preferred = [n for n in xmls if "info" in n.lower()]
    return preferred[0] if len(preferred) == 1 else ""


def parse_info_table(xml: bytes) -> list[dict[str, Any]]:
    """Share rows from a 13F information table, one per CUSIP.

    Options and principal-amount rows are left out: they are not the share
    stake. Several rows for one CUSIP (split discretion) are summed.
    """
    root = ET.fromstring(xml)
    summed: dict[str, dict[str, Any]] = {}
    for node in root.iter():
        if _local(node.tag) != "infoTable":
            continue
        fields = {_local(child.tag): (child.text or "").strip() for child in list(node)}
        nested = {
            _local(grand.tag): (grand.text or "").strip()
            for child in list(node)
            for grand in list(child)
        }
        if fields.get("putCall") or nested.get("putCall"):
            continue
        if (nested.get("sshPrnamtType") or fields.get("sshPrnamtType") or "SH").upper() != "SH":
            continue
        cusip = (fields.get("cusip") or "").upper()
        if not cusip:
            continue
        try:
            shares = int(float(nested.get("sshPrnamt") or fields.get("sshPrnamt") or "0"))
            value = int(float(fields.get("value") or "0"))
        except ValueError:
            continue
        row = summed.get(cusip)
        if row is None:
            summed[cusip] = {
                "cusip": cusip,
                "issuer_name": fields.get("nameOfIssuer") or cusip,
                "title": fields.get("titleOfClass") or "",
                "shares": shares,
                "value": value,
            }
        else:
            row["shares"] = int(row["shares"]) + shares
            row["value"] = int(row["value"]) + value
    return list(summed.values())


def listing_for(issuer: str, companies: list[dict[str, Any]]) -> tuple[str, str]:
    """The watchlist listing whose name is this issuer, or blank when it is not one match."""
    found: set[tuple[str, str]] = set()
    for company in companies:
        listing = str(company.get("name") or company.get("legal_name") or "")
        if not same_listing_name(issuer, listing):
            continue
        exchange = str(company.get("exchange") or "").upper()
        ticker = str(company.get("ticker") or "").upper()
        if exchange and ticker:
            found.add((exchange, ticker))
    if len(found) != 1:
        return "", ""
    return found.pop()


def attach_listings(positions: list[dict[str, Any]], companies: list[dict[str, Any]]) -> None:
    for position in positions:
        exchange, ticker = listing_for(str(position.get("issuer_name") or ""), companies)
        position["exchange"] = exchange
        position["ticker"] = ticker
        position["key"] = (
            f"{exchange}:{ticker}" if ticker else f"CUSIP:{position.get('cusip') or ''}"
        )


def position_changes(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[str]:
    """Share-count changes since the stored report. The first save is a baseline."""
    if not previous or not previous.get("positions"):
        return []
    period = str(current.get("period") or "")
    old = {str(p.get("cusip")): p for p in previous.get("positions") or [] if p.get("cusip")}
    new = {str(p.get("cusip")): p for p in current.get("positions") or [] if p.get("cusip")}
    lines: list[str] = []
    for cusip in sorted(set(old) | set(new)):
        before = old.get(cusip)
        after = new.get(cusip)
        old_shares = int(before.get("shares") or 0) if before else 0
        new_shares = int(after.get("shares") or 0) if after else 0
        if old_shares == new_shares:
            continue
        sample = after or before or {}
        name = str(sample.get("issuer_name") or cusip)
        ticker = str(sample.get("ticker") or "")
        exchange = str(sample.get("exchange") or "")
        where = f" ({exchange}:{ticker})" if ticker else ""
        if before and after:
            lines.append(
                f"{name}{where}: {new_shares:,} shares at quarter-end {period}, "
                f"was {old_shares:,}. This is a 13F holding, not a trade."
            )
        elif after:
            lines.append(
                f"{name}{where}: {new_shares:,} shares at quarter-end {period}, "
                "a new reported holding. This is a 13F holding, not a trade."
            )
        else:
            lines.append(
                f"{name}{where}: no longer reported at quarter-end {period} "
                f"(was {old_shares:,} shares). This is a 13F holding, not a trade."
            )
    return lines


def resolve_filer(name: str, hits: list[tuple[int, str]]) -> tuple[int, str] | None:
    """The one EDGAR filer this name is. Two matches, or none, stay unresolved."""
    orgs = [(cik, entity) for cik, entity in hits if same_listing_name(name, entity)]
    if len(orgs) == 1:
        return orgs[0]
    if len(orgs) > 1:
        return None
    from .edgar import pick_owner

    cik = pick_owner(hits, name)
    if cik is None:
        return None
    entity = next((ent for found, ent in hits if found == cik), "")
    return (cik, entity) if entity else None


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _directory_items(payload: object) -> list[dict[str, Any]]:
    directory = _as_dict(_as_dict(payload).get("directory"))
    items = directory.get("item")
    if isinstance(items, dict):
        return [items]
    if isinstance(items, list):
        return [it for it in items if isinstance(it, dict)]
    return []


def fetch_13f(client: SecClient, cik: int) -> tuple[dict[str, str], list[dict[str, Any]]] | None:
    """The latest 13F's identity and its share rows, or None when the filer has none."""
    submissions = _as_dict(client.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))
    chosen = pick_13f(filing_rows(submissions))
    if chosen is None:
        return None
    accession = chosen["accession"]
    folder = accession.replace("-", "")
    index = client.get_json(f"https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/index.json")
    table = info_table_name(_directory_items(index))
    if not table:
        return None
    xml = client.get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{quote(table)}")
    return chosen, parse_info_table(xml)


def load(path: Path) -> dict[str, Any]:
    raw = read_json(path)
    if not isinstance(raw, dict):
        return {"holders": [], "directory": _directory(None)}
    holders = raw.get("holders")
    return {
        "holders": holders if isinstance(holders, list) else [],
        "directory": _directory(raw.get("directory")),
    }


def _directory(value: object) -> dict[str, Any]:
    raw = value if isinstance(value, dict) else {}
    filers = raw.get("filers")
    return {
        "period": str(raw.get("period") or ""),
        "filers": filers if isinstance(filers, list) else [],
    }


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save(path: Path, doc: dict[str, Any]) -> None:
    with _LOCK:
        _write(path, doc)


def public_view(doc: dict[str, Any]) -> dict[str, Any]:
    """Holders sorted by name, each holder's positions by reported value."""
    holders: list[dict[str, Any]] = []
    for holder in doc.get("holders") or []:
        if not isinstance(holder, dict) or not holder.get("name"):
            continue
        positions = [p for p in holder.get("positions") or [] if isinstance(p, dict)]
        positions.sort(key=lambda p: int(p.get("value") or 0), reverse=True)
        kind = "institution" if is_organisation(str(holder.get("name") or "")) else "individual"
        holders.append({**holder, "entity_type": kind, "positions": positions})
    holders.sort(key=lambda h: str(h.get("name") or "").lower())
    directory = _directory(doc.get("directory"))
    filers = [
        {"cik": int(row["cik"]), "name": str(row["name"])}
        for row in directory["filers"]
        if isinstance(row, dict) and row.get("name") and row.get("cik")
    ]
    return {
        "holders": holders,
        "total": len(holders),
        "filers": filers,
        "filer_period": directory["period"],
    }


def _companies_of(watchlist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in watchlist if isinstance(c, dict)]


def _store_holder(
    path: Path,
    previous: dict[str, Any] | None,
    *,
    name: str,
    cik: int,
    filing: dict[str, str],
    positions: list[dict[str, Any]],
    notify_path: Path | None,
) -> list[str]:
    current = {
        "name": name,
        "cik": cik,
        "period": filing.get("period") or "",
        "filed": filing.get("filed") or "",
        "accession": filing.get("accession") or "",
        "positions": positions,
    }
    lines = position_changes(previous, current)
    doc = load(path)
    holders = [h for h in doc["holders"] if isinstance(h, dict)]
    key = _person_key(name)
    replaced = False
    for i, holder in enumerate(holders):
        if _person_key(str(holder.get("name") or "")) == key or holder.get("cik") == cik:
            holders[i] = current
            replaced = True
            break
    if not replaced:
        holders.append(current)
    save(path, {"holders": holders, "directory": doc["directory"]})
    if lines and notify_path is not None:
        from .notify import notify_holder

        notify_holder(notify_path, name, lines)
    return lines


def add_holder(
    name: str,
    path: Path,
    client: SecClient,
    companies: list[dict[str, Any]],
) -> tuple[bool, str]:
    """Resolve one filer and store their latest 13F. The first copy does not alert."""
    query = " ".join((name or "").split())
    if len(query) < 2:
        return False, "Type the filer's name."
    found = resolve_filer(query, client.find_entities(query))
    if found is None:
        return False, f"No single SEC filer matches {query}. Nothing was saved."
    cik, entity = found
    fetched = fetch_13f(client, cik)
    if fetched is None:
        return False, f"{entity} has no 13F holdings report. Nothing was saved."
    filing, positions = fetched
    attach_listings(positions, _companies_of(companies))
    previous = next(
        (
            h
            for h in load(path)["holders"]
            if isinstance(h, dict)
            and (
                h.get("cik") == cik or _person_key(str(h.get("name") or "")) == _person_key(entity)
            )
        ),
        None,
    )
    _store_holder(
        path,
        previous if isinstance(previous, dict) else None,
        name=entity,
        cik=cik,
        filing=filing,
        positions=positions,
        notify_path=None,
    )
    noun = "position" if len(positions) == 1 else "positions"
    return (
        True,
        f"Added {entity}, {len(positions)} {noun} at quarter-end {filing.get('period') or ''}.",
    )


def remove_holder(name: str, path: Path) -> tuple[bool, str]:
    key = _person_key(name)
    doc = load(path)
    kept = [
        h
        for h in doc["holders"]
        if isinstance(h, dict) and _person_key(str(h.get("name") or "")) != key
    ]
    if len(kept) == len(doc["holders"]):
        return False, "That holder is not saved."
    save(path, {"holders": kept, "directory": doc["directory"]})
    return True, "Removed."


def filing_window(today: date) -> tuple[str, str]:
    """The filing dates a refresh asks the SEC about: the last 120 days."""
    return (today - timedelta(days=120)).isoformat(), today.isoformat()


def split_range(start: str, end: str) -> tuple[tuple[str, str], tuple[str, str]] | None:
    """Two date ranges covering start..end, or None when the range is too short to split."""
    first = date.fromisoformat(start)
    last = date.fromisoformat(end)
    if (last - first).days < 2:
        return None
    mid = first + timedelta(days=(last - first).days // 2)
    return (start, mid.isoformat()), ((mid + timedelta(days=1)).isoformat(), end)


def _search_url(form: str, start: str, end: str, offset: int) -> str:
    return (
        f"{_SEARCH}?forms={quote(form, safe='')}&dateRange=custom"
        f"&startdt={start}&enddt={end}&from={offset}"
    )


def _search_page(payload: object) -> tuple[int, str, list[dict[str, Any]]]:
    hits = _as_dict(_as_dict(payload).get("hits"))
    total = _as_dict(hits.get("total"))
    try:
        value = int(total.get("value") or 0)
    except (TypeError, ValueError):
        value = 0
    rows = hits.get("hits")
    page = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return value, str(total.get("relation") or "eq"), page


def parse_search_hit(hit: dict[str, Any]) -> dict[str, Any] | None:
    """One search row: CIK, display name, quarter end, file date, form."""
    source = hit.get("_source")
    src = source if isinstance(source, dict) else {}
    ciks = src.get("ciks")
    if not isinstance(ciks, list) or not ciks:
        return None
    try:
        cik = int(str(ciks[0]).lstrip("0") or "0")
    except ValueError:
        return None
    names = src.get("display_names")
    raw = str(names[0]) if isinstance(names, list) and names else ""
    name = _CIK_SUFFIX.sub("", raw).strip()
    if cik <= 0 or not name:
        return None
    return {
        "cik": cik,
        "name": name,
        "period": str(src.get("period_ending") or ""),
        "filed": str(src.get("file_date") or ""),
        "form": str(src.get("form") or ""),
    }


def _outranks(row: dict[str, Any], other: dict[str, Any]) -> bool:
    """A later quarter wins, then a later filing, then an amendment of that filing."""
    return (str(row["period"]), str(row["filed"]), str(row["form"]).endswith("/A")) > (
        str(other["period"]),
        str(other["filed"]),
        str(other["form"]).endswith("/A"),
    )


def filers_for_latest_quarter(hits: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """One name per filer, kept only for the newest quarter end in the pages."""
    best: dict[int, dict[str, Any]] = {}
    for hit in hits:
        row = parse_search_hit(hit)
        if row is None:
            continue
        old = best.get(int(row["cik"]))
        if old is None or _outranks(row, old):
            best[int(row["cik"])] = row
    if not best:
        return "", []
    # The quarter most filers are on, not simply the newest: from January to
    # mid-February the newest quarter has only its few early filers.
    counts = Counter(str(row["period"]) for row in best.values())
    latest = max(counts, key=lambda period: (counts[period], period))
    filers = [
        {"cik": row["cik"], "name": row["name"]}
        for row in best.values()
        if str(row["period"]) == latest
    ]
    filers.sort(key=lambda row: str(row["name"]).lower())
    return latest, filers


def _drain(
    client: SecClient,
    form: str,
    start: str,
    end: str,
    first: list[dict[str, Any]],
    total: int,
) -> list[dict[str, Any]]:
    rows = list(first)
    offset = len(first)
    while offset < total:
        _, _, page = _search_page(client.get_json(_search_url(form, start, end, offset)))
        if not page:
            break
        rows.extend(page)
        offset += len(page)
    return rows


def _collect_form(client: SecClient, form: str, start: str, end: str) -> list[dict[str, Any]]:
    """Every hit for one form. A result the SEC caps at 10,000 is fetched as two date halves."""
    value, relation, page = _search_page(client.get_json(_search_url(form, start, end, 0)))
    if relation != "eq" or value >= _SEARCH_CAP:
        halves = split_range(start, end)
        if halves is None:
            return _drain(client, form, start, end, page, min(value, _SEARCH_CAP - _PAGE))
        left, right = halves
        return _collect_form(client, form, *left) + _collect_form(client, form, *right)
    return _drain(client, form, start, end, page, value)


def collect_hits(client: SecClient, start: str, end: str) -> list[dict[str, Any]]:
    """13F-HR and 13F-HR/A search hits filed between the two dates, page by page."""
    rows: list[dict[str, Any]] = []
    for form in ("13F-HR", "13F-HR/A"):
        rows.extend(_collect_form(client, form, start, end))
    return rows


def refresh_directory(path: Path, client: SecClient, today: date | None = None) -> int:
    """Replace the stored filer list with every name from the latest quarter's pages."""
    start, end = filing_window(today or date.today())
    period, filers = filers_for_latest_quarter(collect_hits(client, start, end))
    doc = load(path)
    doc["directory"] = {"period": period, "filers": filers}
    save(path, doc)
    return len(filers)


def refresh(
    path: Path,
    client: SecClient,
    companies: list[dict[str, Any]],
    notify_path: Path | None,
) -> tuple[int, int]:
    """Refetch every saved holder. Returns (updated, failed).

    A filing we already stored is left as it is. A new quarter alerts only when
    that holder has a bell.
    """
    with contextlib.suppress(Exception):
        refresh_directory(path, client)
    doc = load(path)
    updated = 0
    failed = 0
    for holder in list(doc["holders"]):
        if not isinstance(holder, dict) or not holder.get("cik"):
            continue
        try:
            fetched = fetch_13f(client, int(holder["cik"]))
        except Exception:
            failed += 1
            continue
        if fetched is None:
            failed += 1
            continue
        filing, positions = fetched
        if filing.get("accession") == holder.get("accession"):
            continue
        attach_listings(positions, _companies_of(companies))
        _store_holder(
            path,
            holder,
            name=str(holder.get("name") or ""),
            cik=int(holder["cik"]),
            filing=filing,
            positions=positions,
            notify_path=notify_path,
        )
        updated += 1
    return updated, failed
