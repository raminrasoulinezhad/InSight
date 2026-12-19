# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Wealthsimple connector tests via httpx.MockTransport (no network).

Validates the auth state machine (refresh, password grant, OTP-challenge retry,
identity lookup) and the GraphQL account/position/balance mapping against the
validated-but-unofficial API shapes.
"""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from moneytor.config.secret import Secret
from moneytor.connectors import (
    AuthError,
    Connector,
    ConnectorError,
    WealthsimpleConnector,
)
from moneytor.domain import AccountType, AssetClass, Currency, Money
from tokens import MemoryTokens

_TOKEN_OK = {"access_token": "acc", "refresh_token": "refresh-2", "expires_in": 3600}
_IDENTITY = {"identity_canonical_id": "identity-1"}

_ACCOUNTS = {
    "data": {
        "identity": {
            "accounts": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "edges": [
                    {"node": {"id": "tfsa-1", "type": "tfsa", "currency": "CAD", "status": "open"}},
                    {
                        "node": {
                            "id": "old-1",
                            "type": "rrsp",
                            "currency": "CAD",
                            "status": "closed",
                        }
                    },
                ],
            }
        }
    }
}
_POSITIONS = {
    "data": {
        "identity": {
            "financials": {
                "current": {
                    "positions": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "edges": [
                            {
                                "node": {
                                    "quantity": "20",
                                    "accounts": [{"id": "tfsa-1"}],
                                    "bookValue": {"amount": "600.00", "currency": "CAD"},
                                    "totalValue": {"amount": "720.00", "currency": "CAD"},
                                    "security": {
                                        "id": "sec-veqt",
                                        "securityType": "ETF",
                                        "stock": {
                                            "symbol": "VEQT",
                                            "name": "Vanguard All-Equity ETF",
                                            "primaryExchange": "TSX",
                                        },
                                    },
                                }
                            }
                        ],
                    }
                }
            }
        }
    }
}
_BALANCES = {
    "data": {
        "accounts": [
            {
                "id": "tfsa-1",
                "custodianAccounts": [
                    {
                        "financials": {
                            "balance": [
                                {"securityId": "sec-c-cad", "quantity": "500.00"},
                                {"securityId": "sec-s-veqt", "quantity": "20"},
                            ]
                        }
                    }
                ],
            }
        ]
    }
}

_MARKET_DATA = {"data": {"security": {"id": "sec-veqt", "fundamentals": {"high52Week": "40.00"}}}}

_GRAPHQL_RESPONSES = {
    "Accounts": _ACCOUNTS,
    "Positions": _POSITIONS,
    "Balances": _BALANCES,
    "SecurityMarketData": _MARKET_DATA,
}


def _data_handler(request: httpx.Request) -> httpx.Response | None:
    """Serve token-info + GraphQL data routes (shared by the happy-path tests)."""
    path = request.url.path
    if path.endswith("/oauth/v2/token/info"):
        return httpx.Response(200, json=_IDENTITY)
    if path.endswith("/graphql"):
        operation = json.loads(request.content)["operationName"]
        return httpx.Response(200, json=_GRAPHQL_RESPONSES[operation])
    return None


def _connector(handler, tmp_path: Path, otp_provider=None) -> WealthsimpleConnector:
    return WealthsimpleConnector(
        person_id="casey",
        email="r@example.com",
        password=Secret("pw"),
        otp_provider=otp_provider,
        token_store=MemoryTokens(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #


def test_connector_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(_connector(lambda r: httpx.Response(200, json={}), tmp_path), Connector)


def test_password_login_without_2fa(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        return _data_handler(request) or httpx.Response(404)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    accounts = connector.fetch_accounts()
    assert accounts[0].account_type is AccountType.TFSA


def test_otp_challenge_then_retry_with_code(tmp_path: Path) -> None:
    calls = {"token": 0}
    seen_codes: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            calls["token"] += 1
            seen_codes.append(request.headers.get("x-wealthsimple-otp"))
            if calls["token"] == 1:
                return httpx.Response(401, headers={"x-wealthsimple-otp": "required; method=app"})
            return httpx.Response(200, json=_TOKEN_OK)
        return _data_handler(request) or httpx.Response(404)

    connector = _connector(handler, tmp_path, otp_provider=lambda: "123456")
    connector.authenticate()
    assert calls["token"] == 2
    assert seen_codes == [None, "123456"]
    assert connector.fetch_accounts()[0].id == "tfsa-1"


def test_otp_required_but_no_provider_raises(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"x-wealthsimple-otp": "required"})

    with pytest.raises(AuthError, match="no otp_provider"):
        _connector(handler, tmp_path).authenticate()


def test_stored_refresh_token_skips_password_login(tmp_path: Path) -> None:
    store = MemoryTokens()
    store.save("wealthsimple", "casey", "stored-refresh")
    grants: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            grants.append(json.loads(request.content)["grant_type"])
            return httpx.Response(200, json=_TOKEN_OK)
        return _data_handler(request) or httpx.Response(404)

    connector = WealthsimpleConnector(
        person_id="casey",
        email="r@example.com",
        password=Secret("pw"),
        token_store=store,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    connector.authenticate()
    assert grants == ["refresh_token"]  # never fell back to password


def test_bad_credentials_raise_auth_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)  # 401 with no OTP header => bad creds

    with pytest.raises(AuthError):
        _connector(handler, tmp_path).authenticate()


def test_missing_identity_raises_auth_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        if request.url.path.endswith("/oauth/v2/token/info"):
            return httpx.Response(200, json={})  # no identity_canonical_id
        return httpx.Response(404)

    with pytest.raises(AuthError, match="identity"):
        _connector(handler, tmp_path).authenticate()


# --------------------------------------------------------------------------- #
# Fetch & mapping
# --------------------------------------------------------------------------- #


def _authenticated(tmp_path: Path) -> WealthsimpleConnector:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        return _data_handler(request) or httpx.Response(404)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    return connector


def test_fetch_before_authenticate_raises(tmp_path: Path) -> None:
    connector = _connector(lambda r: httpx.Response(200, json={}), tmp_path)
    with pytest.raises(ConnectorError, match="authenticate"):
        connector.fetch_accounts()


def test_closed_accounts_are_filtered_out(tmp_path: Path) -> None:
    accounts = _authenticated(tmp_path).fetch_accounts()
    assert [a.id for a in accounts] == ["tfsa-1"]  # 'old-1' is closed


def test_maps_positions_and_cash(tmp_path: Path) -> None:
    account = _authenticated(tmp_path).fetch_accounts()[0]
    assert account.cash == Money.of("500.00", Currency.CAD)
    veqt = account.holdings[0]
    assert veqt.symbol == "VEQT"
    assert veqt.name == "Vanguard All-Equity ETF"
    assert veqt.high_52w == Money.of("40.00", Currency.CAD)  # from fundamentals
    assert veqt.exchange == "TSX"
    assert veqt.asset_class is AssetClass.ETF
    assert veqt.quantity == Decimal("20")
    assert veqt.book_value == Money.of("600.00", Currency.CAD)
    assert veqt.market_value == Money.of("720.00", Currency.CAD)


def _handler_with(overrides: dict[str, object]):
    """A data handler serving the standard payloads with some replaced."""
    responses = {**_GRAPHQL_RESPONSES, **overrides}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        if request.url.path.endswith("/oauth/v2/token/info"):
            return httpx.Response(200, json=_IDENTITY)
        if request.url.path.endswith("/graphql"):
            operation = json.loads(request.content)["operationName"]
            return httpx.Response(200, json=responses[operation])
        return httpx.Response(404)

    return handler


def _positions_with_security(security: object) -> dict:
    """The standard Positions payload with the position's `security` replaced."""
    payload = copy.deepcopy(_POSITIONS)
    node = payload["data"]["identity"]["financials"]["current"]["positions"]["edges"][0]["node"]
    node["security"] = security
    return payload


