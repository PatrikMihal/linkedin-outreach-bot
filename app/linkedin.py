"""Browser driver for LinkedIn, logged in with your own session cookies.

Everything goes through the normal web UI (no private API), one page at a time,
with human-ish pauses and typing. Only one browser runs at a time (BROWSER_LOCK)
because the persistent profile in .li-profile/ can't be opened twice.

LinkedIn changes its markup often. Selectors are kept in one place below and
fall back on aria-labels and visible text where possible. Run in dry-run mode
first (the default) to see what the bot would do before it sends anything.
"""
import html
import json
import logging
import os
import random
import re
import sys
import threading
import time
import unicodedata

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from . import config
from .templating import normalize_profile_url, profile_slug

log = logging.getLogger(__name__)

WINDOWS = sys.platform == "win32"
BROWSER_LOCK = threading.Lock()
BASE = "https://www.linkedin.com"
_SINGLETON = ("SingletonLock", "SingletonCookie", "SingletonSocket")


def _profile_owner_pid() -> int | None:
    """PID of the Chrome that holds the bot profile (its SingletonLock reads 'host-PID')."""
    try:
        target = os.readlink(config.PROFILE_DIR / "SingletonLock")
    except OSError:
        return None
    m = re.search(r"-(\d+)$", target)
    return int(m.group(1)) if m else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_profile_free(timeout: float = 20.0) -> None:
    """Wait for a Chrome still using the profile to exit, and clear a lock left by one
    that crashed. Starting a second Chrome on a profile in use makes it hand off to the
    old process, so page loads hang or the launch fails."""
    deadline = time.time() + timeout
    if WINDOWS:   # Chrome on Windows holds a file named "lockfile" that disappears when it exits
        while (config.PROFILE_DIR / "lockfile").exists() and time.time() < deadline:
            time.sleep(0.5)
        return
    while (pid := _profile_owner_pid()) is not None:
        if not _pid_alive(pid):
            for name in _SINGLETON:
                try:
                    (config.PROFILE_DIR / name).unlink()
                except FileNotFoundError:
                    pass
            log.info("Cleared a stale browser profile lock (process %s is gone)", pid)
            return
        if time.time() > deadline:
            log.warning("Browser profile still held by process %s after %.0fs", pid, timeout)
            return
        time.sleep(0.5)


class SessionInvalid(Exception):
    """Cookies missing or expired: the user must paste fresh ones."""


class Challenge(Exception):
    """LinkedIn shows a security check / CAPTCHA. A human must resolve it."""


# --- cookies ---------------------------------------------------------------------

def parse_cookies(raw: str) -> list[dict]:
    """Accepts a bare li_at value, a 'li_at=...; JSESSIONID=...' header, or a
    JSON export from a cookie extension (array of cookie objects)."""
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Paste your li_at cookie (or a cookie export).")
    cookies: list[dict] = []
    if raw.startswith("[") or raw.startswith("{"):
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("cookies", [data])
        for c in data:
            if "linkedin.com" not in c.get("domain", ".linkedin.com"):
                continue
            same = str(c.get("sameSite", "")).lower()
            cookie = {
                "name": c["name"],
                "value": c["value"],
                "domain": c.get("domain", ".linkedin.com"),
                "path": c.get("path", "/"),
                "secure": bool(c.get("secure", True)),
                "httpOnly": bool(c.get("httpOnly", False)),
            }
            if same in ("lax", "strict", "none", "no_restriction"):
                cookie["sameSite"] = {"lax": "Lax", "strict": "Strict"}.get(same, "None")
            exp = c.get("expirationDate") or c.get("expires")
            if isinstance(exp, (int, float)) and exp > 0:
                cookie["expires"] = float(exp)
            cookies.append(cookie)
    elif "=" in raw:
        for part in raw.split(";"):
            if "=" in part:
                name, value = part.strip().split("=", 1)
                cookies.append(_cookie(name.strip(), value.strip()))
    else:
        cookies.append(_cookie("li_at", raw))
    if not any(c["name"] == "li_at" for c in cookies):
        raise ValueError("No li_at cookie found. It is the one that keeps you logged in.")
    return cookies


def _cookie(name: str, value: str) -> dict:
    domain = ".www.linkedin.com" if name == "JSESSIONID" else ".linkedin.com"
    return {"name": name, "value": value, "domain": domain, "path": "/",
            "secure": True, "httpOnly": name == "li_at", "sameSite": "None"}


def load_session() -> dict | None:
    if not config.SESSION_PATH.exists():
        return None
    return json.loads(config.SESSION_PATH.read_text())


