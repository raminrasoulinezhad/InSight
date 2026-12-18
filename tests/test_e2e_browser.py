# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The app in a real browser.

Everything else in `tests/webui/` runs the page inside a `node:vm` with a DOM
stub, which is fast and covers the logic but has no rendering, no focus model
and no keyboard. That leaves a real gap: a keydown handler can look perfect and
still never fire, and a layout can overflow on a narrow screen with every unit
test passing.

So this file covers only what the harness cannot — genuine key presses, genuine
focus movement, computed styles and viewport geometry — against the real server
and the real page. Playwright already ships with the project for the scraper, so
this adds no dependency; it skips when the browser binary hasn't been installed.

Kept deliberately small: these are slow next to the 300-odd tests around them,
so anything provable without a browser belongs in one of those instead.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from insight import auth, jobs, paths, refresh
from test_portfolio import old  # noqa: F401  a fixture

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")


@pytest.fixture(scope="module")
def browser() -> Iterator[object]:
    """One Chromium for the whole module; skip cleanly if it isn't installed."""
    with playwright_api.sync_playwright() as pw:
        try:
            instance = pw.chromium.launch(headless=True)
        except Exception as e:
            pytest.skip(
                f"chromium unavailable ({str(e).splitlines()[0]}); "
                "run: uv run playwright install chromium"
            )
        try:
            yield instance
        finally:
            instance.close()


def _rec(name="Jane Doe", ticker="ABC", d="2026-06-01", shares=100):
    return {
        "exchange": "TSE",
        "ticker": ticker,
        "issuer_name": f"{ticker} Corp",
        "insider_name": name,
        "insider_role": "CEO",
        "entity_type": "individual",
        "transaction_type": "Buy",
        "transaction_date": d,
        "shares": shares,
        "avg_price": 10.0,
        "total_value": 1000.0,
        "currency": "CAD",
        "is_issuer_buyback": False,
    }


