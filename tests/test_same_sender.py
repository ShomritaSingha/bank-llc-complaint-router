"""Same-sender incidents: isolated Sheets and mocked intake, Groq and Gmail."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router.account_lookup import FIXTURE, ReadOnlyLookup, validate_dataset
from complaint_router.classify import ClassifyProvider
from complaint_router.assess import validate_plan
from complaint_router.expand_demo import expand_dataset, expand_local, NEW_RECORD_IDS
from complaint_router.intake import AGENT_1_SYSTEM_PROMPT, ProcessingError
from complaint_router.sheets_store import CASES, LOG
from test_classify import triage_output
from test_assess import Assessor
import test_worker as worker_fixtures


SCENARIOS = json.loads(FIXTURE.with_name("same_sender_demo_emails.json").read_text())


def data():
    return validate_dataset(json.loads(FIXTURE.read_text()))


class ExpansionLookupTests(unittest.TestCase):
    def test_expansion_preserves_old_ids_and_is_idempotent(self):
        legacy = data()
        legacy["records"] = [row for row in legacy["records"] if row["record_id"] not in NEW_RECORD_IDS]
        legacy["accounts"] = [row for row in legacy["accounts"] if row["account_ref"] not in ("DEMO-ACCT-1003", "DEMO-LOAN-1004")]
        before = deepcopy(legacy)
        expanded, ids = expand_dataset(legacy)
        self.assertEqual(legacy, before)
        self.assertEqual(expanded["customers"], before["customers"])
        self.assertTrue(all(row in expanded["records"] for row in before["records"]))
        self.assertEqual(len(expanded["records"]), len(before["records"]) + 9)
        self.assertEqual(expand_dataset(expanded)[0], expanded)
        for identifier, merchant in (("CARD-TXN-104", "Demo Cafe"), ("CARD-TXN-105", "Demo Transit")):
            self.assertEqual(next(row for row in expanded["records"] if row["record_id"] == identifier)["merchant"], merchant)
        self.assertEqual(ids["CARD-TXN-106"], "CARD-TXN-106")

    def test_equivalent_records_reused_and_id_conflicts_fail_without_edit(self):
        existing = data()
        next(row for row in existing["records"] if row["record_id"] == "CARD-TXN-106")["record_id"] = "CARD-TXN-900"
        expanded, ids = expand_dataset(existing)
        self.assertEqual(expanded, existing)
        self.assertEqual(ids["CARD-TXN-106"], "CARD-TXN-900")
        conflict = data()
        next(row for row in conflict["records"] if row["record_id"] == "CARD-TXN-106")["merchant"] = "Another Shop"
        before = deepcopy(conflict)
        with self.assertRaises(ProcessingError):
            expand_dataset(conflict)
        self.assertEqual(conflict, before)

    def test_local_expansion_requires_ignore_and_preserves_bytes_on_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accounts.json"
            path.write_text(json.dumps(data()))
            before = path.read_bytes()
            with self.assertRaises(ProcessingError):
                expand_local(path)
            self.assertEqual(path.read_bytes(), before)
            with patch("complaint_router.expand_demo.verify_ignored"):
                self.assertEqual(expand_local(path)[0], 0)

    def test_all_four_same_customer_queries_are_exact_and_optional_nulls_are_valid(self):
        for scenario in SCENARIOS[:4]:
            with self.subTest(scenario=scenario["key"]):
                tool = ReadOnlyLookup(data(), "card@example.com", scenario["body"], scenario["product"])
                result = tool.lookup(scenario["record_type"], scenario["search"])
                self.assertEqual(result["lookup_status"], "Matched")
                self.assertEqual(result["customer_id"], "DEMO-CUST-001")
                self.assertEqual({r["record_id"] for r in result["records"]}, set(scenario["expected_record_ids"]))

    def test_missing_optional_filters_amount_only_and_ambiguous_incidents(self):
        tool = ReadOnlyLookup(data(), "card@example.com", "", "Credit card")
        for amount, identifier in ((180, "CARD-TXN-106"), ("62", "CARD-TXN-107")):
            result = tool.lookup("card_transactions", {"amount": amount, "merchant": None, "start_date": " ", "end_date": None})
            self.assertEqual([r["record_id"] for r in result["records"]], [identifier])
        duplicate = tool.lookup("card_transactions", {"amount": "75"})
        self.assertEqual({r["record_id"] for r in duplicate["records"]}, {"CARD-TXN-101", "CARD-TXN-102"})
        ambiguous = tool.lookup("card_transactions", {"account_ref": "DEMO-CARD-1001"})
        self.assertEqual((ambiguous["lookup_status"], ambiguous["records"]), ("Ambiguous incident", []))
        self.assertEqual(tool.lookup("card_transactions", {"amount": "999"})["lookup_status"], "No match")
        modified = data()
        modified["records"].append({**next(r for r in modified["records"] if r["record_id"] == "CARD-TXN-106"),
                                    "record_id": "CARD-TXN-999", "merchant": "Another Merchant"})
        result = ReadOnlyLookup(modified, "card@example.com", "", "Credit card").lookup("card_transactions", {"amount": "180"})
        self.assertEqual((result["lookup_status"], result["records"]), ("Ambiguous incident", []))

    def test_loan_cycles_stay_separate_and_amount_anchor_expands_one_cycle(self):
        tool = ReadOnlyLookup(data(), "card@example.com", "", "Personal loan")
        self.assertEqual(tool.lookup("loan_payments_and_fees", {"amount": "25"})["lookup_status"], "Ambiguous incident")
        for start, end, expected in (("2026-11-06", "2026-11-06", {"LOAN-DUE-107", "LOAN-PMT-108", "LOAN-FEE-109"}),
                                     ("2027-01-06", "2027-01-06", {"LOAN-DUE-104", "LOAN-PMT-105", "LOAN-FEE-106"})):
            result = tool.lookup("loan_payments_and_fees", {"amount": "25", "start_date": start, "end_date": end})
            self.assertEqual({r["record_id"] for r in result["records"]}, expected)

    def test_draft_cannot_invent_completed_actions(self):
        result = ReadOnlyLookup(data(), "card@example.com", "", "Credit card").lookup("card_transactions", {"amount": "180"})
        content = json.loads(Assessor().assess({"Case ID": "CASE-fictional", "Lookup Result": result}))
        validate_plan(json.dumps(content), result)
        for statement in ("We have issued a refund.", "A hold was placed.", "We opened your dispute."):
            with self.subTest(statement=statement), self.assertRaises(ProcessingError):
                validate_plan(json.dumps({**content, "actions_now": [statement]}), result)


class SameSenderWorkerTests(unittest.TestCase):
    def setUp(self):
        worker_fixtures.WorkerCycleTests.setUp(self)
        patcher = patch("complaint_router.assess.load_dataset", return_value=data())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api.tabs["Team Directory"]["rows"] = [["Team", "Email"], ["Card Services", "card-team@example.com"],
            ["Banking Services", "banking-team@example.com"], ["Loan Servicing", "loan-team@example.com"]]
        self.intake = Mock(name="mock_intake")
        self.intake.name, self.intake.model = "MOCK", "same-sender test"
        self.intake.decide.side_effect = self.decide
        self.classifier = ClassifyProvider.__new__(ClassifyProvider)
        self.classifier.complete = Mock(side_effect=self.classify)
        self.assessor.choose_lookup = Mock(side_effect=self.choose_lookup)
        self.gmail = worker_fixtures.InboxGmail([])

    def decide(self, email, candidates):
        if email.message_id == "followup-decline":
            matched = next(case["case_id"] for case in candidates if "Demo Pharmacy" in case["issue_description"])
            decision = "FOLLOW_UP"
        else:
            matched, decision = None, "NEW_COMPLAINT"
        return json.dumps({"decision": decision, "matched_case_id": matched,
                           "reason": "Match the specific reported incident; a different earlier case is contextual only."})

    def classify(self, prompt, payload):
        original_subject = next(item["text"] for item in payload["excerpts"] if item["source_field"] == "subject")
        scenario = next(s for s in SCENARIOS[:4] if s["subject"] == original_subject)
        return json.dumps({"product": scenario["product"], "issue_type": scenario["issue_type"],
            "summary": "The customer reports: " + scenario["body"],
            "excerpt_id": next(item["excerpt_id"] for item in payload["excerpts"] if item["source_field"] == "body"),
            **triage_output(scenario["severity"], scenario["risk"])})

    def choose_lookup(self, source):
        scenario = next(s for s in SCENARIOS[:4] if s["issue_type"] == source["Issue Type"])
        return json.dumps({"record_type": scenario["record_type"], "search": scenario["search"]})

    def cycle(self):
        return worker_fixtures.WorkerCycleTests.cycle(self)

    def review_scenario(self, body, search, status):
        original = replace(self.complaint, sender="card@example.com", subject="Fictional card review", body=body)
        self.gmail.emails = [original]
        self.classifier.complete = Mock(side_effect=lambda prompt, payload: json.dumps({
            "product": "Credit card", "issue_type": "Reported card concern", "summary": body,
            "excerpt_id": next(item["excerpt_id"] for item in payload["excerpts"] if item["source_field"] == "body"),
            **triage_output("Unknown", "Unknown")}))
        self.assessor.choose_lookup = Mock(return_value=json.dumps({"record_type": "card_transactions", "search": search}))
        result = self.cycle()
        self.assertEqual((result["sent"], result["errors"]), (1, 0))
        rows = self.store.snapshot()[1][CASES]
        saved = dict(zip(rows[0], rows[1]))
        self.assertEqual(saved["Lookup Status"], status)
        self.assertEqual(json.loads(saved["Cited Record IDs"]), [])
        self.assertEqual(saved["Review Required"], "Yes")
        sent = self.delivery.sent[0]["message"]
        self.assertEqual(str(sent["To"]), "card-team@example.com")
        self.assertIn("Lookup: " + status, sent.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 1)

    def test_ambiguous_incidents_route_for_review_without_records(self):
        self.review_scenario("Something is wrong with transactions on card DEMO-CARD-1001, but I cannot identify the purchase.",
                             {"account_ref": "DEMO-CARD-1001"}, "Ambiguous incident")

    def test_no_match_routes_for_review_without_records(self):
        self.review_scenario("Please investigate a $999 purchase; I do not know the date or merchant.", {"amount": "999"}, "No match")

    def test_four_distinct_cases_same_sender_and_thread_then_one_decline_followup(self):
        permanent = {}
        for number, scenario in enumerate(SCENARIOS[:4]):
            body = scenario["body"]
            if scenario["key"] == "decline":
                body += "\nFor context only, the DIFFERENT Electronics incident is " + permanent["unauthorized"] + "."
            message = replace(self.complaint, message_id=scenario["key"], sender="card@example.com", subject=scenario["subject"],
                              body=body, received_ms=self.complaint.received_ms + number * 1000)
            self.gmail.emails.append(message)
            counts = self.cycle()
            self.assertEqual((counts["logged"], counts["classified"], counts["assessed"], counts["sent"], counts["errors"]), (1, 1, 1, 1, 0))
            snapshot = self.store.snapshot()[1]
            log = next(row for row in snapshot[LOG][1:] if row[0] == scenario["key"])
            permanent[scenario["key"]] = log[8]
            saved = next(dict(zip(snapshot[CASES][0], row)) for row in snapshot[CASES][1:] if row[0] == log[8])
            self.assertEqual(set(json.loads(saved["Cited Record IDs"])), set(scenario["expected_record_ids"]))
            self.assertEqual(saved["Lookup Customer ID"], "DEMO-CUST-001")
            self.assertEqual([row[0] for row in snapshot[LOG][1:] if row[8] == log[8]], [scenario["key"]])
            sent = self.delivery.sent[-1]["message"]
            self.assertIn(scenario["team"], str(sent["Subject"]))
            self.assertEqual(str(sent["To"]), {"Card Services": "card-team@example.com", "Banking Services": "banking-team@example.com", "Loan Servicing": "loan-team@example.com"}[scenario["team"]])
            other_ids = {record_id for other in SCENARIOS[:4] if other is not scenario for record_id in other["expected_record_ids"]}
            self.assertTrue(all(identifier not in sent.get_content() for identifier in other_ids))
            for claim in ("A refund was issued", "A hold was placed", "A dispute was opened"):
                self.assertNotIn(claim, sent.get_content())
            if scenario["key"] == "unauthorized":
                self.assertIn("does not establish cardholder authorization", sent.get_content())
            if scenario["key"] == "decline":
                self.assertIn("does not establish the decline reason", sent.get_content())
                self.assertIn(permanent["unauthorized"], log[5])
            if scenario["key"] == "maintenance":
                self.assertIn("does not establish waiver eligibility", sent.get_content())
        self.assertEqual(len(set(permanent.values())), 4)
        self.assertNotIn("Related Case ID", self.store.snapshot()[1][CASES][0])
        self.assertIn("DIFFERENT earlier case", AGENT_1_SYSTEM_PROMPT)
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.classifier.complete.call_count, 4)
        self.assertEqual(self.assessor.choose_lookup.call_count, 4)
        follow = SCENARIOS[4]
        body = follow["body"].replace("CASE_ID_FOR_DECLINE", permanent["decline"]) + "\nDifferent Electronics case (context only): " + permanent["unauthorized"]
        self.gmail.emails.append(replace(self.complaint, message_id="followup-decline", sender="card@example.com", body=body,
            subject=follow["subject"].replace("CASE_ID_FOR_DECLINE", permanent["decline"]), received_ms=self.complaint.received_ms + 10000))
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["assessed"], counts["sent"], counts["errors"]), (1, 1, 1, 1, 0))
        snapshot = self.store.snapshot()[1]
        self.assertEqual(len(snapshot[CASES]), 5)
        self.assertEqual(next(log[8] for log in snapshot[LOG][1:] if log[0] == "followup-decline"), permanent["decline"])
        latest = self.delivery.sent[-1]["message"]
        self.assertTrue(str(latest["Subject"]).startswith("[Update] [" + permanent["decline"] + "]"))
        self.assertIn("CARD-TXN-107", latest.get_content())
        self.assertNotIn("CARD-TXN-106", latest.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 5)
        self.assertEqual(self.assessor.choose_lookup.call_count, 5)
