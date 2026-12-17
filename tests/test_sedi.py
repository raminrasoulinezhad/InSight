# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Pure-logic tests for the SEDI parser. No network / browser — the stateful
report-row walk (insider group headers + transaction rows) is exercised with
rows captured from a live SEDI Insider Transaction Detail report."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from insight import paths, sedi


class TestDateParsing:
    def test_iso_passthrough(self):
        assert sedi._parse_sedi_date("2026-06-16") == "2026-06-16"

    def test_embedded_iso(self):
        assert sedi._parse_sedi_date("filed 2026-06-16 (late)") == "2026-06-16"

    def test_alt_formats(self):
        assert sedi._parse_sedi_date("16-Jun-2026") == "2026-06-16"
        assert sedi._parse_sedi_date("Jun 16, 2026") == "2026-06-16"

    def test_junk_is_none(self):
        assert sedi._parse_sedi_date("") is None
        assert sedi._parse_sedi_date("Total") is None


class TestSearchQuery:
    def test_strips_trailing_corporate_suffix(self):
        assert sedi._search_query("Athabasca Oil Corporation") == "Athabasca Oil"
        assert sedi._search_query("West Red Lake Gold Mines Ltd.") == "West Red Lake Gold Mines"

    def test_strips_stacked_suffixes(self):
        assert sedi._search_query("Foo Holdings Co Ltd.") == "Foo Holdings"

    def test_keeps_plain_name_and_never_empties(self):
        assert sedi._search_query("New Found Gold") == "New Found Gold"
        # a bare suffix must not reduce to empty
        assert sedi._search_query("Inc") == "Inc"


class TestTransactionType:
    def test_market_buy_and_sell(self):
        nat = "10 - Acquisition or disposition in the public market"
        assert sedi._transaction_type(nat, 1000, None) == "Buy"
        assert sedi._transaction_type(nat, None, 1000) == "Sell"

    def test_a_plan_purchase_or_gift_is_not_a_buy(self):
        plan = "30 - Acquisition or disposition under a purchase/ownership plan"
        assert sedi._transaction_type(plan, 329, None).startswith("Acquisition or disposition")
        gift = "47 - Acquisition or disposition by gift"
        assert sedi._transaction_type(gift, None, 500) != "Sell"
        # a private placement is how a financier buys, so it stays a Buy
        placement = "16 - Acquisition or disposition under a prospectus exemption"
        assert sedi._transaction_type(placement, 1000, None) == "Buy"

    def test_option_natures_labelled(self):
        assert (
            sedi._transaction_type("51 - Exercise of options", 5000, None) == "Exercise of options"
        )
        assert sedi._transaction_type("50 - Grant of options", None, None) == "Grant of options"

    def test_uses_sedi_wording_stripped_of_code(self):
        # non-market natures keep SEDI's own description, minus the numeric code
        assert sedi._transaction_type("90 - Change in nature", None, None) == "Change in nature"
        assert sedi._transaction_type("57 - Exercise of rights", 100, None) == "Exercise of rights"


class TestIsCanadian:
    def test_infers_from_exchange_when_no_country(self):
        assert sedi.is_canadian({"exchange": "TSXV"}) is True
        assert sedi.is_canadian({"exchange": "NYSE"}) is False


class TestIsBotWall:
    def test_403_forbidden_title_is_wall(self):
        # Radware's hard block: "403 Forbidden" title + hex "Transaction ID" body.
        assert sedi._is_bot_wall("403 Forbidden", "https://www.sedi.ca/x", "") is True

    def test_radware_block_body_is_wall(self):
        body = "Access to this page has been denied because you are using automation tools."
        assert sedi._is_bot_wall("", "https://www.sedi.ca/x", body) is True

    def test_perfdrive_url_is_wall(self):
        assert sedi._is_bot_wall("Loading", "https://sedi.ca.perfdrive.com/?ssa=1", "") is True

    def test_normal_report_is_not_wall(self):
        # A real ITD report mentions "Transaction" columns but is not the wall.
        body = "Insider Transaction Detail  Transaction date  Nature of transaction"
        assert sedi._is_bot_wall("SEDI - Insider Transactions", "https://sedi.ca", body) is False


class TestNameAndRelationship:
    def test_flip_last_first(self):
        assert sedi._flip_name("Billan, Jason") == "Jason Billan"
        assert sedi._flip_name("Sprott, Eric S.") == "Eric S. Sprott"

    def test_flip_leaves_plain_names(self):
        assert sedi._flip_name("Eric Sprott") == "Eric Sprott"
        assert sedi._flip_name("") == ""

    def test_clean_relationship(self):
        assert (
            sedi._clean_relationship("5 - Senior Officer of Issuer") == "Senior Officer of Issuer"
        )
        assert sedi._clean_relationship("4 - Director of Issuer") == "Director of Issuer"


# Real transaction rows captured from a live SEDI ITD report (21 cells: leading
# padding, then ID, txn date, filing date, ownership, nature, signed amount, …).
def _txn_row(txn_id, tdate, nature, amount, price="", *, expiry=""):
    return [
        "",
        "",
        "",
        "",
        txn_id,
        tdate,
        "2099-01-01",
        "Direct Ownership :",
        nature,
        amount,
        price,
        "",
        "999,999",
        "",
        price,
        "",
        expiry,
        "Common Shares",
        amount,
        "999,999",
        "",
    ]


