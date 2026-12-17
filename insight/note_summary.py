# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""A long company note, condensed by the interview engine, for the user to confirm.

Notes grow one interview at a time, and after a while the same thesis is
restated by three speakers in eight bullets. This asks the model the user
already picked on the Interviews tab for a shorter note that keeps what
matters: the insights, what insiders did, and each speaker's view of the stock
with its tag. Nothing is written here; the UI shows the suggestion as a diff
and saves only what the user ticks (`notes.save_note` with `previous`).

A model can invent while it condenses, so every suggested bullet is checked
against the note: a speaker tag or a number that is not in the original is
reported, and the UI leaves that bullet unticked.
"""

from __future__ import annotations

import re
from typing import Any

from .interviews import _json_from

MIN_BULLETS = 8  # shorter notes are left alone
MAX_BULLETS = 8  # what a summary may come back as, at most

SYSTEM = (
    "You condense an investor's notes on one company. You never add a fact, "
    "number, name or opinion that is not in the notes. Reply with JSON only."
)

PROMPT = """Company: {company}

These are my notes, one bullet per line. Many start with a [Speaker - Date] \
tag saying who said it and when.

{bullets}

Rewrite them as at most {most} bullets. Keep:
- the most important insights about the company (projects, results, catalysts, risks),
- what insiders did or own (buys, sells, stakes, who the insiders are),
- each speaker's view of or conviction in the stock, and how it changed over time.
Merge bullets that make the same point. Drop filler. Keep numbers and dates as written.
Start each bullet that comes from a tagged bullet with that tag, copied exactly. \
When a bullet merges points from several speakers, start it with the tag of the \
most recent one and name the others in the text.

Answer as {{"bullets": ["...", "..."]}}."""

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_TAG = re.compile(r"\[[^\]]*\]")


def bullets_of(note: str) -> list[str]:
    """A stored note's bullets, without their markers (as the UI shows them)."""
    lines = (re.sub(r"^\s*(?:[•\-*]\s*)?", "", line).strip() for line in note.splitlines())
    return [line for line in lines if line]


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def unsupported(bullet: str, note: str) -> list[str]:
    """What in a suggested bullet the note does not say: tags and numbers."""
    why = [f"tag {t} is not in the note" for t in _TAG.findall(bullet) if t not in note]
    missing = sorted(_numbers(bullet) - _numbers(note))
    if missing:
        why.append("number " + ", ".join(missing) + " is not in the note")
    return why


def suggest(router: Any, company: str, note: str) -> list[dict[str, Any]]:
    """The model's shorter note, each bullet with what it could not be checked on."""
    bullets = bullets_of(note)
    prompt = PROMPT.format(
        company=company, bullets="\n".join(f"- {b}" for b in bullets), most=MAX_BULLETS
    )
    reply = router.complete(prompt, system=SYSTEM, max_output=2048, json_mode=True)
    raw = _json_from(reply.text).get("bullets")
    if not isinstance(raw, list):
        raise ValueError("the model's reply had no bullets")
    out = [b.strip() for b in raw if isinstance(b, str) and b.strip()]
    if not out:
        raise ValueError("the model's reply had no bullets")
    return [{"text": b, "warn": unsupported(b, note)} for b in out]
