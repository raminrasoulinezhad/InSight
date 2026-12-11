# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Interview extraction: parsing the reply, and matching companies by name.

The matching cases here are not hypothetical. Every one marked "regression" was
a wrong match in the first real run against two live interviews.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

import pytest

from insight import interviews, llm


class TestVideoId:
    @pytest.mark.parametrize(
        "url",
        [
            "https://www.youtube.com/watch?v=i25DJxYcDGw",
            "https://youtu.be/i25DJxYcDGw",
            "https://www.youtube.com/embed/i25DJxYcDGw",
            "https://www.youtube.com/watch?v=i25DJxYcDGw&t=42s",
            "i25DJxYcDGw",
        ],
    )
    def test_it_finds_the_id_in_every_url_shape(self, url):
        assert interviews.video_id(url) == "i25DJxYcDGw"

    def test_it_refuses_something_that_is_not_a_video(self):
        with pytest.raises(ValueError):
            interviews.video_id("https://example.com/not-a-video")


class TestMatchingCompanyNames:
    """Whether an interview's company is one the watchlist already follows."""

    WATCHLIST: ClassVar[list[dict[str, str]]] = [
        {"name": "Capstone Copper Corp", "exchange": "TSE", "ticker": "CS"},
        {"name": "Elemental Royalty Corp.", "exchange": "TSE", "ticker": "ELE"},
        {"name": "West Red Lake Gold Mines Limited", "exchange": "TSXV", "ticker": "WRLG"},
        {"name": "Franco-Nevada Corporation", "exchange": "TSE", "ticker": "FNV"},
        {"name": "Pan American Silver Corp.", "exchange": "TSE", "ticker": "PAAS"},
    ]

    def match(self, name: str, ticker: str = ""):
        m = interviews.Mention(name=name, ticker=ticker)
        return interviews.match_watchlist(m, self.WATCHLIST)

    def test_a_shortened_name_finds_its_company(self):
        out = self.match("Capstone")
        assert out.on_watchlist and out.matched_name == "Capstone Copper Corp"

    def test_a_legal_suffix_does_not_prevent_a_match(self):
        assert self.match("Pan American Silver").matched_name == "Pan American Silver Corp."

    def test_punctuation_does_not_prevent_a_match(self):
        assert self.match("Franco Nevada").matched_name == "Franco-Nevada Corporation"

    def test_a_stated_ticker_wins_over_the_name(self):
        # The transcript's name may be garbled by auto-captions; a ticker is not.
        out = self.match("Capstan Copper", ticker="CS")
        assert out.matched_name == "Capstone Copper Corp"

    # -- regressions from the first live run --------------------------------
    def test_royal_gold_is_not_elemental_royalty(self):
        # Substring matching paired these, because stripping "gold" left "royal",
        # which appears inside "elemental royalty".
        assert not self.match("Royal Gold").on_watchlist

    def test_gold_royalty_corp_is_not_elemental_royalty(self):
        assert not self.match("Gold Royalty Corp").on_watchlist

    def test_silver_mines_is_not_west_red_lake_gold_mines(self):
        # Stripping the commodity word left the bare word "mines".
        assert not self.match("Silver Mines").on_watchlist

    def test_an_unrelated_company_stays_unmatched(self):
        out = self.match("Southern Copper")
        assert not out.on_watchlist and out.matched_name == ""

    def test_a_commodity_word_is_kept_because_it_carries_identity(self):
        assert interviews.normalise("Silver Mines Limited") == "silver mines"

    def test_only_the_legal_suffix_comes_off(self):
        assert interviews.normalise("Barrick Mining Corporation") == "barrick mining"


class TestParsingTheReply:
    def test_plain_json_is_read(self):
        assert interviews._json_from('{"companies": []}') == {"companies": []}

    def test_a_code_fence_is_tolerated(self):
        # Models wrap JSON in a fence often enough that failing on it would mean
        # throwing away a good answer over punctuation.
        assert interviews._json_from('```json\n{"companies": []}\n```') == {"companies": []}

    def test_prose_around_the_object_is_tolerated(self):
        assert interviews._json_from('Sure!\n{"speaker": "x"}\nHope that helps') == {"speaker": "x"}

    def test_a_reply_that_is_not_an_object_is_an_error(self):
        with pytest.raises(ValueError):
            interviews._json_from("[1, 2, 3]")


