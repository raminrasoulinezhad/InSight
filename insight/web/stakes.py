# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Stakes tab: quarter-end holdings of the filers added by name."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from starlette.responses import JSONResponse

from .. import edgar, errors, paths, stakes
from ..issuers import load_watchlist
from .replies import Form, reply

router = APIRouter()


def _view() -> dict[str, Any]:
    return stakes.public_view(stakes.load(paths.stakes_file()))


def _client() -> edgar.EdgarClient:
    return edgar.EdgarClient(edgar.contact(), paths.cache_dir() / "edgar")


@router.get("/api/stakes")
def holdings() -> JSONResponse:
    return reply(**_view())


class Change(Form):
    """Exactly one of: add `name`, `remove` a name, `refresh` them all."""

    name: str = ""
    remove: str = ""
    refresh: bool = False


@router.post("/api/stakes")
def change(body: Change) -> JSONResponse:
    try:
        companies = load_watchlist(paths.config_file()).get("companies") or []
        if body.remove:
            ok, msg = stakes.remove_holder(body.remove, paths.stakes_file())
            code = 200 if ok else 404
        elif body.refresh:
            updated, failed = stakes.refresh(
                paths.stakes_file(), _client(), companies, paths.notify_file()
            )
            ok = failed == 0
            code = 200 if ok else 502
            msg = f"Updated {updated}."
            if failed:
                msg += f" {failed} could not be read."
            view = _view()
            if view.get("filers"):
                msg += (
                    f" {len(view['filers'])} filers for the quarter ended "
                    f"{view.get('filer_period') or ''}."
                )
        else:
            ok, msg = stakes.add_holder(body.name, paths.stakes_file(), _client(), companies)
            code = 200 if ok else 400
        return reply(code, ok=ok, msg=msg, **_view())
    except edgar.EdgarNotConfigured:
        return reply(400, ok=False, msg="Add a contact email in Settings, Data sources first.")
    except Exception as e:
        return reply(400, ok=False, msg=errors.report(e))
