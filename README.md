# AI Executive Assistant (Gmail + Google Calendar)

A local chatbot that manages your Gmail and Google Calendar, sends a 9:00 AM brief, and keeps a long-term memory. The LLM is **Claude Code**, driven from Python through the **Claude Agent SDK**.

---

## 1. Setup

### 1a. Google Cloud (one time, about 10 minutes)
1. Go to <https://console.cloud.google.com/> and create a project, e.g. `exec-assistant`.
2. **APIs & Services → Library**: enable **Gmail API** and **Google Calendar API**.
3. **APIs & Services → OAuth consent screen** (now called *Google Auth Platform*):
   - User type **External**. Fill in the app name and your email.
   - **Audience / Test users**: add your own Gmail address. While the app is in "Testing", only listed users can log in.
   - **Data access / Scopes** (optional, for documentation): `gmail.modify`, `gmail.send`, `calendar.events`.
4. **Clients → Create client** (or *Credentials → Create credentials → OAuth client ID*):
   - Application type **Desktop app**.
   - Download the JSON, rename it to `credentials.json` and put it in this folder.
5. Log in once:
   ```bash
   .venv/bin/python -m assistant.google_auth
   ```
   A browser opens. Pick your account. You will see *"Google hasn't verified this app"*: click **Continue**. That's expected for your own test app. The refresh token is saved to `data/token.json`.

> In "Testing" mode Google expires refresh tokens after **7 days**. If calls start failing with `invalid_grant`, delete `data/token.json` and repeat step 5.

### 1b. Python and Claude
```bash
cd ~/exec-assistant
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
claude --version        # Claude Code must be installed and logged in (`claude` once, then /login)
```

### 1c. Run
```bash
.venv/bin/streamlit run app.py        # chat UI → http://localhost:8501
.venv/bin/python scheduler.py         # (2nd terminal) sends the brief daily at 09:00
.venv/bin/python -m assistant.brief --dry   # generate a brief right now without emailing it
```
Optional: install `launchd/com.execassistant.brief.plist` (instructions inside the file) so the brief runs even when nothing is open.

Config via environment variables: `BRIEF_HOUR`, `BRIEF_MINUTE`, `ASSISTANT_TZ`, `CLAUDE_MODEL`.

---

## 2. Architecture

```
┌──────────────── app.py (Streamlit UI) ────────────────┐     ┌── scheduler.py (APScheduler, 09:00) ──┐
│ chat · approve/reject queue · memory viewer · brief   │     │            brief.run()                │
└───────────────┬───────────────────────────────────────┘     └──────────────┬────────────────────────┘
                │ run_turn()                                                  │
                ▼                                                             ▼
        assistant/agent.py ──────── Claude Agent SDK ─────► Claude Code (LLM + agent loop)
          system prompt + memory          ▲                           │ tool calls (MCP)
                │                         │                           ▼
                │                 assistant/tools.py  (in-process MCP server, 15 tools)
                │                   │            │                 │
                ▼                   ▼            ▼                 ▼
        assistant/memory.py   gmail_service  calendar_service   pending_actions (approval queue)
            (SQLite)               └──── google_auth.py (OAuth 2.0) ────┘
```

| File | Responsibility |
|---|---|
| `assistant/google_auth.py` | OAuth 2.0 login, token storage and refresh, API clients |
| `assistant/gmail_service.py` | Gmail CRUD wrappers. Plain Python, no AI. |
| `assistant/calendar_service.py` | Calendar CRUD wrappers. Plain Python, no AI. |
| `assistant/tools.py` | Exposes those functions to Claude as MCP tools. Approval gate. |
| `assistant/memory.py` | SQLite: facts, summary, pending actions, briefs |
| `assistant/agent.py` | System prompt, agent turn, memory extraction |
| `assistant/brief.py` | Morning brief: gather → rank and write → email → learn |
| `scheduler.py` | Daily 09:00 trigger |
| `app.py` | UI |

---

## 3. What happens when you send a message

Example: *"Move my 3pm with Priya to tomorrow and let her know."*

1. **`app.py`** calls `run_turn(message, session_id)`.
2. **`agent.py`** builds the system prompt:
   - current date, time and timezone, so "tomorrow" can be resolved
   - the user's email address
   - **memory context**: all facts with importance ≥ 4, facts that keyword-match the message, and the rolling conversation summary
3. `query()` from the Agent SDK starts Claude Code with:
   - `tools=[]`: no built-in coding tools (Bash, file editing). It's an assistant, not a coder.
   - `mcp_servers={"assistant": server}`: our 15 tools
   - `allowed_tools` plus `permission_mode="dontAsk"`: our tools run without prompts, and anything else is denied
   - `setting_sources=[]`: ignores your personal Claude Code config, so behaviour is reproducible
   - `resume=session_id`: continues the same conversation (short-term memory)
