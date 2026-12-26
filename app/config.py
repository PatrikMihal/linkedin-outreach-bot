"""Paths, defaults and prices. Runtime settings live in the database and are
edited from the dashboard; the values here are only the first-run defaults."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("OUTREACH_DATA", ROOT / "data"))
LOGS_DIR = ROOT / "logs"
STATIC_DIR = ROOT / "static"
DB_PATH = DATA_DIR / "outreach.sqlite3"
SESSION_PATH = DATA_DIR / "session.json"  # your LinkedIn cookies (chmod 600)
LOCK_PATH = DATA_DIR / "worker.lock"
PROFILE_DIR = ROOT / ".li-profile"  # persistent browser profile

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8765"))


def user_agent_for(platform: str) -> str:
    """The browser signature Chrome really has on this kind of computer; a Mac signature on Windows looks fake."""
    system = {"win32": "Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}.get(platform, "X11; Linux x86_64")
    return f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"


DEFAULT_USER_AGENT = user_agent_for(sys.platform)

# First-run defaults. Conservative on purpose: LinkedIn restricts accounts that
# send too many invitations or messages, or act at machine-like speed.
DEFAULT_SETTINGS: dict = {
    "dry_run": True,  # do everything except click Send
    "autopilot": False,
    "headless": True,
    "browser_channel": "chrome",  # installed Google Chrome; "" = bundled Chromium
    "user_agent": "",  # empty = DEFAULT_USER_AGENT
    "limits": {
        "invites_per_day": 15,
        "invites_per_week": 80,
        "messages_per_day": 25,
        "profile_views_per_day": 60,
    },
    "schedule": {"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"},
    "delay_seconds": {"min": 90, "max": 300},
    "note_max_chars": 200,  # free accounts: 200, Premium: 300
    "stale_after_days": 21,  # unanswered invitations stop being tracked
    "targeting": {"it_only": False},  # skip leads clearly outside IT/tech, invite IT leads first
    # People the bot must never visit, invite or message: profile URLs or full names.
    "do_not_contact": [],
    # One person per company at a time: days between the bot's messages to colleagues at the same company.
    # Once anyone at a company replies, the bot leaves that company to that conversation.
    "company_gap_days": 7,
    "connection_sync_hours": 3,
    # Every other week, withdraw invitations that have waited too long (nearly everyone who
    # accepts does so within 6 days). Spread over several days, per_day at a time.
    "withdraw": {"every_days": 14, "older_than_days": 10, "per_day": 40},
    # A quiet working day now and then: no invites, messages or withdrawals, only reading
    # the inbox. One random weekday every `every_weeks` weeks (0 = never).
    "rest_days": {"every_weeks": 2},
    # Account safety: low acceptance and many ignored invitations are what LinkedIn restricts accounts for.
    "invites_outside_cz_sk_per_day": None,   # a number caps daily invitations outside Slovakia/Czechia; None = no cap
    "min_mutual_connections": 1,             # skip strangers with fewer shared connections (0 = invite anyone)
    "acceptance_brake": {"min_rate": 0.25, "last": 50, "after_days": 7},   # pause invites for 3 days below it
    "sender": {"name": "", "pitch": ""},
    "ai": {
        "model": "claude-opus-5-6",
        "effort": "low",
        "daily_usd_cap": 1.0,
        "total_usd_cap": 10.0,
        "on_exhausted": "template",  # "template" | "pause"
    },
}

# USD per million tokens (input, output). Used to charge AI calls against the
# credit budget. Update if prices change.
MODEL_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
}
# Models whose refusals can be rescued server-side by another model.
MODELS_WITH_FALLBACK = {"claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}
