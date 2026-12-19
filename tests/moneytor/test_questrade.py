# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Questrade connector tests driven by httpx.MockTransport (no network)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from moneytor.connectors import (
    AuthError,
    Connector,
    ConnectorError,
    QuestradeConnector,
    RateLimitError,
)
from moneytor.domain import AccountType, AssetClass, Currency, Money
from tokens import MemoryTokens

API = "https://api01.iq.questrade.com/"

_ACCOUNTS = {"accounts": [{"type": "TFSA", "number": "26598145", "status": "Active"}]}
_POSITIONS = {
    "positions": [
        {
            "symbol": "AAPL",
            "symbolId": 8049,
            "openQuantity": 10,
            "currentMarketValue": 1950.50,
            "totalCost": 1500.00,
        }
    ]
}
_BALANCES = {
    "perCurrencyBalances": [
        {"currency": "CAD", "cash": 1000.00, "totalEquity": 1000.00},
        {"currency": "USD", "cash": 250.00, "totalEquity": 2200.50},
    ]
}
_SYMBOLS = {
    "symbols": [
        {
            "symbol": "AAPL",
            "symbolId": 8049,
            "currency": "USD",
            "securityType": "Stock",
            "description": "Apple Inc.",
            "industrySector": "Information Technology",
            "highPrice52": 200.00,
            "yield": 0.5,
        }
    ]
}

_TOKEN_OK = {
    "access_token": "access-xyz",
    "token_type": "Bearer",
    "expires_in": 1800,
    "refresh_token": "rotated-token-2",
    "api_server": API,
}


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/oauth2/token":
        return httpx.Response(200, json=_TOKEN_OK)
    if path == "/v1/accounts":
        return httpx.Response(200, json=_ACCOUNTS)
    if path.endswith("/positions"):
        return httpx.Response(200, json=_POSITIONS)
    if path.endswith("/balances"):
        return httpx.Response(200, json=_BALANCES)
    if path == "/v1/symbols":
        return httpx.Response(200, json=_SYMBOLS)
    return httpx.Response(404, json={"message": "not found"})


def _client(handler=_handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _connector(tmp_path: Path, handler=_handler) -> QuestradeConnector:
    store = MemoryTokens()
    return QuestradeConnector(
        person_id="casey",
        seed_refresh_token="seed-token-1",
        token_store=store,
        client=_client(handler),
    )


# --------------------------------------------------------------------------- #
# Auth & token rotation
# --------------------------------------------------------------------------- #


def test_connector_satisfies_protocol(tmp_path: Path) -> None:
    assert isinstance(_connector(tmp_path), Connector)


def test_authenticate_persists_rotated_token(tmp_path: Path) -> None:
    store = MemoryTokens()
    connector = QuestradeConnector(
        person_id="casey",
        seed_refresh_token="seed-token-1",
        token_store=store,
        client=_client(),
    )
    connector.authenticate()
    assert store.get("questrade", "casey") == "rotated-token-2"


def test_cached_token_preferred_over_seed(tmp_path: Path) -> None:
    store = MemoryTokens()
    store.save("questrade", "casey", "cached-token")
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            captured.append(dict(request.url.params)["refresh_token"])
        return _handler(request)

    connector = QuestradeConnector(
        person_id="casey",
        seed_refresh_token="seed-token-1",
        token_store=store,
        client=_client(handler),
    )
    connector.authenticate()
    assert captured == ["cached-token"]


def test_stale_cache_falls_back_to_seed(tmp_path: Path) -> None:
    store = MemoryTokens()
    store.save("questrade", "casey", "stale-cached-token")
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            token = dict(request.url.params)["refresh_token"]
            captured.append(token)
            if token == "stale-cached-token":
                return httpx.Response(400, json={"error": "invalid_grant"})
        return _handler(request)

    connector = QuestradeConnector(
        person_id="casey",
        seed_refresh_token="seed-token-1",
        token_store=store,
        client=_client(handler),
    )
    connector.authenticate()

    # Stale cache tried first, then the seed; the rotated token overwrites cache.
    assert captured == ["stale-cached-token", "seed-token-1"]
    assert store.get("questrade", "casey") == "rotated-token-2"


def test_auth_400_with_only_seed_raises_auth_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    with pytest.raises(AuthError):
        _connector(tmp_path, handler).authenticate()


def test_auth_401_raises_auth_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "bad token"})

    with pytest.raises(AuthError):
        _connector(tmp_path, handler).authenticate()


