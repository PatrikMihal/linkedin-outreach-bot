"""Local web server: JSON API for the dashboard + the autopilot worker.

Binds to 127.0.0.1 only. Your cookies never leave this machine except in the
browser that talks to linkedin.com.
"""
import logging
import random
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import ai, config, replies
from .db import DB, LEAD_STATUSES
from .engine import Engine, _rate_limited
from .linkedin import (Challenge, LinkedIn, SessionInvalid, capture_login, clear_session, load_session,
                       parse_cookies, save_session)
from .templating import VARIABLES, fit_length, normalize_profile_url, render

log = logging.getLogger(__name__)

db = DB()
engine = Engine(db)

# --- background jobs (anything that drives the browser from the dashboard) -------
JOBS: dict[str, dict] = {}


def run_job(kind: str, fn, *args) -> dict:
    job = {"id": uuid.uuid4().hex[:10], "kind": kind, "state": "running", "result": None,
           "error": None, "started": time.time()}
    JOBS[job["id"]] = job

    def target():
        try:
            job["result"] = fn(*args)
            job["state"] = "done"
        except Exception as e:  # reported to the UI
            log.exception("job %s failed", kind)
            job["error"] = str(e) or type(e).__name__
            job["state"] = "failed"

    threading.Thread(target=target, name=f"job-{kind}", daemon=True).start()
    return job


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine.start()
    yield
    engine.stop()


app = FastAPI(title="LinkedIn Outreach", lifespan=lifespan)


# --- overview ------------------------------------------------------------------------
def _housekeeping(s: dict) -> dict:
    """When the next quiet day is and when unanswered invitations are withdrawn next."""
    now = datetime.now()
    rest = engine.next_rest_day(s, now.date()) if (s.get("rest_days") or {}).get("every_weeks") else None
    wd = engine.next_withdraw(s, now)
    return {"rest_day": rest.isoformat() if rest else None, "withdraw": wd.isoformat() if wd else None,
            "withdraw_every_days": (s.get("withdraw") or {}).get("every_days"),
            "older_than_days": (s.get("withdraw") or {}).get("older_than_days")}


@app.get("/api/state")
def state():
    s = db.settings()
    usage = engine.usage()
    counts = db.status_counts()
    invited_total = sum(counts.get(k, 0) for k in ("invited", "connected", "messaged", "replied", "done", "stale"))
    accepted = sum(counts.get(k, 0) for k in ("connected", "messaged", "replied", "done"))
    contacted = sum(counts.get(k, 0) for k in ("messaged", "replied", "done"))
    spend = db.ai_spend()
    try:
        nxt = engine.next_job(s, datetime.now())
    except Exception:
        nxt = None
    return {
        "settings": s,
        "usage": usage,
        "capacity": engine.capacity(s),
        "counts": counts,
        "funnel": {"invited": invited_total, "accepted": accepted, "contacted": contacted,
                   "replied": counts.get("replied", 0),
                   "outcomes": {r["o"]: r["n"] for r in db.q("SELECT reply_outcome o, COUNT(*) n FROM leads "
                                                             "WHERE reply_outcome != '' GROUP BY 1")}},
        "series": db.daily_series(14),
        "session": engine.session_status(),
        "autopilot": {**engine.status, "owns_worker": engine.owns_worker,
                      "in_schedule": engine.in_schedule(s, datetime.now())},
        "next_action": nxt["label"] if nxt else None,
        "housekeeping": _housekeeping(s),
        "ai": {**spend, "available": ai.available(), "remaining_usd": max(0.0, ai.remaining_budget(db, s))},
        "dry_leads": (db.one("SELECT COUNT(*) n FROM leads WHERE dry = 1") or {"n": 0})["n"],
        "recent": db.activity(8),
        "jobs": [j for j in JOBS.values() if j["state"] == "running"],
    }


# --- settings ----------------------------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return db.settings()


@app.put("/api/settings")
def put_settings(patch: dict = Body(...)):
    s = db.update_settings(patch)
    lim, d = s["limits"], s["delay_seconds"]
    if d["min"] < 5 or d["max"] < d["min"]:
        raise HTTPException(400, "Delay: minimum must be at least 5 seconds and not above the maximum.")
    if any(v < 0 for v in lim.values()):
        raise HTTPException(400, "Limits can't be negative.")
    if "autopilot" in patch or "dry_run" in patch:
        db.log("system", "info", f"Autopilot {'on' if s['autopilot'] else 'off'}, "
                                 f"{'dry run' if s['dry_run'] else 'live'}")
    engine.wake()
    return s


