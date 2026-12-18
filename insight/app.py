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
import sys
import threading
import webbrowser

from . import __version__, ai, files, instance, notify, paths, storage, vault, window
from .web.server import Server


def _open_running(running: instance.Running, args: argparse.Namespace) -> int:
    """Show the InSight that is already open, instead of starting another."""
    print(f"InSight is already running at {running.url}")
    if args.no_browser:
        return 0
    # The page turns this into "InSight was updated. Restart to finish."
    url = running.url if running.version == __version__ else f"{running.url}?updated=1"
    chrome = window.find_chrome() if args.window else None
    if chrome:
        window.open_app_window(chrome, url)
    else:
        webbrowser.open(url)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="InSight insider-transaction app.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--window",
        action="store_true",
        help="open as a standalone desktop window (chromeless); closing the last window quits "
        "the app, also for a browser tab using it",
    )
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    # Before anything reads or writes records: a second copy must not.
    claimed = instance.claim()
    if claimed is None:
        print(
            "InSight is already running but not answering. Close it (or end its process), "
            "then try again.",
            file=sys.stderr,
        )
        return 1
    if isinstance(claimed, instance.Running):
        return _open_running(claimed, args)
    try:
        return _serve(args)
    finally:
        instance.withdraw()


def _serve(args: argparse.Namespace) -> int:
    """Run the server until its window closes or Ctrl+C. The caller holds the lock."""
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
    # Files from before 0.5 could be read by other users of this computer.
    for name in paths.RECORD_NAMES:
        files.make_private(paths.app_dir() / name)
    # Versions before 0.5 kept these in plain text. Left there, and still used,
    # when there is nowhere to put the encryption key.
    try:
        if notify.move_password_out(paths.notify_file()) | ai.move_keys_out():
            print("Encrypted the saved passwords and keys.")
    except vault.VaultLocked as exc:
        print(exc, file=sys.stderr)

    server = Server(args.host, args.port)
    if not server.start():
        print("Server did not come up in time.", file=sys.stderr)
        return 1
    instance.publish(server.url)
    print(f"InSight app serving at {server.url}")

    chrome = window.find_chrome() if args.window else None
    if args.window and not chrome:
        print(
            "No Chrome/Chromium found for --window mode; falling back to the default browser.",
            file=sys.stderr,
        )
    try:
        if chrome:
            # A real application window, which owns the server: when the last one
            # closes, the server stops and we exit.
            proc = window.open_app_window(chrome, server.url)
            try:
                window.wait_for_windows(proc)
            except KeyboardInterrupt:
                proc.terminate()
            print("Window closed — shutting down.")
        else:
            print("Press Ctrl+C to stop.")
            if not args.no_browser:
                threading.Timer(0.5, lambda: webbrowser.open(server.url)).start()
            server.wait()
    except KeyboardInterrupt:
        print("\nShutting down.")
    # First, so a launch from here on waits for this copy to end and starts its
    # own server, rather than opening a window on this one.
    instance.withdraw()
    server.stop()
    if chrome:
        # The browser has exited, so its caches are safe to drop. Doing it here
        # keeps the profile self-managing: nobody has to discover a cleanup
        # command for disk they never knew was being used.
        window.prune_window_profile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
