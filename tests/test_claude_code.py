# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Claude Code as InSight's model. A fake `claude` answers; nothing runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from insight import claude_code, interviews


class FakeClaude:
    """Answers each `claude -p` call with the next result, and records argv."""

    def __init__(self, *results: str, code: int = 0, is_error: bool = False):
        self.results = list(results)
        self.calls: list[tuple[list[str], str]] = []
        self.code, self.is_error = code, is_error

    def __call__(self, argv: list[str], stdin: str, cwd: Path) -> tuple[int, str, str]:
        self.calls.append((argv, stdin))
        envelope = {
            "result": self.results.pop(0),
            "is_error": self.is_error,
            "session_id": f"s{len(self.calls)}",
            "num_turns": 3,
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7},
        }
        return self.code, json.dumps(envelope), ""


@pytest.fixture(autouse=True)
def _workdir(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "workdir", lambda: tmp_path)


class TestOneCall:
    def test_it_keeps_the_users_settings_and_servers_out(self):
        fake = FakeClaude("{}")
        claude_code.ClaudeCodeRouter("opus", run=fake).complete("p", system="s")
        argv = fake.calls[0][0]
        assert argv[argv.index("--model") + 1] == "opus"
        assert argv[argv.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in argv
        assert argv[argv.index("--tools") + 1] == ""  # no built-in tools for a plain call

    def test_an_error_says_what_the_cli_said(self):
        fake = FakeClaude("You have hit your usage limit", code=1, is_error=True)
        with pytest.raises(claude_code.ClaudeCodeError, match="usage limit"):
            claude_code.ClaudeCodeRouter(run=fake).complete("p")

    def test_an_unknown_model_falls_back_to_sonnet(self):
        assert claude_code.ClaudeCodeRouter("gpt-9").model == "sonnet"


class TestToolCalls:
    """Claude Code cannot call InSight's Python, so a tool call is a JSON reply
    that is run here and answered on the same conversation."""

    def test_a_tool_request_is_run_and_answered_on_the_same_session(self):
        fake = FakeClaude(
            '{"tool_calls": [{"name": "look", "arguments": {"q": "x"}}]}', '{"done": true}'
        )
        c = claude_code.ClaudeCodeRouter(run=fake).complete(
            "p", tools=[{"function": {"name": "look"}}], run_tool=lambda n, a: f"{n}:{a['q']}"
        )
        assert c.text == '{"done": true}' and c.tool_calls == ['look({"q": "x"})']
        argv, stdin = fake.calls[1]
        assert argv[argv.index("--resume") + 1] == "s1"
        assert "look:x" in stdin
        assert (c.input_tokens, c.output_tokens) == (30, 14)

    def test_the_last_round_says_to_answer(self):
        ask = '{"tool_calls": [{"name": "look", "arguments": {}}]}'
        fake = FakeClaude(ask, ask, "final")
        c = claude_code.ClaudeCodeRouter(run=fake).complete(
            "p", tools=[{"function": {"name": "look"}}], run_tool=lambda n, a: "", max_tool_rounds=2
        )
        assert "No more tool calls" in fake.calls[2][1] and c.text == "final"


class TestTheAgent:
    TRANSCRIPT = "[4:30] so what about ya gold well the zgounder expansion is done"

    def answer(self, ticker: str, exchange: str) -> str:
        return json.dumps(
            {
                "speaker": "Jane Doe",
                "companies": [
                    {
                        "name": "Aya Gold & Silver",
                        "heard_as": "ya gold",
                        "ticker": ticker,
                        "exchange": exchange,
                        "bullets": [
                            {"text": "Expansion done.", "quote": "zgounder expansion is done"}
                        ],
                    }
                ],
            }
        )

    def run(self, monkeypatch, ticker, exchange):
        monkeypatch.setattr(
            interviews,
            "find_listings",
            lambda name, limit=5: [
                {"legal_name": "Aya Gold & Silver Inc.", "ticker": "AYA", "exchange": "TSE"}
            ],
        )
        fake = FakeClaude(self.answer(ticker, exchange))
        e = interviews.agent_extract(self.TRANSCRIPT, model="opus", vid="abcdefghijk", run=fake)
        return e, fake

    def test_a_pick_the_search_confirms_is_kept(self, monkeypatch):
        e, fake = self.run(monkeypatch, "AYA", "TSE")
        [m] = e.mentions
        assert (m.name, m.ticker, m.resolved) == ("Aya Gold & Silver Inc.", "AYA", True)
        assert e.route == "claude-code-agent" and e.model == "opus"
        argv = fake.calls[0][0]
        # Only its own lookup command and web search, nothing else.
        allowed = argv[argv.index("--allowedTools") + 1 : argv.index("--system-prompt")]
        assert allowed == ["Bash(./lookup:*)", "WebSearch"]
        # No path of this machine (and so no user name) goes into the prompt.
        import sys

        assert sys.executable not in fake.calls[0][1]

    def test_a_pick_the_search_does_not_return_is_undone(self, monkeypatch):
        e, _ = self.run(monkeypatch, "SEA", "TSE")
        [m] = e.mentions
        assert m.checked.startswith("rejected the agent's pick")


class TestTheLookupCommand:
    def test_it_prints_insights_names_and_listings(self, monkeypatch, capsys, tmp_path):
        monkeypatch.setattr(interviews, "find_listings", lambda name, limit=5: [])
        known = tmp_path / "known.json"
        known.write_text(
            json.dumps([{"legal_name": "Dora Gold Corp", "ticker": "DORA", "exchange": "TSXV"}])
        )
        assert interviews.main(["lookup", "Dara Gold", "--known", str(known)]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["Dara Gold"]["insight"][0]["ticker"] == "DORA"


def test_every_claude_code_turn_is_counted_by_model():
    from insight import llm

    claude_code.ClaudeCodeRouter("opus", run=FakeClaude("{}")).complete("p")
    assert llm.token_totals()["claude-code (opus)"] == {
        "in": 15,
        "out": 7,
        "calls": 1,
        "since": llm.token_totals()["claude-code (opus)"]["since"],
    }
