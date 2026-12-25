"""Thin, typed wrappers over the Google Calendar API (primary calendar).

CRUD mapping:
  Create -> create_event
  Read   -> list_events, get_event
  Update -> update_event (PATCH: only the fields you pass change)
  Delete -> delete_event
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil import parser as dtparser

from .config import TIMEZONE
from .google_auth import calendar

CAL = "primary"


def _iso(value: str) -> str:
    """Accept loose datetimes from the LLM; return RFC3339 with the local tz if none given."""
    dt = dtparser.parse(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(TIMEZONE))
    return dt.isoformat()


def _slim(ev: dict) -> dict:
    return {
        "id": ev["id"],
        "summary": ev.get("summary", "(no title)"),
        "start": ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date"),
        "end": ev.get("end", {}).get("dateTime") or ev.get("end", {}).get("date"),
        "location": ev.get("location"),
        "description": (ev.get("description") or "")[:500],
        "organizer": ev.get("organizer", {}).get("email"),
        "attendees": [
            {"email": a.get("email"), "response": a.get("responseStatus")}
            for a in ev.get("attendees", [])
        ],
        "meet_link": ev.get("hangoutLink"),
    }


def day_bounds(day: datetime | None = None) -> tuple[str, str]:
    tz = ZoneInfo(TIMEZONE)
    d = (day or datetime.now(tz)).date()
    start = datetime.combine(d, time.min, tz)
    return start.isoformat(), (start + timedelta(days=1)).isoformat()


def list_events(time_min: str | None = None, time_max: str | None = None,
                query: str | None = None, max_results: int = 20) -> list[dict]:
    if not time_min:
        time_min = datetime.now(ZoneInfo(TIMEZONE)).isoformat()
    params = dict(calendarId=CAL, timeMin=_iso(time_min), singleEvents=True,
                  orderBy="startTime", maxResults=max_results)
    if time_max:
        params["timeMax"] = _iso(time_max)
    if query:
        params["q"] = query
    items = calendar().events().list(**params).execute().get("items", [])
    return [_slim(e) for e in items]


def get_event(event_id: str) -> dict:
    return _slim(calendar().events().get(calendarId=CAL, eventId=event_id).execute())


def create_event(summary: str, start: str, end: str, attendees: list[str] | None = None,
                 description: str | None = None, location: str | None = None) -> dict:
    body = {
        "summary": summary,
        "start": {"dateTime": _iso(start), "timeZone": TIMEZONE},
        "end": {"dateTime": _iso(end), "timeZone": TIMEZONE},
    }
    if attendees:
        body["attendees"] = [{"email": a} for a in attendees]
    if description:
        body["description"] = description
    if location:
        body["location"] = location
    ev = calendar().events().insert(
        calendarId=CAL, body=body, sendUpdates="all" if attendees else "none").execute()
    return _slim(ev)


def update_event(event_id: str, summary: str | None = None, start: str | None = None,
                 end: str | None = None, attendees: list[str] | None = None,
                 description: str | None = None, location: str | None = None) -> dict:
    patch: dict = {}
    if summary is not None:
        patch["summary"] = summary
    if start:
        patch["start"] = {"dateTime": _iso(start), "timeZone": TIMEZONE}
    if end:
        patch["end"] = {"dateTime": _iso(end), "timeZone": TIMEZONE}
    if attendees is not None:
        patch["attendees"] = [{"email": a} for a in attendees]
    if description is not None:
        patch["description"] = description
    if location is not None:
        patch["location"] = location
    ev = calendar().events().patch(
        calendarId=CAL, eventId=event_id, body=patch, sendUpdates="all").execute()
    return _slim(ev)


def delete_event(event_id: str) -> dict:
    calendar().events().delete(calendarId=CAL, eventId=event_id, sendUpdates="all").execute()
    return {"id": event_id, "status": "deleted"}