def _router(payload: dict, route: str = "fake") -> llm.LLMRouter:
    """A router whose single route always returns `payload`."""

    def transport(url, headers, body, timeout):
        return (
            200,
            {},
            json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {"prompt_tokens": 10, "total_tokens": 20},
                }
            ).encode(),
        )

    r = llm.Route(name=route, base_url="https://x/v1", api_key="k", model="m")
    return llm.LLMRouter([r], ledger=llm.Ledger(None), transport=transport)


class TestExtracting:
    PAYLOAD: ClassVar[dict[str, Any]] = {
        "speaker": "Rick Rule",
        "companies": [
            {
                "name": "Pan American Silver",
                "ticker": "",
                "exchange": "",
                "bullets": [
                    {
                        "text": "Free is a really good price for a billion ounces",
                        "quote": "free is a really good price for a billion ounces",
                    }
                ],
            },
            {
                "name": "Southern Copper",
                "bullets": [{"text": "Political risk", "quote": "the political risk"}],
            },
            {"name": "", "bullets": [{"text": "nameless", "quote": "political risk"}]},
        ],
    }
    TRANSCRIPT = (
        "[0:00] pan american well free is a really good price for a billion ounces "
        "[0:31] southern copper I worry about the political risk there"
    )

    def extraction(self):
        return interviews.extract(
            _router(self.PAYLOAD),
            self.TRANSCRIPT,
            watchlist=TestMatchingCompanyNames.WATCHLIST,
            url="https://youtu.be/i25DJxYcDGw",
            vid="i25DJxYcDGw",
            resolve=False,
        )

    def test_it_keeps_the_speaker_and_drops_nameless_rows(self):
        e = self.extraction()
        assert e.speaker == "Rick Rule"
        assert [m.name for m in e.mentions] == ["Pan American Silver", "Southern Copper"]

    def test_watchlist_membership_is_resolved_per_company(self):
        e = self.extraction()
        assert [m.on_watchlist for m in e.mentions] == [True, False]

    def test_the_speakers_words_survive_into_the_bullet(self):
        # The whole point of an interview over a filing is the opinion in it.
        e = self.extraction()
        assert "Free is a really good price" in e.mentions[0].bullets[0]

    def test_the_route_that_answered_is_recorded(self):
        e = self.extraction()
        assert e.route == "fake" and e.attempts == ["fake: ok"]


class TestTheReport:
    def report(self):
        e = interviews.extract(
            _router(TestExtracting.PAYLOAD),
            TestExtracting.TRANSCRIPT,
            watchlist=TestMatchingCompanyNames.WATCHLIST,
            url="https://youtu.be/i25DJxYcDGw",
            vid="i25DJxYcDGw",
            resolve=False,
        )
        return interviews.render_report([e])

    def test_followed_and_unfollowed_companies_are_kept_apart(self):
        # A suggestion must never read as a decision.
        text = self.report()
        known = text.index("ON YOUR WATCHLIST")
        new = text.index("NOT ON YOUR WATCHLIST")
        assert known < text.index("Pan American Silver") < new < text.index("Southern Copper")

    def test_it_says_plainly_that_nothing_was_written(self):
        assert "Nothing here has been written into the app" in self.report()

    def test_the_totals_add_up(self):
        assert "TOTAL 2 companies discussed across 1 video(s): 1 already followed, 1 new." in (
            self.report()
        )


