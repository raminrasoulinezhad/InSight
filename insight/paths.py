# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Where InSight keeps its user data — resolved per-OS so the app works when
installed globally (via `uv tool install`) with the source repo deleted.

By default everything lives under one app folder so it is easy to find and delete:

    Windows   %LOCALAPPDATA%\\InSight
    macOS     ~/Library/Application Support/InSight
    Linux     ${XDG_DATA_HOME:-~/.local/share}/InSight

That folder holds the editable watchlist (companies.json, seeded from the
packaged default on first run), the dated scrape output (data/), and the
dedicated Chrome profile for --window mode.

Records can be pointed at another folder (Settings, or storage.json in the
per-OS folder). The pointer stays in the per-OS folder, so the app can still
find its data when the chosen folder is a synced directory. Browser profiles
stay in the per-OS folder: a sync client rewriting a live Chromium profile
corrupts it. AI keys typed in Settings stay there too (`ai.json`): a secret
does not belong in a folder that gets synced or backed up with the records.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from importlib import resources
from pathlib import Path
from typing import Any

from . import files

_APP = "InSight"

# Copied when records are pointed at another folder. Browser profiles are not
# in this list; see LOCAL_NAMES.
RECORD_NAMES: tuple[str, ...] = (
    "companies.json",
    "delisted.json",
    "notes.json",
    "notes-replaced.jsonl",
    "nicknames.json",
    "settings.json",
    "sedi_history.json",
    "insider_finds.json",
    "interviews.json",
    "stakes.json",
    "notify.json",
    "notifications.log",
    "llm_usage.json",
    "token_usage.json",
    "data",
    "cache",
    "sedi-pages",
)

# Machine-local. Never copied into a folder the user picked.
LOCAL_NAMES: tuple[str, ...] = (
    "chrome-profile",
    "sedi-profile",
    "sedi-debug",
    "storage.json",
    "storage.lock",
    "instance.lock",
    "server.json",
    "insight.log",
    "insight.log.1",
    "ai.json",
    "notify-secrets.json",
    "secrets.enc",
    "vault-key.json",
    "vault.lock",
)


def local_dir() -> Path:
    """The per-OS application folder (created on demand).

    Always this machine. Holds the pointer to the records folder, the browser
    profiles, and SEDI debug pages. It is not the records folder once the user
    has chosen another path.
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        root = Path(base) / _APP
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / _APP
    else:
        base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
        root = Path(base) / _APP
    root.mkdir(parents=True, exist_ok=True)
    files.make_private(root)  # nobody else on this computer, whatever is inside
    return root


def backup_root() -> Path:
    """Where a move keeps its safety copy.

    A sibling of the per-OS folder, so it is neither inside the records nor
    inside a synced directory the user picked. The copy is kept after the move.
    """
    return local_dir().parent / f"{_APP}-backups"


def storage_file() -> Path:
    """The pointer to the records folder. Stays in the per-OS folder."""
    return local_dir() / "storage.json"


def ai_file() -> Path:
    """Which AI keys are on, and any key typed in Settings.

    Stays in the per-OS folder. A key is a secret, so it is not copied into a
    folder the user picked for their records, and it is not backed up with them.
    """
    return local_dir() / "ai.json"


def read_storage_root() -> Path | None:
    """The chosen records folder, or None when records stay on this computer.

    A missing, unreadable, or non-absolute value means "not set". It does not
    invent a path, and it does not create the chosen folder.
    """
    try:
        text = files.read_text(storage_file())
    except OSError:
        return None
    try:
        raw: object = json.loads(text)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    value = raw.get("path")
    if not isinstance(value, str) or not value.strip():
        return None
    root = Path(value)
    if not root.is_absolute():
        return None
    return root


def app_dir() -> Path:
    """Where records are read and written.

    The per-OS folder, unless storage.json names another one. A named folder
    that is not there is returned as-is and not created: creating it would
    look like an empty install and hide a folder the sync client has not
    mounted yet.
    """
    chosen = read_storage_root()
    if chosen is not None:
        return chosen
    return local_dir()


def _record_dir(name: str) -> Path:
    """A directory under the records folder. Created only when that folder exists."""
    root = app_dir()
    path = root / name
    if root.is_dir():
        path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    """Where dated scrape output (insider_YYYY-MM-DD.json) and the consolidated
    store.json are written."""
    return _record_dir("data")


def config_file() -> Path:
    """The editable watchlist. Seeded from the packaged default on first run.

    Seeding happens only for the per-OS folder. A chosen folder with no
    watchlist yet is left alone, so a missing sync directory cannot be filled
    with the sample list.
    """
    cfg = app_dir() / "companies.json"
    if cfg.exists() or read_storage_root() is not None or not app_dir().is_dir():
        return cfg
    default = resources.files("insight").joinpath("companies.default.json")
    files.write_text(cfg, default.read_text(encoding="utf-8"))
    return cfg


def settings_file() -> Path:
    """App preferences (currently the chosen theme) — a small JSON object.

    Kept apart from notify.json so a display toggle never shares a file with
    SMTP credentials.
    """
    return app_dir() / "settings.json"


def nicknames_file() -> Path:
    """Names the user knows an insider by ("Eric Sprott" for 2176423 Ontario Ltd),
    keyed by the insider's filed name in upper case. User-authored, like notes."""
    return app_dir() / "nicknames.json"


