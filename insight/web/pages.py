# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The page itself, its icon, and which InSight this is."""

from __future__ import annotations

import os
from importlib import resources

from fastapi import APIRouter
from starlette.responses import JSONResponse, PlainTextResponse, Response

from .. import __version__
from .replies import reply

router = APIRouter()

# The UI lives inside the package (importlib.resources) so it is available when
# installed globally with the source repo deleted.
_WEBUI = resources.files("insight").joinpath("webui")


@router.get("/")
@router.get("/index.html")
def index() -> Response:
    try:
        return Response(_WEBUI.joinpath("index.html").read_bytes(), media_type="text/html")
    except OSError:
        return PlainTextResponse("UI file webui/index.html not found", 500)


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
