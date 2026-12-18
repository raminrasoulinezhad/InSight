# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""Write a file that holds secrets or portfolio data: owner-only and atomic."""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path


def write_private(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data``, never exposing or tearing the file.

    * **Owner-only from the first byte.** ``mkstemp`` creates the file 0600;
      writing first and ``chmod``-ing after left it world-readable meanwhile.
    * **Atomic.** The data goes to a sibling temp file, is flushed to disk, and
      is renamed over ``path`` in one step, so a crash mid-write leaves the old
      file intact. That matters most for Questrade's single-use refresh token:
      a torn token file means generating a new token by hand.

    The parent directory is created if needed and kept owner-only (0700).
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
