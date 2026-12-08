"""Read-only dashboard projections. No agents, senders, workers or write paths."""

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo
import json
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
        groups["Case status"][case.get("Case status", "Open")].add(case["Case ID"])
        label = routing_label(case)
        bucket = "Routed" if label == ROUTED else "Needs review" if label in (REVIEW, UNCERTAIN) else "Awaiting routing"
        groups["Routing"][bucket].add(case["Case ID"])
    return {group: {label: len(ids) for label, ids in counts.items()} for group, counts in groups.items()}


def time_to_route(cases):
    rows = []
    for case in cases:
        if case.get("Source") == "Synthetic demo":
            continue
        received = original_received(case)
        sent = [parsed_time(row.get("Sent Time")) for row in case.get("confirmed", [])]
        if received and sent and all(value is not None for value in sent) and min(sent) >= received:
            first = min(sent)
            rows.append({"Case ID": case["Case ID"], "First routed time": first,
                         "Minutes to route": (first - received).total_seconds() / 60,
                         "Team": next(row["Team"] for row in case["confirmed"] if parsed_time(row.get("Sent Time")) == first)})
    return rows


def recent_activity(cases, limit=5):
    events = {}
    for case in cases:
        for row in case.get("emails", []):
            if row.get("Intake Decision") not in ELIGIBLE:
                continue
            timestamp = parsed_time(row.get("Received Time"))
            if timestamp:
                key = "email:" + row["Gmail Message ID"]
                events[key] = {"key": key, "time": timestamp.isoformat(), "Case ID": case["Case ID"], "Team": case["Team"],
                               "Event": "Follow-up received" if row["Intake Decision"] == "FOLLOW_UP" else "Complaint received"}
        for row in case.get("confirmed", []):
            timestamp = parsed_time(row.get("Sent Time"))
            if timestamp:
                key = "sent:" + row["Gmail Sent-Message ID"]
                events[key] = {"key": key, "time": timestamp.isoformat(), "Case ID": case["Case ID"],
                               "Team": row["Team"], "Event": "Assignment confirmed"}
    return sorted(events.values(), key=lambda event: (parsed_time(event["time"]), event["key"]), reverse=True)[:limit]


def complaint_category(case):
    return CATEGORIES.get(case.get("Product"), "Unclassified" if case.get("Product") in ("", "Not classified", None) else "Unknown")


def category_counts(cases):
    counts = {"All": len({case["Case ID"] for case in cases})}
    counts.update({label: len({case["Case ID"] for case in cases if complaint_category(case) == label})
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


class DashboardRefresh:
    """Share a rate-limited, read-only snapshot across dashboard sessions."""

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
                self._data = loader()
            except Exception as error:
                status = getattr(getattr(error, "resp", None), "status", None)
                if status == 429:
                    delay = self._retry_delay
                    self._retry_delay = min(delay * 2, 300)
                    self._error = f"Google Sheets is rate-limiting reads (HTTP 429). Retrying in about {delay} seconds."
                elif isinstance(error, DashboardReadError):
                    self._error = f"Sheets read failed: {error}"
                else:
                    detail = f"HTTP {status}" if status else type(error).__name__
                    self._error = f"Sheets read failed: {detail}. Check the app's Sheets connection."
            else:
                self._error = ""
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


CASE_DETAIL_FIELDS = (
    "Severity", "Potential Compliance Risk", "Triage Reason", "Review Required",
    "Draft Resolution Plan", "Assessed Message IDs", "Lookup Status", "Cited Record IDs",
)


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
            "assignments": assignments, "confirmed": confirmed,
            "Plan current": bool(expected) and id_set(case.get("Assessed Message IDs")) == classified == expected,
            **{field: case.get(field, "") for field in CASE_DETAIL_FIELDS}}


@dataclass
class DashboardData:
    workbook: str
    refreshed_at: str
    metrics: dict
    team_counts: dict
    cases: list
    last_activity: str
    missing_assignments: bool = False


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
    properties = store.metadata()
    specs = {
        "Email Log": ("Gmail Message ID", "Thread ID", "Received Time", "Subject", "Intake Decision", "Linked Case ID"),
        "Complaint Summary": ("Case ID", "Product", "Issue Type", "Agent 2 Summary", "Classified Message IDs",
                              "Evidence", "Evidence Message ID", "Last Activity", "Opened Time", "Team", "Dept", "Department", "Assigned Team", "Status", *CASE_DETAIL_FIELDS),
        "Assignments": ("Case ID", "Classified Message IDs", "Team", "Delivery Status", "Gmail Sent-Message ID",
                        "Sent Time", "Reason", "Notification ID", "Is Update", "Product", "Issue Type", "Agent 2 Summary"),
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
    result = store.api.values().batchGet(
        spreadsheetId=workbook, ranges=ranges, valueRenderOption="FORMULA",
    ).execute().get("valueRanges", [])
    if len(result) != len(titles):
        raise DashboardReadError("Sheets returned an incomplete batch for the configured workbook.")
    for requested, value_range in zip(titles, result):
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


def combine_dashboard_data(live, demo):
    if {case["Case ID"] for case in live.cases} & {case["Case ID"] for case in demo.cases}:
        raise DashboardReadError("Live and demo workbooks have overlapping case IDs.")
    return DashboardData(
        workbook=live.workbook,
        refreshed_at=max(live.refreshed_at, demo.refreshed_at),
        metrics={key: count + demo.metrics[key] for key, count in live.metrics.items()},
        team_counts={key: count + demo.team_counts[key] for key, count in live.team_counts.items()},
        cases=[{**case, "Source": source}
               for dataset, source in ((live, "Live"), (demo, "Synthetic demo"))
               for case in dataset.cases],
        last_activity=latest_time([live.last_activity, demo.last_activity]),
        missing_assignments=live.missing_assignments or demo.missing_assignments,
    )


def load_dashboard():
    from complaint_router.gmail_auth import SetupError
    from complaint_router.sheets_auth import connect, spreadsheet_id

    try:
        import os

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
        live = read_dashboard(service, workbook)
        demo_workbook = os.environ.get("DEMO_GOOGLE_SHEETS_SPREADSHEET_ID", "").strip()
        if demo_workbook and demo_workbook != workbook:
            return combine_dashboard_data(live, read_dashboard(service, demo_workbook))
        return live
    except SetupError as error:
        raise DashboardReadError(str(error)) from None


def filter_cases(cases, team="All teams", status="All statuses", search=""):
    return [case for case in cases if (team == "All teams" or case["Team"] == team)
            and (status == "All statuses" or case["Status"] == status)
            and search.strip().casefold() in case["Case ID"].casefold()]
