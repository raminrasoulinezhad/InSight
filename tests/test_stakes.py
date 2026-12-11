# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""13F holders: parsing, the one-filer rule, and quarter-end changes."""

import json
from datetime import date, timedelta

import pytest

from insight import notify, stakes
from insight.stakes import (
    attach_listings,
    collect_hits,
    filers_for_latest_quarter,
    filing_window,
    info_table_name,
    parse_info_table,
    pick_13f,
    position_changes,
    refresh_directory,
    remove_holder,
    resolve_filer,
    save,
)

_TABLE = b"""<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>AGNICO EAGLE MINES LTD</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>008474108</cusip>
    <value>100</value>
    <shrsOrPrnAmt><sshPrnamt>10</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>AGNICO EAGLE MINES LTD</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>008474108</cusip>
    <value>50</value>
    <shrsOrPrnAmt><sshPrnamt>5</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>SOMETHING CALL</nameOfIssuer>
    <titleOfClass>CALL</titleOfClass>
    <cusip>000000000</cusip>
    <value>1</value>
    <putCall>Call</putCall>
    <shrsOrPrnAmt><sshPrnamt>1</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>
"""


def test_share_rows_sum_by_cusip_and_skip_options():
    rows = parse_info_table(_TABLE)
    assert len(rows) == 1
    assert rows[0]["cusip"] == "008474108"
    assert rows[0]["shares"] == 15
    assert rows[0]["value"] == 150


def test_a_watchlist_name_match_supplies_the_listing_and_a_near_name_does_not():
    positions = parse_info_table(_TABLE)
    attach_listings(
        positions,
        [
            {"name": "Agnico Eagle Mines Limited", "exchange": "TSE", "ticker": "AEM"},
            {"name": "Agnico-Eagle Something Else", "exchange": "TSXV", "ticker": "NO"},
        ],
    )
    assert positions[0]["exchange"] == "TSE"
    assert positions[0]["ticker"] == "AEM"
    assert positions[0]["key"] == "TSE:AEM"


def test_two_watchlist_matches_stay_on_the_cusip():
    positions = [
        {"cusip": "008474108", "issuer_name": "AGNICO EAGLE MINES LTD", "shares": 1, "value": 1}
    ]
    attach_listings(
        positions,
        [
            {"name": "Agnico Eagle Mines Limited", "exchange": "TSE", "ticker": "AEM"},
            {"name": "Agnico Eagle Mines Limited", "exchange": "NYSE", "ticker": "AEM"},
        ],
    )
    assert positions[0]["key"] == "CUSIP:008474108"


def test_the_latest_quarters_original_wins_over_its_amendment():
    chosen = pick_13f(
        [
            {"form": "13F-HR", "filed": "2026-08-06", "period": "2026-06-30", "accession": "old"},
            {"form": "13F-HR", "filed": "2026-10-13", "period": "2026-09-30", "accession": "orig"},
            {
                "form": "13F-HR/A",
                "filed": "2026-11-03",
                "period": "2026-09-30",
                "accession": "amend",
            },
            {"form": "SC 13G", "filed": "2026-12-01", "period": "2026-12-01", "accession": "stake"},
        ]
    )
    assert chosen is not None
    assert chosen["accession"] == "orig", "an amendment usually adds a few rows only"
    only = pick_13f([{"form": "13F-HR/A", "filed": "2026-11-03", "period": "2026-09-30",
                      "accession": "amend"}])  # fmt: skip
    assert only is not None and only["accession"] == "amend"


def test_one_matching_filer_is_kept_and_two_are_not():
    assert resolve_filer(
        "Euro Pacific",
        [(1796651, "Euro Pacific Asset Management, LLC")],
    ) == (1796651, "Euro Pacific Asset Management, LLC")
    assert (
        resolve_filer(
            "Global Strategic",
            [
                (1, "GLOBAL STRATEGIC MANAGEMENT INC"),
                (2, "GLOBAL STRATEGIC RISK MANAGEMENT LP"),
            ],
        )
        is None
    )


def test_a_share_change_names_the_quarter_end_and_the_first_save_does_not_alert():
    current = {
        "period": "2026-09-30",
        "positions": [
            {
                "cusip": "008474108",
                "issuer_name": "AGNICO EAGLE MINES LTD",
                "shares": 15,
                "value": 1,
                "exchange": "TSE",
                "ticker": "AEM",
            }
        ],
    }
    assert position_changes(None, current) == []
    lines = position_changes(
        {
            "positions": [
                {
                    "cusip": "008474108",
                    "issuer_name": "AGNICO EAGLE MINES LTD",
                    "shares": 10,
                    "exchange": "TSE",
                    "ticker": "AEM",
                }
            ]
        },
        current,
    )
    assert len(lines) == 1
    assert "quarter-end 2026-09-30" in lines[0]
    assert "was 10" in lines[0]
    assert "not a trade" in lines[0]


