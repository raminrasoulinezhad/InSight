# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""The portfolio: its routes, its refresh and sign-in code, its logins, the import.

Only invented people, and connectors that answer from memory.
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from insight import app, auth, errors, files, instance, paths, vault
from insight.portfolio import import_old, logins, service
from moneytor import service as engine
from moneytor.config import PersonCredentials
from moneytor.connectors import AuthError, MockConnector
from moneytor.domain import (
    Account,
    AccountType,
    AssetClass,
    Currency,
    Holding,
    Institution,
    Money,
    Person,
)
from moneytor.presentation import slices
from moneytor.service import demo_people
from test_auth import PASS, Browser, forget_wrong_tries, from_icon

CAD = Currency.CAD


def account(person: str, worth: str = "4321.09", number: str = "") -> Account:
    stock = Holding(
        symbol="ABC",
        name="Example Corp",
        exchange="TSX",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("77"),
        book_value=Money.of("3000", CAD),
        market_value=Money.of(worth, CAD),
        dividend_yield=Decimal("0.04"),
    )
    gic = Holding(
        symbol="GIC1",
        name="Example GIC 4.50% 2027",
        exchange="",
        asset_class=AssetClass.GIC,
        quantity=Decimal("1"),
        book_value=Money.of("8765.43", CAD),
        market_value=Money.of("8765.43", CAD),
    )
    return Account(
        id=number or f"acc-{person}",
        person_id=person,
        institution=Institution.WEALTHSIMPLE,
        account_type=AccountType.MARGIN,
        cash=Money.of("13.57", CAD),
        holdings=(stock, gic),
    )


class Broker(MockConnector):
    """Serves one person. `sign_in` runs where a real one would log in."""

    sign_in: Callable[[], object] = staticmethod(lambda: None)

    def authenticate(self) -> None:
        self.sign_in()
        super().authenticate()


@pytest.fixture
def brokers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Says what every person's broker does at the next refresh."""

    def use(
        sign_in: Callable[[PersonCredentials, Callable[[], str]], object] = lambda *_: None,
        worth: str = "4321.09",
        accounts: bool = True,
    ) -> None:
        def build(creds, tokens, otp_for):
            held = (account(creds.person_id, worth),) if accounts else ()
            broker = Broker(Institution.WEALTHSIMPLE, held)
            broker.sign_in = lambda: sign_in(creds, otp_for(creds))
            return [broker]

        monkeypatch.setattr(engine, "_connectors_for", build)

    use()
    return use


@pytest.fixture
def page(server_url: str) -> Browser:
    browser = Browser(server_url)
    from_icon(browser)
    return browser


def get(page: Browser, path: str = ""):
    answer, said = page.ask("GET", f"/api/portfolio{path}")
    assert answer.status == 200, said
    return said


def post(page: Browser, path: str, **body: object):
    answer, said = page.ask("POST", f"/api/portfolio{path}", body)
    return answer.status, said


def until(ready: Callable[[], object]) -> None:
    end = time.monotonic() + 10
    while not ready():
        assert time.monotonic() < end, "never happened"
        time.sleep(0.01)


def wait(page: Browser) -> dict:
    until(lambda: not get(page, "/refresh/status")["running"])
    return get(page, "/refresh/status")


def refresh(page: Browser) -> dict:
    assert post(page, "/refresh")[0] == 202
    return wait(page)


def alex(**changes: str) -> str:
    login = {"name": "Alex", "email": "alex@example.com", "password": "invented-pass"}
    return logins.save("", **{**login, **changes})


def rows(page: Browser, query: str = "") -> list[str]:
    return [row["symbol"] for row in get(page, query)["rows"]]


# ---- what the page gets --------------------------------------------------------


def test_the_demo_fills_every_part(page: Browser):
    said = get(page)
    assert said["freshness"]["demo"] and said["freshness"]["guessed_rate"]
    assert [p["name"] for p in said["people"]] == [p.name for p in demo_people()]
    assert len(said["kpis"]) == 6
    row = said["rows"][0]
    assert row["rank"] == 1 and row["value"]["text"].endswith(" CAD")
    assert isinstance(row["value"]["amount"], str) and isinstance(
        row["allocation"]["fraction"], str
    )
    whole = sum(Decimal(r["allocation"]["fraction"]) for r in said["rows"])
    assert abs(whole - 1) < Decimal("0.01")


