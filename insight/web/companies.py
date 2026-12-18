# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Companies tab: its data, the watchlist, notes and saved SEDI pages."""

from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import HTMLResponse, JSONResponse, Response

from .. import errors, interview_jobs, issuers, notes, paths
from ..aggregate import load_view
from .replies import Fields, Form, reply

router = APIRouter()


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


def positive(text: str) -> int | None:
    """A window like `days=14`; anything else means the whole history."""
    return int(text) if text.isdigit() and int(text) > 0 else None


@router.get("/api/data")
def data(months: str = "", days: str = "") -> JSONResponse:
    view = load_view(
        paths.data_dir(), paths.config_file(), months=positive(months), days=positive(days)
    )
    return reply(**{**view, "sedi_pages": _sedi_page_keys()})


@router.get("/api/sedi-page")
def sedi_page(exchange: str = "", ticker: str = "") -> Response:
    body = _read_sedi_page(exchange, ticker)
    if body is None:
        return HTMLResponse(
            "<h2>No saved SEDI page for this company yet</h2>"
            "<p>Use “⛏ Fetch from SEDI” to snapshot it, then try again.</p>",
            404,
        )
    # Third-party HTML served from this origin: shown, but its scripts cannot
    # run as InSight and call the API.
    return HTMLResponse(body, headers={"Content-Security-Policy": "sandbox"})


@router.get("/api/search")
def search(q: str = "") -> JSONResponse:
    try:
        return reply(query=q, candidates=issuers.search_issuers(q))
    except Exception as e:
        return reply(502, error=f"resolver failed: {errors.report(e)}")


@router.post("/api/watchlist")
def add_company(candidate: Fields) -> JSONResponse:
    added, msg = issuers.add_to_watchlist(paths.config_file(), candidate)
    return reply(200 if added else 409, added=added, msg=msg)


@router.delete("/api/watchlist")
def remove_company(exchange: str = "", ticker: str = "") -> JSONResponse:
    removed, msg = issuers.remove_from_watchlist(paths.config_file(), exchange, ticker)
    return reply(200 if removed else 404, removed=removed, msg=msg)


@router.get("/api/notes")
def all_notes() -> JSONResponse:
    return reply(notes=notes.load_notes(paths.notes_file()))


class Note(Form):
    exchange: str = ""
    ticker: str = ""
    text: str = ""
    previous: str | None = None


@router.post("/api/notes")
def save_note(note: Note) -> JSONResponse:
    saved, msg = notes.save_note(
        paths.notes_file(), note.exchange, note.ticker, note.text, note.previous
    )
    return reply(200 if saved else 400, saved=saved, msg=msg)


class NoteToShorten(Form):
    exchange: str = ""
    ticker: str = ""
    name: str = ""
    text: str | None = None


@router.post("/api/notes/summarize")
def summarize_note(note: NoteToShorten) -> JSONResponse:
    key = notes.note_key(note.exchange, note.ticker)
    ok, out = interview_jobs.summarize_note(key, note.name or key, note.text)
    return reply(ok=ok, **out)
