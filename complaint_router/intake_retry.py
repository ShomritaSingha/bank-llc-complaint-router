"""Explicit correction of one saved, unlinked clarification. Never sends email."""

from datetime import datetime
import sys

from complaint_router.intake import DECISIONS, Email, ProcessingError, validate_decision
from complaint_router.sheets_store import CASES, LOG, SheetsStore, cells, workbook_lock
from complaint_router.worker_diagnostics import safe_reason


def retry_saved(store, message_id, get_provider):
    """Caller holds the writer lock. Recover before inferring or creating IDs."""
    store.recover()
    properties, data = store.snapshot()
    index = next((i for i, row in enumerate(data[LOG][1:], 1) if row[0] == message_id), None)
    if index is None:
        raise ProcessingError("Saved Gmail message ID was not found; no changes made.")
    original = data[LOG][index]
    if original[6] not in DECISIONS:
        raise ProcessingError("Existing email row has incompatible account/decision; review it locally.")
    if original[8] or original[6] != "NEEDS_CLARIFICATION":
        return {"status": "skipped", "decision": original[6], "case_id": original[8]}
    if not original[3] or "@" not in original[3] or not original[9]:
        raise ProcessingError("Saved intake sender/account is missing; original data preserved.")
    try:
        received = datetime.fromisoformat(original[2])
        if received.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError):
        raise ProcessingError("Saved intake timestamp is invalid; original data preserved.") from None
    email = Email(original[0], original[1], original[3], round(received.timestamp() * 1000), original[4], original[5])
    candidates = store.candidates(data, email.sender, original[9])
    decision = validate_decision(get_provider().decide(email, candidates), {row["case_id"] for row in candidates})
    # Detect edits while Groq was running, including candidate context changes.
    fresh_properties, fresh = store.snapshot(refresh=True)
    if fresh != data or fresh_properties != properties:
        raise ProcessingError("Saved intake changed during reconsideration; retry with current data.")
    headers = data[LOG][0]
    if "Intake Review History" not in headers:
        prop = properties[LOG]
        extended = [*headers, "Intake Review History"]
        requests = []
        if len(extended) > prop["gridProperties"]["columnCount"]:
            requests.append({"updateSheetProperties": {"properties": {"sheetId": prop["sheetId"],
                "gridProperties": {"columnCount": len(extended)}}, "fields": "gridProperties.columnCount"}})
        requests.append(cells(prop["sheetId"], 0, extended))
        store.batch(requests)
        properties, data = store.snapshot(refresh=True)
        # Header extension must not hide an intervening row edit.
        if data[LOG][index][:len(original)] != original:
            raise ProcessingError("Saved intake changed during reconsideration; retry with current data.")
    reference = store.save(email, decision, original[9], properties, data, retry_log_index=index)
    return {"status": "reconsidered", "decision": decision["decision"], "case_id": reference}


def retry_command(message_id):
    from complaint_router.intake_provider import GroqProvider
    from complaint_router.sheets_auth import connect, spreadsheet_id

    provider = None
    def get_provider():
        nonlocal provider
        if provider is None:
            provider = GroqProvider()
        return provider
    try:
        store = SheetsStore(connect(), spreadsheet_id())
        with workbook_lock(store.directory), store.read_session():
            result = retry_saved(store, message_id, get_provider)
        print(f"Intake retry: {result['status']} | {result['decision']} | {result['case_id'] or 'no case'}")
        print("No email sent. Saved linked cases can resume through the existing worker.")
        return 0
    except KeyboardInterrupt:
        print("Intake retry stopped. Preserve recovery state and rerun.")
        return 130
    except Exception as error:
        print(f"Intake retry failed: {safe_reason(error)}", file=sys.stderr)
        return 1
    finally:
        if provider is not None:
            provider.client.close()
