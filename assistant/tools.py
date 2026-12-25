"""The agent's tools, exposed to Claude Code as an in-process MCP server.

Each @tool has: a name, a description (how Claude decides when to use it) and a
JSON schema (validated by the SDK before our code runs).

Safety rule: actions that notify other people or delete data are NOT executed by
the model. They are queued in `pending_actions` and run only when the user clicks
Approve in the UI (see execute_pending). The guarantee lives in code, not the prompt.
"""
import asyncio
import json

from claude_agent_sdk import create_sdk_mcp_server, tool

from . import calendar_service as cal
from . import gmail_service as gm
from . import memory

SERVER_NAME = "assistant"


def _ok(data) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(data, default=str, indent=1)}]}


def _err(e: Exception) -> dict:
    return {"content": [{"type": "text", "text": f"Error: {e}"}], "is_error": True}


async def _run(fn, *args, **kwargs) -> dict:
    """Google client is synchronous; run it in a thread so the event loop stays free."""
    try:
        return _ok(await asyncio.to_thread(fn, *args, **kwargs))
    except Exception as e:  # surfaced to Claude as a tool error so it can recover / explain
        return _err(e)


def _queue(tool_name: str, args: dict, description: str) -> dict:
    action_id = memory.add_pending(tool_name, args, description)
    return _ok({
        "status": "awaiting_user_approval",
        "action_id": action_id,
        "description": description,
        "note": "Not executed yet. Tell the user it is waiting for their Approve click in the sidebar.",
    })


def _clean(args: dict) -> dict:
    return {k: v for k, v in args.items() if v not in (None, "", [])}


# Functions the user can approve. Map tool name -> real implementation.
APPROVAL_REQUIRED = {
    "send_email": gm.send_email,
    "reply_email": gm.reply_email,
    "trash_email": gm.trash_email,
    "delete_event": cal.delete_event,
    "create_event": cal.create_event,   # only queued when it has attendees (invites go out)
    "update_event": cal.update_event,   # only queued when the event has attendees
}


def execute_pending(action_id: int) -> str:
    """Called by the UI when the user clicks Approve."""
    action = memory.get_pending(action_id)
    if not action or action["status"] != "pending":
        return "Action not found or already handled."
    try:
        result = APPROVAL_REQUIRED[action["tool"]](**json.loads(action["args"]))
        memory.resolve_pending(action_id, "approved", json.dumps(result, default=str))
        return f"Done: {action['description']}"
    except Exception as e:
        memory.resolve_pending(action_id, "failed", str(e))
        return f"Failed: {e}"


# ======================= Gmail =======================

@tool("search_emails",
      "Search Gmail. `query` uses Gmail search syntax (e.g. 'is:unread newer_than:1d', "
      "'from:priya@acme.com subject:invoice'). Returns id, from, subject, date, snippet.",
      {"type": "object", "properties": {
          "query": {"type": "string"},
          "max_results": {"type": "integer", "default": 10}},
       "required": ["query"]})
async def search_emails(args):
    return await _run(gm.search_emails, args["query"], args.get("max_results", 10))


