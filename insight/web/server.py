# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Runs the app in a background thread, on a port nobody else has."""

from __future__ import annotations

import socket
import sys
import threading
import time

import uvicorn
from starlette.types import ASGIApp

from . import create_app


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # Without this, two programs there can hold one port, so the second
            # would never fall back to a free one.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Only skips the wait after a restart.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


class Server:
    """InSight on `port`, or on a free one when that is busy. This computer only:
    other devices need the encrypted way in, not an open port."""

    def __init__(self, port: int = 0, app: ASGIApp | None = None) -> None:
        self.moved = False  # the usual address belongs to some other program
        try:
            self._sock = _listen(port)
        except OSError:
            self._sock = _listen(0)
            self.moved = True
        self.url = f"http://127.0.0.1:{self._sock.getsockname()[1]}/"
        # One worker: the job state lives in this process's memory.
        self._server = uvicorn.Server(
            uvicorn.Config(
                app or create_app(),
                http="h11",
                ws="none",
                lifespan="off",
                log_config=None,
                access_log=False,
                server_header=False,
                timeout_graceful_shutdown=3,
            )
        )
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._sock]}, daemon=True
        )

    def start(self, timeout: float = 10.0) -> bool:
        """Whether it is answering."""
        self._thread.start()
        deadline = time.monotonic() + timeout
        while not self._server.started and time.monotonic() < deadline:
            if not self._thread.is_alive():
                return False
            time.sleep(0.01)
        return self._server.started

    def wait(self) -> None:
        """Until it stops. In short waits, so Ctrl+C gets through on Windows."""
        while self._thread.is_alive():
            self._thread.join(0.5)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(5)
        self._sock.close()
