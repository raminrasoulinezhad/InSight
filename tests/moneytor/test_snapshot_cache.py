# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Tests for the snapshot cache (Phase 10)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

import moneytor
from moneytor.connectors import load_accounts
from moneytor.domain import Currency, Money, Person
from moneytor.persistence import SnapshotCache

FIXTURE = Path(moneytor.__file__).parent / "mock_accounts.json"

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def _flip(data: bytes) -> bytes:
    """Stands in for the app's encryption: not readable, and its own opposite."""
    return bytes(byte ^ 0x5A for byte in data)


def _cache(path: Path) -> SnapshotCache:
    return SnapshotCache(path, seal=_flip, unseal=_flip)


def _people() -> tuple[Person, ...]:
    return (Person(id="casey", name="Casey", accounts=load_accounts(FIXTURE)),)


def test_missing_cache_returns_none(tmp_path: Path) -> None:
    assert _cache(tmp_path / "snap.json").load() is None


def test_roundtrip_preserves_data(tmp_path: Path) -> None:
    cache = _cache(tmp_path / "snap.json")
    cache.save(_people(), Currency.CAD, as_of="2026-06-08")

    loaded = cache.load()
    assert loaded is not None
    assert loaded.display_currency is Currency.CAD
    assert loaded.as_of == "2026-06-08"
    assert len(loaded.people) == 1

    person = loaded.people[0]
    assert person.name == "Casey"
    assert len(person.accounts) == 3
    tfsa = person.accounts[0]
    assert tfsa.cash == Money.of("1500.00", Currency.CAD)
    assert tfsa.holdings[0].symbol == "SHOP"
    assert tfsa.holdings[0].name == "Shopify Inc."  # name survives the round-trip
    assert tfsa.holdings[0].market_value == Money.of("1200.50", Currency.CAD)
    # Dividend yield survives the round-trip (SHOP has none; VFV does).
    assert tfsa.holdings[0].dividend_yield is None
    vfv = next(h for h in tfsa.holdings if h.symbol == "VFV")
    assert vfv.dividend_yield == Decimal("0.012")


def test_stale_schema_version_is_ignored(tmp_path: Path) -> None:
    import json

    path = tmp_path / "snap.json"
    cache = _cache(path)
    cache.save(_people(), Currency.CAD)
    # Simulate an older cache by dropping the version marker.
    data = json.loads(_flip(path.read_bytes()))
    del data["version"]
    path.write_bytes(_flip(json.dumps(data).encode()))
    assert cache.load() is None


def test_pre_v5_cache_is_discarded(tmp_path: Path) -> None:
    """v5 corrected a currency label, so earlier caches hold wrong data.

    Wealthsimple's 52-week high used to be tagged with the position's currency
    (always CAD) while the value is the security's own, so a v4 cache stores USD
    highs labelled CAD. That cannot be converted back, so those caches are
    dropped and refetched rather than displayed.
    """
    import json

    path = tmp_path / "snap.json"
    cache = _cache(path)
    cache.save(_people(), Currency.CAD)
    data = json.loads(_flip(path.read_bytes()))

    for stale in (3, 4):
        data["version"] = stale
        path.write_bytes(_flip(json.dumps(data).encode()))
        assert cache.load() is None, f"v{stale} cache must not load"


def test_additive_fields_stay_backward_compatible(tmp_path: Path) -> None:
    """A field added without bumping the floor must not discard a cache.

    Optional fields are read with a default, so a cache written before one
    existed still loads and shows previous values on launch — the missing field
    simply reads as None until the next live fetch.
    """
    import json

    path = tmp_path / "snap.json"
    cache = _cache(path)
    cache.save(_people(), Currency.CAD)
    data = json.loads(_flip(path.read_bytes()))
    for person in data["people"]:
        for account in person["accounts"]:
            for holding in account["holdings"]:
                holding.pop("dividend_yield", None)
    path.write_bytes(_flip(json.dumps(data).encode()))

    loaded = cache.load()
    assert loaded is not None
    assert len(loaded.people[0].accounts) == 3
    assert all(
        h.dividend_yield is None for p in loaded.people for a in p.accounts for h in a.holdings
    )


def test_corrupt_cache_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "snap.json"
    path.write_bytes(_flip(b"{ broken"))
    assert _cache(path).load() is None


def test_save_creates_parent_dirs(tmp_path: Path) -> None:
    cache = _cache(tmp_path / "deep" / "snap.json")
    cache.save(_people(), Currency.CAD)
    assert (tmp_path / "deep" / "snap.json").exists()


@posix
def test_save_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "snap.json"
    _cache(path).save(_people(), Currency.CAD)
    assert (path.stat().st_mode & 0o777) == 0o600  # financial data, owner-only


def test_fetch_time_and_rate_round_trip(tmp_path: Path) -> None:
    cache = _cache(tmp_path / "s.json")
    cache.save(_people(), Currency.CAD, as_of="2026-10-01 09:30", usd_cad=Decimal("1.4123"))
    loaded = cache.load()
    assert loaded is not None
    assert loaded.as_of == "2026-10-01 09:30"
    assert loaded.usd_cad == Decimal("1.4123")


def test_cache_written_without_a_rate_loads_with_none(tmp_path: Path) -> None:
    cache = _cache(tmp_path / "s.json")
    cache.save(_people(), Currency.CAD)
    loaded = cache.load()
    assert loaded is not None
    assert loaded.usd_cad is None


@pytest.mark.parametrize("bad", ['"0"', '"-1.4"', '"NaN"', '"abc"'])
def test_a_corrupt_cached_rate_discards_the_cache(tmp_path: Path, bad: str) -> None:
    # Better to refetch than to value the portfolio at a nonsense rate.
    path = tmp_path / "s.json"
    _cache(path).save(_people(), Currency.CAD, usd_cad=Decimal("1.4"))
    text = _flip(path.read_bytes()).decode()
    path.write_bytes(_flip(text.replace('"usd_cad": "1.4"', f'"usd_cad": {bad}').encode()))
    assert _cache(path).load() is None


def test_the_file_holds_only_what_the_app_encrypted(tmp_path: Path) -> None:
    path = tmp_path / "s.bin"
    _cache(path).save(_people(), Currency.CAD)
    assert b"SHOP" not in path.read_bytes() and b"Casey" not in path.read_bytes()
    assert b"SHOP" in _flip(path.read_bytes())


def test_the_apps_vault_fits(tmp_path: Path) -> None:
    from functools import partial

    from insight import vault

    path = tmp_path / "s.bin"
    cache = SnapshotCache(
        path,
        seal=partial(vault.seal, purpose="portfolio"),
        unseal=partial(vault.unseal, purpose="portfolio"),
    )
    cache.save(_people(), Currency.CAD)
    assert b"SHOP" not in path.read_bytes()
    loaded = cache.load()
    assert loaded is not None and loaded.people == _people()
    path.write_bytes(path.read_bytes()[:-1] + b"?")  # damaged: fetch again, don't crash
    assert cache.load() is None
