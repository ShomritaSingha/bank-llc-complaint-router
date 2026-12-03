"""Fictional Agent 2 evidence, schema, retry and LangGraph acceptance tests."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router.classify import (
    AGENT_2_SYSTEM_PROMPT, CLASSIFICATION_COLUMNS, ClassifyProvider, classify_case,
    classify_cases, ensure_classification_columns, validate_classification,
)
from complaint_router.classify_graph import build_handoff
from complaint_router.intake import ProcessingError
from complaint_router.intake_demo import demo_emails
from complaint_router.intake_save import run_saved
from complaint_router.sheets_store import CASES, LOG, SheetsStore
from test_sheets import ACCOUNT, FakeSheets, Provider


class Classifier:
    def __init__(self):
        self.calls = []
        self.bad = False

    def classify(self, case_id, emails):
        self.calls.append((case_id, deepcopy(emails)))
        source = emails[-1]
        return json.dumps({"product": "Credit card", "issue_type": "Payment not posted",
                           "summary": "The customer reports a card payment problem and provides the linked details.",
                           "evidence": "made up evidence" if self.bad else source["body"],
                           "evidence_message_id": source["message_id"]})


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = FakeSheets()
        self.store = SheetsStore(self.api, "fictional-classification-workbook", Path(self.temp.name))
        self.store.init()
        # Two distinct card incidents from one sender, even in the same thread.
        self.a = replace(demo_emails()[0], body="Monday credit card payment has not posted.")
        self.b = replace(self.a, message_id="second-card", received_ms=self.a.received_ms + 1000,
                         body="Friday credit card purchase charged twice.")
        self.receipt = replace(demo_emails()[2], received_ms=self.b.received_ms + 1000,
                               body="Receipt confirms Monday payment of $42 from my checking account.")
        intake = Provider()
        intake.decide = Mock(side_effect=lambda email, candidates: json.dumps({
            "decision": "FOLLOW_UP" if email.message_id == self.receipt.message_id else "NEW_COMPLAINT",
            "matched_case_id": candidates[0]["case_id"] if email.message_id == self.receipt.message_id else None,
            "reason": "Fictional customer evidence.",
        }))
        self.intake = intake
        with redirect_stdout(io.StringIO()):
            run_saved([self.a, self.b, self.receipt], intake, self.store, ACCOUNT)
        _, data = self.store.snapshot()
        self.ids = [row[0] for row in data[CASES][1:]]

    def run_classify(self, classifier):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            counts = classify_cases(self.store, lambda: classifier)
        return counts, out.getvalue(), err.getvalue()

    def test_exact_case_ids_keep_two_card_cases_separate_and_include_followup(self):
        classifier = Classifier()
        counts, _, _ = self.run_classify(classifier)
        self.assertEqual((counts["classified"], counts["errors"]), (2, 0))
        by_case = dict(classifier.calls)
        self.assertEqual([email["message_id"] for email in by_case[self.ids[0]]], [self.a.message_id, self.receipt.message_id])
        self.assertEqual([email["message_id"] for email in by_case[self.ids[1]]], [self.b.message_id])
        self.assertIn("checking account", by_case[self.ids[0]][-1]["body"])
        _, data = self.store.snapshot()
        headers = data[CASES][0]
        row = data[CASES][1]
        self.assertEqual(row[headers.index("Evidence Message ID")], self.receipt.message_id)
        self.assertEqual(json.loads(row[headers.index("Classified Message IDs")]), [self.a.message_id, self.receipt.message_id])

    def test_unchanged_rerun_initializes_no_provider_and_makes_zero_calls(self):
        classifier = Classifier()
        self.run_classify(classifier)
        before = deepcopy(self.api.tabs)
        factory = Mock(side_effect=AssertionError("provider must not be constructed"))
        with redirect_stdout(io.StringIO()):
            counts = classify_cases(self.store, factory)
        self.assertEqual((counts["classified"], counts["skipped"], counts["errors"]), (0, 2, 0))
        factory.assert_not_called()
        self.assertEqual(self.api.tabs, before)

    def test_new_followup_only_reclassifies_own_case_via_graph(self):
        classifier = Classifier()
        self.run_classify(classifier)
        classifier.calls.clear()
        later = replace(self.receipt, message_id="later-receipt", received_ms=self.receipt.received_ms + 1000)
        with redirect_stdout(io.StringIO()):
            counts = run_saved([later], ProviderForCase(self.ids[0]), self.store, ACCOUNT,
                               get_classifier=lambda: classifier)
        self.assertEqual(counts["agent2_classified"], 1)
        self.assertEqual([case_id for case_id, _ in classifier.calls], [self.ids[0]])
        self.assertEqual(classifier.calls[0][1][-1]["message_id"], later.message_id)
        _, data = self.store.snapshot()
        # Intake continues to load candidates after Agent 2 extends the schema.
        self.assertEqual(len(self.store.candidates(data, self.a.sender, ACCOUNT)), 2)

    def test_invalid_evidence_retains_previous_values_and_remains_retryable(self):
        classifier = Classifier()
        self.run_classify(classifier)
        later = replace(self.receipt, message_id="bad-evidence-followup", received_ms=self.receipt.received_ms + 1000)
        with redirect_stdout(io.StringIO()):
            run_saved([later], ProviderForCase(self.ids[0]), self.store, ACCOUNT)
        before = deepcopy(self.api.tabs)
        classifier.bad = True
        counts, _, err = self.run_classify(classifier)
        self.assertEqual((counts["errors"], counts["skipped"]), (1, 1))
        self.assertIn("not a verbatim quote", err)
        self.assertEqual(self.api.tabs, before)
        classifier.bad = False
        counts, _, _ = self.run_classify(classifier)
        self.assertEqual((counts["classified"], counts["skipped"]), (1, 1))

    def test_provider_failure_retains_results_and_retries_on_intake_skip(self):
        classifier = Classifier()
        self.run_classify(classifier)
        later = replace(self.receipt, message_id="provider-failure", received_ms=self.receipt.received_ms + 1000)
        failing = Mock(classify=Mock(side_effect=RuntimeError("unsafe provider body")))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            counts = run_saved([later], ProviderForCase(self.ids[0]), self.store, ACCOUNT,
                               get_classifier=lambda: failing)
        self.assertEqual((counts["logged"], counts["classification_errors"]), (1, 1))
        intake = Mock(name="unused")
        intake.name, intake.model = "MOCK", "fictional"
        with redirect_stdout(io.StringIO()):
            counts = run_saved([later], intake, self.store, ACCOUNT, get_classifier=lambda: classifier)
        intake.decide.assert_not_called()
        self.assertEqual((counts["skipped"], counts["agent2_classified"]), (1, 1))

    def test_graph_non_case_and_unsaved_events_never_call_agent2(self):
        factory = Mock(side_effect=AssertionError("ineligible"))
        graph = build_handoff(self.store, factory)
        for decision in ("UNRELATED", "GENERAL_INQUIRY", "NEEDS_CLARIFICATION", "NEW_COMPLAINT"):
            result = graph.invoke({"message_id": "not-saved", "case_id": self.ids[0], "decision": decision})
            self.assertEqual(result["result"], "ineligible")
        factory.assert_not_called()

    def test_schema_migration_partial_headers_custom_data_and_init_preserved(self):
        self.api.tabs[CASES]["rows"][0].extend(["Reviewer Notes", "Product"])
        for row in self.api.tabs[CASES]["rows"][1:]:
            row.extend(["Keep this manual note", "Unknown"])
        before_log = deepcopy(self.api.tabs[LOG])
        ensure_classification_columns(self.store)
        ensure_classification_columns(self.store)
        self.store.init()
        _, data = self.store.snapshot()
        headers = data[CASES][0]
        self.assertEqual(headers.count("Product"), 1)
        self.assertEqual(data[CASES][1][headers.index("Reviewer Notes")], "Keep this manual note")
        self.assertEqual(self.api.tabs[LOG], before_log)
        self.assertGreaterEqual(self.api.tabs[CASES]["properties"]["gridProperties"]["columnCount"], len(headers))

    def test_classification_timeout_recovery_no_second_provider_call(self):
        ensure_classification_columns(self.store)
        self.api.fail = "after"
        classifier = Classifier()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            counts = classify_cases(self.store, lambda: classifier)
        self.assertEqual(counts["errors"], 1)
        self.assertTrue(self.store.pending.exists())
        counts, _, _ = self.run_classify(classifier)
        self.assertEqual((counts["classified"], counts["skipped"]), (1, 1))
        self.assertEqual([case_id for case_id, _ in classifier.calls].count(self.ids[0]), 1)

    def test_old_intake_journal_recovery_after_schema_upgrade(self):
        # Simulate a Step 3B pending write whose case row had only seven columns.
        later = replace(self.receipt, message_id="old-intake-journal", received_ms=self.receipt.received_ms + 1000)
        self.api.fail = "after"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_saved([later], ProviderForCase(self.ids[0]), self.store, ACCOUNT)
        ensure_classification_columns(self.store)
        self.assertTrue(self.store.recover())
        self.assertEqual(len(self.store.snapshot()[1][CASES][0]), 13)

    def test_new_complaint_handoff_and_non_case_messages(self):
        fresh = SheetsStore(self.api, "fictional-classification-workbook", Path(self.temp.name))
        classifier = Classifier()
        complaint = replace(self.a, message_id="third-card-incident", received_ms=self.receipt.received_ms + 1000,
                            body="A new card purchase was declined on Tuesday.")
        with redirect_stdout(io.StringIO()):
            counts = run_saved([complaint, demo_emails()[3], demo_emails()[4]], Provider(), fresh, ACCOUNT,
                               get_classifier=lambda: classifier)
        self.assertEqual((counts["logged"], counts["cases"], counts["agent2_classified"]), (3, 1, 1))
        self.assertEqual(len(classifier.calls), 1)
        self.assertEqual([email["message_id"] for email in classifier.calls[0][1]], [complaint.message_id])

    def test_classification_keeps_custom_columns_and_intake_fields(self):
        self.api.tabs[CASES]["rows"][0].append("Reviewer Notes")
        for row in self.api.tabs[CASES]["rows"][1:]:
            row.append("Fictional manual note")
        before = deepcopy(self.api.tabs[CASES]["rows"])
        counts, _, _ = self.run_classify(Classifier())
        self.assertEqual(counts["errors"], 0)
        for index, original in enumerate(before[1:], 1):
            self.assertEqual(self.api.tabs[CASES]["rows"][index][:8], original)


class ProviderForCase(Provider):
    def __init__(self, case_id):
        super().__init__()
        self.case_id = case_id

    def decide(self, email, candidates):
        return json.dumps({"decision": "FOLLOW_UP", "matched_case_id": self.case_id, "reason": "Fictional follow-up evidence."})


class ClassificationValidationTests(unittest.TestCase):
    def test_cross_case_id_fabricated_quote_and_invalid_types_rejected(self):
        emails = [{"message_id": "own-email", "subject": "Checking fee", "body": "My checking account has a $12 fee."}]
        valid = {"product": "Deposit account", "issue_type": "Fee dispute", "summary": "The customer reports a checking account fee.",
                 "evidence": "checking account has a $12 fee", "evidence_message_id": "own-email"}
        self.assertEqual(validate_classification(json.dumps(valid), emails), valid)
        for change in ({"evidence_message_id": "other-case-email"}, {"evidence": "The bank resolved the issue"},
                       {"product": "Banking"}, {"summary": ""}, {"evidence": []}, {"extra": "x"}):
            with self.subTest(change=change), self.assertRaises(ProcessingError):
                validate_classification(json.dumps({**valid, **change}), emails)
        for content in (None, "", "[]", "not JSON", '{"product":"Unknown","product":"Credit card"}'):
            with self.assertRaises(ProcessingError):
                validate_classification(content, emails)

    def test_classify_model_inherits_intake_or_overrides_and_sdk_uses_prompt(self):
        client = Mock()
        client.chat.completions.create.return_value.choices = [Mock(message=Mock(content="{}"))]
        for override, expected in (("", "fictional-intake"), ("fictional-classifier", "fictional-classifier")):
            with patch.dict(os.environ, {"GROQ_API_KEY": "fictional-test", "INTAKE_MODEL": "fictional-intake",
                                         "CLASSIFY_MODEL": override}, clear=True), \
                 patch("dotenv.load_dotenv"), patch("groq.Groq", return_value=client):
                provider = ClassifyProvider()
            self.assertEqual(provider.model, expected)
            provider.classify("CASE-fictional", [{"message_id": "own-email", "body": "Fictional report"}])
            kwargs = client.chat.completions.create.call_args.kwargs
            self.assertEqual(kwargs["messages"][0]["content"], AGENT_2_SYSTEM_PROMPT)
            self.assertEqual(json.loads(kwargs["messages"][1]["content"])["case_id"], "CASE-fictional")