def test_a_holder_with_no_bell_is_not_sent(tmp_path):
    path = tmp_path / "notify.json"
    path.write_text(json.dumps({"alarms": []}), encoding="utf-8")
    assert notify.notify_holder(path, "Euro Pacific Asset Management, LLC", ["a line"]) is False


def _hit(cik: str, name: str, period: str, filed: str, form: str) -> dict:
    return {
        "_source": {
            "ciks": [cik],
            "display_names": [f"{name}  (CIK {cik})"],
            "period_ending": period,
            "file_date": filed,
            "form": form,
        }
    }


def _page(value: int, relation: str, rows: list) -> dict:
    return {"hits": {"total": {"value": value, "relation": relation}, "hits": rows}}


def test_the_latest_quarter_keeps_one_name_per_filer():
    period, filers = filers_for_latest_quarter(
        [
            _hit("0000000001", "Old Name", "2026-06-30", "2026-08-01", "13F-HR"),
            _hit("0000000001", "New Name", "2026-09-30", "2026-11-01", "13F-HR"),
            _hit("0000000001", "New Name", "2026-09-30", "2026-11-14", "13F-HR/A"),
            _hit("0000000002", "Other Fund", "2026-06-30", "2026-08-02", "13F-HR"),
        ]
    )
    assert period == "2026-09-30"
    assert filers == [{"cik": 1, "name": "New Name"}]


def test_a_capped_search_is_fetched_in_pages_and_date_halves():
    class Client:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def get_json(self, url: str) -> dict:
            self.urls.append(url)
            if "startdt=2026-08-06&enddt=2026-12-04" in url:
                return _page(10000, "gte", [])
            if "from=0" in url:
                return _page(
                    1,
                    "eq",
                    [_hit("0000000003", "Paged Fund", "2026-09-30", "2026-11-02", "13F-HR")],
                )
            return _page(0, "eq", [])

    client = Client()
    hits = collect_hits(client, *filing_window(date(2026, 12, 4)))
    assert filing_window(date(2026, 12, 4)) == ("2026-08-06", "2026-12-04")
    assert any("startdt=2026-08-06&enddt=2026-10-05" in url for url in client.urls)
    assert any("startdt=2026-10-06&enddt=2026-12-04" in url for url in client.urls)
    assert any("from=0" in url and "forms=13F-HR%2FA" in url for url in client.urls)
    period, filers = filers_for_latest_quarter(hits)
    assert period == "2026-09-30"
    assert {row["name"] for row in filers} == {"Paged Fund"}


def test_search_pages_follow_the_offset():
    class Client:
        def get_json(self, url: str) -> dict:
            if "forms=13F-HR%2FA" in url:
                return _page(0, "eq", [])
            if "from=0" in url:
                return _page(2, "eq", [_hit("5", "One", "2026-09-30", "2026-11-01", "13F-HR")])
            if "from=1" in url:
                return _page(2, "eq", [_hit("6", "Two", "2026-09-30", "2026-11-02", "13F-HR")])
            return _page(0, "eq", [])

    hits = collect_hits(Client(), "2026-11-01", "2026-11-15")
    _, filers = filers_for_latest_quarter(hits)
    assert [row["name"] for row in filers] == ["One", "Two"]


