"""Tests for the Claude call that writes outreach messages, with a fake client (no network, no cost)."""
from types import SimpleNamespace

import pytest

from app import ai, config


class FakeDB:
    """Holds just enough of the database for the budget check."""

    def ai_spend(self):
        """Nothing spent so far."""
        return {"today_usd": 0, "total_usd": 0}

    def add_ai_usage(self, *args):
        """Ignore the usage record."""


def fake_claude(monkeypatch, stop_reason, text):
    """Replace the Anthropic client; returns the list of requests it receives."""
    calls = []

    def create(**kwargs):
        """Record the request and return a canned answer."""
        calls.append(kwargs)
        return SimpleNamespace(model=kwargs["model"], stop_reason=stop_reason,
                               usage=SimpleNamespace(input_tokens=10, output_tokens=10),
                               content=[SimpleNamespace(type="text", text=text)])

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(ai.anthropic, "Anthropic", lambda **kwargs: client)
    monkeypatch.setattr(ai, "available", lambda: True)
    return calls


def test_default_model_is_opus_5_6_with_price_and_fallback():
    """The default model must be priced (for the caps) and allowed to fall back."""
    model = config.DEFAULT_SETTINGS["ai"]["model"]
    assert model == "claude-opus-5-6"
    assert config.MODEL_PRICES[model] == (4.00, 20.00)
    assert model in config.MODELS_WITH_FALLBACK


def write():
    """Ask for one connection note with a 200-character limit."""
    return ai.write_message(FakeDB(), config.DEFAULT_SETTINGS, lead={"name": "Jane"}, campaign={},
                            kind="connection note", template="Hi", max_chars=200)


def test_prompt_aims_below_the_character_limit(monkeypatch):
    """The prompt asks for at most about 70% of the limit, so the end is not cut off."""
    calls = fake_claude(monkeypatch, "end_turn", '{"skip": false, "skip_reason": "", "message": "m"}')
    assert write()["message"] == "m"
    assert calls[0]["model"] == "claude-opus-5-6" and calls[0]["fallbacks"] == "default"
    assert "Character limit: 200" in calls[0]["messages"][0]["content"]
    assert "70% of the limit" in calls[0]["system"]


def test_unfinished_structured_answer_is_a_friendly_error(monkeypatch):
    """Opus 5.6 can stop before the JSON is complete; the engine then uses the template."""
    fake_claude(monkeypatch, "schema_enforcement_failed", '{"skip": false, "mess')
    with pytest.raises(ai.AIUnavailable, match="incomplete"):
        write()


def test_prompt_has_no_personal_pitch():
    """The writer's instructions must fit any sender, not one person's story."""
    prompt = ai.SYSTEM_PROMPT.lower()
    assert "job inside their team" not in prompt and "sender" in prompt
