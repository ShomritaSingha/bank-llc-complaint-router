"""Read inbox message metadata and display snapshots without changing Gmail."""

from dataclasses import dataclass
from datetime import datetime, timezone
from email.header import decode_header, make_header
import sys
import time


def timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class Message:
    id: str
    received_ms: int
    subject: str


@dataclass(frozen=True)
class Snapshot:
    total: int
    messages: list[Message]


def fetch_snapshot(service, cache: dict[str, Message]) -> Snapshot:
    users = service.users()
    total = users.labels().get(
        userId="me", id="INBOX", fields="messagesTotal"
    ).execute()["messagesTotal"]
    ids = set()
    page = None
    while True:
        response = users.messages().list(
            userId="me", labelIds=["INBOX"], maxResults=500, pageToken=page,
            fields="messages(id),nextPageToken",
        ).execute()
        ids.update(item["id"] for item in response.get("messages", []))
        page = response.get("nextPageToken")
        if not page:
            break

    # Gmail list has no documented sort parameter. Sort by internalDate rather
    # than trusting list order; keep metadata in memory for subsequent polls.
    messages = []
    for message_id in sorted(ids):
        if message_id in cache:
            messages.append(cache[message_id])
            continue
        data = users.messages().get(
            userId="me", id=message_id, format="metadata",
            metadataHeaders=["Subject"], fields="id,internalDate,payload/headers",
        ).execute()
        subject = next((header["value"] for header in data.get("payload", {}).get("headers", [])
                        if header["name"].lower() == "subject"), "")
        subject = str(make_header(decode_header(subject)))
        # Keep each subject on one line, including untrusted terminal controls.
        subject = " ".join("".join(c if c.isprintable() else " " for c in subject).split())
        messages.append(Message(message_id, int(data["internalDate"]), subject or "(No subject)"))
    if (total == 0) != (len(messages) == 0):
        raise RuntimeError("Inbox changed during check; retry")
    messages.sort(key=lambda message: (message.received_ms, message.id), reverse=True)
    # Commit cache updates only after the entire check succeeds.
    cache.update((message.id, message) for message in messages)
    return Snapshot(total, messages)


def print_messages(messages: list[Message]) -> None:
    for number, message in enumerate(messages, start=1):
        received = datetime.fromtimestamp(message.received_ms / 1000, tz=timezone.utc).astimezone()
        print(f"{number}. {received.isoformat(timespec='seconds')} — {message.subject}", flush=True)


def run_checks(service, *, watch: bool = False, sleep=time.sleep) -> int:
    cache: dict[str, Message] = {}
    seen: set[str] = set()
    initial = True
    try:
        while True:
            checked_at = timestamp()
            try:
                snapshot = fetch_snapshot(service, cache)
            except Exception as error:
                status = getattr(getattr(error, "resp", None), "status", None)
                reason = f"HTTP {status}" if status else type(error).__name__
                print(f"[{checked_at}] Gmail check failed ({reason}). "
                      "Check network, Gmail API access, and authorization; no snapshot available.",
                      file=sys.stderr, flush=True)
                if not watch:
                    return 1
            else:
                new = [message for message in snapshot.messages if message.id not in seen]
                print(f"[{checked_at}] Check succeeded. Total inbox messages: {snapshot.total}", flush=True)
                if snapshot.total == 0:
                    print("Inbox is empty.", flush=True)
                elif initial:
                    print("Most recent inbox messages (up to 10):", flush=True)
                    print_messages(snapshot.messages[:10])
                elif new:
                    print(f"New inbox messages: {len(new)}", flush=True)
                    print_messages(new)
                else:
                    print("No new inbox messages.", flush=True)
                seen.update(message.id for message in snapshot.messages)
                initial = False
            if not watch:
                return 0
            sleep(15)
    except KeyboardInterrupt:
        print("\nStopped watching.", flush=True)
        return 0