def test_sorting_and_search_keep_the_rank(page: Browser):
    up, down = rows(page, "?sort=symbol&dir=asc"), rows(page, "?sort=symbol")
    assert up == sorted(up, key=str.casefold) and down == up[::-1]
    found = get(page, "?sort=symbol&dir=asc&q=class:%20etf")["rows"]
    assert found and all(r["asset_class"] == "ETF/Index" for r in found)
    assert found[0]["rank"] == up.index(found[0]["symbol"]) + 1


def test_accounts_filter_and_unknown_ones_are_ignored(page: Browser):
    one = get(page)["people"][0]["accounts"][0]["id"]
    assert 0 < len(rows(page, f"?accounts={one}")) < len(rows(page))
    assert rows(page, f"?accounts={one},gone") == rows(page, f"?accounts={one}")
    assert rows(page, "?accounts=gone") == rows(page)
    assert len(get(page, f"?accounts={one}")["people"]) == len(demo_people())


def test_each_donut_adds_up(page: Browser):
    assert get(page, "/slices")["modes"] == list(slices.MODES)
    for mode in slices.MODES:
        parts = get(page, f"/slices?mode={mode.replace(' ', '%20')}")["slices"]
        assert abs(sum(Decimal(p["fraction"]) for p in parts) - 1) < Decimal("0.001"), mode


def test_the_chosen_currency_is_used(page: Browser):
    assert post(page, "/settings", currency="USD")[0] == 200
    assert get(page)["rows"][0]["value"]["text"].endswith(" USD")
    assert post(page, "/settings", currency="EUR") == (
        400,
        {"ok": False, "msg": "Choose CAD or USD."},
    )


def test_an_income_range_gives_the_tax_column_a_priority(page: Browser):
    person = get(page, "/settings")["tax"][0]["id"]
    key = get(page, "/settings")["tax_ranges"][6]["key"]
    assert post(page, "/settings", tax={person: key})[0] == 200
    assert get(page, "/settings")["tax"][0]["range"] == key
    reasons = "".join("".join(r["tax_fit"]["detail"]) for r in get(page)["rows"])
    assert "Casey's income ($117,045" in reasons
    assert post(page, "/settings", tax={person: "nonsense"})[0] == 400
    post(page, "/settings", tax={person: None})
    assert get(page, "/settings")["tax"][0]["range"] is None


def test_reports_download(page: Browser):
    for kind, start in (("pdf", "%PDF"), ("markdown", "# Portfolio report")):
        answer, said = page.ask("POST", "/api/portfolio/report", {"format": kind})
        assert answer.status == 200 and said.startswith(start)
        assert "attachment" in (answer.getheader("content-disposition") or "")


# ---- private mode --------------------------------------------------------------


def test_private_mode_never_sends_an_amount(page: Browser, brokers):
    person = alex()
    key = logins.TAX_TABLE.brackets[6].key
    logins.choose(tax={person: key})
    assert refresh(page)["ok"]
    everything = ["", "?sort=value", "?q=abc", "/settings", "/refresh/status", "/people"]
    everything += [f"/slices?mode={m.replace(' ', '%20')}" for m in slices.MODES]
    # Each holding, the cash and the total, the count of shares, and the income range.
    secret = ("4,321.09", "4321.09", "8,765.43", "8765.43", "13.57", "13,100", "13100", "117045")

    def sent() -> str:
        return "".join(json.dumps(get(page, path)) for path in everything)

    shown = sent()
    assert all(number in shown for number in ("4,321.09", "8,765.43", "13,100", "117045"))
    assert '"quantity": "77"' in shown
    assert post(page, "/private", on=True)[0] == 200
    hidden = sent()
    assert not [number for number in secret if number in hidden.replace("on2026-117045", "", 1)]
    assert '"77"' not in hidden and "$117" not in hidden.split('"tax_ranges"')[0]
    # What stays: shares of the whole, and a price anyone can look up.
    assert "$56.12 CAD" in hidden and get(page)["private"]
    assert post(page, "/report")[0] == 400


def _fractions(node: object) -> list[str]:
    if isinstance(node, list):
        return [text for item in node for text in _fractions(item)]
    if isinstance(node, dict):
        own = [node["fraction"]] if "fraction" in node else []
        return own + [text for item in node.values() for text in _fractions(item)]
    return []


def test_amounts_cannot_be_worked_out_from_the_shares(page: Browser):
    # An exact share of a whole number of cents is a fraction that gives the cents back.
    for path in ("", *(f"/slices?mode={m.replace(' ', '%20')}" for m in slices.MODES)):
        found = _fractions(get(page, path))
        assert found and all(len(text) <= len("0.1234") for text in found), path


