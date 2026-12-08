"""Agent 3 uses fictional classifications; no live provider or Google calls."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import unittest
from unittest.mock import Mock, patch

from complaint_router.assess import (assess_cases, assess_command, PLAN, PLAN_IDS, FINGERPRINT,
                                    validate_plan, current_draft)
from complaint_router.intake import ProcessingError
from complaint_router.sheets_store import CASES
import test_classify as classification_fixtures
from test_classify import Classifier


class Assessor:
    def __init__(self):
        self.calls = []
        self.fail_for = set()
        self.client = Mock()

    def choose_lookup(self, case):
        kind = {"Credit card": "card_transactions", "Personal loan": "loan_payments_and_fees", "Deposit account": "deposit_fees"}.get(case["Product"], "card_transactions")
        return json.dumps({"record_type": kind, "search": {}})

    def assess(self, case):
        self.calls.append(deepcopy(case))
        if case["Case ID"] in self.fail_for:
            raise RuntimeError("fictional private provider response")
        result = {"actions_now": ["Review the linked complaint and preserve relevant records."],
            "verification_steps": ["Check payment and account records against the reported issue."],
            "if_confirmed_actions": ["If confirmed, evaluate a correction under the applicable policy."],
            "draft_customer_reply": "Thank you for reporting this. The team can review the records; any correction would depend on verification."}
        if "Lookup Result" in case:
            result.update(evidence_supports=["Only the returned synthetic records are available for review."],
                          remaining_unverified=["Identity, account details, applicable policy and any remedy require team verification."],
                          preventive_recommendation="Review notification and exception monitoring settings.",
                          cited_record_ids=[row["record_id"] for row in case["Lookup Result"]["records"]])
            if case["Lookup Result"].get("record_type") == "card_shipments":
                result.update(actions_now=["Preserve shipment and dispatch records."],
                              verification_steps=["Check carrier tracking and verified delivery or loss records."],
                              if_confirmed_actions=["If loss is confirmed, review replacement options under the applicable policy."],
                              preventive_recommendation="Review dispatch and delivery notification settings.",
                              draft_customer_reply="The team can review shipment tracking; delivery remains unverified.")
        return json.dumps(result)


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        classification_fixtures.ClassificationTests.setUp(self)
        self.dataset_patch = patch("complaint_router.assess.load_dataset", return_value=None)
        self.dataset_patch.start()
        self.addCleanup(self.dataset_patch.stop)
        with redirect_stdout(io.StringIO()):
            classification_fixtures.ClassificationTests.run_classify(self, Classifier())
        self.assessor = Assessor()

    def assess(self, **kwargs):
        return assess_cases(self.store, lambda: self.assessor, **kwargs)

    def test_save_single_case_and_skip_without_provider(self):
        counts = self.assess(case_id=self.ids[0])
        self.assertEqual(counts["assessed"], 1)
        rows = self.store.snapshot()[1][CASES]
        case = dict(zip(rows[0], rows[1]))
        self.assertTrue(current_draft(case))
        self.assertEqual(json.loads(case[PLAN_IDS]), [self.a.message_id, self.receipt.message_id])
        self.assertIn("human review", case[PLAN])
        self.assertEqual(set(self.assessor.calls[0]), {"Case ID", "Product", "Issue Type", "Agent 2 Summary", "Evidence", "Evidence Message ID", "Classified Message IDs", "Lookup Result"})
        factory = Mock(side_effect=AssertionError("unchanged must not construct provider"))
        counts = assess_cases(self.store, factory, case_id=self.ids[0])
        self.assertEqual(counts["skipped"], 1)
        factory.assert_not_called()

    def test_changed_summary_same_ids_requires_fresh_draft(self):
        self.assess(case_id=self.ids[0])
        rows = self.api.tabs[CASES]["rows"]
        rows[1][rows[0].index("Agent 2 Summary")] += " The customer supplies further details."
        self.assertEqual(self.assess(case_id=self.ids[0])["assessed"], 1)
        self.assertEqual(len(self.assessor.calls), 2)

    def test_failed_draft_preserves_previous_and_other_case_proceeds(self):
        self.assess(case_id=self.ids[0])
        rows = self.api.tabs[CASES]["rows"]
        old = rows[1][rows[0].index(PLAN)]
        rows[1][rows[0].index("Agent 2 Summary")] += " New reported detail."
        self.assessor.fail_for.add(self.ids[0])
        failed = set()
        counts = self.assess(failed_cases=failed, diagnose=Mock())
        self.assertEqual((counts["assessed"], counts["errors"]), (1, 1))
        self.assertEqual(failed, {self.ids[0]})
        saved = self.store.snapshot()[1][CASES]
        self.assertEqual(saved[1][saved[0].index(PLAN)], old)
        self.assessor.fail_for.clear()
        self.assertEqual(self.assess(case_id=self.ids[0])["assessed"], 1)

    def test_schema_rejects_malformed_empty_and_duplicate_keys(self):
        for value in (None, "{}", '{"actions_now": [], "actions_now": []}', '[]'):
            with self.assertRaises(ProcessingError):
                validate_plan(value)

    def test_external_edit_during_model_call_is_not_overwritten(self):
        original = self.assessor.assess
        def edited(case):
            result = original(case)
            self.api.tabs[CASES]["rows"][1][2] = "Changed externally"
            return result
        self.assessor.assess = edited
        self.assertEqual(self.assess(case_id=self.ids[0], diagnose=Mock())["errors"], 1)
        rows = self.store.snapshot()[1][CASES]
        self.assertEqual(rows[1][rows[0].index(PLAN)], "")

    def test_standalone_command_uses_lock_and_sends_no_email(self):
        with patch("complaint_router.sheets_auth.connect", return_value=self.api), \
             patch("complaint_router.sheets_auth.spreadsheet_id", return_value=self.store.id), \
             patch("complaint_router.assess.SheetsStore", return_value=self.store), \
             patch("complaint_router.assess.AssessProvider", return_value=self.assessor), \
             patch("complaint_router.gmail_sender.GmailSender.send", side_effect=AssertionError("no sends")) as send, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(assess_command(self.ids[0]), 0)
        send.assert_not_called()
        self.assessor.client.close.assert_called_once()
