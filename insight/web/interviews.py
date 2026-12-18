# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Interviews tab: the queue, and filing what was said."""

from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import errors, interview_jobs, interviews, issuers, paths, settings
from .replies import Form, reply

router = APIRouter()


@router.get("/api/interviews")
def listing() -> JSONResponse:
    return reply(
        videos=interviews.load_saved(),
        queue=interview_jobs.listing(),
        engines=interview_jobs.engines(),
    )


class Link(Form):
    url: str = ""
    engine: str = ""
    model: str = ""


@router.post("/api/interviews")
def queue(link: Link) -> JSONResponse:
    url = link.url.strip()
    if link.engine and link.engine not in settings.ENGINES:
        return reply(400, started=False, msg="bad request: unknown engine")
    try:
        interviews.video_id(url)  # reject a non-YouTube link before starting
    except errors.UserError as e:
        return reply(400, started=False, msg=f"bad request: {e}")
    job = interview_jobs.queue(url, link.engine, link.model)
    return reply(202, started=True, job=job, queue=interview_jobs.listing())


@router.delete("/api/interviews")
def forget(video: str = "") -> JSONResponse:
    removed = interview_jobs.dismiss(video) | interviews.forget(video)
    return reply(200 if removed else 404, removed=removed)


class Comments(Form):
    """One company's bullets, with the note as the user reviewed it."""

    video_id: str = ""
    company: str = ""
    text: str | None = None
    previous: str | None = None


@router.post("/api/interviews/preview")
def preview(body: Comments) -> JSONResponse:
    ok, out = interview_jobs.preview_bullets(body.video_id, body.company)
    return reply(200 if ok else 400, ok=ok, **out)


@router.post("/api/interviews/apply")
def apply(body: Comments) -> JSONResponse:
    ok, msg = interview_jobs.apply_bullets(body.video_id, body.company, body.text, body.previous)
    return reply(200 if ok else 400, saved=ok, msg=msg)


class NewCompany(Comments):
    name: str = ""
    exchange: str = ""
    ticker: str = ""
    country: str = "CA"


@router.post("/api/interviews/add")
def add(body: NewCompany) -> JSONResponse:
    """Add the suggested company, then file its bullets in one go: the two
    halves are useless apart, and a half-done add is confusing."""
    added, msg = issuers.add_to_watchlist(
        paths.config_file(),
        {
            "legal_name": body.name,
            "exchange": body.exchange,
            "ticker": body.ticker,
            "country": body.country,
        },
    )
    if added:
        _, filed = interview_jobs.apply_bullets(
            body.video_id, body.company, body.text, body.previous
        )
        msg = f"{msg}; {filed}"
    return reply(200 if added else 400, added=added, msg=msg)