def notes_file() -> Path:
    """Free-text notes the user keeps per company (your own research, thesis,
    reminders) — a JSON object keyed "EXCH:TICKER" -> note text.

    Purely user-authored, never touched by the scraper, so it lives beside the
    watchlist in the per-user app folder rather than in the data snapshots.
    """
    return app_dir() / "notes.json"


def sedi_history_file() -> Path:
    """Per company, the SEDI date its full history was last fetched up to, so a
    later fetch only asks for what came after (see SediScraper.fetch)."""
    return app_dir() / "sedi_history.json"


def insider_finds_file() -> Path:
    """What each followed insider was last found trading on SEDI, company by
    company, so the app can suggest companies to add. Rebuilt by every search;
    kept beside the watchlist because it is about the user's choices."""
    return app_dir() / "insider_finds.json"


def stakes_file() -> Path:
    """Quarter-end holdings of the filers the user added (SEC Form 13F).

    A holder is a firm or a person, the same two kinds as an insider. The file
    is the latest report for each one, not a trade blotter, so it lives beside
    the watchlist rather than in the daily snapshots.
    """
    return app_dir() / "stakes.json"


def interviews_file() -> Path:
    """Interviews the user has run, with what was extracted from each.

    Keyed by video id. Kept beside the watchlist rather than in the data
    snapshots: it is user-curated input, not collected market data, and it must
    survive `--prune-snapshots`.
    """
    return app_dir() / "interviews.json"


def notify_file() -> Path:
    """Notification settings + alarms (email/ntfy config, watched companies/people).

    Holds an SMTP app password in plaintext, so it stays in the per-user app
    folder — never the repo. A JSON object: {email, ntfy, alarms}.
    """
    return app_dir() / "notify.json"


def cache_dir() -> Path:
    """Per-company scrape cache (one JSON per issuer) used to avoid re-fetching
    data that is still fresh."""
    return _record_dir("cache")


def chrome_profile_dir() -> Path:
    """Dedicated Chrome profile for the --window app so it never disturbs the
    user's main browser. Stays on this computer even when records live elsewhere."""
    p = local_dir() / "chrome-profile"
    p.mkdir(parents=True, exist_ok=True)
    return p


def sedi_pages_dir() -> Path:
    """Saved SEDI report HTML, one file per company (EXCH_TICKER.html).

    SEDI's ITD report has no stable per-company URL (it's a form/POST wizard
    behind a bot wall), so the scraper snapshots the rendered report page here as
    it scrapes. The app serves these locally (via /api/sedi-page) so the user can
    open the official SEDI report for a company without re-driving the wizard.
    """
    return _record_dir("sedi-pages")


def sedi_page_filename(exchange: str, ticker: str) -> str:
    """Filename for a company's saved SEDI report snapshot: 'EXCH_TICKER.html',
    sanitized to a single safe path segment (no separators / traversal). Shared
    by the scraper (writing) and the app (reading) so they never diverge."""
    key = f"{(exchange or '').upper()}_{(ticker or '').upper()}"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".html"


def sedi_profile_dir() -> Path:
    """Dedicated, persistent browser profile for the SEDI scraper.

    SEDI (sedi.ca) sits behind a ShieldSquare bot wall. Running headful with a
    persistent profile lets a solved challenge / session cookie survive between
    runs, so the CAPTCHA only has to be cleared occasionally rather than every
    scrape. Kept separate from the --window app profile to avoid collisions.
    """
    p = local_dir() / "sedi-profile"
    p.mkdir(parents=True, exist_ok=True)
    return p


def sedi_debug_dir() -> Path:
    """Pages saved when SEDI's check does not clear. Stays on this computer:
    they are diagnostics, and they are large."""
    p = local_dir() / "sedi-debug"
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_json(path: Path) -> Any:
    """A saved JSON file, or None when it is missing or does not parse.

    A file that does not parse (a sync conflict, a hand edit) is moved aside to
    `<name>.unreadable-<time>` rather than read as empty: every caller saves its
    file back after a change, and an empty read would write over the only copy.
    For the same reason a file that is there but cannot be opened raises.
    """
    try:
        text = files.read_text(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    try:
        return json.loads(text)
    except ValueError:
        path.replace(path.with_name(f"{path.name}.unreadable-{time.strftime('%Y%m%dT%H%M%S')}"))
        return None