# --- session -------------------------------------------------------------------------
def _check_session():
    try:
        with LinkedIn(db.settings()) as li:
            info = li.check_session()
        engine.set_session_status("ok", name=info["name"], headline=info["headline"], profile_url=info["profile_url"])
        db.log("session", "ok", f"Logged in as {info['name']}")
        engine.wake()
        return info
    except (SessionInvalid, Challenge) as e:
        engine.set_session_status("challenge" if isinstance(e, Challenge) else "invalid", detail=str(e))
        db.log("session", "fail", str(e))
        raise


@app.get("/api/session")
def get_session():
    sess = load_session()
    st = engine.session_status()
    cookies = []
    for c in (sess or {}).get("cookies", []):
        v = c["value"]
        cookies.append({"name": c["name"], "preview": (v[:4] + "…" + v[-4:]) if len(v) > 12 else "…"})
    return {"status": st, "cookies": cookies, "user_agent": (sess or {}).get("user_agent", ""),
            "saved_at": (sess or {}).get("saved_at")}


@app.post("/api/session")
def post_session(body: dict = Body(...)):
    try:
        cookies = parse_cookies(body.get("cookies", ""))
    except (ValueError, KeyError) as e:
        raise HTTPException(400, f"Could not read cookies: {e}")
    save_session(cookies, body.get("user_agent", "").strip())
    engine.set_session_status("unknown")
    db.log("session", "info", f"Saved {len(cookies)} cookie(s)")
    return run_job("check_session", _check_session)


@app.post("/api/session/check")
def check_session():
    if not load_session():
        raise HTTPException(400, "No session saved yet.")
    return run_job("check_session", _check_session)


@app.post("/api/session/capture")
def capture():
    def fn():
        capture_login(db.settings())
        return _check_session()
    return run_job("capture_login", fn)


@app.delete("/api/session")
def delete_session():
    clear_session()
    engine.set_session_status("missing")
    db.log("session", "info", "Session removed")
    return {"ok": True}


# --- jobs ----------------------------------------------------------------------------
@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "Unknown job")
    return JOBS[job_id]


# --- campaigns --------------------------------------------------------------------------
@app.get("/api/campaigns")
def list_campaigns():
    return db.campaigns()


@app.post("/api/campaigns")
def create_campaign(body: dict = Body(...)):
    cid = db.save_campaign(body)
    return db.campaign(cid)


@app.put("/api/campaigns/{cid}")
def update_campaign(cid: int, body: dict = Body(...)):
    if not db.campaign(cid):
        raise HTTPException(404, "Campaign not found")
    current = db.campaign(cid)
    db.save_campaign({**current, **body}, cid)
    engine.wake()
    return db.campaign(cid)


@app.delete("/api/campaigns/{cid}")
def delete_campaign(cid: int):
    db.x("DELETE FROM leads WHERE campaign_id = ?", (cid,))
    db.x("DELETE FROM campaigns WHERE id = ?", (cid,))
    return {"ok": True}


@app.post("/api/campaigns/preview")
def preview(body: dict = Body(...)):
    """Render a template for a sample or real lead. AI previews spend credits."""
    s = db.settings()
    lead = db.lead(int(body["lead_id"])) if body.get("lead_id") else {
        "id": None, "name": "Jane Doe", "headline": "Head of Growth at Acme Analytics",
        "location": "London, United Kingdom", "profile_text": ""}
    template = body.get("template", "")
    max_chars = s["note_max_chars"] if body.get("kind", "note") == "note" else 1500
    if body.get("use_ai"):
        camp = {"id": None, "ideal_profile": body.get("ideal_profile", "")}
        try:
            r = ai.write_message(db, s, lead=lead, campaign=camp, kind="connection note" if max_chars < 400 else "follow-up 1",
                                 template=template, max_chars=max_chars)
        except (ai.AIUnavailable, ai.BudgetExhausted) as e:
            raise HTTPException(400, str(e))
        return {"text": fit_length(r["message"], max_chars), "skip": r["skip"], "skip_reason": r["skip_reason"],
                "cost": r["cost"], "lead": lead.get("name")}
    return {"text": fit_length(render(template, lead), max_chars), "skip": False, "lead": lead.get("name")}


# --- leads -------------------------------------------------------------------------------
@app.get("/api/leads")
def list_leads(campaign_id: int | None = None, status: str | None = None, q: str = "", limit: int = 500, reply: str = ""):
    return {"leads": db.leads(campaign_id, status or None, q, min(limit, 2000), reply), "statuses": LEAD_STATUSES}


