# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The Portfolio tab: holdings, the refresh and its sign-in code, logins, reports."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from moneytor.aggregation import build_snapshot
from moneytor.domain import Currency
from moneytor.presentation import slices as donuts
from moneytor.presentation.viewmodels import DashboardViewModel, filter_people, view_model_for
from moneytor.reporting import build_report, render_markdown, render_pdf

from .. import auth, errors
from ..portfolio import logins, serialize, service
from .access import MARK
from .replies import Form, reply

router = APIRouter(prefix="/api/portfolio")


def _chosen(accounts: str, portfolio: service.Portfolio) -> frozenset[str] | None:
    """The ticked accounts. Nothing ticked means all of them, and so does a choice
    that is gone since the last refresh."""
    there = {account.id for person in portfolio.people for account in person.accounts}
    return (frozenset(accounts.split(",")) & there) or None


def _model(
    portfolio: service.Portfolio, accounts: str, choices: logins.Choices
) -> DashboardViewModel:
    table = logins.TAX_TABLE
    return view_model_for(
        portfolio.people,
        choices.currency,
        portfolio.rates,
        _chosen(accounts, portfolio),
        portfolio.as_of,
        service.live.listings(),
        {person: rate for person, key in choices.tax.items() if (rate := table.get(key))},
    )


@router.get("")
def holdings(
    accounts: str = "", q: str = "", sort: str = "value", dir: str = "desc"
) -> JSONResponse:
    portfolio, choices = service.live.current(), logins.choices()
    return reply(
        **serialize.dashboard(
            _model(portfolio, accounts, choices),
            portfolio,
            private=choices.private,
            query=q,
            column=sort,
            descending=dir != "asc",
        )
    )


@router.get("/slices")
def slices(mode: str = "Holdings", accounts: str = "") -> JSONResponse:
    model = _model(service.live.current(), accounts, logins.choices())
    parts = donuts.slices(mode, model.rows)
    return reply(
        modes=donuts.MODES,
        slices=[{"label": p.label, "fraction": str(p.fraction), "detail": p.detail} for p in parts],
    )


@router.post("/refresh")
def refresh() -> JSONResponse:
    started = service.live.refresh()
    return reply(202 if started else 409, started=started)


@router.get("/refresh/status")
def status() -> JSONResponse:
    return reply(**service.live.status())


class Code(Form):
    id: str = ""
    code: str = ""  # empty cancels


@router.post("/otp")
def otp(body: Code) -> JSONResponse:
    if service.live.answer(body.id, body.code):
        return reply(ok=True)
    return reply(409, ok=False, msg="That sign-in is no longer waiting for a code.")


@router.get("/settings")
def settings() -> JSONResponse:
    choices = logins.choices()
    names = {person.id: person.name for person in service.live.current().people}
    names |= {person.id: person.name for person in logins.people()}
    return reply(
        currency=choices.currency.value,
        currencies=[c.value for c in Currency],
        private=choices.private,
        tax_table=logins.TAX_TABLE.name,
        tax_ranges=[{"key": b.key, "label": b.label} for b in logins.TAX_TABLE.brackets],
        # What someone earns is an amount too.
        tax=None
        if choices.private
        else [{"id": id_, "name": n, "range": choices.tax.get(id_)} for id_, n in names.items()],
    )


class Choices(Form):
    currency: str | None = None
    tax: dict[str, str | None] | None = None


@router.post("/settings")
def choose(body: Choices) -> JSONResponse:
    logins.choose(currency=body.currency, tax=body.tax)
    return reply(ok=True, msg="Saved.")


class Private(Form):
    on: bool = True
    passphrase: str = ""


@router.post("/private")
def set_private(body: Private, request: Request) -> JSONResponse:
    """Hiding is free. Showing again takes the passphrase, when there is one."""
    if not body.on and auth.has_passphrase():
        try:
            launched = auth.is_launched(request.cookies.get(MARK, ""))
            auth.check(body.passphrase, launched=launched)
        except auth.WrongPassphrase as e:
            return reply(403, ok=False, msg=str(e))
    logins.choose(private=body.on)
    return reply(ok=True)


def _people() -> list[dict[str, Any]]:
    return [person._asdict() for person in logins.people()]


@router.get("/people")
def people() -> JSONResponse:
    return reply(people=_people())


class Person(Form):
    """A secret that is left out stays as it was. An empty one is removed."""

    id: str = ""
    name: str = ""
    email: str | None = None
    password: str = ""
    questrade: str | None = None


@router.post("/people")
def save_person(body: Person) -> JSONResponse:
    if body.id and body.id not in {person.id for person in logins.people()}:
        return reply(404, ok=False, msg="That person is no longer here.")
    with service.live.changing_logins():
        logins.save(
            body.id,
            name=body.name,
            email=body.email,
            password=body.password,
            questrade=body.questrade,
        )
    return reply(ok=True, msg="Saved.", people=_people())


@router.delete("/people")
def remove_person(id: str) -> JSONResponse:
    service.live.remove(id)
    return reply(ok=True, msg="Removed.", people=_people())


class Report(Form):
    format: str = "pdf"
    accounts: str = ""


@router.post("/report")
def report(body: Report) -> Response:
    portfolio, choices = service.live.current(), logins.choices()
    if choices.private:
        raise errors.UserError("Turn private mode off first: a report shows amounts.")
    snapshot = build_snapshot(
        filter_people(portfolio.people, _chosen(body.accounts, portfolio)),
        choices.currency,
        portfolio.rates,
        service.live.listings(),
        as_of=portfolio.as_of,
    )
    made = build_report(snapshot, portfolio.rates, title="Portfolio report")
    markdown = body.format == "markdown"
    content = render_markdown(made).encode() if markdown else render_pdf(made)
    name = f"portfolio-{time.strftime('%Y-%m-%d')}.{'md' if markdown else 'pdf'}"
    return Response(
        content,
        media_type="text/markdown; charset=utf-8" if markdown else "application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
