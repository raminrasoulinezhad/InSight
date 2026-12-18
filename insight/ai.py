# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Which AI keys interview analysis may use.

The router still speaks one OpenAI-shaped client. This module decides which
of the known keys are in that pool. A key typed in Settings is encrypted on this
computer (`vault.py`); `ai.json` only says which are on. A key that is only in `.env` keeps working,
and the page can turn it off without deleting the file.

Nothing here returns a key. The page sees a provider name, whether it is on,
and the last four characters so a saved key can be recognised.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import files, llm, paths, vault

_WRITE_LOCK = threading.Lock()

# A line left as the example file's placeholder is not a key.
_UNSET = frozenset({"", "your-key-here", "changeme"})

_OPENROUTER_HEADERS = (
    ("HTTP-Referer", "http://127.0.0.1:8765"),
    ("X-Title", "InSight"),
)


@dataclass(frozen=True)
class Spec:
    """One built-in route. A value set in `.env` for the same name still wins."""

    name: str
    base_url: str
    model: str
    priority: int = 100
    rpm: int | None = None
    input_tpm: int | None = None
    context: int = 32_000
    max_output: int = 4_096
    headers: tuple[tuple[str, str], ...] = ()
    extra_body: str = ""


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    env_key: str
    blurb: str
    routes: tuple[Spec, ...]


# OpenRouter first: it is the one the settings page offers at the top, and its
# priority is the lowest, so a turned-on key is tried before the others.
# Both routes use free models only, so the key is never billed.
# The other blocks match .env.example so a key that already lives there keeps
# the same models and the same limits.
PROVIDERS: tuple[Provider, ...] = (
    Provider(
        id="openrouter",
        label="OpenRouter",
        env_key="OPENROUTER_API_KEY",
        blurb=(
            "Free models only, so this key is not billed. Uses NVIDIA Nemotron "
            "Super, and OpenRouter's free router when it is busy. About 20 "
            "requests a minute, and 50 a day on an account with no credit."
        ),
        routes=(
            # Pinned: the one free model that did both interview calls in a
            # Dec 2026 bake-off (quoted every bullet, 4/5 hard names, no wrong
            # pick). Muse-ember, Flint and Nemotron Ultra returned empty
            # replies on a 15k-token transcript; Gemma 4 was rate-limited.
            Spec(
                name="openrouter",
                base_url="https://openrouter.ai/api/v1",
                model="nvidia/nemotron-3.5-super-vl:free",
                priority=5,
                rpm=20,
                context=1_000_000,
                # A long Q&A ran past 8k and lost its last companies.
                max_output=16_384,
                headers=_OPENROUTER_HEADERS,
                # require_parameters: only a model that honours every switch
                # sent (JSON mode, tools) may answer; none at all is a 404.
                extra_body=(
                    '{"reasoning": {"enabled": false}, "provider": {"require_parameters": true}}'
                ),
            ),
            # The fallback when that model is busy: OpenRouter's free router,
            # which picks any free model per call, so quality varies.
            Spec(
                name="openrouter_free",
                base_url="https://openrouter.ai/api/v1",
                model="openrouter/free",
                priority=6,
                rpm=20,
                context=131_072,
                max_output=8_192,
                headers=_OPENROUTER_HEADERS,
                extra_body=(
                    '{"reasoning": {"enabled": false}, "provider": {"require_parameters": true}}'
                ),
            ),
        ),
    ),
    Provider(
        id="gemini",
        label="Google Gemini",
        env_key="GEMINI_API_KEY",
        blurb="Google AI Studio. The larger model is tried first.",
        routes=(
            Spec(
                name="gemini_flash",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                model="gemini-3.7-flash",
                priority=10,
                context=1_000_000,
                max_output=8_192,
            ),
            Spec(
                name="gemini_flash_lite",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                model="gemini-3.5-flash-lite",
                priority=20,
                context=1_000_000,
                max_output=8_192,
            ),
        ),
    ),
    Provider(
        id="groq",
        label="Groq",
        env_key="GROQ_API_KEY",
        blurb="Groq's free tier. The larger model is tried first.",
        routes=(
            Spec(
                name="groq_compound",
                base_url="https://api.groq.com/openai/v1",
                model="groq/compound",
                priority=30,
                rpm=250,
                input_tpm=70_000,
                context=131_072,
                max_output=8_192,
            ),
            Spec(
                name="groq_compound_mini",
                base_url="https://api.groq.com/openai/v1",
                model="groq/compound-mini",
                priority=40,
                rpm=250,
                input_tpm=70_000,
                context=131_072,
                max_output=8_192,
            ),
        ),
    ),
    Provider(
        id="tokenrouter",
        label="TokenRouter",
        env_key="TOKENROUTER_API_KEY",
        blurb="TokenRouter's free DeepSeek route.",
        routes=(
            Spec(
                name="tr_deepseek",
                base_url="https://api.tokenrouter.com/v1",
                model="deepseek/deepseek-v4-pro-0813-free",
                priority=50,
                context=32_768,
            ),
        ),
    ),
)

