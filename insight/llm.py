# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Route one LLM call across several free-tier keys.

The premise is a handful of keys from different companies, each free, each
capped differently: one allows many requests but few tokens a minute, another
allows a million tokens a day but only a few requests a minute. No single one is
"best" — the right one depends on how big *this* call is and on what has already
been spent today. So the caller says what it wants and the router decides.

Three jobs, in order:

1. **Estimate.** Size the prompt and the expected reply before sending, because
   every limit that matters (context window, input tokens per minute, daily
   budget) is checked against a number we only know in advance by estimating.
2. **Choose.** Drop routes that cannot fit the call or have no headroom left,
   then take the cheapest survivor by declared priority.
3. **Fall through.** A 429 or an outage moves to the next candidate rather than
   failing the call. Only when every route is exhausted does it raise.

Spend is written to disk, so limits survive a restart: a daily budget is useless
if it resets every time the process does. All providers here speak the
OpenAI-compatible `/chat/completions` shape, so one client covers them and a new
provider is a config line rather than code.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .paths import app_dir, read_json

# A token is about four characters of English. Measured against a real 16.7 min
# interview transcript: 17,952 characters, ~4,500 tokens. Deliberately a slight
# over-estimate, since the cost of guessing high is picking a roomier route and
# the cost of guessing low is a 400 from the provider mid-batch.
_CHARS_PER_TOKEN = 4

# What a route is assumed to allow when its .env line does not say. Generous on
# purpose: an unknown limit should not silently sideline an otherwise good route,
# and the provider's own 429 is the backstop.
_DEFAULT_CONTEXT = 32_000
_DEFAULT_MAX_OUTPUT = 4_096

# How long a route sits out after each kind of refusal.
_COOLDOWN_RATE_LIMIT = 60.0  # a 429 with no Retry-After
_COOLDOWN_SERVER = 30.0  # 5xx or a transport error


class NoRouteAvailable(RuntimeError):
    """Every route was either unusable for this call or refused it."""


