"""Atomic, literal-cell case persistence with fixed-position write recovery.

Single writer per workbook. The local lock covers init, recovery, reads and saves.
Do not structurally edit managed tabs or use another Mac while a save is pending.
"""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import uuid

from complaint_router.intake import ProcessingError
from complaint_router.sheets_requests import execute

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
        self._read_cache = None

    @contextmanager
    def read_session(self):
        """One writer/cycle only. Do not reuse cached state across polls."""
        previous = self._read_cache
        self._read_cache = {"properties": None, "rows": {}}
        try:
            yield
        finally:
            self._read_cache = previous

    def invalidate_reads(self):
        if self._read_cache is not None:
            self._read_cache = {"properties": None, "rows": {}}

    def metadata(self):
        if self._read_cache is not None and self._read_cache["properties"] is not None:
            return deepcopy(self._read_cache["properties"])
        result = execute(self.api.get(spreadsheetId=self.id,
                         fields="sheets(properties(sheetId,title,gridProperties))"), "spreadsheets.get")
        properties = {sheet["properties"]["title"]: sheet["properties"] for sheet in result["sheets"]}
        if self._read_cache is not None:
            self._read_cache["properties"] = deepcopy(properties)
        return properties

    @staticmethod
    def _range(title, properties):
        end = column_name(properties["gridProperties"]["columnCount"])
        escaped = title.replace("'", "''")
        return f"'{escaped}'!A1:{end}{properties['gridProperties']['rowCount']}"

    def rows(self, title, properties):
        if self._read_cache is not None:
            if title not in self._read_cache["rows"]:
                metadata = self.metadata()
                managed = {"email log", "complaint summary", "team directory", "assignments"}
                titles = [name for name in metadata if name == title or " ".join(name.split()).casefold() in managed]
                result = execute(self.api.values().batchGet(
                    spreadsheetId=self.id, ranges=[self._range(name, metadata[name]) for name in titles],
                    valueRenderOption="FORMULA"), "spreadsheets.values.batchGet")
                ranges = result.get("valueRanges", [])
                if len(ranges) != len(titles):
                    raise ProcessingError("Sheets batch read returned incomplete tracking data; retry required.")
                self._read_cache["rows"].update({name: item.get("values", []) for name, item in zip(titles, ranges)})
            return deepcopy(self._read_cache["rows"][title])
        return execute(self.api.values().get(
            spreadsheetId=self.id, range=self._range(title, properties),
            valueRenderOption="FORMULA"), "spreadsheets.values.get").get("values", [])

    def batch(self, requests):
        try:
            execute(self.api.batchUpdate(spreadsheetId=self.id, body={"requests": requests}), "spreadsheets.batchUpdate")
        except BaseException:
            self.invalidate_reads()  # Outcome may be uncertain; journal remains authoritative.
            raise
        self._update_reads(requests)

    def _update_reads(self, requests):
        """Reflect confirmed fixed-cell writes without rereading every tab."""
        if self._read_cache is None or self._read_cache["properties"] is None:
            return
        for request in requests:
            if "updateCells" in request:
                edit = request["updateCells"]
                start = edit["start"]
                title = next((name for name, prop in self._read_cache["properties"].items()
                              if prop["sheetId"] == start["sheetId"]), None)
                rows = self._read_cache["rows"].get(title)
                if rows is None:
                    continue
                for offset, entry in enumerate(edit["rows"]):
                    index = start.get("rowIndex", 0) + offset
                    while len(rows) <= index:
                        rows.append([])
                    column = start.get("columnIndex", 0)
                    values = [cell["userEnteredValue"]["stringValue"] for cell in entry["values"]]
                    rows[index] += [""] * max(0, column + len(values) - len(rows[index]))
                    rows[index][column:column + len(values)] = values
            elif "updateSheetProperties" in request:
                changed = request["updateSheetProperties"]["properties"]
                for prop in self._read_cache["properties"].values():
                    if prop["sheetId"] == changed["sheetId"]:
                        prop["gridProperties"].update(changed.get("gridProperties", {}))
            else:
                self.invalidate_reads()  # New tabs or other structural changes.
                return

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

    def snapshot(self, *, refresh=False):
        if refresh:
            self.invalidate_reads()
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

    def save(self, email, decision, account, properties, data, *, retry_log_index=None):
        if self.pending.exists():
            raise ProcessingError("A pending write must be recovered before another email is saved.")
        received = datetime.fromtimestamp(email.received_ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
        kind = decision["decision"]
        reference = decision["matched_case_id"] or ""
        edits = []
        previous = None
        if retry_log_index is not None:
            previous = data[LOG][retry_log_index]
            if (previous[0] != email.message_id or previous[6] != "NEEDS_CLARIFICATION" or previous[8]
                    or previous[9] != account or previous[3].casefold() != email.sender.casefold()
                    or previous[1] != email.thread_id or previous[4:6] != [email.subject, email.body]):
                raise ProcessingError("Only the original unlinked clarification row may be reconsidered.")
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
        if previous is None:
            edits.append((LOG, len(data[LOG]), [email.message_id, email.thread_id, received, email.sender.casefold(),
                         email.subject, email.body, kind, decision["reason"], reference, account]))
        else:
            revised = list(previous)  # Preserve all original metadata, body and custom cells.
            history_column = data[LOG][0].index("Intake Review History")
            try:
                history = json.loads(previous[history_column]) if previous[history_column] else []
                if not isinstance(history, list):
                    raise ValueError
            except (TypeError, ValueError):
                raise ProcessingError("Intake review history is invalid; original data preserved.") from None
            history.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "previous_decision": previous[6], "previous_reason": previous[7],
                "decision": kind, "reason": decision["reason"], "case_id": reference})
            revised[6:9] = [kind, decision["reason"], reference]
            revised[history_column] = json.dumps(history)
            edits.append((LOG, retry_log_index, revised))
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
