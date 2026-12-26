"""The outreach engine: decides the next action, runs it in the browser and
moves each lead through the pipeline.

    new ──invite──> invited ──(accepted, seen in connections)──> connected
                       │                                            │
                       └──(no answer after N days)──> stale         follow-up 1..n ──> messaged ──> done
                                                                    └──(they wrote back)──> replied

Autopilot runs one action at a time inside your working hours, waits a random
delay between actions and stops for the day when a limit is reached. A
security check or an expired session pauses autopilot until you fix it.
"""
import hashlib
import json
import logging
import random
import re
import sys
import threading
import traceback
from datetime import date, datetime, timedelta

from . import ai, config, replies
from .db import DB, now_iso
from .linkedin import Challenge, LinkedIn, SessionInvalid, load_session
from .targeting import classify
from .templating import (fit_length, lead_company, lead_language, location_language, mutual_count, pick_language, pick_variant, profile_slug, render, same_name,
                         thread_language)

log = logging.getLogger(__name__)

MESSAGE_MAX_CHARS = 1500
MAX_ATTEMPTS = 3


class Paused(Exception):
    """Autopilot was paused on purpose (budget, session, security check)."""


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts) if ts else None


def _rate_limited(e: Exception) -> bool:
    """LinkedIn answering page loads with an HTTP error (429/999) instead of a page:
    its rate limiting. Retrying the next lead right away only makes it worse."""
    msg = str(e)
    return any(s in msg for s in ("ERR_HTTP_RESPONSE_CODE_FAILURE", "Too Many Requests", " 429 ", "status 999"))


def _slug_name(slug: str) -> str:
    """"robin-middle-sample-0123ab456" -> "robin middle sample" (LinkedIn's id suffix dropped)."""
    from urllib.parse import unquote
    return " ".join(w for w in re.split(r"[-_]+", unquote(slug)) if w and not re.search(r"\d", w))


def on_do_not_contact(s: dict, lead: dict) -> bool:
    """The lead is on the do-not-contact list: same profile URL, or the same person's name
    (so they stay blocked if a search returns them under another URL form)."""
    slug = profile_slug(lead.get("profile_url") or "")
    name = lead.get("name") or ""
    for entry in s.get("do_not_contact") or []:
        entry = str(entry).strip()
        blocked = profile_slug(entry)
        if blocked and blocked == slug:
            return True
        who = _slug_name(blocked) if blocked else entry
        if name and len(who.split()) >= 2 and same_name(name, who):
            return True
    return False


def _hhmm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def own_texts(lead: dict) -> dict:
    """Texts written for this one person (they replace the campaign's templates)."""
    return json.loads(lead.get("own_texts") or "{}")


def sequence(lead: dict, camp: dict) -> list[dict]:
    """Messages this lead gets after connecting. People who were already connections
    get the campaign's opener instead of the first follow-up ("thanks for connecting")."""
    steps = camp["followups"]
    own = own_texts(lead)
    if own.get("followups"):
        delays = [f["delay_days"] for f in steps] or [0]
        steps = [{"delay_days": delays[min(i, len(delays) - 1)], "template": t} for i, t in enumerate(own["followups"])]
    if lead.get("was_connected") and own.get("opener"):
        return [{"delay_days": 0, "template": own["opener"]}] + steps[1:]
    if lead.get("was_connected") and camp.get("connected_message", "").strip():
        return [{"delay_days": 0, "template": camp["connected_message"]}] + steps[1:]
    return steps


WINDOWS = sys.platform == "win32"


def lock_file(path):
    """Take the "only one bot at a time" lock. Returns the open file (keep it open), or None if another copy has it.
    Windows has no fcntl, so it locks the first byte of the file with msvcrt instead."""
    f = None
    try:
        f = open(path, "a")
        if WINDOWS:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        if f:
            f.close()
        return None


