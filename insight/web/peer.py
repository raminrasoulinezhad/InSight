# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Whether a connection comes from another user of this computer.

The address 127.0.0.1 is shared by everyone logged in here. On Linux the kernel
says who owns each connection, so another user is refused before anything else is
looked at. Elsewhere sessions and the passphrase are what keep them out.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
from pathlib import Path

_TABLES = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))


def _as_listed(address: tuple[str, int]) -> set[str]:
    """`address` the way the two tables write it, IPv4 and IPv4 inside IPv6."""
    number = struct.unpack("=I", socket.inet_aton(address[0]))[0]
    mapped = struct.unpack("=I", b"\x00\x00\xff\xff")[0]
    end = f"{number:08X}:{address[1]:04X}"
    return {end, f"{0:016X}{mapped:08X}{end}"}


def is_someone_else(client: tuple[str, int], server: tuple[str, int]) -> bool:
    """True when `client` belongs to another user, or is in neither table."""
    if sys.platform == "win32" or not _TABLES[0].exists():
        return False
    theirs, ours = _as_listed(client), _as_listed(server)
    for table in _TABLES:
        try:
            lines = table.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            column = line.split()
            if column[1] in theirs and column[2] in ours:
                return column[7] != str(os.getuid())
    return True