def test_an_income_range_cannot_be_worked_out_in_private_mode(page: Browser):
    logins.choose(private=True)
    seen = set()
    for bracket in logins.TAX_TABLE.brackets:
        logins.choose(tax={p.id: bracket.key for p in demo_people()})
        seen.add(json.dumps([get(page, "?sort=tax"), get(page, "?q=tax%20fit:%20high")]))
    assert len(seen) == 1, "every range gives the same page"
    logins.choose(private=False)
    assert json.dumps([get(page, "?sort=tax"), get(page, "?q=tax%20fit:%20high")]) not in seen


def test_showing_amounts_again_takes_the_passphrase(page: Browser):
    auth.save_passphrase(PASS)
    page.ask("POST", "/api/login", {"passphrase": PASS})
    assert post(page, "/private", on=True)[0] == 200
    assert post(page, "/private", on=False, passphrase="a wrong one")[0] == 403
    forget_wrong_tries()
    assert get(page)["private"]
    assert post(page, "/private", on=False, passphrase=PASS)[0] == 200
    assert not get(page)["private"]


# ---- the refresh ---------------------------------------------------------------


def test_a_refresh_replaces_the_data_and_is_kept_encrypted(
    page: Browser, brokers, portfolio_folder: Path, monkeypatch
):
    alex()
    assert get(page)["rows"] == [], "no invented numbers beside a real login"
    done = refresh(page)
    assert done["ok"] and (done["done"], done["total"]) == (1, 1)
    assert get(page)["freshness"]["saved"] is False
    blob = (portfolio_folder / "snapshot.enc").read_bytes()
    assert b"ABC" not in blob and b"people" not in blob
    monkeypatch.setattr(service, "live", service.Service())  # the next start
    again = get(page)
    assert again["freshness"]["saved"] and again["freshness"]["as_of"]
    assert {"ABC", "GIC1", "CASH:CAD"} == {row["symbol"] for row in again["rows"]}


def test_a_failed_refresh_keeps_the_last_data_and_says_whose_login(page: Browser, brokers):
    alex()
    refresh(page)
    before = get(page)

    def refuse(*_: object) -> None:
        raise AuthError("rejected invented-pass")

    brokers(refuse)
    failed = refresh(page)
    assert not failed["ok"]
    assert failed["error"] == "Alex's Wealthsimple: rejected ***", "no password in a message"
    assert get(page) == before
    brokers(accounts=False)
    assert "no accounts" in refresh(page)["error"]
    assert get(page) == before


def test_one_login_that_fails_keeps_its_last_accounts_and_the_others_go_on(
    page: Browser, brokers, portfolio_folder: Path, monkeypatch
):
    alex()
    sam = logins.save("", name="Sam", email="sam@example.com", password="invented-pass")
    fail: set[str] = set()
    worth = {"ABC": "100"}

    def build(creds, tokens, otp_for):
        def sign_in() -> None:
            if creds.name in fail:
                raise AuthError("refused.")

        broker = Broker(Institution.WEALTHSIMPLE, (account(creds.person_id, worth["ABC"]),))
        broker.sign_in = sign_in
        return [broker]

    def abc() -> str:
        return next(r["value"]["amount"] for r in get(page)["rows"] if r["symbol"] == "ABC")

    monkeypatch.setattr(engine, "_connectors_for", build)

    # Never fetched: the total is not everything, and says so.
    fail.add("Sam")
    said = refresh(page)
    assert (said["ok"], said["error"]) == (False, "Sam's Wealthsimple: refused.")
    assert get(page)["freshness"]["behind"] == ["Sam's Wealthsimple is not included"]
    assert abc() == "100.00"

    fail.clear()
    assert refresh(page)["ok"]
    assert get(page)["freshness"]["behind"] == []
    first = service.live.current().as_of
    assert abc() == "200.00"

    # Sam's stays at 100. Twice, and after a restart, it keeps the day it is from.
    fail.add("Sam")
    worth["ABC"] = "150"
    for now in ("2031-01-01 09:00", "2031-01-02 09:00"):
        with monkeypatch.context() as later:
            later.setattr(service.time, "strftime", lambda _format, now=now: now)
            assert not refresh(page)["ok"]
        monkeypatch.setattr(service, "live", service.Service())
        fresh = get(page)["freshness"]
        assert fresh["as_of"] == now
        assert fresh["behind"] == [f"Sam's Wealthsimple is from {first}"]
        assert abc() == "250.00"
    _, text = page.ask("POST", "/api/portfolio/report", {"format": "markdown"})
    assert f"Sam's Wealthsimple is from {first}" in str(text)

    service.live.remove(sam)
    assert get(page)["freshness"]["behind"] == [] and abc() == "150.00"