def save_session(cookies: list[dict], user_agent: str = "") -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = load_session() or {}
    data.update({"cookies": cookies, "user_agent": user_agent or data.get("user_agent", ""),
                 "inject": True, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    tmp = config.SESSION_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(config.SESSION_PATH)


def clear_session() -> None:
    config.SESSION_PATH.unlink(missing_ok=True)


# --- page scripts ----------------------------------------------------------------

TOP_CARD_JS = r"""() => {
  // LinkedIn's class names are obfuscated and the name heading moved from h1 to h2,
  // so anchor on the page title ("(3) Jane Doe | LinkedIn") and the heading matching it.
  const main = document.querySelector('main') || document.body;
  const titleName = document.title.replace(/^\(\d+\+?\)\s*/, '').replace(/\s*\|\s*LinkedIn\s*$/i, '').trim();
  const heads = [...main.querySelectorAll('h1, h2')];
  const words = t => t.toLowerCase().replace(/[^\p{L}\p{N} ]+/gu, ' ').split(/\s+/).filter(Boolean);
  const tw = words(titleName);
  const sameName = h => { const w = words(h.innerText); return tw.length && w.length && w[0] === tw[0] && w.at(-1) === tw.at(-1); };
  // Headings can carry extras the title lacks, e.g. "Ewa (Malá) Żółwińska".
  const nameEl = heads.find(h => h.innerText.trim() === titleName) || heads.find(sameName)
              || main.querySelector('h1') || heads[0];
  document.querySelectorAll('[data-ob-card]').forEach(e => e.removeAttribute('data-ob-card'));
  const card = nameEl ? (nameEl.closest('section') || nameEl.parentElement) : null;
  if (card) card.setAttribute('data-ob-card', '1');
  const heading = nameEl ? nameEl.innerText.trim() : '';
  const name = titleName || heading;
  const top = card ? card.innerText : '';
  const lines = top.split('\n').map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
  let i = lines.indexOf(heading); if (i < 0) i = 0;
  const skip = l => /^[·•]/.test(l) || /^(1st|2nd|3rd\+?)$/.test(l) || /degree connection/i.test(l)
                 || /^\(?(he|she|they)\s*\//i.test(l) || l === name || l === heading || /^Verified/i.test(l);
  const headline = lines.slice(i + 1).find(l => !skip(l)) || '';
  const ci = lines.findIndex(l => /^Contact info$/i.test(l));
  let location = '';
  for (let k = ci - 1; ci > 0 && k > i; k--) {
    if (!skip(lines[k]) && lines[k] !== headline) { location = lines[k]; break; }
  }
  const deg = top.match(/[·•]\s*(1st|2nd|3rd)/) || top.match(/\b(1st|2nd|3rd)\b\s+degree/i);
  const sec = re => [...main.querySelectorAll('section')].find(s => re.test(s.innerText || ''));
  const about = sec(/^\s*About\b/), exp = sec(/^\s*Experience\b/);
  return {
    name, headline, location, found: !!card,
    degree: deg ? deg[1] : '',
    text: [top, about ? about.innerText : '', exp ? exp.innerText : ''].join('\n\n').slice(0, 5000),
  };
}"""

# Each group of messages in a conversation carries screen-reader text
# "<Name> sent the following message(s)". Ignores the inbox list on the left.
SENDERS_JS = r"""() => {
  const names = new Set();
  for (const el of document.querySelectorAll('main *')) {
    if (el.children.length || el.closest('[aria-label="Conversation List"]')) continue;
    const m = (el.textContent || '').trim().match(/^(.+?) sent the following messages?\b/);
    if (m) names.add(m[1].trim());
  }
  return {names: [...names]};
}"""

# People-search results: each result is one link holding "Name • 2nd", the headline
# and sometimes the location. Mutual-connection names under a result are plain links
# without a degree marker, so they're skipped.
SEARCH_JS = r"""(max) => {
  const out = [], seen = new Set();
  for (const a of document.querySelectorAll('main a[href*="/in/"]')) {
    const m = a.href.match(/linkedin\.com\/in\/([^/?#]+)/);
    const t = a.innerText || '';
    if (!m || !/[•·]\s*(1st|2nd|3rd\+?)/.test(t) || seen.has(m[1])) continue;
    const lines = t.split('\n').map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
    const name = (lines[0] || '').replace(/\s*[•·].*$/, '').trim();
    if (!name || /^LinkedIn Member$/i.test(name)) continue;
    seen.add(m[1]);
    const di = lines.findIndex(l => /(1st|2nd|3rd)/.test(l));
    const headline = lines.slice(di + 1).find(l => !/^[•·]/.test(l)) || '';
    // The line after the headline is the location, unless the card skips it.
    const next = headline ? lines[lines.indexOf(headline, di + 1) + 1] || '' : '';
    const location = /^(Connect|Follow|Message|Pending|View profile)$|^(Current|Past|Skills|Summary):|mutual connection/i
      .test(next) ? '' : next;
    out.push({slug: m[1], name, headline, location, degree: (t.match(/(1st|2nd|3rd)/) || [''])[0]});
    if (out.length >= max) break;
  }
  return out;
}"""

# Jobs search: each job card has a componentkey that contains its job id.
JOB_IDS_JS = r"""() => {
  const ids = [];
  for (const el of document.querySelectorAll('[componentkey]')) {
    const v = el.getAttribute('componentkey') || '';
    const m = /job/i.test(v) && v.match(/(\d{9,11})/);
    if (m && !ids.includes(m[1])) ids.push(m[1]);
  }
  return ids;
}"""

# Job posting: the page title is "TITLE | COMPANY | LinkedIn"; the hiring team sits in the
# box around the "Meet the hiring team" heading, each person as a /in/ link.
JOB_JS = r"""() => {
  // Only people listed AFTER the "Meet the hiring team" heading count; postings without a
  // hiring team still show "People you can reach out to" (alumni, network), which we skip.
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node, head = null;
  while ((node = walker.nextNode())) {
    if (/^\s*Meet the hiring team\s*$/i.test(node.textContent)) { head = node; break; }
  }
  const people = new Map();
  if (head) {
    let box = head.parentElement;
    for (let i = 0; i < 8 && box && !box.querySelector('a[href*="/in/"]'); i++) box = box.parentElement;
    for (const a of box ? box.querySelectorAll('a[href*="/in/"]') : []) {
      if (!(head.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      // the person's row: the smallest ancestor whose text has the degree marker
      let row = a;
      while (row && row !== box && !/[•·]\s*(1st|2nd|3rd)/.test(row.innerText || '')) row = row.parentElement;
      const text = ((row && row !== box ? row : a).innerText || '').replace(/\s+/g, ' ').trim();
      const href = a.href.split('?')[0];
      if (text && (!people.has(href) || text.length < people.get(href).length)) people.set(href, text.slice(0, 200));
    }
  }
  const main = (document.querySelector('main') || document.body).innerText || '';
  const loc = (main.match(/^(.+?) · \d+\s+(?:minute|hour|day|week|month)s? ago/m) || ['', ''])[1];
  return {doc_title: document.title, people: [...people.entries()], location: loc.trim(),
          description: main.slice(0, 6000)};
}"""

# Conversation list rows, top to bottom (nested <li>s are menu items). LinkedIn only draws the
# rows near the visible part, so undrawn rows come back as null. The h3 is the other person's
# name; the preview of the newest message starts with "You:" when you sent text and "You sent"
# for a file (a file you sent is not their reply).
INBOX_ITEMS_JS = r"""() => {
  const list = document.querySelector("[aria-label='Conversation List']");
  if (!list) return [];
  return [...list.querySelectorAll('li')].filter(li => !li.parentElement.closest('li')).map(li => {
    const h = li.querySelector('h3');
    if (!h || !h.innerText.trim()) return null;
    const time = li.querySelector('time');
    let text = (li.innerText || '').replace(/\s+/g, ' ').replace(/ ?\. Press return to go to conversation.*$/, '').trim();
    const when = time ? time.innerText.trim() : '';
    const at = when ? text.lastIndexOf(when) : -1;
    // unread rows end with the badge text "1 1 new notification"
    const preview = (at >= 0 ? text.slice(at + when.length) : text.slice(h.innerText.trim().length))
      .replace(/\s*(\d+\s+)*\d+\s+new notifications?\s*$/i, '').trim();
    return {name: h.innerText.trim(), from_me: /^You(:|\s+(sent|reacted|shared)\b)/.test(preview),
            preview: preview.slice(0, 600)};
  });
}"""

# Bring conversation row i into view so LinkedIn draws it; returns how many rows exist.
INBOX_SCROLL_JS = r"""(i) => {
  const list = document.querySelector("[aria-label='Conversation List']");
  const rows = list ? [...list.querySelectorAll('li')].filter(li => !li.parentElement.closest('li')) : [];
  if (rows.length) rows[Math.min(i, rows.length - 1)].scrollIntoView({block: 'center', behavior: 'instant'});
  return rows.length;
}"""

# Every message in the open conversation, oldest first. Each message has an options
# button labelled "Options for the message from <First name>: <start of text>"; the
# "<Full Name> sent the following messages" markers give the full sender name.
THREAD_JS = r"""() => {
  const out = []; let sender = null, markers = 0;
  const nodes = document.querySelectorAll('main span, main svg[aria-label^="Options for the message from"]');
  for (const n of nodes) {
    if (n.closest('[aria-label="Conversation List"]')) continue;
    if (n.tagName.toLowerCase() === 'svg') {
      const m = n.getAttribute('aria-label').match(/^Options for the message from (.+?): ([\s\S]*)$/);
      if (m) out.push({sender: sender || m[1], first: m[1], text: m[2]});
      continue;
    }
    if (n.children.length) continue;
    const m = (n.textContent || '').trim().match(/^(.+?) sent the following messages?\b/);
    if (m) { sender = m[1].trim(); markers++; }
  }
  return {messages: out, markers};
}"""

# Sent invitations: each row has a link "Withdraw invitation sent to <Name>", the person's
# profile link and "Sent 3 days ago".
SENT_ROWS_JS = r"""() => [...document.querySelectorAll('main a[aria-label^="Withdraw invitation sent to"]')].map((a, i) => {
  let card = a;
  for (let k = 0; k < 10 && card && !(card.querySelector('a[href*="/in/"]') && /Sent /.test(card.innerText || '')); k++) card = card.parentElement;
  const p = card && card.querySelector('a[href*="/in/"]');
  return {i, name: a.getAttribute('aria-label').replace(/^Withdraw invitation sent to\s*/, '').trim(),
          url: p ? p.href.split('?')[0] : '',
          when: card ? ((card.innerText || '').match(/Sent ([^\n]+)/) || ['', ''])[1].trim() : ''};
})"""


def sent_age_days(when: str) -> float | None:
    """'13 hours ago' -> 0.5, 'yesterday' -> 1, '3 days ago' -> 3, '2 weeks ago' -> 14, '1 month ago' -> 30."""
    w = (when or "").lower().strip()
    if re.search(r"\b(just now|today|minute|hour|second)", w):
        return 0.5
    if "yesterday" in w:
        return 1
    m = re.search(r"(\d+|an?|one)\s+(day|week|month|year)", w)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an", "one") else int(m.group(1))
    return n * {"day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)]


LINKS_JS = r"""(max) => {
  const out = [], seen = new Set();
  for (const a of document.querySelectorAll('main a[href*="/in/"]')) {
    const m = a.href.match(/linkedin\.com\/in\/([^/?#]+)/);
    if (!m || seen.has(m[1])) continue;
    const box = a.closest('li') || a.parentElement;
    const lines = (box ? box.innerText : a.innerText).split('\n').map(s => s.trim()).filter(Boolean);
    const name = (a.innerText.split('\n')[0] || lines[0] || '').trim();
    if (!name || /^LinkedIn Member$/i.test(name)) continue;
    seen.add(m[1]);
    const headline = lines.find(l => l !== name && !/^(•|·)?\s*(1st|2nd|3rd)/.test(l)
                                   && !/^View .* profile$/i.test(l) && !/^(Connect|Message|Follow)$/.test(l)) || '';
    out.push({slug: m[1], name, headline});
    if (out.length >= max) break;
  }
  return out;
}"""


def _pause(lo: float = 1.2, hi: float = 3.0) -> None:
    time.sleep(random.uniform(lo, hi))


class LinkedIn:
    """Use as a context manager: `with LinkedIn(settings) as li: li.open_profile(url)`."""

    def __init__(self, settings: dict, headless: bool | None = None):
        self.settings = settings
        self.headless = settings.get("headless", True) if headless is None else headless
        self._pw = None
        self.ctx = None
        self.page = None
        self.current_name = ""
        self.reply_text = ""  # what the lead wrote in the conversation send_message() last opened
        self.invite_pending = False

    # -- lifecycle -----------------------------------------------------------------
    def __enter__(self):
        if not BROWSER_LOCK.acquire(timeout=900):
            raise RuntimeError("Browser busy for 15 minutes; giving up.")
        try:
            self._start()
        except BaseException:
            self._stop()
            BROWSER_LOCK.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self._stop()
        finally:
            BROWSER_LOCK.release()

    def _start(self) -> None:
        session = load_session()
        config.PROFILE_DIR.mkdir(exist_ok=True)
        ua = (session or {}).get("user_agent") or self.settings.get("user_agent") or config.DEFAULT_USER_AGENT
        self._pw = sync_playwright().start()
        kwargs = dict(
            headless=self.headless,
            user_agent=ua,
            locale="en-US",
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        channel = self.settings.get("browser_channel") or None
        _wait_profile_free()
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(str(config.PROFILE_DIR), channel=channel, **kwargs)
        except PlaywrightError as e:
            # Usually the previous Chrome on this profile hadn't finished exiting. Retry the
            # same browser once; switching to bundled Chromium would not read Chrome's cookies.
            log.warning("Browser launch failed, retrying once: %s", str(e).splitlines()[0][:300])
            time.sleep(8)
            _wait_profile_free()
            self.ctx = self._pw.chromium.launch_persistent_context(str(config.PROFILE_DIR), channel=channel, **kwargs)
        if session and session.get("cookies"):
            existing = {c["name"]: c["value"] for c in self.ctx.cookies(BASE)}
            # Pasted cookies win once (right after saving); afterwards the profile
            # keeps LinkedIn's own rotated cookies, and only li_at is re-asserted.
            wanted = [c for c in session["cookies"]
                      if session.get("inject") or c["name"] == "li_at" and existing.get("li_at") != c["value"]]
            if wanted:
                self.ctx.add_cookies(wanted)
            if session.get("inject"):
                session["inject"] = False
                config.SESSION_PATH.write_text(json.dumps(session, indent=2))
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(20000)

    def _stop(self) -> None:
        for closer in (lambda: self.ctx and self.ctx.close(), lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:
                pass
        # Hold the browser lock until Chrome has really exited, so the next job
        # doesn't start a second Chrome on a profile that is still in use.
        _wait_profile_free(timeout=15)

    # -- navigation -------------------------------------------------------------------
    def goto(self, url: str) -> None:
        try:
            self.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError as e:
            if "ERR_TOO_MANY_REDIRECTS" in str(e):  # what LinkedIn does with a dead li_at
                raise SessionInvalid("LinkedIn session expired or cookies invalid.") from e
            raise
        _pause(2.0, 4.0)
        self._check_blocked()

    def _check_blocked(self) -> None:
        url = self.page.url
        if any(p in url for p in ("/login", "/authwall", "/uas/", "/signup")):
            raise SessionInvalid("LinkedIn session expired or cookies invalid.")
        # Messaging pages always embed an invisible reCAPTCHA Enterprise "anchor" iframe for
        # background scoring; only a checkpoint page or a visible challenge counts.
        challenge = self.page.locator(
            "#captcha-internal, iframe[src*='recaptcha'][src*='bframe'], iframe[src*='arkoselabs'], "
            "iframe[src*='funcaptcha'], iframe[title*='challenge' i]")
        visible = any(challenge.nth(i).is_visible() for i in range(min(challenge.count(), 5)))
        if "/checkpoint/" in url or visible:
            raise Challenge("LinkedIn is showing a security check. Open LinkedIn in your browser and complete it.")

    def check_session(self) -> dict:
        if not load_session():
            raise SessionInvalid("No session saved yet.")
        self.goto(f"{BASE}/in/me/")
        info = self.page.evaluate(TOP_CARD_JS)
        return {"ok": True, "name": info["name"], "headline": info["headline"],
                "profile_url": normalize_profile_url(self.page.url) or self.page.url}

    # -- profile ----------------------------------------------------------------------
    def _card(self):
        # Marked by TOP_CARD_JS (data-ob-card) on the section holding the person's name.
        return self.page.locator("[data-ob-card]").first

    def _names_lead(self, label: str) -> bool:
        """True if an 'Invite <name> to connect' label is about the profile we're on,
        never a 'People you may know' suggestion elsewhere on the page."""
        m = re.match(r"Invite (.+) to connect", label or "")
        if not m or not self.current_name:
            return False
        return self._same_person(m.group(1))

    def _invite_for_lead(self, scope):
        loc = scope.locator("[aria-label^='Invite'][aria-label$='to connect']")
        for i in range(min(loc.count(), 10)):
            el = loc.nth(i)
            if el.is_visible() and self._names_lead(el.get_attribute("aria-label")):
                return el
        return None

    def _first_visible(self, *locators, timeout: float = 0):
        deadline = time.time() + timeout
        while True:
            for loc in locators:
                try:
                    n = loc.count()
                except PlaywrightError:
                    continue
                for i in range(min(n, 5)):
                    el = loc.nth(i)
                    if el.is_visible():
                        return el
            if time.time() >= deadline:
                return None
            time.sleep(0.4)

    def open_profile(self, url: str) -> dict:
        self.goto(url)
        try:
            self.page.wait_for_selector("main h1, main h2", timeout=15000)
        except PlaywrightTimeout:
            self._check_blocked()
            raise RuntimeError("Profile did not load (no name heading).")
        _pause(1.0, 2.0)
        info = self.page.evaluate(TOP_CARD_JS)
        if not info["found"]:
            raise RuntimeError("Could not find the profile header; LinkedIn may have changed its layout.")
        self.current_name = info["name"]
        self.page.mouse.wheel(0, random.randint(300, 900))  # a person scrolls a bit
        _pause(1.5, 3.5)
        self.page.mouse.wheel(0, -2000)
        card = self._card()
        info["pending"] = self._first_visible(
            card.locator("button[aria-label^='Pending']"), card.get_by_role("button", name=re.compile(r"^Pending$"))
        ) is not None
        info["can_message"] = self._message_button() is not None
        return info

    def _connect_button(self):
        card = self._card()
        direct = self._invite_for_lead(card) or self._first_visible(
            card.locator("a[href*='/preload/custom-invite/']"),
            card.get_by_role("button", name=re.compile(r"^Connect$")),
        )
        if direct:
            return direct
        more = self._first_visible(card.locator("button[aria-label='More actions']"),
                                   card.locator("button[aria-label='More']"),
                                   card.get_by_role("button", name=re.compile(r"^More$")))
        if not more:
            return None
        more.click()
        _pause(0.8, 1.6)
        # A sent invitation shows up in this menu as "Pending" / "Withdraw invitation".
        self.invite_pending = self._first_visible(
            self.page.get_by_role("menuitem", name=re.compile(r"Pending|Withdraw", re.I)),
            self.page.locator("[role='menu'], .artdeco-dropdown__content--is-open").get_by_text(
                re.compile(r"^\s*(Pending|Withdraw)", re.I)),
            timeout=1) is not None
        # The dropdown renders outside the card, so only accept an item that names this person
        # (or a plain "Connect" item inside an open menu).
        btn = self._invite_for_lead(self.page)
        if not btn:
            menu = self.page.locator(".artdeco-dropdown__content--is-open, [role='menu']")
            btn = self._first_visible(
                menu.locator("[role='menuitem']").filter(has_text=re.compile(r"^\s*Connect\s*$")),
                menu.get_by_role("button", name=re.compile(r"^Connect$")),
                timeout=2,
            )
        if not btn:
            self.page.keyboard.press("Escape")
        return btn

    def _message_button(self):
        card = self._card()
        return self._first_visible(
            card.get_by_role("button", name=re.compile(r"^Message\b(?!ing)")),
            card.locator("a[href*='/messaging/compose']"),
            card.get_by_role("button", name=re.compile(r"^Message$")),
        )

    def _type(self, locator, text: str) -> None:
        locator.click()
        for i, line in enumerate(text.split("\n")):
            if i:
                self.page.keyboard.press("Shift+Enter")
            self.page.keyboard.type(line, delay=random.randint(25, 70))
        _pause(0.6, 1.4)

    def _invite_dialog(self):
        # A native <dialog open>. LinkedIn also keeps a notifications <dialog> open
        # permanently, so pick ours by its wording.
        return self.page.locator("dialog[open], [role='dialog']").filter(
            has_text=re.compile(r"Add a note|Send without a note|your invitation|their email", re.I)).first

    def _open_invite_dialog(self, btn):
        btn.click()
        dlg = self._invite_dialog()
        try:
            dlg.wait_for(state="visible", timeout=12000)
        except PlaywrightTimeout:
            return None
        _pause(0.8, 1.6)
        return dlg

    def send_invite(self, note: str | None, allow_without_note: bool, dry_run: bool,
                    rehearse: bool = False) -> str:
        """Returns: sent | sent_without_note | dry | rehearsed | no_connect | email_required |
        note_limit | failed.

        dry_run: find the Connect button only. rehearse: open the dialog, type the note,
        check Send is enabled, then dismiss without sending."""
        self.invite_pending = False
        btn = self._connect_button()
        if not btn:
            if self.invite_pending:
                self.page.keyboard.press("Escape")
                return "pending"
            return "no_connect"
        if dry_run and not rehearse:
            self.page.keyboard.press("Escape")
            return "dry"
        dlg = self._open_invite_dialog(btn)
        if not dlg:
            if self._limit_hit():
                self._dismiss()
                return "limit"
            return "failed"
        if dlg.locator("input[type='email'], input[name='email']").count():
            self._dismiss(dlg)
            return "email_required"

        if note:
            add = self._first_visible(dlg.get_by_text("Add a note", exact=True),
                                      dlg.get_by_role("button", name=re.compile(r"^Add a note$")), timeout=4)
            if add:
                add.click()
                _pause(1.0, 2.0)
                box = self._first_visible(dlg.locator("textarea"), dlg.locator("[contenteditable='true']"),
                                          dlg.locator("[role='textbox']"), timeout=6)
                if box:
                    self._type(box, note)
                    send = self._first_visible(dlg.get_by_role("button", name=re.compile(r"^Send( invitation| now)?$")),
                                               timeout=3)
                    if not send or not send.is_enabled():
                        self._dismiss(dlg)
                        return "failed"
                    if rehearse:
                        self._dismiss(dlg)
                        return "rehearsed"
                    send.click()
                    return self._after_send(dlg, "sent")
            # No typing box: LinkedIn showed the "personalized invitations used up" upsell.
            self._dismiss(dlg)
            if not allow_without_note:
                return "note_limit"
            btn = self._connect_button()
            dlg = self._open_invite_dialog(btn) if btn else None
            if not dlg:
                return "note_limit"

        send_plain = self._first_visible(dlg.get_by_role("button", name=re.compile(r"^Send without a note$")),
                                         dlg.get_by_role("button", name=re.compile(r"^Send$")), timeout=4)
        if not send_plain:
            self._dismiss(dlg)
            return "failed"
        if rehearse:
            self._dismiss(dlg)
            return "rehearsed"
        send_plain.click()
        return self._after_send(dlg, "sent_without_note" if note else "sent")

    def _limit_hit(self) -> bool:
        """LinkedIn's own cap: 'You've reached the weekly invitation limit' and similar."""
        time.sleep(1.5)
        return self.page.evaluate(r"""() => [...document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog]')]
            .filter(d => d.getBoundingClientRect().width)
            .some(d => /invitation limit|weekly limit|reached the (weekly )?limit|too many (pending )?invitations|limit for invitations/i
                       .test(d.innerText || ''))""")

    def _after_send(self, dlg, ok: str) -> str:
        if self._limit_hit():
            self._dismiss()
            return "limit"
        return ok if self._dialog_closed(dlg) else "failed"

    def _dialog_closed(self, dlg) -> bool:
        try:
            dlg.wait_for(state="hidden", timeout=8000)
            _pause(1.0, 2.0)
            return True
        except PlaywrightTimeout:
            self._dismiss(dlg)
            return False

    def _dismiss(self, dlg=None) -> None:
        scope = dlg if dlg is not None else self.page
        btn = self._first_visible(scope.locator("button[aria-label='Dismiss']"),
                                  scope.get_by_role("button", name=re.compile(r"^(Cancel|Close)$")))
        if btn:
            btn.click()
        else:
            self.page.keyboard.press("Escape")
        _pause(0.5, 1.0)

    def send_message(self, text: str, dry_run: bool, expect_history: bool = False,
                     known_texts: list[str] | None = None) -> str:
        """Returns: sent | dry | replied | no_message | unreadable | failed.

        Opens the full-page conversation (the popup chat doesn't render reliably),
        reads who has written in it, and never sends once the lead has replied."""
        btn = self._message_button()
        if not btn:
            return "no_message"
        href = btn.get_attribute("href") or ""
        if "/messaging/" in href:
            href = re.sub(r"&?interop=msgOverlay", "", href)
            self.goto(href if href.startswith("http") else BASE + href)
        else:
            btn.click()
        box = self._first_visible(self.page.locator("[role='textbox'][contenteditable='true']"), timeout=12)
        _pause(2.5, 4.0)  # let the conversation history load
        senders = self.page.evaluate(SENDERS_JS)
        self.reply_text = "\n".join(
            html.unescape(html.unescape(m["text"])).strip()
            for m in self.page.evaluate(THREAD_JS)["messages"] if self._same_person(m["sender"]))[:4000]
        if any(self._same_person(n) for n in senders["names"]):
            return "replied"
        verdict = self._check_history(known_texts or [])
        if verdict:
            return verdict
        if expect_history and not senders["names"]:
            # We messaged them before but can't see who wrote what: the page changed in a
            # way that could hide a reply too, so don't risk a follow-up.
            return "unreadable"
        if not box:
            return "failed"
        if self._already_in_thread(text):
            # Sent before but not recorded (e.g. the bot was stopped right after clicking Send).
            return "already_sent"
        if dry_run:
            return "dry"
        self._type(box, text)
        send = self._first_visible(
            self.page.locator("button[type='submit']").filter(has_text=re.compile(r"^\s*Send\s*$")),
            self.page.get_by_role("button", name=re.compile(r"^Send$")),
            timeout=3,
        )
        if not send or not send.is_enabled():
            box.click()
            self.page.keyboard.press("ControlOrMeta+A")
            self.page.keyboard.press("Delete")  # don't leave a half-written draft behind
            return "failed"
        send.click()
        _pause(2.0, 3.5)
        return "sent"

    @staticmethod
    def _norm(t: str) -> str:
        # Labels come HTML-escaped ("you&#39;re") and may be cut off with an ellipsis.
        t = unicodedata.normalize("NFC", html.unescape(html.unescape(t or "")))
        t = t.replace("\u2019", "'").replace("\u2026", "").replace("...", "")
        return re.sub(r"\s+", " ", t).strip().lower()

    def _check_history(self, known_texts: list[str]) -> str | None:
        """'replied' if the lead wrote anything, 'manual_history' if the conversation has a
        message from you that this bot didn't send (you already reached out yourself)."""
        thread = self.page.evaluate(THREAD_JS)
        msgs = thread["messages"]
        if not msgs:
            # Markers but no readable messages: the layout changed. Only safe if this is
            # a brand-new conversation.
            return "manual_history" if thread["markers"] and not known_texts else None
        known = [self._norm(k) for k in known_texts if k]
        for m in msgs:
            if self._same_person(m["sender"]):
                return "replied"
            start = self._norm(m["text"])[:40]
            if len(start) >= 8 and not any(k.startswith(start) or start.startswith(k[:40]) for k in known):
                return "manual_history"
        return None

    def _already_in_thread(self, text: str) -> bool:
        """True if the open conversation already holds this message from you. Compares how messages
        start (45 characters, line breaks and quotes evened out), so texts with several paragraphs match too."""
        probe = self._norm(text)[:45]
        if len(probe) < 10:
            return False
        for m in self.page.evaluate(THREAD_JS)["messages"]:
            t = self._norm(m["text"])
            if not self._same_person(m["sender"]) and (t.startswith(probe) or len(t) >= 20 and probe.startswith(t)):
                return True
        return False

    def _same_person(self, name: str) -> bool:
        a = re.sub(r"\W+", " ", name or "").lower().split()
        b = re.sub(r"\W+", " ", self.current_name or "").lower().split()
        return bool(a) and bool(b) and a[0] == b[0] and (len(a) < 2 or len(b) < 2 or a[-1] == b[-1])

    # -- lists ------------------------------------------------------------------------
    def recent_connections(self, scrolls: int = 4) -> set[str]:
        self.goto(f"{BASE}/mynetwork/invite-connect/connections/")
        slugs: set[str] = set()
        for i in range(scrolls + 1):
            for item in self.page.evaluate(LINKS_JS, 400):
                slugs.add(item["slug"].lower())
            if i == scrolls:
                break
            # The page scrolls inside <main>, so a plain mouse wheel does nothing; bringing the
            # last person into view loads the next 10-20.
            self.page.evaluate("""() => { const a = [...document.querySelectorAll('main a[href*="/in/"]')];
                if (a.length) a[a.length - 1].scrollIntoView({block: 'center', behavior: 'instant'}); }""")
            _pause(1.5, 2.5)
        return slugs

    def _inbox_rows(self, limit: int) -> list[dict]:
        """The newest `limit` conversations, walked row by row. Scrolling in big jumps skips
        rows, because LinkedIn only draws the ones near the visible part of the list."""
        # /messaging/ opens the newest conversation and marks it read; the compose page doesn't.
        self.goto(f"{BASE}/messaging/thread/new/")
        lst = self.page.locator("[aria-label='Conversation List']").first
        try:
            lst.wait_for(state="visible", timeout=15000)
        except PlaywrightTimeout:
            return []
        _pause(1.5, 2.5)
        rows: dict[int, dict] = {}
        i, stuck = 0, 0
        while i < limit:
            total = self.page.evaluate(INBOX_SCROLL_JS, i)
            _pause(0.4, 0.7)
            if i >= total:  # end of what is loaded
                more = self.page.locator("button:has-text('Load more conversations')")
                if more.count() and more.first.is_visible():
                    more.first.click()
                _pause(1.5, 2.5)
                stuck += 1
                if stuck >= 3:
                    break
                continue
            stuck = 0
            for k, row in enumerate(self.page.evaluate(INBOX_ITEMS_JS)):
                if row and k < limit:
                    rows[k] = row
            i += 4
        return [rows[k] for k in sorted(rows)]

    def inbox_names(self, limit: int = 400) -> list[str]:
        """Names of the people you have conversations with (names only, no message text)."""
        return sorted({r["name"] for r in self._inbox_rows(limit)})

    def inbox_threads(self, limit: int = 80) -> list[dict]:
        """Recent conversations as {name, from_me, preview}: from_me is False when the newest
        message came from the other person."""
        seen: dict[str, dict] = {}
        for r in self._inbox_rows(limit):
            seen.setdefault(r["name"], r)
        return list(seen.values())

    def their_messages(self, name: str) -> list[str] | None:
        """What this person wrote, oldest first; None if the conversation couldn't be read.
        Call right after inbox_threads(), and only for conversations whose newest message is
        yours: those are already read, so opening them doesn't change anything."""
        row = self.page.locator("[aria-label='Conversation List'] li").filter(
            has=self.page.locator("h3", has_text=re.compile(rf"^\s*{re.escape(name)}\s*$"))).first
        try:
            row.scroll_into_view_if_needed(timeout=4000)
            row.locator("h3").first.click(timeout=4000)
        except PlaywrightError:
            return None
        _pause(3.0, 4.5)
        self._check_blocked()
        msgs = self.page.evaluate(THREAD_JS)["messages"]
        self.current_name = name
        if not msgs:
            return None
        return [html.unescape(html.unescape(m["text"])).strip() for m in msgs if self._same_person(m["sender"])]

    def sent_invitations(self, max_scrolls: int = 30) -> list[dict]:
        """All pending invitations you sent, newest first: {name, url, when, days}."""
        self.goto(f"{BASE}/mynetwork/invitation-manager/sent/")
        _pause(2.0, 3.5)
        rows, stuck = [], 0
        for _ in range(max_scrolls):
            rows = self.page.evaluate(SENT_ROWS_JS)
            n = len(rows)
            # the list scrolls inside <main>; reaching its end loads the next 20
            self.page.evaluate("() => { const m = document.querySelector('main'); if (m) m.scrollTop = m.scrollHeight; "
                               "window.scrollTo(0, document.body.scrollHeight); }")
            _pause(1.8, 2.8)
            stuck = stuck + 1 if len(self.page.evaluate(SENT_ROWS_JS)) == n else 0
            if stuck >= 2:
                break
        rows = self.page.evaluate(SENT_ROWS_JS)
        for r in rows:
            r["days"] = sent_age_days(r["when"])
        return rows

    def withdraw_invitation(self, row: dict) -> bool:
        """Withdraw one pending invitation from the Sent page (already open). True when its row is gone."""
        link = self.page.locator(f'main a[aria-label="Withdraw invitation sent to {row["name"]}"]')
        if row.get("url"):   # two people can share a name: pick the row whose card links this profile
            cards = [i for i in range(link.count()) if link.nth(i).evaluate(
                "(a, u) => { let c = a; for (let k = 0; k < 10 && c; k++) { c = c.parentElement; "
                "if (c && c.querySelector('a[href*=\"/in/\"]')) return c.querySelector('a[href*=\"/in/\"]').href.split('?')[0] === u; } return false; }",
                row["url"])]
            link = link.nth(cards[0]) if cards else link.first
        else:
            link = link.first
        if not link.count():
            return False
        link.scroll_into_view_if_needed(timeout=5000)
        before = self.page.locator('main a[aria-label^="Withdraw invitation sent to"]').count()
        link.click()
        _pause(1.0, 2.0)
        # LinkedIn confirms in a native <dialog>: "If you withdraw now, you won't be able to resend
        # to this person for up to 3 weeks." [Cancel] [Withdraw]
        dlg = self._first_visible(self.page.locator("dialog[open], [role='alertdialog'], [role='dialog']"), timeout=4)
        if dlg:
            btn = dlg.locator("button, [role='button']").filter(has_text=re.compile(r"^\s*Withdraw\s*$", re.I))
            if not btn.count():
                self.page.keyboard.press("Escape")
                return False
            btn.first.click()
            _pause(1.5, 2.5)
        after = self.page.locator('main a[aria-label^="Withdraw invitation sent to"]').count()
        gone = after < before or not self.page.locator(f'main a[aria-label="Withdraw invitation sent to {row["name"]}"]').count()
        return bool(gone)

    def withdraw_old_invitations(self, older_than_days: float, limit: int, dry_run: bool,
                                 only: set[str] | None = None) -> tuple[list[dict], int | None]:
        """Withdraw up to `limit` invitations older than `older_than_days`, oldest first.
        `only` holds the profile slugs that may be withdrawn (None = everyone).
        Returns (withdrawn rows, how many old ones were left over). The second value is None when the
        page listed no invitations at all, because that can also mean it didn't load."""
        rows = self.sent_invitations()
        if not rows:
            return [], None
        if only is not None:
            rows = [r for r in rows if (profile_slug(r.get("url") or "") or "") in only]
        if older_than_days <= 0:   # every pending invitation, whatever its age
            old = rows[::-1]
        else:
            old = [r for r in rows if r["days"] is not None and r["days"] >= older_than_days][::-1]
        done = []
        for r in old[:limit]:
            if dry_run:
                done.append(r)
                continue
            if self.withdraw_invitation(r):
                done.append(r)
            _pause(3.0, 6.0)
        return done, max(0, len(old) - limit)

    def search_jobs(self, search_url: str, max_jobs: int) -> list[str]:
        """Job ids from a LinkedIn Jobs search (job cards carry them in componentkey)."""
        if "linkedin.com/jobs/search" not in search_url:
            raise ValueError("Use a LinkedIn Jobs search URL (linkedin.com/jobs/search/...).")
        self.goto(search_url)
        _pause(4, 6)
        ids: list[str] = []
        for _ in range(4):
            for jid in self.page.evaluate(JOB_IDS_JS):
                if jid not in ids:
                    ids.append(jid)
            if len(ids) >= max_jobs:
                break
            self.page.mouse.move(300, 500)
            self.page.mouse.wheel(0, 2500)
            _pause(1.5, 3.0)
        return ids[:max_jobs]

    def job_details(self, job_id: str) -> dict:
        """Title, company, location, description and the "Meet the hiring team" people."""
        self.goto(f"{BASE}/jobs/view/{job_id}/")
        _pause(3, 5)
        self.page.mouse.wheel(0, 1200)
        _pause(1.0, 2.0)
        d = self.page.evaluate(JOB_JS)
        parts = [p.strip() for p in (d["doc_title"] or "").split("|")]
        people = []
        for href, text in d["people"]:
            m = re.match(r"(.+?)\s*[•·]\s*(1st|2nd|3rd)\+?\s*(.*)", text)
            name, degree, rest = (m.group(1), m.group(2), m.group(3)) if m else (text, "", "")
            headline = re.sub(r"\s*(Job poster|Message|Connect|Follow)\b.*$", "", rest).strip()
            people.append({"profile_url": normalize_profile_url(href) or href, "name": name.strip(),
                           "headline": headline, "degree": degree, "poster": "Job poster" in text})
        people.sort(key=lambda p: not p["poster"])
        return {"id": job_id, "url": f"{BASE}/jobs/view/{job_id}/",
                "title": parts[0] if parts else "", "company": parts[1] if len(parts) > 2 else "",
                "location": d["location"], "description": d["description"], "people": people}

    def search_people(self, search_url: str, pages: int, max_leads: int) -> list[dict]:
        if "linkedin.com/search/results/people" not in search_url:
            raise ValueError("Use a LinkedIn people-search URL (linkedin.com/search/results/people/...).")
        found: dict[str, dict] = {}
        for n in range(1, pages + 1):
            url = re.sub(r"([?&])page=\d+", "", search_url).rstrip("&?")
            url += ("&" if "?" in url else "?") + f"page={n}"
            try:
                self.goto(url)
            except PlaywrightTimeout:
                if not found:
                    raise
                log.warning("Search page %s timed out; keeping the %s people found so far", n, len(found))
                break
            self.page.mouse.wheel(0, 1500)
            _pause(1.5, 3.0)
            items = self.page.evaluate(SEARCH_JS, 50)
            if not items:
                break
            for it in items:
                found.setdefault(it["slug"].lower(), it)
            if len(found) >= max_leads:
                break
            _pause(3, 7)
        return [{"profile_url": f"{BASE}/in/{s}/", "name": v["name"], "headline": v["headline"],
                 "location": v.get("location", ""), "degree": v.get("degree", "")}
                for s, v in list(found.items())[:max_leads]]


def capture_login(settings: dict, timeout_s: int = 300) -> dict:
    """Open a visible browser on the LinkedIn login page; once you log in, save
    the session cookies. Alternative to pasting cookies by hand."""
    with LinkedIn(settings, headless=False) as li:
        li.page.goto(f"{BASE}/login", wait_until="domcontentloaded")
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            cookies = {c["name"]: c for c in li.ctx.cookies(BASE)}
            if "li_at" in cookies and "/feed" in li.page.url:
                keep = [cookies[n] for n in ("li_at", "JSESSIONID") if n in cookies]
                ua = li.page.evaluate("navigator.userAgent").replace("HeadlessChrome", "Chrome")
                save_session(keep, ua)
                return {"ok": True}
            time.sleep(2)
    raise TimeoutError("No login detected within 5 minutes.")


__all__ = ["LinkedIn", "SessionInvalid", "Challenge", "parse_cookies", "save_session",
           "load_session", "clear_session", "capture_login", "profile_slug"]