class TestReportRowToRecord:
    def test_market_buy_positive_amount(self):
        row = _txn_row(
            "4659760",
            "2026-02-06",
            "10 - Acquisition or disposition in the public market",
            "+12,500",
            "1.1400",
        )
        rec = sedi._report_row_to_record(
            row, "Sprott, Eric", "10% Security Holder", "WRLG Ltd.", "TSXV", "WRLG", "u", "now"
        )
        assert rec is not None
        assert rec.insider_name == "Eric Sprott"
        assert rec.insider_role == "10% Security Holder"
        assert rec.transaction_type == "Buy"
        assert rec.transaction_date == "2026-02-06"
        assert rec.shares == 12500
        assert rec.avg_price == 1.14
        assert rec.total_value == 12500 * 1.14
        assert rec.currency == "CAD"
        assert rec.source == "sedi"

    def test_usd_price_keeps_its_currency(self):
        row = _txn_row(
            "4810714",
            "2026-12-01",
            "30 - Acquisition or disposition under a purchase/ownership plan",
            "+80",
            "59.0256",
        )
        row[11] = "USD"  # the cell after the unit price
        rec = sedi._report_row_to_record(
            row, "Dilley, Margarita", "", "Fortis", "TSE", "FTS", "u", "now"
        )
        assert rec is not None
        assert rec.avg_price == 59.0256
        assert rec.currency == "USD"

    def test_a_price_that_is_the_share_count_is_dropped(self):
        row = _txn_row(
            "4700001",
            "2025-12-02",
            "10 - Acquisition or disposition in the public market",
            "+500,000",
            "500000.0000",
        )
        rec = sedi._report_row_to_record(
            row, "Giustra, Frank", "", "Copper Giant", "TSXV", "CGNT", "u", "now"
        )
        assert rec is not None
        assert rec.shares == 500000
        assert rec.avg_price is None
        assert rec.total_value is None

    def test_a_small_price_may_equal_the_share_count(self):
        row = _txn_row("4700002", "2025-06-01", "10 - public market", "+62", "62.0000")
        rec = sedi._report_row_to_record(row, "X", "", "Teck", "TSE", "TECK.A", "u", "now")
        assert rec is not None
        assert rec.avg_price == 62.0
        assert rec.total_value == 62 * 62

    def test_market_sell_negative_amount(self):
        row = _txn_row(
            "4659750",
            "2026-02-06",
            "10 - Acquisition or disposition in the public market",
            "-125,000",
            "1.1400",
        )
        rec = sedi._report_row_to_record(row, "Billan, Jason", "", "I", "TSXV", "WRLG", "u", "now")
        assert rec.transaction_type == "Sell"
        assert rec.shares == 125000

    def test_option_grant_labelled(self):
        row = _txn_row(
            "4303297",
            "2024-04-11",
            "50 - Grant of options",
            "+150,000",
            "0.9000",
            expiry="2029-04-11",
        )
        rec = sedi._report_row_to_record(row, "Billan, Jason", "", "I", "TSXV", "WRLG", "u", "now")
        assert rec.transaction_type == "Grant of options"
        assert rec.shares == 150000

    def test_opening_balance_skipped(self):
        # nature 00 with no amount is a baseline, not a trade
        row = _txn_row("4336969", "2024-06-24", "00 - Opening Balance-Initial SEDI Report", "")
        assert sedi._report_row_to_record(row, "X", "", "I", "TSXV", "WRLG", "u", "now") is None

    def test_non_transaction_row_returns_none(self):
        assert (
            sedi._report_row_to_record(["", "some text", ""], "X", "", "I", "T", "T", "u", "n")
            is None
        )


class TestParseReportRows:
    def test_carries_insider_across_group(self):
        rows = [
            ["Insider name:", "Billan, Jason", ""],
            ["Insider's Relationship to Issuer:", "5 - Senior Officer of Issuer", ""],
            ["Security designation:", "Common Shares", ""],
            _txn_row("4659749", "2026-02-06", "51 - Exercise of options", "+125,000", "0.5600"),
            _txn_row("4659750", "2026-02-06", "10 - public market", "-125,000", "1.1400"),
            ["Insider name:", "Sprott, Eric", ""],
            _txn_row("4700000", "2026-03-01", "10 - public market", "+40,000", "1.20"),
        ]
        recs = sedi._parse_report_rows(rows, "WRLG Ltd.", "TSXV", "WRLG", "u", "now")
        assert len(recs) == 3
        assert recs[0].insider_name == "Jason Billan"
        assert recs[0].insider_role == "Senior Officer of Issuer"
        assert recs[0].transaction_type == "Exercise of options"
        assert recs[1].insider_name == "Jason Billan"
        assert recs[1].transaction_type == "Sell"
        # a new group header switches the current insider
        assert recs[2].insider_name == "Eric Sprott"

    def test_debenture_rows_are_not_shares(self):
        rows = [
            ["Insider name:", "Brussa, John Albert", ""],
            ["Security designation:", "Debentures 8.25%", ""],
            _txn_row("4810111", "2026-12-01", "10 - public market", "+$55,000", "102.0000"),
            ["Security designation:", "Common Shares", ""],
            _txn_row("4810112", "2026-12-01", "10 - public market", "+5,000", "13.10"),
        ]
        recs = sedi._parse_report_rows(rows, "Cardinal Energy Ltd.", "TSE", "CJ", "u", "now")
        assert [(r.shares, r.avg_price) for r in recs] == [(5000, 13.1)]


class TestSediPageFilename:
    def test_upper_and_extension(self):
        assert paths.sedi_page_filename("tse", "abc") == "TSE_ABC.html"

    def test_preserves_dot_and_dash(self):
        # tickers like "ABC.A" / "ABC-B" stay legible in the filename
        assert paths.sedi_page_filename("TSXV", "ABC.A") == "TSXV_ABC.A.html"
        assert paths.sedi_page_filename("CSE", "ABC-B") == "CSE_ABC-B.html"

    def test_sanitizes_separators_and_traversal(self):
        # anything that could escape the pages dir is replaced with '_'
        fn = paths.sedi_page_filename("../etc", "a/b\\c")
        assert "/" not in fn and "\\" not in fn
        assert fn == ".._ETC_A_B_C.html"


class FakeCdp:
    """Records what would have been sent to Chrome's DevTools protocol."""

    def __init__(self, fail: bool = False):
        self.sent: list[tuple[str, dict]] = []
        self.fail = fail

    def send(self, method: str, params: dict | None = None) -> dict:
        if self.fail:
            raise RuntimeError("no window for target")
        self.sent.append((method, params or {}))
        return {"windowId": 7}

    def states(self) -> list[str]:
        return [p["bounds"]["windowState"] for m, p in self.sent if m == "Browser.setWindowBounds"]


class FakePage:
    def __init__(self):
        self.fronted = 0

    def bring_to_front(self) -> None:
        self.fronted += 1


