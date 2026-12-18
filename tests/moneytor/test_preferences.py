# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.


"""Settings that survive a restart."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from moneytor.persistence.preferences import Preferences, PreferencesStore

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert PreferencesStore(tmp_path / "prefs.json").load() == Preferences()


def test_round_trip(tmp_path: Path) -> None:
    store = PreferencesStore(tmp_path / "prefs.json")
    prefs = Preferences().with_tax_bracket("person1", "on2026-117045")
    store.save(prefs)
    assert store.load().tax_brackets == {"person1": "on2026-117045"}


def test_clearing_a_bracket(tmp_path: Path) -> None:
    prefs = (
        Preferences().with_tax_bracket("person1", "on2026-117045").with_tax_bracket("person1", None)
    )
    assert dict(prefs.tax_brackets) == {}


def test_preferences_are_immutable() -> None:
    prefs = Preferences(tax_brackets={"a": "b"})
    with pytest.raises(TypeError):
        prefs.tax_brackets["a"] = "c"  # type: ignore[index]


@pytest.mark.parametrize(
    "content", ["{not json", "[]", '{"tax_brackets": "x"}', '{"tax_brackets": {"p": 3}}']
)
def test_bad_files_never_stop_the_app(tmp_path: Path, content: str) -> None:
    path = tmp_path / "prefs.json"
    path.write_text(content, encoding="utf-8")
    assert dict(PreferencesStore(path).load().tax_brackets) == {}


@posix
def test_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "prefs.json"
    PreferencesStore(path).save(Preferences())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