def test_a_joint_account_outlives_the_login_it_came_through(page: Browser, monkeypatch):
    people = {"Alex": alex(), "Sam": logins.save("", name="Sam", questrade="invented")}
    answers: dict[str, object] = {}

    class Login(MockConnector):
        def fetch_accounts(self):
            if isinstance(answers[self.who], Exception):
                raise answers[self.who]
            return answers[self.who]

    def build(creds, *_):
        broker = Login(Institution.WEALTHSIMPLE, ())
        broker.who = creds.name
        return [broker]

    def shown() -> tuple[list[str], list[str]]:
        held = [a.id for p in service.live.current().people for a in p.accounts]
        return sorted(held), get(page)["freshness"]["behind"]

    monkeypatch.setattr(engine, "_connectors_for", build)
    joint = [account(person, number="J") for person in people.values()]
    answers.update(Alex=(joint[0], account(people["Alex"])), Sam=(joint[1],))
    assert refresh(page)["ok"]
    own = f"acc-{people['Alex']}"
    assert shown() == (["J", own], [])
    day = service.live.current().as_of

    # All Sam has came through Alex: the total is whole. Not a word about Sam.
    answers["Sam"] = ValueError("<html>")
    assert "Sam's Wealthsimple: sent an answer" in refresh(page)["error"]
    assert shown() == (["J", own], [])

    # The other way round J is fresh, and Alex's own account is old.
    answers.update(Alex=(), Sam=(joint[1],))
    assert "Alex's Wealthsimple: sent no accounts." in refresh(page)["error"]
    assert shown() == (["J", own], [f"Alex's Wealthsimple is from {day}"])

    # Both fail: nothing is replaced. Then Alex goes, and J stays, as Sam's.
    answers.update(Sam=())
    assert not refresh(page)["ok"]
    assert shown()[0] == ["J", own]
    service.live.remove(people["Alex"])
    assert shown() == (["J"], [])
    assert [p.name for p in service.live.current().people] == ["Sam"]


def test_two_holders_that_fail_count_their_account_once(page: Browser):
    joint = replace(account("a", number="J"), joint_with=("b",))
    before = service.Portfolio((Person("a", "a", (joint,)),), as_of="Monday")
    other = Person("c", "c", (account("c"),))
    failed = [("b", Institution.WEALTHSIMPLE), ("a", Institution.WEALTHSIMPLE)]
    people, old = service._with_last_accounts(
        (other,), failed, before, {"a": "a", "b": "b", "c": "c"}
    )
    assert sorted(a.id for p in people for a in p.accounts) == ["J", "acc-c"]
    assert old == {"a/wealthsimple": "Monday", "b/wealthsimple": "Monday"}


def test_another_email_takes_the_old_logins_balances_away(page: Browser, brokers):
    person = alex()
    refresh(page)
    assert get(page)["rows"]
    assert post(page, "/people", id=person, name="Alexis", questrade="a-new-one")[0] == 200
    assert get(page)["rows"], "another name or token keeps them"
    changed = {"email": "other@example.com", "password": "invented-too"}
    assert post(page, "/people", id=person, name="Alexis", **changed)[0] == 200
    assert get(page)["rows"] == []


def test_an_unexpected_failure_does_not_lock_the_next_refresh_out(page: Browser, brokers):
    alex()
    brokers(lambda *_: 1 / 0)
    assert "ZeroDivisionError" in refresh(page)["error"]
    brokers()
    assert refresh(page)["ok"]


@pytest.mark.parametrize("name", ["\ud800", None])
def test_data_that_cannot_be_shown_replaces_nothing(
    page: Browser, brokers, monkeypatch, name: str | None
):
    person = alex()
    refresh(page)
    before = get(page)
    odd = account(person, "1" if name else "1e300")
    odd = replace(odd, holdings=(replace(odd.holdings[0], name=name or "Huge"),))
    broker = MockConnector(Institution.WEALTHSIMPLE, (odd,))
    monkeypatch.setattr(engine, "_connectors_for", lambda *_: [broker])
    assert not refresh(page)["ok"]
    assert get(page) == before


def test_a_refresh_that_cannot_start_leaves_the_slot_free(page: Browser, monkeypatch):
    def none_left(*_: object, **__: object) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as broken:
        broken.setattr(service.threading, "Thread", none_left)
        with pytest.raises(RuntimeError):
            service.live.refresh()
    assert not get(page, "/refresh/status")["running"]
    assert refresh(page)["ok"]


