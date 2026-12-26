"""Claude writes the personalized notes and follow-ups, and every call is
charged against the credit budget set in the dashboard (daily and total USD).

When the budget is used up, the engine either falls back to the plain template
or pauses autopilot, depending on settings.ai.on_exhausted.
"""
import json
import logging
import os

import anthropic

from . import config

log = logging.getLogger(__name__)


class BudgetExhausted(Exception):
    pass


class AIUnavailable(Exception):
    pass


SYSTEM_PROMPT = """You write LinkedIn outreach messages on behalf of the sender, one message at a time.

Write like a real person typing a quick note to a peer:
- Open with something specific from the recipient's profile (role, company, what they hire for, a project, a career move). Never invent facts that are not in the profile.
- Only say things about the sender that appear in the sender description or the template. Don't add experience, skills, numbers or achievements.
- Never promise discounts, free trials, free work or results unless the sender description or the template does.
- Keep the intent and the call to action of the sender's template, in the template's language. If the template is in English, write in English.
- Plain text only. No subject line, no hashtags, no links unless the template has one, no emojis unless the template has them.
- Avoid flattery and sales cliches ("I came across your impressive profile", "hope this finds you well", "synergy", "quick call to pick your brain").
- Stay under the character limit; shorter is better. Never plan for more than about 70% of the limit, because your text comes out longer than you estimate.
- Follow-ups must not repeat earlier messages; reference them briefly and add something new or make it easy to say no.

If an ideal-customer description is given and the profile clearly does not fit it, set skip to true and say why in skip_reason. When in doubt, do not skip."""

SCHEMA = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean"},
        "skip_reason": {"type": "string"},
        "message": {"type": "string"},
    },
    "required": ["skip", "skip_reason", "message"],
    "additionalProperties": False,
}


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    p_in, p_out = config.MODEL_PRICES.get(model, config.MODEL_PRICES["claude-opus-5-6"])
    return (input_tokens * p_in + output_tokens * p_out) / 1_000_000


def remaining_budget(db, settings: dict) -> float:
    ai = settings["ai"]
    spend = db.ai_spend()
    return min(float(ai["daily_usd_cap"]) - spend["today_usd"], float(ai["total_usd_cap"]) - spend["total_usd"])


def write_message(db, settings: dict, *, lead: dict, campaign: dict, kind: str,
                  template: str, max_chars: int, history: list[str] | None = None) -> dict:
    """kind: 'connection note' or 'follow-up N'. Returns {skip, skip_reason, message, cost}."""
    if not available():
        raise AIUnavailable("No ANTHROPIC_API_KEY in .env")
    if remaining_budget(db, settings) <= 0.0005:
        raise BudgetExhausted("AI credit budget used up")

    sender = settings.get("sender", {})
    parts = [
        f"Sender name: {sender.get('name') or '(not given)'}",
        f"What the sender offers / why they reach out: {sender.get('pitch') or '(not given)'}",
        f"Ideal customer: {campaign.get('ideal_profile') or '(anyone; do not skip)'}",
        f"Message type: {kind}",
        f"Character limit: {max_chars}",
        f"Sender's template (keep its intent and call to action):\n{template or '(none: write a short, friendly note)'}",
    ]
    if history:
        parts.append("Messages already sent to this person, oldest first:\n" + "\n---\n".join(history))
    parts.append(
        "Recipient profile (scraped from LinkedIn):\n"
        f"Name: {lead.get('name')}\nHeadline: {lead.get('headline')}\nLocation: {lead.get('location')}\n"
        f"{(lead.get('profile_text') or '')[:4000]}"
    )

    model = settings["ai"]["model"]
    kwargs = dict(
        model=model,
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": "\n\n".join(parts)}],
        output_config={"effort": settings["ai"].get("effort", "low"),
                       "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if model in config.MODELS_WITH_FALLBACK:
        # If a safety classifier declines, the API retries on a fallback model in the same call.
        kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")

    # Use the public API unless .env says otherwise; ignore base URLs inherited from
    # other tools' environments (Claude Code sets one in its own shells).
    client = anthropic.Anthropic(max_retries=3, timeout=120,
                                 base_url=os.getenv("OUTREACH_ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
    try:
        resp = client.beta.messages.create(**kwargs)
    except anthropic.AuthenticationError as e:
        raise AIUnavailable("Anthropic API key rejected") from e
    except anthropic.APIStatusError as e:
        raise AIUnavailable(f"Anthropic API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AIUnavailable("Could not reach the Anthropic API") from e

    used_model = getattr(resp, "model", model) or model
    cost = cost_usd(used_model, resp.usage.input_tokens, resp.usage.output_tokens)
    db.add_ai_usage(lead.get("id"), used_model, kind, resp.usage.input_tokens, resp.usage.output_tokens, cost)

    if resp.stop_reason == "refusal":
        raise AIUnavailable("Claude declined to write this message")
    if resp.stop_reason == "schema_enforcement_failed":
        # Opus 5.6 can stop before the JSON is complete; the text is then not safe to parse.
        raise AIUnavailable("Claude's answer was incomplete; try again")
    if resp.stop_reason == "max_tokens":
        raise AIUnavailable("Claude ran out of tokens")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    data = json.loads(text)
    data["cost"] = cost
    return data
