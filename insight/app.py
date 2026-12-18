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
    insight                 # serve on a free port of 127.0.0.1 + open browser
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
import getpass
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from . import __version__, auth, errors, files, instance, paths, storage, vault, window
from .portfolio import import_old, service
from .web.server import Server


def _open_running(running: instance.Running, args: argparse.Namespace) -> int:
    """Show the InSight that is already open, instead of starting another."""
    print(f"InSight is already running at {running.url}")
    url = running.entry()
    if args.no_browser:
        print(f"Open it once, within {auth.TICKET_SECONDS} seconds: {url}")
        return 0
    if running.version != __version__:
        # The page turns this into "InSight was updated. Restart to finish."
        url += ("&" if "?" in url else "?") + "updated=1"
    chrome = window.find_chrome() if args.window else None
    if chrome:
        window.open_app_window(chrome, url)
    else:
        webbrowser.open(window.doorway(url))
    return 0


def _recover(new_passphrase: bool) -> int:
    """In a terminal, because it must work when the app does not let you in."""
    try:
        if vault.is_wrapped() or not new_passphrase:
            typed = getpass.getpass("Recovery key: ")
            vault.restore(typed)
            print("The saved passwords and keys can be opened again.")
        if new_passphrase or vault.is_wrapped():
            first = getpass.getpass("New passphrase: ")
            if getpass.getpass("Again: ") != first:
                raise errors.UserError("Those are not the same.")
            auth.save_passphrase(first)
            print("Passphrase saved. Open windows have to sign in again.")
    except errors.UserError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _import_moneytor(folder: Path) -> int:
    """In a terminal, with InSight closed: a refresh in it could use a token meanwhile."""
    try:
        folder = folder.expanduser().resolve()
        print("Found in MoneyTor: " + ", ".join(import_old.read(folder).summary()) + ".")
        print(
            "This copies what InSight does not have yet into its encrypted store. MoneyTor's\n"
            "files stay as they are. Afterwards refresh only in InSight: a Questrade token\n"
            "works once, so the first refresh here ends MoneyTor's."
        )
        if input("Is MoneyTor closed, and shall I copy them? Type yes: ").strip().lower() != "yes":
            print("Nothing was copied.")
            return 1
        # Read again: MoneyTor may have been open, and used a token, until now.
        added, left_out = import_old.bring_in(import_old.read(folder))
        print(f"Done. People added: {added}.")
        if left_out:
            print(
                f"Broker sessions not copied: {left_out}. InSight has its own, or another login "
                "for that person."
            )
    except errors.UserError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="InSight insider-transaction app.")
    ap.add_argument(
        "--port",
        type=int,
        default=0,
        help="always use this port. Without it each start takes a new one, which is safer: a page "
        "another program once served on a port can stay in the browser and read what comes there",
    )
    ap.add_argument(
        "--window",
        action="store_true",
        help="open as a standalone desktop window (chromeless); closing the last window quits "
        "the app, also for a browser tab using it",
    )
    ap.add_argument("--no-browser", action="store_true", help="print a one-time link instead")
    ap.add_argument(
        "--reset-passphrase", action="store_true", help="set a new passphrase, then exit"
    )
    ap.add_argument(
        "--recovery-key",
        action="store_true",
        help="enter the recovery key when this computer's keychain has lost its copy, then exit",
    )
    ap.add_argument(
        "--import-moneytor",
        type=Path,
        metavar="FOLDER",
        help="copy the logins and balances of the MoneyTor in FOLDER, then exit",
    )
    args = ap.parse_args(argv)
    if args.reset_passphrase or args.recovery_key:
        return _recover(args.reset_passphrase)

    # Before anything reads or writes records: a second copy must not.
    claimed = instance.claim()
    if claimed is None:
        print(
            "InSight is already running but not answering. If you just closed it, it may be "
            "finishing a broker sign-in: wait two minutes before you end its process.",
            file=sys.stderr,
        )
        return 1
    if args.import_moneytor:
        if isinstance(claimed, instance.Running):
            print("Close InSight first, then run this again.", file=sys.stderr)
            return 1
        return _import_moneytor(args.import_moneytor)
    if isinstance(claimed, instance.Running):
        return _open_running(claimed, args)
    # Logging out, `kill` and closing the terminal close it like Ctrl+C, so that a
    # broker login under way can save its new token.
    closing: dict[str, Any] = {
        "SIGINT": _close,
        "SIGTERM": _close,
    }
    if signal.getsignal(getattr(signal, "SIGHUP", signal.SIGTERM)) != signal.SIG_IGN:
        closing["SIGHUP"] = _terminal_gone  # not under `nohup`, which says to go on
    before = _on_signals(closing)
    try:
        return _serve(args)
    finally:
        instance.withdraw()
        _on_signals(before)


