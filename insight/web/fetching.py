# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""↻ Fetch all: start it, and follow it."""

from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import jobs, refresh
from .replies import reply

router = APIRouter()


@router.post("/api/refresh")
def start(source: str = "") -> JSONResponse:
    if not refresh.start("sedi" if source.lower() == "sedi" else "all"):
        return reply(409, **{"started": False, **jobs.snapshot()})
    return reply(202, started=True)


@router.get("/api/refresh/status")
def status() -> JSONResponse:
    return reply(**jobs.snapshot())
