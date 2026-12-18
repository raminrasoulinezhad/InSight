# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Aggregation engine — pure transforms: normalize, merge, roll up."""

from __future__ import annotations

from .default_sectors import DEFAULT_SECTORS
from .listings import EQUIVALENT_LISTINGS
from .merge import merge_holdings
from .normalize import GICS_SECTORS, AssetMap, SectorMap, apply_sector_map, normalize_sector
from .snapshot import (
    account_positions,
    account_value,
    allocation_by_symbol,
    annual_dividend_income,
    annual_gic_interest,
    build_snapshot,
    collect_holdings,
    gic_interest_rate,
    person_value,
    totals_by_currency,
    value_by_account_type,
    value_by_holder,
)

__all__ = [
    "DEFAULT_SECTORS",
    "EQUIVALENT_LISTINGS",
    "GICS_SECTORS",
    "AssetMap",
    "SectorMap",
    "account_positions",
    "account_value",
    "allocation_by_symbol",
    "annual_dividend_income",
    "annual_gic_interest",
    "apply_sector_map",
    "build_snapshot",
    "collect_holdings",
    "gic_interest_rate",
    "merge_holdings",
    "normalize_sector",
    "person_value",
    "totals_by_currency",
    "value_by_account_type",
    "value_by_holder",
]
