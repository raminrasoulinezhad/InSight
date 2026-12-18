# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Fetching several people's accounts, and the optional sector and listing files."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import moneytor
from moneytor import service
from moneytor.config import PersonCredentials, Secret, Settings
from moneytor.connectors import QuestradeConnector, WealthsimpleConnector, load_accounts
from moneytor.domain import Account, AccountType, Currency, Institution, Money, Person
from tokens import MemoryTokens

CAD = Currency.CAD
FIXTURE = Path(moneytor.__file__).parent / "mock_accounts.json"


class _FakeConnector:
    """Minimal Connector for exercising live_people's progress reporting."""

    def __init__(self, institution: Institution, accounts) -> None:
        self._institution = institution
        self._accounts = tuple(accounts)

    @property
    def institution(self) -> Institution:
        return self._institution

    def authenticate(self) -> None:
        return None

    def fetch_accounts(self):
        return self._accounts


def _accounts_of(person_id: str):
    """The fixture accounts, numbered for ``person_id`` so no two people share one.

    Handing two people identical account numbers would model a joint account,
    which live_people deliberately counts only once.
    """
    return tuple(
        replace(a, id=f"{person_id}-{a.id}", person_id=person_id) for a in load_accounts(FIXTURE)
    )


def test_live_people_reports_progress_per_source(monkeypatch) -> None:
    settings = Settings(
        people=(
            PersonCredentials(
                person_id="casey",
                wealthsimple_email="r@example.com",
                wealthsimple_password=Secret("pw"),
            ),
            PersonCredentials(person_id="alex", questrade_refresh_token=Secret("tok")),
        )
    )

    def fake_connectors_for(creds, token_store, otp_for=None):
        institution = (
            Institution.WEALTHSIMPLE if creds.person_id == "casey" else Institution.QUESTRADE
        )
        return [_FakeConnector(institution, _accounts_of(creds.person_id))]

    monkeypatch.setattr(service, "_connectors_for", fake_connectors_for)

    updates: list[tuple[int, int, str]] = []
    people = service.live_people(
        settings, MemoryTokens(), report=lambda d, t, label: updates.append((d, t, label))
    )

    assert {p.id for p in people} == {"casey", "alex"}
    # One report before each of the two sources, plus a final completion report.
    assert updates[0] == (0, 2, "Fetching Casey — Wealthsimple")
    assert updates[1] == (1, 2, "Fetching Alex — Questrade")
    assert updates[-1] == (2, 2, "Finalizing")


def test_live_people_use_the_configured_display_names(monkeypatch) -> None:
    settings = Settings(
        people=(
            PersonCredentials(
                person_id="person1", questrade_refresh_token=Secret("t1"), name="Alex"
            ),
            PersonCredentials(person_id="person2", questrade_refresh_token=Secret("t2")),
        )
    )
    monkeypatch.setattr(
        service,
        "_connectors_for",
        lambda creds, token_store, otp_for=None: [
            _FakeConnector(Institution.QUESTRADE, _accounts_of(creds.person_id))
        ],
    )
    labels: list[str] = []
    people = service.live_people(
        settings, MemoryTokens(), report=lambda d, t, label: labels.append(label)
    )

    assert {p.id: p.name for p in people} == {"person1": "Alex", "person2": "Person2"}
    assert labels[0] == "Fetching Alex — Questrade"


def test_cached_people_are_renamed_from_config() -> None:
    accounts = load_accounts(FIXTURE)
    cached = (
        Person(id="person1", name="Person1", accounts=accounts),
        Person(id="person2", name="Person2", accounts=accounts),
    )
    settings = Settings(
        people=(
            PersonCredentials(
                person_id="person1", questrade_refresh_token=Secret("t"), name="Alex"
            ),
        )
    )

    renamed = service.apply_configured_names(cached, settings)
    assert [p.name for p in renamed] == ["Alex", "Person2"]  # unnamed person untouched
    assert renamed[0].accounts == accounts


def test_app_merges_bundled_and_user_listing_groups(tmp_path: Path) -> None:
    path = tmp_path / "listings.json"
    path.write_text('[["ABX", "B"], ["XYZ", "CCJ"]]', encoding="utf-8")

    asset_map = service.load_asset_map(path)
    assert asset_map.canonical("CCJ") == "CCO"  # bundled grouping wins
    assert asset_map.canonical("B") == "ABX"  # user group added


def test_app_ignores_an_invalid_listings_file(tmp_path: Path, caplog) -> None:
    path = tmp_path / "listings.json"
    path.write_text("{not json", encoding="utf-8")

    asset_map = service.load_asset_map(path)
    assert asset_map.canonical("CCJ") == "CCO"  # bundled groups still apply
    assert "Ignoring invalid listing groups" in caplog.text


