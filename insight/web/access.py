# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Signing in, locking, and the passphrase page in Settings."""

from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from .. import auth, errors, vault
from .replies import Form, reply

router = APIRouter()

COOKIE = "insight_session"
MARK = "insight_launched"  # opened from the icon, whether or not it is signed in


def set_cookie(response: Response, name: str, value: str) -> None:
    """No expiry date: the browser drops it when it closes."""
    response.set_cookie(name, value, path="/", httponly=True, samesite="strict")


def _signed_in(session: auth.Session, **said: str) -> Response:
    """The page keeps the key (see `auth`); the cookie it never sees."""
    response = reply(200, ok=True, key=session.key, **said)
    set_cookie(response, COOKIE, session.cookie)
    return response


def _launched(request: Request) -> bool:
    return auth.is_launched(request.cookies.get(MARK, ""))


class Passphrase(Form):
    passphrase: str = ""


@router.get("/api/login")
def wanted() -> JSONResponse:
    """What the sign-in page should show."""
    return reply(passphrase=auth.has_passphrase())


@router.post("/api/login")
def login(body: Passphrase, request: Request) -> Response:
    try:
        session = auth.sign_in(body.passphrase, launched=_launched(request))
    except auth.WrongPassphrase as e:
        return reply(403, ok=False, msg=str(e))
    return _signed_in(session)


@router.post("/api/ticket")
def ticket(request: Request) -> JSONResponse:
    """For the launcher, which proves itself with the secret in server.json."""
    if not auth.is_launcher(request.headers.get("x-insight-control", "")):
        return reply(403, ok=False)
    return reply(ticket=auth.new_ticket())


@router.post("/api/lock")
def lock() -> JSONResponse:
    auth.end_sessions()
    return reply(ok=True)


@router.get("/api/session")
def still_open() -> JSONResponse:
    """For a page to ask now and then: a 401 means it was locked elsewhere."""
    return reply(ok=True)


@router.get("/api/security")
def status() -> JSONResponse:
    return reply(passphrase=auth.has_passphrase(), ask=auth.asks())


class NewPassphrase(Form):
    current: str = ""
    new: str = ""


@router.post("/api/security/passphrase")
def change(body: NewPassphrase, request: Request) -> Response:
    first = not auth.has_passphrase()
    try:
        if not first:
            auth.check(body.current, launched=_launched(request))
        recovery = auth.save_passphrase(body.new, first=first)
        vault.move_old_secrets()  # they had nowhere to go without a keychain
    except errors.UserError as e:
        return reply(403, ok=False, msg=str(e))
    # Every other window has to sign in again; this one just did.
    return _signed_in(auth.new_session(), msg="Passphrase saved.", recovery=recovery)


class Ask(Form):
    ask: bool = True
    passphrase: str = ""


@router.post("/api/security/ask")
def set_ask(body: Ask, request: Request) -> JSONResponse:
    try:
        auth.check(body.passphrase, launched=_launched(request))
    except auth.WrongPassphrase as e:
        return reply(403, ok=False, msg=str(e))
    auth.set_ask(body.ask)
    return reply(ok=True, msg="Saved.")
