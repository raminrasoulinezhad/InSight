# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Chart addresses for stockanalysis.com."""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from moneytor.presentation.stock_chart import CHART_USER_AGENT, chart_is_missing, chart_url

_PNE = "https://stockanalysis.com/chart/TSX:PNE/"


def test_tsx_symbol_uses_the_tsx_prefix() -> None:
    assert chart_url("PNE", [("PNE", "TSX")]) == _PNE


def test_dot_to_suffix_is_tsx_when_the_exchange_is_blank() -> None:
    assert chart_url("PNE", [("PNE.TO", "")]) == _PNE


def test_us_listing_is_the_bare_ticker() -> None:
    assert chart_url("AAPL", [("AAPL", "NASDAQ")]) == "https://stockanalysis.com/chart/AAPL/"
    assert chart_url("BRK.B", [("BRK.B", "NYSE")]) == "https://stockanalysis.com/chart/BRK.B/"


def test_venture_cse_and_neo_use_their_own_prefixes() -> None:
    assert chart_url("AAG", [("AAG", "TSX-V")]) == "https://stockanalysis.com/chart/TSXV:AAG/"
    assert chart_url("MAXX", [("MAXX", "CSE")]) == "https://stockanalysis.com/chart/CSE:MAXX/"
    assert (
        chart_url("POWB", [("POWB", "CBOE CANADA")]) == "https://stockanalysis.com/chart/NEO:POWB/"
    )


def test_a_bare_ticker_with_no_venue_is_treated_as_us() -> None:
    # Wealthsimple often leaves the exchange blank. A dotted share class stays.
    assert chart_url("CCJ", [("CCJ", "")]) == "https://stockanalysis.com/chart/CCJ/"
    assert chart_url("BRK.B", [("BRK.B", "")]) == "https://stockanalysis.com/chart/BRK.B/"


def test_a_known_venue_wins_over_the_us_guess() -> None:
    assert chart_url("PNE", [("PNE", ""), ("PNE", "TSX")]) == _PNE


def test_cash_has_no_chart() -> None:
    assert chart_url("CASH:CAD", [("CASH:CAD", "")]) is None


def test_scr_and_tou_are_toronto_listings() -> None:
    # Both arrive as ``SCR.TO`` with a blank exchange from one broker and as
    # ``SCR`` on TSX from the other. Either lot has to address the TSX chart.
    scr = "https://stockanalysis.com/chart/TSX:SCR/"
    tou = "https://stockanalysis.com/chart/TSX:TOU/"
    assert chart_url("SCR", [("SCR.TO", ""), ("SCR", "TSX")]) == scr
    assert chart_url("TOU", [("TOU.TO", ""), ("TOU", "TSX")]) == tou
    assert chart_url("SCR", [("SCR.TO", "")]) == scr
    assert chart_url("TOU", [("TOU", "TSX")]) == tou


def test_only_a_404_means_the_chart_is_missing() -> None:
    # The site answers 403 when the request has no user agent, for symbols it
    # does publish. Treating that as "no chart" hid SCR and TOU.
    assert chart_is_missing(404)
    assert not chart_is_missing(200)
    assert not chart_is_missing(403)
    assert not chart_is_missing(None)


def test_scr_and_tou_charts_are_published() -> None:
    # Live check that the site still publishes these pages. Skipped offline.
    assert _status("https://stockanalysis.com/chart/TSX:SCR/") == 200
    assert _status("https://stockanalysis.com/chart/TSX:TOU/") == 200
    assert _status("https://stockanalysis.com/chart/SCR/") == 404


def _status(url: str) -> int:
    """The HTTP status for ``url``; skips the test when the site can't be reached."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": CHART_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:  # the site answered: a real result
        return int(exc.code)
    except (urllib.error.URLError, TimeoutError) as exc:  # no answer: offline, DNS, timeout
        pytest.skip(f"stockanalysis.com unreachable: {exc}")


def test_own_ticker_wins_over_another_listing() -> None:
    url = chart_url("CCO", [("CCJ", "NYSE"), ("CCO", "TSX")])
    assert url == "https://stockanalysis.com/chart/TSX:CCO/"


def test_cash_lines_and_unreadable_suffixed_listings_have_no_chart() -> None:
    assert chart_url("CASH:USD", [("CASH:USD", "")]) is None
    # A listing that names a venue but can't be read is never guessed as US.
    assert chart_url("XYZ", [("CASH:XYZ.TO", "")]) is None