def _on_signals(actions: dict[str, Any]) -> dict[str, Any]:
    """Set what each signal does, where there is one. Returns what they did before."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    return {
        name: signal.signal(getattr(signal, name), action)
        for name, action in actions.items()
        if hasattr(signal, name)
    }


def _close(*_: object) -> None:
    # Once is enough, and logging out can send two together: a second one would stop
    # the closing before a broker login is saved.
    _on_signals(dict.fromkeys(("SIGINT", "SIGTERM", "SIGHUP"), signal.SIG_IGN))
    raise KeyboardInterrupt


def _terminal_gone(*_: object) -> None:
    sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115
    _close()


def _say(text: str) -> None:
    """While closing. Nobody may be listening any more, and that must not stop it."""
    with contextlib.suppress(OSError):
        print(text, flush=True)


def _encrypt_old_secrets() -> None:
    """Versions before 0.5 kept these in plain text. Left there, and still used, when
    there is nowhere to put the encryption key."""
    try:
        if vault.move_old_secrets():
            print("Encrypted the saved passwords and keys.")
    except vault.VaultLocked as exc:
        print(exc, file=sys.stderr)


def _serve(args: argparse.Namespace) -> int:
    """Run the server until its window closes or Ctrl+C. The caller holds the lock."""
    # Before an unfinished move copies the old passwords anywhere else. One that has
    # already been checked must find the files as they were.
    if not storage.is_checked():
        _encrypt_old_secrets()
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
    _encrypt_old_secrets()

    server = Server(args.port)
    if not server.start():
        print("Server did not come up in time.", file=sys.stderr)
        return 1
    instance.publish(server.url)
    print(f"InSight app serving at {server.url}")

    def entry(seconds: float = auth.TICKET_SECONDS) -> str:
        return f"{server.url}?ticket={auth.new_ticket(seconds)}"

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
            proc = window.open_app_window(chrome, entry())
            try:
                window.wait_for_windows(proc)
            except KeyboardInterrupt:
                proc.terminate()
            _say("Window closed — shutting down.")
        else:
            print("Press Ctrl+C to stop.")
            if args.no_browser:
                minutes = auth.PRINTED_TICKET_SECONDS // 60
                print(
                    f"Open it once, within {minutes} minutes: {entry(auth.PRINTED_TICKET_SECONDS)}",
                    flush=True,
                )
            else:
                threading.Timer(0.5, lambda: webbrowser.open(window.doorway(entry()))).start()
            server.wait()
    except KeyboardInterrupt:
        _say("\nShutting down.")
    # Also when no signal started it.
    _on_signals(dict.fromkeys(("SIGINT", "SIGTERM", "SIGHUP"), signal.SIG_IGN))
    # First, so a launch from here on waits for this copy to end and starts its
    # own server, rather than opening a window on this one.
    instance.withdraw()
    server.stop()
    service.live.stop()
    if chrome:
        # The browser has exited, so its caches are safe to drop. Doing it here
        # keeps the profile self-managing: nobody has to discover a cleanup
        # command for disk they never knew was being used.
        window.prune_window_profile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
