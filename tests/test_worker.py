"""End-to-end worker cycles with fictional Gmail, Sheets and Groq responses."""

import base64
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router.gmail_sender import GmailSender
from complaint_router.classify_graph import build_handoff
from complaint_router.intake_demo import demo_emails
from complaint_router.sheets_store import CASES, LOG, SheetsStore, workbook_lock
from complaint_router.worker import LazyIntake, poll, run_cycle, worker_command
from test_routing import DeliveryGmail, DIRECTORY
from test_sheets import ACCOUNT, FakeSheets


class InboxGmail:
    def __init__(self, emails):
        self.emails = emails
        self.full_fetches = 0
        self.fail = False

    def users(self):
        return self

    def messages(self):
        return self

    def labels(self):
        return self

    def getProfile(self, **kwargs):
        return Mock(execute=Mock(return_value={"emailAddress": ACCOUNT}))

    def list(self, **kwargs):
        assert kwargs["labelIds"] == ["INBOX"] and "q" not in kwargs
        return Mock(execute=Mock(return_value={"messages": [{"id": email.message_id} for email in self.emails]}))

    def get(self, **kwargs):
        if self.fail:
            raise OSError("fictional Gmail read failure")
        if kwargs["id"] == "INBOX":
            return Mock(execute=Mock(return_value={"messagesTotal": len(self.emails)}))
        email = next(email for email in self.emails if email.message_id == kwargs["id"])
        if kwargs["format"] == "full":
            self.full_fetches += 1
        value = {"id": email.message_id, "threadId": email.thread_id, "internalDate": str(email.received_ms),
                 "payload": {"mimeType": "text/plain", "headers": [
                     {"name": "From", "value": email.sender}, {"name": "Subject", "value": email.subject}],
                     "body": {"data": base64.urlsafe_b64encode(email.body.encode()).decode()}}}
        return Mock(execute=Mock(return_value=value))


class Intake:
    name, model = "MOCK", "fictional intake"

    def __init__(self):
        self.calls = []

    def decide(self, email, candidates):
        self.calls.append(email.message_id)
        followup = email.message_id.startswith("followup")
        return json.dumps({"decision": "FOLLOW_UP" if followup else "NEW_COMPLAINT",
                           "matched_case_id": candidates[0]["case_id"] if followup else None,
                           "reason": "Fictional customer incident."})


class Classifier:
    def __init__(self):
        self.calls = []
        self.fail_for = set()

    def classify(self, case_id, emails):
        self.calls.append(case_id)
        if case_id in self.fail_for:
            raise RuntimeError("fictional provider failure")
        return json.dumps({"product": "Credit card", "issue_type": "Payment problem",
                           "summary": "The customer reports an unposted payment and supplies linked evidence.",
                           "evidence": emails[-1]["body"], "evidence_message_id": emails[-1]["message_id"]})


class WorkerCycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = FakeSheets()
        self.store = SheetsStore(self.api, "fictional-worker-workbook", Path(self.temp.name))
        self.store.init()
        self.api.tabs["Team Directory"] = {"properties": {"title": "Team Directory", "sheetId": 20,
            "gridProperties": {"rowCount": 1000, "columnCount": 10}},
            "rows": [["Team", "Email"], *[list(row.values()) for row in DIRECTORY]]}
        self.complaint = demo_emails()[0]
        self.gmail = InboxGmail([self.complaint])
        self.delivery = DeliveryGmail()
        self.sender = GmailSender(self.delivery)
        self.intake = Intake()
        self.classifier = Classifier()

    def cycle(self):
        return run_cycle(self.store, self.gmail, ACCOUNT, self.intake, lambda: self.classifier, self.sender)

    def case_id(self):
        return self.store.snapshot()[1][CASES][1][0]

    def followup(self):
        return replace(self.complaint, message_id="followup-receipt", received_ms=self.complaint.received_ms + 10000,
                       subject="Fictional receipt", body="Receipt for Monday's card payment.")

    def test_complaint_idle_poll_followup_one_case_and_one_update(self):
        with patch("complaint_router.classify_graph.build_handoff", wraps=build_handoff) as graph:
            first = self.cycle()
        self.assertEqual((first["logged"], first["classified"], first["sent"], first["errors"]), (1, 1, 1, 0))
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 2)
        permanent = self.case_id()
        graph.assert_called_once()
        self.intake.calls.clear()
        self.classifier.calls.clear()
        full_fetches = self.gmail.full_fetches
        second = self.cycle()
        self.assertEqual((second["logged"], second["classified"], second["sent"], second["errors"]), (0, 0, 0, 0))
        self.assertEqual((self.intake.calls, self.classifier.calls), ([], []))
        self.assertEqual(self.gmail.full_fetches, full_fetches)
        self.gmail.emails.append(self.followup())
        third = self.cycle()
        self.assertEqual((third["logged"], third["classified"], third["sent"], third["errors"]), (1, 1, 1, 0))
        self.assertEqual(self.case_id(), permanent)
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 2)
        self.assertEqual(len(self.delivery.sent), 2)
        self.assertTrue(str(self.delivery.sent[-1]["message"]["Subject"]).startswith("[Update] [" + permanent + "]"))

    def test_failed_followup_classification_holds_old_result_until_next_cycle(self):
        self.cycle()
        permanent = self.case_id()
        before = list(self.api.tabs[CASES]["rows"][1])
        self.gmail.emails.append(self.followup())
        self.classifier.fail_for.add(permanent)
        failed = self.cycle()
        self.assertEqual((failed["logged"], failed["classified"], failed["sent"], failed["errors"]), (1, 0, 0, 1))
        self.assertEqual(len(self.delivery.sent), 1)
        headers = self.store.snapshot()[1][CASES][0]
        self.assertEqual(self.api.tabs[CASES]["rows"][1][headers.index("Classified Message IDs")], before[headers.index("Classified Message IDs")])
        self.classifier.fail_for.clear()
        # Restart: original complaint and follow-up are no longer in the inbox.
        self.gmail = InboxGmail([])
        self.intake.calls.clear()
        recovered = self.cycle()
        self.assertEqual((recovered["logged"], recovered["classified"], recovered["sent"], recovered["errors"]), (0, 1, 1, 0))
        self.assertEqual(self.intake.calls, [])

    def test_hold_one_case_without_blocking_other_cases(self):
        self.cycle()
        self.classifier.fail_for.add(self.case_id())
        other = replace(self.complaint, message_id="other-complaint", received_ms=self.complaint.received_ms + 1000)
        self.gmail.emails.extend([other, self.followup()])
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["sent"], counts["errors"]), (2, 1, 1, 1))
        self.assertEqual(len(self.delivery.sent), 2)

    def test_failed_classification_cannot_send_an_old_unassigned_summary(self):
        self.cycle()
        del self.api.tabs["Assignments"]
        self.delivery = DeliveryGmail()
        self.sender = GmailSender(self.delivery)
        self.classifier.fail_for.add(self.case_id())
        self.gmail.emails.append(self.followup())
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["sent"], counts["errors"]), (1, 0, 0, 1))
        self.assertEqual(self.delivery.attempts, 0)

    def test_resume_ready_assignment_without_any_inbox_messages(self):
        self.cycle()
        # First cycle delivered only through a mock; remove the mock tracking
        # to simulate a persisted classified case that has never been routed.
        del self.api.tabs["Assignments"]
        self.delivery = DeliveryGmail()
        self.sender = GmailSender(self.delivery)
        self.gmail = InboxGmail([])
        self.intake.calls.clear()
        self.classifier.calls.clear()
        counts = self.cycle()
        self.assertEqual((counts["classified"], counts["sent"], counts["errors"]), (0, 1, 0))
        self.assertEqual((self.intake.calls, self.classifier.calls), ([], []))

    def test_uncertain_send_still_reconciles_without_second_email(self):
        self.delivery.fail = "after"
        counts = self.cycle()
        self.assertEqual((counts["sent"], counts["errors"]), (0, 1))
        self.assertEqual(self.delivery.attempts, 1)
        counts = self.cycle()
        self.assertEqual((counts["sent"], counts["errors"]), (0, 0))
        self.assertEqual(self.delivery.attempts, 1)

    def test_wrong_sender_no_intake_or_writes(self):
        self.delivery.account = "wrong@example.invalid"
        before = json.dumps(self.api.tabs)
        counts = self.cycle()
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(self.intake.calls, [])
        self.assertEqual(json.dumps(self.api.tabs), before)

    def test_all_unprocessed_messages_including_older_than_ten_are_read(self):
        self.gmail.emails = [replace(self.complaint, message_id=f"new-{number}",
                                    received_ms=self.complaint.received_ms + number) for number in range(12)]
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["sent"], counts["errors"]), (12, 12, 12, 0))

    def test_gmail_read_failure_can_still_resume_saved_work(self):
        self.cycle()
        del self.api.tabs["Assignments"]
        self.gmail.fail = True
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["sent"], counts["errors"]), (0, 1, 1))

    def test_worker_once_cli_then_idle_cli_constructs_no_model_clients(self):
        self.intake.client = Mock()
        self.classifier.client = Mock()
        for idle in (False, True):
            with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="fictional-worker-workbook"), \
                 patch("complaint_router.sheets_auth.connect", return_value=self.api), \
                 patch("complaint_router.gmail_auth.connect", return_value=self.gmail), \
                 patch("complaint_router.gmail_sender.connect", return_value=self.delivery), \
                 patch("complaint_router.worker.SheetsStore", return_value=self.store), \
                 patch("complaint_router.intake_provider.GroqProvider", return_value=self.intake) as intake_factory, \
                 patch("complaint_router.classify.ClassifyProvider", return_value=self.classifier) as classify_factory, \
                 redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(worker_command(once=True), 0)
            self.assertEqual(len(out.getvalue().splitlines()), 1)
            self.assertEqual(err.getvalue(), "")
            if idle:
                intake_factory.assert_not_called()
                classify_factory.assert_not_called()
                self.assertIn("assignments sent: 0", out.getvalue())
        self.assertEqual(self.delivery.attempts, 1)


class PollTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Mock(directory=Path(self.temp.name) / "worker")

    def test_immediate_cycle_then_fifteen_seconds_and_ctrl_c(self):
        calls = []
        def cycle():
            calls.append("cycle")
            return Counter(logged=1, classified=1, sent=1)
        def sleep(seconds):
            self.assertEqual(seconds, 15)
            self.assertEqual(calls, ["cycle"])
            raise KeyboardInterrupt
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(poll(self.store, cycle, sleep=sleep), 0)
        self.assertEqual(out.getvalue().count("emails logged:"), 1)
        self.assertIn("Worker stopped", out.getvalue())
        with workbook_lock(self.store.directory):
            pass  # Ctrl+C released the same writer lock.

    def test_once_one_status_line_no_sleep_and_error_exit(self):
        sleep = Mock()
        with redirect_stdout(io.StringIO()) as out:
            result = poll(self.store, lambda: Counter(errors=1), once=True, sleep=sleep)
        self.assertEqual(result, 1)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        sleep.assert_not_called()

    def test_existing_writer_prevents_a_worker_cycle(self):
        cycle = Mock()
        with workbook_lock(self.store.directory):
            with self.assertRaises(Exception):
                poll(self.store, cycle, once=True)
        cycle.assert_not_called()

    def test_idle_does_not_construct_intake_provider(self):
        factory = Mock()
        intake = LazyIntake(factory)
        intake.close()
        factory.assert_not_called()
