"""Subjectless new incidents, true follow-ups, and targeted saved-row recovery."""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
import io
import json
import unittest
from unittest.mock import Mock, patch

from complaint_router.classify import ClassifyProvider
from complaint_router.intake import AGENT_1_SYSTEM_PROMPT, ProcessingError
from complaint_router.intake_provider import GroqProvider
from complaint_router.intake_retry import retry_saved, retry_command
from complaint_router.intake_save import run_saved
from complaint_router.sheets_store import CASES, LOG, workbook_lock
from test_account_lookup import dataset
from test_classify import triage_output
import test_worker as worker_fixtures

DECLINE = "My $62 purchase was declined at Demo Pharmacy on December 7, 2026."
VAGUE = "My card payment still isn’t working"


def decision(kind, matched=None, reason="Specific incident details identify this decision."):
    return json.dumps({"decision": kind, "matched_case_id": matched, "reason": reason})


class DistinctIncidentTests(unittest.TestCase):
    def setUp(self):
        worker_fixtures.WorkerCycleTests.setUp(self)
        patched = patch("complaint_router.assess.load_dataset", return_value=dataset())
        patched.start()
        self.addCleanup(patched.stop)
        self.api.tabs["Team Directory"]["rows"][1][1] = "card-team@example.com"
        self.first = replace(self.complaint, message_id="electronics", sender="card@example.com", subject="Electronics dispute",
                             body="I dispute an unauthorized $180 Demo Electronics charge posted December 6, 2026.")
        self.decline = replace(self.first, message_id="pharmacy", subject="", body=DECLINE, received_ms=self.first.received_ms + 1000)
        self.followup = replace(self.decline, message_id="pharmacy-followup", body="This follows up on the same $62 Demo Pharmacy decline on December 7, 2026. The problem is still unresolved.", received_ms=self.first.received_ms + 2000)
        self.vague = replace(self.decline, message_id="vague", body=VAGUE, received_ms=self.first.received_ms + 3000)
        self.gmail = worker_fixtures.InboxGmail([self.first])
        self.intake = GroqProvider.__new__(GroqProvider)
        self.intake.model = "mock existing Groq model"
        self.intake.client = Mock()
        self.intake.complete = Mock(side_effect=self.intake_response)
        self.classifier = ClassifyProvider.__new__(ClassifyProvider)
        self.classifier.complete = Mock(side_effect=self.classify)
        self.assessor.choose_lookup = Mock(side_effect=lambda source: json.dumps({"record_type": "card_transactions",
            "search": {"amount": "62" if "Pharmacy" in source["Issue Type"] else "180"}}))

    def intake_response(self, prompt, payload):
        self.assertEqual(prompt, AGENT_1_SYSTEM_PROMPT)
        self.assertIn("No matching open case is a reason to create", prompt)
        self.assertIn("A blank subject is fine", prompt)
        self.assertIn("does not need to ask", prompt)
        email, candidates = payload["email"], payload["candidate_cases"]
        if email["message_id"] == "electronics":
            return decision("NEW_COMPLAINT")
        if email["message_id"] == "pharmacy":
            self.assertEqual(email["body"], DECLINE)
            self.assertIn(email["subject"], ("", "(No subject)"))
            self.assertNotIn("open a new case", email["body"].lower())
            self.assertTrue(any("Demo Electronics" in item["issue_description"] for item in candidates))
            return decision("NEW_COMPLAINT", reason="None of the supplied cases match the distinct $62 Pharmacy decline.")
        if email["message_id"] == "pharmacy-followup":
            matches = [item for item in candidates if "Demo Pharmacy" in item["issue_description"]]
            self.assertEqual(len(matches), 1)
            return decision("FOLLOW_UP", matches[0]["case_id"])
        self.assertEqual(email["body"], VAGUE)
        self.assertGreaterEqual(len(candidates), 2)
        return decision("NEEDS_CLARIFICATION", reason="Multiple plausible card incidents; the reported payment problem lacks identifying details.")

    def classify(self, prompt, payload):
        body = next(item for item in payload["excerpts"] if item["source_field"] == "body")
        return json.dumps({"product": "Credit card", "issue_type": "Pharmacy decline" if "Pharmacy" in body["text"] else "Electronics dispute",
            "summary": "The customer reports " + body["text"], "excerpt_id": body["excerpt_id"], **triage_output()})

    def cycle(self):
        return worker_fixtures.WorkerCycleTests.cycle(self)

    def retry(self, factory=None):
        with workbook_lock(self.store.directory), self.store.read_session():
            return retry_saved(self.store, "pharmacy", factory or (lambda: self.intake))

    def seed_old_clarification(self):
        self.cycle()
        old = Mock(name="old_provider")
        old.name, old.model = "MOCK", "old policy"
        old.decide.return_value = decision("NEEDS_CLARIFICATION", reason="None of the supplied open cases match this reported Pharmacy decline.")
        with redirect_stdout(io.StringIO()):
            run_saved([self.decline], old, self.store, worker_fixtures.ACCOUNT)
        self.gmail.emails.append(self.decline)

    def test_subjectless_distinct_incident_new_case_followup_and_ambiguous_report(self):
        self.assertEqual(self.cycle()["sent"], 1)
        first_id = self.store.snapshot()[1][CASES][1][0]
        self.gmail.emails.append(self.decline)
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["sent"], counts["errors"]), (1, 1, 1, 0))
        snapshot = self.store.snapshot()[1]
        log = next(row for row in snapshot[LOG][1:] if row[0] == "pharmacy")
        self.assertEqual(log[6], "NEW_COMPLAINT")
        self.assertNotEqual(log[8], first_id)
        saved = next(dict(zip(snapshot[CASES][0], row)) for row in snapshot[CASES][1:] if row[0] == log[8])
        self.assertEqual(json.loads(saved["Cited Record IDs"]), ["CARD-TXN-107"])
        self.assertEqual(str(self.delivery.sent[-1]["message"]["To"]), "card-team@example.com")
        self.assertIn("CARD-TXN-107", self.delivery.sent[-1]["message"].get_content())
        self.assertNotIn("CARD-TXN-106", self.delivery.sent[-1]["message"].get_content())
        pharmacy_id = log[8]
        self.gmail.emails.append(self.followup)
        self.assertEqual(self.cycle()["sent"], 1)
        self.assertEqual(next(row[8] for row in self.store.snapshot()[1][LOG][1:] if row[0] == "pharmacy-followup"), pharmacy_id)
        self.assertTrue(str(self.delivery.sent[-1]["message"]["Subject"]).startswith("[Update] [" + pharmacy_id + "]"))
        self.gmail.emails.append(self.vague)
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["sent"], counts["errors"]), (1, 0, 0))
        self.assertEqual(next(row[6:9:2] for row in self.store.snapshot()[1][LOG][1:] if row[0] == "vague"), ["NEEDS_CLARIFICATION", ""])
        calls = self.intake.complete.call_count
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.intake.complete.call_count, calls)
        self.assertEqual(self.delivery.attempts, 3)

    def test_explicit_retry_reuses_original_row_preserves_history_and_resumes_once(self):
        self.seed_old_clarification()
        self.assertEqual(self.cycle()["sent"], 0)  # Ordinary dedup still skips it.
        before = deepcopy(self.store.snapshot()[1])
        prior = before[LOG][2]
        result = self.retry()
        self.assertEqual((result["status"], result["decision"]), ("reconsidered", "NEW_COMPLAINT"))
        after = self.store.snapshot()[1]
        self.assertEqual(len(before[LOG]), len(after[LOG]))
        revised = after[LOG][2]
        self.assertEqual(revised[:6], prior[:6])
        self.assertEqual(revised[9], prior[9])
        history = json.loads(revised[after[LOG][0].index("Intake Review History")])
        self.assertEqual(history[0]["previous_decision"], "NEEDS_CLARIFICATION")
        self.assertEqual(history[0]["previous_reason"], prior[7])
        self.assertEqual(history[0]["case_id"], revised[8])
        self.assertEqual(self.delivery.attempts, 1)  # Retry command itself never sends.
        provider = Mock(side_effect=AssertionError("linked message must not call Groq again"))
        self.assertEqual(self.retry(provider)["status"], "skipped")
        provider.assert_not_called()
        self.assertEqual(self.cycle()["sent"], 1)
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 2)

    def test_uncertain_retry_write_recovers_without_another_model_call_or_case(self):
        self.seed_old_clarification()
        rows = self.api.tabs[LOG]["rows"]
        rows[0].append("Intake Review History")
        for row in rows[1:]:
            row.append("")
        self.api.fail = "after"
        with self.assertRaises(TimeoutError):
            self.retry()
        self.assertTrue(self.store.pending.exists())
        calls = self.intake.complete.call_count
        result = self.retry()
        self.assertEqual(result["status"], "skipped")
        self.assertFalse(self.store.pending.exists())
        self.assertEqual(self.intake.complete.call_count, calls)
        self.assertEqual(len(self.store.snapshot()[1][CASES]), 3)
        self.assertEqual(self.delivery.attempts, 1)

    def test_invalid_retry_response_preserves_original_and_remains_eligible(self):
        self.seed_old_clarification()
        before = deepcopy(self.api.tabs)
        self.intake.complete.return_value = None
        self.intake.complete.side_effect = None
        with self.assertRaises(ProcessingError):
            self.retry()
        self.assertEqual(self.api.tabs, before)

    def test_retry_command_has_no_send_or_gmail_dependency(self):
        self.seed_old_clarification()
        with patch("complaint_router.sheets_auth.connect", return_value=self.api), \
             patch("complaint_router.sheets_auth.spreadsheet_id", return_value=self.store.id), \
             patch("complaint_router.intake_retry.SheetsStore", return_value=self.store), \
             patch("complaint_router.intake_provider.GroqProvider", return_value=self.intake), \
             patch("complaint_router.gmail_sender.GmailSender.send", side_effect=AssertionError("no send")) as send, \
             patch("complaint_router.gmail_auth.connect", side_effect=AssertionError("use saved data")), redirect_stdout(io.StringIO()):
            self.assertEqual(retry_command("pharmacy"), 0)
        send.assert_not_called()
        self.assertEqual(self.delivery.attempts, 1)

    def test_still_unclear_retry_is_not_forced_new_and_audits_later_reconsideration(self):
        self.seed_old_clarification()
        self.intake.complete.side_effect = None
        self.intake.complete.return_value = decision("NEEDS_CLARIFICATION", reason="The incident remains unclear; no forced case creation.")
        result = self.retry()
        self.assertEqual((result["decision"], result["case_id"]), ("NEEDS_CLARIFICATION", ""))
        self.assertEqual(len(self.store.snapshot()[1][CASES]), 2)
        self.intake.complete.side_effect = self.intake_response
        self.assertEqual(self.retry()["decision"], "NEW_COMPLAINT")
        snapshot = self.store.snapshot()[1]
        self.assertEqual(len(snapshot[CASES]), 3)
        self.assertEqual(len(snapshot[LOG]), 3)
        history = json.loads(snapshot[LOG][2][snapshot[LOG][0].index("Intake Review History")])
        self.assertEqual([entry["decision"] for entry in history], ["NEEDS_CLARIFICATION", "NEW_COMPLAINT"])