def wired(cdp: FakeCdp | None = None, **kw) -> tuple[sedi.SediScraper, FakeCdp, FakePage]:
    """A scraper with a stub browser attached, without launching one."""
    cdp = cdp or FakeCdp()
    page = FakePage()
    s = sedi.SediScraper(**kw)
    s._ctx = type("Ctx", (), {"new_cdp_session": lambda self, p: cdp})()
    s._page = page
    return s, cdp, page


class TestTheWindowKeepsOutOfTheWay:
    """A SEDI scrape takes minutes and needs a human for perhaps ten seconds of
    it, so the browser stays minimized and un-minimizes itself for the CAPTCHA.
    Chrome is asked to move its own window (CDP) rather than the desktop being
    asked to move Chrome, because the latter has no portable answer: X11 needs
    wmctrl/xdotool installed and Wayland refuses outright."""

    def test_it_minimizes_itself_once_attached(self):
        s, cdp, _ = wired()
        s.hide_window()
        assert cdp.states() == ["minimized"]

    def test_asking_to_see_it_is_honoured(self):
        s, cdp, _ = wired(start_minimized=False)
        s.hide_window()
        assert cdp.states() == [], "--sedi-window means leave the window alone"

    def test_headless_has_no_window_to_move(self):
        s, cdp, _ = wired(headless=True)
        s.hide_window()
        s.show_window()
        assert cdp.sent == []

    def test_showing_it_restores_and_raises(self):
        s, cdp, page = wired()
        s.show_window()
        assert cdp.states() == ["normal"]
        assert page.fronted == 1, "un-minimizing is not enough if it is behind the app"

    def test_showing_it_ignores_start_minimized(self):
        # A CAPTCHA needs hands whatever the flag said. Only hiding is optional.
        s, cdp, _ = wired(start_minimized=False)
        s.show_window()
        assert cdp.states() == ["normal"]

    def test_the_window_handle_is_looked_up_once(self):
        s, cdp, _ = wired()
        for _ in range(3):
            s.hide_window()
        assert [m for m, _ in cdp.sent].count("Browser.getWindowForTarget") == 1
        assert cdp.states() == ["minimized"] * 3

    def test_a_window_that_will_not_move_is_not_fatal(self):
        # Some desktops refuse the request. Losing the scrape over cosmetics
        # would be a far worse outcome than a window sitting in the way.
        s, _cdp, page = wired(FakeCdp(fail=True))
        s.hide_window()
        s.show_window()
        assert page.fronted == 1, "the raise is attempted even if the resize failed"

    def test_nothing_is_sent_before_the_browser_exists(self):
        s = sedi.SediScraper()
        s.hide_window()  # __enter__ has not run; must not explode


class TestTheBotWallBringsTheWindowBack:
    def test_a_clear_page_leaves_the_window_alone(self, monkeypatch):
        s, cdp, _ = wired()
        monkeypatch.setattr(s, "_walled", lambda: False)
        s._clear_wall_or_raise("opening ITD search")
        assert cdp.sent == []

    def test_the_wall_raises_the_window_then_hides_it_again(self, monkeypatch, capsys):
        s, cdp, page = wired()
        seen = iter([True, False])  # walled, then solved
        monkeypatch.setattr(s, "_walled", lambda: next(seen))
        s._page.wait_for_timeout = lambda ms: None
        s._clear_wall_or_raise("running ITD search")
        assert cdp.states() == ["normal", "minimized"]
        assert page.fronted == 1

    def test_headless_still_fails_fast_rather_than_waiting(self):
        s, cdp, _ = wired(headless=True)
        s._walled = lambda: True
        try:
            s._clear_wall_or_raise("opening ITD search")
        except sedi.BotBlocked:
            pass
        else:
            raise AssertionError("headless cannot solve a CAPTCHA; it must not wait")
        assert cdp.sent == []


class TestBackgroundThrottlingIsOff:
    def test_the_launch_flags_keep_a_hidden_window_running(self):
        # Chrome throttles background timers to ~1/min. Radware's challenge and
        # SEDI's own scripts run on timers, so minimizing without these would
        # trade a window in the way for a scrape that crawls.
        import inspect

        src = inspect.getsource(sedi.SediScraper._launch)
        for flag in (
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ):
            assert flag in src


class TestEnteringHidesTheWindow:
    """The one place hiding has to happen: right after the browser appears."""

    def test_the_window_is_minimized_as_soon_as_it_exists(self, monkeypatch):
        cdp, page = FakeCdp(), FakePage()
        ctx = type("Ctx", (), {"new_cdp_session": lambda self, p: cdp, "pages": [page]})()
        stealth = type("CM", (), {"use_sync": lambda self, pw: pw})()
        monkeypatch.setattr(sedi, "Stealth", lambda: stealth)
        monkeypatch.setattr(
            sedi, "sync_playwright", lambda: type("PW", (), {"__enter__": lambda s: s})()
        )
        s = sedi.SediScraper()
        monkeypatch.setattr(s, "_launch", lambda channel: ctx)
        with monkeypatch.context():
            s.__enter__()
        assert cdp.states() == ["minimized"]


class FakeLocator:
    """Records which flavour of click it was asked for."""

    def __init__(self) -> None:
        self.clicked: list[int | None] = []
        self.dispatched: list[tuple[str, int | None]] = []

    def click(self, timeout: int | None = None) -> None:
        self.clicked.append(timeout)

    def dispatch_event(self, type: str, timeout: int | None = None) -> None:
        self.dispatched.append((type, timeout))