@pytest.fixture
def served(server_url: str, tmp_path: Path, monkeypatch) -> Iterator[str]:
    """The real app, on an ephemeral port, with all state under tmp_path."""
    data = tmp_path / "data"
    data.mkdir()
    from datetime import date, timedelta

    recent = (date.today() - timedelta(days=2)).isoformat()
    (data / "insider_2026-06-30.json").write_text(
        json.dumps([_rec(d=recent), _rec(name="Bob Roe", d=recent, shares=200)]), encoding="utf-8"
    )
    config = tmp_path / "companies.json"
    config.write_text(
        json.dumps({"companies": [{"name": "ABC Corp", "exchange": "TSE", "ticker": "ABC"}]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(paths, "data_dir", lambda: data)
    monkeypatch.setattr(paths, "config_file", lambda: config)
    monkeypatch.setattr(paths, "notes_file", lambda: tmp_path / "notes.json")
    monkeypatch.setattr(paths, "nicknames_file", lambda: tmp_path / "nicknames.json")
    monkeypatch.setattr(paths, "settings_file", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(paths, "notify_file", lambda: tmp_path / "notify.json")
    monkeypatch.setattr(paths, "sedi_pages_dir", lambda: tmp_path / "sedi-pages")
    # Never the user's own files: a real insider_finds.json put 43 suggestion
    # rows (and their Add buttons) in front of the dialog these tests drive.
    monkeypatch.setattr(paths, "insider_finds_file", lambda: tmp_path / "insider_finds.json")
    monkeypatch.setattr(paths, "interviews_file", lambda: tmp_path / "interviews.json")

    from insight import aggregate

    with aggregate._CACHE_LOCK:
        aggregate._records_cache.clear()
        aggregate._view_cache.clear()

    yield f"{server_url}?ticket={auth.new_ticket()}"


def _until(page, expression: str) -> None:
    """Playwright's wait_for_function runs its text with eval, which the page's
    policy refuses; evaluate does not."""
    deadline = time.monotonic() + 15
    while not page.evaluate(expression):
        assert time.monotonic() < deadline, f"never true: {expression}"
        page.wait_for_timeout(30)


@pytest.fixture
def page(browser, served: str) -> Iterator[object]:
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    p = ctx.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.expose_function("blockedByPolicy", lambda e: errors.append(e))
    p.add_init_script(
        "addEventListener('securitypolicyviolation',"
        " e => blockedByPolicy(`policy: ${e.violatedDirective} ${e.blockedURI}`))"
    )
    p.goto(served)
    p.wait_for_selector(".company", timeout=15_000)
    try:
        yield p
    finally:
        assert not errors, f"uncaught page errors: {errors}"
        ctx.close()


class TestKeyboardInTheNoteEditor:
    """Real key presses — the vm harness can only dispatch synthetic events."""

    def _open_editor(self, page):
        page.click(".note-btn")
        page.wait_for_selector(".note-ta")

    def test_the_editor_opens_with_a_bullet_and_the_caret_at_the_end(self, page):
        self._open_editor(page)
        assert page.input_value(".note-ta") == "• "
        assert page.evaluate("document.activeElement.className") == "note-ta"

    def test_enter_starts_the_next_bullet(self, page):
        # The behaviour I could not confirm without a real browser: a keydown
        # handler that preventDefaults and inserts text.
        self._open_editor(page)
        page.keyboard.type("first point")
        page.keyboard.press("Enter")
        page.keyboard.type("second point")
        assert page.input_value(".note-ta") == "• first point\n• second point"

    def test_backspace_into_an_empty_bullet_removes_it(self, page):
        self._open_editor(page)
        page.keyboard.type("only point")
        page.keyboard.press("Enter")
        assert page.input_value(".note-ta").endswith("\n• ")
        page.keyboard.press("Backspace")
        assert page.input_value(".note-ta") == "• only point"

    def test_ctrl_enter_saves_and_closes(self, page):
        self._open_editor(page)
        page.keyboard.type("saved by keyboard")
        page.keyboard.press("Control+Enter")
        page.wait_for_selector(".note-view li")
        assert page.text_content(".note-view li").strip() == "saved by keyboard"
        assert page.locator(".note-ta").count() == 0

    def test_escape_discards(self, page):
        self._open_editor(page)
        page.keyboard.type("never mind")
        page.keyboard.press("Escape")
        assert page.locator(".note-ta").count() == 0
        assert page.locator(".note-view").count() == 0

    def test_a_saved_note_survives_a_reload(self, page, served: str):
        self._open_editor(page)
        page.keyboard.type("durable")
        page.keyboard.press("Control+Enter")
        page.wait_for_selector(".note-view li")
        page.goto(served)
        page.wait_for_selector(".note-view li")
        assert page.text_content(".note-view li").strip() == "durable"


class TestDialogFocus:
    """Focus is a browser concept; the stub has none."""

    def _open(self, page):
        page.click("#settings-open")
        page.wait_for_selector("#settings:not(.hidden)")

    def test_a_real_click_opens_the_dialog(self, page):
        self._open(page)
        assert page.is_visible("#settings .modal-card")

    def test_tab_cycles_inside_the_dialog(self, page):
        self._open(page)
        inside = "document.querySelector('#settings .modal-card').contains(document.activeElement)"
        for _ in range(25):  # more presses than the dialog has controls
            page.keyboard.press("Tab")
            assert page.evaluate(inside), "focus escaped the dialog"

    def test_shift_tab_also_stays_inside(self, page):
        self._open(page)
        inside = "document.querySelector('#settings .modal-card').contains(document.activeElement)"
        for _ in range(25):
            page.keyboard.press("Shift+Tab")
            assert page.evaluate(inside), "focus escaped the dialog backwards"

    def test_escape_closes_and_returns_focus(self, page):
        self._open(page)
        page.keyboard.press("Escape")
        # wait_for_selector waits for visibility, which a hidden dialog never is
        _until(page, "() => document.getElementById('settings').classList.contains('hidden')")
        assert page.evaluate("document.activeElement.id") == "settings-open"

    def test_alt_left_does_not_navigate_behind_the_dialog(self, page):
        page.click('#tabs button[data-view="insiders"]')
        _until(page, "() => STATE.view === 'insiders'")
        self._open(page)
        page.keyboard.press("Alt+ArrowLeft")
        assert page.evaluate("STATE.view") == "insiders"
        assert page.is_visible("#settings .modal-card")


class TestKeyboardNavigation:
    def test_alt_left_steps_back(self, page):
        page.click('#tabs button[data-view="insiders"]')
        _until(page, "() => STATE.view === 'insiders'")
        page.keyboard.press("Alt+ArrowLeft")
        _until(page, "() => STATE.view === 'companies'")
        assert page.evaluate("STATE.nav.length") == 0

    def test_the_back_button_is_disabled_with_nowhere_to_go(self, page):
        assert page.is_disabled("#back")


class TestRenderingAndLayout:
    """Computed styles and geometry — neither exists without a renderer."""

    def test_choosing_a_theme_repaints_the_page(self, page):
        before = page.evaluate("getComputedStyle(document.body).backgroundColor")
        page.click("#settings-open")
        page.wait_for_selector(".theme-card")
        page.click('.theme-card[data-theme-id="lemon"]')
        _until(page, "() => document.documentElement.dataset.theme === 'lemon'")
        after = page.evaluate("getComputedStyle(document.body).backgroundColor")
        assert after != before
        assert after == "rgb(255, 252, 230)", "the Lemon paper colour should actually be painted"

    def test_the_terminal_theme_really_changes_the_typeface(self, page):
        page.click("#settings-open")
        page.wait_for_selector(".theme-card")
        page.click('.theme-card[data-theme-id="terminal"]')
        _until(page, "() => document.documentElement.dataset.theme === 'terminal'")
        font = page.evaluate("getComputedStyle(document.body).fontFamily")
        assert "mono" in font.lower(), font

    def test_the_page_does_not_scroll_sideways_on_a_phone(self, page):
        page.set_viewport_size({"width": 375, "height": 812})
        page.wait_for_timeout(200)
        overflow = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert overflow <= 0, f"{overflow}px of horizontal overflow"

    def test_the_dialog_fits_a_phone_screen(self, page):
        page.set_viewport_size({"width": 375, "height": 812})
        page.click("#settings-open")
        page.wait_for_selector("#settings .modal-card")
        box = page.locator("#settings .modal-card").bounding_box()
        assert box["width"] <= 375 and box["height"] <= 812, box

    def test_the_timeline_strip_stays_one_thin_row(self, page):
        # Its whole point is being compact; a regression here is invisible to a
        # geometry test on the SVG source but obvious on screen.
        height = page.evaluate(
            "document.querySelector('.chart svg')?.getBoundingClientRect().height ?? 0"
        )
        assert 0 < height <= 60, height

    def test_the_transaction_table_scrolls_rather_than_bursting_its_card(self, page):
        page.set_viewport_size({"width": 375, "height": 812})
        page.wait_for_timeout(200)
        wrap = page.locator(".txn-table-wrap").first
        assert wrap.evaluate("el => getComputedStyle(el).overflowX") == "auto"


class TestTheScrapeProgressBar:
    """A SEDI fetch is minutes of a browser window doing nothing this page can
    see, so the bar is the only evidence the app has not hung.

    The vm harness proves the percentage maths; only a real browser proves the
    element is actually visible, actually animated, and actually goes away.
    """

    @pytest.fixture
    def gate(self, monkeypatch):
        """Replace the scrape with one the test can hold open at a known point.

        Progress goes through the real `jobs.progress`, so this exercises the
        genuine status route and the genuine polling loop — only the browser and
        the network are faked out.
        """
        release = threading.Event()

        def fake_refresh(source="all"):
            jobs.progress(1, 3, "Beta Inc")  # one of three done -> 33%
            release.wait(timeout=15)
            jobs.progress(3, 3, "")
            with jobs.lock:
                jobs.job.update(
                    running=False, finished=True, ok=True, message="Done — test", done=3, label=""
                )

        with jobs.lock:  # never inherit another test's job state
            jobs.job.update(
                running=False, finished=False, ok=False, message="", done=0, total=0, label=""
            )
        monkeypatch.setattr(refresh, "do_refresh", fake_refresh)
        try:
            yield release
        finally:
            release.set()

    def test_it_is_hidden_until_something_starts(self, page, gate):
        assert page.locator("#progress").is_visible() is False

    def test_it_appears_immediately_and_animates_before_the_count_is_known(self, page, gate):
        # Between the click and the first status poll the app knows only that
        # work started. A determinate bar frozen at 0% for the minute it takes
        # to open a browser is what users read as a crash.
        page.click("#refresh")
        page.wait_for_selector("#progress:not(.hidden)", timeout=5_000)
        assert page.locator("#progress").get_attribute("class").find("indeterminate") != -1
        assert page.locator("#progress").get_attribute("aria-valuenow") is None

    def test_it_fills_to_the_real_percentage_once_counting_starts(self, page, gate):
        page.click("#refresh")
        _until(page, "document.querySelector('#progress')?.getAttribute('aria-valuenow') === '33'")
        width = page.evaluate("getComputedStyle(document.querySelector('#progress-fill')).width")
        track = page.evaluate("getComputedStyle(document.querySelector('#progress')).width")
        assert 0.3 < float(width[:-2]) / float(track[:-2]) < 0.36, (width, track)

    def test_it_says_which_company_is_being_fetched(self, page, gate):
        # "Fetching 2 of 3" alone still leaves the user watching a silent window.
        page.click("#refresh")
        _until(page, "document.getElementById('refreshmsg').textContent.includes('Beta Inc')")
        assert "2 of 3" in page.text_content("#refreshmsg")

    def test_it_goes_away_once_the_fetch_is_done(self, page, gate):
        page.click("#refresh")
        page.wait_for_selector("#progress:not(.hidden)", timeout=5_000)
        gate.set()
        page.wait_for_selector("#progress.hidden", state="attached", timeout=10_000)
        _until(page, "document.querySelector('#progress').classList.contains('hidden')")
        assert page.locator("#refresh").is_disabled() is False, "the buttons must come back"


class TestFindingAnInsidersCompanies:
    """The SEDI person lookup, end to end in a real browser.

    The vm harness proves the rendering rules; only a browser proves the button
    exists on the card, the dialog opens, the poll lands, and Add actually
    reaches the watchlist.
    """

    @pytest.fixture
    def stubbed(self, monkeypatch):
        """Replace the browser-driving job with one that publishes a result."""

        def fake(name):
            refresh.insider_result.update(
                name=name,
                companies=[
                    {
                        "issuer_name": "ABC Corp",
                        "exchange": "TSE",
                        "ticker": "ABC",
                        "txn_count": 4,
                        "latest_date": "2026-06-03",
                        "on_watchlist": True,
                        "resolved": True,
                    },
                    {
                        "issuer_name": "West Red Lake Gold Mines Ltd.",
                        "exchange": "TSXV",
                        "ticker": "WRLG",
                        "txn_count": 2,
                        "latest_date": "2026-06-05",
                        "on_watchlist": False,
                        "resolved": True,
                    },
                ],
                unresolved=["Tiny Venture Explorations Inc."],
            )
            with jobs.lock:
                jobs.job.update(running=False, finished=True, ok=True, message="Done — test")

        with jobs.lock:
            jobs.job.update(running=False, finished=False, ok=False, message="")
        monkeypatch.setattr(refresh, "do_insider_search", fake)

    def _open(self, page):
        page.click("#tabs button[data-view='insiders']")
        page.wait_for_selector("[data-find-insider]")
        page.click("[data-find-insider]")
        page.wait_for_selector("#insider-find:not(.hidden)", timeout=10_000)

    def test_the_button_is_on_the_insider_card(self, page, stubbed):
        page.click("#tabs button[data-view='insiders']")
        page.wait_for_selector(".company")
        assert page.locator("[data-find-insider]").count() >= 1

    def test_it_opens_a_dialog_and_shows_the_result(self, page, stubbed):
        self._open(page)
        page.wait_for_selector("#insider-find .add-btn", timeout=10_000)
        rows = page.locator("#insider-find-body tbody tr")
        assert rows.count() == 2
        assert "West Red Lake" in page.text_content("#insider-find-body")

    def test_only_the_untracked_company_can_be_added(self, page, stubbed):
        self._open(page)
        page.wait_for_selector("#insider-find .add-btn", timeout=10_000)
        assert page.locator("#insider-find .add-btn").count() == 1
        assert page.locator("#insider-find .add-btn").get_attribute("data-add-ticker") == "WRLG"

    def test_adding_puts_it_on_the_watchlist(self, page, stubbed, tmp_path: Path):
        self._open(page)
        page.wait_for_selector("#insider-find .add-btn", timeout=10_000)
        page.click("#insider-find .add-btn")
        _until(
            page, "!document.querySelector('#insider-find .add-btn')"
        )  # the button becomes an "on watchlist" label
        saved = json.loads((tmp_path / "companies.json").read_text())
        assert any(c["ticker"] == "WRLG" for c in saved["companies"]), saved

    def test_escape_closes_it_and_returns_focus(self, page, stubbed):
        self._open(page)
        page.keyboard.press("Escape")
        _until(page, "document.getElementById('insider-find').classList.contains('hidden')")
        assert page.evaluate("document.activeElement.dataset.findInsider") is not None


def test_tidy_dialog_removes_only_the_ticked_repeat(page, tmp_path: Path) -> None:
    """Repeated note bullets: the dialog removes what is ticked, and only on Remove."""
    point = "• Drilling starts in March at Red Lake"
    (tmp_path / "notes.json").write_text(
        json.dumps({"TSE:ABC": f"{point}\n• Other\n{point}"}), encoding="utf-8"
    )
    page.reload()
    page.click(".note-tidy")
    page.wait_for_selector("#tidy:not(.hidden)")
    assert page.is_disabled("#tidy-apply")
    page.check(".tidy-pick")
    page.click("#tidy-apply")
    page.wait_for_selector("#tidy.hidden", state="attached")
    _until(page, "!document.querySelector('.note-tidy')")
    saved = json.loads((tmp_path / "notes.json").read_text(encoding="utf-8"))
    assert saved["TSE:ABC"] == f"{point}\n• Other"


def test_settings_run_summarizes_long_notes_one_company_at_a_time(
    page, tmp_path: Path, monkeypatch
) -> None:
    """Each long note is shown as a diff; one is replaced, the next kept as it was."""
    from types import SimpleNamespace

    from insight import llm

    reply = SimpleNamespace(text='{"bullets": ["Drilling starts in Q2", "Invented target $9"]}')
    fake = SimpleNamespace(routes=[1], complete=lambda prompt, **kw: reply)
    monkeypatch.setattr(llm, "default_router", lambda: fake)
    long_note = "\n".join(f"• point {i} about drilling" for i in range(8))
    (tmp_path / "notes.json").write_text(
        json.dumps({"TSE:ABC": long_note, "TSE:XYZ": long_note}), encoding="utf-8"
    )
    page.reload()
    page.wait_for_selector(".company")
    page.click("#settings-open")
    page.click("#settings-nav button[data-page='ai']")
    page.click("#summarize-all")
    page.wait_for_selector(".tidy-row.add")
    assert "(1 of 2)" in page.inner_text("#tidy-title")
    assert page.is_checked(".tidy-pick[data-i='0']")
    assert not page.is_checked(".tidy-pick[data-i='1']")  # its number is not in the note
    page.click("#tidy-apply")
    _until(page, "document.querySelector('#tidy-title').textContent.includes('2 of 2')")
    page.wait_for_selector(".tidy-row.add")
    page.click("#tidy-skip")
    page.wait_for_selector("#tidy.hidden", state="attached")
    saved = json.loads((tmp_path / "notes.json").read_text(encoding="utf-8"))
    assert saved == {"TSE:ABC": "• Drilling starts in Q2", "TSE:XYZ": long_note}


def test_interview_comments_are_reviewed_before_they_join_the_note(page, tmp_path: Path) -> None:
    """A new bullet repeating the note starts unticked; only the ticked one is added."""
    from insight import interviews

    note = "• Drilling starts in March at Red Lake"
    (tmp_path / "notes.json").write_text(json.dumps({"TSE:ABC": note}), encoding="utf-8")
    interviews.save_extraction(
        {
            "video_id": "vid123",
            "title": "On gold",
            "speaker": "Rick Rule",
            "companies": [
                {
                    "name": "ABC Corp",
                    "matched_name": "ABC Corp",
                    "exchange": "TSE",
                    "ticker": "ABC",
                    "on_watchlist": True,
                    "bullets": [
                        "[Rick Rule] Drilling starts in March at Red Lake",
                        "[Rick Rule] Cheap at these levels",
                    ],
                }
            ],
        },
        tmp_path / "interviews.json",
    )
    page.click("#tabs button[data-view='interviews']")
    page.click(".iv-apply")
    page.wait_for_selector(".tidy-row.add")
    assert not page.is_checked(".tidy-pick[data-i='0']")  # repeats line 1
    assert page.is_checked(".tidy-pick[data-i='1']")
    page.click("#tidy-apply")
    page.wait_for_selector(".iv-applied")
    saved = json.loads((tmp_path / "notes.json").read_text(encoding="utf-8"))
    assert saved["TSE:ABC"] == f"{note}\n• [Rick Rule] Cheap at these levels"
    page.click(".iv-co-name .xnav")  # the company name opens it
    page.wait_for_selector(".company .ticker")
    assert page.locator(".company .ticker").first.inner_text() == "TSE:ABC"


TABS = (
    "portfolio",
    "companies",
    "insiders",
    "graph",
    "stakes",
    "interviews",
    "alarms",
    "notifications",
)


def _holdings(said: str) -> dict[str, object]:
    """One holding and one person, with `said` wherever a broker's words go."""
    row = {"rank": 1, "symbol": said, "listings": [said, f"{said}2"], "name": said,
           "sector": {"name": said, "text": said}, "asset_class": said, "quantity": said,
           "value": {"amount": "1", "text": said}, "allocation": {"fraction": "1", "text": said},
           "high_52w_gap": said, "price": said, "avg_cost": {"text": said, "partial": False},
           "gain": said, "accounts": [{"bucket": said, "fraction": "1"}],
           "tax_fit": {"text": said, "detail": [said]},
           "chart_url": f"javascript:{said}"}  # fmt: skip
    return {
        "private": False,
        "kpis": [{"title": said, "value": said, "subtitle": said}],
        "rows": [row],
        "people": [{"id": said, "name": said, "accounts": [{"id": said, "label": said}]}],
        "freshness": {"as_of": said, "saved": True, "demo": False, "usd_cad": said,
                      "guessed_rate": True},
    }  # fmt: skip


def _open_portfolio(page) -> None:
    page.click("#tabs button[data-view='portfolio']")
    page.wait_for_selector(".pf-table tbody tr")


def test_portfolio_by_keyboard(page) -> None:
    """On the invented portfolio a new installation shows."""
    _open_portfolio(page)
    symbols = ".pf-table tbody .c-symbol"
    assert page.locator(symbols).first.inner_text() == "VFV"  # the largest
    page.focus("[data-sort='symbol']")
    page.keyboard.press("Enter")
    _until(page, f"document.querySelector('{symbols}').textContent === 'AAPL'")
    assert page.evaluate("document.activeElement.dataset.sort") == "symbol"

    page.keyboard.press("Control+f")
    page.keyboard.type("class: etf")
    _until(page, f"document.querySelectorAll('{symbols}').length === 1")
    assert page.evaluate("document.activeElement.id") == "pf-q", "typing lost the box"

    page.focus(".pf-tax")
    page.keyboard.press("Enter")
    assert "Capital gains" in page.inner_text("#pf-tip")
    page.keyboard.press("Escape")
    assert not page.is_visible("#pf-tip")
    assert page.evaluate("document.activeElement.className") == "pf-tax"

    page.uncheck("[data-account='qt-tfsa-casey']")
    _until(page, "document.querySelector('#pf-rows').textContent.includes('No holding')")
    assert page.evaluate("document.querySelector('[data-person]').indeterminate")


def test_portfolio_hides_every_amount_and_shows_them_again(page) -> None:
    _open_portfolio(page)
    assert "$3,100.00" in page.inner_html("#pf")
    page.click("#pf-private")
    _until(page, "document.getElementById('pf-private')?.textContent === 'Show numbers'")
    # A market price is public. What is held, and what was paid for a GIC, is not.
    for amount in ("9,501.52", "3,100.00", "2,000.00", "133.67", "1,500"):
        assert amount not in page.content(), amount
    assert "32.6%" in page.inner_text("#pf")
    assert page.is_disabled("[data-report='pdf']")
    page.click("#pf-private")
    _until(page, "document.getElementById('pf')?.textContent.includes('$3,100.00')")


def test_hiding_numbers_empties_every_window_even_when_the_reload_fails(page) -> None:
    other = page.context.new_page()
    other.goto(page.url)
    other.wait_for_selector(".company")
    for window in (page, other):
        _open_portfolio(window)
        assert "$3,100.00" in window.inner_text("#feed")
        window.route("**/api/portfolio?*", lambda r: r.fulfill(status=500, json={"ok": False}))
    page.click("#pf-private")
    for window in (page, other):
        _until(window, "!document.getElementById('feed').textContent.includes('$')")
    other.close()


def test_charts_on_their_way_survive_a_search(page) -> None:
    """Both were answered, in the order that used to lose the charts."""
    _open_portfolio(page)
    late: list[object] = []
    page.route("**/api/portfolio/slices?*", lambda r: late.append(r))
    page.uncheck("[data-account='ws-margin-casey']")
    _until(page, "PF.asked.charts === 2")
    page.fill("#pf-q", "vfv")
    _until(page, "document.querySelectorAll('.pf-table tbody tr').length === 1")
    for route in late:
        route.continue_()
    _until(page, "!document.querySelector('#pf-donut-1').textContent.includes('Margin')")


def test_portfolio_chart_and_report(page) -> None:
    asked: list[str] = []
    page.route(
        "https://s.tradingview.com/**",
        lambda r: (asked.append(r.request.url), r.fulfill(body="chart")),
    )
    _open_portfolio(page)
    with page.expect_download() as download:
        page.click("[data-report='markdown']")
    assert download.value.suggested_filename.endswith(".md")
    page.click("[data-chart$='/TSX:SHOP/']")
    page.wait_for_selector("#chart-frame")
    assert "symbol=TSX%3ASHOP" in page.get_attribute("#chart-frame", "src")
    assert "stockanalysis.com" in page.inner_html("#chart-else")
    _until(page, "document.getElementById('back').disabled === false")
    page.click("#back")
    page.wait_for_selector(".pf-table")


def test_portfolio_divider_moves_room_between_charts_and_table(page) -> None:
    _open_portfolio(page)
    height = "document.querySelector('.pf-donuts').offsetHeight"
    before = page.evaluate(height)
    line = page.locator("#pf-divider").bounding_box()
    x, y = line["x"] + line["width"] / 2, line["y"] + line["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 80)
    page.mouse.up()
    page.mouse.move(x, y + 200)  # let go: it stays
    dragged = page.evaluate(height)
    assert before + 60 <= dragged <= before + 100
    page.focus("#pf-divider")
    page.keyboard.press("ArrowUp")
    assert page.evaluate(height) < dragged
    for _ in range(30):
        page.keyboard.press("ArrowUp")
    assert page.get_attribute("#pf-divider", "aria-valuenow") == "60"
    page.reload()
    page.wait_for_selector(".company")
    _open_portfolio(page)
    assert page.get_attribute("#pf-divider", "aria-valuenow") == "60"


def test_portfolio_on_a_phone(page) -> None:
    page.set_viewport_size({"width": 375, "height": 812})
    _open_portfolio(page)
    assert (
        page.evaluate(
            "Math.max(...[document.documentElement, feed].map(e => e.scrollWidth - e.clientWidth))"
        )
        <= 0
    )
    card = page.locator(".pf-table tbody tr").first
    for said in ("VFV", "$3,100.00 CAD", "32.6%", "+24.0%"):
        assert said in card.inner_text()
    assert not card.locator(".c-sector").is_visible()
    small = page.evaluate(
        """[...document.querySelectorAll('#pf button, #pf select, #pf summary, #pf input')]
           .filter(e => e.offsetParent && e.type !== 'checkbox' && e.offsetHeight < 44)
           .map(e => e.outerHTML)"""
    )
    assert small == []


def test_a_login_that_wants_a_code_asks_on_any_tab(page) -> None:
    ask = {"id": "q1", "person": "Pat", "login": "Wealthsimple"}
    now = {"running": True, "finished": False, "ok": False, "done": 1, "total": 3,
           "label": "Pat", "error": "", "needs_otp": ask}  # fmt: skip
    sent: list[object] = []
    refused: list[str] = []

    def answer(route) -> None:
        if refused:
            route.fulfill(status=400, json={"ok": False, "msg": refused.pop()})
            return
        sent.append(route.request.post_data_json)
        now.update(running=False, finished=True, ok=True, needs_otp=None)
        route.fulfill(json={"ok": True})

    page.route("**/api/portfolio/refresh/status", lambda r: r.fulfill(json=now))
    page.route("**/api/portfolio/otp", answer)
    page.evaluate("pfPoll()")  # as after a reload in the middle of a refresh
    page.wait_for_selector("#pf-otp-code:visible")
    assert "Pat" in page.inner_text("#pf-otp-who")
    page.keyboard.type("123")
    page.wait_for_timeout(1300)  # a poll passes and leaves what is being typed
    page.keyboard.type("456")
    refused.append("Digits only.")
    page.keyboard.press("Enter")
    _until(page, "document.getElementById('pf-otp-msg').textContent === 'Digits only.'")
    assert page.input_value("#pf-otp-code") == "123456", "a refused code can be corrected"
    page.keyboard.press("Enter")
    page.wait_for_selector("#pf-otp", state="hidden")
    assert sent == [{"id": "q1", "code": "123456"}]


def test_portfolio_logins_in_settings(page) -> None:
    _open_portfolio(page)
    page.click("[data-pf='logins']")
    form = page.locator("#settings form[data-person='']")
    form.locator("[name='name']").fill("Pat Example")
    form.locator("[name='email']").fill("pat@example.com")
    form.locator("[type='submit']").click()
    _until(page, "document.getElementById('pf-said').textContent.includes('password')")
    assert form.locator("[name='name']").input_value() == "Pat Example", "what was typed is lost"
    form.locator("[name='password']").fill("invented-pass")
    form.locator("[type='submit']").click()
    page.wait_for_selector("#settings h3:has-text('Pat Example')")
    assert "invented-pass" not in page.content()
    page.click("[data-page='taxes']")
    page.wait_for_selector("[data-pf-range]")
    page.once("dialog", lambda d: d.accept())
    page.click("[data-page='portfolio']")
    page.click("[data-pf-drop='person']")
    page.wait_for_selector("#settings h3:has-text('Pat Example')", state="detached")


def test_bringing_in_moneytor_says_what_happened_where_it_is_seen(page, old: Path) -> None:  # noqa: F811
    """The button is at the end of a long page, and the answer used to be at its start."""
    answers = [False, True]
    page.on("dialog", lambda d: d.accept() if answers.pop(0) else d.dismiss())
    page.set_viewport_size({"width": 1280, "height": 600})
    _open_portfolio(page)
    page.click("[data-pf='logins']")
    for folder, said in (
        ("/nowhere", "not MoneyTor's folder"),
        (str(old), "Nothing was changed"),  # asked, and said no
        (str(old), "People added: 2"),
    ):
        page.fill("#pf-folder", folder)
        page.click("[data-pf-import] button")
        _until(page, f'document.getElementById("pf-said").textContent.includes("{said}")')
        assert (
            page.evaluate(
                """(() => { const at = document.getElementById('pf-said').getBoundingClientRect();
            return document.elementFromPoint(at.x + 20, at.y + at.height / 2)?.id })()"""
            )
            == "pf-said"
        ), f"{said}: not in sight"
        page.locator("#pf-folder").scroll_into_view_if_needed()


def test_every_tab_opens_within_the_policy(page) -> None:
    """The fixture fails on an uncaught error or anything the policy blocks."""
    page.route("https://s.tradingview.com/**", lambda r: r.fulfill(body="chart"))
    for tab in (*TABS, "chart"):
        page.click(f"#tabs button[data-view='{tab}']")
        _until(page, "!document.getElementById('feed').textContent.includes('Loading')")
        assert "Failed to load" not in page.inner_text("#feed"), tab
    page.click("#settings-open")
    for button in page.locator("#settings [data-page]").all():
        button.click()


def test_the_policy_stops_a_script_that_got_into_the_page(browser, served: str) -> None:
    ctx = browser.new_context()
    p = ctx.new_page()
    p.goto(served)
    p.wait_for_selector(".company")
    p.evaluate("feed.innerHTML = '<img src=x onerror=\"window.pwned=1\">'")
    p.wait_for_timeout(300)
    assert p.evaluate("window.pwned") is None
    ctx.close()


def test_hostile_names_and_notes_run_nothing_on_any_tab(
    browser, served: str, tmp_path: Path
) -> None:
    """Every value below comes from a filing, a web search, an AI or the keyboard.

    Escaping is checked by itself: the policy would stop the script anyway, so
    the test looks for the element, not for what it did.
    """
    from datetime import date, timedelta

    from insight import interviews, notify

    bad = "\"'><img src=x onerror=window.pwned=1>"
    day = (date.today() - timedelta(days=2)).isoformat()
    row = _rec(name=f"Jane {bad}", d=day)
    other = {**row, "ticker": "XYZ", "issuer_name": f"Xyz {bad}"}
    row |= {"issuer_name": f"ABC {bad}", "insider_role": bad, "currency": bad}
    data = tmp_path / "data" / "insider_2026-07-01.json"
    data.write_text(json.dumps([row, other, {**other, "insider_name": f"Bob {bad}"}]), "utf-8")
    (tmp_path / "companies.json").write_text(
        json.dumps({"companies": [{"name": f"ABC {bad}", "exchange": "TSE", "ticker": "ABC"}]}),
        encoding="utf-8",
    )
    (tmp_path / "notes.json").write_text(
        json.dumps({"TSE:ABC": "\n".join(f"• point {i} {bad}" for i in range(9))}), "utf-8"
    )
    (tmp_path / "nicknames.json").write_text(
        json.dumps({f"JANE {bad}".upper(): f"Nick {bad}"}), encoding="utf-8"
    )
    company = {"name": f"ABC {bad}", "exchange": "TSE", "ticker": "ABC", "heard_as": bad}
    company |= {"bullets": [bad], "clue": bad, "name_confidence": "low", "at": f"javascript:{bad}"}
    interviews.save_extraction(
        {"video_id": bad, "title": bad, "speaker": bad, "published": bad,
         "companies": [company, {**company, "on_watchlist": True}]},
        tmp_path / "interviews.json",
    )  # fmt: skip
    for who in ("Jane", "Bob"):
        alarm = {"type": "person", "name": f"{who} {bad}", "label": f"{who} {bad}"}
        assert notify.add_alarm(tmp_path / "notify.json", alarm, tmp_path / "data")[0]
    entry = {"index": 1, "time": f"{day}T10:00:00+00:00", "kind": "alarm", "label": bad,
             "title": bad, "lines": [bad], "trades": [row], "delivered": False,
             "channels": [{"channel": bad, "ok": False, "error": bad}]}  # fmt: skip
    (tmp_path / "notifications.log").write_text(json.dumps(entry) + "\n", encoding="utf-8")
    holding = {"issuer_name": bad, "exchange": bad, "ticker": bad, "shares": 1, "value": 1}
    holder = {"name": bad, "kind": "institution", "period": bad, "filed": bad,
              "positions": [holding]}  # fmt: skip

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    p = ctx.new_page()
    p.route("**/api/portfolio?*", lambda r: r.fulfill(json=_holdings(bad)))
    p.route(
        "**/api/portfolio/slices?*",
        lambda r: r.fulfill(
            json={"modes": [bad], "slices": [{"label": bad, "fraction": "1", "detail": bad}]}
        ),
    )
    p.route("**/api/stakes", lambda r: r.fulfill(
        json={"holders": [holder], "filers": [{"name": bad}], "filer_period": bad}))  # fmt: skip
    p.route("**/api/search*", lambda r: r.fulfill(
        json={"candidates": [{"legal_name": bad, "exchange": bad, "ticker": bad,
                              "country": bad, "type": bad}]}))  # fmt: skip
    p.goto(served)
    p.wait_for_selector(".company")

    def clean(where: str) -> None:
        assert p.locator("img[src='x']").count() == 0, where
        assert p.locator("a[href^='javascript']").count() == 0, where

    p.locator(".note-btn").first.click()
    clean("note editor")
    for tab in TABS:
        p.click(f"#tabs button[data-view='{tab}']")
        _until(p, f"STATE.view === '{tab}'")
        _until(p, "document.getElementById('feed').textContent.includes('onerror')")
        clean(tab)
    p.click("#tabs button[data-view='companies']")
    p.click("#addtoggle")
    p.fill("#addq", "anything")
    p.wait_for_selector(".cand")
    clean("company search")
    assert p.evaluate("window.pwned") is None
    ctx.close()


def test_passphrase_lock_and_sign_in(page) -> None:
    page.click("#settings-open")
    page.click("#settings-nav [data-page='security']")
    page.fill("#pass-new", "correct horse battery")
    page.fill("#pass-again", "correct horse typo")
    page.click("[data-security='change']")
    assert "differ" in page.inner_text("#security-msg")
    page.fill("#pass-again", "correct horse battery")
    page.click("[data-security='change']")
    page.wait_for_selector("text=Write down your recovery key")
    page.click("#settings-close")
    page.click("#settings-open")
    assert page.locator("text=Write down your recovery key").count() == 0
    page.click("#settings-close")

    page.click("#lock")
    page.wait_for_selector("#passphrase")
    assert "ABC Corp" not in page.content()
    page.fill("#passphrase", "wrong one")
    page.press("#passphrase", "Enter")
    page.wait_for_selector("text=not the passphrase")
    for wait in auth._waits.values():
        wait.until = 0.0
    page.fill("#passphrase", "correct horse battery")
    page.press("#passphrase", "Enter")
    page.wait_for_selector(".company")


def test_it_opens_signed_in_from_a_file_too(browser, served: str, tmp_path: Path) -> None:
    # How it opens on a Mac: the browser counts this as another site's link.
    start = tmp_path / "open.html"
    start.write_text(f"<script>location.replace({json.dumps(served)})</script>", encoding="utf-8")
    ctx = browser.new_context()
    try:
        p = ctx.new_page()
        p.goto(start.as_uri())
        p.wait_for_selector(".company")
        assert "ticket" not in p.url
    finally:
        ctx.close()


def test_a_page_whose_server_is_gone_asks_nothing_more(page) -> None:
    page.route("**/api/**", lambda route: route.abort())
    page.evaluate("checkOpen()")
    page.wait_for_selector("text=InSight has closed")
    assert "ABC Corp" not in page.content()
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url))
    page.evaluate("checkOpen()")
    page.evaluate("getJson('/api/security').catch(() => {})")
    assert asked == []


def test_lock_now_empties_the_other_windows(page) -> None:
    other = page.context.new_page()
    other.goto(page.url)
    other.wait_for_selector(".company")
    page.click("#lock")
    other.wait_for_selector("#signin-msg:not(:empty)")
    assert "ABC Corp" not in other.content()


def test_a_window_whose_session_ended_signs_in_again_but_keeps_typed_text(page) -> None:
    page.locator(".note-btn").first.click()
    page.wait_for_selector("textarea")
    auth.end_sessions()
    page.keyboard.type("half a thought")
    page.evaluate("getJson('/api/security').catch(() => {})")
    page.wait_for_selector("text=Copy what you typed")
    assert "half a thought" in page.input_value("textarea")
    page.keyboard.press("Escape")
    page.evaluate("getJson('/api/security').catch(() => {})")
    page.wait_for_selector("text=Open InSight from its icon")
