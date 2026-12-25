"""Central configuration. Everything is overridable via environment variables."""
import os
from pathlib import Path

from tzlocal import get_localzone_name

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

# Google OAuth files
CREDENTIALS_FILE = ROOT / "credentials.json"  # downloaded from Google Cloud Console
TOKEN_FILE = DATA_DIR / "token.json"          # created after first login

# Least-privilege scopes: read/modify mail (labels, trash), send mail, manage calendar events.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]

DB_PATH = DATA_DIR / "assistant.db"

TIMEZONE = os.getenv("ASSISTANT_TZ", get_localzone_name())
BRIEF_HOUR = int(os.getenv("BRIEF_HOUR", "9"))
BRIEF_MINUTE = int(os.getenv("BRIEF_MINUTE", "0"))

# None = whatever model your Claude Code CLI defaults to.
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL") or None
