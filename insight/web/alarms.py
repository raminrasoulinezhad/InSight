# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Alarms and Notifications tabs, and how alerts are delivered."""

from __future__ import annotations

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import errors, notify, paths, vault
from .replies import Fields, reply

router = APIRouter()


@router.post("/api/alarms")
def add(alarm: Fields) -> JSONResponse:
    added, msg = notify.add_alarm(paths.notify_file(), alarm, paths.data_dir())
    return reply(200 if added else 409, added=added, msg=msg)


@router.delete("/api/alarms")
def remove(id: str = "") -> JSONResponse:
    removed, msg = notify.remove_alarm(paths.notify_file(), id)
    return reply(200 if removed else 404, removed=removed, msg=msg)


@router.get("/api/notifications")
def notifications() -> JSONResponse:
    return reply(runs=notify.recent_runs(paths.notify_file()))


@router.get("/api/notify/config")
def config() -> JSONResponse:
    return reply(**notify.public_config(paths.notify_file()))


@router.post("/api/notify/settings")
def save(settings: Fields) -> JSONResponse:
    try:
        notify.save_settings(paths.notify_file(), settings)
    except vault.VaultLocked as e:
        return reply(503, ok=False, msg=str(e))
    except errors.UserError as e:
        return reply(400, ok=False, msg=str(e))
    return reply(ok=True, msg="Settings saved.")


@router.post("/api/notify/test")
def test() -> JSONResponse:
    try:
        ok, msg = notify.send_test(paths.notify_file())
    except Exception as e:
        ok, msg = False, errors.report(e)
    return reply(200 if ok else 502, ok=ok, msg=msg)
