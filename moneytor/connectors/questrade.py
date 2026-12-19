# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Questrade connector — official OAuth 2.0 API.

Auth flow (https://www.questrade.com/api/documentation):

1. A manually-issued *refresh token* (seeded via ``.env``) is exchanged at the
   login host for an ``access_token`` + ``api_server`` and a **new** refresh
   token (the old one is now invalid).
2. The rotated refresh token is persisted via :class:`TokenStore` so the next
   run can authenticate again.
3. Account/position/balance/symbol data is fetched from ``api_server`` and
   mapped into normalized domain models.

The ``httpx.Client`` is injectable so tests drive the connector with
``httpx.MockTransport`` and never touch the network.

``Any`` is used for decoded JSON nodes — these are external, loosely-typed API
payloads, validated as they are mapped into typed domain models below.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from moneytor.aggregation.normalize import normalize_sector
from moneytor.domain.enums import AccountType, AssetClass, Currency, Institution
from moneytor.domain.models import Account, Holding
from moneytor.domain.money import Money

from ._parse import account_type_for, to_text
from ._parse import to_currency as _currency
from ._parse import to_decimal as _decimal
from .errors import AuthError, ConnectorError, FetchError, RateLimitError
from .tokens import TokenStore

_LOG = logging.getLogger(__name__)
_LOGIN_HOST = "https://login.questrade.com"
# A refresh asks for every account, then its positions, balances and symbols.
# Questrade answers 429 when that burst is too fast, and now and then a 5xx; wait
# and retry before failing the whole fetch. Never the sign-in: its token works once.
_RETRY_WAITS = (1.0, 2.0, 4.0)
_INSTITUTION_KEY = Institution.QUESTRADE.value

_ACCOUNT_TYPES: dict[str, AccountType] = {
    "Cash": AccountType.CASH,
    "Margin": AccountType.MARGIN,
    "TFSA": AccountType.TFSA,
    "RRSP": AccountType.RRSP,
    "SRRSP": AccountType.SPOUSAL_RRSP,
    "FHSA": AccountType.FHSA,
    "RESP": AccountType.RESP,
    "FRESP": AccountType.RESP,
    "LIRA": AccountType.LIRA,
    "LRSP": AccountType.LIRA,
    "LRRSP": AccountType.LIRA,
    "RRIF": AccountType.RRIF,
    "RIF": AccountType.RRIF,
    "SRIF": AccountType.RRIF,
    "LRIF": AccountType.RRIF,
    "PRIF": AccountType.RRIF,
    "LIF": AccountType.RRIF,
}
_SECURITY_TYPES: dict[str, AssetClass] = {
    "Stock": AssetClass.EQUITY,
    "Etf": AssetClass.ETF,
    "Bond": AssetClass.FIXED_INCOME,
    "MutualFund": AssetClass.OTHER,
}


def _number(value: Any, where: str) -> Decimal:
    """A Questrade number, or zero when the field is JSON null.

    ``dict.get(key, 0)`` does not help: the key is present and its value is
    null. A lot with no cost, no quote, or no cash figure must not abort the
    refresh of every other account.
    """
    if value is None:
        return Decimal("0")
    return _decimal(value, where)


def _price(value: Any, currency: Currency) -> Money | None:
    """Build a per-share price Money, or None when the broker omits/zeroes it."""
    if value in (None, 0, "0", ""):
        return None
    return Money(_decimal(value, "highPrice52"), currency)


def _own_server(address: Any) -> str:
    """The address that will be sent the access token, if it is Questrade's."""
    url = urlsplit(str(address))
    host = url.hostname or ""
    if url.scheme != "https" or not host.endswith(".questrade.com") or url.netloc != host:
        raise AuthError("Questrade named a server that is not its own.")
    return f"https://{host}/"


@dataclass(frozen=True)
class _Session:
    access_token: str
    api_server: str


def _yield_fraction(value: Any) -> Decimal | None:
    """Questrade's ``yield`` is an annual percentage (1.23 → 1.23%); make it a
    fraction. None/zero/blank means the broker reports no dividend."""
    if value in (None, 0, "0", ""):
        return None
    return _decimal(value, "symbol.yield") / Decimal("100")


@dataclass(frozen=True)
class _SymbolInfo:
    currency: Currency
    asset_class: AssetClass
    name: str = ""
    sector: str = ""
    high_52w: Money | None = None
    dividend_yield: Decimal | None = None


class QuestradeConnector:
    """A :class:`Connector` for Questrade accounts."""

    def __init__(
        self,
        person_id: str,
        seed_refresh_token: str,
        token_store: TokenStore,
        client: httpx.Client | None = None,
        login_host: str = _LOGIN_HOST,
    ) -> None:
        self._person_id = person_id
        self._seed = seed_refresh_token
        self._token_store = token_store
        self._client = client or httpx.Client(timeout=30.0)
        self._login_host = login_host.rstrip("/")
        self._session: _Session | None = None

    @property
    def institution(self) -> Institution:
        return Institution.QUESTRADE

    # -- auth --------------------------------------------------------------- #

    def authenticate(self) -> None:
        # Prefer the rotated cache token, then fall back to the .env seed.
        # Refresh tokens are single-use, so a cached token can go stale (an
        # interrupted run, or the user re-seeding .env after revoking it). When
        # Questrade rejects it as a bad token, retry with the seed before giving
        # up; a successful seed refresh overwrites the stale cache, self-healing.
        cached = self._token_store.get(_INSTITUTION_KEY, self._person_id)
        candidates = list(dict.fromkeys(t for t in (cached, self._seed) if t))
        if not candidates:
            raise AuthError(f"No Questrade refresh token for {self._person_id!r}.")

        last_error: AuthError | None = None
        for token in candidates:
            try:
                data = self._refresh(token)
            except AuthError as exc:
                last_error = exc
                continue
            fields = data if isinstance(data, dict) else {}
            new_token = fields.get("refresh_token")
            if isinstance(new_token, str) and new_token:
                # Before anything else can fail: the one just used is spent.
                self._token_store.save(_INSTITUTION_KEY, self._person_id, new_token)
            if not new_token or "access_token" not in fields or "api_server" not in fields:
                raise AuthError("Questrade auth response missing expected fields.")
            self._session = _Session(
                access_token=str(fields["access_token"]),
                api_server=_own_server(fields["api_server"]),
            )
            return
        assert last_error is not None  # loop ran at least once; only AuthError swallowed
        raise last_error

    def _refresh(self, token: str) -> Any:
        """Exchange one refresh token for a session payload.

        A 400/401 from the OAuth endpoint means the *token* is bad (Questrade's
        ``invalid_grant``), so it surfaces as :class:`AuthError` to let
        :meth:`authenticate` try the next candidate. Connectivity failures and
        rate limits propagate unchanged — retrying them with another token would
        needlessly burn a still-valid seed.
        """
        try:
            response = self._client.get(
                f"{self._login_host}/oauth2/token",
                params={"grant_type": "refresh_token", "refresh_token": token},
            )
        except httpx.HTTPError as exc:
            raise FetchError(f"Questrade auth request failed: {type(exc).__name__}.") from exc
        if response.status_code in (httpx.codes.BAD_REQUEST, httpx.codes.UNAUTHORIZED):
            raise AuthError(f"Questrade rejected the refresh token (HTTP {response.status_code}).")
        self._raise_for_status(response, "sign-in")
        return response.json()

    # -- fetch -------------------------------------------------------------- #

    def fetch_accounts(self) -> tuple[Account, ...]:
        if self._session is None:
            raise ConnectorError("Call authenticate() before fetch_accounts().")
        accounts_node = self._get("v1/accounts").get("accounts", [])
        return tuple(self._map_account(node) for node in accounts_node)

    def _map_account(self, node: Any) -> Account:
        number = to_text(node["number"])
        positions = self._get(f"v1/accounts/{number}/positions").get("positions", [])
        balances = self._get(f"v1/accounts/{number}/balances")
        symbol_ids = [p["symbolId"] for p in positions if "symbolId" in p]
        symbols = self._symbol_info(symbol_ids)

        holdings = tuple(self._map_position(p, symbols) for p in positions)
        cash, extra_cash = self._map_cash(balances)
        return Account(
            id=number,
            person_id=self._person_id,
            institution=Institution.QUESTRADE,
            account_type=account_type_for(_ACCOUNT_TYPES, node.get("type"), "Questrade"),
            cash=cash,
            holdings=holdings + extra_cash,
        )

    def _map_position(self, node: Any, symbols: dict[int, _SymbolInfo]) -> Holding:
        info = symbols.get(node.get("symbolId"))
        if info is None:
            raise FetchError("Missing symbol info for position.")
        symbol = to_text(node.get("symbol"))
        if node.get("currentMarketValue") is None:
            _LOG.warning("Questrade sent no market value for %s; counting it as zero.", symbol)
        return Holding(
            symbol=symbol,
            name=info.name,
            sector=info.sector,
            high_52w=info.high_52w,
            exchange="",
            asset_class=info.asset_class,
            quantity=_number(node.get("openQuantity"), "position.openQuantity"),
            book_value=Money(_number(node.get("totalCost"), "totalCost"), info.currency),
            market_value=Money(
                _number(node.get("currentMarketValue"), "currentMarketValue"),
                info.currency,
            ),
            dividend_yield=info.dividend_yield,
        )

    def _map_cash(self, balances: Any) -> tuple[Money, tuple[Holding, ...]]:
        """Account cash in its primary (CAD-preferred) currency; other
        currencies become synthetic CASH holdings so nothing is lost."""
        by_currency: dict[Currency, Decimal] = {}
        for entry in balances.get("perCurrencyBalances", []):
            try:
                currency = Currency(entry["currency"])
            except (KeyError, ValueError):
                continue  # ignore unsupported currencies for cash
            by_currency[currency] = _number(entry.get("cash"), "balance.cash")

        if not by_currency:
            return Money.zero(Currency.CAD), ()
        primary = Currency.CAD if Currency.CAD in by_currency else next(iter(by_currency))
        cash = Money(by_currency[primary], primary)
        extra = tuple(
            Holding(
                symbol=f"CASH:{currency.value}",
                exchange="",
                asset_class=AssetClass.CASH,
                quantity=amount,
                book_value=Money(amount, currency),
                market_value=Money(amount, currency),
            )
            for currency, amount in by_currency.items()
            if currency is not primary and amount != 0
        )
        return cash, extra

    def _symbol_info(self, symbol_ids: Iterable[int]) -> dict[int, _SymbolInfo]:
        ids = sorted({int(i) for i in symbol_ids})
        if not ids:
            return {}
        joined = ",".join(str(i) for i in ids)
        node = self._get("v1/symbols", params={"ids": joined})
        info: dict[int, _SymbolInfo] = {}
        for symbol in node.get("symbols", []):
            currency = _currency(symbol.get("currency"), "symbol.currency")
            info[int(symbol["symbolId"])] = _SymbolInfo(
                currency=currency,
                asset_class=_SECURITY_TYPES.get(str(symbol.get("securityType")), AssetClass.OTHER),
                name=to_text(symbol.get("description")),
                sector=normalize_sector(to_text(symbol.get("industrySector"))),
                high_52w=_price(symbol.get("highPrice52"), currency),
                dividend_yield=_yield_fraction(symbol.get("yield")),
            )
        return info

    # -- http helpers ------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        assert self._session is not None  # guarded by callers
        waits, what = iter(_RETRY_WAITS), path.rsplit("/", 1)[-1]
        while True:
            try:
                response = self._client.get(
                    f"{self._session.api_server}{path}",
                    headers={"Authorization": f"Bearer {self._session.access_token}"},
                    params=params,
                )
            except httpx.HTTPError as exc:
                raise FetchError(
                    f"Questrade request to {path} failed: {type(exc).__name__}."
                ) from exc
            if (
                response.status_code != httpx.codes.TOO_MANY_REQUESTS
                and not response.is_server_error
            ):
                self._raise_for_status(response, what)
                return response.json()
            try:
                time.sleep(next(waits))
            except StopIteration:
                self._raise_for_status(response, what)

    @staticmethod
    def _raise_for_status(response: httpx.Response, what: str) -> None:
        code = response.status_code
        if code == httpx.codes.UNAUTHORIZED:
            raise AuthError("Questrade rejected the credentials (401).")
        if code == httpx.codes.TOO_MANY_REQUESTS:
            raise RateLimitError("Questrade rate limit hit (429); retry later.")
        if code >= httpx.codes.BAD_REQUEST:
            raise FetchError(f"Questrade returned HTTP {code} ({what}).")
