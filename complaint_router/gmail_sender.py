"""Explicit send authorization and deterministic Gmail delivery/reconciliation."""

import base64
from datetime import datetime, timezone
from email.message import EmailMessage
from email.header import decode_header, make_header
from email.utils import parseaddr
import json
import os
from pathlib import Path
import subprocess

from complaint_router.gmail_auth import CREDENTIALS, SetupError
from complaint_router.intake import ProcessingError

SENDER = "bankllcmaryland@gmail.com"
TOKEN = Path("config/gmail-send/token.json")
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.send"]


def connect():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    import google_auth_httplib2
    import httplib2

    for path in (CREDENTIALS, TOKEN):
        ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", str(path)], capture_output=True)
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", str(path)], capture_output=True)
        if ignored.returncode != 0 or tracked.returncode != 1:
            raise SetupError("Sending credentials and token must be Git-ignored and untracked.")
    if not CREDENTIALS.is_file():
        raise SetupError("Missing existing desktop client config/gmail/credentials.json.")
    credentials = None
    if TOKEN.exists():
        saved = json.loads(TOKEN.read_text())
        if set(saved.get("scopes", [])) != set(SCOPES):
            raise SetupError("Send token scopes differ; remove only config/gmail-send/token.json and authorize again.")
        credentials = Credentials.from_authorized_user_info(saved, SCOPES)
    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            credentials = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES).run_local_server(
                host="localhost", port=0, prompt="select_account consent", include_granted_scopes="false",
                timeout_seconds=180, authorization_prompt_message="Choose the Bank LLC sending account in your browser...",
            )
        if set(credentials.granted_scopes or credentials.scopes or []) != set(SCOPES):
            raise SetupError("Gmail read and send consent was not granted for the sending token.")
        TOKEN.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = TOKEN.with_suffix(".json.tmp")
        fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(credentials.to_json())
        temporary.chmod(0o600)
        temporary.replace(TOKEN)
    TOKEN.chmod(0o600)
    http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=30))
    return build("gmail", "v1", http=http, cache_discovery=False)


def outbound_id(notification):
    return f"<{notification}@bankllc-complaint-router.invalid>"


def make_message(record):
    message = EmailMessage()
    message["From"] = f"Bank LLC Complaint Desk <{SENDER}>"
    message["To"] = record["Recipient"]
    message["Subject"] = record["Subject"]
    message["Message-ID"] = record["Outbound Message-ID"]
    message["X-Bank-LLC-Notification-ID"] = record["Notification ID"]
    message.set_content(
        f"Hi {record['Team']},\n\nCase ID: {record['Case ID']}\nProduct: {record['Product']}\n"
        f"Issue: {record['Issue Type']}\nSummary: {record['Agent 2 Summary']}\n\n"
        + (f"Severity: {record.get('Severity', 'Unknown')}\n"
           f"Potential Compliance Risk: {record.get('Potential Compliance Risk', 'Unknown')}\n"
           f"Review Required: {record.get('Review Required', 'Yes')}\n"
           f"Triage Reason: {record.get('Triage Reason', 'Not yet recorded.')}\n"
           "Triage flags only — not verified compliance findings.\n\n")
        + ("Proposed resolution — for team review\n" + record["Draft Resolution Plan"] + "\n\n"
           if record.get("Draft Resolution Plan") else "") +
        "Requested action: Please review this case and investigate the reported issue.\n\n"
        "Bank LLC Complaint Desk\n"
    )
    return message


class GmailSender:
    def __init__(self, service):
        self.service = service

    def verify_account(self):
        account = self.service.users().getProfile(userId="me", fields="emailAddress").execute()["emailAddress"]
        if account.casefold() != SENDER:
            raise ProcessingError(f"Sending account mismatch: connected {account}; required {SENDER}. No assignments were sent.")

    def send(self, record):
        raw = base64.urlsafe_b64encode(make_message(record).as_bytes()).decode()
        response = self.service.users().messages().send(userId="me", body={"raw": raw}).execute(num_retries=0)
        if not isinstance(response.get("id"), str) or not response["id"]:
            raise ProcessingError("Gmail did not return a sent-message ID; delivery is uncertain.")
        return response["id"], datetime.now(timezone.utc).isoformat(timespec="seconds")

    def reconcile(self, record):
        messages = self.service.users().messages()
        found, page = [], None
        while True:
            response = messages.list(userId="me", labelIds=["SENT"],
                q="rfc822msgid:" + record["Outbound Message-ID"].strip("<>"),
                pageToken=page, maxResults=100, fields="messages(id),nextPageToken").execute()
            found.extend(item["id"] for item in response.get("messages", []))
            page = response.get("nextPageToken")
            if not page:
                break
        if not found:
            return None
        if len(set(found)) != 1:
            raise ProcessingError("Multiple Sent messages match the notification; manual review is required.")
        data = messages.get(userId="me", id=found[0], format="metadata",
                            metadataHeaders=["Message-ID", "From", "To", "Subject"],
                            fields="id,labelIds,internalDate,payload/headers").execute()
        headers = {item["name"].casefold(): item["value"] for item in data.get("payload", {}).get("headers", [])}
        subject = str(make_header(decode_header(headers.get("subject", ""))))
        if ("SENT" not in data.get("labelIds", []) or headers.get("message-id", "").strip() != record["Outbound Message-ID"] or
                parseaddr(headers.get("from", ""))[1].casefold() != SENDER or
                headers.get("to", "").casefold() != record["Recipient"].casefold() or
                subject != record["Subject"]):
            raise ProcessingError("Sent message does not match the recorded assignment; manual review is required.")
        sent = datetime.fromtimestamp(int(data["internalDate"]) / 1000, timezone.utc).isoformat(timespec="seconds")
        return data["id"], sent
