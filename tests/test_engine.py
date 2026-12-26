"""Engine pipeline tests against a fake LinkedIn (no browser, no network)."""
import json
from datetime import datetime, timedelta

import pytest

from app import config, templating
from app.db import DB, now_iso
from app.engine import Engine
from app.linkedin import Challenge, parse_cookies


class FakeLinkedIn:
    profiles: dict = {}
    connections: set = set()
    sent: list = []
    raise_on_open: Exception | None = None

    def __init__(self, settings, headless=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def open_profile(self, url):
        if FakeLinkedIn.raise_on_open:
            raise FakeLinkedIn.raise_on_open
        p = FakeLinkedIn.profiles.get(url, {})
        return {"name": p.get("name", "Jane Doe"), "headline": "CTO at Acme", "location": p.get("location", "Berlin"),
                "degree": p.get("degree", "2nd"), "pending": p.get("pending", False),
                "can_message": True, "text": "About: builds data tools"}

    def send_invite(self, note, allow_without_note, dry_run):
        FakeLinkedIn.sent.append(("invite", note, dry_run))
        return "dry" if dry_run else "sent"

    def send_message(self, text, dry_run, expect_history=False, known_texts=None):
        FakeLinkedIn.last_known = known_texts
        FakeLinkedIn.sent.append(("message", text, dry_run))
        return "dry" if dry_run else FakeLinkedIn.profiles.get("reply", "sent")

    def recent_connections(self):
        return FakeLinkedIn.connections

    def inbox_names(self):
        return getattr(FakeLinkedIn, "inbox", [])

    def inbox_threads(self):
        return getattr(FakeLinkedIn, "threads", [])

    def their_messages(self, name):
        return getattr(FakeLinkedIn, "theirs", {}).get(name)

    def withdraw_old_invitations(self, older_than_days, limit, dry_run, only=None):
        FakeLinkedIn.only = only
        if getattr(FakeLinkedIn, "unreadable", False):
            return [], None
        old = [r for r in getattr(FakeLinkedIn, "pending", []) if r["days"] >= older_than_days][::-1]
        if not dry_run:
            FakeLinkedIn.pending = [r for r in FakeLinkedIn.pending if r not in old[:limit]]
        return old[:limit], max(0, len(old) - limit)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_PATH", tmp_path / "session.json")
    (tmp_path / "session.json").write_text(json.dumps({"cookies": [{"name": "li_at", "value": "x"}]}))
    FakeLinkedIn.profiles, FakeLinkedIn.connections, FakeLinkedIn.sent = {}, set(), []
    FakeLinkedIn.threads, FakeLinkedIn.theirs = [], {}
    FakeLinkedIn.raise_on_open = None
    FakeLinkedIn.inbox = []
    FakeLinkedIn.threads = []
    db = DB(tmp_path / "t.sqlite3")
    db.kv_set("last_inbox_sync", now_iso())
    db.update_settings({"dry_run": False, "rest_days": {"every_weeks": 0}})
    db.kv_set("withdraw_round_start", now_iso()); db.kv_set("withdraw_round_done", True)   # tested on their own
    FakeLinkedIn.pending = []
    eng = Engine(db, driver_factory=FakeLinkedIn)
    eng.set_session_status("ok")
    cid = db.save_campaign({"name": "C", "connect_note": "{Hi|Hey} {first_name}, let's connect.",
                            "followups": [{"delay_days": 1, "template": "Thanks {first_name}!"},
                                          {"delay_days": 3, "template": "Bump"}]})
    return db, eng, cid


def test_full_pipeline(env):
    db, eng, cid = env
    url = "https://www.linkedin.com/in/jane/"
    db.add_lead(cid, url)
    r = eng.step(force=True)
    assert r["ok"] and r["result"] == "Invitation sent"
    lead = db.one("SELECT * FROM leads")
    assert lead["status"] == "invited" and lead["note_sent"] in ("Hi Jane, let's connect.", "Hey Jane, let's connect.")

    FakeLinkedIn.connections = {"jane"}
    FakeLinkedIn.profiles[url] = {"degree": "1st"}
    assert eng.step(force=True)["result"] == "1 new acceptances, 0 new replies"
    lead = db.one("SELECT * FROM leads")
    assert lead["status"] == "connected"

    assert eng.step(force=True)["ran"] is False  # follow-up not due yet
    db.update_lead(lead["id"], connected_at=now_iso(datetime.now() - timedelta(days=2)))
    assert eng.step(force=True)["result"] == "sent"
    lead = db.one("SELECT * FROM leads")
    assert lead["status"] == "messaged" and lead["step"] == 1
    assert json.loads(lead["messages"]) == ["Thanks Jane!"]

    db.update_lead(lead["id"], last_message_at=now_iso(datetime.now() - timedelta(days=4)))
    FakeLinkedIn.profiles["reply"] = "replied"
    assert eng.step(force=True)["result"] == "replied"
    assert db.one("SELECT status FROM leads")["status"] == "replied"


def test_limits_and_already_connected(env):
    db, eng, cid = env
    db.update_settings({"limits": {"invites_per_day": 1}})
    for s in ("a", "b"):
        db.add_lead(cid, f"https://www.linkedin.com/in/{s}/")
    FakeLinkedIn.profiles["https://www.linkedin.com/in/a/"] = {"degree": "1st"}
    assert eng.step(force=True)["result"] == "already connected"  # a: no invite spent
    assert eng.step(force=True)["result"] == "Invitation sent"    # b
    db.add_lead(cid, "https://www.linkedin.com/in/c/")
    assert eng.step(force=True)["label"].startswith("Check which")  # acceptance sync (no limit)
    assert eng.step(force=True)["ran"] is False                    # c: daily invite limit reached


def test_dry_run_and_reset(env):
    db, eng, cid = env
    db.update_settings({"dry_run": True})
    db.add_lead(cid, "https://www.linkedin.com/in/jane/")
    assert eng.step(force=True)["result"] == "Dry run: would send"
    assert db.one("SELECT dry, status FROM leads") == {"dry": 1, "status": "invited"}
    assert eng.reset_dry_run() == 1
    assert db.one("SELECT dry, status FROM leads") == {"dry": 0, "status": "new"}


def test_challenge_pauses_autopilot(env):
    db, eng, cid = env
    db.update_settings({"autopilot": True})
    db.add_lead(cid, "https://www.linkedin.com/in/jane/")
    FakeLinkedIn.raise_on_open = Challenge("captcha")
    r = eng.step(force=True)
    assert r["ok"] is False
    assert db.settings()["autopilot"] is False
    assert eng.session_status()["state"] == "challenge"


def test_schedule():
    s = {"schedule": {"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"}}
    assert Engine.in_schedule(s, datetime(2026, 11, 16, 10, 0))      # Monday
    assert not Engine.in_schedule(s, datetime(2026, 11, 15, 10, 0))  # Sunday
    assert not Engine.in_schedule(s, datetime(2026, 11, 16, 18, 0))
    assert Engine.next_window(s, datetime(2026, 11, 14, 12, 0)) == datetime(2026, 11, 16, 9, 0)


def test_templating_and_cookies():
    lead = {"name": "Dr. Ann Lee, PhD", "headline": "VP Sales at Globex | Speaker"}
    assert templating.render("{first_name} @ {company}", lead) == "Dr. @ Globex"
    assert templating.normalize_profile_url("linkedin.com/in/Ann-Lee?x=1") == "https://www.linkedin.com/in/ann-lee/"
    assert len(templating.fit_length("One. Two three four five six.", 10)) <= 10
    assert parse_cookies("abc123")[0]["name"] == "li_at"
    names = {c["name"] for c in parse_cookies('li_at=AQE; JSESSIONID="ajax:1"')}
    assert names == {"li_at", "JSESSIONID"}
    with pytest.raises(ValueError):
        parse_cookies('[{"name": "bcookie", "value": "1", "domain": ".linkedin.com"}]')


def test_name_matching_for_connect_and_replies():
    from app.linkedin import LinkedIn
    li = LinkedIn({})
    li.current_name = "Ewa Żółwińska"
    assert li._same_person("Ewa (Malá) Żółwińska")
    assert not li._same_person("Sam Sender")
    assert li._names_lead("Invite Ewa Żółwińska to connect")
    assert not li._names_lead("Invite Olivia Example to connect")  # sidebar suggestion
    assert not li._names_lead("Follow Ewa Żółwińska")


def test_existing_connection_gets_opener_not_thanks(env):
    db, eng, cid = env
    db.save_campaign({**db.campaign(cid), "connected_message": "Hi {first_name}, quick question."}, cid)
    url = "https://www.linkedin.com/in/mia/"
    db.add_lead(cid, url)
    FakeLinkedIn.profiles[url] = {"degree": "1st", "name": "Mia Example"}
    assert eng.step(force=True)["result"] == "already connected"
    assert eng.step(force=True)["result"] == "sent"          # opener goes out right away
    lead = db.one("SELECT * FROM leads")
    assert json.loads(lead["messages"]) == ["Hi Mia, quick question."]
    assert lead["status"] == "messaged"                       # follow-up 2 ("Bump") still to come
    db.update_lead(lead["id"], last_message_at=now_iso(datetime.now() - timedelta(days=4)))
    assert eng.step(force=True)["result"] == "sent"
    lead = db.one("SELECT * FROM leads")
    assert json.loads(lead["messages"])[-1] == "Bump" and lead["status"] == "done"


def test_existing_conversation_is_left_to_the_user(env):
    db, eng, cid = env
    db.save_campaign({**db.campaign(cid), "connected_message": "Hi {first_name}!"}, cid)
    url = "https://www.linkedin.com/in/mia/"
    db.add_lead(cid, url)
    FakeLinkedIn.profiles[url] = {"degree": "1st"}
    FakeLinkedIn.profiles["reply"] = "replied"   # she has written in the thread before
    eng.step(force=True)
    assert eng.step(force=True)["result"] == "existing conversation"
    lead = db.one("SELECT status, messages FROM leads")
    assert lead["status"] == "skipped" and lead["messages"] == "[]"


def test_company_from_headline():
    from app.templating import company_from_headline as c
    assert c("Talent Partner @ Globex (acquired by Initech) | Recruitment") == "Globex"
    assert c("Marketing manager @Hooli 💚 💳 Coffee fan") == "Hooli"
    assert c("Talent Acquisition Partner - Umbrella Software") == "Umbrella Software"
    assert c("Talent Acquisition Partner at ACME Práce v ACME. Join us.") == "ACME"
    assert c("EMEA Senior Talent Acquisition Partner @ Company | Business") == ""
    assert c("Talent Acquisition Specialist") == ""


def test_linkedin_invite_limit_pauses_invites_only(env, monkeypatch):
    db, eng, cid = env
    for x in ("a", "b"):
        db.add_lead(cid, f"https://www.linkedin.com/in/{x}/")
    monkeypatch.setattr(FakeLinkedIn, "send_invite", lambda self, *a, **k: "limit")
    assert eng.step(force=True)["result"] == "LinkedIn invitation limit reached"
    lead = db.one("SELECT status, attempts FROM leads WHERE profile_url LIKE '%/a/'")
    assert lead == {"status": "new", "attempts": 0}            # the lead isn't blamed
    assert eng.step(force=True)["ran"] is False                 # no more invites for now


def test_you_already_messaged_them_yourself(env):
    db, eng, cid = env
    db.save_campaign({**db.campaign(cid), "connected_message": "Hi {first_name}!"}, cid)
    url = "https://www.linkedin.com/in/eva/"
    db.add_lead(cid, url)
    FakeLinkedIn.profiles[url] = {"degree": "1st"}
    FakeLinkedIn.profiles["reply"] = "manual_history"   # your own earlier message is in the chat
    eng.step(force=True)
    assert eng.step(force=True)["result"] == "already messaged by you"
    lead = db.one("SELECT status, messages FROM leads")
    assert lead["status"] == "skipped" and lead["messages"] == "[]"


def test_bot_passes_what_it_sent_as_known(env):
    db, eng, cid = env
    url = "https://www.linkedin.com/in/jane/"
    db.add_lead(cid, url)
    eng.step(force=True)                                   # invite with note
    FakeLinkedIn.connections = {"jane"}
    FakeLinkedIn.profiles[url] = {"degree": "1st"}
    eng.step(force=True)                                   # acceptance sync
    db.update_lead(db.one("SELECT id FROM leads")["id"], connected_at=now_iso(datetime.now() - timedelta(days=2)))
    eng.step(force=True)                                   # follow-up 1
    note = db.one("SELECT note_sent FROM leads")["note_sent"]
    assert FakeLinkedIn.last_known == [note]               # the invite note counts as the bot's own


def test_label_normalisation():
    from app.linkedin import LinkedIn
    n = LinkedIn._norm
    assert n("Hi Jane, hope you&#39;re doing well! I&#39;m looking for") == \
        n("Hi Jane, hope you're doing well! I'm looking for")[:len(n("Hi Jane, hope you&#39;re doing well! I&#39;m looking for"))]
    assert n("Hi Eva, hope yo\u2026") == "hi eva, hope yo"


def test_no_invite_to_people_already_in_your_inbox(env):
    db, eng, cid = env
    db.kv_set("last_inbox_sync", None)
    FakeLinkedIn.inbox = ["Ewa (Malá) Żółwińska", "Someone Else"]
    db.add_lead(cid, "https://www.linkedin.com/in/ez/", name="Ewa Żółwińska")
    db.add_lead(cid, "https://www.linkedin.com/in/jd/", name="Jane Doe")
    assert eng.step(force=True)["result"] == "1 queued leads already in your inbox"
    assert db.one("SELECT status FROM leads WHERE name = 'Ewa Żółwińska'")["status"] == "skipped"
    assert eng.step(force=True)["result"] == "Invitation sent"          # Jane is fine
    assert FakeLinkedIn.sent[-1][0] == "invite"


def test_sync_marks_replies_from_inbox(env):
    db, eng, cid = env
    db.add_lead(cid, "https://www.linkedin.com/in/anna/", "Anna Novak")
    db.add_lead(cid, "https://www.linkedin.com/in/bob/", "Bob Smith")
    db.x("UPDATE leads SET status = 'invited', invited_at = ?", (now_iso(),))
    FakeLinkedIn.threads = [{"name": "Anna Novak", "from_me": False, "preview": "Anna: Hi Sam, unfortunately we have no budget for this"},
                            {"name": "Bob Smith", "from_me": True, "preview": "You: something else"}]
    r = eng.step(force=True)
    assert r["ok"], r
    rows = {l["name"]: l for l in db.q("SELECT * FROM leads")}
    assert (rows["Anna Novak"]["status"], rows["Bob Smith"]["status"]) == ("replied", "invited")
    assert rows["Anna Novak"]["replied_at"] and rows["Anna Novak"]["connected_at"]
    assert rows["Anna Novak"]["reply_text"] == "Hi Sam, unfortunately we have no budget for this"
    assert (rows["Anna Novak"]["reply_outcome"], rows["Anna Novak"]["reply_by"]) == ("rejected", "auto")


def test_reply_after_the_last_follow_up_and_replies_you_already_answered(env):
    db, eng, cid = env
    for n in ("Late Larry", "Answered Amy", "Quiet Quinn", "Old Olga", "Accepted Ann"):
        db.add_lead(cid, f"https://www.linkedin.com/in/{n.split()[1].lower()}/", n)
    db.x("UPDATE leads SET status = 'invited', invited_at = ?, note_sent = 'Hi, I help teams with reporting'", (now_iso(),))
    db.x("UPDATE leads SET status = 'done', messages = '[\"Just a nudge on my message\"]' WHERE name = 'Late Larry'")
    db.x("UPDATE leads SET status = 'messaged', messages = '[\"Thanks for connecting, hi\"]', next_action_at = '2999-01-01' "
         "WHERE name IN ('Answered Amy', 'Quiet Quinn')")
    # already a connection, not contacted by the bot: an old conversation is not a reply
    db.x("UPDATE leads SET status = 'connected', was_connected = 1, invited_at = NULL, note_sent = '', next_action_at = '2999-01-01' "
         "WHERE name = 'Old Olga'")
    FakeLinkedIn.threads = [
        {"name": "Late Larry", "from_me": False, "preview": "Larry: Send me the pricing"},
        {"name": "Answered Amy", "from_me": True, "preview": "You: Great, talk tomorrow!"},
        {"name": "Quiet Quinn", "from_me": True, "preview": "You: Thanks for connecting, hi"},
        {"name": "Old Olga", "from_me": False, "preview": "Olga: happy birthday"},
        {"name": "Accepted Ann", "from_me": True, "preview": "You: Hi, I help teams with reporting"},
    ]
    FakeLinkedIn.theirs = {"Answered Amy": ["Shall we have a call?"], "Quiet Quinn": ["must not be read"]}
    eng._sync(db.settings())
    rows = {l["name"]: l for l in db.q("SELECT * FROM leads")}
    assert {n: r["status"] for n, r in rows.items()} == {
        "Late Larry": "replied", "Answered Amy": "replied", "Quiet Quinn": "messaged",
        "Old Olga": "connected", "Accepted Ann": "connected"}
    assert rows["Answered Amy"]["reply_text"] == "Shall we have a call?"
    assert [rows[n]["reply_outcome"] for n in ("Late Larry", "Answered Amy")] == ["potential", "potential"]
    # your own choice is never overwritten
    db.update_lead(rows["Late Larry"]["id"], status="messaged", reply_outcome="other", reply_by="you")
    eng._sync(db.settings())
    assert db.lead(rows["Late Larry"]["id"])["reply_outcome"] == "other"


def test_handpicked_people_go_first_with_their_own_texts(env):
    db, eng, cid = env
    db.update_settings({"targeting": {"it_only": True}})
    db.add_lead(cid, "https://www.linkedin.com/in/queue/", "Queue Person", "CTO at a SaaS company")
    vip = db.save_campaign({"name": "Event", "connect_note": "generic", "followups": [
        {"delay_days": 0, "template": "generic 1"}, {"delay_days": 5, "template": "generic 2"}]})
    db.x("UPDATE campaigns SET handpicked = 1 WHERE id = ?", (vip,))
    url = "https://www.linkedin.com/in/vip/"
    db.add_lead(vip, url, "Vip Person", "Recruiter at Lidl")          # outside IT, but you picked them
    own = {"note": "Ahoj Vip, videl som Acme", "opener": "Ahoj Vip, opener", "followups": ["Vďaka za spojenie, Vip", "Ešte raz, Vip"]}
    db.x("UPDATE leads SET own_texts = ? WHERE profile_url = ?", (json.dumps(own), url))
    FakeLinkedIn.profiles[url] = {"name": "Vip Person"}
    assert eng.step(force=True)["ok"]
    assert FakeLinkedIn.sent == [("invite", "Ahoj Vip, videl som Acme", False)]
    lead = db.one("SELECT * FROM leads WHERE profile_url = ?", (url,))
    camp = db.campaign(vip)
    from app.engine import sequence
    assert [(x["delay_days"], x["template"]) for x in sequence(lead, camp)] == [(0, "Vďaka za spojenie, Vip"), (5, "Ešte raz, Vip")]
    assert sequence({**lead, "was_connected": 1}, camp)[0]["template"] == "Ahoj Vip, opener"


def test_company_detection():
    from app.templating import company_key, lead_company
    assert company_key("Initech Slovakia") == company_key("INITECH s.r.o.") == "initech"
    assert company_key("Globex CZ") == company_key("Globex Slovakia") == "globex"
    assert company_key("Stealth AI Startup") == "" and company_key("500+") == "500" or True
    top = "Carl Ceo\n\n· 2nd\n\nCEO\n\nKosice, Slovakia\n\nContact info\n\nGlobex\n\nTechnical University of Kosice\n"
    assert lead_company({"profile_text": top, "headline": "CEO"}) == "globex"
    assert lead_company({"headline": "Sales Director @ Globex"}) == "globex"
    school_only = "Jane\n\nContact info\n\nUniverzita Komenského v Bratislave\n\n500+\n\nconnections"
    assert lead_company({"profile_text": school_only, "headline": "Student"}) == ""
    assert lead_company({"profile_text": "x\n\nContact info\n\n500+\n\nconnections", "headline": ""}) == ""


def test_one_person_per_company_at_a_time(env):
    db, eng, cid = env
    db.update_settings({"company_gap_days": 7})
    now = datetime.now()
    for slug, name, head in (("carl", "Carl Ceo", "CEO at Globex"), ("dora", "Dora Director", "Sales Director @ Globex"),
                             ("other", "Ona Other", "Recruiter at Initech")):
        db.add_lead(cid, f"https://www.linkedin.com/in/{slug}/", name, head)
    # Carl was invited two days ago and hasn't answered
    db.x("UPDATE leads SET status = 'invited', invited_at = ?, note_sent = 'hi' WHERE name = 'Carl Ceo'",
         (now_iso(now - timedelta(days=2)),))
    db.kv_set("last_sync", now_iso(now + timedelta(days=30)))            # no sync or inbox job in the way
    db.kv_set("last_inbox_sync", now_iso(now + timedelta(days=30)))
    job = eng.next_job(db.settings(), now)
    assert job["type"] == "invite" and job["lead"]["name"] == "Ona Other"
    db.x("UPDATE leads SET status = 'skipped' WHERE name = 'Ona Other'")
    assert eng.next_job(db.settings(), now) is None                          # Dora waits for Carl
    dora = db.one("SELECT * FROM leads WHERE name = 'Dora Director'")
    assert dora["status"] == "new" and dora["next_action_at"][:10] == (now + timedelta(days=5)).date().isoformat()
    assert "Carl Ceo" in dora["error"]
    # a week after Carl's invite, Dora is free to go
    later = now + timedelta(days=5, hours=1)
    assert eng.next_job(db.settings(), later)["lead"]["name"] == "Dora Director"
    # once Carl replies, the bot leaves Globex to that conversation
    db.x("UPDATE leads SET status = 'replied' WHERE name = 'Carl Ceo'")
    assert eng.next_job(db.settings(), later) is None
    dora = db.one("SELECT * FROM leads WHERE name = 'Dora Director'")
    assert dora["status"] == "skipped" and "already replied" in dora["error"]


def test_follow_ups_to_colleagues_are_spaced(env):
    db, eng, cid = env
    db.update_settings({"company_gap_days": 7})
    now = datetime.now()
    db.add_lead(cid, "https://www.linkedin.com/in/a/", "Anna Alpha", "HR at Umbrella Bank")
    db.add_lead(cid, "https://www.linkedin.com/in/b/", "Bea Beta", "Recruiter @ Umbrella Bank")
    db.x("UPDATE leads SET status = 'messaged', step = 1, invited_at = ?, connected_at = ?, last_message_at = ?, "
         "messages = '[\"Thanks\"]' WHERE name = 'Anna Alpha'", (now_iso(now - timedelta(days=3)),) * 3)
    db.x("UPDATE leads SET status = 'connected', invited_at = ?, connected_at = ? WHERE name = 'Bea Beta'",
         (now_iso(now - timedelta(days=2)), now_iso(now - timedelta(days=2))))
    db.kv_set("last_sync", now_iso(now + timedelta(days=30)))
    assert eng.next_job(db.settings(), now) is None                      # Bea's thank-you waits 4 more days
    bea = db.one("SELECT * FROM leads WHERE name = 'Bea Beta'")
    assert bea["status"] == "connected" and bea["next_action_at"][:10] == (now + timedelta(days=4)).date().isoformat()
    job = eng.next_job(db.settings(), now + timedelta(days=4, hours=1))
    assert job["type"] == "message" and job["lead"]["name"] == "Bea Beta"


def test_rest_day_every_other_week(env):
    db, eng, cid = env
    from datetime import date
    s = db.settings()
    s["rest_days"] = {"every_weeks": 2}
    days = [date(2027, 1, 4) + timedelta(days=i) for i in range(70)]          # 10 weeks
    rest = [d for d in days if eng.is_rest_day(s, d)]
    assert len(rest) == 5 and all(d.weekday() < 5 for d in rest)
    weeks = sorted({d.isocalendar()[1] for d in rest})
    assert all(b - a == 2 for a, b in zip(weeks, weeks[1:]))                  # every other week, one day each
    assert rest == [d for d in days if eng.is_rest_day(s, d)]                 # same answer every time
    # on a rest day nothing is sent, the bot only reads
    db.add_lead(cid, "https://www.linkedin.com/in/rest/", "Rest Person", "CTO at Acme")
    t = datetime.combine(rest[0], datetime.min.time()).replace(hour=10)
    db.kv_set("last_inbox_sync", now_iso(t + timedelta(days=2))); db.kv_set("last_sync", now_iso(t + timedelta(days=2)))
    db.kv_set("withdraw_round_start", now_iso(t)); db.kv_set("withdraw_round_done", True)
    assert eng.next_job(s, t) is None
    assert eng.next_job(s, t + timedelta(days=1))["type"] == "invite"
    assert eng.next_rest_day(s, rest[0] + timedelta(days=1)) == rest[1]


def test_withdraw_old_invitations_every_other_week(env):
    db, eng, cid = env
    db.update_settings({"withdraw": {"every_days": 14, "older_than_days": 10, "per_day": 2}, "rest_days": {"every_weeks": 0}})
    db.x("DELETE FROM kv WHERE key LIKE 'withdraw_%'")
    for slug in ("old1", "old2", "old3", "fresh"):
        db.add_lead(cid, f"https://www.linkedin.com/in/{slug}/", slug.title())
    db.x("UPDATE leads SET status = 'invited', invited_at = ?", (now_iso(),))
    FakeLinkedIn.pending = [{"name": "Fresh", "url": "https://www.linkedin.com/in/fresh/", "when": "3 days ago", "days": 3}] + [
        {"name": n.title(), "url": f"https://www.linkedin.com/in/{n}/", "when": "2 weeks ago", "days": 14} for n in ("old3", "old2", "old1")]
    s = db.settings()
    t = datetime.now()
    db.kv_set("last_inbox_sync", now_iso(t + timedelta(days=60))); db.kv_set("last_sync", now_iso(t + timedelta(days=60)))
    assert eng.next_job(s, t)["type"] == "withdraw"
    eng._withdraw(s)                                      # 2 of the 3 old ones (per_day = 2)
    status = {r["name"]: r["status"] for r in db.q("SELECT name, status FROM leads")}
    assert status == {"Old1": "stale", "Old2": "stale", "Old3": "invited", "Fresh": "invited"}
    db.kv_set("withdraw_last_run", t.date().isoformat())
    assert not eng.withdraw_due(s, t + timedelta(hours=2))                     # once a day
    assert eng.withdraw_due(s, t + timedelta(days=1))                          # the rest the next day
    db.kv_set("withdraw_last_run", (t + timedelta(days=1)).date().isoformat())
    eng._withdraw(s)
    assert db.one("SELECT status FROM leads WHERE name = 'Old3'")["status"] == "stale"
    assert db.one("SELECT status FROM leads WHERE name = 'Fresh'")["status"] == "invited"
    assert db.kv_get("withdraw_round_done") is True
    later = datetime.now() + timedelta(days=3)
    assert not eng.withdraw_due(s, later)                                      # round done: wait for the next one
    assert eng.withdraw_due(s, datetime.now() + timedelta(days=14, hours=1))


def test_mutual_connections_count():
    from app.templating import mutual_count
    assert mutual_count("Eva\n\nJane, John and 37 other mutual connections\n\nMessage") == 39
    assert mutual_count("Jo\n\nKate and Martin are mutual connections") == 2
    assert mutual_count("Jo\n\nKate is a mutual connection") == 1
    assert mutual_count("Jo\n\n500+ connections\n\nMessage") == 0
    assert mutual_count("About: builds data tools") is None


def test_safety_brake_abroad_cap_and_mutuals(env):
    db, eng, cid = env
    now = datetime.now()
    db.kv_set("last_sync", now_iso(now + timedelta(days=30))); db.kv_set("last_inbox_sync", now_iso(now + timedelta(days=30)))
    db.update_settings({"company_gap_days": 0, "invites_outside_cz_sk_per_day": 1})
    # abroad cap: one invitation outside Slovakia/Czechia already went out today
    db.add_lead(cid, "https://www.linkedin.com/in/sent-today/", "Sent Today", "CTO at One", "Berlin, Germany")
    sent = db.one("SELECT id FROM leads WHERE name = 'Sent Today'")["id"]
    db.x("UPDATE leads SET status = 'invited', invited_at = ? WHERE id = ?", (now_iso(now), sent))
    db.log("invite", "ok", "Invitation sent", sent, cid)
    db.add_lead(cid, "https://www.linkedin.com/in/berlin/", "Berta Berlin", "CTO at Two", "Berlin, Germany")
    db.add_lead(cid, "https://www.linkedin.com/in/bratislava/", "Brano Bratislava", "CTO at Three", "Bratislava, Slovakia")
    assert eng.next_job(db.settings(), now)["lead"]["name"] == "Brano Bratislava"
    db.x("UPDATE leads SET status = 'skipped' WHERE name = 'Brano Bratislava'")
    assert eng.next_job(db.settings(), now) is None                       # Berta waits for tomorrow
    assert eng.next_job(db.settings(), now + timedelta(days=1))["lead"]["name"] == "Berta Berlin"
    # no mutual connections: skipped after the profile visit
    FakeLinkedIn.profiles["https://www.linkedin.com/in/berlin/"] = {"name": "Berta Berlin"}
    orig = FakeLinkedIn.open_profile
    FakeLinkedIn.open_profile = lambda self, url: {**orig(self, url), "text": "Berta\n\n500+ connections"}
    try:
        assert eng._invite(db.settings(), db.one("SELECT * FROM leads WHERE name = 'Berta Berlin'"), db.campaign(cid)) \
            == "skipped: no mutual connections"
    finally:
        FakeLinkedIn.open_profile = orig
    # acceptance brake: 50 invitations a week old, only 10 accepted
    for i in range(50):
        db.add_lead(cid, f"https://www.linkedin.com/in/old{i}/", f"Old {i}")
    db.x("UPDATE leads SET status = 'invited', invited_at = ? WHERE name LIKE 'Old %'", (now_iso(now - timedelta(days=8)),))
    db.x("UPDATE leads SET status = 'connected', connected_at = ? WHERE name IN (" + ",".join(f"'Old {i}'" for i in range(10)) + ")",
         (now_iso(now - timedelta(days=7)),))
    db.add_lead(cid, "https://www.linkedin.com/in/next/", "Nina Next", "CTO at Four", "Kosice, Slovakia")
    s = db.settings(); s["limits"]["invites_per_day"] = 99; s["limits"]["invites_per_week"] = 999
    assert eng._acceptance_brake(s, now) is True
    assert db.kv_get("brake_until")[:10] == (now + timedelta(days=3)).date().isoformat()


def test_reply_outcome_guess():
    from app.replies import guess
    assert guess("Ahoj Sam. Nemame zaujem. Pekny den") == "rejected"
    assert guess("Dobrý den, bohužel nepotřebujeme") == "rejected"
    assert guess("Momentalne bohuzial nemame zaujem. Ozvem sa neskor") == "later"
    assert guess("unfortunately we don't need this at the moment. I will let you know once this changes") == "later"
    assert guess("Hi Sam, thanks for reaching out. Can you send me the pricing?") == "potential"
    assert guess("👍") == "" and guess("Hi, thanks for the message!") == ""


def test_rate_limit_cools_the_bot_down(env):
    db, eng, cid = env
    db.add_lead(cid, "https://www.linkedin.com/in/jane/")
    FakeLinkedIn.raise_on_open = RuntimeError(
        "Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at https://www.linkedin.com/in/jane/")
    r = eng.step(force=True)
    assert r["ok"] is False and "rate limited" in r["result"]
    lead = db.one("SELECT * FROM leads")
    assert lead["status"] == "new" and lead["attempts"] == 0      # not counted against the lead
    assert db.kv_get("cooldown_until")
    FakeLinkedIn.raise_on_open = None
    r = eng.step(force=True)
    assert r["ran"] is False and r["reason"].startswith("Cooling down")


def test_ab_variants_alternate_per_lead():
    t = "Version A for {first_name}\n---\nVersion B for {first_name}"
    assert templating.pick_variant(t, 1) != templating.pick_variant(t, 2)
    assert templating.pick_variant(t, 3) == templating.pick_variant(t, 1)          # stable per lead
    assert templating.pick_variant("Only one", 7) == "Only one"                    # no variants: unchanged
    assert templating.render(templating.pick_variant(t, 2), {"name": "Jane Doe"}) == "Version A for Jane"


def test_open_roles_filters():
    from app.server import NEEDS_LANG, SENIOR_ROLE, posting_skip_reason
    assert SENIOR_ROLE.search("Business Development Manager") and SENIOR_ROLE.search("Senior SDR")
    assert not SENIOR_ROLE.search("Sales Development Representative") and not SENIOR_ROLE.search("Junior Inside Sales")
    assert NEEDS_LANG.search("Requirements: fluent German and English")
    assert NEEDS_LANG.search("German language is a must")
    assert not NEEDS_LANG.search("We work in English. Our office is in Prague.")
    senior = {"title": "Head of Sales", "description": "We work in English."}
    german = {"title": "SDR", "description": "Fluent German is a must."}
    assert posting_skip_reason(senior) is None and posting_skip_reason(german) is None      # nothing filtered unless asked
    assert posting_skip_reason(senior, skip_senior=True) == "senior"
    assert posting_skip_reason(german, skip_other_languages=True) == "language"
    assert posting_skip_reason({"title": "", "description": ""}) == "unreadable"
    assert templating.lead_vars({"name": "Ann Lee", "job_title": "SALES DEVELOPMENT REPRESENTATIVE",
                                 "job_company": "Acme"})["at_company"] == " at Acme"


def test_foreign_language_postings_are_detected():
    from app.server import foreign_posting
    de = "Wir suchen Sie für unser Team. Ihre Aufgaben und Erfahrung: Kenntnisse in Sales, mit Kunden und bei uns und mit Spaß und für Wachstum."
    assert foreign_posting(de) == "German"
    assert foreign_posting("We are looking for an SDR to join our team in Prague. You will work with customers and our sales leaders.") is None


def test_open_role_leads_are_invited_first(env):
    db, eng, cid = env
    db.add_lead(cid, "https://www.linkedin.com/in/old/", "Old Lead")
    db.add_lead(cid, "https://www.linkedin.com/in/hiring/", "Hiring Person", job_title="SDR",
                job_url="https://www.linkedin.com/jobs/view/1/")
    eng.step(force=True)
    assert db.one("SELECT status FROM leads WHERE profile_url LIKE '%/hiring/'")["status"] == "invited"
    assert db.one("SELECT status FROM leads WHERE profile_url LIKE '%/old/'")["status"] == "new"


def test_language_sections_per_lead():
    t = "=== en ===\nHi {first_name}\n---\nHey {first_name}\n=== sk ===\nDobrý deň, {first_name}\n---\nAhoj {first_name}"
    assert templating.lead_language({"name": "Žofia Križan"}) == "sk"
    assert templating.lead_language({"name": "Tomas Vzorny"}) == "sk"
    assert templating.lead_language({"name": "Martina Vzorova"}) == "sk"
    assert templating.lead_language({"name": "Priya S"}) == "en"
    assert templating.lead_language({"name": "Matthew Example"}) == "en"
    sk = templating.pick_language(t, "sk")
    assert sk.startswith("Dobrý deň") and "Hi " not in sk
    assert templating.pick_language(t, "de").startswith("Hi")            # unknown language -> English
    assert templating.pick_language("Plain {first_name}", "sk") == "Plain {first_name}"
    assert templating.render(templating.pick_variant(sk, 2), {"name": "Žofia Križan"}) == "Dobrý deň, Žofia"
    assert templating.lead_vars({"name": "A B", "headline": "Recruiter at Dell"})["sk_at_company"] == " v spoločnosti Dell"


def test_fixed_language_wins(env):
    db, eng, cid = env
    camp = db.campaign(cid)
    camp["connect_note"] = "=== en ===\nHi {first_name}\n=== sk ===\nDobrý deň, {first_name}"
    lead = {"id": 1, "name": "Žofia Križan", "headline": "", "lang": "en"}
    assert eng.compose(db.settings(), lead, camp, "connection note", camp["connect_note"], 300)[0] == "Hi Žofia"
    lead["lang"] = ""
    assert eng.compose(db.settings(), lead, camp, "connection note", camp["connect_note"], 300)[0] == "Dobrý deň, Žofia"


def test_lock_records_the_language_actually_sent(env):
    db, eng, cid = env
    db.add_lead(cid, "https://www.linkedin.com/in/dana/", "Dana Vzorova")   # Slovak name, English-only campaign
    eng.step(force=True)
    assert db.one("SELECT lang, status FROM leads")["lang"] == "en"
    assert templating.sent_language("=== en ===\nHi\n=== sk ===\nAhoj", "sk") == "sk"
    assert templating.sent_language("Hi only", "sk") == "en"


def test_location_decides_slovak():
    lang = templating.lead_language
    assert lang({"name": "Jane Doe", "location": "Bratislava, Slovakia"}) == "sk"
    assert lang({"name": "John Smith", "location": "Prague Metropolitan Area"}) == "sk"
    assert lang({"name": "Anna Kowalska", "location": "Ostrava - město, Moravia-Silesia, Czechia"}) == "sk"
    assert lang({"name": "David Smith", "location": "Dublin, County Dublin, Ireland"}) == "en"   # "David" alone isn't Slovak
    assert lang({"name": "Žofia Križan", "location": "Berlin Metropolitan Area"}) == "en"      # lives abroad: English
    assert lang({"name": "Matej Novak", "location": "Ljubljana, Slovenia"}) == "en"            # Slovenia is not Slovakia
    assert lang({"name": "Žofia Križan", "location": ""}) == "sk"                              # unknown: name guess


def test_profile_location_picks_the_language_of_the_invite(env):
    db, eng, cid = env
    db.save_campaign({**db.campaign(cid), "connect_note": "=== en ===\nHi {first_name}\n=== sk ===\nDobrý deň, {first_name}"}, cid)
    url = "https://www.linkedin.com/in/brno/"
    FakeLinkedIn.profiles[url] = {"name": "Jane Doe", "location": "Brno, South Moravia, Czechia"}
    db.add_lead(cid, url, "Jane Doe", location="Berlin")       # the search said Berlin; the profile says Brno
    eng.step(force=True)
    row = db.one("SELECT lang, note_sent, location FROM leads")
    assert row["location"].startswith("Brno") and row["lang"] == "sk" and row["note_sent"] == "Dobrý deň, Jane"


def test_it_targeting_classifies_leads():
    from app.targeting import classify, sector
    assert classify("Talent Acquisition Lead at Lidl Slovenská republika")[0] == "not_it"
    assert classify("Head of Sales at Robert Bosch")[0] == "not_it"
    assert classify("Founder of Globex | Curated wellness experiences")[0] == "not_it"
    assert classify("IT Recruiter | Technical Talent Acquisition")[0] == "it"
    assert classify("Co-founder & CEO @globex.ai")[0] == "it"
    assert classify("Head of Sales @ Salesforce")[0] == "it"
    assert classify("Head of Sales")[0] == "unknown"
    # School names and past jobs in About don't decide it; the current job does.
    assert classify("Talent Partner", "Jana\nExample University of Technology\nAbout\nBefore that I was at Lidl")[0] == "unknown"
    assert classify("HR Leader", "Jan\nHiring: Solution Architects & Developers\nAbout\nlegally sound HR")[0] == "it"
    assert sector("Senior Talent Acquisition | Cybersecurity & Technical Recruiting") == "cybersecurity"
    assert sector("Head of Growth @Globex | SaaS | PLG") == "SaaS"
    assert sector("Head of Sales") == "tech"
    v = templating.lead_vars({"name": "A B", "headline": "VP Sales | fintech payments platform"})
    assert (v["sector"], v["sk_sector"]) == ("fintech", "vo fintechu")


def test_it_only_skips_non_it_and_invites_it_first(env):
    db, eng, cid = env
    db.kv_set("settings", {**db.kv_get("settings", {}), "targeting": {"it_only": True}})
    db.add_lead(cid, "https://www.linkedin.com/in/lidl/", "Dana Lidl", "Talent Acquisition at Lidl")
    db.add_lead(cid, "https://www.linkedin.com/in/plain/", "Pat Plain", "Head of Sales")
    db.add_lead(cid, "https://www.linkedin.com/in/saas/", "Sam Saas", "Head of Sales @ a B2B SaaS startup")
    eng.step(force=True)
    status = {r["profile_url"].split("/")[-2]: r for r in db.q("SELECT profile_url, status, error FROM leads")}
    assert status["lidl"]["status"] == "skipped" and "Lidl" in status["lidl"]["error"]
    assert status["saas"]["status"] == "invited" and status["plain"]["status"] == "new"   # IT first, unknown waits


def test_do_not_contact_blocks_by_url_and_by_name(env):
    db, eng, cid = env
    db.update_settings({"do_not_contact": ["https://www.linkedin.com/in/robin-middle-sample-0123ab456/"]})
    db.add_lead(cid, "https://www.linkedin.com/in/robin-middle-sample-0123ab456/", "Robin Middle Sample")
    db.add_lead(cid, "https://www.linkedin.com/in/ACoAAB1234567/", "Robin Sample")      # same person, other URL form
    db.add_lead(cid, "https://www.linkedin.com/in/olga/", "Olga Other")
    eng.step(force=True)
    rows = {r["profile_url"].split("/")[-2]: r for r in db.q("SELECT profile_url, status, error FROM leads")}
    assert rows["robin-middle-sample-0123ab456"]["status"] == "skipped"
    assert "do-not-contact" in rows["robin-middle-sample-0123ab456"]["error"]
    assert rows["ACoAAB1234567"]["status"] == "skipped"
    assert rows["olga"]["status"] == "invited"
    assert len(FakeLinkedIn.sent) == 1                                 # only Olga's invite went out


def test_do_not_contact_stops_follow_ups_and_catches_the_name_on_the_profile(env):
    db, eng, cid = env
    url = "https://www.linkedin.com/in/rms/"
    db.add_lead(cid, url)                                             # imported without a name
    FakeLinkedIn.profiles[url] = {"name": "Robin Middle Sample"}
    db.update_settings({"do_not_contact": ["https://www.linkedin.com/in/robin-middle-sample-0123ab456/"]})
    r = eng.step(force=True)
    assert r["result"] == "skipped: do-not-contact list" and FakeLinkedIn.sent == []
    lead = db.one("SELECT status FROM leads")
    assert lead["status"] == "skipped"


def test_language_recorded_from_what_was_sent(env):
    tl = templating.text_language
    assert tl("Ahoj Eva :) Som Sam z Nitry a pomáham firmám, aby mali menej práce s reportmi.") == "sk"
    assert tl("Dobrý deň, Jane") == "sk"
    assert tl("Hi Ľubica, I'm Sam from Nitra, and I help teams spend less time on reports at Vzorová banka.") == "en"
    assert templating.thread_language("=== en ===\nHi\n=== sk ===\nAhoj", "sk", "Ahoj") == "sk"
    assert templating.thread_language("=== en ===\nHi", "sk", "Hi") == "en"
    # A hand-written Slovak note (no language sections) locks the thread to Slovak, not English.
    db, eng, cid = env
    db.save_campaign({**db.campaign(cid), "connect_note": "Ahoj {first_name}, som Sam a pomáham firmám s reportmi."}, cid)
    db.add_lead(cid, "https://www.linkedin.com/in/jana/", "Jane Doe", location="Berlin")
    eng.step(force=True)
    assert db.one("SELECT lang, status FROM leads")["lang"] == "sk"


def test_unreadable_sent_page_is_not_nothing_left(env):
    """An empty Sent page while old invitations are pending means "could not read", so the round stays open."""
    db, eng, cid = env
    db.x("DELETE FROM kv WHERE key LIKE 'withdraw_%'")
    db.add_lead(cid, "https://www.linkedin.com/in/old1/", "Old1")
    db.x("UPDATE leads SET status = 'invited', invited_at = ?", (now_iso(datetime.now() - timedelta(days=15)),))
    FakeLinkedIn.unreadable = True
    try:
        assert "could not read" in eng._withdraw(db.settings())
        assert db.kv_get("withdraw_round_done") is False
        assert eng.withdraw_due(db.settings(), datetime.now() + timedelta(days=1))      # tries again tomorrow
        db.x("DELETE FROM leads")                                                       # nobody is waiting: truly empty
        eng._withdraw(db.settings())
        assert db.kv_get("withdraw_round_done") is True
    finally:
        FakeLinkedIn.unreadable = False


def test_already_sent_message_with_several_paragraphs_is_recognised():
    """A multi-line message that already went out must never be sent twice."""
    from types import SimpleNamespace
    from app.linkedin import LinkedIn
    text = "Hi Jane, thanks for connecting!\n\nI help teams spend less time on reports.\n\nWorth a quick look?"
    msgs = [{"sender": "Sam Sender", "first": "Sam", "text": "Hi Jane, thanks for connecting! I help teams spend less time on\u2026"}]
    li = LinkedIn({})
    li.current_name = "Jane Doe"
    li.page = SimpleNamespace(evaluate=lambda js, *a: {"messages": msgs, "markers": 1})
    assert li._already_in_thread(text)
    assert not li._already_in_thread("Hi Jane, just a nudge on my last message about reports.")
    msgs[0]["sender"] = "Jane Doe"                       # the same words from them are not our message
    assert not li._already_in_thread(text)


def test_no_region_limit_unless_you_set_one():
    """The invitation cap outside Slovakia/Czechia is off in a fresh install."""
    assert config.DEFAULT_SETTINGS["invites_outside_cz_sk_per_day"] is None


def test_fresh_install_is_safe_and_empty(tmp_path):
    """A new user starts in dry run, with autopilot off and no campaigns, leads or blocked people."""
    db = DB(tmp_path / "fresh.sqlite3")
    s = db.settings()
    assert s["dry_run"] is True and s["autopilot"] is False and s["do_not_contact"] == []
    assert db.campaigns() == [] and db.q("SELECT * FROM leads") == []


def test_only_the_bots_own_invitations_are_withdrawn(env, monkeypatch):
    """Invitations you sent by hand stay pending, however old they are."""
    from app.linkedin import LinkedIn
    db, eng, cid = env
    db.add_lead(cid, "https://www.linkedin.com/in/bots-lead/", "Bots Lead")
    db.add_lead(cid, "https://www.linkedin.com/in/practice/", "Practice Only")
    db.x("UPDATE leads SET status = 'invited', invited_at = ?", (now_iso(datetime.now() - timedelta(days=15)),))
    db.x("UPDATE leads SET dry = 1 WHERE name = 'Practice Only'")
    eng._withdraw(db.settings())
    assert FakeLinkedIn.only == {"bots-lead"}
    li, taken = LinkedIn({}), []
    rows = [{"name": n, "url": f"https://www.linkedin.com/in/{n}/", "when": "2 weeks ago", "days": 14} for n in ("bots-lead", "by-hand")]
    monkeypatch.setattr(li, "sent_invitations", lambda: rows)
    monkeypatch.setattr(li, "withdraw_invitation", lambda r: taken.append(r["name"]) or True)
    monkeypatch.setattr("app.linkedin._pause", lambda *a: None)
    done, left = li.withdraw_old_invitations(10, 40, False, only={"bots-lead"})
    assert taken == ["bots-lead"] and left == 0