def _two_people() -> Settings:
    return Settings(
        people=(
            PersonCredentials(
                person_id="person1", questrade_refresh_token=Secret("a"), name="Alex"
            ),
            PersonCredentials(person_id="person2", questrade_refresh_token=Secret("b"), name="Sam"),
        )
    )


def _account(account_id: str, person_id: str):
    return Account(
        id=account_id,
        person_id=person_id,
        institution=Institution.QUESTRADE,
        account_type=AccountType.MARGIN,
        cash=Money.of("1000", CAD),
        holdings=(),
    )


def test_a_joint_account_is_counted_once(monkeypatch) -> None:
    # Both holders' logins return the joint account under the same number.
    joint = "JOINT-1"
    by_person = {
        "person1": [_account("A-1", "person1"), _account(joint, "person1")],
        "person2": [_account("S-1", "person2"), _account(joint, "person2")],
    }
    monkeypatch.setattr(
        service,
        "_connectors_for",
        lambda creds, store, otp=None: [
            _FakeConnector(Institution.QUESTRADE, by_person[creds.person_id])
        ],
    )
    people = service.live_people(_two_people(), MemoryTokens())

    ids = [a.id for p in people for a in p.accounts]
    assert sorted(ids) == ["A-1", "JOINT-1", "S-1"]
    total = sum((a.cash for p in people for a in p.accounts), Money.zero(CAD))
    assert total == Money.of("3000", CAD)  # not 4000


def test_same_number_at_different_brokers_is_not_a_duplicate(monkeypatch) -> None:
    qt = _account("12345", "person1")
    ws = replace(qt, institution=Institution.WEALTHSIMPLE)
    monkeypatch.setattr(
        service,
        "_connectors_for",
        lambda creds, store, otp=None: (
            [
                _FakeConnector(Institution.QUESTRADE, [qt]),
                _FakeConnector(Institution.WEALTHSIMPLE, [ws]),
            ]
            if creds.person_id == "person1"
            else []
        ),
    )
    people = service.live_people(_two_people(), MemoryTokens())
    assert len([a for p in people for a in p.accounts]) == 2


@pytest.mark.parametrize("error_type", ["AuthError", "RateLimitError", "FetchError"])
def test_a_failed_login_names_whose_it_was(monkeypatch, error_type: str) -> None:
    from moneytor.connectors import errors

    error = getattr(errors, error_type)

    class _Failing(_FakeConnector):
        def authenticate(self) -> None:
            raise error("Questrade rejected the refresh token (HTTP 400).")

    monkeypatch.setattr(
        service,
        "_connectors_for",
        lambda creds, store, otp=None: (
            [_Failing(Institution.QUESTRADE, [])]
            if creds.person_id == "person2"
            else [_FakeConnector(Institution.QUESTRADE, [_account("A-1", "person1")])]
        ),
    )
    with pytest.raises(error) as caught:  # same type, so the UI's handling is unchanged
        service.live_people(_two_people(), MemoryTokens())
    assert str(caught.value) == "Sam's Questrade: Questrade rejected the refresh token (HTTP 400)."


def test_an_invalid_sector_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "sectors.json"
    path.write_text("[not an object]", encoding="utf-8")
    assert service.load_sector_map(path).get("CVE") == "Energy"  # defaults still apply


def test_connectors_are_built_for_each_brokerage_a_person_has() -> None:
    creds = PersonCredentials(
        person_id="casey",
        questrade_refresh_token=Secret("qt"),
        wealthsimple_email="c@example.com",
        wealthsimple_password=Secret("pw"),
    )
    store = MemoryTokens()
    connectors = service._connectors_for(creds, store, otp_for=lambda person: lambda: "123456")
    assert [type(c) for c in connectors] == [QuestradeConnector, WealthsimpleConnector]
    only_questrade = PersonCredentials(person_id="casey", questrade_refresh_token=Secret("qt"))
    assert len(service._connectors_for(only_questrade, store)) == 1


def test_a_2fa_prompt_is_told_whose_login_it_is() -> None:
    creds = PersonCredentials(
        person_id="person1",
        wealthsimple_email="a@example.com",
        wealthsimple_password=Secret("pw"),
        name="Alex",
    )
    (connector,) = service._connectors_for(
        creds, MemoryTokens(), lambda person: lambda: f"code for {person.display_name}"
    )
    assert connector._otp_provider() == "code for Alex"


def test_the_demo_portfolio_ships_with_the_package() -> None:
    people = service.demo_people()
    assert people and all(person.accounts for person in people)
    assert all(person.name.startswith("Demo ") for person in people)


def test_missing_files_leave_the_bundled_defaults(tmp_path: Path) -> None:
    assert service.load_sector_map(tmp_path / "none.json").get("CVE") == "Energy"
    assert service.load_asset_map(tmp_path / "none.json").canonical("CCJ") == "CCO"
