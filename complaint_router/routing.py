"""Explicit CLI-only team routing and durable delivery; never calls an LLM."""

from collections import Counter
import json
import sys

from complaint_router.gmail_sender import GmailSender, outbound_id
from complaint_router.intake import ProcessingError, display_text
from complaint_router.routing_policy import resolve, message_ids, normalized
from complaint_router.sheets_store import CASES, SheetsStore, cells, workbook_lock
from complaint_router.worker_diagnostics import safe_reason
from complaint_router.sheets_requests import SheetsRequestError
from complaint_router.assess import PLAN, current_draft
from complaint_router.triage import TRIAGE_COLUMNS

DIRECTORY = "Team Directory"
ASSIGNMENTS = "Assignments"
ASSIGNMENT_HEADERS = ["Notification ID", "Case ID", "Classified Message IDs", "Team", "Recipient",
    "Delivery Status", "Gmail Sent-Message ID", "Sent Time", "Reason", "Subject", "Product",
    "Issue Type", "Agent 2 Summary", "Is Update", "Outbound Message-ID", PLAN, *TRIAGE_COLUMNS]


class RoutingStore:
    def __init__(self, store):
        self.store = store

    def table(self, title):
        properties = self.store.metadata()
        if title not in properties:
            return properties, []
        rows = self.store.rows(title, properties[title])
        if not rows:
            return properties, []
        headers = rows[0]
        if not all(isinstance(name, str) and name for name in headers) or len(headers) != len(set(headers)):
            raise ProcessingError(f"{title} has blank or duplicate headers; no changes made.")
        if any(any(row[len(headers):]) for row in rows):
            raise ProcessingError(f"{title} has unlabelled data; no changes made.")
        return properties, [list(row) + [""] * (len(headers) - len(row)) for row in rows]

    def records(self, title):
        _, rows = self.table(title)
        if not rows:
            return []
        return [dict(zip(rows[0], row)) for row in rows[1:] if any(row)]

    def assignments(self):
        records = self.records(ASSIGNMENTS)
        ids = [row.get("Notification ID") for row in records if row.get("Notification ID")]
        if len(ids) != len(set(ids)):
            raise ProcessingError("Assignments has duplicate notification IDs; review it before sending.")
        return records

    def directory_records(self):
        properties = self.store.metadata()
        matches = [title for title in properties if normalized(title) == normalized(DIRECTORY)]
        if len(matches) != 1:
            detail = "missing" if not matches else "ambiguous"
            raise ProcessingError(f"Team Directory tab is {detail} in the configured workbook; "
                                  "exactly one tab must match ignoring capitalization and surrounding spaces.")
        _, rows = self.table(matches[0])  # Use the actual tab title in the API range.
        if not rows:
            raise ProcessingError("Team Directory is empty; add Team and Email headers and the team rows.")
        keys = [normalized(name) for name in rows[0]]
        if len(keys) != len(set(keys)):
            raise ProcessingError("Team Directory has ambiguous headers after ignoring capitalization/spaces.")
        if not {"team", "email"}.issubset(keys):
            raise ProcessingError("Team Directory is missing required Team or Email headers.")
        canonical = {"team": "Team", "email": "Email", "product": "Product", "dept": "Dept"}
        headers = [canonical.get(key, original) for key, original in zip(keys, rows[0])]
        return [dict(zip(headers, row)) for row in rows[1:] if any(row)]

    def plans(self):
        cases = self.records(CASES)
        if not cases and CASES not in self.store.metadata():
            raise ProcessingError("Complaint Summary is missing; run intake/classification first.")
        ids = [row.get("Case ID") for row in cases]
        if len(ids) != len(set(ids)):
            raise ProcessingError("Complaint Summary has duplicate case IDs; review it before routing.")
        directory = self.directory_records()
        history = self.assignments()
        result = []
        for case in cases:
            plan = resolve(case, directory, self.store.id)
            related = [row for row in history if row.get("Case ID") == plan.case_id]
            if plan.status == "Ready":
                current = next((row for row in related if row.get("Notification ID") == plan.notification_id), None)
                if current:
                    if not matches(plan, current):
                        plan.status, plan.reason = "Needs review", "Recorded assignment differs from current case/directory; no automatic reassignment."
                    elif current.get("Delivery Status") == "Routed":
                        if current.get("Gmail Sent-Message ID") and current.get("Sent Time"):
                            plan.status, plan.reason = "Routed", "Unchanged assignment already sent."
                        else:
                            plan.status, plan.reason = "Needs review", "Routed record is missing Gmail delivery confirmation."
                    elif current.get("Delivery Status") not in ("Intended",):
                        plan.status, plan.reason = "Needs review", "Previous send requires Sent reconciliation; no automatic resend."
                elif related:
                    try:
                        if any(row.get("Delivery Status") != "Routed" or not row.get("Notification ID") for row in related):
                            raise ValueError
                        previous = [set(message_ids(row["Classified Message IDs"])) for row in related]
                        if not all(old < set(plan.ids) for old in previous):
                            raise ValueError
                    except (ValueError, KeyError, TypeError):
                        plan.status, plan.reason = "Needs review", "Previous notifications are unresolved or the classified message set is not a follow-up extension."
            if plan.status == "Ready":
                if current_draft(case):
                    plan.resolution_plan = case[PLAN]
                else:
                    plan.status, plan.reason = "Awaiting resolution plan", "A saved Agent 3 draft must match the latest classification before sending."
            result.append(plan)
        return result

    def init_assignments(self):
        properties, rows = self.table(ASSIGNMENTS)
        requests = []
        if ASSIGNMENTS not in properties:
            sheet_id = max((prop["sheetId"] for prop in properties.values()), default=0) + 1
            requests.append({"addSheet": {"properties": {"sheetId": sheet_id, "title": ASSIGNMENTS,
                "gridProperties": {"rowCount": 1000, "columnCount": len(ASSIGNMENT_HEADERS), "frozenRowCount": 1}}}})
            requests.append(cells(sheet_id, 0, ASSIGNMENT_HEADERS))
        else:
            headers = rows[0] if rows else []
            extended = headers + [name for name in ASSIGNMENT_HEADERS if name not in headers]
            if extended != headers:
                prop = properties[ASSIGNMENTS]
                if prop["gridProperties"]["columnCount"] < len(extended):
                    requests.append({"updateSheetProperties": {"properties": {"sheetId": prop["sheetId"],
                        "gridProperties": {"columnCount": len(extended)}}, "fields": "gridProperties.columnCount"}})
                requests.append(cells(prop["sheetId"], 0, extended))
        if requests:
            self.store.batch(requests)

    def write(self, record):
        properties, rows = self.table(ASSIGNMENTS)
        headers = rows[0]
        key = headers.index("Notification ID")
        index = next((i for i, row in enumerate(rows[1:], 1) if row[key] == record["Notification ID"]), len(rows))
        row = list(rows[index]) if index < len(rows) else [""] * len(headers)
        for name in ASSIGNMENT_HEADERS:
            row[headers.index(name)] = record.get(name, "")
        self.store.commit_edits([(ASSIGNMENTS, index, row)], properties, {ASSIGNMENTS: rows})