def _fetch_one(tmp_path: Path, overrides: dict[str, object]):
    connector = _connector(_handler_with(overrides), tmp_path)
    connector.authenticate()
    return connector.fetch_accounts()[0].holdings[0]


def test_null_security_degrades_instead_of_crashing(tmp_path: Path) -> None:
    # Wealthsimple's schema makes every nested object nullable. A null security
    # must leave a usable placeholder holding rather than raise.
    holding = _fetch_one(tmp_path, {"Positions": _positions_with_security(None)})

    assert holding.symbol == "UNKNOWN"
    assert holding.name == ""
    assert holding.exchange == ""
    assert holding.asset_class is AssetClass.OTHER
    # The money that *was* present still survives.
    assert holding.market_value == Money.of("720.00", Currency.CAD)


def test_null_stock_falls_back_to_the_security_id(tmp_path: Path) -> None:
    security = {"id": "sec-veqt", "securityType": "ETF", "stock": None}
    holding = _fetch_one(tmp_path, {"Positions": _positions_with_security(security)})

    assert holding.symbol == "sec-veqt"  # no stock block, so the id identifies it
    assert holding.name == ""
    assert holding.asset_class is AssetClass.ETF  # read off the security, not the stock


@pytest.mark.parametrize(
    "market_data",
    [
        {"data": {"security": None}},
        {"data": {"security": {"id": "sec-veqt", "fundamentals": None}}},
        {"data": {"security": {"id": "sec-veqt", "fundamentals": {"high52Week": None}}}},
        {"data": {}},
        # Not just null — a nested field of the *wrong type* must degrade too.
        # This one used to raise AttributeError straight through the fetch,
        # because `fundamentals or {}` keeps a truthy non-dict and AttributeError
        # is not a ConnectorError, so the best-effort handler never caught it.
        {"data": {"security": {"id": "sec-veqt", "fundamentals": "unavailable"}}},
    ],
)
def test_missing_fundamentals_leave_the_52_week_high_unset(
    tmp_path: Path, market_data: dict
) -> None:
    # 52-week high is best-effort: absent means the column shows "—", not a crash.
    holding = _fetch_one(tmp_path, {"SecurityMarketData": market_data})

    assert holding.high_52w is None
    assert holding.symbol == "VEQT"  # everything else still maps


