"""Ordinary Python assignment policy. No language model dependencies."""

from dataclasses import dataclass, field
import hashlib
import json
import re
from complaint_router.triage import email_triage

TEAMS = {"Credit card": "Card Services", "Personal loan": "Loan Servicing", "Deposit account": "Banking Services"}


def normalized(value):
    return " ".join(str(value).split()).casefold()


def valid_email(value):
    if not isinstance(value, str) or len(value) > 254 or value != value.strip():
        return False
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+", value):
        return False
    local = value.split("@", 1)[0]
    return len(local) <= 64 and not (local.startswith(".") or local.endswith(".") or ".." in local)


def message_ids(value):
    data = json.loads(value)
    if not isinstance(data, list) or not data or any(not isinstance(item, str) or not item.strip() for item in data):
        raise ValueError("invalid classified message IDs")
    if len(set(data)) != len(data):
        raise ValueError("duplicate classified message IDs")
    return sorted(data)


@dataclass
class Assignment:
    case_id: str
    product: str = ""
    issue: str = ""
    summary: str = ""
    ids: tuple = ()
    team: str = ""
    recipient: str = ""
    status: str = "Awaiting classification"
    reason: str = "Agent 2 classification is incomplete."
    notification_id: str = ""
    resolution_plan: str = ""
    triage: dict = field(default_factory=dict)


def resolve(case, directory, workbook):
    item = Assignment(str(case.get("Case ID", "")), str(case.get("Product", "")),
                      str(case.get("Issue Type", "")), str(case.get("Agent 2 Summary", "")))
    item.triage = email_triage(case)
    if not re.fullmatch(r"CASE-[A-Za-z0-9-]+", item.case_id):
        item.status, item.reason = "Needs review", "Missing or invalid permanent case ID."
        return item
    if item.product and item.product not in TEAMS:
        item.status, item.reason = "Needs review", "Unknown or unsupported product; no team was inferred."
        return item
    if not item.product or not item.issue.strip() or not item.summary.strip() or not case.get("Classified Message IDs"):
        return item
    item.status = "Needs review"
    if item.product not in TEAMS:
        item.reason = "Unknown or unsupported product; no team was inferred."
        return item
    item.team = TEAMS[item.product]
    try:
        item.ids = tuple(message_ids(case["Classified Message IDs"]))
    except (ValueError, TypeError):
        item.reason = "Classified Gmail message IDs are malformed."
        return item
    if any(case.get(name) and normalized(case[name]) != normalized(item.team)
           for name in ("Team", "Dept", "Department", "Assigned Team")):
        item.reason = "Case department conflicts with the product mapping."
        return item
    matches = [row for row in directory if normalized(row.get("Team", "")) == normalized(item.team)]
    if len(matches) != 1:
        item.reason = "Team Directory has no unique matching team row."
        return item
    row = matches[0]
    # Team is the directory lookup key. Optional Product/Dept columns are
    # annotations, not a second classification vocabulary or recipient source.
    recipient = row.get("Email", "")
    if not valid_email(recipient):
        item.reason = "Team Directory must contain one valid bare email address."
        return item
    if any("\r" in value or "\n" in value for value in (item.case_id, item.issue, item.team)):
        item.reason = "Assignment header contains a line break."
        return item
    item.recipient = recipient
    item.notification_id = "bankllc-" + hashlib.sha256(json.dumps(
        [workbook, item.case_id, list(item.ids)], separators=(",", ":"), ensure_ascii=True,
    ).encode()).hexdigest()
    item.status, item.reason = "Ready", "Product maps to one validated directory recipient."
    return item