def matches(plan, record):
    subject = f"[{plan.case_id}] {plan.team} — {plan.issue}"
    if record.get("Is Update") == "yes":
        subject = "[Update] " + subject
    return record.get("Is Update") in ("yes", "no") and all(record.get(name) == value for name, value in (
        ("Case ID", plan.case_id), ("Team", plan.team), ("Recipient", plan.recipient),
        ("Product", plan.product), ("Issue Type", plan.issue), ("Agent 2 Summary", plan.summary),
        ("Classified Message IDs", json.dumps(list(plan.ids))),
        ("Outbound Message-ID", outbound_id(plan.notification_id)),
        ("Subject", subject),
    ))


def intended_record(plan, update):
    subject = f"[{plan.case_id}] {plan.team} — {plan.issue}"
    if update:
        subject = "[Update] " + subject
    record = dict(zip(ASSIGNMENT_HEADERS, [plan.notification_id, plan.case_id, json.dumps(list(plan.ids)),
        plan.team, plan.recipient, "Intended", "", "", "Intent saved before Gmail send.", subject,
        plan.product, plan.issue, plan.summary, "yes" if update else "no", outbound_id(plan.notification_id), plan.resolution_plan]))
    record.update(plan.triage)
    return record


def show(plan):
    print(" | ".join(display_text(value) for value in (plan.case_id, plan.product or "-", plan.issue or "-",
        plan.team or "-", plan.recipient or "-", plan.status, plan.reason)), flush=True)