class TestClickingDoesNotPopTheWindowUp:
    """A real click reaches Chrome's Input domain, and Chrome restores a
    minimized window when it gets one. With up to two clicks per company, that
    was the window jumping to the front over and over for a whole batch."""

    def test_a_hidden_window_dispatches_instead_of_clicking(self):
        s, _cdp, _page = wired()
        loc = FakeLocator()
        s._click(loc)
        assert loc.dispatched == [("click", 8000)]
        assert loc.clicked == []

    def test_a_visible_window_gets_the_real_click(self):
        s, _cdp, _page = wired(start_minimized=False)
        loc = FakeLocator()
        s._click(loc)
        assert loc.clicked == [8000]
        assert loc.dispatched == []

    def test_headless_gets_the_real_click(self):
        # No window exists to protect, so use the more faithful input.
        s, _cdp, _page = wired(headless=True)
        loc = FakeLocator()
        s._click(loc)
        assert loc.clicked == [8000]
        assert loc.dispatched == []

    def test_the_timeout_is_carried_through_either_path(self):
        hidden, _c, _p = wired()
        shown, _c2, _p2 = wired(start_minimized=False)
        a, b = FakeLocator(), FakeLocator()
        hidden._click(a, timeout=1234)
        shown._click(b, timeout=1234)
        assert a.dispatched == [("click", 1234)]
        assert b.clicked == [1234]

    def test_every_click_in_the_scrape_goes_through_the_helper(self):
        # A raw .click() anywhere else re-introduces the pop-up, and it would
        # only show up on a live run.
        import inspect

        for fn in (
            sedi.SediScraper._fill_search,
            sedi.SediScraper._select_issuer_if_needed,
            sedi.SediScraper._select_insider_if_needed,
        ):
            src = inspect.getsource(fn)
            assert ".click(" not in src, f"{fn.__name__} clicks directly"
            assert "self._click(" in src, f"{fn.__name__} never clicks at all"


class TestABlockedSearchIsNotAnEmptyResult:
    """Radware can let the form load and then swallow the submit. Read as "no
    rows", that wiped the company's cache and saved a blank form as its page."""

    def test_a_navigation_stuck_on_the_validator_is_a_dead_wall(self):
        assert sedi._is_dead_wall("Loading http://validate.perfdrive.com/c2", "about:blank")
        assert sedi._is_dead_wall("validate.perfdrive.com", "chrome-error://chromewebdata/")

    def test_a_slow_sedi_page_is_not_a_dead_wall(self):
        url = "https://www.sedi.ca/sedi/SVTItdController?locale=en_CA"
        assert not sedi._is_dead_wall("SEDI", url)

    def test_the_criteria_heading_marks_the_form(self):
        assert sedi._is_search_form("Insider transaction detail - Enter Search criteria ...")
        assert not sedi._is_search_form("Issuer name: Franco-Nevada Corporation ...")

    def wired_to(self, body: str) -> sedi.SediScraper:
        s = sedi.SediScraper()
        s._page = type("P", (), {"inner_text": lambda self, sel: body})()
        return s

    def test_still_on_the_form_after_search_is_not_submitted(self):
        assert not self.wired_to("Insider transaction detail - Enter Search criteria")._submitted()

    def test_a_sedi_validation_error_is_an_answer(self):
        # SEDI re-shows the form with a banner for its own errors; that is a
        # real answer about the query, not a block.
        s = self.wired_to("Enter Search criteria  Error: Date cannot be future dated")
        assert s._submitted()

    def test_a_report_page_is_submitted(self):
        assert self.wired_to("Issuer name: Franco-Nevada Corporation")._submitted()


class TestABotCheckOnTheSearchIsSeenThrough:
    """SEDI answered searches with a redirect to its bot check, Chrome's CSP
    kept the form from following it, and the run gave up "blocked 3 times in a
    row" with the check never on screen."""

    def scraper(self, monkeypatch, outcomes):
        s = sedi.SediScraper()
        s._page = type("P", (), {"wait_for_timeout": lambda self, ms: None})()
        calls = {"searches": 0, "walls": 0}
        monkeypatch.setattr(s, "_wait_ready", lambda kind: None)
        monkeypatch.setattr(s, "_open_search", lambda: None)

        def fill(select_type, query, start=None, end=None):
            calls["searches"] += 1

        monkeypatch.setattr(s, "_fill_search", fill)
        monkeypatch.setattr(
            s, "_clear_wall_or_raise", lambda ctx: calls.update(walls=calls["walls"] + 1)
        )
        monkeypatch.setattr(s, "_submitted", lambda: outcomes.pop(0))
        monkeypatch.setattr(s, "_dump", lambda label: None)
        return s, calls

    def test_a_held_search_is_run_again_after_the_check(self, monkeypatch):
        s, calls = self.scraper(monkeypatch, [False, True])
        assert s._search("8", "Franco-Nevada", "TSE:FNV") is True
        assert calls["searches"] == 2 and calls["walls"] == 2

    def test_two_holds_in_a_row_are_a_block(self, monkeypatch):
        s, calls = self.scraper(monkeypatch, [False, False])
        with pytest.raises(sedi.BotBlocked):
            s._search("8", "Franco-Nevada", "TSE:FNV")
        assert calls["searches"] == 2

    def test_the_browser_may_follow_sedis_redirect_to_its_check(self):
        import inspect

        assert "bypass_csp=True" in inspect.getsource(sedi.SediScraper._launch)


class TestTheBrowserDoesNotLieAboutItsVersion:
    def test_no_user_agent_override_at_launch(self):
        # Claiming Chrome 124 from Chrome 155 makes the browser contradict its
        # own client hints, which bot walls notice.
        import inspect

        src = inspect.getsource(sedi.SediScraper._launch)
        assert "user_agent=" not in src.replace("No user_agent override", "")


class TestAClosedBrowserIsNamed:
    def test_opening_a_search_in_a_closed_browser_says_so(self):
        s = sedi.SediScraper()
        s._page = type("P", (), {"is_closed": lambda self: True})()
        with pytest.raises(sedi.BrowserGone):
            s._open_search()


