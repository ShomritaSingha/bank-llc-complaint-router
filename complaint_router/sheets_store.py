"""Atomic, literal-cell case persistence with fixed-position write recovery.

Single writer per workbook. The local lock covers init, recovery, reads and saves.
Do not structurally edit managed tabs or use another Mac while a save is pending.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import uuid

from complaint_router.intake import ProcessingError

LOG = "Email Log"
CASES = "Complaint Summary"
HEADERS = {
    LOG: ["Gmail Message ID", "Thread ID", "Received Time", "Sender", "Subject", "Original Message",
          "Intake Decision", "Reason", "Linked Case ID", "Gmail Account"],
    CASES: ["Case ID", "Sender", "Issue Description", "Status", "Opened Time", "Last Activity", "Gmail Account"],
}


def cells(sheet_id, row, values):
    return {"updateCells": {"start": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": 0},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": str(value)}} for value in values]}],
            "fields": "userEnteredValue"}}


def column_name(number):
    name = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        name = chr(65 + remainder) + name
    return name


@contextmanager
def workbook_lock(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProcessingError("Another local Sheets writer is running. Wait for it to finish.") from None
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class SheetsStore:
    def __init__(self, service, spreadsheet_id, state_root=Path("config/sheets/state")):
        self.api = service.spreadsheets()
        self.id = spreadsheet_id
        key = hashlib.sha256(spreadsheet_id.encode()).hexdigest()
        self.directory = Path(state_root) / key
        self.pending = self.directory / "pending.json"

    def metadata(self):
        result = self.api.get(spreadsheetId=self.id,
                              fields="sheets(properties(sheetId,title,gridProperties))").execute()
        return {sheet["properties"]["title"]: sheet["properties"] for sheet in result["sheets"]}

    def rows(self, title, properties):
        end = column_name(properties["gridProperties"]["columnCount"])
        return self.api.values().get(
            spreadsheetId=self.id, range=f"'{title}'!A1:{end}{properties['gridProperties']['rowCount']}",
            valueRenderOption="FORMULA",
        ).execute().get("values", [])

    def batch(self, requests):
        self.api.batchUpdate(spreadsheetId=self.id, body={"requests": requests}).execute()

    def init(self):
        properties = self.metadata()
        next_id = max((item["sheetId"] for item in properties.values()), default=0) + 1
        requests = []
        for title, headers in HEADERS.items():
            if title not in properties:
                sheet_id = next_id
                next_id += 1
                requests.append({"addSheet": {"properties": {"title": title, "sheetId": sheet_id,
                                 "gridProperties": {"rowCount": 1000, "columnCount": 12, "frozenRowCount": 1}}}})
                requests.append(cells(sheet_id, 0, headers))
            else:
                rows = self.rows(title, properties[title])
                if not rows:
                    requests.append(cells(properties[title]["sheetId"], 0, headers))
                elif rows[0][:len(headers)] != headers:
                    raise ProcessingError(f"{title} has incompatible headers; existing data was preserved.")
        if requests:
            self.batch(requests)

    def snapshot(self):
        properties = self.metadata()
        data = {}
        for title, headers in HEADERS.items():
            if title not in properties:
                raise ProcessingError("Missing tracking tabs. Run python -m complaint_router sheets init first.")
            rows = self.rows(title, properties[title])
            if not rows or rows[0][:len(headers)] != headers or len(set(rows[0])) != len(rows[0]):
                raise ProcessingError(f"{title} headers changed; no save attempted.")
            width = len(rows[0])
            if any(any(row[width:]) for row in rows):
                raise ProcessingError(f"{title} has data without column headers; existing data preserved.")
            data[title] = [row[:width] + [""] * (width - len(row)) for row in rows]
            ids = [row[0] for row in data[title][1:] if any(row)]
            if any(not value for value in ids) or len(ids) != len(set(ids)):
                raise ProcessingError(f"{title} contains missing or duplicate IDs; fix the rows before saving.")
        return properties, data

    def recover(self):
        if not self.pending.exists():
            return False
        plan = json.loads(self.pending.read_text())
        if plan["spreadsheet_id"] != self.id:
            raise ProcessingError("Recovery journal belongs to another workbook.")
        properties = self.metadata()
        data = {}
        for title in {edit["title"] for edit in plan["edits"]}:
            if title not in properties:
                raise ProcessingError("Recovery target tab is missing; preserve the journal for review.")
            rows = self.rows(title, properties[title])
            width = len(rows[0]) if rows else 0
            data[title] = [row + [""] * max(0, width - len(row)) for row in rows]
        for edit in plan["edits"]:
            title, row = edit["title"], edit["row"]
            expected_headers = edit.get("headers", HEADERS.get(title, []))
            if expected_headers and (not data[title] or data[title][0][:len(expected_headers)] != expected_headers):
                raise ProcessingError("Recovery target headers changed; preserve the journal for review.")
            if properties[title]["sheetId"] != edit["sheet_id"]:
                raise ProcessingError("Tracking tab changed during recovery; preserve the journal and review it locally.")
            width = len(edit["after"])
            actual = data[title][row][:width] if row < len(data[title]) else []
            actual += [""] * (width - len(actual))
            if actual != edit["before"] and actual != edit["after"]:
                raise ProcessingError("Recovery row changed externally. Preserve the journal; do not rerun on another Mac.")
        # The same row/cell writes are idempotent even if a timed-out request
        # eventually arrives. No append requests or new IDs are generated here.
        self.batch(plan["requests"])
        self.pending.unlink()
        return True

    def candidates(self, data, sender, account):
        result = []
        for row in data[CASES][1:]:
            case_id, owner, issue, status, opened, last, mailbox = row[:7]
            if owner.casefold() != sender.casefold() or mailbox != account or status.strip().upper() not in ("OPEN", "IN_PROGRESS", "PENDING"):
                continue
            messages = [{"message_id": log[0], "thread_id": log[1], "received_time": log[2],
                         "sender": log[3], "subject": log[4], "body": log[5]}
                        for log in data[LOG][1:] if log[8] == case_id and log[9] == account and log[3].casefold() == sender.casefold()]
            result.append({"case_id": case_id, "issue_description": issue, "status": status,
                           "opened_time": opened, "last_activity": last, "messages": messages})
        return result

    def save(self, email, decision, account, properties, data):
        if self.pending.exists():
            raise ProcessingError("A pending write must be recovered before another email is saved.")
        received = datetime.fromtimestamp(email.received_ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
        kind = decision["decision"]
        reference = decision["matched_case_id"] or ""
        edits = []
        if kind == "NEW_COMPLAINT":
            reference = "CASE-" + uuid.uuid5(uuid.NAMESPACE_URL, f"{self.id}/{account}/{email.message_id}").hex.upper()
            if any(row[0] == reference for row in data[CASES][1:]):
                raise ProcessingError("Case already exists without its email log; review workbook consistency.")
            issue = " ".join((email.body or email.subject).split())[:240]
            edits.append((CASES, len(data[CASES]), [reference, email.sender.casefold(), issue, "OPEN", received, received, account]))
        elif kind == "FOLLOW_UP":
            index = next(i for i, row in enumerate(data[CASES]) if row[0] == reference)
            row = list(data[CASES][index])
            row[5] = max(row[5], received)
            edits.append((CASES, index, row))
        edits.append((LOG, len(data[LOG]), [email.message_id, email.thread_id, received, email.sender.casefold(),
                     email.subject, email.body, kind, decision["reason"], reference, account]))
        self.commit_edits(edits, properties, data)
        return reference

    def commit_edits(self, edits, properties, data):
        """Journal fixed-position literal writes for intake and classification."""
        if self.pending.exists():
            raise ProcessingError("Recover the pending write before saving another change.")
        plan = {"spreadsheet_id": self.id, "edits": [], "requests": []}
        for title, index, row in edits:
            width = len(data[title][0])
            row = list(row) + [""] * (width - len(row))
            if any(len(str(value).encode("utf-16-le")) // 2 > 50000 for value in row):
                raise ProcessingError("Email exceeds Sheets' cell text limit; no rows written. Item remains eligible for retry.")
            prop = properties[title]
            if index >= prop["gridProperties"]["rowCount"]:
                plan["requests"].append({"updateSheetProperties": {"properties": {"sheetId": prop["sheetId"],
                    "gridProperties": {"rowCount": index + 1000}}, "fields": "gridProperties.rowCount"}})
            before = data[title][index] if index < len(data[title]) else [""] * width
            plan["edits"].append({"title": title, "sheet_id": prop["sheetId"], "row": index,
                                  "headers": data[title][0], "before": before, "after": row})
            plan["requests"].append(cells(prop["sheetId"], index, row))
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.pending.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(plan, stream)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.pending)
        directory_fd = os.open(self.directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        self.batch(plan["requests"])
        self.pending.unlink()