class TestBulletsCarryTheSpeakerAndTheDate:
    """A note that does not say who said it reads as InSight's own view later,
    and one that does not say when cannot be weighed at all."""

    def test_each_bullet_is_prefixed_with_the_speaker_and_date(self):
        m = interviews.Mention(name="X", bullets=["Cheap.", "Execution superb."])
        assert interviews.note_bullets(m, "Rick Rule", "2026-05-02") == [
            "[Rick Rule - May 2 2026] Cheap.",
            "[Rick Rule - May 2 2026] Execution superb.",
        ]

    def test_an_unknown_date_is_left_off_rather_than_faked(self):
        # Filling it with the run date would quietly date the opinion to
        # whenever the video happened to be read.
        m = interviews.Mention(name="X", bullets=["Cheap."])
        assert interviews.note_bullets(m, "Rick Rule", "") == ["[Rick Rule] Cheap."]

    def test_a_day_is_not_zero_padded(self):
        assert interviews.pretty_date("2026-05-02") == "May 2 2026"

    def test_a_date_that_is_not_a_date_yields_nothing(self):
        assert interviews.pretty_date("not-a-date") == ""
        assert interviews.pretty_date("") == ""

    def test_an_unknown_speaker_is_labelled_not_omitted(self):
        m = interviews.Mention(name="X", bullets=["Cheap."])
        assert interviews.note_bullets(m, "") == ["[Unattributed] Cheap."]

    def test_the_report_uses_the_same_bullets_the_app_would_write(self):
        e = interviews.extract(
            _router(TestExtracting.PAYLOAD),
            TestExtracting.TRANSCRIPT,
            watchlist=TestMatchingCompanyNames.WATCHLIST,
            published="2026-05-02",
            resolve=False,
        )
        assert "[Rick Rule - May 2 2026] Political risk" in interviews.render_report([e])

    def test_the_stored_bullets_carry_the_date_too(self):
        e = interviews.extract(
            _router(TestExtracting.PAYLOAD),
            TestExtracting.TRANSCRIPT,
            published="2026-05-02",
            resolve=False,
        )
        assert interviews.as_dict(e)["companies"][0]["bullets"][0].startswith(
            "[Rick Rule - May 2 2026] "
        )


class TestSpeakerFromTitle:
    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("Rick Rule: gold is cheap", "Rick Rule"),
            ("Rick Rule - why he is buying", "Rick Rule"),
            ("Uranium outlook with Julian Treger", "Julian Treger"),
            ("Why gold is going up", ""),  # no name to be confident about
            ("", ""),
        ],
    )
    def test_only_the_confident_shapes_yield_a_name(self, title, expected):
        # A wrong guess puts the wrong person's name on every bullet, which is
        # worse than leaving it blank.
        assert interviews.speaker_from_title(title) == expected


class TestResolvingAListing:
    """The issuer search is the authority on tickers; the model only guesses."""

    def stub(self, monkeypatch, hits):
        from insight import issuers

        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: hits)

    def test_the_searches_ticker_replaces_the_models_guess(self, monkeypatch):
        # The model offered CTEK for CoTec; the real listing is CTH.
        self.stub(
            monkeypatch,
            [{"legal_name": "CoTec Holdings Corp", "ticker": "CTH", "exchange": "TSXV"}],
        )
        out = interviews.resolve_listing(interviews.Mention(name="CoTec Holdings", ticker="CTEK"))
        assert out.resolved and (out.ticker, out.exchange) == ("CTH", "TSXV")

    def test_an_unrelated_hit_is_not_accepted(self, monkeypatch):
        self.stub(
            monkeypatch,
            [{"legal_name": "Kioxia Holdings Corporation", "ticker": "285A", "exchange": "TSE"}],
        )
        out = interviews.resolve_listing(interviews.Mention(name="CoTec Holdings"))
        assert not out.resolved and out.ticker == ""

    def test_a_company_already_followed_is_left_alone(self, monkeypatch):
        self.stub(monkeypatch, [{"legal_name": "Anything", "ticker": "X", "exchange": "Y"}])
        m = interviews.Mention(name="Capstone", on_watchlist=True)
        assert not interviews.resolve_listing(m).resolved

    def test_a_search_that_fails_is_not_fatal(self, monkeypatch):
        from insight import issuers

        def boom(name, limit=5):
            raise OSError("offline")

        monkeypatch.setattr(issuers, "search_issuers", boom)
        assert not interviews.resolve_listing(interviews.Mention(name="X")).resolved


