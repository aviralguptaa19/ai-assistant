"""Streamlit chat UI.   Run:  streamlit run app.py"""
import asyncio
import threading

import pandas as pd
import streamlit as st

from assistant import memory
from assistant.agent import extract_memory, run_turn, turn_transcript
from assistant.config import TOKEN_FILE
from assistant.tools import execute_pending

st.set_page_config(page_title="Executive Assistant", page_icon="🗂️", layout="wide")

ss = st.session_state
ss.setdefault("messages", [])     # [{"role", "content", "tools"}]
ss.setdefault("session_id", None)  # Claude Code session to resume
ss.setdefault("notes", [])         # approval outcomes to tell the agent on the next turn


def update_memory_in_background(transcript: str):
    """Memory extraction runs after the reply is shown, so the user never waits for it."""
    threading.Thread(target=lambda: asyncio.run(extract_memory(transcript, "chat")), daemon=True).start()


# ---------------- sidebar ----------------
with st.sidebar:
    st.header("🗂️ Executive Assistant")
    if TOKEN_FILE.exists():
        st.success("Google connected")
    else:
        st.error("Google not connected. Run `python -m assistant.google_auth`")

    st.subheader("Awaiting your approval")
    pending = memory.list_pending()
    if not pending:
        st.caption("Nothing pending.")
    for p in pending:
        with st.container(border=True):
            st.markdown(f"**#{p['id']} · {p['tool']}**")
            st.text(p["description"][:1200])
            c1, c2 = st.columns(2)
            if c1.button("Approve", key=f"ok{p['id']}", type="primary"):
                outcome = execute_pending(p["id"])
                ss.notes.append(f"Action #{p['id']} approved by user. {outcome}")
                ss.messages.append({"role": "assistant", "content": f"✅ {outcome}"})
                st.rerun()
            if c2.button("Reject", key=f"no{p['id']}"):
                memory.resolve_pending(p["id"], "rejected")
                ss.notes.append(f"Action #{p['id']} was REJECTED by the user: {p['description'][:200]}")
                ss.messages.append({"role": "assistant", "content": f"❌ Rejected action #{p['id']}."})
                st.rerun()

    st.subheader("Morning brief")
    if st.button("Generate brief now (no email)"):
        from assistant import brief
        with st.spinner("Reading calendar and inbox..."):
            asyncio.run(brief.run(send=False))
        st.rerun()
    last = memory.latest_brief()
    if last:
        with st.expander(f"Latest brief · {last['created_at']}"):
            st.text(last["content"])

    if st.button("New conversation"):
        ss.messages, ss.session_id, ss.notes = [], None, []
        st.rerun()

# ---------------- main ----------------
chat_tab, mem_tab = st.tabs(["💬 Chat", "🧠 Memory"])

with mem_tab:
    st.markdown("**Conversation summary**")
    st.write(memory.get_summary() or "_empty_")
    facts = memory.all_facts()
    st.markdown(f"**Facts ({len(facts)})**")
    if facts:
        st.dataframe(pd.DataFrame(facts)[["category", "subject", "content", "importance", "source", "updated_at"]],
                     use_container_width=True, hide_index=True)
    st.button("Refresh")

with chat_tab:
    for m in ss.messages:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m.get("tools"):
                with st.expander(f"🔧 {len(m['tools'])} tool call(s)"):
                    for t in m["tools"]:
                        st.code(f"{t['tool']}({t['input']})\n→ {t.get('result', '')[:600]}", language="text")

    if prompt := st.chat_input("e.g. What's on my calendar tomorrow? / Draft a reply to Priya's last email"):
        ss.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        agent_input = prompt
        if ss.notes:  # let the agent know what the user approved/rejected since last turn
            agent_input = "[System notes: " + " | ".join(ss.notes) + "]\n\n" + prompt
            ss.notes = []

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                result = asyncio.run(run_turn(agent_input, ss.session_id))
            st.markdown(result["reply"] or "_(no reply)_")
        ss.session_id = result["session_id"]
        ss.messages.append({"role": "assistant", "content": result["reply"], "tools": result["tools"]})
        update_memory_in_background(turn_transcript(prompt, result))
        st.rerun()
