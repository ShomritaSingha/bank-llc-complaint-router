"""Persistent Agent 1 orchestration using validated decisions and Sheets state."""

from collections import Counter
import sys

from complaint_router.intake import DECISIONS, ProcessingError, display_text, validate_decision
from complaint_router.sheets_store import CASES, LOG, SheetsStore, workbook_lock
from complaint_router.sheets_requests import SheetsRequestError


def run_saved(emails, provider, store, account, get_classifier=None, *, diagnose=None):
    counts = Counter(logged=0, cases=0, followups=0, skipped=0, errors=0, recovered=0)
    print(f"Provider: {display_text(provider.name)} | Model: {display_text(provider.model)}", flush=True)
    print("SAVE mode: Gmail remains read-only; decisions and original messages are stored in Sheets.", flush=True)
    handoff = None
    if get_classifier is not None:
        from complaint_router.classify_graph import build_handoff

        handoff = build_handoff(store, get_classifier)

    def classify_saved(message_id, case_id, decision):
        if handoff is None or decision not in ("NEW_COMPLAINT", "FOLLOW_UP") or not case_id:
            return
        try:
            output = handoff.invoke({"message_id": message_id, "case_id": case_id, "decision": decision})
            counts["agent2_" + output["result"]] += 1
        except Exception as error:
            counts["classification_errors"] += 1
            counts["errors"] += 1
            detail = str(error) if isinstance(error, ProcessingError) else "Provider or Sheets request failed; retry classification."
            print(f"Agent 2 ERROR: {case_id} | {detail}", file=sys.stderr, flush=True)
    try:
        if store.recover():
            counts["recovered"] += 1
            print("Recovered one pending atomic write without another model call.", flush=True)
        for email in sorted({email.message_id: email for email in emails}.values(),
                            key=lambda item: (item.received_ms, item.message_id)):
            reference = None
            try:
                properties, data = store.snapshot()
                existing = next((row for row in data[LOG][1:] if row[0] == email.message_id), None)
                if existing:
                    reference = existing[8]
                    if existing[9] != account or existing[6] not in DECISIONS:
                        raise ProcessingError("Existing email row has incompatible account/decision; review it locally.")
                    if existing[6] in ("NEW_COMPLAINT", "FOLLOW_UP") and not any(
                        row[0] == existing[8] and row[1].casefold() == email.sender.casefold() and row[6] == account
                        for row in data[CASES][1:]
                    ):
                        raise ProcessingError("Existing email references a missing or mismatched case; review workbook consistency.")
                    counts["skipped"] += 1
                    print(f"SKIPPED previously processed: {display_text(email.subject)}", flush=True)
                    classify_saved(email.message_id, existing[8], existing[6])
                    if store.pending.exists():
                        break
                    continue
                if not email.sender or "@" not in email.sender:
                    raise ProcessingError("Email has no usable sender address.")
                candidates = store.candidates(data, email.sender, account)
                decision = validate_decision(provider.decide(email, candidates), {case["case_id"] for case in candidates})
                reference = store.save(email, decision, account, properties, data)
                counts["logged"] += 1
                counts["cases"] += decision["decision"] == "NEW_COMPLAINT"
                counts["followups"] += decision["decision"] == "FOLLOW_UP"
                print(f"{display_text(email.subject)} | {decision['decision']} | {reference or 'no case'} | "
                      f"{display_text(decision['reason'])}", flush=True)
                classify_saved(email.message_id, reference, decision["decision"])
                if store.pending.exists():
                    print("Pending classification write; stopping until recovery on the next run.", file=sys.stderr)
                    break
            except Exception as error:
                counts["errors"] += 1
                if diagnose:
                    diagnose("intake", "Error", reference, error=error)
                reason = str(error) if isinstance(error, ProcessingError) else (
                    "Provider or Sheets operation failed; item remains eligible for retry."
                )
                print(f"PROCESSING_ERROR | {display_text(email.subject)} | {reason}", file=sys.stderr, flush=True)
                if isinstance(error, SheetsRequestError) and error.status == 429:
                    counts["quota_exhausted"] = 1
                    break
                if store.pending.exists():
                    print("Write outcome is uncertain. Stopping; rerun on this Mac with the recovery journal intact.", file=sys.stderr)
                    break
    except Exception as error:
        counts["errors"] += 1
        if diagnose:
            diagnose("intake", "Error", reason="Sheets recovery failed; preserve recovery state and retry.")
        print("Sheets recovery failed. Preserve config/sheets/state and retry; no new emails were processed.", file=sys.stderr)
    print(f"Newly logged emails: {counts['logged']} | New cases: {counts['cases']} | "
          f"Linked follow-ups: {counts['followups']} | Previously processed: {counts['skipped']} | "
          f"Recovered writes: {counts['recovered']} | Errors: {counts['errors']}", flush=True)
    if handoff is not None:
        print(f"Agent 2 classified: {counts['agent2_classified']} | Unchanged: {counts['agent2_skipped']} | "
              f"Classification errors: {counts['classification_errors']}", flush=True)
    return counts