class TestSavedInterviews:
    """Storage keyed by video, with the note text frozen at extraction time."""

    def entry(self, vid="v1", company="Pan American Silver", applied=False):
        return {
            "video_id": vid,
            "url": f"https://youtu.be/{vid}",
            "speaker": "Rick Rule",
            "companies": [{"name": company, "bullets": ["[Rick Rule] Cheap."], "applied": applied}],
        }

    def test_a_run_can_be_saved_and_read_back(self, tmp_path):
        p = tmp_path / "interviews.json"
        interviews.save_extraction(self.entry(), p)
        assert [r["video_id"] for r in interviews.load_saved(p)] == ["v1"]

    def test_the_newest_run_comes_first(self, tmp_path):
        p = tmp_path / "interviews.json"
        interviews.save_extraction(self.entry("old"), p)
        interviews.save_extraction(self.entry("new"), p)
        assert [r["video_id"] for r in interviews.load_saved(p)] == ["new", "old"]

    def test_rerunning_a_video_replaces_it_rather_than_duplicating(self, tmp_path):
        p = tmp_path / "interviews.json"
        interviews.save_extraction(self.entry("v1", "First"), p)
        interviews.save_extraction(self.entry("v1", "Second"), p)
        rows = interviews.load_saved(p)
        assert len(rows) == 1 and rows[0]["companies"][0]["name"] == "Second"

    def test_forgetting_reports_whether_it_removed_anything(self, tmp_path):
        p = tmp_path / "interviews.json"
        interviews.save_extraction(self.entry("v1"), p)
        assert interviews.forget("v1", p) is True
        assert interviews.forget("v1", p) is False

    def test_applying_is_remembered_so_it_is_not_offered_twice(self, tmp_path):
        p = tmp_path / "interviews.json"
        interviews.save_extraction(self.entry(), p)
        interviews.mark_applied("v1", "Pan American Silver", p)
        assert interviews.load_saved(p)[0]["companies"][0]["applied"] is True

    def test_an_unreadable_file_yields_nothing_rather_than_raising(self, tmp_path):
        p = tmp_path / "interviews.json"
        p.write_text("{not json")
        assert interviews.load_saved(p) == []

    def test_the_stored_bullets_already_carry_the_speaker(self):
        # Frozen at extraction time: what the user approves in the UI is exactly
        # what later lands in the notes, even if the prompt changes underneath.
        e = interviews.extract(
            _router(TestExtracting.PAYLOAD),
            TestExtracting.TRANSCRIPT,
            watchlist=TestMatchingCompanyNames.WATCHLIST,
            resolve=False,
        )
        stored = interviews.as_dict(e)
        assert stored["companies"][0]["bullets"][0].startswith("[Rick Rule] ")


class TestAMissingDependencyExplainsItself:
    def test_the_error_names_the_command_that_fixes_it(self, monkeypatch):
        # An install predating this dependency raised a bare
        # ModuleNotFoundError, which tells the user nothing they can act on.
        import builtins

        real = builtins.__import__

        def no_transcripts(name, *a, **kw):
            if name == "youtube_transcript_api":
                raise ImportError("No module named 'youtube_transcript_api'")
            return real(name, *a, **kw)

        monkeypatch.setattr(builtins, "__import__", no_transcripts)
        with pytest.raises(RuntimeError, match="uv tool"):
            interviews.fetch_transcript("i25DJxYcDGw")


def _scripted(*messages: dict) -> tuple[llm.LLMRouter, list[dict]]:
    """A router whose one route answers with each message in turn; also returns
    what was sent, so a test can read the requests."""
    sent: list[dict] = []
    queue = list(messages)

    def transport(url, headers, body, timeout):
        sent.append(json.loads(body))
        reply = {"choices": [{"message": queue.pop(0)}], "usage": {}}
        return 200, {}, json.dumps(reply).encode()

    r = llm.Route(name="fake", base_url="https://x/v1", api_key="k", model="m")
    return llm.LLMRouter([r], ledger=llm.Ledger(None), transport=transport), sent


