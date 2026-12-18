# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The local web server: one route file per topic, and one place for security."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp

from .. import errors
from ..portfolio import service
from . import (
    access,
    alarms,
    companies,
    fetching,
    insiders,
    interviews,
    pages,
    portfolio,
    settings,
    stakes,
)
from .replies import reply
from .security import Guard


def _bad_body(_request: Request, _exc: Exception) -> Response:
    return reply(400, ok=False, msg="bad request")


def _refused(_request: Request, exc: Exception) -> Response:
    return reply(409 if isinstance(exc, service.Busy) else 400, ok=False, msg=str(exc))


def _no_page(_request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    return PlainTextResponse(str(exc.detail).lower(), exc.status_code)


def _broke(_request: Request, exc: Exception) -> Response:
    return reply(500, ok=False, msg=f"Something went wrong: {errors.report(exc)}")


def create_app() -> ASGIApp:
    """The app, behind the guard that every request passes."""
    # No public docs pages: they would list the API to anyone who can connect.
    options: dict[str, Any] = {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(**options, redirect_slashes=False)
    for topic in (
        access, pages, companies, insiders, fetching, interviews, stakes, alarms, settings,
        portfolio,
    ):  # fmt: skip
        app.include_router(topic.router)
    app.add_exception_handler(RequestValidationError, _bad_body)
    app.add_exception_handler(errors.UserError, _refused)
    app.add_exception_handler(HTTPException, _no_page)
    app.add_exception_handler(Exception, _broke)
    return Guard(app)
