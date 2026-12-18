# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""What every request passes before a route sees it, and every reply after."""

from __future__ import annotations

import asyncio
import urllib.parse

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import auth
from . import peer
from .access import COOKIE
from .replies import reply

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# The largest real body is a company's note.
MAX_BODY = 1_000_000
_BODY_SECONDS = 10.0  # from this computer it arrives at once

_READS = frozenset({"GET", "HEAD"})

# What a browser without a session may ask for. Everything else needs one, so a
# new route is closed until it is named here.
_OPEN = frozenset(
    {
        "/", "/index.html", "/icon.png", "/favicon.ico", "/favicon.png",
        "/api/ping", "/api/login", "/api/ticket",
    }
)  # fmt: skip

# Only the app's own files run. Styles may be inline, because bar widths are;
# scripts may not, so text that slips into the page as HTML still runs nothing.
_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "manifest-src 'self'",
        "frame-src https://s.tradingview.com",  # the Chart tab
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    )
)

_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    # No other site may frame this app and steer clicks inside it.
    "X-Frame-Options": "DENY",
    # Nor load any part of it, which would tell the site that InSight is running.
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class Guard:
    """Wraps the whole app, so a new route is covered without doing anything."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                reply_headers = MutableHeaders(scope=message)
                reply_headers.update(_HEADERS)
                # A saved SEDI page brings its own, stricter one.
                reply_headers.setdefault("Content-Security-Policy", _POLICY)
            await send(message)

        headers = Headers(scope=scope)
        refusal: Response | None = None
        body: bytes | None = b""
        if (
            _from_another_user(scope)
            or _foreign(headers)
            or (scope["method"] not in _READS and _unmarked(headers))
        ):
            refusal = PlainTextResponse("forbidden", 403)
        elif not _open_to_all(scope["path"]) and not _signed_in(scope):
            refusal = reply(401, ok=False, msg="Sign in first.")
        else:
            try:
                body = await asyncio.wait_for(_read(headers, receive), _BODY_SECONDS)
                if body is None:
                    refusal = reply(413, ok=False, msg="That is too large to save.")
            except TimeoutError:
                refusal = reply(408, ok=False, msg="The request never finished.")
        if refusal is not None:
            await refusal(scope, receive, send_with_headers)
            return

        async def replay() -> Message:
            nonlocal body
            if body is None:  # read once already; what is left is the client leaving
                return await receive()
            message = {"type": "http.request", "body": body, "more_body": False}
            body = None
            return message

        try:
            await self._app(scope, replay, send_with_headers)
        except Exception:
            # Already logged and answered by the error handler, which re-raises
            # for the server to log again, unredacted.
            if not started:
                raise


def _foreign(headers: Headers) -> bool:
    """Whether another website made this request through the browser.

    Any page can POST to 127.0.0.1, so without this a site could point the
    alerts at its own ntfy topic or move the records folder. The Host check
    stops DNS rebinding (a site's name pointed at this machine) reading data.
    """
    host_header = headers.get("host") or ""
    try:
        host = urllib.parse.urlsplit("//" + host_header).hostname or ""
    except ValueError:
        return True
    # A page elsewhere, also one another program serves on this computer, may link
    # here but not load anything.
    if headers.get("sec-fetch-site") in ("same-site", "cross-site") and (
        headers.get("sec-fetch-mode") != "navigate"
    ):
        return True
    origin = headers.get("origin")
    return host not in _LOCAL_HOSTS or (origin is not None and origin != f"http://{host_header}")


def _unmarked(headers: Headers) -> bool:
    """A change that does not say where it came from. A browser always sends
    Origin with one; a script says X-InSight, which another site cannot."""
    return headers.get("origin") is None and headers.get("x-insight") != "1"


def _open_to_all(path: str) -> bool:
    return path in _OPEN or path.startswith(("/css/", "/js/"))


def _signed_in(scope: Scope) -> bool:
    request = Request(scope)
    cookie = request.cookies.get(COOKIE, "")
    # Opened as a page of its own, where nothing can add the key. Public filings.
    if scope["path"] == "/api/sedi-page":
        return auth.known(cookie)
    asking = "x-insight-poll" not in request.headers
    return auth.valid(cookie, request.headers.get("x-insight-key", ""), using=asking)


def _from_another_user(scope: Scope) -> bool:
    return bool(peer.is_someone_else(tuple(scope["client"]), tuple(scope["server"])))


async def _read(headers: Headers, receive: Receive) -> bytes | None:
    """The whole body, or None when it is over the limit."""
    if int(headers.get("content-length") or 0) > MAX_BODY:
        return None
    body = b""
    while True:
        message = await receive()
        body += bytes(message.get("body", b""))
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return body
