# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""One running InSight per user.

Two servers would drive the one SEDI profile together and overwrite each other's
files, and a second window belongs to the Chrome already open, so a server
started for it stops at once and leaves the window blank. So the first copy holds
a lock for as long as it runs, and a later one opens the first one's address.

The lock is an OS file lock, never "is the port free": the OS drops it on a
crash, and on Windows a port can be shared. The file itself is never deleted,
since two copies could then each lock a different one.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import IO, Any, NamedTuple

from . import __version__, paths
from .storage import _atomic_json

# How long a second copy waits for one that is still starting, or closing.
WAIT_SECONDS = 10.0

# Kept until the process ends, not until main() returns: a fetch's worker
# threads can outlive it, and they still write.
_held: IO[bytes] | None = None


class Running(NamedTuple):
    """The InSight that is already open."""

    url: str
    version: str


def _card() -> Path:
    return paths.local_dir() / "server.json"


def _try_lock() -> IO[bytes] | None:
    """The lock, held until the file is closed, or None when another copy has it."""
    handle = (paths.local_dir() / "instance.lock").open("ab")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        handle.close()
        return None
    return handle


def publish(url: str) -> None:
    """Say where this server is. Readable by this user only."""
    _atomic_json(_card(), {"url": url, "pid": os.getpid(), "version": __version__})


def withdraw() -> None:
    """Stop sending new windows here. Only the copy holding the lock calls this."""
    _card().unlink(missing_ok=True)


def ping(url: str) -> dict[str, Any] | None:
    """What the InSight at `url` says it is, or None when none answers there."""
    try:
        # No proxy: the address is this computer, whatever http_proxy says.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{url}api/ping", timeout=2) as reply:
            answer = json.load(reply)
    except (OSError, ValueError):
        return None
    return answer if isinstance(answer, dict) and answer.get("app") == "insight" else None


def find_running() -> Running | None:
    """The server the card names, if it is the one answering there."""
    try:
        card = json.loads(_card().read_text(encoding="utf-8"))
        url, pid = card["url"], card["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    answer = ping(url) if isinstance(url, str) else None
    # A card left by a crash can name a port something else has taken since.
    if answer is None or answer.get("pid") != pid:
        return None
    return Running(url, str(answer.get("version")))


def claim() -> IO[bytes] | Running | None:
    """The lock when this is the only copy, else the running one.

    None when another copy holds the lock and never answers.
    """
    global _held
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        lock = _try_lock()
        if lock is not None:
            _held = lock
            withdraw()  # one left by a crash
            return lock
        running = find_running()
        if running is not None:
            return running
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)