def test_the_demo_is_never_saved(page: Browser, portfolio_folder: Path):
    assert refresh(page)["ok"]
    assert not (portfolio_folder / "snapshot.enc").exists()


def test_a_locked_vault_is_an_error_not_an_empty_portfolio(page: Browser, brokers, monkeypatch):
    alex()
    refresh(page)
    monkeypatch.setattr(service, "live", service.Service())
    monkeypatch.setattr(vault, "_keys", {})

    def locked(*_: object) -> None:
        raise OSError("locked")

    monkeypatch.setattr("keyring.get_password", locked)
    answer, said = page.ask("GET", "/api/portfolio")
    assert answer.status == 400 and "keychain" in said["msg"]


def test_one_job_at_a_time_and_logins_wait_for_it(page: Browser, brokers):
    person = alex()
    held = threading.Event()
    brokers(lambda *_: held.wait(10))
    try:
        assert post(page, "/refresh")[0] == 202
        assert post(page, "/refresh")[0] == 409
        assert post(page, "/people", id=person, name="New")[0] == 409
        assert page.ask("DELETE", f"/api/portfolio/people?id={person}")[0].status == 409
        assert page.ask("GET", "/api/refresh/status")[1]["running"] is False, "a slot of its own"
    finally:
        held.set()
    assert wait(page)["ok"]
    assert post(page, "/people", id=person, name="New")[0] == 200
    assert get(page)["people"][0]["name"] == "New"


# ---- the sign-in code ----------------------------------------------------------


@pytest.fixture
def codes(brokers) -> list[str]:
    """What the broker was told. It asks for a code at every sign-in."""
    told: list[str] = []
    brokers(lambda _creds, ask: told.append(ask()))
    return told


def asked(page: Browser) -> dict:
    post(page, "/refresh")
    until(lambda: get(page, "/refresh/status")["needs_otp"])
    return get(page, "/refresh/status")["needs_otp"]


def test_any_window_can_answer_and_the_first_one_wins(
    page: Browser, codes: list[str], caplog, capfd
):
    caplog.set_level(logging.DEBUG)
    alex()
    question = asked(page)
    assert (question["person"], question["login"]) == ("Alex", "alex@example.com")
    assert post(page, "/otp", id=question["id"], code="no good!")[0] == 400
    other = Browser("http://" + page.at)
    from_icon(other)
    assert post(other, "/otp", id=question["id"], code=" 918 273 ")[0] == 200
    assert post(page, "/otp", id=question["id"], code="111111")[0] == 409
    assert wait(page)["ok"] and codes == ["918273"]
    assert get(page, "/refresh/status")["needs_otp"] is None
    assert "918273" not in caplog.text + "".join(capfd.readouterr())


def test_a_code_can_be_cancelled(page: Browser, codes: list[str]):
    alex()
    assert post(page, "/otp", id=asked(page)["id"], code="")[0] == 200
    assert "cancelled" in wait(page)["error"] and not codes


def test_a_code_that_never_comes_times_out(page: Browser, codes: list[str], monkeypatch):
    monkeypatch.setattr(service, "OTP_SECONDS", 0.05)
    alex()
    post(page, "/refresh")
    assert "no code was entered" in wait(page)["error"] and not codes


def test_closing_releases_a_waiting_code_and_starts_nothing(page: Browser, codes: list[str]):
    alex()
    asked(page)
    service.live.stop()
    assert wait(page)["error"] == "InSight is closing."
    assert post(page, "/refresh")[0] == 409


def test_closing_waits_until_a_new_token_is_saved(page: Browser, brokers):
    person = alex()
    began = threading.Event()

    def spend(creds: PersonCredentials, _ask: object) -> None:
        began.set()
        time.sleep(0.2)
        logins.Tokens().save("questrade", creds.person_id, "the-new-token")

    brokers(spend)
    post(page, "/refresh")
    assert began.wait(5)
    service.live.stop()
    assert logins.Tokens().get("questrade", person) == "the-new-token"


# ---- logins --------------------------------------------------------------------


def test_a_secret_goes_in_and_never_comes_out(page: Browser, capfd):
    status, said = post(
        page,
        "/people",
        name="Alex",
        email="alex@example.com",
        password="invented-pass",
        questrade="invented-seed",
    )
    assert status == 200
    [person] = get(page, "/people")["people"]
    assert person == {
        "id": person["id"],
        "name": "Alex",
        "email": "alex@example.com",
        "questrade": True,
    }
    assert "invented" not in json.dumps(said) + json.dumps(person) + "".join(capfd.readouterr())
    [creds] = logins.credentials()
    assert creds.wealthsimple_password and creds.questrade_refresh_token
    assert creds.wealthsimple_password.reveal() == "invented-pass"
    assert creds.questrade_refresh_token.reveal() == "invented-seed"


