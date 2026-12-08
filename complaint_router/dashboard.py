"""Read-only dashboard projections. No agents, senders, workers or write paths."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo
import json
import os
import re

from complaint_router.routing_policy import TEAMS, normalized
from complaint_router.sheets_store import SheetsStore

AWAITING = "Awaiting classification"
PENDING = "Pending routing"
ROUTED = "Routed"
REVIEW = "Needs review"
UNCERTAIN = "Delivery uncertain"
STATUSES = (AWAITING, PENDING, ROUTED, REVIEW, UNCERTAIN)
ELIGIBLE = ("NEW_COMPLAINT", "FOLLOW_UP")
CATEGORIES = {"Credit card": "Credit Card", "Personal loan": "Loan", "Deposit account": "Banking"}
EASTERN = ZoneInfo("America/New_York")


def case_key(case):
    return case.get("Case key", case["Case ID"])


def source_label(case):
    return case.get("Source", "Live")


def time_to_route(cases):
    """Synthetic assignment times never enter live performance measurements."""
    values = []
    for case in cases:
        if source_label(case) != "Live":
            continue
        received = original_received(case)
        originals = {row["Gmail Message ID"] for row in case.get("emails", []) if row.get("Intake Decision") == "NEW_COMPLAINT"}
        first_sends = []
        for row in case.get("confirmed", []):
            flag = normalized(str(row.get("Is Update", "")))
            if flag in ("yes", "true", "1") or str(row.get("Subject", "")).startswith("[Update]"):
                continue
            # Legacy rows without a send-kind marker are safe only when their
            # recorded message set is the original complaint alone.
            if not flag and id_set(row.get("Classified Message IDs")) != originals:
                continue
            sent = parsed_time(row.get("Sent Time"))
            if sent is not None:
                first_sends.append((sent, row))
        if received and first_sends:
            sent, assignment = min(first_sends, key=lambda pair: pair[0])
            if sent < received:
                continue
            receipt = next(row["Received Time"] for row in case["emails"] if row.get("Intake Decision") == "NEW_COMPLAINT" and parsed_time(row.get("Received Time")) == received)
            values.append({"Case ID": case["Case ID"], "Case key": case_key(case), "First routed time": sent,
                           "Sent Time": assignment["Sent Time"], "Received Time": receipt, "Team": assignment["Team"],
                           "Minutes to route": (sent - received).total_seconds() / 60})
    return values


def latest_live_route(cases):
    return max(time_to_route(cases), key=lambda row: (row["First routed time"], row["Case key"]), default=None)


def team_case_counts(cases):
    counts = {team: set() for team in [*TEAMS.values(), "Unassigned"]}
    for case in cases:
        counts.get(case["Team"], counts["Unassigned"]).add(case_key(case))
    return {team: len(ids) for team, ids in counts.items()}


def original_received(case):
    originals = [parsed_time(row.get("Received Time")) for row in case.get("emails", [])
                 if row.get("Intake Decision") == "NEW_COMPLAINT"]
    valid = [value for value in originals if value is not None]
    return min(valid) if valid else None


def filter_case_scope(cases, start=None, end=None, case_status="All"):
    result = []
    for case in cases:
        received = original_received(case)
        day = received.astimezone(EASTERN).date() if received else None
        if (start is not None or end is not None) and (day is None or
                (start is not None and day < start) or (end is not None and day > end)):
            continue
        if case_status != "All" and case.get("Case status", "Open") != case_status:
            continue
        result.append(case)
    return result


def routing_label(case):
    if case["Status"] in (AWAITING, PENDING):
        latest_ids = {row["Gmail Message ID"] for row in case.get("emails", []) if row.get("Intake Decision") in ELIGIBLE}
        if any((id_set(row.get("Classified Message IDs")) or set()) < latest_ids for row in case.get("confirmed", [])):
            return "Update pending"
        return "Awaiting routing"
    return case["Status"]


def status_counts(cases):
    groups = {"Case status": {"Open": set(), "Resolved": set()},
              "Routing": {"Awaiting routing": set(), "Routed": set(), "Needs review": set()}}
    for case in cases:
        groups["Case status"][case.get("Case status", "Open")].add(case_key(case))
        label = routing_label(case)
        bucket = "Routed" if label == ROUTED else "Needs review" if label in (REVIEW, UNCERTAIN) else "Awaiting routing"
        groups["Routing"][bucket].add(case_key(case))
    return {group: {label: len(ids) for label, ids in counts.items()} for group, counts in groups.items()}


def recent_activity(cases, limit=5):
    events = {}
    for case in cases:
        prefix = case_key(case) + ":" if source_label(case) != "Live" else ""
        for row in case.get("emails", []):
            if row.get("Intake Decision") not in ELIGIBLE:
                continue
            timestamp = parsed_time(row.get("Received Time"))
            if timestamp:
                key = prefix + "email:" + row["Gmail Message ID"]
                events[key] = {"key": key, "time": timestamp.isoformat(), "Case ID": case["Case ID"], "Team": case["Team"],
                               "Event": "Follow-up received" if row["Intake Decision"] == "FOLLOW_UP" else "Complaint received",
                               "Case key": case_key(case), "Source": source_label(case)}
        for row in case.get("confirmed", []):
            timestamp = parsed_time(row.get("Sent Time"))
            if timestamp:
                key = prefix + "sent:" + row["Gmail Sent-Message ID"]
                events[key] = {"key": key, "time": timestamp.isoformat(), "Case ID": case["Case ID"],
                               "Team": row["Team"], "Event": "Assignment confirmed", "Case key": case_key(case), "Source": source_label(case)}
    return sorted(events.values(), key=lambda event: (parsed_time(event["time"]), event["key"]), reverse=True)[:limit]


def complaint_category(case):
    return CATEGORIES.get(case.get("Product"), "Unclassified" if case.get("Product") in ("", "Not classified", None) else "Unknown")


def category_counts(cases):
    counts = {"All": len({case_key(case) for case in cases})}
    counts.update({label: len({case_key(case) for case in cases if complaint_category(case) == label})
                   for label in CATEGORIES.values()})
    return counts


def complaint_subject(case):
    emails = case.get("emails", [])
    original = next((email for email in emails if email.get("Intake Decision") == "NEW_COMPLAINT"), None)
    return (original or (emails[0] if emails else {})).get("Subject") or "(No subject)"


def filter_complaints(cases, category="All", search=""):
    query = search.strip().casefold()
    return [case for case in cases if (category == "All" or complaint_category(case) == category)
            and (not query or query in case["Case ID"].casefold()
                 or any(query in email.get("Subject", "").casefold() for email in case.get("emails", [])))]


class DashboardReadError(Exception):
    """A safe setup/data error suitable for display without raw API responses."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class DashboardRefresh:
    """PR #8 pattern: one shared read-only snapshot, one reader, bounded cooldown."""

    def __init__(self):
        self._lock = Lock()
        self._data = None
        self._error = ""
        self._next_read = 0.0
        self._retry_delay = 60

    def read(self, loader):
        with self._lock:
            if monotonic() < self._next_read:
                return self._data, self._error
            delay = 60
            try:
                data = loader()
            except Exception as error:
                status = getattr(error, "status", None) or getattr(getattr(error, "resp", None), "status", None)
                if status == 429:
                    delay = self._retry_delay
                    self._retry_delay = min(300, delay * 2)
                    self._error = f"Sheets read rate limit (HTTP 429). Retrying in about {delay} seconds."
                elif isinstance(error, DashboardReadError):
                    self._error = f"Sheets read failed: {error}"
                else:
                    detail = f"HTTP {status}" if isinstance(status, int) else type(error).__name__
                    self._error = f"Sheets read failed ({detail}). Check existing authorization and configuration."
            else:
                self._data, self._error = data, ""
                self._retry_delay = 60
            self._next_read = monotonic() + delay
            return self._data, self._error


