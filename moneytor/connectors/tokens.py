# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Where a connector keeps its login between runs; the app decides how."""

from __future__ import annotations

from typing import Protocol


class TokenStore(Protocol):
    """Refresh tokens by ``(institution, person_id)``.

    Questrade's are single-use: ``save`` must have reached the disk when it returns,
    or the next login needs a new token made by hand.
    """

    def get(self, institution: str, person_id: str) -> str | None: ...

    def save(self, institution: str, person_id: str, token: str) -> None: ...
