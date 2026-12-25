"""Long-term memory: a small SQLite database.

Tables
  facts            distilled knowledge (people, commitments, preferences, projects, meetings)
                   UNIQUE(category, subject) -> writing the same subject again UPDATES it (upsert)
  meta             key/value; holds the rolling conversation summary
  pending_actions  risky actions waiting for the user's Approve/Reject click
  briefs           history of morning briefs

Design: store *distilled facts*, never raw emails. Gmail/Calendar stay the source of
truth; memory holds what matters about them, which keeps prompts small and private.
"""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from .config import DB_PATH

CATEGORIES = ["person", "commitment", "preference", "project", "meeting", "other"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    subject TEXT NOT NULL,
    content TEXT NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3,   -- 1 (trivia) .. 5 (critical)
    source TEXT,                             -- chat | email | calendar | daily_sync
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(category, subject)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS pending_actions (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | failed
    result TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (id INTEGER PRIMARY KEY, created_at TEXT, content TEXT);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def db():
    # New connection per call: safe across Streamlit reruns, threads and the scheduler process.
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db() as c:
        c.executescript(SCHEMA)


# ---------- facts ----------

def upsert_fact(category: str, subject: str, content: str, importance: int = 3, source: str = "chat"):
    category = category if category in CATEGORIES else "other"
    subject = subject.strip().lower()
    now = _now()
    with db() as c:
        c.execute(
            """INSERT INTO facts(category, subject, content, importance, source, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(category, subject) DO UPDATE SET
                 content=excluded.content, importance=excluded.importance,
                 source=excluded.source, updated_at=excluded.updated_at""",
            (category, subject, content, max(1, min(5, int(importance))), source, now, now),
        )


def delete_fact(category: str, subject: str) -> bool:
    with db() as c:
        cur = c.execute("DELETE FROM facts WHERE category=? AND subject=?", (category, subject.strip().lower()))
        return cur.rowcount > 0


def search_facts(text: str, limit: int = 15) -> list[dict]:
    """Keyword retrieval: any word (>=3 chars) matching subject or content, ranked by importance+recency."""
    words = [w for w in re.findall(r"[\w@.\-]+", text.lower()) if len(w) >= 3][:12]
    if not words:
        return []
    clause = " OR ".join(["subject LIKE ? OR lower(content) LIKE ?"] * len(words))
    params = [p for w in words for p in (f"%{w}%", f"%{w}%")]
    with db() as c:
        rows = c.execute(
            f"SELECT * FROM facts WHERE {clause} ORDER BY importance DESC, updated_at DESC LIMIT ?",
            (*params, limit)).fetchall()
    return [dict(r) for r in rows]


def top_facts(min_importance: int = 4, limit: int = 25) -> list[dict]:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM facts WHERE importance >= ? ORDER BY importance DESC, updated_at DESC LIMIT ?",
            (min_importance, limit)).fetchall()
    return [dict(r) for r in rows]


def all_facts() -> list[dict]:
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM facts ORDER BY category, importance DESC, updated_at DESC").fetchall()]


def format_facts(facts: list[dict]) -> str:
    return "\n".join(f"- [{f['category']}] {f['subject']}: {f['content']} (importance {f['importance']})"
                     for f in facts) or "(none)"


def build_context(user_message: str) -> str:
    """What gets injected into the system prompt each turn: always-important facts + relevant ones + summary."""
    seen, facts = set(), []
    for f in top_facts() + search_facts(user_message):
        if f["id"] not in seen:
            seen.add(f["id"])
            facts.append(f)
    return (f"## Conversation summary so far\n{get_summary() or '(none)'}\n\n"
            f"## Known facts\n{format_facts(facts[:40])}")


# ---------- summary ----------

def get_summary() -> str:
    with db() as c:
        row = c.execute("SELECT value FROM meta WHERE key='summary'").fetchone()
    return row["value"] if row else ""


def set_summary(text: str):
    with db() as c:
        c.execute("INSERT INTO meta(key, value) VALUES('summary', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (text,))


# ---------- pending actions (human-in-the-loop) ----------

def add_pending(tool: str, args: dict, description: str) -> int:
    with db() as c:
        cur = c.execute("INSERT INTO pending_actions(tool, args, description, created_at) VALUES (?,?,?,?)",
                        (tool, json.dumps(args), description, _now()))
        return cur.lastrowid


def list_pending() -> list[dict]:
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM pending_actions WHERE status='pending' ORDER BY id").fetchall()]


def get_pending(action_id: int) -> dict | None:
    with db() as c:
        r = c.execute("SELECT * FROM pending_actions WHERE id=?", (action_id,)).fetchone()
    return dict(r) if r else None


def resolve_pending(action_id: int, status: str, result: str = ""):
    with db() as c:
        c.execute("UPDATE pending_actions SET status=?, result=? WHERE id=?", (status, result, action_id))


# ---------- briefs ----------

def save_brief(content: str):
    with db() as c:
        c.execute("INSERT INTO briefs(created_at, content) VALUES (?,?)", (_now(), content))


def latest_brief() -> dict | None:
    with db() as c:
        r = c.execute("SELECT * FROM briefs ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


init_db()
