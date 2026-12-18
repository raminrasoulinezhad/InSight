# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Insiders tab: its data, nicknames, and one person's companies."""

from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import errors, finds, jobs, notes, paths, refresh
from ..aggregate import load_insiders_view
from .companies import positive
from .replies import Form, reply

router = APIRouter()


@router.get("/api/insiders")
@router.get("/api/people")  # the pre-rename name, kept so a bookmark or a script still works
def insiders(months: str = "", days: str = "") -> JSONResponse:
    return reply(
        **load_insiders_view(
            paths.data_dir(), paths.config_file(), months=positive(months), days=positive(days)
        )
    )


@router.get("/api/insider-finds")
def insider_finds() -> JSONResponse:
    """Companies the followed insiders trade that are not on the watchlist,
    worked out now so a fresh + Add is reflected at once."""
    try:
        return reply(
            suggestions=refresh.suggestions(),
            unmatched=finds.unmatched(finds.load(paths.insider_finds_file())),
        )
    except Exception as e:
        return reply(500, suggestions=[], unmatched=[], error=errors.report(e))


@router.get("/api/insider-search")
def found_companies() -> JSONResponse:
    """The result of the last search. Served separately from the job status so a
    reload can still see it after the job ended."""
    return reply(**refresh.insider_result)


class Person(Form):
    name: str = ""


@router.post("/api/insider-search")
def find_companies(person: Person) -> JSONResponse:
    name = person.name.strip()
    if not name:
        return reply(400, started=False, msg="an insider name is required")
    if not refresh.start_insider_search(name):
        return reply(409, **{"started": False, **jobs.snapshot()})
    return reply(202, started=True, name=name)


@router.get("/api/nicknames")
def nicknames() -> JSONResponse:
    return reply(nicknames=notes.load_notes(paths.nicknames_file()))


class Nickname(Form):
    name: str = ""
    nickname: str = ""


@router.post("/api/nicknames")
def save_nickname(body: Nickname) -> JSONResponse:
    saved, msg = notes.save_nickname(paths.nicknames_file(), body.name, body.nickname)
    return reply(200 if saved else 400, saved=saved, msg=msg)
