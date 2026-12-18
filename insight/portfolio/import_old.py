# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Bring a MoneyTor folder's logins, choices and last balances in here.

Reads the old folder and never changes it. Safe to run again: whoever is here
already stays as they are, and a token here is never replaced by an older one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from moneytor.aggregation import AssetMap, SectorMap
from moneytor.config import ConfigError, PersonCredentials, Settings, load_settings
from moneytor.domain import Institution
from moneytor.persistence import PreferencesStore, SnapshotCache
from moneytor.persistence.snapshot_cache import CachedPortfolio

from .. import files
from ..errors import UserError
from . import logins, service


@dataclass(frozen=True, repr=False)
class Old:
    """What a MoneyTor folder holds. Without a `repr`, which would print it."""

    settings: Settings
    tax: dict[str, str]
    tokens: dict[tuple[str, str], str]
    snapshot: CachedPortfolio | None
    extras: dict[str, bytes]  # sectors.json, listings.json

    def summary(self) -> list[str]:
        """Kinds and counts, nothing from inside."""
        people = self.settings.people
        counts = {
            "people": len(people),
            "Wealthsimple logins": sum(p.wealthsimple_email is not None for p in people),
            "Questrade logins": sum(p.questrade_refresh_token is not None for p in people),
            "broker sessions": len(self.tokens),
            "income ranges": len(self.tax),
            "last balances": int(self.snapshot is not None),
            "own sector and listing files": len(self.extras),
        }
        return [f"{count} {kind}" for kind, count in counts.items()]


def _json(path: Path) -> Any:
    """What the file holds, or None when there is no such file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise UserError(f"MoneyTor's {path.name} cannot be read. Nothing was imported.") from exc


def read(folder: Path) -> Old:
    local = folder / ".cache"
    if not (folder / ".env").is_file():
        raise UserError("That is not MoneyTor's folder: it has no .env file.")
    if (local / "storage-move.json").exists():
        raise UserError("MoneyTor has not finished moving its data. Open it once, then try again.")
    pointer = _json(local / "storage.json")
    chosen = pointer.get("data_directory") if isinstance(pointer, dict) else None
    data = folder / Path(chosen).expanduser() if chosen else local
    if chosen and not data.is_dir():
        raise UserError("MoneyTor's data folder is not available. Connect it, then try again.")
    try:
        # Not this program's own environment: only what the file says.
        settings = load_settings(folder / ".env", {})
    except ConfigError as exc:
        raise UserError(f"MoneyTor's .env has a problem: {exc}") from exc
    saved = _json(data / "tokens.json") or {}
    snapshot = SnapshotCache(data / "snapshot.json", seal=bytes, unseal=bytes).load()
    extras = {}
    for name, check in (
        ("sectors.json", SectorMap.from_file),
        ("listings.json", AssetMap.groups_from_file),
    ):
        if (data / name).exists():
            try:
                check(data / name)
            except (OSError, ValueError) as exc:
                raise UserError(f"MoneyTor's {name} cannot be read. Nothing was imported.") from exc
            extras[name] = (data / name).read_bytes()
    return Old(
        settings,
        dict(PreferencesStore(data / "preferences.json").load().tax_brackets),
        {
            (institution.value, person.person_id): token
            for institution in Institution
            for person in settings.people
            if (token := saved.get(institution.value, {}).get(person.person_id))
        },
        snapshot,
        extras,
    )


def _login(person: PersonCredentials) -> tuple[str | None, ...]:
    """What has to be the same for a person here to be the one in the old folder."""
    seed, password = person.questrade_refresh_token, person.wealthsimple_password
    return (
        person.wealthsimple_email,
        password.reveal() if password else None,
        seed.reveal() if seed else None,
    )


def bring_in(old: Old) -> tuple[int, int]:
    """Save what is not here yet, tokens last, and compare it with the original.
    Returns how many people were added, and how many broker sessions were left out."""
    with service.live.changing_logins():
        there = {person.id for person in logins.people()}
        added = [person for person in old.settings.people if person.person_id not in there]
        for person in added:
            seed, password = person.questrade_refresh_token, person.wealthsimple_password
            logins.save(
                person.person_id,
                name=person.display_name,
                email=person.wealthsimple_email,
                password=password.reveal() if password else "",
                questrade=seed.reveal() if seed else None,
            )
        choices = logins.choices()
        known = {
            person.person_id: key
            for person in old.settings.people
            if (key := old.tax.get(person.person_id)) and logins.TAX_TABLE.get(key)
        }
        logins.choose(
            currency=old.settings.display_currency.value if not there else None,
            tax={**known, **choices.tax},
        )
        for name, content in old.extras.items():
            if not (service.folder() / name).exists():
                files.write_bytes(service.folder() / name, content)
        now = {person.person_id: _login(person) for person in logins.credentials()}
        same = [p.person_id for p in old.settings.people if now.get(p.person_id) == _login(p)]
        if any(person.person_id not in same for person in added):
            raise UserError("The logins read back differently. MoneyTor still has them all.")
        if old.snapshot is not None and not (service.folder() / "snapshot.enc").exists():
            balances = old.snapshot
            service.cache().save(
                balances.people, balances.display_currency, balances.as_of, balances.usd_cad
            )
            if service.cache().load() != balances:
                raise UserError("The balances read back differently. MoneyTor still has them.")
        tokens, left_out = logins.Tokens(), 0
        for (institution, person_id), token in old.tokens.items():
            # One that is here already is newer: InSight has used the old one.
            if person_id in same and tokens.get(institution, person_id) is None:
                tokens.save(institution, person_id, token)
            elif tokens.get(institution, person_id) != token:
                left_out += 1
        return len(added), left_out
