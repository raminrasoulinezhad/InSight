# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Watchlist add/remove + helpers (insight.issuers)."""

import json
from typing import ClassVar

from insight import issuers
from insight.issuers import (
    add_to_watchlist,
    candidate_key,
    in_watchlist,
    map_exchange,
    remove_from_watchlist,
)


def make_config(tmp_path, companies=None):
    p = tmp_path / "companies.json"
    p.write_text(json.dumps({"companies": companies or []}))
    return p


def test_candidate_key_normalizes_case():
    assert candidate_key("tse", "abx") == "TSE:ABX"


def test_map_exchange_known_and_passthrough():
    assert map_exchange("TSX") == "TSE"
    assert map_exchange("nasdaq") == "NASDAQ"
    assert map_exchange("WEIRD") == "WEIRD"


def test_in_watchlist():
    cfg = {"companies": [{"exchange": "TSE", "ticker": "ABX"}]}
    assert in_watchlist(cfg, "tse", "abx") is True
    assert in_watchlist(cfg, "TSE", "FNV") is False


class TestAddToWatchlist:
    def test_adds_candidate(self, tmp_path):
        cfg = make_config(tmp_path)
        added, _msg = add_to_watchlist(
            cfg,
            {"legal_name": "New Found Gold", "exchange": "TSXV", "ticker": "NFG", "country": "CA"},
        )
        assert added is True
        data = json.loads(cfg.read_text())
        entry = data["companies"][0]
        assert entry["name"] == "New Found Gold"
        assert entry["exchange"] == "TSXV"
        assert entry["ticker"] == "NFG"
        assert entry["confirmed"] is True

    def test_rejects_duplicate(self, tmp_path):
        cfg = make_config(tmp_path, [{"name": "X", "exchange": "TSE", "ticker": "ABX"}])
        added, msg = add_to_watchlist(
            cfg, {"legal_name": "Barrick", "exchange": "TSE", "ticker": "abx"}
        )
        assert added is False
        assert "already" in msg.lower()

    def test_rejects_missing_fields(self, tmp_path):
        cfg = make_config(tmp_path)
        added, _ = add_to_watchlist(cfg, {"legal_name": "No Ticker", "exchange": "TSE"})
        assert added is False

    def test_uppercases_exchange_ticker(self, tmp_path):
        cfg = make_config(tmp_path)
        add_to_watchlist(cfg, {"name": "Lower Co", "exchange": "tse", "ticker": "low"})
        entry = json.loads(cfg.read_text())["companies"][0]
        assert entry["exchange"] == "TSE"
        assert entry["ticker"] == "LOW"


class TestRemoveFromWatchlist:
    def test_removes_existing(self, tmp_path):
        cfg = make_config(
            tmp_path,
            [
                {"name": "Barrick", "exchange": "TSE", "ticker": "ABX"},
                {"name": "Franco", "exchange": "TSE", "ticker": "FNV"},
            ],
        )
        removed, _msg = remove_from_watchlist(cfg, "tse", "abx")
        assert removed is True
        remaining = [c["ticker"] for c in json.loads(cfg.read_text())["companies"]]
        assert remaining == ["FNV"]

    def test_not_found(self, tmp_path):
        cfg = make_config(tmp_path, [{"name": "Barrick", "exchange": "TSE", "ticker": "ABX"}])
        removed, msg = remove_from_watchlist(cfg, "TSE", "NOPE")
        assert removed is False
        assert "not on the watchlist" in msg.lower()

    def test_missing_fields(self, tmp_path):
        cfg = make_config(tmp_path, [])
        removed, _ = remove_from_watchlist(cfg, "", "")
        assert removed is False


class TestSearchRanking:
    """The ranking and de-duplication behind every name lookup: Canada first,
    then the preferred exchange, and one row per issuer per country."""

    RAW: ClassVar[list[dict[str, str]]] = [
        {"symbol": "ABC", "exchange": "NYSE", "description": "Alpha Corp", "country": "US"},
        {
            "symbol": "ABC",
            "exchange": "TSXV",
            "description": "<em>Alpha</em> Corp",
            "country": "CA",
        },
        {"symbol": "ABC", "exchange": "TSX", "description": "Alpha Corp", "country": "CA"},
        {"symbol": "ABC", "exchange": "TSX", "description": "Alpha Corp", "country": "CA"},
        {"symbol": "ZZ", "exchange": "", "description": "No Exchange", "country": "CA"},
        {"symbol": "BET", "exchange": "CSE", "description": "Beta &amp; Co", "country": "CA"},
    ]

    def search(self, monkeypatch, **kw):
        import io
        import json

        seen = {}

        def fake_urlopen(req, timeout=0):
            seen["url"] = req.full_url
            return io.BytesIO(json.dumps(self.RAW).encode())

        monkeypatch.setattr(issuers.urllib.request, "urlopen", fake_urlopen)
        return issuers.search_issuers("alpha", **kw), seen

    def test_canada_comes_first_and_a_dual_listing_collapses_to_its_best_exchange(
        self, monkeypatch
    ):
        out, _ = self.search(monkeypatch)
        assert [(c["exchange"], c["ticker"]) for c in out] == [
            ("TSE", "ABC"),  # TSX beats TSXV for the same Canadian issuer
            ("CSE", "BET"),
            ("NYSE", "ABC"),  # a US listing of the same name is its own row
        ]

    def test_markup_in_names_is_removed(self, monkeypatch):
        out, _ = self.search(monkeypatch)
        assert "Beta & Co" in [c["legal_name"] for c in out]
        assert all("<" not in c["legal_name"] for c in out)

    def test_the_limit_is_kept(self, monkeypatch):
        out, _ = self.search(monkeypatch, limit=1)
        assert len(out) == 1

    def test_an_empty_name_asks_nothing(self, monkeypatch):
        def boom(*a, **k):
            raise AssertionError("no request for an empty name")

        monkeypatch.setattr(issuers.urllib.request, "urlopen", boom)
        assert issuers.search_issuers("  ") == []


def test_adds_at_the_same_time_all_land_and_leave_no_temp_files(tmp_path):
    # The server is threaded: two adds at once (search box, interview) once
    # read the same file and the second save dropped the first company.
    import threading

    cfg = tmp_path / "companies.json"
    cfg.write_text(json.dumps({"companies": []}))
    start = threading.Barrier(20)

    def add(i: int) -> None:
        start.wait()
        add_to_watchlist(cfg, {"name": f"Co {i}", "exchange": "TSE", "ticker": f"T{i}"})

    threads = [threading.Thread(target=add, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(json.loads(cfg.read_text())["companies"]) == 20
    assert [p.name for p in tmp_path.iterdir()] == ["companies.json"]


def test_a_damaged_watchlist_raises_and_stays_put(tmp_path):
    # Moved aside, the next start would seed the sample list in its place.
    cfg = tmp_path / "companies.json"
    cfg.write_text('{"companies": [', encoding="utf-8")
    try:
        add_to_watchlist(cfg, {"name": "X", "exchange": "TSE", "ticker": "X"})
    except ValueError as e:
        assert "companies.json" in str(e)
    else:
        raise AssertionError("a damaged watchlist was saved over")
    assert cfg.read_text(encoding="utf-8") == '{"companies": ['