def test_graphql_errors_raise_fetch_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        if request.url.path.endswith("/oauth/v2/token/info"):
            return httpx.Response(200, json=_IDENTITY)
        if request.url.path.endswith("/graphql"):
            return httpx.Response(200, json={"errors": [{"message": "boom"}]})
        return httpx.Response(404)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    with pytest.raises(ConnectorError, match="errors"):
        connector.fetch_accounts()


# --------------------------------------------------------------------------- #
# Edge cases: odd payloads, paging, and failed requests
# --------------------------------------------------------------------------- #


def test_institution_is_wealthsimple(tmp_path: Path) -> None:
    assert _connector(lambda r: httpx.Response(404), tmp_path).institution.value == "wealthsimple"


def test_a_rejected_stored_token_falls_back_to_the_password(tmp_path: Path) -> None:
    store = MemoryTokens()
    store.save("wealthsimple", "casey", "expired")
    grants: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth/v2/token"):
            grant = json.loads(request.content)["grant_type"]
            grants.append(grant)
            if grant == "refresh_token":
                return httpx.Response(400)
            return httpx.Response(200, json={"access_token": "acc"})  # no refresh token
        return _data_handler(request) or httpx.Response(404)

    connector = WealthsimpleConnector(
        person_id="casey",
        email="r@example.com",
        password=Secret("pw"),
        token_store=store,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    connector.authenticate()
    assert grants == ["refresh_token", "password"]
    assert store.get("wealthsimple", "casey") == "expired"  # nothing new to store


def test_an_empty_2fa_code_is_refused(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"x-wealthsimple-otp": "required"})

    with pytest.raises(AuthError, match="No 2FA code"):
        _connector(handler, tmp_path, otp_provider=lambda: "").authenticate()


def test_a_token_response_without_access_token_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AuthError, match="missing access_token"):
        _connector(lambda r: httpx.Response(200, json={}), tmp_path).authenticate()