def _content(payload: dict) -> dict:
    return {"content": json.dumps(payload)}


def _search_call(*names: str) -> dict:
    return {
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "search_listings",
                    "arguments": json.dumps({"names": list(names)}),
                },
            }
        ],
    }


class TestTimestamps:
    def test_a_marker_opens_each_half_minute(self):
        text = interviews.with_timestamps([(0.0, "a"), (12.0, "b"), (31.5, "c"), (3725.0, "d")])
        assert text == "[0:00] a b [0:31] c [1:02:05] d"

    def test_a_marker_reads_back_as_seconds(self):
        assert interviews.seconds_of("12:30") == 750
        assert interviews.seconds_of("1:02:05") == 3725
        assert interviews.seconds_of("soon") is None

    def test_a_company_links_to_its_moment(self):
        assert interviews.at_time("abcdefghijk", 750) == (
            "https://www.youtube.com/watch?v=abcdefghijk&t=750s"
        )
        assert interviews.at_time("abcdefghijk", None) == ""


class TestEveryBulletIsQuoted:
    """A bullet must carry a quote that is really in the transcript. That keeps
    out what a model invents, and a name from a guest's board bio, about which
    nothing was said and so nothing can be quoted."""

    TRANSCRIPT = (
        "[0:00] with us is Jane Doe who sits on the board of Barrick "
        "[4:30] so what about ya gold well the zgounder expansion is done I own it"
    )

    def extract(self, companies):
        router, sent = _scripted(_content({"speaker": "Jane Doe", "companies": companies}))
        e = interviews.extract(
            router, self.TRANSCRIPT, vid="abcdefghijk", title="Jane Doe on silver", resolve=False
        )
        return e, sent

    def test_a_quoted_bullet_is_kept_with_its_time_and_position(self):
        e, _ = self.extract(
            [
                {
                    "name": "Aya Gold & Silver",
                    "heard_as": "ya gold",
                    "t": "4:30",
                    "position": "owns",
                    "bullets": [
                        {"text": "Expansion done.", "quote": "the zgounder expansion is done"}
                    ],
                }
            ]
        )
        [m] = e.mentions
        assert (m.bullets, m.t, m.position) == (["Expansion done."], 270, "owns")

    def test_a_company_with_no_real_quote_is_dropped(self):
        e, _ = self.extract(
            [
                {
                    "name": "Barrick Mining",
                    "bullets": [{"text": "A great miner.", "quote": "barrick is a great miner"}],
                }
            ]
        )
        assert e.mentions == [] and e.ungrounded == ["Barrick Mining"]

    def test_a_bullet_without_any_quote_is_dropped(self):
        e, _ = self.extract([{"name": "Aya", "bullets": ["Expansion done."]}])
        assert e.mentions == []

    def test_a_tidied_name_inside_the_quote_still_counts(self):
        quote = "so what about Aya Gold well the zgounder expansion is done"
        words = interviews._words(self.TRANSCRIPT)
        assert interviews.grounded(quote, words, interviews._shingles(words))

    def test_the_title_and_json_mode_go_to_the_model(self):
        _, sent = self.extract([])
        assert sent[0]["response_format"] == {"type": "json_object"}
        assert sent[0]["temperature"] == 0.0
        prompt = sent[0]["messages"][-1]["content"]
        assert "Title: Jane Doe on silver" in prompt
        # Instructions after the transcript: they are followed better there.
        assert prompt.index("</transcript>") < prompt.index("TASK")


