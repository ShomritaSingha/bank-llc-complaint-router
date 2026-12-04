"""Local desktop OAuth, restricted to Gmail read-only access."""

import json
import os
from pathlib import Path
import subprocess

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS = Path("config/gmail/credentials.json")
TOKEN = Path("config/gmail/token.json")


class SetupError(Exception):
    """An actionable setup error safe to display in the terminal."""


def verify_ignored() -> None:
    """Refuse OAuth unless both actual paths are ignored and untracked."""
    for path in (CREDENTIALS, TOKEN):
        ignored = subprocess.run(
            ["git", "check-ignore", "--quiet", "--", str(path)],
            capture_output=True, check=False,
        )
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", str(path)],
            capture_output=True, check=False,
        )
        if ignored.returncode != 0 or tracked.returncode != 1:
            raise SetupError(
                f"OAuth stopped: {path} must be Git-ignored and untracked. "
                "Run from the repository root and check .gitignore before signing in."
            )


def connect():
    verify_ignored()
    if not CREDENTIALS.is_file():
        raise SetupError(
            f"Missing desktop OAuth client: {CREDENTIALS}. "
            "Follow the Google setup instructions in README.md."
        )

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    import google_auth_httplib2
    import httplib2

    credentials = None
    if TOKEN.exists():
        saved = json.loads(TOKEN.read_text())
        if set(saved.get("scopes", [])) != set(SCOPES):
            raise SetupError("Cached token has different scopes. Remove config/gmail/token.json and sign in again.")
        credentials = Credentials.from_authorized_user_info(saved, SCOPES)
    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
            credentials = flow.run_local_server(
                host="localhost", port=0, prompt="select_account consent",
                timeout_seconds=180,
                authorization_prompt_message="Opening Google sign-in in your browser...",
            )
        if set(credentials.granted_scopes or credentials.scopes or []) != set(SCOPES):
            raise SetupError("Google did not grant exactly Gmail read-only access. Revoke this app's access and sign in again.")
        # Atomic replacement; the token is private to the current macOS user.
        temporary = TOKEN.with_suffix(".json.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(credentials.to_json())
        temporary.chmod(0o600)
        temporary.replace(TOKEN)
    TOKEN.chmod(0o600)
    http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=30))
    return build("gmail", "v1", http=http, cache_discovery=False)
