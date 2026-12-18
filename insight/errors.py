# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What the page is told when something breaks, and what the log keeps.

An exception's own text can carry a path, an address or a credential, so it goes
to `insight.log` in the per-OS folder (readable by this user only) and the page
gets the kind of error and a short id to look it up by.
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
import traceback

from . import paths

_lock = threading.Lock()
_MAX_BYTES = 1_000_000


class UserError(ValueError):
    """A refusal whose message is written for the person, and safe to show."""


def _append(text: str) -> None:
    log = paths.local_dir() / "insight.log"
    with _lock:
        if log.exists() and log.stat().st_size > _MAX_BYTES:
            os.replace(log, log.with_name("insight.log.1"))
        fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as out:
            out.write(text)


def report(exc: BaseException) -> str:
    """Log `exc` and return what the page may say about it."""
    if isinstance(exc, UserError):
        return str(exc)
    ref = secrets.token_hex(3)
    detail = "".join(traceback.format_exception(exc))
    print(f"[error {ref}]\n{detail}", file=sys.stderr)
    try:
        _append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} error {ref}\n{detail}\n")
    except OSError:
        return type(exc).__name__  # a full disk must not hide the first error
    return f"{type(exc).__name__} (error {ref}, details in insight.log)"
