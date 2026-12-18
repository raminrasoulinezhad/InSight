# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Pure currency conversion built on an injected :class:`FxProvider`."""

from __future__ import annotations

from moneytor.domain.enums import Currency
from moneytor.domain.money import Money

from .provider import FxProvider


def convert(money: Money, target: Currency, provider: FxProvider) -> Money:
    """Convert ``money`` into ``target`` currency using ``provider``.

    A no-op (returning the original value) when already in ``target``. The
    result is quantized to 2 decimal places with banker's rounding.
    """
    if money.currency is target:
        return money
    rate = provider.get_rate(money.currency, target)
    return Money(money.amount * rate, target).quantize()
