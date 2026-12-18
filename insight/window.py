# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The app window: finding a Chrome, opening it, and tidying its profile.

A dedicated Chrome profile (its lifetime controls the server) so the window runs
as its own browser process and never disturbs the user's main browser.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import files, paths, profiles


def playwright_cache() -> Path:
    """Where Playwright downloads its browsers, per OS."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        return Path(base) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def find_chrome() -> str | None:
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
    cache = playwright_cache()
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


def doorway(url: str) -> str:
    """What to start a browser with, for an address that signs it in.

    Everyone on a Mac can read the command line of every program, so there the
    address goes through a file only this user can read. Linux connections are
    checked by user instead (web/peer.py), because a sandboxed browser may not be
    allowed to read the file; Windows shows command lines to their own user only.
    """
    if sys.platform != "darwin":
        return url
    page = paths.local_dir() / "open.html"
    script = f"<script>location.replace({json.dumps(url)})</script>"
    files.write_text(page, f'<!DOCTYPE html><meta charset="utf-8">{script}')
    return page.as_uri()


def open_app_window(chrome: str, url: str) -> subprocess.Popen[bytes]:
    """Open `url` as a chromeless desktop window and return the process."""
    profile = paths.chrome_profile_dir()
    cmd = [
        chrome,
        f"--app={doorway(url)}",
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


def wait_for_windows(proc: subprocess.Popen[bytes]) -> None:
    """Until every app window is closed.

    Windows share one Chrome. When one is already open (it outlived a crash),
    the process just started hands its window over and exits at once, so its
    exit alone does not mean the window is gone.
    """
    # In short waits: a signal that arrives just before one long wait goes unnoticed.
    while proc.poll() is None:
        time.sleep(0.5)
    while profiles.in_use(paths.chrome_profile_dir()):
        time.sleep(0.5)


def prune_window_profile() -> None:
    """Drop the app window's browser caches. Best-effort — never fails an exit."""
    try:
        removed, freed = profiles.prune_profile(paths.chrome_profile_dir())
        if freed > 1_000_000:
            print(f"Reclaimed {freed / 1e6:.0f} MB of browser cache ({len(removed)} entries).")
    except Exception as e:
        print(f"Browser-cache cleanup skipped: {type(e).__name__}: {e}", file=sys.stderr)