class TestTheLookupPass:
    """Names the first pass corrected or was unsure of are settled by a model
    that searches listings itself. The search, not the model, says what exists."""

    HITS: ClassVar[dict[str, list[dict[str, str]]]] = {
        "ya gold": [
            {"legal_name": "Aya Gold & Silver Inc", "ticker": "AYA", "exchange": "TSE"},
            {"legal_name": "Seabridge Gold Inc", "ticker": "SEA", "exchange": "TSE"},
        ],
    }

    def run(self, monkeypatch, verdict, mention=None):
        from insight import issuers

        monkeypatch.setattr(
            issuers, "search_issuers", lambda name, limit=5: self.HITS.get(name.lower(), [])
        )
        m = mention or interviews.Mention(
            name="Seabridge Gold", heard_as="ya gold", clue="Zgounder silver mine"
        )
        router, sent = _scripted(_search_call("ya gold"), _content({"companies": [verdict]}))
        done = interviews.verify_names(router, [m], "about ya gold the zgounder mine", [])
        return m, done, sent

    def test_a_confident_correction_is_still_looked_up_and_fixed(self, monkeypatch):
        m, done, sent = self.run(
            monkeypatch, {"id": 0, "decision": "match", "ticker": "AYA", "exchange": "TSE"}
        )
        assert (m.name, m.ticker, m.exchange, m.resolved) == (
            "Aya Gold & Silver Inc",
            "AYA",
            "TSE",
            True,
        )
        assert done is not None and done.calls == ['search_listings({"names": ["ya gold"]})']
        # The tool answered on the same route, and the watchlist never went out.
        assert sent[1]["messages"][-1]["role"] == "tool"
        assert "Aya Gold" in sent[1]["messages"][-1]["content"]

    def test_a_listing_the_search_never_returned_is_refused(self, monkeypatch):
        m, _, _ = self.run(
            monkeypatch, {"id": 0, "decision": "match", "ticker": "FAKE", "exchange": "TSE"}
        )
        assert m.name == "Seabridge Gold" and not m.resolved
        assert m.checked.startswith("no listing fits")

    def test_a_bad_id_touches_nothing(self, monkeypatch):
        m, _, _ = self.run(
            monkeypatch, {"id": -1, "decision": "match", "ticker": "AYA", "exchange": "TSE"}
        )
        assert m.name == "Seabridge Gold"

    def test_a_sure_followed_company_is_not_looked_up(self):
        m = interviews.Mention(name="Capstone", on_watchlist=True)
        router, sent = _scripted()
        assert interviews.verify_names(router, [m], "", []) is None and sent == []

    def test_a_failed_lookup_leaves_the_first_pass_standing(self):
        m = interviews.Mention(name="Seabridge Gold", heard_as="ya gold")

        def down(url, headers, body, timeout):
            return 503, {}, b"down"

        r = llm.Route(name="fake", base_url="https://x/v1", api_key="k", model="m")
        router = llm.LLMRouter([r], ledger=llm.Ledger(None), transport=down)
        done = interviews.verify_names(router, [m], "", [], sleep=lambda s: None)
        assert m.name == "Seabridge Gold"
        # Said, not hidden: the report must show the check did not happen.
        assert done is not None and done.calls[0].startswith("lookup failed for Seabridge Gold")

    def test_many_names_are_looked_up_in_small_batches(self, monkeypatch):
        from insight import issuers

        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: [])
        names = [interviews.Mention(name=f"Co {i}", heard_as=f"co{i}") for i in range(7)]
        router, sent = _scripted(_content({"companies": []}), _content({"companies": []}))
        interviews.verify_names(router, names, "", [])
        assert len(sent) == 2  # 5 + 2

    def test_a_verdict_without_a_search_checks_nothing(self):
        m = interviews.Mention(name="Oceana Gold", heard_as="Oceana")
        verdict = {"id": 0, "decision": "none", "why": "guessing"}
        router, _ = _scripted(_content({"companies": [verdict]}))
        done = interviews.verify_names(router, [m], "", [])
        assert m.checked == ""
        assert done is not None and done.calls == [
            "lookup answered without searching for Oceana Gold"
        ]

    def test_a_failed_batch_waits_out_the_cooldown_and_tries_again(self, monkeypatch):
        from insight import issuers

        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: [])
        now = [1_000_000.0]
        queue = [{"content": ""}, _search_call("ex"), _content({"companies": []})]

        def transport(url, headers, body, timeout):
            reply = {"choices": [{"message": queue.pop(0)}], "usage": {}}
            return 200, {}, json.dumps(reply).encode()

        def clock():
            return now[0]

        def sleep(seconds):
            now[0] += seconds

        r = llm.Route(name="fake", base_url="https://x/v1", api_key="k", model="m")
        router = llm.LLMRouter([r], ledger=llm.Ledger(None, clock), transport=transport, now=clock)
        m = interviews.Mention(name="X", heard_as="ex")
        done = interviews.verify_names(router, [m], "", [], sleep=sleep)
        assert now[0] > 1_000_000.0  # it waited
        assert done is not None and done.calls == ['search_listings({"names": ["ex"]})']

    def test_only_canadian_and_us_stocks_are_offered(self):
        hits = [
            {
                "legal_name": "SCHLUMBERGER LIMITED / US DOLLAR",
                "ticker": "SLB",
                "exchange": "PYTH",
                "type": "stock",
            },
            {
                "legal_name": "Reverse Convertible on Schlumberger",
                "ticker": "X",
                "exchange": "NYSE",
                "type": "structured",
            },
            {"legal_name": "SLB N.V.", "ticker": "SLB", "exchange": "NYSE", "type": "stock"},
        ]
        assert [h["legal_name"] for h in interviews.listable(hits)] == ["SLB N.V."]


