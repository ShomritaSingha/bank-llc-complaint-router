"""Polling worker: saved intake -> existing Agent 2 graph -> guarded routing."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import sys
import time

from complaint_router.classify import classify_cases
from complaint_router.inbox import timestamp
from complaint_router.intake import DECISIONS, ProcessingError
from complaint_router.intake_gmail import read_newest_emails
from complaint_router.intake_save import run_saved
from complaint_router.routing import RoutingStore, run_routes
from complaint_router.sheets_store import LOG, SheetsStore, workbook_lock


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


def run_cycle(store, gmail, account, intake, get_classifier, sender):
    """Caller holds the workbook lock. Return confirmed counts, not stage logs."""
    counts = Counter(logged=0, classified=0, sent=0, errors=0)
    sink = QuietOutput()
    with redirect_stdout(sink), redirect_stderr(sink):
        try:
            sender.verify_account()  # Stop before any recovery/intake writes on mismatch.
            store.recover()
            _, data = store.snapshot()
        except Exception:
            counts["errors"] += 1
            return counts
        try:
            completed = {row[0] for row in data[LOG][1:] if row[9] == account and row[6] in DECISIONS}
            # No newest-10 cap: old unprocessed inbox messages must not starve.
            emails = read_newest_emails(gmail, limit=None, skip_ids=completed)
            # Defer handoff until all current intake decisions have been saved.
            intake_counts = run_saved(emails, intake, store, account)
            counts["logged"] = intake_counts["logged"]
            counts["errors"] += intake_counts["errors"]
        except Exception:
            counts["errors"] += 1
            # Saved cases can still progress when Gmail's current read fails.
        if store.pending.exists():
            return counts
        failed_cases = set()
        try:
            classification = classify_cases(store, get_classifier, use_handoff=True, failed_cases=failed_cases)
            counts["classified"] = classification["classified"]
            counts["errors"] += classification["errors"]
        except Exception:
            counts["errors"] += 1
            return counts  # Cannot establish which classifications are current.
        if store.pending.exists():
            return counts  # Recover an uncertain write next cycle, before new work.
        try:
            routes = run_routes(RoutingStore(store), dry_run=False, sender=sender, held_case_ids=failed_cases)
            counts["sent"] = routes["sent"]
            counts["errors"] += routes["errors"] + routes["review"] + routes["awaiting"]
        except Exception:
            counts["errors"] += 1
    return counts


def poll(store, cycle, *, once=False, sleep=time.sleep):
    """One immediate cycle, then a 15-second delay after each completed cycle."""
    try:
        # Same lock as standalone save/classify/route, held until this worker exits.
        with workbook_lock(store.directory):
            while True:
                try:
                    counts = cycle()
                except Exception:
                    counts = Counter(errors=1)
                print(f"[{timestamp()}] emails logged: {counts['logged']} | cases classified: {counts['classified']} | "
                      f"assignments sent: {counts['sent']} | errors: {counts['errors']}", flush=True)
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
        sender.verify_account()
        return poll(store, lambda: run_cycle(store, gmail, account, intake, get_classifier, sender), once=once)
    except (ProcessingError, SetupError) as error:
        print(f"Worker setup failed: {error}", file=sys.stderr)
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