def sheets_command():
    from complaint_router.gmail_auth import SetupError
    from complaint_router.sheets_auth import connect, spreadsheet_id

    try:
        workbook = spreadsheet_id()
        store = SheetsStore(connect(), workbook)
        with workbook_lock(store.directory):
            store.recover()
            store.init()
        print("Sheets initialized: Email Log and Complaint Summary headers are ready; existing data preserved.")
        return 0
    except (SetupError, ProcessingError) as error:
        print(f"Sheets initialization failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nSheets initialization stopped. Rerun to inspect/finish setup.")
        return 130
    except Exception as error:
        status = getattr(getattr(error, "resp", None), "status", None)
        print(f"Sheets initialization failed ({'HTTP ' + str(status) if status else type(error).__name__}). "
              "Check spreadsheet ID, edit access, API enablement and Sheets authorization; rerun safely.", file=sys.stderr)
        return 1


def save_command(limit=10):
    from complaint_router.gmail_auth import SetupError, connect as gmail_connect
    from complaint_router.intake_gmail import read_newest_emails
    from complaint_router.intake_provider import GroqProvider
    from complaint_router.sheets_auth import connect as sheets_connect, spreadsheet_id

    provider = None
    classifier = None
    def get_classifier():
        nonlocal classifier
        if classifier is None:
            from complaint_router.classify import ClassifyProvider

            classifier = ClassifyProvider()
            print(f"Agent 2 Provider: Groq (LIVE) | Model: {display_text(classifier.model)}", flush=True)
        return classifier
    try:
        workbook = spreadsheet_id()
        service = gmail_connect()
        account = service.users().getProfile(userId="me", fields="emailAddress").execute()["emailAddress"].casefold()
        print(f"Connected Gmail account: {account}", flush=True)
        print("SAVE sends selected email content and stored candidate context to Groq and writes original messages to Sheets.", flush=True)
        store = SheetsStore(sheets_connect(), workbook)
        with workbook_lock(store.directory):
            # Recovery is performed by run_saved before any model calls.
            emails = read_newest_emails(service, limit)
            provider = GroqProvider()
            counts = run_saved(emails, provider, store, account, get_classifier=get_classifier)
        return 1 if counts["errors"] else 0
    except (SetupError, ProcessingError) as error:
        print(f"Save setup failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nSave stopped. Keep the recovery journal and rerun on this Mac.")
        return 130
    except Exception as error:
        status = getattr(getattr(error, "resp", None), "status", None)
        print(f"Save failed ({'HTTP ' + str(status) if status else type(error).__name__}). "
              "Check Gmail/Sheets authorization, workbook edit access, network and Groq setup. "
              "Preserve the recovery journal and retry.", file=sys.stderr)
        return 1
    finally:
        if provider is not None:
            provider.client.close()
        if classifier is not None:
            classifier.client.close()