def test_another_email_needs_its_password_and_ends_the_old_session():
    person = alex()
    tokens = logins.Tokens()
    tokens.save("wealthsimple", person, "old-session")
    with pytest.raises(errors.UserError, match="password for this email"):
        logins.save(person, name="Alex", email="other@example.com")
    assert logins.people()[0].email == "alex@example.com"
    assert tokens.get("wealthsimple", person) == "old-session"
    logins.save(person, name="Alex", email="other@example.com", password="another")
    assert tokens.get("wealthsimple", person) is None
    tokens.save("wealthsimple", person, "stuck")
    logins.save(person, name="Alex", password="typed again")
    assert tokens.get("wealthsimple", person) is None


def test_a_new_questrade_token_takes_over_from_the_one_in_use():
    person = alex(questrade="seed-one")
    tokens = logins.Tokens()
    tokens.save("questrade", person, "rotated")
    logins.save(person, name="Alex")
    assert tokens.get("questrade", person) == "rotated"
    logins.save(person, name="Alex", questrade="seed-two")
    assert tokens.get("questrade", person) is None
    logins.save(person, name="Alex", questrade="")
    assert logins.credentials()[0].questrade_refresh_token is None


@pytest.mark.parametrize(
    "login",
    [
        {"name": ""},
        {"name": "Alex"},
        {"name": "Alex", "email": "a@example.com"},
        {"name": "Alex", "password": "x", "questrade": "t"},
    ],
)
def test_half_a_login_is_refused(page: Browser, login: dict[str, str]):
    assert post(page, "/people", **login)[0] == 400
    assert logins.people() == ()


def test_removing_someone_removes_all_of_theirs(page: Browser, brokers, portfolio_folder: Path):
    first = alex(questrade="seed-one")
    second = alex(name="Sam", email="sam@example.com")
    logins.Tokens().save("questrade", first, "rotated")
    logins.choose(tax={first: logins.TAX_TABLE.brackets[0].key})
    refresh(page)
    assert page.ask("DELETE", f"/api/portfolio/people?id={first}")[0].status == 200
    assert [p["id"] for p in get(page)["people"]] == [second]
    assert not [name for name in vault._load() if first in name]
    assert first not in logins.choices().tax
    page.ask("DELETE", f"/api/portfolio/people?id={second}")
    assert not (portfolio_folder / "snapshot.enc").exists()
    assert get(page)["freshness"]["demo"]
    assert post(page, "/people", id=second, name="Sam")[0] == 404


def test_removing_someone_also_removes_balances_that_cannot_be_read(
    page: Browser, brokers, portfolio_folder: Path
):
    person = alex()
    refresh(page)
    (portfolio_folder / "snapshot.enc").write_bytes(b"damaged" * 20)
    service.live.remove(person)
    assert not (portfolio_folder / "snapshot.enc").exists()


def _full_disk(*_: object) -> None:
    raise OSError("No space left on device")


def test_nothing_is_signed_in_to_while_nothing_can_be_saved(monkeypatch):
    person = alex(questrade="seed-one")
    tokens = logins.Tokens()
    tokens.save("questrade", person, "in-use")
    with monkeypatch.context() as broken:
        broken.setattr(vault, "put", _full_disk)
        with pytest.raises(errors.UserError, match="make some space"):
            tokens.get("questrade", person)
    assert tokens.get("questrade", person) == "in-use"


@pytest.mark.parametrize("closing", [False, True])
def test_a_token_the_disk_refused_is_not_lost(monkeypatch, closing: bool):
    person = alex(questrade="seed-one")
    logins.Tokens().save("questrade", person, "spent")
    with monkeypatch.context() as broken:
        broken.setattr(vault, "put", _full_disk)
        with pytest.raises(errors.UserError):
            logins.Tokens().save("questrade", person, "the-only-good-one")
        with pytest.raises(errors.UserError):
            logins.Tokens().get("questrade", person)
    if closing:
        service.live.stop()
        logins._unsaved.clear()
    assert logins.Tokens().get("questrade", person) == "the-only-good-one"


