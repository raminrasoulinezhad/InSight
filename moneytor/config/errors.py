# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Configuration error types."""

from __future__ import annotations


class ConfigError(Exception):
    """Raised when configuration is missing, malformed, or invalid.

    Carries a human-readable, actionable message — surfaced at startup so the
    user knows exactly which key to fix.
    """