def test_missing_seed_raises_auth_error(tmp_path: Path) -> None:
    connector = QuestradeConnector(
        person_id="casey",
        seed_refresh_token="",
        token_store=MemoryTokens(),
        client=_client(),
    )
    with pytest.raises(AuthError, match="No Questrade refresh token"):
        connector.authenticate()


# --------------------------------------------------------------------------- #
# Fetch & mapping
# --------------------------------------------------------------------------- #


def test_fetch_before_authenticate_raises(tmp_path: Path) -> None:
    with pytest.raises(ConnectorError, match="authenticate"):
        _connector(tmp_path).fetch_accounts()


def test_fetch_accounts_maps_payload(tmp_path: Path) -> None:
    connector = _connector(tmp_path)
    connector.authenticate()
    accounts = connector.fetch_accounts()

    assert len(accounts) == 1
    account = accounts[0]
    assert account.id == "26598145"
    assert account.account_type is AccountType.TFSA
    # Primary cash is CAD; USD cash becomes a synthetic CASH holding.
    assert account.cash == Money.of("1000.00", Currency.CAD)

    aapl = next(h for h in account.holdings if h.symbol == "AAPL")
    assert aapl.name == "Apple Inc."
    assert aapl.sector == "Information Technology"
    assert aapl.high_52w == Money.of("200.00", Currency.USD)
    assert aapl.dividend_yield == Decimal("0.005")  # 0.5% reported as a percent
    assert aapl.asset_class is AssetClass.EQUITY
    assert aapl.quantity == Decimal("10")
    assert aapl.market_value == Money.of("1950.50", Currency.USD)

    usd_cash = next(h for h in account.holdings if h.symbol == "CASH:USD")
    assert usd_cash.asset_class is AssetClass.CASH
    assert usd_cash.market_value == Money.of("250.00", Currency.USD)


def test_null_questrade_numbers_do_not_abort_the_refresh(tmp_path: Path) -> None:
    # Questrade sends null for a figure it does not have. Each of these used
    # to stop the whole refresh with "Invalid number".
    position = {
        **_POSITIONS["positions"][0],
        "openQuantity": None,
        "totalCost": None,
        "currentMarketValue": None,
    }
    balances = {"perCurrencyBalances": [{"currency": "CAD", "cash": None}]}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/positions"):
            return httpx.Response(200, json={"positions": [position]})
        if request.url.path.endswith("/balances"):
            return httpx.Response(200, json=balances)
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    account = connector.fetch_accounts()[0]
    aapl = next(h for h in account.holdings if h.symbol == "AAPL")
    assert aapl.quantity == Decimal("0")
    assert aapl.book_value == Money.of("0", Currency.USD)
    assert aapl.market_value == Money.of("0", Currency.USD)
    assert account.cash == Money.of("0", Currency.CAD)