def run_routes(store, *, dry_run=True, case_id=None, sender=None, held_case_ids=None, diagnose=None):
    counts = Counter(sent=0, reconciled=0, skipped=0, review=0, awaiting=0, errors=0)
    held_case_ids = set(held_case_ids or ())
    plans = store.plans()
    if case_id and not any(plan.case_id == case_id for plan in plans):
        raise ProcessingError("Requested case ID was not found; no assignments sent.")
    if dry_run:
        for plan in plans:
            if case_id is None or plan.case_id == case_id:
                show(plan)
        return counts
    if sender is None:
        raise ProcessingError("Sending requires an explicitly authorized Gmail sender.")
    sender.verify_account()  # Before tab creation, recovery writes, or any send.
    store.store.recover()
    store.init_assignments()
    # A previously attempted send is never automatically sent again. Even zero
    # search results can mean delayed indexing rather than non-delivery.
    for record in store.assignments():
        if record.get("Case ID") in held_case_ids:
            continue
        if case_id and record.get("Case ID") != case_id:
            continue
        if record.get("Delivery Status") not in ("Sending", "Needs review") or not record.get("Outbound Message-ID"):
            continue
        try:
            found = sender.reconcile(record)
            if found:
                record.update({"Delivery Status": "Routed", "Gmail Sent-Message ID": found[0],
                               "Sent Time": found[1], "Reason": "Confirmed in Gmail Sent by stable outbound identifier."})
                counts["reconciled"] += 1
            else:
                record.update({"Delivery Status": "Needs review", "Reason": "No confirmed Sent match; delivery remains uncertain. Do not resend."})
            store.write(record)
        except Exception as error:
            counts["errors"] += 1
            if diagnose:
                diagnose("routing", "Error", record.get("Case ID"), error=error)
            if isinstance(error, SheetsRequestError) and error.status == 429:
                return counts
            # Preserve the attempted-send marker even if reconciliation/write fails.
            print("Delivery reconciliation failed; prior send remains blocked for review.", file=sys.stderr)
            if store.store.pending.exists():
                return counts
            try:
                record["Delivery Status"] = "Needs review"
                record["Reason"] = "Sent reconciliation failed; delivery is uncertain. Do not resend."
                store.write(record)
            except Exception:
                return counts
    for plan in store.plans():
        if plan.case_id in held_case_ids:
            counts["held"] += 1
            if diagnose:
                diagnose("routing", "Held", plan.case_id, reason="Classification or resolution drafting failed; assignment held until retry.")
            continue
        if case_id and plan.case_id != case_id:
            continue
        show(plan)
        if plan.status != "Ready":
            counts[{"Routed": "skipped", "Awaiting classification": "awaiting", "Awaiting resolution plan": "awaiting_draft"}.get(plan.status, "review")] += 1
            if diagnose and plan.status != "Routed":
                # Policy reasons are fixed application text, never case content.
                diagnose("routing", plan.status, plan.case_id, reason=safe_reason(ProcessingError(plan.reason)))
            continue
        history = store.assignments()
        current = next((row for row in history if row.get("Notification ID") == plan.notification_id), None)
        record = current or intended_record(plan, any(row.get("Case ID") == plan.case_id and row.get("Delivery Status") == "Routed" for row in history))
        record[PLAN] = plan.resolution_plan  # Freeze the proposal before the first send attempt.
        record.update(plan.triage)  # Flags never enter notification IDs or delivery matching.
        try:
            if current is None:
                store.write(record)  # No send until the intended assignment is confirmed saved.
            record["Delivery Status"] = "Sending"
            record["Reason"] = "Send attempt reserved; any uncertain outcome requires reconciliation."
            store.write(record)  # Durable at-most-one attempt, even across a crash.
            try:
                sent_id, sent_time = sender.send(record)
            except Exception:
                counts["errors"] += 1
                if diagnose:
                    diagnose("routing", "Error", plan.case_id, reason="Gmail send outcome uncertain; reconcile Sent before any further action. No automatic resend.")
                record["Delivery Status"] = "Needs review"
                record["Reason"] = "Gmail send outcome uncertain; reconcile Sent before any further action."
                store.write(record)
                counts["review"] += 1
                print(f"{plan.case_id} | Needs review | Gmail send outcome uncertain; no automatic resend.", flush=True)
                continue
            record.update({"Delivery Status": "Routed", "Gmail Sent-Message ID": sent_id,
                           "Sent Time": sent_time, "Reason": "Gmail confirmed the send."})
            store.write(record)
            counts["sent"] += 1
            print(f"{plan.case_id} | Routed | Gmail confirmed the assignment.", flush=True)
        except Exception as error:
            counts["errors"] += 1
            if diagnose:
                diagnose("routing", "Error", plan.case_id, error=error)
            print(f"{plan.case_id} | Write failed or uncertain; stopping. Preserve recovery state and rerun.", file=sys.stderr)
            break
    print("Routing: " + " | ".join(f"{key}: {counts[key]}" for key in ("sent", "reconciled", "skipped", "review", "awaiting", "errors")), flush=True)
    return counts


def route_command(*, dry_run=True, case_id=None):
    from complaint_router.gmail_auth import SetupError
    from complaint_router.sheets_auth import connect, spreadsheet_id

    try:
        workbook = spreadsheet_id()
        service = connect(persist_token=not dry_run, allow_authorization=not dry_run)
        store = RoutingStore(SheetsStore(service, workbook))
        if dry_run:
            counts = run_routes(store, dry_run=True, case_id=case_id)
        else:
            from complaint_router.gmail_sender import connect as send_connect

            sender = GmailSender(send_connect())
            with workbook_lock(store.store.directory):
                counts = run_routes(store, dry_run=False, case_id=case_id, sender=sender)
        return int(counts["errors"] > 0 or counts["review"] > 0)
    except (SetupError, ProcessingError) as error:
        print(f"Routing stopped: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRouting stopped. Keep recovery state; an attempted send must be reconciled before retry.")
        return 130
    except Exception:
        print("Routing failed. Check Sheets/Gmail authorization and preserve recovery state; no automatic resend.", file=sys.stderr)
        return 1
