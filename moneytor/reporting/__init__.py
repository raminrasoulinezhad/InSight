# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Reporting layer — Markdown and PDF exports from a PortfolioSnapshot."""

from __future__ import annotations

from .markdown import render_markdown
from .model import (
    AccountLine,
    HoldingLine,
    PersonLine,
    ReportModel,
    build_report,
)
from .pdf import render_pdf, write_pdf

__all__ = [
    "AccountLine",
    "HoldingLine",
    "PersonLine",
    "ReportModel",
    "build_report",
    "render_markdown",
    "render_pdf",
    "write_pdf",
]