_BY_ID = {p.id: p for p in PROVIDERS}
_KNOWN_ROUTES = {spec.name for provider in PROVIDERS for spec in provider.routes}


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.lower() in _UNSET:
        return ""
    return text


def _read(path: Path) -> dict[str, dict[str, Any]]:
    """Saved choices. A missing or unreadable file means there are none."""
    raw = paths.read_json(path)
    providers = raw.get("providers") if isinstance(raw, dict) else None
    if not isinstance(providers, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in providers.items():
        if isinstance(key, str) and isinstance(value, dict):
            out[key] = dict(value)
    return out


def _write(path: Path, providers: dict[str, dict[str, Any]]) -> None:
    """Replace the file in one step, and keep it readable only by this user."""
    files.write_json(path, {"providers": providers}, indent=2)


def _entry(saved: dict[str, dict[str, Any]], provider: Provider) -> dict[str, Any]:
    value = saved.get(provider.id)
    return value if isinstance(value, dict) else {}


def _saved_key(provider: Provider, entry: dict[str, Any]) -> str:
    if "key" in entry:  # not yet moved by `move_keys_out`
        return _clean(entry["key"])
    try:
        secret = vault.get(f"ai/{provider.id}")
    except vault.VaultLocked:
        return ""  # the page says so, from `public_status`
    return secret.reveal() if secret else ""


def move_keys_out(path: Path | None = None) -> bool:
    """Encrypt the keys an older version left in ai.json. True if there were any.

    Each is in the vault, and read back, before it leaves the file.
    """
    path = path or paths.ai_file()
    with _WRITE_LOCK:
        saved = _read(path)
        old = {k: _clean(v["key"]) for k, v in saved.items() if "key" in v}
        for provider_id, key in old.items():
            if key:
                vault.put(f"ai/{provider_id}", key)
            del saved[provider_id]["key"]
        if old:
            _write(path, saved)
    return bool(old)


def active_key(provider: Provider, env: dict[str, str], entry: dict[str, Any]) -> str:
    """The key to send, if there is one. A key saved in Settings wins over `.env`."""
    saved = _saved_key(provider, entry)
    if saved:
        return saved
    key = _clean(env.get(provider.env_key))
    vault.remember(key)
    return key


def key_source(provider: Provider, env: dict[str, str], entry: dict[str, Any]) -> str:
    if _saved_key(provider, entry):
        return "settings"
    if _clean(env.get(provider.env_key)):
        return "env"
    return ""


def wants_on(provider: Provider, env: dict[str, str], entry: dict[str, Any]) -> bool:
    """The checkbox. With no saved choice, a provider is on when it has a key."""
    if isinstance(entry.get("enabled"), bool):
        return bool(entry["enabled"])
    return bool(active_key(provider, env, entry))


def _keys_of(provider: Provider, env: dict[str, str], entry: dict[str, Any]) -> set[str]:
    """Every key this provider has been given, saved or in `.env`.

    Turning the provider off drops a custom route that uses one of them too,
    so the switch is the key and not only the built-in route name.
    """
    found = set()
    saved = _saved_key(provider, entry)
    if saved:
        found.add(saved)
    env_key = _clean(env.get(provider.env_key))
    if env_key:
        found.add(env_key)
    return found


def _materialize(spec: Spec, key: str, env: dict[str, str]) -> llm.Route:
    """One route. Fields present in `.env` replace the built-in defaults."""
    prefix = f"INSIGHT_LLM_{spec.name.upper()}_"

    def field(suffix: str, default: str) -> str:
        raw = (env.get(prefix + suffix) or "").strip()
        return raw if raw else default

    block: dict[str, str] = {
        "INSIGHT_LLM_ROUTES": spec.name,
        prefix + "KEY": key,
        prefix + "BASE_URL": field("BASE_URL", spec.base_url),
        prefix + "MODEL": field("MODEL", spec.model),
        prefix + "PRIORITY": field("PRIORITY", str(spec.priority)),
        prefix + "CONTEXT": field("CONTEXT", str(spec.context)),
        prefix + "MAX_OUTPUT": field("MAX_OUTPUT", str(spec.max_output)),
    }
    for suffix, default in (("RPM", spec.rpm), ("INPUT_TPM", spec.input_tpm)):
        raw = (env.get(prefix + suffix) or "").strip()
        if raw:
            block[prefix + suffix] = raw
        elif default is not None:
            block[prefix + suffix] = str(default)
    built = llm.routes_from_env(block)
    route = built[0]
    if spec.headers or spec.extra_body:
        route = replace(route, headers=spec.headers, extra_body=spec.extra_body)
    return route


def _models(provider: Provider, env: dict[str, str]) -> str:
    # A placeholder key lets the model name be read without a real one. It is
    # not returned.
    return ", ".join(_materialize(spec, "placeholder", env).model for spec in provider.routes)


def active_routes(env: dict[str, str] | None = None, path: Path | None = None) -> list[llm.Route]:
    """Routes interview analysis may call, best priority first in the router."""
    env = llm.load_env() if env is None else env
    saved = _read(path or paths.ai_file())
    routes: list[llm.Route] = []
    off: set[str] = set()
    for provider in PROVIDERS:
        entry = _entry(saved, provider)
        key = active_key(provider, env, entry)
        if wants_on(provider, env, entry) and key:
            for spec in provider.routes:
                routes.append(_materialize(spec, key, env))
        else:
            off |= _keys_of(provider, env, entry)
    for route in llm.routes_from_env(env):
        if route.name in _KNOWN_ROUTES or route.api_key in off:
            continue
        routes.append(route)
    return routes


def _hint(key: str) -> str:
    if len(key) < 8:
        return ""
    return key[-4:]


def _row(provider: Provider, env: dict[str, str], entry: dict[str, Any]) -> dict[str, Any]:
    key = active_key(provider, env, entry)
    return {
        "id": provider.id,
        "label": provider.label,
        "blurb": provider.blurb,
        "model": _models(provider, env),
        "enabled": wants_on(provider, env, entry),
        "configured": bool(key),
        "source": key_source(provider, env, entry),
        "hint": _hint(key),
    }


def public_status(env: dict[str, str] | None = None, path: Path | None = None) -> dict[str, Any]:
    """What the AI page may show. The key itself is never included."""
    env = llm.load_env() if env is None else env
    saved = _read(path or paths.ai_file())
    locked = ""
    try:
        vault.get("ai/")
    except vault.VaultLocked as exc:
        locked = str(exc)
    return {
        "locked": locked,
        "providers": [_row(provider, env, _entry(saved, provider)) for provider in PROVIDERS],
        "where": str(path or paths.ai_file()),
    }


_KEY_OK = re.compile(r"^\S{8,400}$")


def _check_key(value: object) -> tuple[str, str]:
    """Return (key, error). An empty string is a request to remove the saved key."""
    if not isinstance(value, str):
        return "", "The key has to be text."
    text = value.strip()
    if text == "":
        return "", ""
    if text.lower() in _UNSET or not _KEY_OK.fullmatch(text):
        return "", "That key does not look usable. Paste the key on its own, with no spaces."
    return text, ""


def update(
    body: dict[str, Any], env: dict[str, str] | None = None, path: Path | None = None
) -> tuple[bool, str, dict[str, Any]]:
    """Save one provider's switch, its key, or both.

    Omitting `key` leaves the saved key alone. An empty `key` removes the saved
    one and `.env` is used again if it has one. The returned status is the
    public view, so the key does not come back to the browser.
    """
    env = llm.load_env() if env is None else env
    path = path or paths.ai_file()
    provider_id = body.get("id")
    provider = _BY_ID.get(provider_id) if isinstance(provider_id, str) else None
    if provider is None:
        return False, "Unknown AI provider.", public_status(env, path)

    new_key: str | None = None
    if "key" in body and body["key"] is not None:
        new_key, problem = _check_key(body["key"])
        if problem:
            return False, problem, public_status(env, path)

    enabled = body.get("enabled")
    if "enabled" in body and not isinstance(enabled, bool):
        return False, "'enabled' must be true or false.", public_status(env, path)

    with _WRITE_LOCK:
        saved = _read(path)
        entry = dict(_entry(saved, provider))
        if new_key is not None:
            try:
                if new_key:
                    vault.put(f"ai/{provider.id}", new_key)
                else:
                    vault.delete(f"ai/{provider.id}")
            except vault.VaultLocked as exc:
                return False, str(exc), public_status(env, path)
            entry.pop("key", None)
            if new_key and "enabled" not in body:
                entry["enabled"] = True
        if isinstance(enabled, bool):
            entry["enabled"] = enabled
        if entry:
            saved[provider.id] = entry
        else:
            saved.pop(provider.id, None)
        _write(path, saved)

    status = public_status(env, path)
    row = next(item for item in status["providers"] if item["id"] == provider.id)
    on = "on" if row["enabled"] else "off"
    if new_key:
        msg = f"{provider.label} key saved on this computer, and it is {on}."
    elif new_key == "":
        msg = f"Saved {provider.label} key removed from this computer."
    elif enabled is True and not row["configured"]:
        msg = f"{provider.label} is on. Paste a key for it to be used."
    elif enabled is True:
        msg = f"{provider.label} is on."
    elif enabled is False:
        msg = f"{provider.label} is off."
    else:
        msg = "Saved."
    return True, msg, status
