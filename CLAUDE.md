# LinkedIn outreach bot
A local bot with a web dashboard that sends LinkedIn invitations and follow-ups from the user's own account (Python, FastAPI, Playwright, SQLite, static HTML, run with `uv`).

## Rules
- Tests: `uv run --group dev pytest -q`. They use a fake LinkedIn. Write the failing test first; run the whole suite before saying done.
- Never turn off dry run, turn on autopilot, activate a campaign or send anything without the user's explicit yes.
- Never ask for, read or print the `li_at` cookie, `data/session.json` or `.env`. The user logs in and pastes keys themselves.
- Never raise the limits above the README's safe values without saying what it risks.
- Never commit `data/`, `.li-profile/`, `.env` or any list of people. Use made-up names in tests and examples.
- Back up `data/outreach.sqlite3` before changing its structure or many rows at once.
- An empty page from LinkedIn means "could not read", never "nothing there".

## Where to look
| When looking for | Look into |
|---|---|
| How to install, run, pause and set limits | `README.md` |
| LinkedIn selectors and page reading | `app/linkedin.py` |
| Pipeline, limits, schedule, autopilot | `app/engine.py` |
| First-run settings and AI prices | `app/config.py` |
| Template variables and languages | `app/templating.py` |
