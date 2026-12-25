"""Morning brief: deterministic data gathering + LLM judgment.

Code (not the LLM) fetches today's events, recent important/unread mail and key
memory, so the brief never 'forgets' to look. Claude only ranks and writes.
The same data is then fed to extract_memory() so memory learns from email/calendar too.

Run now:  python -m assistant.brief          (sends the email)
          python -m assistant.brief --dry    (prints only)
"""
import asyncio
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from . import calendar_service as cal
from . import gmail_service as gm
from . import memory
from .agent import complete, extract_memory
from .config import TIMEZONE

BRIEF_SYSTEM = """You write a concise morning brief for a busy executive. Plain text email, no markdown tables.
Structure:
TOP PRIORITIES (max 3 bullets: what truly matters today and why)
MEETINGS (only the important ones, chronological: time, title, who, 1-line prep note; then 'Also on calendar: N other events')
EMAILS NEEDING ATTENTION (max 5: sender, subject, why it matters, suggested action)
FOLLOW-UPS DUE (open commitments from memory due today/overdue)
Importance signals: external attendees, user is organizer, people marked important in memory, Gmail IMPORTANT label,
direct questions/requests to the user, deadlines, anything tied to an open commitment. Skip newsletters and automated mail.
Keep it under 250 words. If a section is empty, say 'None'."""


def gather() -> dict:
    start, end = cal.day_bounds()
    events = cal.list_events(start, end, max_results=50)
    emails = gm.search_emails("newer_than:1d (is:unread OR is:important) -category:promotions -category:social",
                              max_results=25)
    return {
        "events": events,
        "emails": [{k: e[k] for k in ("id", "from", "subject", "date", "snippet", "labels")} for e in emails],
        "key_facts": memory.top_facts(min_importance=3, limit=40),
    }


async def build_brief() -> tuple[str, dict]:
    data = gather()
    today = datetime.now(ZoneInfo(TIMEZONE)).strftime("%A %d %B %Y")
    prompt = (f"Today is {today}. User: {gm.my_address()}\n\n"
              f"CALENDAR TODAY:\n{json.dumps(data['events'], indent=1)}\n\n"
              f"RECENT EMAILS:\n{json.dumps(data['emails'], indent=1)}\n\n"
              f"MEMORY (people, commitments, preferences):\n{memory.format_facts(data['key_facts'])}")
    return await complete(prompt, BRIEF_SYSTEM), data


async def run(send: bool = True) -> str:
    text, data = await build_brief()
    memory.save_brief(text)
    if send:
        today = datetime.now(ZoneInfo(TIMEZONE)).strftime("%a %d %b")
        gm.send_email(gm.my_address(), f"☀️ Your brief for {today}", text)
    # Learn from today's calendar + inbox (memory updated from Gmail/Calendar, not just chat).
    material = (f"Calendar today:\n{json.dumps(data['events'])}\n\nEmails:\n{json.dumps(data['emails'])}")
    await extract_memory(material, source="daily_sync")
    return text


if __name__ == "__main__":
    print(asyncio.run(run(send="--dry" not in sys.argv)))
