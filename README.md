# LinkedIn outreach bot

A bot that runs on your own computer and sends LinkedIn invitations and follow-ups from your own
account. You control it from a web page on your machine. It starts empty: no contacts, no campaigns,
no messages, and in **dry run**, which means it never clicks Send until you switch that off.

> **Read this first.** LinkedIn's User Agreement prohibits automation. Accounts that use bots can be
> restricted or banned, and that risk is yours. Start slowly and keep the limits low.

## What it does

- **Campaigns:** a connection note plus follow-up messages, with `{first_name}`-style variables and
  random wording like `{Hi|Hey}`.
- **Leads:** paste profile links, or paste the address of a LinkedIn people search.
- **Pipeline:** new → invited → connected → follow-ups → replied. Once the bot sees a reply, it stops
  writing to that person.
- **Autopilot:** one action at a time, only in your working hours, with random pauses and daily and
  weekly limits. It stops by itself on a security check or an expired login.
- **AI (optional):** Claude adapts each message to the person's profile, within a spending cap you set.

## What you need

- A Mac or Windows 10/11. (The bot was built and used on a Mac. Windows support is new and has not been tried
  on a real Windows computer yet, so start in dry run. Linux is untested.)
- [Git](https://git-scm.com/downloads).
- Google Chrome.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python and everything else.

## Start it

In Terminal (Mac) or PowerShell (Windows):

```bash
git clone https://github.com/PatrikMihal/linkedin-outreach-bot.git
cd linkedin-outreach-bot
uv run cli.py serve
```

Then open http://127.0.0.1:8765 and go through these steps:

1. **Session:** press "Log in in a browser window" and log in to LinkedIn there.
2. **Campaigns:** create a campaign and add a few leads.
3. **Overview:** press "Run next step now" a few times. In dry run it visits the profiles and writes
   the messages, but sends nothing. Read them on the **Activity** page.
4. **Autopilot & limits:** set your hours and limits. When the messages look right, turn off dry run,
   then turn on autopilot.

Before the first campaign, write down who you want to reach, who you don't, and why they should care.
Good targeting protects your account better than any setting.

To stop everything, turn off autopilot in the dashboard, or press Ctrl+C in the terminal.

## Safe limits

The defaults are low on purpose: 15 invitations a day, 80 a week, 25 messages a day, weekdays
9:00–18:00, and 1.5–5 minutes between actions. For a new or quiet account, start with 5 invitations a day.

The bot also does these things by itself:

| What | Setting | Default |
|---|---|---|
| Skips strangers you share no connections with | `min_mutual_connections` | 1 (0 = invite anyone) |
| Writes to one person per company at a time | `company_gap_days` | 7 days |
| Pauses invitations for 3 days when under 25% of the last 50 were accepted | `acceptance_brake` | on |
| Withdraws its own invitations nobody answered (never ones you sent by hand) | `withdraw` | every 14 days, those older than 10 days |
| Takes one random working day off | `rest_days` | every 2 weeks |
| Skips people outside IT/tech | `targeting.it_only` | off |
| Never contacts the people you list | `do_not_contact` | empty |

These have no button in the dashboard yet. Change them from a terminal while the bot is running, for example on a Mac:

```bash
curl -X PUT http://127.0.0.1:8765/api/settings -H 'Content-Type: application/json' \
  -d '{"min_mutual_connections": 0, "do_not_contact": ["https://www.linkedin.com/in/jane-doe/", "John Smith"]}'
```

The same in PowerShell on Windows:

```powershell
$body = '{"min_mutual_connections": 0, "do_not_contact": ["https://www.linkedin.com/in/jane-doe/", "John Smith"]}'
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8765/api/settings -ContentType 'application/json' -Body $body
```

A new `do_not_contact` list replaces the old one, so always send the whole list. Put your customers
and people you already talk to on it.

## Messages in two languages

A template can hold an English and a Slovak version. People whose profile says they live in Slovakia
or Czechia get the Slovak one; everyone else gets English.

```
=== en ===
Hi {first_name}, ...
=== sk ===
Dobrý deň, {first_name}, ...
```

To test two versions of a message, put a line with only `---` between them. Leads alternate between the two.

## Optional: AI messages

```bash
cp .env.example .env
```

Put your own Anthropic API key in `.env` and restart the bot. Caps are $1 a day and $10 in total until
you change them in the dashboard.

## Optional: keep it running in the background (Mac)

```bash
uv run cli.py install-service     # starts when you log in, restarts if it crashes
uv run cli.py uninstall-service   # removes it
```

On Windows, run `uv run cli.py serve` and keep that window open instead.
The computer has to be awake for the bot to work.

## Your data stays with you

Your leads, messages and LinkedIn login live in `data/` and `.li-profile/` on your computer. Git ignores
both, so they are never uploaded. Your `li_at` cookie works like a password: never send it to anyone.
You are responsible for the personal data you collect, so check the privacy and marketing rules in your country.

## Files

| Path | What |
|---|---|
| `app/linkedin.py` | Drives the browser. Everything that depends on LinkedIn's page layout is here. |
| `app/engine.py` | Pipeline, limits, schedule and autopilot |
| `app/ai.py` | Writes messages with Claude and counts the cost |
| `app/server.py`, `static/` | The dashboard, reachable only from your own computer |
| `app/config.py` | First-run settings |

Tests: `uv run --group dev pytest`. They use a fake LinkedIn, so nothing is opened or sent.

LinkedIn changes its pages often. If many invitations suddenly fail with "dialog did not behave
as expected" or "not open to connection requests", `app/linkedin.py` needs an update. Turn on "Show the browser" in dry run to
watch what happens.
