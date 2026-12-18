# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The page itself, its icon, and which InSight this is."""

from __future__ import annotations

import html
import json
import os
from importlib import resources

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from .. import __version__, auth, paths, settings
from .access import COOKIE, MARK, set_cookie
from .replies import reply

router = APIRouter()

# The UI lives inside the package (importlib.resources) so it is available when
# installed globally with the source repo deleted.
_WEBUI = resources.files("insight").joinpath("webui")


@router.get("/")
@router.get("/index.html")
def index(request: Request, ticket: str = "", signin: str = "") -> Response:
    if ticket:
        return _landing(auth.redeem(ticket))
    inside = not signin and auth.known(request.cookies.get(COOKIE, ""))
    page = "index.html" if inside else "signin.html"
    return Response(_WEBUI.joinpath(page).read_bytes(), media_type="text/html")


def _landing(entry: auth.Entry | None) -> Response:
    """A page that keeps its key, then goes on to the app without the ticket in the
    address. Not a redirect: the launcher may come from a file, and a browser holds
    back a strict cookie all along a chain that another site started."""
    key = entry.session.key if entry and entry.session else ""
    theme = ""
    if entry:  # never the other settings: a window that must still sign in gets this too
        saved = settings.load_settings(paths.settings_file())
        look = {k: saved[k] for k in ("theme", "auto", "auto_dark", "auto_light")}
        theme = html.escape(json.dumps(look))
    page = _WEBUI.joinpath("landing.html").read_text(encoding="utf-8")
    page = page.replace("{key}", key).replace("{theme}", theme)
    response = Response(page, media_type="text/html")
    if entry:
        set_cookie(response, MARK, entry.mark)
        if entry.session:
            set_cookie(response, COOKIE, entry.session.cookie)
    return response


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