def parsed_time(value):
    try:
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def latest_time(values):
    dates = [parsed_time(value) for value in values]
    dates = [date for date in dates if date is not None]
    return max(dates).isoformat(timespec="seconds") if dates else ""


def id_set(value):
    try:
        values = json.loads(value)
        if (not isinstance(values, list) or not values or
                any(not isinstance(item, str) or not item.strip() for item in values) or len(values) != len(set(values))):
            return None
        return set(values)
    except (ValueError, TypeError):
        return None


def redact_addresses(value):
    return re.sub(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[address hidden]", str(value))


def unique_rows(rows, key, table):
    seen = set()
    for row in rows:
        value = row.get(key)
        if not value or value in seen:
            raise DashboardReadError(f"{table} has a missing or duplicate {key}; review the saved data.")
        seen.add(value)


CASE_DETAIL_FIELDS = ("Severity", "Potential Compliance Risk", "Review Required", "Triage Reason",
                      "Draft Resolution Plan", "Assessed Message IDs", "Cited Record IDs", "Lookup Status", "Lookup Evidence")


def project_case(case, logs, history):
    case_id = case["Case ID"]
    emails = [row for row in logs if row.get("Linked Case ID") == case_id]
    emails.sort(key=lambda row: (parsed_time(row.get("Received Time")) or datetime.min.replace(tzinfo=timezone.utc), row["Gmail Message ID"]))
    eligible = [row for row in emails if row.get("Intake Decision") in ELIGIBLE]
    expected = {row["Gmail Message ID"] for row in eligible}
    classified = id_set(case.get("Classified Message IDs"))
    assignments = [row for row in history if row.get("Case ID") == case_id]
    assignments.sort(key=lambda row: parsed_time(row.get("Sent Time")) or datetime.min.replace(tzinfo=timezone.utc))
    # Earlier confirmed delivery remains part of history even when a new email
    # makes the current case version unclassified or pending routing.
    confirmed = [row for row in assignments if row.get("Delivery Status") == "Routed"
                 and row.get("Gmail Sent-Message ID") and id_set(row.get("Classified Message IDs"))
                 and id_set(row["Classified Message IDs"]).issubset(expected)
                 and row.get("Team") in TEAMS.values()]
    current = [row for row in assignments if classified is not None and id_set(row.get("Classified Message IDs")) == classified]
    product = case.get("Product", "")
    team = TEAMS.get(product, "Unassigned")
    status, reason = AWAITING, "The latest linked complaint/follow-up has not been classified."
    if not expected or not any(row.get("Intake Decision") == "NEW_COMPLAINT" for row in eligible):
        status, reason = REVIEW, "No linked original complaint is recorded for this case."
    elif any(parsed_time(row.get("Received Time")) is None for row in eligible):
        status, reason = REVIEW, "A linked email has an invalid received timestamp."
    elif classified is None:
        if case.get("Classified Message IDs"):
            status, reason = REVIEW, "Saved classified message IDs are malformed."
    elif classified != expected:
        if not classified.issubset(expected):
            status, reason = REVIEW, "Classified message IDs include messages not linked to this case."
    elif not all(case.get(name) for name in ("Product", "Issue Type", "Agent 2 Summary")):
        pass
    elif product not in TEAMS:
        status, reason = REVIEW, "Unknown product; no team can be selected."
    elif any(case.get(name) and normalized(case[name]) != normalized(team) for name in ("Team", "Dept", "Department", "Assigned Team")):
        status, reason = REVIEW, "Saved case department conflicts with the product mapping."
    else:
        status, reason = PENDING, "The latest classified version has no confirmed team assignment."
        matching = [row for row in current if row in confirmed and row.get("Team") == team and
                    all(not row.get(key) or row[key] == case.get(key) for key in ("Product", "Issue Type", "Agent 2 Summary"))]
        uncertain = [row for row in assignments if row.get("Delivery Status") in ("Sending", "Needs review", "Delivery uncertain")]
        if uncertain:
            latest = uncertain[-1]
            status = UNCERTAIN if latest.get("Delivery Status") in ("Sending", "Delivery uncertain") else REVIEW
            reason = latest.get("Reason") or "Delivery is unresolved; review/reconcile the saved notification."
        elif matching:
            status, reason = ROUTED, "The latest classified version has a confirmed Gmail team assignment."
        elif current and any(row.get("Delivery Status") == "Routed" for row in current):
            status, reason = REVIEW, "A Routed record is missing confirmation or conflicts with the current classification."
        elif current:
            reason = current[-1].get("Reason") or reason
    return {"Case ID": case_id, "Case status": "Resolved" if normalized(case.get("Status", "")) in ("closed", "resolved") else "Open",
            "Product": product or "Not classified", "Issue": case.get("Issue Type", ""),
            "Summary": case.get("Agent 2 Summary", ""), "Team": team,
            "Latest activity": latest_time([case.get("Last Activity"), case.get("Opened Time")]
                                             + [row.get("Received Time") for row in emails] + [row.get("Sent Time") for row in assignments]),
            "Status": status, "Reason": reason, "Evidence": case.get("Evidence", ""),
            "Evidence Message ID": case.get("Evidence Message ID", ""), "emails": emails,
            **{name: case.get(name, "") or "" for name in CASE_DETAIL_FIELDS},
            "Plan current": bool(expected) and id_set(case.get("Assessed Message IDs")) == classified == expected,
            "assignments": assignments, "confirmed": confirmed}


@dataclass
class DashboardData:
    workbook: str
    refreshed_at: str
    metrics: dict
    team_counts: dict
    cases: list
    last_activity: str
    missing_assignments: bool = False
    source_counts: dict = field(default_factory=dict)


def build_dashboard(logs, summaries, assignments, workbook=""):
    unique_rows(logs, "Gmail Message ID", "Email Log")
    unique_rows(summaries, "Case ID", "Complaint Summary")
    cases = [project_case(row, logs, assignments) for row in summaries]
    teams = dict.fromkeys(TEAMS.values(), 0)
    routed = 0
    for case in cases:
        if case["confirmed"]:
            routed += 1
            teams[case["confirmed"][-1]["Team"]] += 1
    return DashboardData(workbook, datetime.now(timezone.utc).isoformat(timespec="seconds"),
        {"Emails logged": len(logs), "Unique cases": len(cases),
         "Follow-ups": sum(row.get("Intake Decision") == "FOLLOW_UP" for row in logs),
         "Cases with confirmed assignment": routed}, teams, cases,
        latest_time([row.get("Received Time") for row in logs] + [row.get("Sent Time") for row in assignments]
                    + [row.get("Last Activity") for row in summaries]))


def read_dashboard(service, workbook):
    """Only metadata/get operations; no recover/init/agents or send capability."""
    store = SheetsStore(service, workbook)
    return _read_dashboard(store, workbook)


def _read_dashboard(store, workbook):
    properties = store.metadata()
    specs = {
        "Email Log": ("Gmail Message ID", "Thread ID", "Received Time", "Subject", "Intake Decision", "Linked Case ID"),
        "Complaint Summary": ("Case ID", "Product", "Issue Type", "Agent 2 Summary", "Classified Message IDs",
                              "Evidence", "Evidence Message ID", "Last Activity", "Opened Time", "Team", "Dept", "Department", "Assigned Team", "Status", *CASE_DETAIL_FIELDS),
        "Assignments": ("Case ID", "Classified Message IDs", "Team", "Delivery Status", "Gmail Sent-Message ID",
                        "Sent Time", "Reason", "Notification ID", "Is Update", "Product", "Issue Type", "Agent 2 Summary", "Subject"),
    }
    tables = {}
    titles = {}
    missing_assignments = False
    for requested in specs:
        matches = [title for title in properties if normalized(title) == normalized(requested)]
        if len(matches) != 1:
            if not matches and requested == "Assignments":
                tables[requested] = []
                missing_assignments = True
                continue
            raise DashboardReadError(f"{requested} tab is missing or ambiguous in the configured workbook.")
        titles[requested] = matches[0]
    ranges = ["'" + title.replace("'", "''") + "'" for title in titles.values()]
    result = store.api.values().batchGet(spreadsheetId=workbook, ranges=ranges,
                                         valueRenderOption="FORMULA").execute().get("valueRanges", [])
    if len(result) != len(titles):
        raise DashboardReadError("Sheets returned an incomplete batch; no partial snapshot was published.")
    for (requested, actual), value_range in zip(titles.items(), result):
        names = specs[requested]
        rows = value_range.get("values", [])
        if not rows:
            raise DashboardReadError(f"{requested} has no headers; complete setup separately.")
        headers = [normalized(name) for name in rows[0]]
        if len(headers) != len(set(headers)):
            raise DashboardReadError(f"{requested} has ambiguous column headers.")
        required = (names[:1] if requested == "Complaint Summary" else names[:6] if requested == "Email Log" else names[:5])
        if not all(normalized(name) in headers for name in required):
            raise DashboardReadError(f"{requested} is missing required saved-data headers.")
        indices = {name: headers.index(normalized(name)) for name in names if normalized(name) in headers}
        tables[requested] = [{name: row[index] if index < len(row) else "" for name, index in indices.items()}
                             for row in rows[1:] if any(row)]
    result = build_dashboard(tables["Email Log"], tables["Complaint Summary"], tables["Assignments"], workbook)
    result.missing_assignments = missing_assignments
    return result


def combine_dashboards(live, demo=None):
    datasets = [("Live", live)] + ([("Synthetic demo", demo)] if demo is not None else [])
    cases, sources, metrics = [], {}, dict.fromkeys(live.metrics, 0)
    teams = dict.fromkeys(TEAMS.values(), 0)
    for label, data in datasets:
        sources[label] = len(data.cases)
        for case in data.cases:
            # Each workbook was joined independently by exact saved identifiers.
            key = case["Case ID"] if label == "Live" else "synthetic:" + data.workbook + ":" + case["Case ID"]
            cases.append({**case, "Source": label, "Case key": key})
        for name, count in data.metrics.items():
            metrics[name] += count
        for team, count in data.team_counts.items():
            teams[team] += count
    return DashboardData(live.workbook, min(data.refreshed_at for _, data in datasets), metrics, teams, cases,
                         latest_time([data.last_activity for _, data in datasets]),
                         any(data.missing_assignments for _, data in datasets), sources)


def read_source(service, workbook, label):
    try:
        return read_dashboard(service, workbook)
    except DashboardReadError as error:
        raise DashboardReadError(f"{label} workbook: {error}", status=error.status) from None
    except Exception as error:
        status = getattr(error, "status", None) or getattr(getattr(error, "resp", None), "status", None)
        reason = f"HTTP {status}" if isinstance(status, int) else type(error).__name__
        raise DashboardReadError(f"{label} workbook read failed ({reason}); no partial snapshot was published.", status=status) from None


def load_dashboard():
    from complaint_router.gmail_auth import SetupError
    from complaint_router.sheets_auth import connect, spreadsheet_id

    try:
        workbook = spreadsheet_id()
        account_json = os.environ.get("DASHBOARD_SERVICE_ACCOUNT_JSON")
        if account_json:
            from google.oauth2.service_account import Credentials
            from googleapiclient.discovery import build

            try:
                credentials = Credentials.from_service_account_info(
                    json.loads(account_json),
                    scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
                )
            except (ValueError, KeyError, TypeError):
                raise DashboardReadError("Invalid dashboard service account JSON in hosting secrets.") from None
            service = build("sheets", "v4", credentials=credentials, cache_discovery=False)
        else:
            # Reuse read capability without OAuth prompts, token writes or writer locks.
            service = connect(persist_token=False, allow_authorization=False)
        demo_id = os.environ.get("DEMO_GOOGLE_SHEETS_SPREADSHEET_ID", "").strip()
        if demo_id and not re.fullmatch(r"[A-Za-z0-9_-]+", demo_id):
            raise DashboardReadError("DEMO_GOOGLE_SHEETS_SPREADSHEET_ID is invalid.")
        if demo_id == workbook:
            raise DashboardReadError("Live and synthetic workbooks must be different; duplicate loading was prevented.")
        live = read_source(service, workbook, "Live")
        demo = read_source(service, demo_id, "Synthetic demo") if demo_id else None
        return combine_dashboards(live, demo)
    except SetupError as error:
        raise DashboardReadError(str(error)) from None


def filter_cases(cases, team="All teams", status="All statuses", search=""):
    return [case for case in cases if (team == "All teams" or case["Team"] == team)
            and (status == "All statuses" or case["Status"] == status)
            and search.strip().casefold() in case["Case ID"].casefold()]
