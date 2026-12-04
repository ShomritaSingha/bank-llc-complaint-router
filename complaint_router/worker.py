"""Polling worker: intake -> Agent 2 graph -> saved Agent 3 draft -> routing."""

from contextlib import redirect_stderr, redirect_stdout
import sys
import time

from complaint_router.classify import classify_cases
from complaint_router.assess import assess_cases, AssessProvider
from complaint_router.inbox import timestamp
from complaint_router.intake import DECISIONS, ProcessingError
from complaint_router.intake_gmail import read_newest_emails
from complaint_router.intake_save import run_saved
from complaint_router.routing import RoutingStore, run_routes
from complaint_router.sheets_store import LOG, SheetsStore, workbook_lock
from complaint_router.worker_diagnostics import CycleCounts, safe_reason


class QuietOutput:
    """Discard stage chatter without buffering subjects, prompts, or bodies."""
    def write(self, value):
        return len(value)

    def flush(self):
        pass


class LazyIntake:
    name = "Groq (LIVE)"
    model = "configured intake model"

    def __init__(self, factory):
        self.factory = factory
        self.provider = None

    def decide(self, email, candidates):
        if self.provider is None:
            self.provider = self.factory()
        return self.provider.decide(email, candidates)

    def close(self):
        if self.provider is not None:
            self.provider.client.close()


def run_cycle(store, gmail, account, intake, get_classifier, sender, *, get_assessor=None):
    assessor = None
    def default_assessor():
        nonlocal assessor
        if assessor is None:
            assessor = AssessProvider()
        return assessor
    with store.read_session():
        try:
            return _run_cycle(store, gmail, account, intake, get_classifier, sender, get_assessor or default_assessor)
        finally:
            if assessor is not None:
                assessor.client.close()


def _run_cycle(store, gmail, account, intake, get_classifier, sender, get_assessor):
    """Caller holds the workbook lock. Retain only sanitized stage diagnostics."""
    counts = CycleCounts()
    sink = QuietOutput()
    with redirect_stdout(sink), redirect_stderr(sink):
        try:
            sender.verify_account()  # Stop before any recovery/intake writes on mismatch.
        except Exception:
            counts["errors"] += 1
            counts.report("routing", "Error", reason="Sender account verification failed; check the authorized Bank LLC account. No work started.")
            return counts
        try:
            store.recover()
            _, data = store.snapshot()
        except Exception as error:
            counts["errors"] += 1
            counts.report("intake", "Error", error=error)
            return counts
        try:
            completed = {row[0] for row in data[LOG][1:] if row[9] == account and row[6] in DECISIONS}
            # No newest-10 cap: old unprocessed inbox messages must not starve.
            emails = read_newest_emails(gmail, limit=None, skip_ids=completed)
            # Defer handoff until all current intake decisions have been saved.
            intake_counts = run_saved(emails, intake, store, account, diagnose=counts.report)
            counts["logged"] = intake_counts["logged"]
            counts["errors"] += intake_counts["errors"]
            if intake_counts["quota_exhausted"]:
                return counts
        except Exception as error:
            counts["errors"] += 1
            counts.report("intake", "Error", error=error)
            # Saved cases can still progress when Gmail's current read fails.
        if store.pending.exists():
            return counts
        failed_cases = set()
        try:
            classification = classify_cases(store, get_classifier, use_handoff=True, failed_cases=failed_cases,
                                             diagnose=counts.report)
            counts["classified"] = classification["classified"]
            counts["errors"] += classification["errors"]
            if classification["quota_exhausted"]:
                return counts
        except Exception as error:
            counts["errors"] += 1
            counts.report("classification", "Error", error=error)
            return counts  # Cannot establish which classifications are current.
        if store.pending.exists():
            return counts  # Recover an uncertain write next cycle, before new work.
        try:
            assessment = assess_cases(store, get_assessor, held_case_ids=failed_cases,
                                      failed_cases=failed_cases, diagnose=counts.report)
            counts["assessed"] = assessment["assessed"]
            counts["errors"] += assessment["errors"]
            if assessment["quota_exhausted"] or store.pending.exists():
                return counts
        except Exception as error:
            counts["errors"] += 1
            counts.report("assessment", "Error", error=error)
            return counts
        try:
            routes = run_routes(RoutingStore(store), dry_run=False, sender=sender, held_case_ids=failed_cases,
                                diagnose=counts.report)
            counts["sent"] = routes["sent"]
            counts["errors"] += routes["errors"]
            counts["review"] = routes["review"]
            counts["awaiting"] = routes["awaiting"]
            counts["awaiting_draft"] = routes["awaiting_draft"]
        except Exception as error:
            counts["errors"] += 1
            counts.report("routing", "Error", error=error)
    return counts


def poll(store, cycle, *, once=False, sleep=time.sleep):
    """One immediate cycle, then a 15-second delay after each completed cycle."""
    try:
        # Same lock as standalone save/classify/route, held until this worker exits.
        with workbook_lock(store.directory):
            while True:
                try:
                    counts = cycle()
                except Exception as error:
                    counts = CycleCounts()
                    counts["errors"] = 1
                    counts.report("worker", "Error", error=error)
                for stage, status, case, reason in getattr(counts, "diagnostics", ()):
                    print(f"[{stage}] {status} | case: {case} | {reason}", flush=True)
                print(f"[{timestamp()}] emails logged: {counts['logged']} | cases classified: {counts['classified']} | "
                      f"assignments sent: {counts['sent']} | drafts saved: {counts['assessed']} | "
                      f"awaiting draft: {counts['awaiting_draft']} | needs review: {counts['review']} | "
                      f"awaiting classification: {counts['awaiting']} | errors: {counts['errors']}", flush=True)
                if once:
                    return int(counts["errors"] > 0)
                sleep(15)
    except KeyboardInterrupt:
        print("\nWorker stopped. Recovery state preserved.", flush=True)
        return 0


def worker_command(*, once=False):
    from complaint_router.classify import ClassifyProvider
    from complaint_router.gmail_auth import SetupError, connect as gmail_connect
    from complaint_router.gmail_sender import GmailSender, connect as sender_connect
    from complaint_router.intake_provider import GroqProvider
    from complaint_router.sheets_auth import connect as sheets_connect, spreadsheet_id

    intake = LazyIntake(GroqProvider)
    classifier = None

    def get_classifier():
        nonlocal classifier
        if classifier is None:
            classifier = ClassifyProvider()
        return classifier

    try:
        workbook = spreadsheet_id()
        store = SheetsStore(sheets_connect(), workbook)
        gmail = gmail_connect()
        account = gmail.users().getProfile(userId="me", fields="emailAddress").execute()["emailAddress"].casefold()
        sender = GmailSender(sender_connect())
        return poll(store, lambda: run_cycle(store, gmail, account, intake, get_classifier, sender), once=once)
    except (ProcessingError, SetupError) as error:
        print(f"Worker setup failed: {safe_reason(error)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nWorker stopped. Recovery state preserved.")
        return 0
    except Exception:
        print("Worker failed. Check existing Gmail, Sheets and sending authorizations; preserve recovery state.", file=sys.stderr)
        return 1
    finally:
        intake.close()
        if classifier is not None:
            classifier.client.close()
