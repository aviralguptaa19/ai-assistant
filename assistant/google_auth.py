"""Google OAuth 2.0 (installed-app flow).

First run opens a browser for consent; the resulting refresh token is saved to
data/token.json so later runs (including the 9 AM job) need no interaction.

Run once:  python -m assistant.google_auth
"""
from functools import lru_cache

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from .config import CREDENTIALS_FILE, SCOPES, TOKEN_FILE


def get_credentials(interactive: bool = True) -> Credentials:
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())  # silent refresh, no browser
    else:
        if not interactive:
            raise RuntimeError("Not authenticated. Run: python -m assistant.google_auth")
        if not CREDENTIALS_FILE.exists():
            raise FileNotFoundError(
                f"Missing {CREDENTIALS_FILE}. Download the OAuth client JSON from Google Cloud Console."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
        creds = flow.run_local_server(port=0)  # opens browser, catches redirect on localhost

    TOKEN_FILE.write_text(creds.to_json())
    return creds


@lru_cache
def gmail():
    return build("gmail", "v1", credentials=get_credentials(), cache_discovery=False)


@lru_cache
def calendar():
    return build("calendar", "v3", credentials=get_credentials(), cache_discovery=False)


if __name__ == "__main__":
    get_credentials()
    profile = gmail().users().getProfile(userId="me").execute()
    print(f"Authenticated as {profile['emailAddress']}. Token saved to {TOKEN_FILE}")
