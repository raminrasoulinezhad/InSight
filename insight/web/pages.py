# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The page itself, its icon, and which InSight this is."""

from __future__ import annotations

import os
from importlib import resources

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

from .. import __version__, auth
from .access import COOKIE, with_session
from .replies import reply

router = APIRouter()

# The UI lives inside the package (importlib.resources) so it is available when
# installed globally with the source repo deleted.
_WEBUI = resources.files("insight").joinpath("webui")


@router.get("/")
@router.get("/index.html")
def index(request: Request, ticket: str = "", updated: str = "") -> Response:
    if ticket:
        # Straight back here without it, so it does not stay in the address bar.
        back = RedirectResponse("/?updated=1" if updated else "/", 303)
        token = auth.redeem(ticket)
        return with_session(back, token) if token else back
    page = "index.html" if auth.valid(request.cookies.get(COOKIE, "")) else "signin.html"
    return Response(_WEBUI.joinpath(page).read_bytes(), media_type="text/html")


def _asset(folder: str, name: str, kind: str) -> Response:
    """One of the page's own files. Compared with what is there, never joined to
    a path as given, so a name cannot lead anywhere else."""
    for file in _WEBUI.joinpath(folder).iterdir():
        if file.name == name:
            return Response(file.read_bytes(), media_type=kind)
    return PlainTextResponse("not found", 404)


@router.get("/css/{name}")
def stylesheet(name: str) -> Response:
    return _asset("css", name, "text/css")


@router.get("/js/{name}")
def script(name: str) -> Response:
    return _asset("js", name, "text/javascript")


@router.get("/icon.png")
@router.get("/favicon.ico")
@router.get("/favicon.png")
def icon() -> Response:
    try:
        return Response(_WEBUI.joinpath("icon.png").read_bytes(), media_type="image/png")
    except OSError:
        return PlainTextResponse("not found", 404)


@router.get("/api/ping")
def ping() -> JSONResponse:
    """How a second launch knows this is InSight (see instance.py)."""
    return reply(app="insight", version=__version__, pid=os.getpid())