@app.post("/api/leads/import")
def import_leads(body: dict = Body(...)):
    cid = int(body["campaign_id"])
    if not db.campaign(cid):
        raise HTTPException(404, "Campaign not found")
    added = dup = bad = 0
    for line in body.get("urls", "").splitlines():
        line = line.strip().strip(",")
        if not line:
            continue
        url = normalize_profile_url(line.split(",")[0])
        if not url:
            bad += 1
        elif db.add_lead(cid, url):
            added += 1
        else:
            dup += 1
    db.log("import", "ok", f"Imported {added} leads ({dup} duplicates, {bad} invalid)", campaign_id=cid)
    engine.wake()
    return {"added": added, "duplicates": dup, "invalid": bad}


@app.post("/api/leads/import-search")
def import_search(body: dict = Body(...)):
    cid = int(body["campaign_id"])
    if not db.campaign(cid):
        raise HTTPException(404, "Campaign not found")
    url = body.get("search_url", "").strip()
    pages = max(1, min(int(body.get("pages", 3)), 10))
    max_leads = max(1, min(int(body.get("max_leads", 50)), 250))

    def fn():
        try:
            with LinkedIn(db.settings()) as li:
                found = li.search_people(url, pages, max_leads)
        except (SessionInvalid, Challenge) as e:
            engine.set_session_status("challenge" if isinstance(e, Challenge) else "invalid", detail=str(e))
            raise
        added = 0
        for f in found:
            if db.add_lead(cid, f["profile_url"], f["name"], f["headline"], f.get("location", "")):
                added += 1
                if f.get("degree") == "1st":  # already a connection: no invite, straight to the opener
                    db.x("UPDATE leads SET status = 'connected', was_connected = 1, connected_at = ? "
                         "WHERE profile_url = ?", (datetime.now().isoformat(timespec="seconds"), f["profile_url"]))
        db.log("import", "ok", f"Search import: {len(found)} found, {added} new", campaign_id=cid)
        engine.wake()
        return {"found": len(found), "added": added}

    return run_job("import_search", fn)


SENIOR_ROLE = re.compile(r"\b(senior|sr\.?|manager|head|director|lead|principal|vp|vice president|chief|partner)\b", re.I)
OTHER_LANG = (r"German|Deutsch|French|Dutch|Italian|Spanish|Portuguese|Polish|Hungarian|Magyar|Romanian|Swedish|Danish|"
              r"Norwegian|Finnish|Nordic|DACH|Benelux")
# Postings written in another language: count very common words of that language.
FOREIGN_WORDS = {
    "German": re.compile(r"\b(und|wir|Sie|für|mit|bei|Erfahrung|Kenntnisse|Aufgaben)\b"),
    "Hungarian": re.compile(r"\b(és|vagy|munkatárs|tapasztalat|feladatok|nyelv)\b", re.I),
    "Polish": re.compile(r"\b(oraz|jest|doświadczenie|wymagania|obowiązki)\b", re.I),
    "French": re.compile(r"\b(nous|vous|avec|pour|expérience|vos)\b"),
}


def foreign_posting(text: str) -> str | None:
    for lang, rx in FOREIGN_WORDS.items():
        if len(rx.findall(text)) >= 8:
            return lang
    return None
NEEDS_LANG = re.compile(rf"(fluent|native|excellent|proficien\w*|business[- ]level|C1|C2|strong|very good)[^.\n]{{0,40}}\b({OTHER_LANG})\b"
                        rf"|\b({OTHER_LANG})\b[^.\n]{{0,25}}(required|must|mandatory|necessary|fluent|native|speaker|C1|C2)", re.I)


def posting_skip_reason(d: dict, skip_senior: bool = False, skip_other_languages: bool = False) -> str | None:
    """Why a job posting is left out of the import ("unreadable", "senior", "language"), or None to keep it.
    Senior roles and postings that need a language other than English are only dropped when asked."""
    if not d["title"]:
        return "unreadable"
    if skip_senior and SENIOR_ROLE.search(d["title"]):
        return "senior"
    if skip_other_languages and (re.search(rf"\b({OTHER_LANG})\b", d["title"], re.I) or NEEDS_LANG.search(d["description"])
                                 or foreign_posting(d["description"])):
        return "language"
    return None


