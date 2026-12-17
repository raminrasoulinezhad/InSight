# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Claude Code as InSight's model, through the user's own `claude` CLI.

Two ways in. `ClaudeCodeRouter` answers the same `complete()` call as
`llm.LLMRouter`, so the interview pipeline runs unchanged on it: Claude Code
cannot call InSight's Python, so a tool call is a JSON reply this module runs
and answers on the same conversation (`--resume`). `run_agent` is the agentic
way: one run that may use a lookup command and web search on its own.

Runs on the user's Claude plan (their login), never an API key from here. Each
call skips the user's settings, hooks and MCP servers, and runs in InSight's
own folder, so neither leaks into the other. `--bare` would skip more, but it
also stops the CLI reading the login.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .llm import Attempt, Completion, count_tokens

MODELS = ("sonnet", "opus", "haiku")
_TIMEOUT = 900.0  # seconds; an agent reading a long Q&A and searching takes minutes

# One call of the CLI: (argv, stdin, cwd) -> (exit code, stdout, stderr).
Runner = Callable[[list[str], str, Path], tuple[int, str, str]]


class ClaudeCodeError(RuntimeError):
    """The CLI is missing, refused, or answered with an error."""


def executable() -> str:
    """The `claude` command, or "" when it is not installed."""
    return shutil.which("claude") or ""


def workdir() -> Path:
    """Where the CLI runs: its sessions land here, not in a project of the user's."""
    from .paths import cache_dir

    d = cache_dir() / "claude-code"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _subprocess(argv: list[str], stdin: str, cwd: Path) -> tuple[int, str, str]:
    p = subprocess.run(argv, input=stdin, capture_output=True, text=True, cwd=cwd, timeout=_TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def call(
    prompt: str,
    *,
    model: str,
    system: str = "",
    tools: Sequence[str] = (),
    allowed: Sequence[str] = (),
    resume: str = "",
    run: Runner = _subprocess,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """One `claude -p` turn. Returns the CLI's JSON envelope (result, session_id,
    usage, ...), or raises ClaudeCodeError with the CLI's own reason."""
    exe = executable() if run is _subprocess else "claude"
    if not exe:
        raise ClaudeCodeError("Claude Code is not installed: the `claude` command was not found.")
    argv = [
        exe,
        "-p",
        "--output-format",
        "json",
        "--model",
        model,
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--tools",
        ",".join(tools),
    ]
    if allowed:
        argv += ["--allowedTools", *allowed]
    if system:
        argv += ["--system-prompt", system]
    if resume:
        argv += ["--resume", resume]
    code, out, err = run(argv, prompt, cwd or workdir())
    try:
        envelope: Any = json.loads(out)
    except ValueError:
        envelope = None
    if not isinstance(envelope, dict):
        raise ClaudeCodeError(f"Claude Code failed: {(err or out).strip()[:300] or f'exit {code}'}")
    if code != 0 or envelope.get("is_error"):
        why = str(envelope.get("result") or "").strip() or err.strip() or f"exit {code}"
        raise ClaudeCodeError(f"Claude Code failed: {why[:300]}")
    count_tokens(f"claude-code ({model})", *_tokens(envelope))
    return envelope


def _tokens(envelope: dict[str, Any]) -> tuple[int, int]:
    u = envelope.get("usage") or {}
    read_in = sum(
        int(u.get(k) or 0)
        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return read_in, int(u.get("output_tokens") or 0)


def _tool_request(text: str) -> list[dict[str, Any]] | None:
    """The tool calls in a reply, when the reply is nothing but a tool request."""
    s = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text.strip())
    try:
        parsed = json.loads(s)
    except ValueError:
        return None
    calls = parsed.get("tool_calls") if isinstance(parsed, dict) else None
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else None


_TOOL_PROTOCOL = """

You have these tools:
{specs}

To use them, reply with ONLY this JSON and nothing else:
{{"tool_calls": [{{"name": "<tool name>", "arguments": {{...}}}}]}}
You get their results back and may call again, at most {rounds} times in all.
Then reply with your final answer as asked."""


class ClaudeCodeRouter:
    """`LLMRouter.complete()`, answered by Claude Code."""

    def __init__(self, model: str = "sonnet", run: Runner = _subprocess):
        self.model = model if model in MODELS else "sonnet"
        self._run = run

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_output: int = 1024,  # the CLI sizes its own reply
        temperature: float = 0.2,  # not offered by the CLI
        json_mode: bool = False,  # the prompts already ask for JSON only
        tools: Sequence[dict[str, Any]] | None = None,
        run_tool: Callable[[str, dict[str, Any]], str] | None = None,
        max_tool_rounds: int = 3,
    ) -> Completion:
        use_tools = bool(tools and run_tool)
        sys_text = system or ""
        if use_tools:
            specs = json.dumps([t.get("function", t) for t in tools or []], indent=1)
            sys_text += _TOOL_PROTOCOL.format(specs=specs, rounds=max_tool_rounds)
        env = call(prompt, model=self.model, system=sys_text, run=self._run)
        tokens_in, tokens_out = _tokens(env)
        calls: list[str] = []
        for rounds in range(1, max_tool_rounds + 1 if use_tools else 1):
            wanted = _tool_request(str(env.get("result") or ""))
            if not wanted or run_tool is None:
                break
            results = []
            for c in wanted:
                name = str(c.get("name") or "")
                raw = c.get("arguments")
                args: dict[str, Any] = raw if isinstance(raw, dict) else {}
                try:
                    result = run_tool(name, args)
                except Exception as e:  # a failed lookup is an answer, not a crash
                    result = json.dumps({"error": str(e)[:200]})
                calls.append(f"{name}({json.dumps(args, ensure_ascii=False)})")
                results.append({"name": name, "result": result})
            follow = "Tool results:\n" + json.dumps(results, ensure_ascii=False)
            if rounds == max_tool_rounds:
                follow += "\n\nNo more tool calls: give your final answer now."
            env = call(
                follow,
                model=self.model,
                system=sys_text,
                resume=str(env.get("session_id") or ""),
                run=self._run,
            )
            more_in, more_out = _tokens(env)
            tokens_in, tokens_out = tokens_in + more_in, tokens_out + more_out
        text = str(env.get("result") or "").strip()
        if not text:
            raise ClaudeCodeError("Claude Code returned an empty answer.")
        return Completion(
            text=text,
            route="claude-code",
            model=self.model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            attempts=[Attempt("claude-code", "ok")],
            tool_calls=calls,
        )


def run_agent(
    prompt: str,
    *,
    model: str,
    system: str,
    tools: Sequence[str],
    allowed: Sequence[str],
    run: Runner = _subprocess,
    cwd: Path | None = None,
) -> Completion:
    """One agentic run: Claude Code works with `tools` until it answers."""
    env = call(prompt, model=model, system=system, tools=tools, allowed=allowed, run=run, cwd=cwd)
    text = str(env.get("result") or "").strip()
    if not text:
        raise ClaudeCodeError("Claude Code returned an empty answer.")
    tokens_in, tokens_out = _tokens(env)
    used = (env.get("usage") or {}).get("server_tool_use") or {}
    return Completion(
        text=text,
        route="claude-code-agent",
        model=model,
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        attempts=[Attempt("claude-code-agent", "ok", f"{env.get('num_turns', '?')} turns")],
        tool_calls=[f"web searches: {used.get('web_search_requests', 0)}"]
        if used.get("web_search_requests")
        else [],
    )
