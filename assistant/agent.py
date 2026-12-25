"""The brain: Claude Code (via the Claude Agent SDK) + our tools + memory.

One user turn = run_turn():
  1. Build a system prompt with today's date and memory relevant to the message.
  2. Call query(): Claude Code runs its agent loop, calling our MCP tools as needed.
  3. `resume=session_id` continues the same Claude Code session, so short-term
     context (earlier turns) is kept by Claude Code itself.
  4. Return the reply + a log of tool calls (shown in the UI for transparency).
Afterwards the UI calls extract_memory() in the background to update long-term memory.
"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock,
                              ToolResultBlock, ToolUseBlock, UserMessage, query)

from . import memory
from .config import CLAUDE_MODEL, DATA_DIR, TIMEZONE
from .tools import ALLOWED_TOOL_NAMES, SERVER_NAME, server

SYSTEM_PROMPT = """You are an executive assistant with access to the user's Gmail, Google Calendar and a long-term memory.

Current time: {now} ({tz}). User's email: {me}.

How to work:
- Use tools to get real data; never invent emails, events or ids. Look things up before acting.
- Resolve relative dates ("tomorrow 3pm") against the current time above; pass ISO datetimes to tools.
- send_email, reply_email, trash_email, delete_event, and create/update of events with attendees are QUEUED
  for approval, not executed. After calling one, tell the user it is waiting for them to click Approve.
- Prefer create_draft when the user only wants something written, not sent.
- When you learn something durable and useful (who someone is, a deadline, a commitment the user made,
  a preference), call `remember`. When a commitment is done or a fact is wrong, call `forget` or overwrite it.
- Be concise and executive-friendly: bullets, times, names, next actions.

Long-term memory (retrieved for this message):
{memory}
"""


def _my_email() -> str:
    try:
        from .gmail_service import my_address
        return my_address()
    except Exception:
        return "(not connected)"


def _base_options(**overrides) -> ClaudeAgentOptions:
    opts = dict(
        model=CLAUDE_MODEL,
        tools=[],               # disable Claude Code's built-in tools (Bash, Read, Edit...): it's an EA, not a coder
        setting_sources=[],     # don't load ~/.claude settings / CLAUDE.md: isolated, reproducible behaviour
        cwd=str(DATA_DIR),
    )
    opts.update(overrides)
    return ClaudeAgentOptions(**opts)


async def run_turn(user_message: str, session_id: str | None = None) -> dict:
    system = SYSTEM_PROMPT.format(
        now=datetime.now(ZoneInfo(TIMEZONE)).strftime("%A %d %B %Y, %H:%M"),
        tz=TIMEZONE, me=_my_email(), memory=memory.build_context(user_message))

    options = _base_options(
        system_prompt=system,
        mcp_servers={SERVER_NAME: server},
        allowed_tools=ALLOWED_TOOL_NAMES,   # our tools run without permission prompts...
        permission_mode="dontAsk",          # ...and anything else is denied rather than prompting
        resume=session_id,
        max_turns=25,
    )

    reply_parts, tool_log, new_session = [], [], session_id
    async for msg in query(prompt=user_message, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    reply_parts.append(block.text)
                elif isinstance(block, ToolUseBlock):
                    tool_log.append({"tool": block.name.split("__")[-1], "input": block.input, "id": block.id})
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for block in msg.content:  # tool results come back as UserMessage blocks
                if isinstance(block, ToolResultBlock):
                    for t in tool_log:
                        if t["id"] == block.tool_use_id:
                            t["result"] = _result_text(block.content)[:1500]
        elif isinstance(msg, ResultMessage):
            new_session = msg.session_id
            if msg.is_error and not reply_parts:
                reply_parts.append(f"Sorry, something went wrong ({msg.subtype}).")

    return {"reply": "\n\n".join(reply_parts).strip(), "tools": tool_log, "session_id": new_session}


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return str(content)


# ---------------- memory extraction ----------------

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "upserts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": memory.CATEGORIES},
                "subject": {"type": "string"},
                "content": {"type": "string"},
                "importance": {"type": "integer"}},
            "required": ["category", "subject", "content", "importance"]}},
        "deletes": {"type": "array", "items": {
            "type": "object",
            "properties": {"category": {"type": "string"}, "subject": {"type": "string"}},
            "required": ["category", "subject"]}},
        "summary": {"type": "string"},
    },
    "required": ["upserts", "deletes", "summary"],
}

EXTRACT_PROMPT = """You maintain the long-term memory of an executive assistant.

Existing related facts:
{facts}

Current conversation summary:
{summary}

New material (source: {source}):
<<<
{material}
>>>

Return:
- upserts: durable facts worth remembering (people & their role/relationship, commitments with deadlines,
  preferences, projects, important recurring meetings). Reuse an existing (category, subject) to UPDATE it.
  subject = email address for people; short kebab-case slug otherwise. importance 1-5.
  Skip trivia, one-off small talk, and anything already stored unchanged.
- deletes: facts that are now obsolete (commitment completed, info contradicted).
- summary: the conversation summary updated with this material, max ~150 words
  (if source is not chat, return the current summary unchanged).
Empty lists are fine."""


async def extract_memory(material: str, source: str = "chat") -> dict:
    """Second, tool-less Claude call that turns raw material into structured memory updates."""
    prompt = EXTRACT_PROMPT.format(
        facts=memory.format_facts(memory.search_facts(material, limit=30)),
        summary=memory.get_summary() or "(none)", source=source, material=material[:30000])
    options = _base_options(output_format={"type": "json_schema", "schema": EXTRACT_SCHEMA}, max_turns=3)

    data = None
    async for msg in query(prompt=prompt, options=options):
        if isinstance(msg, ResultMessage):
            data = msg.structured_output
            if data is None and msg.result:
                data = _loose_json(msg.result)
    if not data:
        return {"upserts": 0, "deletes": 0}

    for f in data.get("upserts", []):
        memory.upsert_fact(f["category"], f["subject"], f["content"], f.get("importance", 3), source)
    for d in data.get("deletes", []):
        memory.delete_fact(d["category"], d["subject"])
    if source == "chat" and data.get("summary"):
        memory.set_summary(data["summary"])
    return {"upserts": len(data.get("upserts", [])), "deletes": len(data.get("deletes", []))}


def _loose_json(text: str):
    try:
        return json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return None


def turn_transcript(user_message: str, result: dict) -> str:
    tools = "\n".join(f"TOOL {t['tool']}({json.dumps(t['input'])}) -> {t.get('result', '')[:800]}"
                      for t in result["tools"])
    return f"USER: {user_message}\n{tools}\nASSISTANT: {result['reply']}"


async def complete(prompt: str, system: str) -> str:
    """Plain one-shot text completion (used by the morning brief)."""
    out = ""
    async for msg in query(prompt=prompt, options=_base_options(system_prompt=system, max_turns=1)):
        if isinstance(msg, ResultMessage) and msg.result:
            out = msg.result
    return out
