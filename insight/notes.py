# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Per-company user notes — your own research kept next to the data.

A note is free text the user writes about one company ("why I'm watching this",
a thesis, a reminder to check the next filing). The UI writes it as a bullet
list, but nothing here parses or validates that: notes are stored verbatim so
the storage format never constrains how the UI chooses to render them.

State is a single JSON object keyed "EXCH:TICKER" (see paths.notes_file()),
living beside the watchlist rather than in the data snapshots — it is
user-authored and must survive any amount of re-scraping. Writes are atomic
(temp file + replace) so an interrupted save can't truncate existing notes, and
saving an empty note deletes the key rather than leaving a blank entry behind.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

from .paths import read_json

# Generous, but bounded: notes are a scratchpad, not a document store. A runaway
# paste would otherwise be re-sent with every view load.
MAX_NOTE_CHARS = 20_000

# Saving a note is read-modify-write, and the app serves requests on a thread
# pool, so two notes saved at once could otherwise each write a file built from
# the state before the other's change — silently dropping one of them.
_WRITE_LOCK = threading.Lock()


def note_key(exchange: str, ticker: str) -> str:
    """Identity of a company note — matches aggregate's company keying."""
    return f"{(exchange or '').strip().upper()}:{(ticker or '').strip().upper()}"


def load_notes(path: Path) -> dict[str, str]:
    """All notes as {"EXCH:TICKER": text}; empty when unset or unreadable.

    A corrupt file yields {} rather than raising — a broken notes file must
    never stop the app from serving data.
    """
    raw = read_json(path)
    if not isinstance(raw, dict):
        return {}
    return {str(k).upper(): str(v) for k, v in raw.items() if isinstance(v, str) and str(v).strip()}


def _write_notes(path: Path, notes: dict[str, str]) -> None:
    """Atomically replace the notes file (unique temp in the same dir, then rename).

    The temp name is unique per write: a shared fixed name would let two
    concurrent writers interleave into the same file before either renamed it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(notes, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)  # never leave a stray temp behind
        raise


def save_note(
    path: Path, exchange: str, ticker: str, text: str, previous: str | None = None
) -> tuple[bool, str]:
    """Set (or clear) one company's note. Returns (saved, message).

    Blank text removes the entry, so clearing a note in the UI leaves no
    residue. Text longer than MAX_NOTE_CHARS is rejected rather than silently
    truncated — losing the tail of someone's own writing is worse than an error.

    `previous` is the note the user was looking at when they chose to replace it
    (tidying, summarising). The save is refused if the note has changed since,
    say an interview added bullets, and the replaced text is first appended to
    `notes-replaced.jsonl` beside the notes: a summary drops bullets for good.
    """
    key = note_key(exchange, ticker)
    if key == ":":
        return False, "A note needs a company (exchange and ticker)."
    if len(text) > MAX_NOTE_CHARS:
        return False, f"Note is too long ({len(text)} chars; limit {MAX_NOTE_CHARS})."

    body = text.strip()
    with _WRITE_LOCK:  # read-modify-write must be atomic against other requests
        notes = load_notes(path)
        if previous is not None:
            if notes.get(key, "") != previous.strip():
                return False, "This note changed since you opened it. Look again first."
            _keep_replaced(path, key, notes.get(key, ""))
        if body:
            notes[key] = body
        else:
            notes.pop(key, None)
        _write_notes(path, notes)
    return True, "Saved." if body else "Note cleared."


def replaced_file(path: Path) -> Path:
    return path.with_name("notes-replaced.jsonl")


def _keep_replaced(path: Path, key: str, text: str) -> None:
    """Append a note about to be replaced, so a regretted summary can be undone by hand."""
    if not text:
        return
    line = {"time": datetime.now(UTC).isoformat(timespec="seconds"), "key": key, "text": text}
    with replaced_file(path).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")


MAX_NICKNAME_CHARS = 100


def nickname_key(name: str) -> str:
    """An insider's filed name, compared without case or doubled spaces."""
    return " ".join((name or "").split()).upper()


def save_nickname(path: Path, name: str, nickname: str) -> tuple[bool, str]:
    """Set (or, blank, clear) the name the user knows an insider by.

    Stored in its own file through the same lock and atomic write as notes:
    the insider's filed name stays the key everywhere, the nickname is only shown.
    """
    key, nick = nickname_key(name), " ".join((nickname or "").split())
    if not key:
        return False, "A nickname needs an insider."
    if len(nick) > MAX_NICKNAME_CHARS:
        return False, f"Nickname is too long ({len(nick)} chars; limit {MAX_NICKNAME_CHARS})."
    with _WRITE_LOCK:
        names = load_notes(path)
        if nick:
            names[key] = nick
        else:
            names.pop(key, None)
        _write_notes(path, names)
    return True, "Saved." if nick else "Nickname cleared."