class TestACompanyNamedDifferentlyOnSedi:
    """SEDI's 'starts with' is literal: the watchlist's "Metalla Royalty &
    Streaming" is SEDI's "Metalla Royalty and Streaming Ltd.", so the company
    came back NOT COVERED on every run."""

    def test_and_and_ampersand_are_both_tried_then_the_first_two_words(self):
        assert sedi.issuer_queries("Metalla Royalty & Streaming Ltd.") == [
            "Metalla Royalty & Streaming",
            "Metalla Royalty and Streaming",
            "Metalla Royalty",
            "Metalla",
        ]
        assert sedi.issuer_queries("Americas Gold and Silver Corporation") == [
            "Americas Gold and Silver",
            "Americas Gold & Silver",
            "Americas Gold",
            "Americas",
        ]

    def test_history_and_qualifiers_are_not_searched_for(self):
        assert sedi.issuer_queries("Fireweed Metals Corp. (formerly Fireweed Zinc Ltd.)")[0] == (
            "Fireweed Metals"
        )
        assert sedi.issuer_queries("International Petroleum Corp. (British Columbia)")[0] == (
            "International Petroleum"
        )
        assert sedi.issuer_queries("Emerita Resources Corp. formerly Emerita Gold Corp.")[0] == (
            "Emerita Resources"
        )

    def test_a_hyphen_in_another_place_falls_back_to_the_first_word(self):
        assert sedi.issuer_queries("Alimentation-Couche Tard, Inc.")[-1] == "Alimentation"
        assert sedi.same_listing_name(
            "Alimentation-Couche Tard, Inc.", "Alimentation Couche-Tard Inc."
        )

    def test_a_short_first_word_is_never_searched_alone(self):
        assert "Gold" not in sedi.issuer_queries("Gold Royalty Corp. Holdings Ltd")

    def test_a_short_name_is_tried_once(self):
        assert sedi.issuer_queries("Fortis Inc.") == ["Fortis"]

    def test_the_row_with_the_same_name_is_picked(self):
        rows = [
            "View 00001234 Metallic Minerals Corp.",
            "View 00005157 Metalla Royalty and Streaming Ltd.",
        ]
        assert sedi.pick_issuer_row(rows, "Metalla Royalty & Streaming Ltd.", strict=True) == 1

    def test_after_a_shortened_search_a_stranger_is_never_picked(self):
        rows = ["View 00001234 Metalla Holdings Inc."]
        assert sedi.pick_issuer_row(rows, "Metalla Royalty & Streaming Ltd.", strict=True) is None

    def test_with_the_full_name_the_first_row_is_still_a_safe_fallback(self):
        rows = ["View 00000001 Athabasca Oil Corporation (formerly X)"]
        assert sedi.pick_issuer_row(rows, "Athabasca Oil", strict=False) == 0

    def test_rows_under_sedis_spelling_keep_the_ticker(self):
        # Passed in as "&", reported by SEDI as "and": still the same company.
        assert sedi._same_issuer(
            "Metalla Royalty & Streaming Ltd.", "Metalla Royalty and Streaming Ltd."
        )
        assert not sedi._same_issuer("Metalla Royalty & Streaming Ltd.", "Metallic Minerals Corp.")


class TestWhichCompaniesSediIsAskedAbout:
    def test_a_us_board_is_not_canadian_whatever_the_country_says(self):
        # Nine US and Australian companies on one watchlist carried country
        # "CA", so every run searched SEDI for them.
        assert sedi.is_canadian({"exchange": "NYSE", "country": "CA"}) is False
        assert sedi.is_canadian({"exchange": "ASX", "country": "CA"}) is False

    def test_a_canadian_board_is_canadian(self):
        assert sedi.is_canadian({"exchange": "TSXV", "country": "US"}) is True

    def test_the_country_settles_an_unknown_board(self):
        assert sedi.is_canadian({"exchange": "", "country": "CA"}) is True
        assert sedi.is_canadian({"exchange": "XYZ"}) is False


def _rec(d: str) -> sedi.InsiderTransaction:
    return sedi.InsiderTransaction(
        issuer_name="X Corp", exchange="TSE", ticker="X", insider_name="A B", transaction_date=d
    )


class TestABusyCompanyIsFetchedInPieces:
    """SEDI stops a report near 500 rows ("Your search returned more results
    than can be displayed"): 36 of 163 companies came back with exactly 501
    trades, silently missing part of the two years."""

    def scraper(self, monkeypatch, capacity: int):
        """A SEDI whose report holds `capacity` rows; one trade per day."""
        s = sedi.SediScraper()
        s._today = date(2026, 10, 21)
        last = {"n": 0}

        def window(start, end, first):
            lo = start or s._full_start(s._today)
            hi = end or s._today
            days = (hi - lo).days + 1
            last["n"] = days
            shown = min(days, capacity + 1)
            return [_rec((lo + timedelta(days=i)).isoformat()) for i in range(shown)]

        monkeypatch.setattr(s, "_truncated", lambda recs: last["n"] > capacity)
        return s, window

    def test_a_short_report_is_one_search(self, monkeypatch):
        s, window = self.scraper(monkeypatch, capacity=5000)
        recs, complete = s._split_fetch(window, None, None, "TSE:X")
        assert complete and len(recs) == (date(2026, 10, 21) - date(2024, 1, 1)).days + 1

    def test_a_cut_report_is_split_until_every_day_is_in(self, monkeypatch):
        s, window = self.scraper(monkeypatch, capacity=500)
        recs, complete = s._split_fetch(window, None, None, "TSE:X")
        dates = [r.transaction_date for r in recs]
        assert complete
        assert len(dates) == len(set(dates)), "the halves never repeat a trade"
        assert len(dates) == (date(2026, 10, 21) - date(2024, 1, 1)).days + 1, "nothing missing"

    def test_a_window_that_cannot_be_narrowed_enough_says_so(self, monkeypatch):
        s, window = self.scraper(monkeypatch, capacity=3)
        _recs, complete = s._split_fetch(window, None, None, "TSE:X")
        assert complete is False


@pytest.fixture(autouse=True)
def _currency_read_long_ago(monkeypatch):
    """History dates in these tests predate the currency fix; it has its own test."""
    monkeypatch.setattr(sedi, "_CURRENCY_READ_SINCE", date(2000, 1, 1))