def test_twenty_tokens_saved_at_once_are_all_kept():
    together = threading.Barrier(20)

    def save(n: int) -> None:
        together.wait()
        logins.Tokens().save("questrade", f"person-{n}", f"token-{n}")

    threads = [threading.Thread(target=save, args=(n,)) for n in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    tokens = logins.Tokens()
    assert [tokens.get("questrade", f"person-{n}") for n in range(20)] == [
        f"token-{n}" for n in range(20)
    ]


def test_a_token_waits_for_another_program_saving_one(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    other = files.try_lock(tmp_path / "vault.lock")
    assert other is not None
    saving = threading.Thread(target=logins.Tokens().save, args=("questrade", "a", "token-a"))
    saving.start()
    saving.join(0.2)
    assert saving.is_alive()
    other.close()
    saving.join(10)
    assert logins.Tokens().get("questrade", "a") == "token-a"


def test_nothing_of_it_is_in_the_folder_that_may_be_synced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.undo()
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path / "here")
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path / "synced")
    assert service.folder().is_relative_to(tmp_path / "here")


# ---- importing from MoneyTor ---------------------------------------------------


@pytest.fixture
def old(tmp_path: Path) -> Path:
    """An invented MoneyTor folder whose data lives in another one."""
    from moneytor.persistence import SnapshotCache

    folder, data = tmp_path / "moneytor", tmp_path / "synced"
    (folder / ".cache").mkdir(parents=True)
    data.mkdir()
    (folder / ".env").write_text(
        "MONEYTOR_DISPLAY_CURRENCY=USD\n"
        "MONEYTOR__casey__NAME=Casey\n"
        "MONEYTOR__casey__QUESTRADE_REFRESH_TOKEN=invented-seed\n"
        "MONEYTOR__sam__WEALTHSIMPLE_EMAIL=sam@example.com\n"
        "MONEYTOR__sam__WEALTHSIMPLE_PASSWORD=invented-pass\n",
        encoding="utf-8",
    )
    (folder / ".cache" / "storage.json").write_text(json.dumps({"data_directory": str(data)}))
    (data / "tokens.json").write_text(
        json.dumps({"questrade": {"casey": "rotated-1"}, "wealthsimple": {"sam": "session-1"}})
    )
    key = logins.TAX_TABLE.brackets[2].key
    (data / "preferences.json").write_text(json.dumps({"tax_brackets": {"casey": key}}))
    (data / "sectors.json").write_text(json.dumps({"ABC": "Energy"}))
    SnapshotCache(data / "snapshot.json", seal=bytes, unseal=bytes).save(
        demo_people(), CAD, as_of="2026-01-02 03:04", usd_cad=Decimal("1.4")
    )
    return folder


def _files(folder: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in folder.parent.rglob("*") if p.is_file()}


def test_everything_comes_over_and_the_old_folder_is_untouched(old: Path, portfolio_folder: Path):
    before = _files(old)
    found = import_old.read(old)
    assert found.summary()[:4] == [
        "2 people", "1 Wealthsimple logins", "1 Questrade logins", "2 broker sessions",
    ]  # fmt: skip
    assert "invented" not in repr(found)
    assert import_old.bring_in(found) == (2, 0)
    assert _files(old) == before
    assert [p.name for p in logins.people()] == ["Casey", "Sam"]
    tokens = logins.Tokens()
    assert tokens.get("questrade", "casey") == "rotated-1"
    assert tokens.get("wealthsimple", "sam") == "session-1"
    assert logins.choices().currency is Currency.USD
    assert logins.choices().tax == {"casey": logins.TAX_TABLE.brackets[2].key}
    now = service.live.current()
    assert (now.as_of, now.usd_cad, now.saved) == ("2026-01-02 03:04", Decimal("1.4"), True)
    assert (portfolio_folder / "sectors.json").exists()


def test_a_second_import_never_goes_back_in_time(old: Path):
    import_old.bring_in(import_old.read(old))
    tokens = logins.Tokens()
    tokens.save("questrade", "casey", "rotated-2")
    logins.choose(currency="CAD", tax={"casey": logins.TAX_TABLE.brackets[5].key})
    logins.save("sam", name="Samantha", email="new@example.com", password="newer")
    assert import_old.bring_in(import_old.read(old)) == (0, 2), "and it says so"
    assert tokens.get("questrade", "casey") == "rotated-2"
    assert tokens.get("wealthsimple", "sam") is None, "a session of the email they left"
    assert logins.people()[1].name == "Samantha"
    assert logins.choices().currency is CAD
    assert logins.choices().tax == {"casey": logins.TAX_TABLE.brackets[5].key}


