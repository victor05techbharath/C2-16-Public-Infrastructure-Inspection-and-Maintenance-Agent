"""Offline unit tests for AI provider reliability, quota protection, and OpenRouter fallback."""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ward import agent, app as app_mod  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("Invalid JSON body")
        return self._payload


@pytest.fixture(autouse=True)
def clean_ai_env(monkeypatch):
    agent.reset_provider_state()
    for key in (
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "AI_MODEL",
        "OPENROUTER_MODEL",
        "AI_MAX_RETRIES",
        "AI_RETRY_BASE_SECONDS",
        "AI_CACHE_TTL_SECONDS",
        "AI_QUOTA_COOLDOWN_SECONDS",
        "AI_MAX_PROMPT_CHARS",
        "AI_FALLBACK_ON_AUTH_ERROR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AI_RETRY_BASE_SECONDS", "0")
    monkeypatch.setattr(agent, "_sleep", lambda _secs: None)
    yield
    agent.reset_provider_state()


def _gemini_ok(text="Pump inspection scheduled."):
    return FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def _openrouter_ok(text="Fallback reply via OpenRouter."):
    return FakeResponse(200, {"choices": [{"message": {"content": text}}]})


def test_available_detects_gemini_openrouter_or_anthropic(monkeypatch):
    assert agent.available() is False
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    assert agent.available() is True


