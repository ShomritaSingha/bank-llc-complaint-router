"""Separate Sheets desktop authorization; never modifies the Gmail token."""

import json
import os
from pathlib import Path
import re
import subprocess

from complaint_router.gmail_auth import CREDENTIALS, SetupError

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
TOKEN = Path("config/sheets/token.json")
STATE_DIR = Path("config/sheets")


def verify_local_paths():
    for path in (Path(".env"), CREDENTIALS, TOKEN, STATE_DIR / "pending.json"):
        ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", str(path)], capture_output=True)
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", str(path)], capture_output=True)
        if ignored.returncode != 0 or tracked.returncode != 1:
            raise SetupError("Local configuration, tokens, and recovery files must be ignored and untracked.")


def spreadsheet_id():
    from dotenv import load_dotenv

    verify_local_paths()
    load_dotenv(".env", override=False)
    value = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SetupError("Set GOOGLE_SHEETS_SPREADSHEET_ID in .env to the ID from your existing workbook URL.")
    return value


def connect(*, persist_token=True, allow_authorization=True):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    import google_auth_httplib2
    import httplib2

    verify_local_paths()
    if not CREDENTIALS.is_file():
        raise SetupError("Missing config/gmail/credentials.json desktop OAuth client; see README.")
    credentials = None
    if TOKEN.exists():
        saved = json.loads(TOKEN.read_text())
        if set(saved.get("scopes", [])) != set(SCOPES):
            raise SetupError("Sheets token scopes differ. Remove only config/sheets/token.json and authorize again.")
        credentials = Credentials.from_authorized_user_info(saved, SCOPES)
    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            if not allow_authorization:
                raise SetupError("Dry run requires existing Sheets authorization. Run sheets init separately first.")
            credentials = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES).run_local_server(
                host="localhost", port=0, prompt="select_account consent", include_granted_scopes="false",
                timeout_seconds=180, authorization_prompt_message="Opening Sheets authorization in your browser...",
            )
        if set(credentials.granted_scopes or credentials.scopes or []) != set(SCOPES):
            raise SetupError("Sheets read/write consent was not granted. Authorize the Sheets token again.")
        if persist_token:
            STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = TOKEN.with_suffix(".json.tmp")
            fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(credentials.to_json())
            temporary.chmod(0o600)
            temporary.replace(TOKEN)
    if persist_token:
        TOKEN.chmod(0o600)
    http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=30))
    return build("sheets", "v4", http=http, cache_discovery=False)