@tool("read_email", "Read the full body of one email by its id.",
      {"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]})
async def read_email(args):
    return await _run(gm.read_email, args["message_id"])


@tool("send_email", "Send a new email. Requires user approval (queued, not sent immediately).",
      {"type": "object", "properties": {
          "to": {"type": "string", "description": "comma-separated addresses"},
          "subject": {"type": "string"}, "body": {"type": "string"},
          "cc": {"type": "string"}},
       "required": ["to", "subject", "body"]})
async def send_email(args):
    a = _clean(args)
    return _queue("send_email", a, f"Send email to {a['to']}: \"{a['subject']}\"\n\n{a['body']}")


@tool("reply_email", "Reply in-thread to an email by id. Requires user approval.",
      {"type": "object", "properties": {
          "message_id": {"type": "string"}, "body": {"type": "string"}},
       "required": ["message_id", "body"]})
async def reply_email(args):
    try:
        orig = await asyncio.to_thread(gm.read_email, args["message_id"], 200)
    except Exception as e:
        return _err(e)
    return _queue("reply_email", args, f"Reply to {orig['from']} re \"{orig['subject']}\"\n\n{args['body']}")


@tool("create_draft", "Save an email as a Gmail draft (safe, nothing is sent).",
      {"type": "object", "properties": {
          "to": {"type": "string"}, "subject": {"type": "string"},
          "body": {"type": "string"}, "cc": {"type": "string"}},
       "required": ["to", "subject", "body"]})
async def create_draft(args):
    return await _run(gm.create_draft, **_clean(args))


@tool("modify_email_labels",
      "Update an email's labels. Use add/remove with system labels: UNREAD (remove = mark read), "
      "STARRED, IMPORTANT, INBOX (remove = archive).",
      {"type": "object", "properties": {
          "message_id": {"type": "string"},
          "add": {"type": "array", "items": {"type": "string"}},
          "remove": {"type": "array", "items": {"type": "string"}}},
       "required": ["message_id"]})
async def modify_email_labels(args):
    return await _run(gm.modify_labels, args["message_id"], args.get("add"), args.get("remove"))


@tool("trash_email", "Move an email to Trash. Requires user approval.",
      {"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]})
async def trash_email(args):
    try:
        orig = await asyncio.to_thread(gm.read_email, args["message_id"], 100)
    except Exception as e:
        return _err(e)
    return _queue("trash_email", args, f"Trash email from {orig['from']}: \"{orig['subject']}\"")


# ======================= Calendar =======================

_EVENT_FIELDS = {
    "summary": {"type": "string"},
    "start": {"type": "string", "description": "ISO datetime, e.g. 2026-12-06T15:00"},
    "end": {"type": "string", "description": "ISO datetime"},
    "attendees": {"type": "array", "items": {"type": "string"}, "description": "email addresses"},
    "description": {"type": "string"},
    "location": {"type": "string"},
}


@tool("list_events",
      "List calendar events between time_min and time_max (ISO datetimes; local timezone assumed). "
      "Optional free-text `query` filter.",
      {"type": "object", "properties": {
          "time_min": {"type": "string"}, "time_max": {"type": "string"},
          "query": {"type": "string"}, "max_results": {"type": "integer", "default": 20}}})
async def list_events(args):
    return await _run(cal.list_events, args.get("time_min"), args.get("time_max"),
                      args.get("query"), args.get("max_results", 20))


@tool("get_event", "Get one calendar event by id.",
      {"type": "object", "properties": {"event_id": {"type": "string"}}, "required": ["event_id"]})
async def get_event(args):
    return await _run(cal.get_event, args["event_id"])


@tool("create_event",
      "Create a calendar event. If attendees are given, invites go out, so it is queued for user approval.",
      {"type": "object", "properties": _EVENT_FIELDS, "required": ["summary", "start", "end"]})
async def create_event(args):
    a = _clean(args)
    if a.get("attendees"):
        return _queue("create_event", a,
                      f"Create \"{a['summary']}\" {a['start']} → {a['end']} and invite {', '.join(a['attendees'])}")
    return await _run(cal.create_event, **a)


@tool("update_event",
      "Update fields of an existing event (only the fields provided change). "
      "If the event has attendees, they get notified, so it is queued for approval.",
      {"type": "object", "properties": {"event_id": {"type": "string"}, **_EVENT_FIELDS},
       "required": ["event_id"]})
async def update_event(args):
    a = _clean(args)
    try:
        ev = await asyncio.to_thread(cal.get_event, a["event_id"])
    except Exception as e:
        return _err(e)
    if ev["attendees"] or a.get("attendees"):
        changes = ", ".join(f"{k}={v}" for k, v in a.items() if k != "event_id")
        return _queue("update_event", a, f"Update \"{ev['summary']}\" ({ev['start']}): {changes}")
    return await _run(cal.update_event, **a)


@tool("delete_event", "Delete a calendar event. Requires user approval.",
      {"type": "object", "properties": {"event_id": {"type": "string"}}, "required": ["event_id"]})
async def delete_event(args):
    try:
        ev = await asyncio.to_thread(cal.get_event, args["event_id"])
    except Exception as e:
        return _err(e)
    return _queue("delete_event", args, f"Delete \"{ev['summary']}\" at {ev['start']}")


# ======================= Memory =======================

@tool("remember",
      "Save or update a long-term fact. Same (category, subject) overwrites the old fact. "
      f"category is one of {memory.CATEGORIES}. subject is a short stable key (an email address "
      "for people, a slug like 'q4-deck-for-priya' for commitments). importance 1-5.",
      {"type": "object", "properties": {
          "category": {"type": "string", "enum": memory.CATEGORIES},
          "subject": {"type": "string"}, "content": {"type": "string"},
          "importance": {"type": "integer", "minimum": 1, "maximum": 5}},
       "required": ["category", "subject", "content"]})
async def remember(args):
    memory.upsert_fact(args["category"], args["subject"], args["content"], args.get("importance", 3), "chat")
    return _ok({"saved": True})


@tool("forget", "Delete a stored fact (e.g. a commitment that is done or info that is wrong).",
      {"type": "object", "properties": {
          "category": {"type": "string"}, "subject": {"type": "string"}},
       "required": ["category", "subject"]})
async def forget(args):
    return _ok({"deleted": memory.delete_fact(args["category"], args["subject"])})


@tool("recall_memory", "Search long-term memory by keywords (names, emails, topics).",
      {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})
async def recall_memory(args):
    return _ok(memory.search_facts(args["query"], limit=25))


ALL_TOOLS = [
    search_emails, read_email, send_email, reply_email, create_draft, modify_email_labels, trash_email,
    list_events, get_event, create_event, update_event, delete_event,
    remember, forget, recall_memory,
]

server = create_sdk_mcp_server(name=SERVER_NAME, version="1.0.0", tools=ALL_TOOLS)

# MCP tools are addressed as mcp__<server>__<tool> inside Claude Code.
ALLOWED_TOOL_NAMES = [f"mcp__{SERVER_NAME}__{t.name}" for t in ALL_TOOLS]