class TestAfterTheFirstFullFetchOnlyWhatIsNew:
    def test_a_full_fetch_before_currency_was_read_is_done_again(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sedi, "_CURRENCY_READ_SINCE", date(2026, 12, 4))
        h = tmp_path / "h.json"
        h.write_text(json.dumps({"TSE:X": {"until": "2026-12-08", "full": "2026-10-27"}}))
        s = sedi.SediScraper(history_path=h)
        assert s._resumes_from("TSE:X", today=date(2026, 12, 9)) is None
        h.write_text(json.dumps({"TSE:X": {"until": "2026-12-08", "full": "2026-12-05"}}))
        assert s._resumes_from("TSE:X", today=date(2026, 12, 9)) == date(2026, 11, 8)

    def test_no_history_means_the_whole_window(self, tmp_path: Path):
        s = sedi.SediScraper(history_path=tmp_path / "h.json")
        assert s._resumes_from("TSE:X") is None

    def test_a_remembered_company_resumes_a_month_before_it_ended(self, tmp_path: Path):
        s = sedi.SediScraper(history_path=tmp_path / "h.json")
        s._today = date(2026, 10, 21)
        s._remember("TSE:X")
        assert s._resumes_from("TSE:X") == date(2026, 9, 21)
        assert sedi.SediScraper(history_path=tmp_path / "h.json")._resumes_from("TSE:Y") is None

    def test_without_a_history_file_nothing_is_remembered(self):
        s = sedi.SediScraper()
        s._today = date(2026, 10, 21)
        s._remember("TSE:X")
        assert s._resumes_from("TSE:X") is None

    def test_an_incomplete_fetch_is_not_remembered(self, tmp_path: Path, monkeypatch):
        s = sedi.SediScraper(history_path=tmp_path / "h.json")
        s._today = date(2026, 10, 21)
        # still cut short at the smallest window: some rows, but not all
        monkeypatch.setattr(s, "_split_fetch", lambda *a, **k: ([_rec("2026-01-01")], False))
        s.fetch("TSE", "X", "X Corp")
        assert s._resumes_from("TSE:X") is None, "it will be fetched in full again"


class TestAPageIsReadyWhenItsControlIs:
    """Fixed pauses used to sit after every SEDI page. Readiness is the page
    itself: the next control, or the bot check. A blank document mid-navigation
    is neither."""

    def snap(self, **over):
        base = {
            "title": "SEDI",
            "url": "https://www.sedi.ca/sedi/SVTItdController",
            "body": "",
            "has_form": False,
            "field_enabled": False,
            "has_picker": False,
        }
        base.update(over)
        return base

    def test_there_is_no_gap_between_companies(self):
        assert sedi.SEDI_PAUSE_S == 0

    def test_the_form_and_the_value_box_are_their_own_controls(self):
        assert sedi._snap_ready("form", self.snap(has_form=True))
        assert not sedi._snap_ready("form", self.snap())
        assert sedi._snap_ready("field", self.snap(field_enabled=True))
        assert not sedi._snap_ready("field", self.snap(has_form=True))

    def test_a_blank_page_is_not_an_answer_or_a_report(self):
        assert not sedi._snap_ready("answer", self.snap())
        assert not sedi._snap_ready("report", self.snap(body="   "))

    def test_the_search_form_is_not_an_answer_unless_sedi_rejected_it(self):
        form = "Insider transaction detail - Enter Search criteria"
        rejected = form + " Error: Date cannot be future dated"
        assert not sedi._snap_ready("answer", self.snap(body=form, has_form=True))
        assert sedi._snap_ready("answer", self.snap(body=rejected))

    def test_a_picker_and_a_report_are_answers_and_only_the_report_is_a_report(self):
        picker = self.snap(body="Select issuer", has_picker=True)
        report = self.snap(body="Issuer name: Franco-Nevada Corporation")
        assert sedi._snap_ready("answer", picker)
        assert not sedi._snap_ready("report", picker)
        assert sedi._snap_ready("answer", report)
        assert sedi._snap_ready("report", report)
        insider = self.snap(body="Insider name: Sprott, Eric")
        assert sedi._snap_ready("report", insider)

    def test_no_results_is_ready_for_both_searches(self):
        empty = self.snap(body="Your search found no results")
        assert sedi._snap_ready("answer", empty)
        assert sedi._snap_ready("report", empty)

    def test_a_bot_wall_is_ready_for_every_step(self):
        wall = self.snap(title="Radware Bot Manager Captcha", body="")
        for kind in ("form", "field", "answer", "report"):
            assert sedi._snap_ready(kind, wall)


class TestTheFormGetsTheWindow:
    def test_from_and_to_are_the_windows_own_dates(self):
        calls: list = []

        class Page:
            def select_option(self, sel, value=None, label=None, timeout=None):
                calls.append((sel, value if value is not None else label))

            def fill(self, sel, value, timeout=None):
                calls.append((sel, value))

            def is_closed(self):
                return False

            def evaluate(self, js):
                return {
                    "title": "SEDI",
                    "url": "https://www.sedi.ca/sedi/SVTItdController",
                    "body": "Enter Search criteria",
                    "has_form": True,
                    "field_enabled": True,
                    "has_picker": False,
                }

            def wait_for_timeout(self, ms):
                pass

            def locator(self, sel):
                return sel

        s = sedi.SediScraper(headless=True)
        s._page = Page()
        s._sedi_today = lambda: date(2026, 10, 21)
        s._click = lambda target, timeout=8000: None
        s._fill_search("8", "Franco-Nevada", date(2025, 3, 7), date(2025, 9, 30))
        got = dict(calls)
        assert (got["select[name='MONTH_FROM_PUBLIC']"], got["select[name='DAY_FROM_PUBLIC']"]) == (
            "2",
            "7",
        )
        assert got["input[name='YEAR_FROM_PUBLIC']"] == "2025"
        assert (got["select[name='MONTH_TO_PUBLIC']"], got["select[name='DAY_TO_PUBLIC']"]) == (
            "8",
            "30",
        )


