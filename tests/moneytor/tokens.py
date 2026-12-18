# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""A token store for tests that keeps nothing on disk."""

from __future__ import annotations


class MemoryTokens:
    def __init__(self) -> None:
        self.kept: dict[tuple[str, str], str] = {}

    def get(self, institution: str, person_id: str) -> str | None:
        return self.kept.get((institution, person_id))

    def save(self, institution: str, person_id: str, token: str) -> None:
        self.kept[(institution, person_id)] = token
