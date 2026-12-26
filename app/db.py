"""SQLite storage: settings, campaigns, leads, the action log and AI spend."""
import copy
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import config
from .targeting import classify

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',          -- active | paused
    ideal_profile TEXT NOT NULL DEFAULT '',         -- AI skips leads that clearly don't fit
    connect_note TEXT NOT NULL DEFAULT '',          -- '' = invite without a note
    use_ai INTEGER NOT NULL DEFAULT 0,
    note_fallback INTEGER NOT NULL DEFAULT 1,       -- send without note when the note quota is used up
    followups TEXT NOT NULL DEFAULT '[]',           -- [{"delay_days": 2, "template": "..."}]
    connected_message TEXT NOT NULL DEFAULT '',     -- opener for leads who are already connections
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    profile_url TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    headline TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    degree TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    step INTEGER NOT NULL DEFAULT 0,                -- follow-ups sent
    attempts INTEGER NOT NULL DEFAULT 0,
    note_sent TEXT NOT NULL DEFAULT '',
    was_connected INTEGER NOT NULL DEFAULT 0,       -- already a connection when the campaign reached them
    messages TEXT NOT NULL DEFAULT '[]',            -- follow-ups sent, oldest first
    dry INTEGER NOT NULL DEFAULT 0,                 -- 1 = progressed in dry-run mode only
    profile_text TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    invited_at TEXT,
    connected_at TEXT,
    last_message_at TEXT,
    replied_at TEXT,
    next_action_at TEXT,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS leads_status ON leads(status, next_action_at);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,          -- view | invite | message | sync | import | session | ai | system
    status TEXT NOT NULL,        -- ok | dry | fail | skip | info
    lead_id INTEGER,
    campaign_id INTEGER,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS actions_ts ON actions(ts);
CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    lead_id INTEGER,
    model TEXT NOT NULL,
    purpose TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL
);
"""

LEAD_STATUSES = [
    "new", "invited", "connected", "messaged", "replied",
    "done", "stale", "skipped", "failed",
]


def now_iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now()).isoformat(timespec="seconds")


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class DB:
    def __init__(self, path: Path = config.DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database was created."""
        wanted = {
            "campaigns": {"connected_message": "TEXT NOT NULL DEFAULT ''",
                          "handpicked": "INTEGER NOT NULL DEFAULT 0"},   # people you chose: invited first, no IT filter
            "leads": {"was_connected": "INTEGER NOT NULL DEFAULT 0",
                      "job_title": "TEXT NOT NULL DEFAULT ''",      # open-roles campaigns: the posting
                      "job_company": "TEXT NOT NULL DEFAULT ''",
                      "job_url": "TEXT NOT NULL DEFAULT ''",
                      "lang": "TEXT NOT NULL DEFAULT ''",             # message language once fixed (en/sk)
                      "fit": "TEXT NOT NULL DEFAULT ''",              # it | not_it | unknown (app/targeting.py)
                      "fit_why": "TEXT NOT NULL DEFAULT ''",
                      "own_texts": "TEXT NOT NULL DEFAULT ''",        # JSON {note, opener, followups: []} written for this person
                      "reply_text": "TEXT NOT NULL DEFAULT ''",       # what they wrote back
                      "reply_outcome": "TEXT NOT NULL DEFAULT ''",    # app/replies.py OUTCOMES; '' = not sorted
                      "reply_note": "TEXT NOT NULL DEFAULT ''",       # one line: what it means for you
                      "reply_by": "TEXT NOT NULL DEFAULT ''"},        # who sorted it: auto | you
        }
        for table, cols in wanted.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    # -- low level -------------------------------------------------------------
    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    # -- key/value -------------------------------------------------------------
    def kv_get(self, key: str, default=None):
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(row["value"]) if row else default

    def kv_set(self, key: str, value) -> None:
        self.x(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )

    def settings(self) -> dict:
        return _deep_merge(config.DEFAULT_SETTINGS, self.kv_get("settings", {}))

    def update_settings(self, patch: dict) -> dict:
        merged = _deep_merge(self.settings(), patch)
        self.kv_set("settings", merged)
        return merged

    # -- campaigns -------------------------------------------------------------
    def campaign(self, cid: int) -> dict | None:
        row = self.one("SELECT * FROM campaigns WHERE id = ?", (cid,))
        if row:
            row["followups"] = json.loads(row["followups"])
            row["use_ai"] = bool(row["use_ai"])
            row["note_fallback"] = bool(row["note_fallback"])
        return row

    def campaigns(self) -> list[dict]:
        rows = self.q("SELECT id FROM campaigns ORDER BY id DESC")
        out = []
        for r in rows:
            c = self.campaign(r["id"])
            counts = self.q(
                "SELECT status, COUNT(*) n FROM leads WHERE campaign_id = ? GROUP BY status", (c["id"],)
            )
            c["counts"] = {x["status"]: x["n"] for x in counts}
            out.append(c)
        return out

    def save_campaign(self, data: dict, cid: int | None = None) -> int:
        fields = {
            "name": data.get("name", "").strip() or "Untitled campaign",
            "status": data.get("status", "active"),
            "ideal_profile": data.get("ideal_profile", ""),
            "connect_note": data.get("connect_note", ""),
            "use_ai": int(bool(data.get("use_ai"))),
            "note_fallback": int(bool(data.get("note_fallback", True))),
            "connected_message": data.get("connected_message", "") or "",
            "followups": json.dumps([
                {"delay_days": max(0, int(f.get("delay_days", 1))), "template": f.get("template", "")}
                for f in data.get("followups", []) if f.get("template", "").strip()
            ]),
        }
        if cid is None:
            fields["created_at"] = now_iso()
            cols = ", ".join(fields)
            marks = ", ".join("?" for _ in fields)
            return self.x(f"INSERT INTO campaigns ({cols}) VALUES ({marks})", tuple(fields.values()))
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.x(f"UPDATE campaigns SET {sets} WHERE id = ?", (*fields.values(), cid))
        return cid

    # -- leads -----------------------------------------------------------------
    def lead(self, lid: int) -> dict | None:
        return self.one("SELECT * FROM leads WHERE id = ?", (lid,))

    def add_lead(self, campaign_id: int, profile_url: str, name: str = "", headline: str = "",
                 location: str = "", job_title: str = "", job_company: str = "", job_url: str = "") -> bool:
        ts = now_iso()
        fit, why = classify(headline, "", job_title, job_company)
        with self.lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO leads (campaign_id, profile_url, name, headline, location, "
                "job_title, job_company, job_url, fit, fit_why, updated_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (campaign_id, profile_url, name, headline, location, job_title, job_company, job_url, fit, why, ts, ts),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def update_lead(self, lid: int, **fields) -> None:
        fields["updated_at"] = now_iso()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.x(f"UPDATE leads SET {sets} WHERE id = ?", (*fields.values(), lid))

    def leads(self, campaign_id: int | None = None, status: str | None = None,
              search: str = "", limit: int = 500, reply: str = "") -> list[dict]:
        sql = ("SELECT l.id, l.campaign_id, c.name AS campaign, l.profile_url, l.name, l.headline, "
               "l.location, l.degree, l.status, l.step, l.error, l.invited_at, l.connected_at, "
               "l.last_message_at, l.replied_at, l.next_action_at, l.updated_at, l.note_sent, l.messages, l.dry, "
               "l.reply_text, l.reply_outcome, l.reply_note, l.reply_by "
               "FROM leads l JOIN campaigns c ON c.id = l.campaign_id WHERE 1=1")
        args: list = []
        if campaign_id:
            sql += " AND l.campaign_id = ?"
            args.append(campaign_id)
        if status:
            sql += " AND l.status = ?"
            args.append(status)
        if reply == "any":
            sql += " AND (l.status = 'replied' OR l.reply_outcome != '')"
        elif reply == "unsorted":
            sql += " AND l.status = 'replied' AND l.reply_outcome = ''"
        elif reply:
            sql += " AND l.reply_outcome = ?"
            args.append(reply)
        if search:
            sql += " AND (l.name LIKE ? OR l.headline LIKE ? OR l.profile_url LIKE ?)"
            args += [f"%{search}%"] * 3
        sql += " ORDER BY l.updated_at DESC LIMIT ?"
        args.append(limit)
        return self.q(sql, tuple(args))

    def status_counts(self) -> dict:
        return {r["status"]: r["n"] for r in self.q("SELECT status, COUNT(*) n FROM leads GROUP BY status")}

    # -- action log ------------------------------------------------------------
    def log(self, type_: str, status: str, detail: str = "", lead_id: int | None = None,
            campaign_id: int | None = None) -> None:
        self.x(
            "INSERT INTO actions (ts, type, status, lead_id, campaign_id, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (now_iso(), type_, status, lead_id, campaign_id, detail[:1000]),
        )

    def activity(self, limit: int = 200, type_: str | None = None) -> list[dict]:
        sql = ("SELECT a.*, l.name AS lead_name, l.profile_url FROM actions a "
               "LEFT JOIN leads l ON l.id = a.lead_id")
        args: list = []
        if type_:
            sql += " WHERE a.type = ?"
            args.append(type_)
        sql += " ORDER BY a.id DESC LIMIT ?"
        args.append(limit)
        return self.q(sql, tuple(args))

    def count_actions(self, type_: str, since: datetime) -> int:
        """Actions that count against limits. Dry runs count too, so a dry run
        paces itself exactly like the real thing."""
        row = self.one(
            "SELECT COUNT(*) n FROM actions WHERE type = ? AND status IN ('ok', 'dry') AND ts >= ?",
            (type_, now_iso(since)),
        )
        return row["n"]

    def daily_series(self, days: int = 14) -> list[dict]:
        start = (datetime.now() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = self.q(
            "SELECT substr(ts, 1, 10) d, type, COUNT(*) n FROM actions "
            "WHERE ts >= ? AND status IN ('ok', 'dry') AND type IN ('invite', 'message', 'view') "
            "GROUP BY d, type",
            (now_iso(start),),
        )
        by_day = {(start + timedelta(days=i)).date().isoformat(): {"invite": 0, "message": 0, "view": 0}
                  for i in range(days)}
        for r in rows:
            if r["d"] in by_day:
                by_day[r["d"]][r["type"]] = r["n"]
        return [{"date": d, **v} for d, v in by_day.items()]

    # -- AI spend --------------------------------------------------------------
    def add_ai_usage(self, lead_id, model, purpose, input_tokens, output_tokens, cost) -> None:
        self.x(
            "INSERT INTO ai_usage (ts, lead_id, model, purpose, input_tokens, output_tokens, cost_usd) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), lead_id, model, purpose, input_tokens, output_tokens, cost),
        )

    def ai_spend(self) -> dict:
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        t = self.one("SELECT COALESCE(SUM(cost_usd), 0) s, COUNT(*) n FROM ai_usage WHERE ts >= ?", (now_iso(today),))
        a = self.one("SELECT COALESCE(SUM(cost_usd), 0) s, COUNT(*) n FROM ai_usage")
        return {"today_usd": t["s"], "today_calls": t["n"], "total_usd": a["s"], "total_calls": a["n"]}

    def ai_ledger(self, limit: int = 50) -> list[dict]:
        return self.q(
            "SELECT u.*, l.name AS lead_name FROM ai_usage u LEFT JOIN leads l ON l.id = u.lead_id "
            "ORDER BY u.id DESC LIMIT ?", (limit,))
