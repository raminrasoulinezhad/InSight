# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Domain-layer error types."""

from __future__ import annotations


class DomainError(Exception):
    """Base class for errors raised by the pure domain core."""


class CurrencyMismatchError(DomainError):
    """Raised when an operation mixes two different currencies.

    Cross-currency arithmetic must go through the FX layer
    (:mod:`moneytor.fx`), never through raw ``Money`` operators.
    """
