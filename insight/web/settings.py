# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Settings dialog: appearance, startup, storage and AI keys."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import ai, autostart, errors, jobs, llm, paths, settings, storage
from .replies import Fields, Form, reply

router = APIRouter()


@router.get("/api/settings")
def load() -> JSONResponse:
    return reply(**settings.load_settings(paths.settings_file()))


@router.post("/api/settings")
def save(changes: Fields) -> JSONResponse:
    saved, msg = settings.save_settings(paths.settings_file(), changes)
    return reply(200 if saved else 400, saved=saved, msg=msg)


@router.get("/api/autostart")
def startup() -> JSONResponse:
    return reply(**dict[str, Any](autostart.status()))


class Startup(Form):
    enabled: bool = False


@router.post("/api/autostart")
def set_startup(body: Startup) -> JSONResponse:
    ok, msg = autostart.enable() if body.enabled else autostart.disable()
    return reply(200 if ok else 400, **{"ok": ok, "msg": msg, **autostart.status()})


@router.get("/api/ai")
def ai_status() -> JSONResponse:
    return reply(**ai.public_status(), tokens=llm.token_totals())


@router.post("/api/ai")
def set_ai(changes: Fields) -> JSONResponse:
    ok, msg, status = ai.update(changes)
    return reply(200 if ok else 400, **{"ok": ok, "msg": msg, **status})


@router.get("/api/storage")
def where() -> JSONResponse:
    return reply(**storage.status())


def _destination(body: dict[str, object]) -> Path | None:
    if "path" not in body:
        raise storage.StorageError("Missing path.")
    raw = body["path"]
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise storage.StorageError("Enter a folder path, or choose this computer.")
    return Path(raw.strip())


@router.post("/api/storage")
def move(body: Fields) -> JSONResponse:
    # Takes the fetch slot: a fetch must not write while its folder moves.
    if not jobs.take("Moving records…"):
        return reply(409, ok=False, msg="Wait until the current fetch finishes.")
    try:
        return reply(**storage.relocate(_destination(body)))
    except storage.StorageBusy as e:
        return reply(409, ok=False, msg=str(e))
    except storage.StorageError as e:
        return reply(400, ok=False, msg=str(e))
    except Exception as e:
        return reply(500, ok=False, msg=f"Move stopped: {errors.report(e)}")
    finally:
        with jobs.lock:
            jobs.job.update(running=False, message="")