def test_removing_a_holder_keeps_the_filer_directory(tmp_path):
    path = tmp_path / "stakes.json"
    save(
        path,
        {
            "holders": [{"name": "Alpha", "cik": 1, "positions": []}],
            "directory": {"period": "2026-09-30", "filers": [{"cik": 2, "name": "Beta"}]},
        },
    )
    ok, _ = remove_holder("Alpha", path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert ok is True
    assert doc["holders"] == []
    assert doc["directory"]["filers"] == [{"cik": 2, "name": "Beta"}]


def test_refresh_directory_stores_the_latest_quarter(tmp_path):
    class Client:
        def get_json(self, url: str) -> dict:
            if "from=0" in url and "forms=13F-HR&" in url:
                return _page(
                    1, "eq", [_hit("0000000004", "Gamma", "2026-09-30", "2026-11-01", "13F-HR")]
                )
            return _page(0, "eq", [])

    path = tmp_path / "stakes.json"
    save(path, {"holders": [{"name": "Alpha", "cik": 1, "positions": []}]})
    assert refresh_directory(path, Client(), date(2026, 12, 4)) == 1
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["holders"][0]["name"] == "Alpha"
    assert doc["directory"]["period"] == "2026-09-30"
    assert doc["directory"]["filers"] == [{"cik": 4, "name": "Gamma"}]


def test_the_holdings_file_is_the_xml_that_is_not_the_cover_sheet():
    assert (
        info_table_name([{"name": "primary_doc.xml"}, {"name": "EPAM_13F_InfoTable.xml"}])
        == "EPAM_13F_InfoTable.xml"
    )
    assert (
        info_table_name([{"name": "primary_doc.xml"}, {"name": "a.xml"}, {"name": "b.xml"}]) == ""
    )


def test_a_few_early_filers_do_not_shrink_the_directory():
    hits = [_hit(str(i), f"Fund {i}", "2026-09-30", "2026-11-01", "13F-HR") for i in range(1, 6)]
    hits.append(_hit("9", "Early Bird", "2026-12-31", "2027-01-05", "13F-HR"))
    period, filers = filers_for_latest_quarter(hits)
    assert period == "2026-09-30"
    assert len(filers) == 5


# ---- the arithmetic and parsing behind a 13F alert -----------------------------


def _report(period, *positions):
    return {
        "period": period,
        "positions": [
            {"cusip": c, "shares": s, "issuer_name": n, "ticker": t, "exchange": "TSE"}
            for c, s, n, t in positions
        ],
    }


class TestPositionChanges:
    def test_a_new_holding_and_a_sold_out_one_are_both_said(self):
        old = _report("2026-06-30", ("A1", 100, "Alpha Gold", "AG"), ("B2", 50, "Beta", ""))
        new = _report("2026-09-30", ("A1", 100, "Alpha Gold", "AG"), ("C3", 7, "Gamma", "GM"))
        lines = stakes.position_changes(old, new)
        assert lines == [
            "Beta: no longer reported at quarter-end 2026-09-30 (was 50 shares). "
            "This is a 13F holding, not a trade.",
            "Gamma (TSE:GM): 7 shares at quarter-end 2026-09-30, a new reported holding. "
            "This is a 13F holding, not a trade.",
        ]

    def test_an_unchanged_count_says_nothing(self):
        same = _report("2026-06-30", ("A1", 100, "Alpha", "AG"))
        assert stakes.position_changes(same, {**same, "period": "2026-09-30"}) == []

    def test_large_counts_are_grouped_for_reading(self):
        old = _report("2026-06-30", ("A1", 1_000_000, "Alpha", "AG"))
        new = _report("2026-09-30", ("A1", 1_250_000, "Alpha", "AG"))
        assert "1,250,000 shares" in stakes.position_changes(old, new)[0]
        assert "was 1,000,000" in stakes.position_changes(old, new)[0]

    def test_rows_without_a_cusip_are_ignored(self):
        old = _report("2026-06-30", ("", 100, "No id", ""))
        new = _report("2026-09-30", ("", 900, "No id", ""))
        assert stakes.position_changes(old, new) == []


class TestFilingRows:
    def test_parallel_columns_become_rows(self):
        rows = stakes.filing_rows(
            {
                "filings": {
                    "recent": {
                        "form": ["13F-HR", "4"],
                        "filingDate": ["2026-11-14", "2026-11-01"],
                        "reportDate": ["2026-09-30", ""],
                        "accessionNumber": ["0001-26-1", "0001-26-2"],
                    }
                }
            }
        )
        assert rows[0] == {
            "form": "13F-HR",
            "filed": "2026-11-14",
            "period": "2026-09-30",
            "accession": "0001-26-1",
        }

    def test_a_short_column_leaves_blanks_rather_than_failing(self):
        rows = stakes.filing_rows({"filings": {"recent": {"form": ["13F-HR", "13F-HR"]}}})
        assert [r["filed"] for r in rows] == ["", ""]

    def test_a_page_without_filings_is_empty(self):
        assert stakes.filing_rows({}) == []
        assert stakes.filing_rows({"filings": {"recent": "nope"}}) == []


class TestDateRanges:
    def test_the_window_is_the_last_120_days(self):
        assert stakes.filing_window(date(2026, 12, 10)) == ("2026-08-12", "2026-12-10")

    def test_halves_cover_the_range_without_overlap(self):
        (a, b), (c, d) = stakes.split_range("2026-01-01", "2026-01-31")
        assert (a, d) == ("2026-01-01", "2026-01-31")
        assert date.fromisoformat(c) - date.fromisoformat(b) == timedelta(days=1)

    def test_a_range_too_short_to_halve_is_not_split(self):
        assert stakes.split_range("2026-01-01", "2026-01-02") is None


class TestSearchRows:
    def test_a_row_drops_the_cik_suffix_and_leading_zeros(self):
        row = stakes.parse_search_hit(
            {
                "_source": {
                    "ciks": ["0001067983"],
                    "display_names": ["BERKSHIRE HATHAWAY INC  (CIK 0001067983)"],
                    "period_ending": "2026-09-30",
                    "file_date": "2026-11-14",
                    "form": "13F-HR",
                }
            }
        )
        assert row == {
            "cik": 1067983,
            "name": "BERKSHIRE HATHAWAY INC",
            "period": "2026-09-30",
            "filed": "2026-11-14",
            "form": "13F-HR",
        }

    @pytest.mark.parametrize(
        "source",
        [
            {},
            {"ciks": []},
            {"ciks": ["abc"], "display_names": ["X"]},
            {"ciks": ["0000000000"], "display_names": ["X"]},
            {"ciks": ["123"], "display_names": []},
        ],
    )
    def test_a_row_missing_its_filer_is_skipped(self, source):
        assert stakes.parse_search_hit({"_source": source}) is None