def test_rate_limit_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("moneytor.connectors.questrade.time.sleep", lambda _seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/accounts":
            return httpx.Response(429, json={"message": "slow down"})
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    with pytest.raises(RateLimitError):
        connector.fetch_accounts()


@pytest.mark.parametrize(
    ("questrade_type", "expected"),
    [
        ("FHSA", AccountType.FHSA),
        ("RESP", AccountType.RESP),
        ("FRESP", AccountType.RESP),
        ("LIRA", AccountType.LIRA),
        ("RRIF", AccountType.RRIF),
        ("LIF", AccountType.RRIF),
        ("SRRSP", AccountType.SPOUSAL_RRSP),
    ],
)
def test_registered_account_types_are_recognised(
    tmp_path: Path, questrade_type: str, expected: AccountType
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/accounts"):
            return httpx.Response(
                200,
                json={"accounts": [{"type": questrade_type, "number": "1", "status": "Active"}]},
            )
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    assert connector.fetch_accounts()[0].account_type is expected


def test_unknown_account_type_is_other_not_cash(tmp_path: Path, caplog) -> None:
    # It used to default to CASH, filing any registered account we hadn't
    # listed as non-registered.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/accounts"):
            return httpx.Response(
                200, json={"accounts": [{"type": "NEWTYPE", "number": "1", "status": "Active"}]}
            )
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    assert connector.fetch_accounts()[0].account_type is AccountType.OTHER
    assert "NEWTYPE" in caplog.text


# --------------------------------------------------------------------------- #
# Edge cases: odd payloads and failed requests
# --------------------------------------------------------------------------- #


def _with(overrides: dict[str, httpx.Response]):
    """The default handler, with some paths answered differently."""

    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, response in overrides.items():
            if request.url.path.endswith(suffix):
                return response
        return _handler(request)

    return handler


def test_zero_high_and_yield_mean_not_reported(tmp_path: Path) -> None:
    symbols = {"symbols": [{**_SYMBOLS["symbols"][0], "highPrice52": 0, "yield": 0}]}
    connector = _connector(tmp_path, _with({"/v1/symbols": httpx.Response(200, json=symbols)}))
    connector.authenticate()
    aapl = next(h for h in connector.fetch_accounts()[0].holdings if h.symbol == "AAPL")
    assert aapl.high_52w is None
    assert aapl.dividend_yield is None
    assert connector.institution.value == "questrade"


def test_auth_response_without_tokens_is_rejected(tmp_path: Path) -> None:
    bad = httpx.Response(200, json={"access_token": "only-this"})
    connector = _connector(tmp_path, _with({"/oauth2/token": bad}))
    with pytest.raises(AuthError, match="missing expected fields"):
        connector.authenticate()


def test_network_failure_during_auth_is_a_connector_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(ConnectorError, match="auth request failed"):
        _connector(tmp_path, handler).authenticate()


def test_position_without_symbol_info_is_an_error(tmp_path: Path) -> None:
    connector = _connector(
        tmp_path, _with({"/v1/symbols": httpx.Response(200, json={"symbols": []})})
    )
    connector.authenticate()
    with pytest.raises(ConnectorError, match="Missing symbol info"):
        connector.fetch_accounts()


def test_cash_in_an_unsupported_currency_is_ignored(tmp_path: Path) -> None:
    balances = {"perCurrencyBalances": [{"currency": "EUR", "cash": 10}, {"cash": 5}]}
    empty = {"positions": []}
    connector = _connector(
        tmp_path,
        _with(
            {
                "/balances": httpx.Response(200, json=balances),
                "/positions": httpx.Response(200, json=empty),
            }
        ),
    )
    connector.authenticate()
    account = connector.fetch_accounts()[0]
    assert account.cash == Money.of("0", Currency.CAD)
    assert account.holdings == ()


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, AuthError), (500, ConnectorError)],
)
def test_api_errors_map_to_connector_errors(
    tmp_path: Path, status: int, error: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("moneytor.connectors.questrade.time.sleep", lambda _seconds: None)
    connector = _connector(tmp_path, _with({"/v1/accounts": httpx.Response(status, json={})}))
    connector.authenticate()
    with pytest.raises(error):
        connector.fetch_accounts()


def test_network_failure_during_fetch_is_a_connector_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/accounts":
            raise httpx.ReadTimeout("slow", request=request)
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    with pytest.raises(ConnectorError, match="request to v1/accounts failed"):
        connector.fetch_accounts()


@pytest.mark.parametrize(
    "server",
    [
        "https://example.com/",
        "http://api01.iq.questrade.com/",
        "https://questrade.com.example.com/",
        "https://notquestrade.com/",
        "https://user@api01.iq.questrade.com/",
        "https://api01.iq.questrade.com:8443/",
        "",
        None,
    ],
)
def test_the_access_token_goes_to_questrade_only(tmp_path: Path, server: object) -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(
            200, json={"access_token": "a", "refresh_token": "fresh", "api_server": server}
        )

    connector = _connector(tmp_path, handler)
    with pytest.raises(AuthError, match="not its own"):
        connector.authenticate()
    assert asked == ["login.questrade.com"]


def test_a_new_token_is_kept_even_when_the_rest_of_the_answer_is_bad() -> None:
    tokens = MemoryTokens()
    answer = httpx.Response(200, json={"refresh_token": "fresh"})
    connector = QuestradeConnector(
        "casey",
        "seed",
        tokens,
        client=httpx.Client(transport=httpx.MockTransport(lambda _: answer)),
    )
    with pytest.raises(AuthError, match="missing expected"):
        connector.authenticate()
    assert tokens.get("questrade", "casey") == "fresh"


def test_a_passing_server_error_is_tried_again_and_a_lasting_one_says_where(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("moneytor.connectors.questrade.time.sleep", lambda _seconds: None)
    failures = 2

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal failures
        if request.url.path.endswith("/positions") and failures:
            failures -= 1
            return httpx.Response(500)
        return _handler(request)

    connector = _connector(tmp_path, handler)
    connector.authenticate()
    assert connector.fetch_accounts()
    failures = 99
    with pytest.raises(ConnectorError, match=r"^Questrade returned HTTP 500 \(positions\)\.$"):
        connector.fetch_accounts()


def test_a_failed_sign_in_is_not_repeated(tmp_path: Path) -> None:
    """The token works once: the server may have spent it before it failed."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(500)

    with pytest.raises(ConnectorError, match="sign-in"):
        _connector(tmp_path, handler).authenticate()
    assert asked == ["/oauth2/token"]
