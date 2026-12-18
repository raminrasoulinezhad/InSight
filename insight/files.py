# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Writing files: whole or not at all, and readable by this user only.

The app, its threads and the daily scrape write the same folder. A file written
in place can be read half-done, or left that way by a crash.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any


def write_bytes(path: Path, data: bytes) -> None:
    """Replace `path` in one step.

    The temp file sits beside it, so the rename stays on one disk, and its name
    is unique, so two writers never share one. `mkstemp` creates it 0600 and the
    rename keeps that. It reaches the disk before the rename: after a power cut
    the file is the old one or the new one, never an empty one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        _patiently(lambda: os.replace(tmp, path))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _patiently[T](action: Callable[[], T]) -> T:
    """Windows refuses to replace a file being read, and to read one being
    replaced. Either lasts a moment."""
    for _ in range(50 if sys.platform == "win32" else 0):
        try:
            return action()
        except PermissionError:
            time.sleep(0.02)
    return action()


def read_text(path: Path) -> str:
    """A file this app also writes."""
    return _patiently(lambda: path.read_text(encoding="utf-8"))


def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))


def write_json(path: Path, value: object, **dumps: Any) -> None:
    write_text(path, json.dumps(value, **dumps) + "\n")


def append(path: Path, text: str) -> None:
    """Add to a log. A new one is readable by this user only."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as out:
        out.write(text)


def make_private(path: Path) -> None:
    """Take away other users' access to a file or folder from an older version.

    Nothing to do on Windows, where the user's folder already denies it.
    """
    if sys.platform == "win32":
        return
    with contextlib.suppress(OSError):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            path.chmod(mode & 0o700)


if sys.platform == "win32":
    import msvcrt

    def _lock(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def try_lock(path: Path) -> IO[bytes] | None:
    """A lock held until the file is closed, or None when another process has it.

    The OS drops it when its holder ends, however that happens, so there is no
    stale lock to detect. The file is never deleted: two processes could then
    each lock a different one.
    """
    handle = path.open("ab")
    try:
        _lock(handle)
    except (BlockingIOError, PermissionError):
        handle.close()
        return None
    return handle
