# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The AI settings page: which keys are on, and where a typed key is kept."""

from __future__ import annotations

import json
import stat
import sys

from insight import ai, paths


def test_ai_keys_stay_out_of_the_records_folder():
    assert "ai.json" in paths.LOCAL_NAMES
    assert "ai.json" not in paths.RECORD_NAMES


def test_a_key_in_the_environment_is_on_until_someone_says_otherwise(tmp_path):
    env = {
        "GEMINI_API_KEY": "gemini-secret-value",
        "GROQ_API_KEY": "your-key-here",
    }
    status = ai.public_status(env, tmp_path / "ai.json")
    by_id = {row["id"]: row for row in status["providers"]}
    assert by_id["gemini"]["enabled"] is True
    assert by_id["gemini"]["source"] == "env"
    assert by_id["gemini"]["hint"] == "alue"
    assert by_id["groq"]["configured"] is False
    assert by_id["openrouter"]["enabled"] is False
    names = [route.name for route in ai.active_routes(env, tmp_path / "ai.json")]
    assert names == ["gemini_flash", "gemini_flash_lite"]
    assert "gemini-secret-value" not in json.dumps(status)


def test_a_saved_key_wins_and_is_what_the_router_sends(tmp_path):
    path = tmp_path / "ai.json"
    env = {"OPENROUTER_API_KEY": "env-openrouter-key"}
    ok, _msg, status = ai.update(
        {"id": "openrouter", "key": "saved-openrouter-key", "enabled": True}, env, path
    )
    assert ok
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    row = next(item for item in status["providers"] if item["id"] == "openrouter")
    assert row["source"] == "settings"
    assert row["hint"] == "-key"
    assert row["model"] == "nvidia/nemotron-3.5-super-vl:free, openrouter/free"
    assert row["enabled"] is True
    routes = ai.active_routes(env, path)
    assert [route.name for route in routes] == ["openrouter", "openrouter_free"]
    assert routes[0].api_key == "saved-openrouter-key"
    assert routes[0].headers == ai._OPENROUTER_HEADERS
    assert json.loads(routes[0].extra_body) == {
        "reasoning": {"enabled": False},
        # Only a model that honours JSON mode and tools may answer.
        "provider": {"require_parameters": True},
    }
    stored = path.read_text(encoding="utf-8")
    assert "saved-openrouter-key" in stored
    assert "saved-openrouter-key" not in json.dumps(status)


def test_turning_a_provider_off_drops_every_route_that_uses_its_key(tmp_path):
    path = tmp_path / "ai.json"
    env = {
        "INSIGHT_LLM_ROUTES": "custom",
        "INSIGHT_LLM_CUSTOM_KEY": "gemini-secret-value",
        "INSIGHT_LLM_CUSTOM_BASE_URL": "https://example/v1",
        "INSIGHT_LLM_CUSTOM_MODEL": "custom-model",
        "GEMINI_API_KEY": "gemini-secret-value",
    }
    ai.update({"id": "gemini", "enabled": False}, env, path)
    assert ai.active_routes(env, path) == []


def test_a_custom_route_with_its_own_key_is_kept(tmp_path):
    path = tmp_path / "ai.json"
    env = {
        "INSIGHT_LLM_ROUTES": "custom",
        "INSIGHT_LLM_CUSTOM_KEY": "custom-secret-value",
        "INSIGHT_LLM_CUSTOM_BASE_URL": "https://example/v1",
        "INSIGHT_LLM_CUSTOM_MODEL": "custom-model",
    }
    routes = ai.active_routes(env, path)
    assert [route.name for route in routes] == ["custom"]


def test_removing_the_saved_key_falls_back_to_the_environment(tmp_path):
    path = tmp_path / "ai.json"
    env = {"GROQ_API_KEY": "groq-env-secret"}
    ai.update({"id": "groq", "key": "groq-saved-secret", "enabled": True}, env, path)
    ok, msg, status = ai.update({"id": "groq", "key": ""}, env, path)
    assert ok
    assert "removed" in msg
    row = next(item for item in status["providers"] if item["id"] == "groq")
    assert row["source"] == "env"
    assert row["hint"] == "cret"
    routes = ai.active_routes(env, path)
    assert routes[0].api_key == "groq-env-secret"
    assert "groq-saved-secret" not in path.read_text(encoding="utf-8")


def test_a_bad_key_is_refused_and_nothing_is_written(tmp_path):
    path = tmp_path / "ai.json"
    ok, msg, _status = ai.update({"id": "openrouter", "key": "has a space"}, {}, path)
    assert not ok
    assert "spaces" in msg
    assert not path.exists()
    ok, msg, _status = ai.update({"id": "nope", "enabled": True}, {}, path)
    assert not ok
    assert "Unknown" in msg


def test_an_env_model_override_is_kept(tmp_path):
    env = {
        "OPENROUTER_API_KEY": "openrouter-secret",
        "INSIGHT_LLM_OPENROUTER_MODEL": "meta-llama/llama-3.2-3b-instruct:free",
    }
    routes = ai.active_routes(env, tmp_path / "missing.json")
    assert routes[0].model == "meta-llama/llama-3.2-3b-instruct:free"
    assert routes[0].priority == 5
