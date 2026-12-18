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


def with_session(response: Response, token: str) -> Response:
    """No expiry date: the browser drops it when it closes."""
    response.set_cookie(COOKIE, token, path="/", httponly=True, samesite="strict")
    return response


class Passphrase(Form):
    passphrase: str = ""


@router.get("/api/login")
def wanted() -> JSONResponse:
    """What the sign-in page should show."""
    return reply(passphrase=auth.has_passphrase())


@router.post("/api/login")
def login(body: Passphrase) -> Response:
    try:
        token = auth.sign_in(body.passphrase)
    except auth.WrongPassphrase as e:
        return reply(403, ok=False, msg=str(e))
    return with_session(reply(ok=True), token)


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


@router.get("/api/security")
def status() -> JSONResponse:
    return reply(passphrase=auth.has_passphrase(), ask=auth.asks())


class NewPassphrase(Form):
    current: str = ""
    new: str = ""


@router.post("/api/security/passphrase")
def change(body: NewPassphrase) -> Response:
    first = not auth.has_passphrase()
    try:
        if not first:
            auth.check(body.current)
        auth.save_passphrase(body.new)
        # Shown this once, so it can be written down.
        recovery = vault.recovery_key() if first else ""
        vault.move_old_secrets()  # they had nowhere to go without a keychain
    except errors.UserError as e:
        return reply(403, ok=False, msg=str(e))
    # Every other window has to sign in again; this one just did.
    saved = reply(ok=True, msg="Passphrase saved.", recovery=recovery)
    return with_session(saved, auth.new_session())


class Ask(Form):
    ask: bool = True
    passphrase: str = ""


@router.post("/api/security/ask")
def set_ask(body: Ask) -> JSONResponse:
    try:
        auth.check(body.passphrase)
    except auth.WrongPassphrase as e:
        return reply(403, ok=False, msg=str(e))
    auth.set_ask(body.ask)
    return reply(ok=True, msg="Saved.")