@app.post("/api/leads/import-jobs")
def import_jobs(body: dict = Body(...)):
    """Open roles: read a LinkedIn Jobs search, open each posting, and add the person in
    "Meet the hiring team" as a lead carrying the role ({job_title}) for the messages.
    Optional: skip_senior and skip_other_languages (both off by default)."""
    cid = int(body["campaign_id"])
    if not db.campaign(cid):
        raise HTTPException(404, "Campaign not found")
    url = body.get("search_url", "").strip()
    max_jobs = max(1, min(int(body.get("max_jobs", 15)), 25))

    def fn():
        stats = {"postings": 0, "unreadable": 0, "senior": 0, "language": 0, "no_team": 0, "added": 0, "retargeted": 0, "known": 0}
        jobs = []
        try:
            with LinkedIn(db.settings()) as li:
                for jid in li.search_jobs(url, max_jobs):
                    time.sleep(random.uniform(5, 10))
                    d = li.job_details(jid)
                    stats["postings"] += 1
                    why = posting_skip_reason(d, bool(body.get("skip_senior")), bool(body.get("skip_other_languages")))
                    if why:
                        stats[why] += 1; continue
                    if not d["people"]:
                        stats["no_team"] += 1; continue
                    p = d["people"][0]
                    job = {"job_title": d["title"], "job_company": d["company"], "job_url": d["url"]}
                    action = "added"
                    if db.add_lead(cid, p["profile_url"], p["name"], p["headline"], d["location"], **job):
                        if p["degree"] == "1st":
                            db.x("UPDATE leads SET status = 'connected', was_connected = 1, connected_at = ? "
                                 "WHERE profile_url = ?", (datetime.now().isoformat(timespec="seconds"), p["profile_url"]))
                    else:
                        lead = db.one("SELECT id, status FROM leads WHERE profile_url = ?", (p["profile_url"],))
                        if lead and lead["status"] == "new":   # not contacted yet: the role-specific message wins
                            db.update_lead(lead["id"], campaign_id=cid, **job); action = "retargeted"
                        else:
                            action = "known"
                    stats[action] += 1
                    jobs.append({**job, "location": d["location"], "person": p["name"], "action": action})
        except (SessionInvalid, Challenge) as e:
            engine.set_session_status("challenge" if isinstance(e, Challenge) else "invalid", detail=str(e))
            raise
        except Exception as e:
            if not _rate_limited(e):
                raise
            until = Engine.next_window(db.settings(), datetime.now())
            db.kv_set("cooldown_until", until.isoformat(timespec="seconds"))
            db.log("system", "info", f"LinkedIn refused page loads during the jobs import; pausing until {until:%a %H:%M}.")
            stats["stopped"] = "rate limited"
        db.log("import", "ok", f"Jobs import: {stats['postings']} postings, {stats['added']} hiring-team leads added, "
                               f"{stats['retargeted']} re-targeted to the role", campaign_id=cid)
        engine.wake()
        return {**stats, "jobs": jobs}

    return run_job("import_jobs", fn)


@app.patch("/api/leads/{lid}")
def patch_lead(lid: int, body: dict = Body(...)):
    lead = db.lead(lid)
    if not lead:
        raise HTTPException(404, "Lead not found")
    action = body.get("action")
    if action == "skip":
        db.update_lead(lid, status="skipped", error="Skipped by you")
    elif action == "reset":
        db.update_lead(lid, status="new", attempts=0, error="", next_action_at=None, dry=0)
    elif action == "replied":
        db.update_lead(lid, status="replied", replied_at=datetime.now().isoformat(timespec="seconds"))
    elif action == "outcome":
        outcome = body.get("outcome") or ""
        if outcome and outcome not in replies.OUTCOMES:
            raise HTTPException(400, "Unknown reply outcome")
        db.update_lead(lid, reply_outcome=outcome, reply_by="you")
    else:
        raise HTTPException(400, "Unknown action")
    engine.wake()
    return db.lead(lid)


@app.delete("/api/leads/{lid}")
def delete_lead(lid: int):
    db.x("DELETE FROM leads WHERE id = ?", (lid,))
    return {"ok": True}


@app.post("/api/leads/reset-dry-run")
def reset_dry():
    n = engine.reset_dry_run()
    db.log("system", "info", f"Reset {n} dry-run leads to new")
    engine.wake()
    return {"reset": n}


# --- activity / autopilot -------------------------------------------------------------------
@app.get("/api/activity")
def activity(limit: int = 200, type: str | None = None):
    return db.activity(min(limit, 1000), type or None)


@app.get("/api/credits")
def credits():
    s = db.settings()
    return {**db.ai_spend(), "remaining_usd": max(0.0, ai.remaining_budget(db, s)),
            "available": ai.available(), "ledger": db.ai_ledger(50), "prices": config.MODEL_PRICES}


@app.post("/api/run-once")
def run_once():
    return run_job("run_once", lambda: engine.step(force=True))


@app.get("/api/meta")
def meta():
    return {"variables": VARIABLES, "models": list(config.MODEL_PRICES), "statuses": LEAD_STATUSES,
            "outcomes": replies.OUTCOMES}


# --- static dashboard ---------------------------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