class TestACheckThatArrivesMidFill:
    """At 11:06 on 2026-10-21 the check replaced the form while it was being
    filled in: read as a broken form, the piece came back empty."""

    def test_the_check_is_seen_through_and_the_search_retried(self, monkeypatch):
        s = sedi.SediScraper()
        s._page = type("P", (), {"wait_for_timeout": lambda self, ms: None})()
        monkeypatch.setattr(s, "_wait_ready", lambda kind: None)
        fills = {"n": 0}
        walls = []

        def fill(*a, **k):
            fills["n"] += 1
            if fills["n"] == 1:
                raise RuntimeError("no SELECT_TYPE: the page is the check")

        monkeypatch.setattr(s, "_open_search", lambda: None)
        monkeypatch.setattr(s, "_fill_search", fill)
        monkeypatch.setattr(s, "_walled", lambda: fills["n"] == 1)
        monkeypatch.setattr(s, "_clear_wall_or_raise", lambda ctx: walls.append(ctx))
        monkeypatch.setattr(s, "_submitted", lambda: True)
        assert s._search("8", "TC Energy", "TSE:TRP") is True
        assert fills["n"] == 2 and walls[0] == "filling the ITD search"

    def test_a_piece_that_could_not_be_searched_is_a_gap(self, monkeypatch):
        s = sedi.SediScraper()
        s._today = date(2026, 10, 21)

        def window(start, end, first):
            raise sedi._WindowFailed

        recs, complete = s._split_fetch(window, None, None, "TSE:TRP")
        assert recs == [] and complete is False, "never remembered as complete"

    def test_a_company_whose_search_could_not_run_fails_rather_than_reads_empty(self, monkeypatch):
        s = sedi.SediScraper()
        monkeypatch.setattr(s, "_split_fetch", lambda *a, **k: ([], False))
        with pytest.raises(RuntimeError):
            s.fetch("TSXV", "BRC", "Blackrock Silver Corp")


class TestWaitingForAPersonOnTheCheck:
    """2026-10-27: three companies waited out the check for 4 minutes each and
    the SEDI phase stopped, with the app saying only "Fetching 1 of 190"."""

    def scraper(self, monkeypatch, html: str):
        s = sedi.SediScraper(manual_wait_s=30)
        reloads, notices, dumps = [], [], []

        class Page:
            def wait_for_timeout(self, ms):
                pass

            def title(self):
                return "Radware Bot Manager Captcha"

            def content(self):
                return html

            def reload(self, **k):
                reloads.append(1)

        s._page = Page()
        s._on_notice = notices.append
        monkeypatch.setattr(s, "_walled", lambda: True)
        monkeypatch.setattr(s, "show_window", lambda: None)
        monkeypatch.setattr(s, "_dump", dumps.append)
        return s, reloads, notices, dumps

    def test_a_puzzle_is_never_reloaded_under_the_person_solving_it(self, monkeypatch):
        s, reloads, _n, _d = self.scraper(monkeypatch, '<div class="h-captcha" data-sitekey="x">')
        with pytest.raises(sedi.BotBlocked):
            s._clear_wall_or_raise("opening ITD search")
        assert reloads == []

    def test_a_bare_block_page_is_still_nudged_with_reloads(self, monkeypatch):
        s, reloads, _n, _d = self.scraper(monkeypatch, "<h1>403 Forbidden</h1> Transaction ID")
        with pytest.raises(sedi.BotBlocked):
            s._clear_wall_or_raise("opening ITD search")
        assert len(reloads) >= 1

    def test_the_app_is_told_and_untold(self, monkeypatch):
        s, _r, notices, _d = self.scraper(monkeypatch, '<iframe src="hcaptcha.com">')
        with pytest.raises(sedi.BotBlocked):
            s._clear_wall_or_raise("opening ITD search")
        assert notices[0].startswith("SEDI needs you") and notices[-1] == ""

    def test_what_sedi_showed_is_kept_when_nobody_solves_it(self, monkeypatch):
        s, _r, _n, dumps = self.scraper(monkeypatch, '<iframe src="hcaptcha.com">')
        with pytest.raises(sedi.BotBlocked):
            s._clear_wall_or_raise("opening ITD search")
        assert dumps == ["wall_timeout_opening_ITD_search"]


class TestAFreshBrowserBeforeGivingUp:
    def test_a_blocked_company_gets_one_fresh_session(self, monkeypatch):
        s = sedi.SediScraper()
        relaunches = []
        monkeypatch.setattr(s, "_relaunch", lambda: relaunches.append(1))
        outcomes = [sedi.BotBlocked("check never cleared"), ["rows"]]

        def run():
            r = outcomes.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        assert s._with_one_fresh_start(run, "TSE:FNV") == ["rows"]
        assert relaunches == [1]

    def test_only_one(self, monkeypatch):
        s = sedi.SediScraper()
        monkeypatch.setattr(s, "_relaunch", lambda: None)

        def run():
            raise sedi.BotBlocked("still walled")

        with pytest.raises(sedi.BotBlocked):
            s._with_one_fresh_start(run, "TSE:FNV")

    def test_a_dead_check_server_is_not_retried(self, monkeypatch):
        s = sedi.SediScraper()
        relaunches = []
        monkeypatch.setattr(s, "_relaunch", lambda: relaunches.append(1))

        def run():
            raise sedi.BotBlocked("validator not responding", fatal=True)

        with pytest.raises(sedi.BotBlocked):
            s._with_one_fresh_start(run, "TSE:FNV")
        assert relaunches == []

    def test_a_solvable_check_is_told_from_a_bare_block(self):
        assert sedi._is_solvable_check("x", '<div class="h-captcha" data-sitekey="k">')
        assert not sedi._is_solvable_check("403 Forbidden", "Transaction ID: 1f2e")