def estimate_tokens(text: str) -> int:
    """Rough token count for `text`, erring high. See `_CHARS_PER_TOKEN`."""
    return max(1, (len(text) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN)


@dataclass(frozen=True)
class Route:
    """One provider+model pair, with the limits its free tier imposes.

    A limit left as None means "not declared", and is not enforced locally: the
    provider's own refusal handles it. Declared limits are enforced before
    sending, which is the difference between choosing a route and hoping.
    """

    name: str
    base_url: str
    api_key: str
    model: str
    priority: int = 100  # lower goes first
    rpm: int | None = None  # requests per minute
    input_tpm: int | None = None  # input tokens per minute
    daily_tokens: int | None = None  # total tokens per UTC day
    monthly_tokens: int | None = None  # total tokens per calendar month
    context: int = _DEFAULT_CONTEXT  # input + output must fit
    max_output: int = _DEFAULT_MAX_OUTPUT
    # Extra request headers. Authorization is always set from api_key, so a
    # header here cannot replace the key.
    headers: tuple[tuple[str, str], ...] = ()
    # JSON object merged into the request body. Used for provider switches
    # that are not part of the shared chat shape, such as turning reasoning off.
    extra_body: str = ""

    @property
    def url(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"


@dataclass
class Attempt:
    """One route's turn: what happened, and whether it was even tried."""

    route: str
    outcome: str  # "ok" | "skipped" | "error"
    detail: str = ""


@dataclass
class Completion:
    """A successful reply, plus the trail of what it took to get one."""

    text: str
    route: str
    model: str
    input_tokens: int
    output_tokens: int
    attempts: list[Attempt] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)  # "name(args)", in call order


# ---------------------------------------------------------------------------
# Spend tracking


class Ledger:
    """What each route has spent, across process restarts.

    Two shapes of limit need two shapes of memory. Per-minute limits need the
    individual call timestamps, since the window slides; per-day and per-month
    limits need only a counter and the period it belongs to. Keeping both means
    a restart mid-day cannot hand back a fresh daily budget.
    """

    def __init__(self, path: Path | None = None, now: Callable[[], float] = time.time):
        self._path = path
        self._now = now
        self._calls: dict[str, list[tuple[float, int, int]]] = {}  # ts, input, total
        self._periods: dict[str, dict[str, Any]] = {}
        self._cooldowns: dict[str, float] = {}
        self._disabled: dict[str, str] = {}
        self._unsaved: list[tuple[str, int]] = []  # (route, total) since the last save
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> bool:
        if not self._path or not self._path.exists():
            return False
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            calls = {k: [tuple(c) for c in v] for k, v in raw.get("calls", {}).items()}
            periods = dict(raw.get("periods", {}))
        except Exception:
            return False  # a corrupt ledger should cost budget accuracy, not the run
        self._calls, self._periods = calls, periods
        return True

    def save(self) -> None:
        """Write the spend down. Each interview or summary has its own ledger,
        so this re-reads the file and adds only what this one spent since its
        last save: writing its whole copy would erase another's spend."""
        if not self._path:
            return
        with _LEDGER_LOCK:
            unsaved, self._unsaved = self._unsaved, []
            mine = (dict(self._calls), dict(self._periods))
            if self._load():
                for name, total in unsaved:
                    p = self._period(name)
                    p["day_tokens"] += total
                    p["month_tokens"] += total
                for name, rows in mine[0].items():  # minute windows: keep both sets
                    known = set(self._calls.get(name, []))
                    self._calls[name] = self._calls.get(name, []) + [
                        c for c in rows if c not in known
                    ]
            cutoff = self._now() - 60
            self._calls = {k: [c for c in v if c[0] >= cutoff] for k, v in self._calls.items()}
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(
                    dir=self._path.parent, prefix=self._path.name + ".", suffix=".tmp"
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        json.dump({"calls": self._calls, "periods": self._periods}, fh)
                    os.replace(tmp, self._path)
                except BaseException:
                    Path(tmp).unlink(missing_ok=True)
                    raise
            except Exception:
                pass  # never lose a completion over a ledger write

    # -- windows -----------------------------------------------------------
    def _recent(self, name: str) -> list[tuple[float, int, int]]:
        cutoff = self._now() - 60
        rows = [c for c in self._calls.get(name, []) if c[0] >= cutoff]
        self._calls[name] = rows
        return rows

    def _stamps(self) -> tuple[str, str]:
        d = datetime.fromtimestamp(self._now(), UTC)
        return d.strftime("%Y-%m-%d"), d.strftime("%Y-%m")

    def _period(self, name: str) -> dict[str, Any]:
        day, month = self._stamps()
        p = self._periods.setdefault(
            name, {"day": day, "day_tokens": 0, "month": month, "month_tokens": 0}
        )
        if p.get("day") != day:  # a new UTC day hands the budget back
            p["day"], p["day_tokens"] = day, 0
        if p.get("month") != month:
            p["month"], p["month_tokens"] = month, 0
        return p

    # -- recording ---------------------------------------------------------
    def record(self, name: str, input_tokens: int, total_tokens: int) -> None:
        self._calls.setdefault(name, []).append((self._now(), input_tokens, total_tokens))
        p = self._period(name)
        p["day_tokens"] += total_tokens
        p["month_tokens"] += total_tokens
        self._unsaved.append((name, total_tokens))

    def cool_down(self, name: str, seconds: float) -> None:
        self._cooldowns[name] = self._now() + seconds

    def disable(self, name: str, why: str) -> None:
        """Take a route out for the rest of the process. For refusals that will
        not fix themselves: an unpaid account, a model the key cannot see."""
        self._disabled[name] = why

    # -- questions ---------------------------------------------------------
    def blocked(self, route: Route, input_tokens: int, total_tokens: int) -> str:
        """Why `route` cannot take this call right now, or "" if it can."""
        if route.name in self._disabled:
            return self._disabled[route.name]
        until = self._cooldowns.get(route.name, 0.0)
        if until > self._now():
            return f"cooling down for {until - self._now():.0f}s"

        recent = self._recent(route.name)
        if route.rpm is not None and len(recent) >= route.rpm:
            return f"at {route.rpm} requests/min"
        if route.input_tpm is not None:
            spent = sum(c[1] for c in recent)
            if spent + input_tokens > route.input_tpm:
                return f"input tokens/min would reach {spent + input_tokens} of {route.input_tpm}"

        p = self._period(route.name)
        day, month = int(p["day_tokens"]), int(p["month_tokens"])
        if route.daily_tokens is not None and day + total_tokens > route.daily_tokens:
            return f"daily budget would reach {day + total_tokens} of {route.daily_tokens}"
        if route.monthly_tokens is not None and month + total_tokens > route.monthly_tokens:
            return f"monthly budget would reach {month + total_tokens} of {route.monthly_tokens}"
        return ""

    def spent(self, name: str) -> dict[str, int]:
        p = self._period(name)
        return {"day_tokens": int(p["day_tokens"]), "month_tokens": int(p["month_tokens"])}


# ---------------------------------------------------------------------------
# Transport


def _http_post(
    url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


# ---------------------------------------------------------------------------
# The router


class LLMRouter:
    """Picks a route per call, and moves on when one refuses."""

    def __init__(
        self,
        routes: Sequence[Route],
        ledger: Ledger | None = None,
        transport: Callable[..., tuple[int, dict[str, str], bytes]] = _http_post,
        now: Callable[[], float] = time.time,
        timeout: float = 180.0,
    ):
        self.routes = list(routes)
        self.ledger = ledger if ledger is not None else Ledger(usage_file(), now)
        self._transport = transport
        self._now = now
        self._timeout = timeout

    # -- choosing ----------------------------------------------------------
    def candidates(
        self, input_tokens: int, output_tokens: int
    ) -> tuple[list[Route], list[Attempt]]:
        """Routes that can take this call, best first, plus why the rest can't.

        The skipped list is returned rather than logged away: when every route
        declines, that list *is* the error message.
        """
        usable: list[Route] = []
        skipped: list[Attempt] = []
        total = input_tokens + output_tokens
        for r in sorted(self.routes, key=lambda r: (r.priority, r.name)):
            if input_tokens + min(output_tokens, r.max_output) > r.context:
                skipped.append(
                    Attempt(r.name, "skipped", f"needs {total} tokens, context is {r.context}")
                )
                continue
            why = self.ledger.blocked(r, input_tokens, total)
            if why:
                skipped.append(Attempt(r.name, "skipped", why))
                continue
            usable.append(r)
        return usable, skipped

    # -- calling -----------------------------------------------------------
    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_output: int = 1024,
        temperature: float = 0.2,
        json_mode: bool = False,
        tools: Sequence[dict[str, Any]] | None = None,
        run_tool: Callable[[str, dict[str, Any]], str] | None = None,
        max_tool_rounds: int = 3,
    ) -> Completion:
        """One answer from the best route that gives one.

        `json_mode` asks the provider to return a JSON object. `tools` (OpenAI
        function specs) with `run_tool(name, args) -> result text` let the model
        look things up: its calls are run and answered on the same route, up to
        `max_tool_rounds` times, and the last round forbids further calls so the
        loop always ends with an answer. A route that rejects either switch is
        asked once more without both, since a plain answer beats no answer.
        """
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        input_tokens = estimate_tokens((system or "") + prompt)
        usable, attempts = self.candidates(input_tokens, max_output)

        for route in usable:
            want = min(max_output, route.max_output)
            convo = list(messages)  # a route that fails mid-loop leaves no trace for the next
            calls: list[str] = []
            spent_in = spent_total = 0
            use_json, use_tools = json_mode, bool(tools and run_tool)
            rounds = 0
            while True:
                status, headers, raw = self._send(
                    route,
                    convo,
                    want,
                    temperature,
                    json_mode=use_json,
                    tools=tools if use_tools else None,
                    tool_choice="none" if use_tools and rounds >= max_tool_rounds else None,
                )
                if status == 400 and route.extra_body and _reasoning_rejected(raw):
                    # Some free models refuse to turn reasoning off. Ask again
                    # without that switch, and still reject a blank answer below.
                    status, headers, raw = self._send(
                        route,
                        convo,
                        want,
                        temperature,
                        include_extra=False,
                        json_mode=use_json,
                        tools=tools if use_tools else None,
                    )
                if status in (400, 404) and rounds == 0 and (use_json or use_tools):
                    # Not every free model takes JSON mode or tools. OpenRouter
                    # says so with a 404 (no endpoint fits), which must not
                    # take the route out for the run: a plain call still works.
                    attempts.append(
                        Attempt(route.name, "error", "retrying without JSON mode/tools")
                    )
                    use_json = use_tools = False
                    continue
                if status != 200:
                    break
                try:
                    data = json.loads(raw)
                    msg = data["choices"][0]["message"]
                    text = (msg.get("content") or "").strip()
                    wanted = (msg.get("tool_calls") or []) if use_tools else []
                except Exception as e:
                    attempts.append(Attempt(route.name, "error", f"unreadable reply: {e}"))
                    self.ledger.cool_down(route.name, _COOLDOWN_SERVER)
                    break
                usage = data.get("usage") or {}
                # Prefer the provider's own count; the estimate is only a stand-in.
                used_in = int(usage.get("prompt_tokens") or input_tokens)
                used_total = int(usage.get("total_tokens") or used_in + estimate_tokens(text))
                self.ledger.record(route.name, used_in, used_total)
                self.ledger.save()
                count_tokens(route.name, used_in, used_total - used_in)
                spent_in += used_in
                spent_total += used_total
                if wanted and run_tool is not None and rounds < max_tool_rounds:
                    rounds += 1
                    convo.append(
                        {"role": "assistant", "content": msg.get("content"), "tool_calls": wanted}
                    )
                    for call in wanted:
                        fn = call.get("function") or {}
                        name = str(fn.get("name") or "")
                        try:
                            args = json.loads(fn.get("arguments") or "{}")
                            result = run_tool(name, args if isinstance(args, dict) else {})
                        except Exception as e:  # a failed lookup is an answer, not a crash
                            args, result = {}, json.dumps({"error": str(e)[:200]})
                        calls.append(f"{name}({json.dumps(args, ensure_ascii=False)})")
                        convo.append(
                            {"role": "tool", "tool_call_id": call.get("id"), "content": result}
                        )
                    continue
                if not text:
                    # A reasoning model can spend the whole reply budget before
                    # it writes an answer. That is a miss, not a result.
                    attempts.append(Attempt(route.name, "error", "empty reply"))
                    self.ledger.cool_down(route.name, _COOLDOWN_SERVER)
                    break
                attempts.append(Attempt(route.name, "ok"))
                return Completion(
                    text=text,
                    route=route.name,
                    model=route.model,
                    input_tokens=spent_in,
                    output_tokens=spent_total - spent_in,
                    attempts=attempts,
                    tool_calls=calls,
                )
            if status == 200:
                continue  # unreadable or empty: already recorded above

            detail = _explain(status, raw)
            attempts.append(Attempt(route.name, "error", detail))
            if status == 429:
                self.ledger.cool_down(route.name, _retry_after(headers, _COOLDOWN_RATE_LIMIT))
            elif status in (401, 402, 403, 404):
                # Unpaid, revoked, or a model this key cannot see. Retrying costs
                # a round trip every call for the rest of the run and never works.
                self.ledger.disable(route.name, detail)
            else:
                self.ledger.cool_down(route.name, _COOLDOWN_SERVER)

        self.ledger.save()
        raise NoRouteAvailable(_no_route_message(input_tokens, max_output, attempts))

    def _send(
        self,
        route: Route,
        messages: list[dict[str, Any]],
        max_output: int,
        temperature: float,
        *,
        include_extra: bool = True,
        json_mode: bool = False,
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        payload: dict[str, Any] = {
            "model": route.model,
            "messages": messages,
            "max_tokens": max_output,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = list(tools)
            if tool_choice:
                payload["tool_choice"] = tool_choice
        if include_extra and route.extra_body:
            extra = json.loads(route.extra_body)
            if isinstance(extra, dict):
                payload.update(extra)
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", **dict(route.headers)}
        headers["Authorization"] = f"Bearer {route.api_key}"
        try:
            return self._transport(route.url, headers, body, self._timeout)
        except Exception as e:  # a dead host is one route's problem, not the call's
            return 0, {}, str(e).encode("utf-8")


def _reasoning_rejected(raw: bytes) -> bool:
    """True when the provider refused because reasoning cannot be turned off."""
    text = raw.lower()
    return b"reasoning" in text and (b"cannot be disabled" in text or b"mandatory" in text)


def _retry_after(headers: dict[str, str], default: float) -> float:
    raw = headers.get("retry-after") or ""
    try:
        return max(1.0, float(raw))
    except ValueError:
        return default


def _explain(status: int, raw: bytes) -> str:
    """A one-line reason from a provider error body, which is nested JSON in
    some providers and flat in others."""
    text = raw.decode("utf-8", errors="replace")[:400]
    try:
        data = json.loads(text)
        err = data.get("error", data)
        msg = err.get("message") if isinstance(err, dict) else None
        if msg:
            return f"HTTP {status}: {str(msg)[:200]}"
    except Exception:
        pass
    return f"HTTP {status}: {re.sub(r'\\s+', ' ', text)[:200]}"


def _no_route_message(input_tokens: int, max_output: int, attempts: Iterable[Attempt]) -> str:
    lines = [f"no route could serve ~{input_tokens} in / {max_output} out tokens:"]
    lines += [f"  {a.route}: {a.detail}" for a in attempts]
    return "\n".join(lines)


def usage_file() -> Path:
    """Where spend is remembered between runs. Beside the other app state, not
    in the repo: it is per-machine bookkeeping, not configuration."""
    return app_dir() / "llm_usage.json"


# ---------------------------------------------------------------------------
# Token totals, for Settings: everything sent and received, per route, ever.
# Apart from the ledger above, which only keeps what budgets need (a day, a
# month) and is rewritten whole by whichever router saves last.

_TOKENS_LOCK = threading.Lock()
_LEDGER_LOCK = threading.Lock()  # one writer of llm_usage.json at a time


def tokens_file() -> Path:
    return app_dir() / "token_usage.json"


def count_tokens(route: str, input_tokens: int, output_tokens: int) -> None:
    """Add one call to the running totals. Never raises: a count is not worth a reply."""
    path = tokens_file()
    try:
        with _TOKENS_LOCK:  # the interview worker and a request thread can both count
            raw = read_json(path)
            data: dict[str, Any] = raw if isinstance(raw, dict) else {}
            row = data.setdefault(
                route,
                {"in": 0, "out": 0, "calls": 0, "since": datetime.now(UTC).date().isoformat()},
            )
            row["in"] = int(row.get("in", 0)) + max(0, int(input_tokens))
            row["out"] = int(row.get("out", 0)) + max(0, int(output_tokens))
            row["calls"] = int(row.get("calls", 0)) + 1
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=1)
                os.replace(tmp, path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    except Exception:
        pass


def token_totals() -> dict[str, dict[str, Any]]:
    """{route: {"in", "out", "calls", "since"}} as counted so far."""
    raw = read_json(tokens_file())
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


# ---------------------------------------------------------------------------
# Configuration


def load_dotenv(path: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Read a .env into a dict, expanding `${OTHER}` against what came before.

    Deliberately tiny and dependency-free. The expansion exists so one provider
    key can be written once at the top and referenced by each of its routes,
    which is what keeps the file honest: a key appears exactly once.
    """
    env = dict(environ if environ is not None else os.environ)
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        value = re.sub(
            r"\$\{(\w+)\}", lambda m: env.get(m.group(1), out.get(m.group(1), "")), value
        )
        out[key] = value
        env[key] = value
    return out


def _int(env: dict[str, str], key: str) -> int | None:
    raw = (env.get(key) or "").strip()
    if not raw:
        return None
    try:
        return int(raw.replace("_", "").replace(",", ""))
    except ValueError:
        return None


def routes_from_env(env: dict[str, str]) -> list[Route]:
    """Build the pool from `INSIGHT_LLM_ROUTES` and one block per name.

    A route missing its key or model is dropped rather than raising: half a pool
    still works, and a startup crash over one unused provider would be worse
    than a shorter list.
    """
    names = [n.strip() for n in (env.get("INSIGHT_LLM_ROUTES") or "").split(",") if n.strip()]
    routes: list[Route] = []
    for name in names:
        p = f"INSIGHT_LLM_{name.upper()}_"
        key, model = (env.get(p + "KEY") or "").strip(), (env.get(p + "MODEL") or "").strip()
        base = (env.get(p + "BASE_URL") or "").strip()
        if not (key and model and base):
            continue
        routes.append(
            Route(
                name=name,
                base_url=base,
                api_key=key,
                model=model,
                priority=_int(env, p + "PRIORITY") or 100,
                rpm=_int(env, p + "RPM"),
                input_tpm=_int(env, p + "INPUT_TPM"),
                daily_tokens=_int(env, p + "DAILY_TOKENS"),
                monthly_tokens=_int(env, p + "MONTHLY_TOKENS"),
                context=_int(env, p + "CONTEXT") or _DEFAULT_CONTEXT,
                max_output=_int(env, p + "MAX_OUTPUT") or _DEFAULT_MAX_OUTPUT,
            )
        )
    return routes


def load_env(env_path: Path | None = None) -> dict[str, str]:
    """`.env` in the repo root, overlaid on the process environment.

    A name set in the file wins over the process, which is what a developer
    expects when both exist. The AI settings page can still replace a key
    after this, and that saved key stays out of the file.
    """
    path = env_path or Path(__file__).resolve().parent.parent / ".env"
    return {**os.environ, **load_dotenv(path)}


def default_router(env_path: Path | None = None) -> LLMRouter:
    """The pool the AI settings page has turned on.

    Keys typed there win over `.env`. A provider with no saved choice stays
    on when its key is already in `.env`, which is how this worked before the
    page existed.
    """
    from .ai import active_routes

    return LLMRouter(active_routes(load_env(env_path)))