def test_gemini_success_uses_header_not_query_param(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-gemini-key")
    seen = {}

    def fake_post(url, headers=None, params=None, json=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers or {}
        seen["params"] = params
        seen["timeout"] = timeout
        return _gemini_ok("All clear.")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    out = agent.call_model([{"role": "user", "content": "Status?"}])
    assert out["content"][0]["text"] == "All clear."
    assert seen["headers"].get("x-goog-api-key") == "AIza-fake-gemini-key"
    assert seen["params"] is None
    assert "key=" not in seen["url"]
    assert isinstance(seen["timeout"], tuple)
    assert agent.get_last_provider_status()["provider"] == "gemini"


def test_gemini_429_rate_limit_retries_respecting_retry_after(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "2")
    monkeypatch.setenv("AI_RETRY_BASE_SECONDS", "1")
    sleeps = []
    monkeypatch.setattr(agent, "_sleep", lambda s: sleeps.append(s))

    responses = iter([
        FakeResponse(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Rate limit hit"}}, headers={"Retry-After": "2"}),
        _gemini_ok("Recovered after backoff."),
    ])
    monkeypatch.setattr(agent.requests, "post", lambda *a, **k: next(responses))

    out = agent.call_model([{"role": "user", "content": "Check ward"}])
    assert out["content"][0]["text"] == "Recovered after backoff."
    assert sleeps == [2.0]
    assert agent.get_last_provider_status()["attempts"] == 2


def test_gemini_hard_quota_exhausted_skips_retries_and_falls_back_to_openrouter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "3")
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return FakeResponse(429, {
                "error": {
                    "code": 429,
                    "status": "RESOURCE_EXHAUSTED",
                    "message": "Quota exceeded for metric requests_per_day, limit: 0",
                }
            })
        return _openrouter_ok("Handled via OpenRouter fallback.")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    out = agent.call_model([{"role": "user", "content": "List high risk assets"}])
    assert out["content"][0]["text"] == "Handled via OpenRouter fallback."
    # Hard limit:0 must fail over immediately without wasting retries on Gemini
    assert len([u for u in calls if "googleapis.com" in u]) == 1
    assert len([u for u in calls if "openrouter.ai" in u]) == 1
    status = agent.get_last_provider_status()
    assert status["provider"] == "openrouter"
    assert status["fallback_used"] is True


def test_gemini_503_retries_then_falls_back_to_openrouter(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "2")
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        if "googleapis.com" in url:
            return FakeResponse(503, {"error": {"code": 503, "message": "Service unavailable"}})
        return _openrouter_ok("OpenRouter rescued 503.")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    out = agent.call_model([{"role": "user", "content": "Hello"}])
    assert out["content"][0]["text"] == "OpenRouter rescued 503."
    assert len([u for u in calls if "googleapis.com" in u]) == 3  # 1 initial + 2 retries
    assert len([u for u in calls if "openrouter.ai" in u]) == 1


def test_gemini_timeout_retries_bounded_then_fails_cleanly(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "2")
    attempts = {"count": 0}

    def fake_post(*args, **kwargs):
        attempts["count"] += 1
        raise requests.Timeout("read timed out")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    with pytest.raises(agent.AITransientError):
        agent.call_model([{"role": "user", "content": "Slow call"}])
    assert attempts["count"] == 3


def test_gemini_404_model_not_found_triggers_openrouter_without_retry(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "3")
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        if "googleapis.com" in url:
            return FakeResponse(404, {"error": {"code": 404, "status": "NOT_FOUND", "message": "Model not found"}})
        return _openrouter_ok("OpenRouter model handled 404.")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    out = agent.call_model([{"role": "user", "content": "Hi"}])
    assert out["content"][0]["text"] == "OpenRouter model handled 404."
    assert len([u for u in calls if "googleapis.com" in u]) == 1


def test_invalid_credentials_do_not_retry_and_redact_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSecretToken1234567890")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-shouldnotrun")
    monkeypatch.setenv("AI_MAX_RETRIES", "3")
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        return FakeResponse(401, {
            "error": {
                "code": 401,
                "message": "Invalid credential Bearer sk-or-v1-shouldnotrun and ?key=AIzaSecretToken1234567890",
            }
        })

    monkeypatch.setattr(agent.requests, "post", fake_post)
    with pytest.raises(agent.AIAuthError) as exc_info:
        agent.call_model([{"role": "user", "content": "Test"}])
    assert len(calls) == 1
    msg = str(exc_info.value)
    assert "AIzaSecretToken1234567890" not in msg
    assert "sk-or-v1-shouldnotrun" not in msg


def test_malformed_json_and_empty_candidates_classified_and_fallback(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")

    responses = iter([
        FakeResponse(200, json_error=True),
        _openrouter_ok("Fallback after malformed JSON"),
    ])
    monkeypatch.setattr(agent.requests, "post", lambda *a, **k: next(responses))
    out = agent.call_model([{"role": "user", "content": "Analyze"}])
    assert out["content"][0]["text"] == "Fallback after malformed JSON"

    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setattr(agent.requests, "post", lambda *a, **k: FakeResponse(200, {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}))
    with pytest.raises(agent.AIResponseError) as exc_info:
        agent.call_model([{"role": "user", "content": "Blocked"}])
    assert exc_info.value.error_code == "SAFETY"


def test_openrouter_tool_calls_and_multimodal_conversion(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["headers"] = headers
        captured["body"] = json
        return FakeResponse(200, {
            "choices": [{
                "message": {
                    "content": "Checking asset now.",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_asset_history", "arguments": '{"asset_id": "AS-001"}'},
                    }],
                }
            }]
        })

    monkeypatch.setattr(agent.requests, "post", fake_post)
    tools = [{"name": "get_asset_history", "description": "Inspect asset", "input_schema": {"type": "object", "properties": {"asset_id": {"type": "string"}}}}]
    messages = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
        {"type": "text", "text": "Inspect this"},
    ]}]
    out = agent.call_model(messages, tools=tools)
    assert out["content"][0] == {"type": "text", "text": "Checking asset now."}
    assert out["content"][1] == {"type": "tool_use", "id": "call_1", "name": "get_asset_history", "input": {"asset_id": "AS-001"}}
    assert captured["headers"]["Authorization"] == "Bearer sk-or-fake-key"
    assert captured["body"]["model"] == "google/gemini-2.5-flash-lite"
    assert captured["body"]["tools"][0]["type"] == "function"
    assert captured["body"]["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_both_providers_unavailable_handles_chat_gracefully(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("AI_MAX_RETRIES", "0")
    monkeypatch.setattr(agent.requests, "post", lambda *a, **k: FakeResponse(503, {"error": {"message": "Down"}}))

    with pytest.raises(agent.AIProviderError) as exc_info:
        agent.call_model([{"role": "user", "content": "Help"}])
    assert "both failed" in str(exc_info.value).lower()

    # Verify Flask chat endpoint degrades gracefully without 500 error
    from seed import seed
    from ward import db
    flask_app = app_mod.create_app(data_dir=tmp_path, ai_in_background=False)
    con = db.connect(flask_app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    client = flask_app.test_client()
    r = client.post("/api/login", headers={"X-Ward": "1"}, json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    chat_res = client.post("/api/agent/chat", headers={"X-Ward": "1"}, json={"message": "Summarize top assets"})
    assert chat_res.status_code == 200
    assert "could not complete" in chat_res.get_json()["reply"].lower()


def test_cache_and_prompt_budget_and_cooldown(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fake-key")
    monkeypatch.setenv("AI_CACHE_TTL_SECONDS", "30")
    monkeypatch.setenv("AI_QUOTA_COOLDOWN_SECONDS", "60")
    calls = {"gemini": 0, "openrouter": 0}

    def fake_post(url, **kwargs):
        if "googleapis.com" in url:
            calls["gemini"] += 1
            return FakeResponse(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "limit: 0"}})
        calls["openrouter"] += 1
        return _openrouter_ok("Cached fallback response")

    monkeypatch.setattr(agent.requests, "post", fake_post)
    first = agent.call_model([{"role": "user", "content": "Same prompt"}])
    second = agent.call_model([{"role": "user", "content": "Same prompt"}])
    # Second identical prompt served from short TTL cache
    assert first["content"][0]["text"] == second["content"][0]["text"]
    assert calls == {"gemini": 1, "openrouter": 1}
    assert agent.get_last_provider_status()["cached"] is True

    # New prompt skips Gemini during active quota cooldown and routes straight to OpenRouter
    third = agent.call_model([{"role": "user", "content": "Different prompt"}])
    assert third["content"][0]["text"] == "Cached fallback response"
    assert calls == {"gemini": 1, "openrouter": 2}

    # Prompt budget cap rejects oversized payloads before network call
    monkeypatch.setenv("AI_MAX_PROMPT_CHARS", "1200")
    with pytest.raises(agent.AIResponseError) as exc_info:
        agent.call_model([{"role": "user", "content": "X" * 1500}])
    assert exc_info.value.error_code == "PROMPT_BUDGET_EXCEEDED"