@pytest.mark.parametrize("failing", ["/oauth/v2/token", "/oauth/v2/token/info"])
def test_network_failures_during_login_are_connector_errors(tmp_path: Path, failing: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(failing):
            raise httpx.ConnectError("no route", request=request)
        if request.url.path.endswith("/oauth/v2/token"):
            return httpx.Response(200, json=_TOKEN_OK)
        return httpx.Response(404)

    with pytest.raises(ConnectorError, match="request failed"):
        _connector(handler, tmp_path).authenticate()


def test_no_open_accounts_means_nothing_to_fetch(tmp_path: Path) -> None:
    closed = copy.deepcopy(_ACCOUNTS)
    edges = closed["data"]["identity"]["accounts"]["edges"]
    closed["data"]["identity"]["accounts"]["edges"] = edges[1:]
    connector = _connector(_handler_with({"Accounts": closed}), tmp_path)
    connector.authenticate()
    assert connector.fetch_accounts() == ()


def _page(payload: dict, path: tuple[str, ...], *, more: bool) -> dict:
    """A copy of ``payload`` whose connection at ``path`` says whether more pages follow."""
    page = copy.deepcopy(payload)
    node = page["data"]
    for key in path:
        node = node[key]
    node["pageInfo"] = {"hasNextPage": more, "endCursor": "next" if more else None}
    return page


def test_accounts_and_positions_are_read_across_pages(tmp_path: Path) -> None:
    pages = {
        "Accounts": [
            _page(_ACCOUNTS, ("identity", "accounts"), more=True),
            _page(_ACCOUNTS, ("identity", "accounts"), more=False),
        ],
        "Positions": [
            _page(_POSITIONS, ("identity", "financials", "current", "positions"), more=True),
            _page(_POSITIONS, ("identity", "financials", "current", "positions"), more=False),
        ],
    }
    cursors: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/graphql"):
            body = json.loads(request.content)
            operation = body["operationName"]
            if operation in pages:
                cursors.append(body["variables"]["cursor"])
                return httpx.Response(200, json=pages[operation].pop(0))
        return _handler_with({})(request)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    accounts = connector.fetch_accounts()
    assert [a.id for a in accounts] == ["tfsa-1", "tfsa-1"]
    assert cursors == [None, "next", None, "next"]
    assert len(accounts[0].holdings) == 2  # one position from each page


def test_malformed_owners_and_balances_are_skipped(tmp_path: Path) -> None:
    positions = copy.deepcopy(_POSITIONS)
    node = positions["data"]["identity"]["financials"]["current"]["positions"]["edges"][0]["node"]
    node["accounts"] = ["not-a-dict", {"id": ""}, {"id": "tfsa-1"}]
    balances = {
        "data": {
            "accounts": [
                "not-a-dict",
                {"id": "tfsa-1", "custodianAccounts": [{"financials": {"balance": "n/a"}}]},
            ]
        }
    }
    connector = _connector(_handler_with({"Positions": positions, "Balances": balances}), tmp_path)
    connector.authenticate()
    account = connector.fetch_accounts()[0]
    assert account.cash == Money.zero(Currency.CAD)  # no readable balance
    assert [h.symbol for h in account.holdings] == ["VEQT"]


def test_a_failed_52_week_lookup_is_skipped(tmp_path: Path) -> None:
    holding = _fetch_one(tmp_path, {"SecurityMarketData": {"errors": [{"message": "x"}]}})
    assert holding.high_52w is None


@pytest.mark.parametrize(
    ("operation", "data"),
    [
        ("Accounts", {"identity": {"accounts": {"edges": "n/a"}}}),
        ("Accounts", {"identity": None}),
        ("Positions", {"identity": None}),
        ("Balances", {"accounts": None}),
    ],
)
@pytest.mark.parametrize("errors", [{}, {"errors": [{"message": "x"}]}])
def test_half_an_answer_is_a_failure_not_an_empty_account(
    tmp_path: Path, operation: str, data: object, errors: dict[str, object]
) -> None:
    connector = _connector(_handler_with({operation: {"data": data, **errors}}), tmp_path)
    connector.authenticate()
    with pytest.raises(ConnectorError, match=operation):
        connector.fetch_accounts()


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "unauthorized"), (429, "rate limit"), (500, "HTTP 500")],
)
def test_graphql_status_codes_map_to_errors(tmp_path: Path, status: int, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/graphql"):
            return httpx.Response(status)
        return _handler_with({})(request)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    with pytest.raises(ConnectorError, match=message):
        connector.fetch_accounts()


def test_a_graphql_network_failure_is_a_connector_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/graphql"):
            raise httpx.ReadTimeout("slow", request=request)
        return _handler_with({})(request)

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    with pytest.raises(ConnectorError, match="GraphQL Accounts failed"):
        connector.fetch_accounts()


def test_pages_that_never_end_are_an_error(tmp_path: Path) -> None:
    asked = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal asked
        if "graphql" in request.url.path:
            asked += 1
            page = {"pageInfo": {"hasNextPage": True, "endCursor": f"c{asked}"}, "edges": []}
            return httpx.Response(200, json={"data": {"identity": {"accounts": page}}})
        return httpx.Response(200, json={"access_token": "a", "identity_canonical_id": "i"})

    connector = _connector(handler, tmp_path)
    connector.authenticate()
    with pytest.raises(ConnectorError, match="last page"):
        connector.fetch_accounts()
    assert asked == 200


@pytest.mark.parametrize("status", [429, 500])
def test_a_busy_broker_is_not_sent_the_password(status: int) -> None:
    tokens = MemoryTokens()
    tokens.save("wealthsimple", "casey", "session")
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["grant_type"])
        return httpx.Response(status)

    connector = WealthsimpleConnector(
        "casey",
        "casey@example.com",
        Secret("pw"),
        tokens,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ConnectorError):
        connector.authenticate()
    assert sent == ["refresh_token"]


def test_an_access_token_never_shows_in_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "private\ntoken"})

    connector = WealthsimpleConnector(
        "casey",
        "casey@example.com",
        Secret("pw"),
        MemoryTokens(),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ConnectorError) as caught:
        connector.authenticate()
    assert "private" not in str(caught.value)