class TestTheReportLinksTheVideo:
    def test_the_watch_link_and_each_moment_are_in_the_report(self):
        router, _ = _scripted(
            _content(
                {
                    "speaker": "Jane Doe",
                    "companies": [
                        {
                            "name": "Aya",
                            "t": "0:31",
                            "bullets": [{"text": "Done.", "quote": "the expansion is done"}],
                        }
                    ],
                }
            )
        )
        e = interviews.extract(
            router,
            "[0:31] the expansion is done",
            url="https://youtu.be/abcdefghijk",
            vid="abcdefghijk",
            resolve=False,
        )
        text = interviews.render_report([e])
        assert "VIDEO   https://www.youtube.com/watch?v=abcdefghijk" in text
        assert "at 0:31  https://www.youtube.com/watch?v=abcdefghijk&t=31s" in text
        assert interviews.as_dict(e)["companies"][0]["at"].endswith("&t=31s")


class TestACutOffReplyIsSalvaged:
    def test_the_companies_that_arrived_whole_are_kept(self):
        cut = '{"speaker": "R", "companies": [{"name": "A", "bullets": []}, {"name": "B", "bul'
        assert interviews._json_from(cut) == {
            "speaker": "R",
            "companies": [{"name": "A", "bullets": []}],
        }

    def test_an_unreadable_reply_is_asked_for_once_more(self):
        good = {"speaker": "R", "companies": []}
        router, sent = _scripted({"content": "not json at all"}, _content(good))
        assert interviews.extract(router, "t", resolve=False).speaker == "R"
        assert len(sent) == 2


class TestAPickMustSoundLikeTheName:
    """Regressions from a live run: a small model matched every unsure name to
    the nearest royalty or gold company it saw."""

    @pytest.mark.parametrize(
        ("listing", "heard"),
        [
            ("Aya Gold & Silver Inc", ("Seabridge Gold", "ya gold")),
            ("OceanaGold Corporation", ("Oceana Gold", "Oceana")),
            ("Freegold Ventures Limited", ("Free Gold", "")),
            ("Dora Gold Corp", ("Dora Gold", "Dara")),
        ],
    )
    def test_a_close_spelling_passes(self, listing, heard):
        assert interviews.sounds_like(listing, *heard)

    @pytest.mark.parametrize(
        ("listing", "heard"),
        [
            ("Royal Gold, Inc.", ("Dora Gold", "Dara")),
            ("Wheaton Precious Metals Corp", ("Magotteaux Metals", "Magotteaux")),
            ("Diversified Royalty Corp.", ("Nations Royalty", "")),
            ("Tudor Gold Corp", ("Dora Gold", "Dara")),  # 0.67 apart: live run, Dec 2026
        ],
    )
    def test_a_different_company_fails(self, listing, heard):
        assert not interviews.sounds_like(listing, *heard)


