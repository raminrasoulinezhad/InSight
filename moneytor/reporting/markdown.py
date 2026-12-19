# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Render a :class:`ReportModel` as Markdown."""

from __future__ import annotations

import re
from decimal import Decimal

from moneytor.formatting import format_asset_class, format_quantity

from .model import ReportModel, build_report

__all__ = ["build_report", "render_markdown"]


def _pct(fraction: Decimal) -> str:
    return f"{float(fraction) * 100:.1f}%"


def _plain(text: str) -> str:
    """A broker's or person's text with nothing that Markdown would act on: a name
    could otherwise load a picture from somewhere when the report is opened."""
    return re.sub(r"([\\`*_\[\]<>|!#])", r"\\\1", text)


def render_markdown(report: ReportModel) -> str:
    """Return a Markdown document for ``report``."""
    lines: list[str] = [f"# {report.title}", ""]
    if report.as_of:
        lines.append(f"*As of {_plain(report.as_of)}*")
        lines.append("")

    lines += [
        "## Summary",
        "",
        f"- **Total value:** {report.total_value.format()}",
    ]
    for currency, money in sorted(report.totals_by_currency.items()):
        lines.append(f"- **{currency.value} holdings + cash:** {money.format()}")
    lines.append("")

    lines += ["## By Person", ""]
    for person in report.people:
        lines.append(f"### {_plain(person.name)} — {person.value.format()}")
        for account in person.accounts:
            lines.append(f"- {account.label}: {account.value.format()}")
        lines.append("")

    lines += [
        "## Holdings",
        "",
        "| Symbol | Name | Sector | Class | Quantity | Market Value | Allocation |",
        "| --- | --- | --- | --- | ---: | ---: | ---: |",
    ]
    for holding in report.holdings:
        quantity = format_quantity(holding.quantity)
        lines.append(
            f"| {_plain(holding.symbol)} | {_plain(holding.name)} "
            f"| {_plain(holding.sector) or '—'} "
            f"| {format_asset_class(holding.asset_class)} | {quantity} "
            f"| {holding.value.format()} | {_pct(holding.allocation)} |"
        )
    lines.append("")
    return "\n".join(lines)