class TestAQuietMonthIsNotAWrongName:
    """SEDI answers "no results" for an unknown name and for a quiet month alike.
    Retrying name variants on every quiet company cost up to five searches each."""

    def scraper(self, monkeypatch, tmp_path: Path, history: dict):
        h = tmp_path / "h.json"
        h.write_text(json.dumps(history))
        s = sedi.SediScraper(history_path=h)
        s._today = date(2026, 10, 27)
        searches: list[str] = []

        def search(select_type, query, label, start=None, end=None):
            searches.append(query)
            return True

        monkeypatch.setattr(s, "_search", search)
        monkeypatch.setattr(s, "_found_nothing", lambda: True)
        monkeypatch.setattr(s, "_select_issuer_if_needed", lambda *a, **k: None)
        monkeypatch.setattr(s, "_extract_rows", lambda: [])
        monkeypatch.setattr(s, "_truncated", lambda recs: False)
        monkeypatch.setattr(s, "_log_page_error", lambda *a: None)
        monkeypatch.setattr(s, "_dump", lambda *a: None)
        return s, searches, h

    def test_a_follow_up_tries_one_search_only(self, monkeypatch, tmp_path: Path):
        s, searches, _h = self.scraper(
            monkeypatch, tmp_path, {"TSE:FNV": {"until": "2026-10-21", "full": "2026-10-21"}}
        )
        assert s.fetch("TSE", "FNV", "Franco-Nevada Corporation") == []
        assert searches == ["Franco-Nevada"], "quiet, not a wrong name"

    def test_it_uses_the_text_that_worked_before(self, monkeypatch, tmp_path: Path):
        entry = {
            "until": "2026-10-21",
            "full": "2026-10-21",
            "query": "Metalla Royalty and Streaming",
        }
        s, searches, _h = self.scraper(monkeypatch, tmp_path, {"TSXV:MTA": entry})
        s.fetch("TSXV", "MTA", "Metalla Royalty & Streaming Ltd.")
        assert searches == ["Metalla Royalty and Streaming"]

    def test_a_full_fetch_still_tries_the_variants_and_remembers(self, monkeypatch, tmp_path: Path):
        s, searches, h = self.scraper(monkeypatch, tmp_path, {})
        s.fetch("TSXV", "MTA", "Metalla Royalty & Streaming Ltd.")
        assert len(searches) == 4
        saved = json.loads(h.read_text())["TSXV:MTA"]
        assert saved["full"] == "2026-10-27" and saved["until"] == "2026-10-27"

    def test_every_ninety_days_a_full_fetch_again(self, tmp_path: Path):
        h = tmp_path / "h.json"
        h.write_text(json.dumps({"TSE:X": {"until": "2026-10-20", "full": "2026-07-01"}}))
        s = sedi.SediScraper(history_path=h)
        assert s._resumes_from("TSE:X", today=date(2026, 10, 27)) is None
        assert s._resumes_from("TSE:X", today=date(2026, 8, 1)) == date(2026, 9, 20)

    def test_an_older_bare_date_history_still_reads(self, tmp_path: Path):
        h = tmp_path / "h.json"
        h.write_text(json.dumps({"TSE:X": "2026-10-21"}))
        s = sedi.SediScraper(history_path=h)
        assert s._resumes_from("TSE:X", today=date(2026, 10, 27)) == date(2026, 9, 21)


class TestInsiderFetchMatchesCompanySpeed:
    def test_follow_up_insider_fetch_resumes_from_history(self, tmp_path: Path, monkeypatch):
        h = tmp_path / "h.json"
        s = sedi.SediScraper(history_path=h)
        s._today = date(2026, 10, 27)
        windows: list[tuple[date | None, date | None]] = []

        def fake_search(select_type, query, label, start=None, end=None):
            windows.append((start, end))
            return True

        monkeypatch.setattr(s, "_search", fake_search)
        monkeypatch.setattr(s, "_found_nothing", lambda: False)
        monkeypatch.setattr(s, "_select_insider_if_needed", lambda *a, **k: None)
        monkeypatch.setattr(
            s,
            "_extract_rows",
            lambda: [
                ["Issuer Name:", "Athabasca Oil Corporation"],
                ["Insider Name:", "Sprott, Eric"],
                [
                    "1234567",
                    "2026-10-25",
                    "Common Shares",
                    "",
                    "10 - Acquisition in the public market",
                    "100",
                    "$5.00",
                ],
            ],
        )
        monkeypatch.setattr(s, "_truncated", lambda recs: False)

        recs1 = s.fetch_insider("Eric Sprott")
        assert len(recs1) == 1
        assert windows[-1] == (None, None), "first search asks for the full window"
        saved = json.loads(h.read_text())["insider:eric sprott"]
        assert saved["full"] == "2026-10-27"

        recs2 = s.fetch_insider("Eric Sprott")
        assert len(recs2) == 1
        assert windows[-1] == (date(2026, 9, 27), None), "follow-up asks only for overlap"

        s.fetch_insider("Eric Sprott", full=True)
        assert windows[-1] == (None, None), "full=True ignores history"

    def test_empty_insider_result_skips_dump_and_extract(self, tmp_path: Path, monkeypatch):
        s = sedi.SediScraper(capture_dir=tmp_path)
        dumps: list[str] = []
        extracted: list[bool] = []
        monkeypatch.setattr(s, "_search", lambda *a, **k: True)
        monkeypatch.setattr(s, "_found_nothing", lambda: True)
        monkeypatch.setattr(s, "_extract_rows", lambda: extracted.append(True) or [])
        monkeypatch.setattr(s, "_dump", dumps.append)
        monkeypatch.setattr(s, "_truncated", lambda recs: False)
        assert s.fetch_insider("Nobody Here") == []
        assert extracted == [] and dumps == []

    def test_hidden_dump_skips_minimized_screenshot_timeout(self, tmp_path: Path):
        screenshots: list[str] = []

        class Page:
            def content(self):
                return "<html></html>"

            def screenshot(self, **kw):
                screenshots.append(kw["path"])

        s = sedi.SediScraper(headless=False, start_minimized=True, capture_dir=tmp_path)
        s._page = Page()
        s._dump("quiet")
        assert (tmp_path / "quiet.html").exists()
        assert screenshots == [], "minimized window must not wait 10s on screenshot"

    def test_picker_rows_reads_all_rows_in_one_evaluate(self):
        eval_calls: list[str] = []

        class Page:
            def evaluate(self, script, selector):
                eval_calls.append(selector)
                return ["View ID1 Doe, Jane", "View ID2 Sprott, Eric"]

        class Views:
            def nth(self, i):
                raise AssertionError("should not loop per-row IPC when evaluate succeeds")

        s = sedi.SediScraper()
        s._page = Page()
        rows = s._picker_rows("a[href*='SVTItdSelectInsider']", Views(), 2)
        assert rows == ["View ID1 Doe, Jane", "View ID2 Sprott, Eric"]
        assert eval_calls == ["a[href*='SVTItdSelectInsider']"]


def test_a_damaged_history_file_is_moved_aside_not_read_as_empty(tmp_path):
    # Read as empty, the next save would write over every company's stored
    # window and hand-set search query.
    hist = tmp_path / "sedi_history.json"
    hist.write_text('{"TSE:ABC": {"until": "2026-1', encoding="utf-8")
    assert sedi.SediScraper(history_path=hist)._history() == {}
    assert not hist.exists()
    assert len(list(tmp_path.glob("sedi_history.json.unreadable-*"))) == 1