def test_blank_lines_and_spaces_do_not_lose_the_tokens(old: Path):
    (old / ".env").write_text(
        'MONEYTOR__casey__QUESTRADE_REFRESH_TOKEN=" invented-seed "\n'
        "MONEYTOR__casey__WEALTHSIMPLE_EMAIL=\n"
        "MONEYTOR__casey__WEALTHSIMPLE_PASSWORD=\n"
        'MONEYTOR__sam__WEALTHSIMPLE_EMAIL=" sam@example.com"\n'
        'MONEYTOR__sam__WEALTHSIMPLE_PASSWORD=" spaces count "\n',
        encoding="utf-8",
    )
    assert import_old.bring_in(import_old.read(old)) == (2, 0)
    assert logins.Tokens().get("questrade", "casey") == "rotated-1"
    password = logins.credentials()[1].wealthsimple_password
    assert password and password.reveal() == " spaces count "


def test_a_token_moneytor_used_while_the_question_waited_is_the_one_copied(
    old: Path, monkeypatch, tmp_path
):
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)

    def answer(_question: str) -> str:
        (tmp_path / "synced" / "tokens.json").write_text(
            json.dumps({"questrade": {"casey": "rotated-2"}})
        )
        return "yes"

    monkeypatch.setattr("builtins.input", answer)
    assert app.main(["--import-moneytor", str(old)]) == 0
    assert logins.Tokens().get("questrade", "casey") == "rotated-2"


def test_an_import_that_stopped_can_be_finished(old: Path, monkeypatch):
    def full(*_: object) -> None:
        raise vault.VaultLocked("stopped")

    with monkeypatch.context() as broken:
        broken.setattr(logins.Tokens, "save", full)
        with pytest.raises(vault.VaultLocked):
            import_old.bring_in(import_old.read(old))
    import_old.bring_in(import_old.read(old))
    assert logins.Tokens().get("questrade", "casey") == "rotated-1"


@pytest.mark.parametrize(
    ("spoil", "said"),
    [
        (lambda f: (f / ".env").unlink(), "not MoneyTor's folder"),
        (lambda f: (f / ".cache/storage-move.json").write_text("{}"), "not finished moving"),
        (lambda f: (f.parent / "synced").rename(f.parent / "away"), "not available"),
        (lambda f: (f.parent / "synced/tokens.json").write_text("{"), "cannot be read"),
        (lambda f: (f.parent / "synced/sectors.json").write_text("["), "cannot be read"),
        (lambda f: (f / ".env").write_text("MONEYTOR__a__NAME=A"), "has a problem"),
    ],
)
def test_a_folder_that_is_not_whole_is_refused(old: Path, spoil, said: str):
    spoil(old)
    with pytest.raises(errors.UserError, match=said):
        import_old.read(old)


@pytest.mark.parametrize(("typed", "people"), [("no", 0), ("yes", 2)])
def test_the_command_asks_first(old: Path, monkeypatch, capsys, tmp_path, typed: str, people: int):
    monkeypatch.setattr(paths, "local_dir", lambda: tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(typed + "\n"))
    assert app.main(["--import-moneytor", str(old)]) == (0 if people else 1)
    assert len(logins.people()) == people
    said = "".join(capsys.readouterr())
    assert "invented" not in said and "example.com" not in said and "Casey" not in said


def test_the_command_refuses_while_insight_is_open(old: Path, monkeypatch, capsys):
    monkeypatch.setattr(instance, "claim", lambda: instance.Running("http://127.0.0.1:1/", "0"))
    assert app.main(["--import-moneytor", str(old)]) == 1
    assert "Close InSight first" in capsys.readouterr().err
    assert logins.people() == ()


# ---- what the tab needs ----------------------------------------------------------


def test_a_row_says_its_gain_with_a_sign(page: Browser, brokers) -> None:
    alex()
    for worth, said in (("3300", "+10.0%"), ("2700", "-10.0%")):
        brokers(worth=worth)
        refresh(page)
        gains = {row["symbol"]: row["gain"] for row in get(page)["rows"]}
        assert gains["ABC"] == said
        assert gains["CASH:CAD"] is None


def test_the_page_can_bring_in_moneytor(page: Browser, old: Path, tmp_path: Path) -> None:
    for folder in ("moneytor", str(tmp_path / "none"), "~nobody-here/x", "/a\0b"):
        assert post(page, "/import", folder=folder)[0] == 400, folder
    status, said = post(page, "/import", folder=str(old))
    assert status == 200 and said["found"][0] == "2 people"
    assert not logins.people(), "looking copies nothing"
    status, said = post(page, "/import", folder=str(old), go=True)
    assert status == 200 and said["msg"] == "Done. People added: 2."
    assert [p["name"] for p in said["people"]] == ["Casey", "Sam"]
    for secret in ("rotated-1", "spaces count"):
        assert secret not in json.dumps(said)