class TestInsightsOwnNames:
    """The companies InSight has filings for are a second, local search."""

    KNOWN: ClassVar[list[dict[str, str]]] = interviews.known_companies(
        [
            {"issuer_name": "OceanaGold Corporation", "ticker": "OGC", "exchange": "TSE"},
            {"issuer_name": "OceanaGold Corporation", "ticker": "OGC", "exchange": "TSE"},
            {"issuer_name": "Dora Gold Corp", "ticker": "DORA", "exchange": "TSXV"},
            {"issuer_name": "No Ticker Inc", "ticker": "", "exchange": "TSE"},
        ],
        [{"name": "Freegold Ventures Limited", "ticker": "FVL", "exchange": "TSE"}],
    )

    def test_each_issuer_is_listed_once_and_only_with_a_ticker(self):
        assert sorted(k["ticker"] for k in self.KNOWN) == ["DORA", "FVL", "OGC"]

    def test_a_close_spelling_is_found(self):
        assert interviews.search_known("Oceana", self.KNOWN)[0]["ticker"] == "OGC"
        assert interviews.search_known("Dara Gold", self.KNOWN)[0]["ticker"] == "DORA"

    def test_an_unrelated_name_finds_nothing(self):
        assert interviews.search_known("Halliburton", self.KNOWN) == []

    def test_the_lookup_can_pick_from_insights_names(self, monkeypatch):
        from insight import issuers

        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: [])
        m = interviews.Mention(name="Dora Gold", heard_as="Dara", confidence="low")
        call = _search_call("Dara Gold")
        call["tool_calls"][0]["function"]["name"] = "search_insight_companies"
        verdict = {"id": 0, "decision": "match", "ticker": "DORA", "exchange": "TSXV"}
        router, sent = _scripted(call, _content({"companies": [verdict]}))
        interviews.verify_names(router, [m], "dara gold", [], known=self.KNOWN)
        assert (m.name, m.ticker, m.resolved) == ("Dora Gold Corp", "DORA", True)
        assert [t["function"]["name"] for t in sent[0]["tools"]] == [
            "search_insight_companies",
            "search_listings",
        ]


class TestFindingListings:
    def test_the_closest_name_comes_first_whatever_the_country(self, monkeypatch):
        # Live regression: the search ranks Canada first, then cuts, so GROY
        # (NYSE American) never reached the model for "Gold Royalty".
        from insight import issuers

        hits = [
            {"legal_name": "Pizza Pizza Royalty Corp.", "ticker": "PZA", "exchange": "TSE"},
            {"legal_name": "Diversified Royalty Corp.", "ticker": "DIV", "exchange": "TSE"},
            {"legal_name": "Gold Royalty Corp.", "ticker": "GROY", "exchange": "NYSEAMERICAN"},
        ]
        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: hits)
        assert interviews.find_listings("Gold Royalty")[0]["ticker"] == "GROY"


class TestASpokenTickerCounts:
    def test_rig_is_transocean(self, monkeypatch):
        from insight import issuers

        hits = [{"legal_name": "Transocean Ltd", "ticker": "RIG", "exchange": "NYSE"}]
        monkeypatch.setattr(issuers, "search_issuers", lambda name, limit=5: hits)
        m = interviews.Mention(name="Rig", heard_as="Rig", confidence="low")
        verdict = {"id": 0, "decision": "match", "ticker": "RIG", "exchange": "NYSE"}
        router, _ = _scripted(_search_call("Transocean"), _content({"companies": [verdict]}))
        interviews.verify_names(router, [m], "", [])
        assert (m.name, m.ticker) == ("Transocean Ltd", "RIG")
