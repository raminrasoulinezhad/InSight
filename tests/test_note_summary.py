# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Summarising a long note: what is sent, and how the suggestion is checked."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from insight import note_summary

NOTE = "\n".join(
    [
        "• [Jane Doe - Mar 2026] Drilling at Red Lake starts in Q2, 12 holes planned",
        "• [John Roe - Jun 2026] CEO bought 1,500,000 shares at $0.42",
        "• Watch the permit decision",
    ]
)


class FakeRouter:
    def __init__(self, reply: str) -> None:
        self.reply, self.prompts = reply, []

    def complete(self, prompt: str, **kw: Any) -> SimpleNamespace:
        self.prompts.append((prompt, kw))
        return SimpleNamespace(text=self.reply)


def test_bullets_of_drops_markers_and_blank_lines():
    assert note_summary.bullets_of("• a\n\n- b\n  * c") == ["a", "b", "c"]


def test_a_bullet_the_note_supports_has_no_warning():
    b = "[John Roe - Jun 2026] CEO bought 1500000 shares at $0.42; drilling 12 holes"
    assert note_summary.unsupported(b, NOTE) == []


def test_an_invented_tag_or_number_is_reported():
    why = note_summary.unsupported("[Bob - May 2026] Target price $3.10, 12 holes", NOTE)
    assert why == ["tag [Bob - May 2026] is not in the note", "number 3.10 is not in the note"]


def test_suggest_sends_the_bullets_and_checks_each_reply_bullet():
    router = FakeRouter(
        '```json\n{"bullets": ["[Jane Doe - Mar 2026] 12 holes from Q2", " ", "Up 40%"]}\n```'
    )
    out = note_summary.suggest(router, "Abc Corp", NOTE)
    assert out == [
        {"text": "[Jane Doe - Mar 2026] 12 holes from Q2", "warn": []},
        {"text": "Up 40%", "warn": ["number 40 is not in the note"]},
    ]
    prompt, kw = router.prompts[0]
    assert "Company: Abc Corp" in prompt and "- Watch the permit decision" in prompt
    assert kw["json_mode"] is True


def test_a_reply_without_bullets_is_an_error():
    with pytest.raises(ValueError):
        note_summary.suggest(FakeRouter('{"bullets": []}'), "Abc", NOTE)