class Engine:
    def __init__(self, db: DB, driver_factory=LinkedIn):
        self.db = db
        self.driver_factory = driver_factory
        self.status = {"state": "off", "message": "Autopilot is off", "next_run_at": None, "current": None}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock_file = None
        self.owns_worker = False
        self.next_run_at: datetime | None = None
        self._step_lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------------
    def start(self) -> None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._lock_file = lock_file(config.LOCK_PATH)
        self.owns_worker = self._lock_file is not None
        if not self.owns_worker:
            self._set("blocked", "Another copy of the bot is already running autopilot.")
            return
        self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self.next_run_at = None
        self._wake.set()

    def _set(self, state: str, message: str, current: str | None = None) -> None:
        self.status = {"state": state, "message": message, "current": current,
                       "next_run_at": now_iso(self.next_run_at) if self.next_run_at else None}

    # -- session state -------------------------------------------------------------
    def session_status(self) -> dict:
        st = self.db.kv_get("session_status", {"state": "unknown"})
        if not load_session():
            st = {"state": "missing"}
        return st

    def set_session_status(self, state: str, **extra) -> None:
        self.db.kv_set("session_status", {"state": state, "checked_at": now_iso(), **extra})

    # -- limits & schedule ----------------------------------------------------------
    def usage(self) -> dict:
        now = datetime.now()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return {
            "invites_today": self.db.count_actions("invite", day),
            "invites_week": self.db.count_actions("invite", now - timedelta(days=7)),
            "messages_today": self.db.count_actions("message", day),
            "views_today": self.db.count_actions("view", day),
        }

    def capacity(self, s: dict) -> dict:
        u, lim = self.usage(), s["limits"]
        views_left = lim["profile_views_per_day"] - u["views_today"]
        return {
            "invites": max(0, min(lim["invites_per_day"] - u["invites_today"],
                                  lim["invites_per_week"] - u["invites_week"], views_left)),
            "messages": max(0, min(lim["messages_per_day"] - u["messages_today"], views_left)),
        }

    @staticmethod
    def in_schedule(s: dict, now: datetime) -> bool:
        sch = s["schedule"]
        if now.weekday() not in sch["days"]:
            return False
        start, end = _hhmm(sch["start"]), _hhmm(sch["end"])
        return start <= (now.hour, now.minute) < end

    @staticmethod
    def next_window(s: dict, now: datetime) -> datetime | None:
        sch = s["schedule"]
        if not sch["days"]:
            return None
        h, m = _hhmm(sch["start"])
        for i in range(8):
            d = (now + timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
            if d.weekday() in sch["days"] and d > now:
                return d
        return None

    # -- planning -----------------------------------------------------------------
    def due_followups(self, now: datetime) -> list[tuple[dict, dict, int]]:
        rows = self.db.q(
            "SELECT l.* FROM leads l JOIN campaigns c ON c.id = l.campaign_id "
            "WHERE c.status = 'active' AND l.status IN ('connected', 'messaged') "
            "AND (l.next_action_at IS NULL OR l.next_action_at <= ?) ORDER BY l.connected_at",
            (now_iso(now),),
        )
        due, campaigns = [], {}
        for lead in rows:
            camp = campaigns.setdefault(lead["campaign_id"], self.db.campaign(lead["campaign_id"]))
            steps = sequence(lead, camp)
            i = lead["step"]
            if i >= len(steps):
                continue
            base = _parse(lead["last_message_at"] if i > 0 else lead["connected_at"])
            if base and base + timedelta(days=steps[i]["delay_days"]) <= now:
                due.append((lead, camp, i))
        return due

    def mark_stale(self, s: dict, now: datetime) -> None:
        cutoff = now_iso(now - timedelta(days=s["stale_after_days"]))
        for lead in self.db.q("SELECT id, campaign_id FROM leads WHERE status = 'invited' AND invited_at < ?", (cutoff,)):
            self.db.update_lead(lead["id"], status="stale")
            self.db.log("system", "info", "Invitation not accepted in time; marked stale", lead["id"], lead["campaign_id"])

    def next_job(self, s: dict, now: datetime) -> dict | None:
        self.mark_stale(s, now)
        self._skip_do_not_contact(s)
        cap = self.capacity(s)

        last_inbox = _parse(self.db.kv_get("last_inbox_sync"))
        has_new = self.db.one("SELECT 1 x FROM leads l JOIN campaigns c ON c.id = l.campaign_id "
                              "WHERE c.status = 'active' AND l.status = 'new'")
        if has_new and (not last_inbox or now - last_inbox >= timedelta(hours=6)):
            return {"type": "inbox", "label": "Read your inbox so nobody gets messaged twice"}

        last_sync = _parse(self.db.kv_get("last_sync"))
        has_invited = self.db.one("SELECT 1 x FROM leads WHERE status = 'invited' AND dry = 0")
        if has_invited and (not last_sync or now - last_sync >= timedelta(hours=s["connection_sync_hours"])):
            return {"type": "sync", "label": "Check which invitations were accepted and who replied"}

        if self.is_rest_day(s, now.date()):
            return None   # a quiet day: only the inbox and acceptance checks above run

        if self.withdraw_due(s, now):
            return {"type": "withdraw", "label": "Withdraw invitations nobody answered"}

        if cap["messages"] > 0:
            due = [d for d in self.due_followups(now) if not self._company_hold(s, d[0], now)]
            if due:
                lead, camp, i = due[0]
                return {"type": "message", "lead": lead, "campaign": camp, "step": i,
                        "label": f"Send follow-up {i + 1} to {lead['name'] or lead['profile_url']}"}

        paused_until = _parse(self.db.kv_get("invites_paused_until"))
        if cap["invites"] > 0 and not (paused_until and now < paused_until) and not self._acceptance_brake(s, now):
            cap_abroad = s.get("invites_outside_cz_sk_per_day")          # None = no cap
            abroad_left = 1 if cap_abroad is None else cap_abroad - self._invites_abroad_today(now)
            self._skip_outside_it(s)
            lead = None
            for cand in self.db.q(
                "SELECT l.* FROM leads l JOIN campaigns c ON c.id = l.campaign_id "
                "WHERE c.status = 'active' AND l.status = 'new' "
                "AND (l.next_action_at IS NULL OR l.next_action_at <= ?) "
                # people you picked yourself first, then job postings (they go stale), then IT leads
                "ORDER BY c.handpicked DESC, (l.job_url = ''), (l.fit <> 'it'), l.id LIMIT 60",
                (now_iso(now),),
            ):
                if location_language(cand.get("location", "")) != "sk" and abroad_left <= 0 \
                        and not (self.db.campaign(cand["campaign_id"]) or {}).get("handpicked"):
                    continue          # today's few invitations outside Slovakia/Czechia are used up
                if not self._company_hold(s, cand, now):
                    lead = cand
                    break
            if lead:
                return {"type": "invite", "lead": lead, "campaign": self.db.campaign(lead["campaign_id"]),
                        "label": f"Visit and invite {lead['name'] or lead['profile_url']}"}
        return None

    # -- execution ------------------------------------------------------------------
    def step(self, force: bool = False) -> dict:
        """Run the next action now. force=True ignores working hours (not limits)."""
        if not self._step_lock.acquire(blocking=False):
            return {"ran": False, "reason": "An action is already running."}
        try:
            s = self.db.settings()
            now = datetime.now()
            if self.session_status()["state"] in ("missing", "invalid", "challenge"):
                return {"ran": False, "reason": "LinkedIn session needs attention (see Session)."}
            if not force and not self.in_schedule(s, now):
                return {"ran": False, "reason": "Outside working hours."}
            cool = _parse(self.db.kv_get("cooldown_until"))
            if cool and now < cool:
                return {"ran": False, "reason": f"Cooling down: LinkedIn refused page loads, so all activity "
                                                f"waits until {cool:%a %H:%M}."}
            job = self.next_job(s, now)
            if not job:
                if self.is_rest_day(s, now.date()):
                    return {"ran": False, "reason": "Rest day: no invitations or messages today, only checking replies."}
                return {"ran": False, "reason": "Nothing due: no new leads, no follow-ups due, or today's limits reached."}
            self._set("running", job["label"], current=job["label"])
            try:
                result = self.run_job(job, s)
            except (SessionInvalid, Challenge) as e:
                state = "challenge" if isinstance(e, Challenge) else "invalid"
                self.set_session_status(state, detail=str(e))
                self.pause(str(e))
                return {"ran": True, "ok": False, "label": job["label"], "result": str(e)}
            except Paused as e:
                return {"ran": True, "ok": False, "label": job["label"], "result": str(e)}
            except Exception as e:
                if not _rate_limited(e):
                    raise
                until = self.next_window(s, datetime.now()) or datetime.now() + timedelta(hours=12)
                self.db.kv_set("cooldown_until", now_iso(until))
                self.db.log("system", "info", f"LinkedIn refused page loads ({str(e).splitlines()[0][:120]}). "
                                              f"Pausing all activity until {until:%a %H:%M} to let it cool down.")
                return {"ran": True, "ok": False, "label": job["label"], "result": f"rate limited; paused until {until:%a %H:%M}"}
            return {"ran": True, "ok": True, "label": job["label"], "result": result}
        finally:
            if self.status["state"] == "running":
                self._set("idle", "Last action finished")
            self._step_lock.release()

    def pause(self, reason: str) -> None:
        self.db.update_settings({"autopilot": False})
        self.db.log("system", "info", f"Autopilot paused: {reason}")
        self._set("off", f"Paused: {reason}")

    def run_job(self, job: dict, s: dict) -> str:
        if job["type"] == "sync":
            return self._sync(s)
        if job["type"] == "inbox":
            return self._inbox(s)
        if job["type"] == "withdraw":
            return self._withdraw(s)
        lead = job["lead"]
        try:
            if job["type"] == "invite":
                return self._invite(s, lead, job["campaign"])
            return self._message(s, lead, job["campaign"], job["step"])
        except (SessionInvalid, Challenge, Paused):
            raise
        except Exception as e:  # layout change, timeout, browser crash...
            if _rate_limited(e):
                raise  # not this lead's fault: step() cools the whole bot down instead
            log.warning("job failed: %s\n%s", e, traceback.format_exc())
            self._fail(lead, f"{type(e).__name__}: {e}")
            return f"failed: {e}"

    def _fail(self, lead: dict, error: str, permanent: bool = False) -> None:
        attempts = lead["attempts"] + 1
        if permanent or attempts >= MAX_ATTEMPTS:
            self.db.update_lead(lead["id"], status="failed", attempts=attempts, error=error[:500])
        else:
            self.db.update_lead(lead["id"], attempts=attempts, error=error[:500],
                                next_action_at=now_iso(datetime.now() + timedelta(hours=2)))
        self.db.log("system", "fail", error, lead["id"], lead["campaign_id"])

    def compose(self, s: dict, lead: dict, camp: dict, kind: str, template: str,
                max_chars: int, history: list[str] | None = None) -> tuple[str, str | None]:
        """Returns (text, skip_reason). Uses Claude when the campaign asks for it
        and credits remain; otherwise the plain template."""
        lang = lead.get("lang") or lead_language(lead)   # a fixed language keeps a thread in one language
        template = pick_variant(pick_language(template, lang), lead.get("id") or 0)
        own = own_texts(lead)
        hand_written = bool(own.get("note")) if kind == "connection note" else bool(own.get("followups") or own.get("opener"))
        if camp["use_ai"] and ai.available() and not hand_written:   # a text written for this person is never rewritten
            try:
                r = ai.write_message(self.db, s, lead=lead, campaign=camp, kind=kind,
                                     template=template, max_chars=max_chars, history=history)
                self.db.log("ai", "ok", f"{kind}: ${r['cost']:.4f}", lead["id"], camp["id"])
                if r["skip"]:
                    return "", r["skip_reason"] or "AI: not a fit"
                return fit_length(r["message"], max_chars), None
            except ai.BudgetExhausted as e:
                if s["ai"]["on_exhausted"] == "pause":
                    self.pause("AI credit budget used up")
                    raise Paused(str(e))
                self.db.log("ai", "skip", "Credits used up; using the plain template", lead["id"], camp["id"])
            except ai.AIUnavailable as e:
                self.db.log("ai", "fail" if ai.available() else "skip", f"{e}; using the plain template",
                            lead["id"], camp["id"])
        if not template.strip():
            return "", None
        return fit_length(render(template, lead), max_chars), None

    def _profile_update(self, lead: dict, info: dict) -> dict:
        fields = {k: info[k] for k in ("name", "headline", "location", "degree") if info.get(k)}
        fields["profile_text"] = info.get("text", "")
        merged = {**lead, **fields}
        fields["fit"], fields["fit_why"] = classify(merged.get("headline", ""), fields["profile_text"],
                                                    lead.get("job_title", ""), lead.get("job_company", ""))
        self.db.update_lead(lead["id"], **fields)
        return {**lead, **fields}

    def _skip_outside_it(self, s: dict) -> None:
        """Queued leads whose headline already shows they're outside IT (retail, pharma...)."""
        if not s.get("targeting", {}).get("it_only"):
            return
        for lead in self.db.q("SELECT l.id, l.campaign_id, l.fit_why FROM leads l JOIN campaigns c ON c.id = l.campaign_id "
                              "WHERE l.status = 'new' AND l.fit = 'not_it' AND c.handpicked = 0"):
            self._skip_not_it(lead)

    def _skip_not_it(self, lead: dict) -> None:
        reason = f"Not in IT/tech ({lead.get('fit_why') or 'profile'})"
        self.db.update_lead(lead["id"], status="skipped", error=reason)
        self.db.log("invite", "skip", reason, lead["id"], lead["campaign_id"])

    def _skip_do_not_contact(self, s: dict) -> None:
        """Leads still in a sequence whose URL or name is on the do-not-contact list."""
        if not s.get("do_not_contact"):
            return
        for lead in self.db.q("SELECT id, campaign_id, profile_url, name FROM leads "
                              "WHERE status IN ('new', 'invited', 'connected', 'messaged')"):
            if on_do_not_contact(s, lead):
                self._skip_blocked(lead)

    def _company_hold(self, s: dict, lead: dict, now: datetime) -> bool:
        """One person per company at a time. True (and the lead is put back) when a colleague
        replied, or the bot wrote to a colleague less than company_gap_days ago."""
        gap = s.get("company_gap_days", 7)
        company = gap and lead_company(lead)
        if not company:
            return False
        last, who = None, ""
        for c in self.db.q("SELECT id, name, status, headline, profile_text, job_company, invited_at, last_message_at "
                           "FROM leads WHERE id != ? AND dry = 0 AND (invited_at IS NOT NULL OR last_message_at IS NOT NULL "
                           "OR status = 'replied')", (lead["id"],)):
            if lead_company(c) != company:
                continue
            if c["status"] == "replied":
                reason = f"A colleague at the same company already replied ({c['name']}); the bot leaves that company to that conversation"
                self.db.update_lead(lead["id"], status="skipped" if lead["status"] == "new" else "done", error=reason)
                self.db.log("message" if lead["status"] != "new" else "invite", "skip", reason, lead["id"], lead["campaign_id"])
                return True
            t = max(x for x in (c["invited_at"], c["last_message_at"]) if x)
            if not last or t > last:
                last, who = t, c["name"]
        if last and _parse(last) + timedelta(days=gap) > now:
            until = _parse(last) + timedelta(days=gap)
            if lead.get("next_action_at") != now_iso(until):
                self.db.update_lead(lead["id"], next_action_at=now_iso(until),
                                    error=f"Waiting until {until:%d %b}: the bot wrote to a colleague ({who}) on {_parse(last):%d %b}")
            return True
        return False

    def _invites_abroad_today(self, now: datetime) -> int:
        rows = self.db.q("SELECT l.location FROM actions a JOIN leads l ON l.id = a.lead_id WHERE a.type = 'invite' "
                         "AND a.status = 'ok' AND a.ts >= ?", (now.replace(hour=0, minute=0, second=0).isoformat(timespec="seconds"),))
        return sum(1 for r in rows if location_language(r["location"]) != "sk")

    def _acceptance_brake(self, s: dict, now: datetime) -> bool:
        """Pause invitations for 3 days when too few of the last invitations were accepted:
        a low acceptance rate is the clearest sign LinkedIn uses to restrict an account."""
        b = s.get("acceptance_brake") or {}
        if not b.get("min_rate"):
            return False
        until = _parse(self.db.kv_get("brake_until"))
        if until and now < until:
            return True
        since = self.db.kv_get("brake_since") or "2000-01-01"     # judge only invitations sent under the current targeting
        rows = self.db.q("SELECT connected_at, status FROM leads WHERE invited_at IS NOT NULL AND was_connected = 0 AND dry = 0 "
                         "AND invited_at <= ? AND invited_at >= ? ORDER BY invited_at DESC LIMIT ?",
                         (now_iso(now - timedelta(days=b.get("after_days", 7))), since, b.get("last", 50)))
        if len(rows) < b.get("last", 50):
            return False
        rate = sum(1 for r in rows if r["connected_at"] or r["status"] in ("connected", "messaged", "replied", "done")) / len(rows)
        if rate >= b["min_rate"]:
            return False
        until = now + timedelta(days=3)
        self.db.kv_set("brake_until", now_iso(until))
        self.db.log("system", "info", f"Only {rate:.0%} of the last {len(rows)} invitations were accepted (below {b['min_rate']:.0%}). "
                                      f"New invitations paused until {until:%a %d %b}; messages continue. Better-fitting leads raise this.")
        return True

    def _skip_blocked(self, lead: dict) -> None:
        reason = "On your do-not-contact list"
        self.db.update_lead(lead["id"], status="skipped", error=reason)
        self.db.log("system", "info", f"{reason}: {lead.get('name') or lead.get('profile_url')} will not be contacted",
                    lead["id"], lead["campaign_id"])

    def _outside_it(self, s: dict, lead: dict) -> bool:
        """Only before the first contact: people already in a conversation keep it."""
        if (self.db.campaign(lead["campaign_id"]) or {}).get("handpicked"):
            return False
        untouched = not lead.get("note_sent") and not json.loads(lead.get("messages") or "[]")
        return bool(s.get("targeting", {}).get("it_only")) and untouched and lead.get("fit") == "not_it"

    def _invite(self, s: dict, lead: dict, camp: dict) -> str:
        dry = s["dry_run"]
        if on_do_not_contact(s, lead):
            self._skip_blocked(lead)
            return "skipped: do-not-contact list"
        with self.driver_factory(s) as li:
            info = li.open_profile(lead["profile_url"])
            self.db.log("view", "ok", info.get("headline", "")[:200], lead["id"], camp["id"])
            lead = self._profile_update(lead, info)
            if self._company_hold(s, lead, datetime.now()):   # the employer may only show on the profile
                return "held: a colleague was contacted recently"
            mutual = mutual_count(info.get("text", ""))
            if mutual is not None and mutual < s.get("min_mutual_connections", 1) and not camp.get("handpicked") \
                    and info.get("degree") != "1st":
                reason = "Too few mutual connections (setting: min_mutual_connections)"
                self.db.update_lead(lead["id"], status="skipped", error=reason)
                self.db.log("invite", "skip", reason, lead["id"], camp["id"])
                return "skipped: no mutual connections"
            if on_do_not_contact(s, lead):          # the profile's real name may only show now
                self._skip_blocked(lead)
                return "skipped: do-not-contact list"
            if self._outside_it(s, lead):
                self._skip_not_it(lead)
                return "skipped: not in IT/tech"

            if info["degree"] == "1st":
                self.db.update_lead(lead["id"], status="connected", connected_at=now_iso(), error="", was_connected=1)
                self.db.log("invite", "skip", "Already connected", lead["id"], camp["id"])
                return "already connected"
            if info["pending"]:
                self.db.update_lead(lead["id"], status="invited", invited_at=lead["invited_at"] or now_iso(), error="")
                self.db.log("invite", "skip", "Invitation already pending", lead["id"], camp["id"])
                return "already pending"

            if any(same_name(lead["name"], x) for x in (self.db.kv_get("inbox_names") or [])):
                self._skip_existing_conversation(lead)
                return "already in your inbox"
            note, skip = self.compose(s, lead, camp, "connection note", own_texts(lead).get("note") or camp["connect_note"],
                                      s["note_max_chars"])
            if skip:
                self.db.update_lead(lead["id"], status="skipped", error=skip)
                self.db.log("invite", "skip", skip, lead["id"], camp["id"])
                return f"skipped: {skip}"

            result = li.send_invite(note or None, camp["note_fallback"], dry)

        if result in ("sent", "sent_without_note", "dry"):
            self.db.update_lead(lead["id"], status="invited", invited_at=now_iso(), note_sent=note if result != "sent_without_note" else "",
                                error="", dry=int(result == "dry"), lang=(thread_language(own_texts(lead).get("note") or camp["connect_note"], lead.get("lang") or lead_language(lead), note)
                                      if note and result != "sent_without_note" else lead.get("lang") or ""))
            detail = {"sent": "Invitation sent", "sent_without_note": "Note quota used up; sent without a note",
                      "dry": "Dry run: would send"}[result]
            self.db.log("invite", "dry" if result == "dry" else "ok", f"{detail}. {note}".strip(), lead["id"], camp["id"])
            return detail
        if result == "limit":
            until = datetime.now() + timedelta(days=3)
            self.db.kv_set("invites_paused_until", now_iso(until))
            self.db.log("system", "info", f"LinkedIn says the invitation limit is reached; invitations paused until "
                                          f"{until:%a %d %b %H:%M}. Messages continue.", lead["id"], camp["id"])
            return "LinkedIn invitation limit reached"
        if result == "pending":
            self.db.update_lead(lead["id"], status="invited", invited_at=lead["invited_at"] or now_iso(), error="")
            self.db.log("invite", "skip", "Invitation already pending", lead["id"], camp["id"])
            return "already pending"
        if result in ("no_connect", "email_required", "note_limit"):
            reason = {"no_connect": "Not open to connection requests (their profile only offers Follow)",
                      "email_required": "LinkedIn asks for their email address",
                      "note_limit": "Note quota used up and sending without a note is off"}[result]
            if result == "note_limit":
                self.db.update_lead(lead["id"], next_action_at=now_iso(datetime.now() + timedelta(days=1)), error=reason)
                self.db.log("invite", "skip", reason, lead["id"], camp["id"])
            else:
                self.db.update_lead(lead["id"], status="skipped", error=reason)
                self.db.log("invite", "skip", reason, lead["id"], camp["id"])
            return reason
        self._fail(lead, "Invitation dialog did not behave as expected")
        return "failed"

    def _message(self, s: dict, lead: dict, camp: dict, i: int) -> str:
        dry = s["dry_run"]
        history = ([lead["note_sent"]] if lead["note_sent"] else []) + json.loads(lead["messages"] or "[]")
        if on_do_not_contact(s, lead):
            self._skip_blocked(lead)
            return "skipped: do-not-contact list"
        with self.driver_factory(s) as li:
            info = li.open_profile(lead["profile_url"])
            self.db.log("view", "ok", info.get("headline", "")[:200], lead["id"], camp["id"])
            lead = self._profile_update(lead, info)
            if on_do_not_contact(s, lead):
                self._skip_blocked(lead)
                return "skipped: do-not-contact list"
            if self._outside_it(s, lead):
                self._skip_not_it(lead)
                return "skipped: not in IT/tech"
            if info["degree"] and info["degree"] != "1st":
                self._fail(lead, "No longer a 1st-degree connection", permanent=True)
                return "not connected"
            steps = sequence(lead, camp)
            kind = "first message to an existing connection" if lead.get("was_connected") and i == 0 \
                and camp.get("connected_message", "").strip() else f"follow-up {i + 1}"
            text, skip = self.compose(s, lead, camp, kind, steps[i]["template"], MESSAGE_MAX_CHARS, history)
            if skip or not text:
                self.db.update_lead(lead["id"], status="done", error=skip or "Empty message")
                self.db.log("message", "skip", skip or "Empty message", lead["id"], camp["id"])
                return "skipped"
            sent_before = bool(json.loads(lead["messages"] or "[]")) and not lead["dry"]
            # What this bot itself has put in the conversation; anything else from you means
            # you already reached out personally, so it won't message them a second time.
            known = [] if lead["dry"] else ([lead["note_sent"]] if lead["note_sent"] else []) + \
                json.loads(lead["messages"] or "[]")
            result = li.send_message(text, dry, expect_history=sent_before, known_texts=known)

        if result == "manual_history":
            reason = "You've already messaged them yourself; the bot won't send a second message"
            self.db.update_lead(lead["id"], status="skipped", error=reason)
            self.db.log("message", "skip", reason, lead["id"], camp["id"])
            return "already messaged by you"
        if result == "replied" and i == 0 and lead.get("was_connected") and not json.loads(lead["messages"] or "[]"):
            # An existing connection who has written to you before: a real conversation,
            # not a reply to this campaign. Leave it to you.
            reason = "You already have a conversation with them; write to them yourself"
            self.db.update_lead(lead["id"], status="skipped", error=reason)
            self.db.log("message", "skip", reason, lead["id"], camp["id"])
            return "existing conversation"
        if result == "replied":
            text = getattr(li, "reply_text", "")
            self.db.update_lead(lead["id"], status="replied", replied_at=now_iso(), error="", reply_text=text,
                                **({} if lead["reply_outcome"] else {"reply_outcome": replies.guess(text), "reply_by": "auto"}))
            self.db.log("message", "info", "They replied; sequence stopped", lead["id"], camp["id"])
            return "replied"
        if result == "already_sent":
            self.db.log("message", "info", "Already in the conversation from an earlier run; not sent again",
                        lead["id"], camp["id"])
            result = "sent"
        if result in ("sent", "dry"):
            sent = json.loads(lead["messages"] or "[]") + [text]
            last = i + 1 >= len(sequence(lead, camp))
            self.db.update_lead(lead["id"], status="done" if last else "messaged", step=i + 1,
                                last_message_at=now_iso(), messages=json.dumps(sent), error="",
                                dry=int(lead["dry"] or result == "dry"), lang=thread_language(steps[i]["template"], lead.get("lang") or lead_language(lead), text))
            self.db.log("message", "dry" if result == "dry" else "ok",
                        ("Dry run: would send. " if result == "dry" else "") + text, lead["id"], camp["id"])
            return "sent" if result == "sent" else "dry run"
        self._fail(lead, {"no_message": "Could not open the message box",
                          "unreadable": "Couldn't tell from the conversation whether they replied, so nothing was sent"}
                   .get(result, "Message was not sent"))
        return "failed"

    def _sync(self, s: dict) -> str:
        with self.driver_factory(s) as li:
            slugs = li.recent_connections()
            threads = li.inbox_threads()
            self._read_answered(li, threads)
        self.db.kv_set("last_sync", now_iso())
        n = 0
        for lead in self.db.q("SELECT id, campaign_id, profile_url FROM leads WHERE status = 'invited' AND dry = 0"):
            if (profile_slug(lead["profile_url"]) or "") in slugs:
                self.db.update_lead(lead["id"], status="connected", connected_at=now_iso())
                self.db.log("sync", "ok", "Invitation accepted", lead["id"], lead["campaign_id"])
                n += 1
        n += self._accepted_from_inbox(threads)
        self.db.log("sync", "ok", f"Checked {len(slugs)} recent connections; {n} new acceptances")
        r = self._mark_replies(threads)
        return f"{n} new acceptances, {r} new replies"

    # A lead the bot has written to. Someone it hasn't contacted can still have an old
    # conversation with you, and that is not a reply to a campaign.
    _CONTACTED = ("dry = 0 AND name != '' AND (messages NOT IN ('', '[]') OR (was_connected = 0 AND invited_at IS NOT NULL)) "
                  "AND status IN ('invited', 'connected', 'messaged', 'done', 'stale')")

    @staticmethod
    def _sent_by_bot(lead: dict, preview: str) -> bool:
        start = LinkedIn._norm(re.sub(r"^You:\s*", "", preview or ""))[:40]
        known = [LinkedIn._norm(k) for k in [lead["note_sent"], *json.loads(lead["messages"] or "[]")] if k]
        return bool(start) and any(k.startswith(start) for k in known)

    def _read_answered(self, li, threads: list[dict], limit: int = 6) -> None:
        """You may have answered a reply before the bot saw it, so the newest message is yours.
        Open those few conversations and note what the lead wrote (thread["theirs"])."""
        leads = self.db.q(f"SELECT name, note_sent, messages FROM leads WHERE {self._CONTACTED}")
        for t in threads:
            if limit <= 0:
                return
            lead = t["from_me"] and next((x for x in leads if same_name(x["name"], t["name"])), None)
            if lead and t.get("preview") and not self._sent_by_bot(lead, t["preview"]):
                t["theirs"] = li.their_messages(t["name"]) or []
                limit -= 1

    def _accepted_from_inbox(self, threads: list[dict]) -> int:
        """An accepted invitation turns its note into a conversation, so a thread whose newest
        message is our note means they accepted, even when they've dropped off the first page
        of recent connections."""
        n = 0
        for lead in self.db.q("SELECT * FROM leads WHERE status = 'invited' AND dry = 0 AND name != '' AND note_sent != ''"):
            if any(t["from_me"] and same_name(lead["name"], t["name"]) and self._sent_by_bot(lead, t.get("preview", ""))
                   for t in threads):
                self.db.update_lead(lead["id"], status="connected", connected_at=now_iso())
                self.db.log("sync", "ok", "Invitation accepted (your note is now a conversation)",
                            lead["id"], lead["campaign_id"])
                n += 1
        return n

    def _mark_replies(self, threads: list[dict]) -> int:
        """Stop the sequence for anyone who wrote back, so a reply shows up within the hour
        instead of when the next follow-up comes due. Also catches replies that arrive after
        the last follow-up."""
        wrote = {}
        for t in threads:
            if not t["from_me"]:
                # previews start with the sender's first name: "Anna: Hi Sam"
                wrote[t["name"]] = re.sub(r"^[^:]{1,40}:\s*", "", t.get("preview", ""))
            elif t.get("theirs"):
                wrote[t["name"]] = "\n".join(t["theirs"])
        if not wrote:
            return 0
        n = 0
        for lead in self.db.q(f"SELECT * FROM leads WHERE {self._CONTACTED}"):
            name = next((x for x in wrote if same_name(lead["name"], x)), None)
            if not name:
                continue
            text = wrote[name][:4000]
            self.db.update_lead(lead["id"], status="replied", replied_at=now_iso(), reply_text=text,
                                connected_at=lead["connected_at"] or now_iso(),
                                **({} if lead["reply_outcome"] else {"reply_outcome": replies.guess(text), "reply_by": "auto"}))
            self.db.log("message", "info", "They replied; follow-ups stopped", lead["id"], lead["campaign_id"])
            n += 1
        return n

    # -- housekeeping: rest days and withdrawing old invitations -------------------------------
    def is_rest_day(self, s: dict, day: date) -> bool:
        """One random working day every `rest_days.every_weeks` weeks. Random but fixed: the
        same day comes out every time it is checked, and it can't be guessed from the date."""
        every = (s.get("rest_days") or {}).get("every_weeks") or 0
        days = sorted(d for d in s["schedule"]["days"] if d < 5) or sorted(s["schedule"]["days"])
        if not every or not days or day.weekday() not in days:
            return False
        salt = self.db.kv_get("rest_salt")
        if salt is None:
            salt = random.randint(0, 10**9)
            self.db.kv_set("rest_salt", salt)
        year, week, _ = day.isocalendar()
        if (week + salt) % every:
            return False
        h = int(hashlib.sha256(f"{salt}-{year}-{week}".encode()).hexdigest(), 16)
        return day.weekday() == days[h % len(days)]

    def next_rest_day(self, s: dict, start: date) -> date | None:
        for i in range(7 * max(1, (s.get("rest_days") or {}).get("every_weeks") or 1) + 7):
            d = start + timedelta(days=i)
            if self.is_rest_day(s, d):
                return d
        return None

    def withdraw_due(self, s: dict, now: datetime) -> bool:
        """Every `every_days` a withdrawal round starts; it continues one batch per working day
        until no invitation older than `older_than_days` is left."""
        w = s.get("withdraw") or {}
        if not w.get("every_days"):
            return False
        if self.db.kv_get("withdraw_last_run") == now.date().isoformat():
            return False
        start = _parse(self.db.kv_get("withdraw_round_start"))
        if start is None or now - start >= timedelta(days=w["every_days"]):
            return True
        return not self.db.kv_get("withdraw_round_done", False)

    def next_withdraw(self, s: dict, now: datetime) -> date | None:
        w = s.get("withdraw") or {}
        if not w.get("every_days"):
            return None
        start = _parse(self.db.kv_get("withdraw_round_start"))
        if start and self.db.kv_get("withdraw_round_done", False):
            t = max(now, start + timedelta(days=w["every_days"]))
        elif self.db.kv_get("withdraw_last_run") == now.date().isoformat():
            t = now + timedelta(days=1)
        else:
            t = now
        # the first working moment from then on that isn't a rest day
        for _ in range(21):
            if not self.in_schedule(s, t):
                t = self.next_window(s, t) or t
            if not self.is_rest_day(s, t.date()):
                return t.date()
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
        return t.date()

    def _withdraw(self, s: dict) -> str:
        w, now = s["withdraw"], datetime.now()
        start = _parse(self.db.kv_get("withdraw_round_start"))
        if start is None or now - start >= timedelta(days=w["every_days"]):
            self.db.kv_set("withdraw_round_start", now_iso(now))
            self.db.kv_set("withdraw_round_done", False)
        # only invitations this bot sent; the ones you sent by hand are yours to manage
        own = {profile_slug(x["profile_url"]) for x in self.db.q(
            "SELECT profile_url FROM leads WHERE status IN ('invited', 'stale') AND dry = 0 AND invited_at IS NOT NULL")}
        with self.driver_factory(s) as li:
            done, left = li.withdraw_old_invitations(w["older_than_days"], w["per_day"], s["dry_run"], only=own)
        self.db.kv_set("withdraw_last_run", now.date().isoformat())
        if left is None:   # the page showed no invitations: truly none, or LinkedIn didn't load the list
            waiting = self.db.one("SELECT 1 x FROM leads WHERE status = 'invited' AND dry = 0 AND invited_at <= ?",
                                  (now_iso(now - timedelta(days=w["older_than_days"])),))
            if waiting:
                self.db.log("system", "fail", "Could not read the list of sent invitations; trying again on the next working day")
                return "could not read the sent invitations; trying again tomorrow"
            left = 0
        self.db.kv_set("withdraw_round_done", left == 0)
        if s["dry_run"]:
            self.db.log("system", "dry", f"Dry run: would withdraw {len(done)} invitations older than {w['older_than_days']} days")
            return f"dry run: {len(done)} would be withdrawn"
        invited = self.db.q("SELECT id, campaign_id, profile_url, status FROM leads WHERE status = 'invited'")
        for r in done:
            slug = profile_slug(r.get("url", ""))
            lead = next((x for x in invited if slug and profile_slug(x["profile_url"]) == slug), None)
            if lead:
                self.db.update_lead(lead["id"], status="stale",
                                    error=f"Invitation withdrawn after {int(r['days'] or 0)} days without an answer")
        self.db.log("system", "info", f"Withdrew {len(done)} invitations nobody answered (sent {w['older_than_days']}+ days ago)"
                    + (f"; {left} more on the next working day" if left else ""))
        return f"{len(done)} withdrawn" + (f", {left} left for tomorrow" if left else "")

    def _inbox(self, s: dict) -> str:
        with self.driver_factory(s) as li:
            names = li.inbox_names()
        self.db.kv_set("last_inbox_sync", now_iso())
        if names:
            self.db.kv_set("inbox_names", names)
        n = 0
        for lead in self.db.q("SELECT id, campaign_id, name FROM leads WHERE status = 'new' AND name != ''"):
            if any(same_name(lead["name"], x) for x in names):
                self._skip_existing_conversation(lead)
                n += 1
        self.db.log("sync", "ok", f"Read {len(names)} conversations in your inbox; {n} queued leads already in it")
        return f"{n} queued leads already in your inbox"

    def _skip_existing_conversation(self, lead: dict) -> None:
        reason = "You already have a conversation with them in LinkedIn messages; write to them yourself"
        self.db.update_lead(lead["id"], status="skipped", error=reason)
        self.db.log("invite", "skip", reason, lead["id"], lead["campaign_id"])

    def reset_dry_run(self) -> int:
        rows = self.db.q("SELECT id FROM leads WHERE dry = 1")
        for r in rows:
            self.db.update_lead(r["id"], status="new", dry=0, step=0, messages="[]", note_sent="",
                                invited_at=None, last_message_at=None, next_action_at=None, attempts=0, error="")
        return len(rows)

    # -- autopilot loop ------------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = 60.0
            try:
                wait = self._tick()
            except Exception as e:
                log.exception("autopilot tick failed")
                self._set("error", f"Unexpected error: {e}")
                wait = 300
            self._wake.wait(timeout=wait)
            self._wake.clear()

    def _tick(self) -> float:
        s = self.db.settings()
        now = datetime.now()
        if not s["autopilot"]:
            self.next_run_at = None
            if self.status["state"] != "off" or not self.status["message"].startswith("Paused"):
                self._set("off", "Autopilot is off")
            return 30
        if self.session_status()["state"] in ("missing", "invalid", "challenge"):
            self._set("blocked", "Waiting for a working LinkedIn session (see Session).")
            return 60
        if not self.in_schedule(s, now):
            nxt = self.next_window(s, now)
            self.next_run_at = nxt
            self._set("idle", "Outside working hours" + (f"; resumes {nxt:%a %H:%M}" if nxt else ""))
            return min(300, max(30, (nxt - now).total_seconds())) if nxt else 300
        if self.next_run_at and now < self.next_run_at:
            self._set("sleeping", "Waiting a random delay between actions")
            return min(60, (self.next_run_at - now).total_seconds())

        result = self.step()
        if not result["ran"]:
            self.next_run_at = None
            self._set("idle", result["reason"])
            return 300
        d = s["delay_seconds"]
        self.next_run_at = datetime.now() + timedelta(seconds=random.uniform(d["min"], max(d["min"], d["max"])))
        if self.db.settings()["autopilot"]:
            self._set("sleeping", f"Last: {result['label']} ({result['result']})")
        return 5
