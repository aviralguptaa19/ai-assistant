"""Thin, typed wrappers over the Gmail API. Pure Python; no LLM logic here.

CRUD mapping:
  Create -> send_email, reply_email, create_draft
  Read   -> search_emails, read_email
  Update -> modify_labels (mark read/unread, star, archive)
  Delete -> trash_email (recoverable for 30 days)
"""
import base64
from email.message import EmailMessage
from functools import lru_cache

from .google_auth import gmail


def _headers(msg: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}


def _summary(msg: dict) -> dict:
    h = _headers(msg)
    return {
        "id": msg["id"],
        "thread_id": msg["threadId"],
        "from": h.get("from", ""),
        "to": h.get("to", ""),
        "subject": h.get("subject", "(no subject)"),
        "date": h.get("date", ""),
        "snippet": msg.get("snippet", ""),
        "labels": msg.get("labelIds", []),
    }


def _extract_body(payload: dict) -> str:
    """Walk the MIME tree and return the first text/plain part (fallback: text/html)."""
    def walk(part, mime):
        if part.get("mimeType") == mime and part.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", "replace")
        for sub in part.get("parts", []) or []:
            found = walk(sub, mime)
            if found:
                return found
        return None

    return walk(payload, "text/plain") or walk(payload, "text/html") or ""


@lru_cache
def my_address() -> str:
    return gmail().users().getProfile(userId="me").execute()["emailAddress"]


def search_emails(query: str = "", max_results: int = 10) -> list[dict]:
    """query uses Gmail search syntax, e.g. 'is:unread from:alice newer_than:2d'."""
    svc = gmail().users().messages()
    resp = svc.list(userId="me", q=query, maxResults=max_results).execute()
    out = []
    for m in resp.get("messages", []):
        full = svc.get(userId="me", id=m["id"], format="metadata",
                       metadataHeaders=["From", "To", "Subject", "Date"]).execute()
        out.append(_summary(full))
    return out


def read_email(message_id: str, max_chars: int = 8000) -> dict:
    msg = gmail().users().messages().get(userId="me", id=message_id, format="full").execute()
    data = _summary(msg)
    data["body"] = _extract_body(msg["payload"])[:max_chars]
    return data


def _build_raw(to: str, subject: str, body: str, cc: str | None = None, extra_headers: dict | None = None) -> str:
    m = EmailMessage()
    m["To"] = to
    m["From"] = my_address()
    m["Subject"] = subject
    if cc:
        m["Cc"] = cc
    for k, v in (extra_headers or {}).items():
        m[k] = v
    m.set_content(body)
    return base64.urlsafe_b64encode(m.as_bytes()).decode()


def send_email(to: str, subject: str, body: str, cc: str | None = None) -> dict:
    raw = _build_raw(to, subject, body, cc)
    sent = gmail().users().messages().send(userId="me", body={"raw": raw}).execute()
    return {"id": sent["id"], "status": "sent"}


def reply_email(message_id: str, body: str) -> dict:
    """Reply in-thread: sets In-Reply-To/References so Gmail threads it correctly."""
    orig = gmail().users().messages().get(
        userId="me", id=message_id, format="metadata",
        metadataHeaders=["From", "Subject", "Message-ID", "References"]).execute()
    h = _headers(orig)
    subject = h.get("subject", "")
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    refs = (h.get("references", "") + " " + h.get("message-id", "")).strip()
    raw = _build_raw(h.get("from", ""), subject, body,
                     extra_headers={"In-Reply-To": h.get("message-id", ""), "References": refs})
    sent = gmail().users().messages().send(
        userId="me", body={"raw": raw, "threadId": orig["threadId"]}).execute()
    return {"id": sent["id"], "status": "replied"}


def create_draft(to: str, subject: str, body: str, cc: str | None = None) -> dict:
    raw = _build_raw(to, subject, body, cc)
    d = gmail().users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
    return {"draft_id": d["id"], "status": "draft created"}


def modify_labels(message_id: str, add: list[str] | None = None, remove: list[str] | None = None) -> dict:
    """System labels: UNREAD, STARRED, IMPORTANT, INBOX (remove INBOX = archive)."""
    gmail().users().messages().modify(
        userId="me", id=message_id,
        body={"addLabelIds": add or [], "removeLabelIds": remove or []}).execute()
    return {"id": message_id, "added": add or [], "removed": remove or []}


def trash_email(message_id: str) -> dict:
    gmail().users().messages().trash(userId="me", id=message_id).execute()
    return {"id": message_id, "status": "moved to trash"}