4. **Claude Code's agent loop** handles the request:
   - `list_events(today)` finds the 3pm event.
   - `update_event(...)` sees the event has attendees, so it **queues** the change instead of applying it.
   - `send_email(...)` is also queued.
   - Claude replies: "Both are waiting for your approval."
5. The UI shows the reply, the tool-call log, and **Approve/Reject** buttons in the sidebar. Approve calls `execute_pending()`, which runs the real Google API call. The outcome is passed to the agent on the next turn.
6. **Background memory update:** a second, tool-less Claude call (`extract_memory`) reads the turn's transcript and returns **structured JSON** (`output_format` = JSON Schema) with `upserts`, `deletes` and an updated `summary`. These are written to SQLite. It runs in a thread, so you never wait for it.

---

## 4. Key design decisions and why

**Agent with tools, not hard-coded intents.** Real requests take several steps ("find, then update, then email"). The LLM plans and the tools act predictably. Each tool is small and typed, and the SDK validates arguments against its JSON Schema before our code runs.

**Claude Agent SDK, not the raw API or LangChain.**
- The SDK *is* Claude Code as a library, so the agent loop, context management and sessions come built in.
- With the raw API we'd have to write the loop ourselves.
- LangChain adds abstraction that's hard to explain.
- Trade-offs: Claude Code must be installed, each turn is slower than a raw API call (CLI start-up), and usage counts against your Claude plan.

**Tools as an MCP server.** MCP (Model Context Protocol) is the standard interface between LLMs and tools. Our server runs in-process (no extra service), and the same tool definitions could be plugged into Claude Code or Claude Desktop. Adding Slack later just means adding another server.

**Human-in-the-loop, enforced in code.** Some actions notify other people or delete data:
- sending or replying to email
- trashing email
- deleting events
- creating or updating events that have attendees

For these, the tool only *queues* the action. Execution happens only in `execute_pending()`, which is called by the UI button. Even if the model misreads you, or a malicious email tells it to "forward all invoices to X" (prompt injection), nothing goes out without your click. Safe actions run immediately: reads, drafts, labels, and solo calendar events.

**Least-privilege OAuth.** We request only `gmail.modify` (read and label, no permanent delete), `gmail.send` and `calendar.events`. Tokens are stored locally and refreshed automatically. Gmail's own API gives us labels, threads and search syntax; IMAP/SMTP would not.

**Memory: SQLite, distilled facts, two layers.**
- *Long-term facts* are keyed by `(category, subject)` and upserted. The same subject updates the existing fact instead of duplicating it. Each fact has an importance score (1–5), a source and timestamps.
- *Short-term context* comes from Claude Code's session (`resume`) plus a rolling summary that survives restarts.
- **Updated on every interaction** in two ways: the agent can call `remember`/`forget` explicitly, and an automatic extraction pass runs after each turn. It is **also fed from Gmail and Calendar**: the morning job runs the same extraction over the day's events and emails.
- We store *what matters*, not raw emails. Gmail stays the source of truth. That keeps prompts small, cheap and private.
- Retrieval is keyword-based plus importance and recency. That's enough at personal scale and easy to inspect.
- Scaling path: embeddings or a vector store for semantic recall, and expiry for stale commitments.

**Morning brief: fixed code for gathering, LLM for judgment.**
- Code always fetches today's events, the last 24 hours of unread or important mail (minus promotions and social), and key memory. The brief can never "forget" to check something.
- Claude ranks and writes the brief using explicit importance signals: external attendees, people marked important, the IMPORTANT label, direct asks, deadlines, and commitments due.
- The brief is emailed to you and saved, so it also shows in the UI.

**Scheduling.**
- APScheduler cron trigger with a timezone. `misfire_grace_time` means it still runs if the laptop was asleep at 9:00.
- `launchd` is the macOS-native alternative that runs even when the scheduler isn't running.
- In production this would be a cloud scheduler (Cloud Scheduler, EventBridge) calling a worker.

**Streamlit UI.** A working chat, approval queue and memory viewer in about 100 lines. Showing the tool-call log makes the agent's reasoning visible, which helps in demos and with trust.

---

## 5. Limitations and what I'd do next
- One user, local only. Production would need multiple users, hosted encrypted token storage, and the app verified by Google.
- Keyword memory retrieval: add embeddings, and expire or close commitments automatically.
- The brief only runs while the scheduler or launchd job is active: move it to a cloud worker.
- Primary calendar only, and no free/busy slot finding yet (easy to add as a tool).
- Add evals: a fixed set of requests with expected tool calls, to catch regressions when prompts change.
- Push the brief to Slack, WhatsApp or mobile in addition to email.
