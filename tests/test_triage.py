"""Credential-free independent triage flags through the real worker pipeline."""

from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, patch

from complaint_router.classify import ClassifyProvider, CLASSIFICATION_COLUMNS, AGENT_2_SYSTEM_PROMPT
from complaint_router.intake import ProcessingError
from complaint_router.sheets_store import CASES, LOG
from complaint_router.triage import LABELS, TRIAGE_COLUMNS, triage_values, email_triage
from test_account_lookup import dataset
from test_classify import triage_output
import test_worker as worker_fixtures


class TriageValidationTests(unittest.TestCase):
    def test_independent_labels_drive_python_review_requirement(self):
        for severity in LABELS:
            for risk in LABELS:
                with self.subTest(severity=severity, risk=risk):
                    fields = triage_values(triage_output(severity, risk))
                    self.assertEqual(fields["Severity"], severity)
                    self.assertEqual(fields["Potential Compliance Risk"], risk)
                    expected = "Yes" if {severity, risk}.intersection({"High", "Unknown"}) else "No"
                    self.assertEqual(fields["Review Required"], expected)
                    self.assertIn("Severity (" + severity + "):", fields["Triage Reason"])
                    self.assertIn("Potential compliance risk (" + risk + "):", fields["Triage Reason"])

    def test_invalid_labels_missing_rationale_and_model_review_override_rejected(self):
        for change in ({"severity": "Critical"}, {"potential_compliance_risk": "high"},
                       {"severity_reason": ""}, {"risk_reason": None}, {"review_required": "No"}):
            with self.subTest(change=change), self.assertRaises(ProcessingError):
                triage_values({**triage_output(), **change})

    def test_older_rows_display_unknown_flags_and_do_not_trust_no_override(self):
        fields = email_triage({})
        self.assertEqual((fields["Severity"], fields["Potential Compliance Risk"], fields["Review Required"]),
                         ("Unknown", "Unknown", "Yes"))
        self.assertEqual(email_triage({"Severity": "Low", "Potential Compliance Risk": "High", "Review Required": "No"})["Review Required"], "Yes")


class WorkerTriageTests(unittest.TestCase):
    def setUp(self):
        worker_fixtures.WorkerCycleTests.setUp(self)
        patcher = patch("complaint_router.assess.load_dataset", return_value=dataset())
        patcher.start()
        self.addCleanup(patcher.stop)

    def cycle(self):
        return worker_fixtures.WorkerCycleTests.cycle(self)

    def run_report(self, body, severity, risk, severity_reason, risk_reason, kind="card_transactions", search=None):
        original = replace(self.complaint, sender="card@example.com", subject="Fictional customer report", body=body)
        self.gmail = worker_fixtures.InboxGmail([original])
        provider = ClassifyProvider.__new__(ClassifyProvider)
        provider.complete = Mock(side_effect=lambda prompt, value: json.dumps({
            "product": "Credit card", "issue_type": "Reported card issue", "summary": body,
            "excerpt_id": next(item["excerpt_id"] for item in value["excerpts"] if item["source_field"] == "body"),
            "severity": severity, "potential_compliance_risk": risk,
            "severity_reason": severity_reason, "risk_reason": risk_reason}))
        self.classifier = provider
        self.assessor.choose_lookup = Mock(return_value=json.dumps({"record_type": kind, "search": search or {}}))
        first = self.cycle()
        self.assertEqual((first["logged"], first["classified"], first["assessed"], first["sent"], first["errors"]), (1, 1, 1, 1, 0))
        rows = self.store.snapshot()[1][CASES]
        saved = dict(zip(rows[0], rows[1]))
        self.assertEqual((saved["Severity"], saved["Potential Compliance Risk"]), (severity, risk))
        self.assertEqual(saved["Review Required"], "Yes" if {severity, risk}.intersection({"High", "Unknown"}) else "No")
        self.assertEqual(saved["Evidence"], body)
        self.assertEqual(saved["Evidence Message ID"], original.message_id)
        self.assertIn(severity_reason, saved["Triage Reason"])
        self.assertIn(risk_reason, saved["Triage Reason"])
        self.assertIn("not verified compliance findings", saved["Triage Reason"])
        self.assertEqual(provider.complete.call_args.args[0], AGENT_2_SYSTEM_PROMPT)
        message = self.delivery.sent[0]["message"]
        self.assertIn("Card Services", str(message["Subject"]))
        self.assertIn("Severity: " + severity, message.get_content())
        self.assertIn("Potential Compliance Risk: " + risk, message.get_content())
        self.assertIn("Review Required: " + saved["Review Required"], message.get_content())
        self.assertIn("Proposed resolution", message.get_content())
        self.assertIn("Lookup:", message.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        provider.complete.assert_called_once()
        self.assessor.choose_lookup.assert_called_once()
        self.assertEqual(self.delivery.attempts, 1)
        return saved

    def test_routine_delivery_delay_low_impact_low_risk(self):
        self.run_report("My replacement card is a day late. I can still use my existing card and have no financial impact.",
            "Low", "Low", "The customer reports a routine delay with access retained and no financial impact.",
            "The linked report provides enough detail and no clear policy-risk signal; delivery remains unverified.", kind="card_shipments")

    def test_reported_unauthorized_transaction_high_risk_still_routes(self):
        self.run_report("I did not authorize the $75 Demo Market charges. More charges are appearing and I am losing money.",
            "High", "High", "The customer reports continuing financial loss, not a verified loss finding.",
            "Reported unauthorized transactions are a strong review signal; authorization has not been verified.",
            search={"merchant": "Demo Market", "amount": "75"})

    def test_vague_report_unknown_labels_require_review_and_still_route(self):
        self.run_report("Something seems wrong with my card. Please help.", "Unknown", "Unknown",
            "The report does not describe the impact, so severity cannot be assessed.",
            "The report lacks details to assess policy-risk signals; no violation is established.")

    def test_risk_high_does_not_force_impact_high(self):
        self.run_report("My account information was disclosed to someone else. I retain access and report no financial loss or disruption.",
            "Low", "High", "The customer explicitly reports retained access with no loss or disruption; other harm is unverified.",
            "Reported improper disclosure is a strong policy-review signal, not a verified disclosure finding.")

    def test_triage_only_backfill_preserves_existing_case_and_never_resends(self):
        self.run_report("My replacement card is a day late, but I have access and no reported financial impact.",
            "Low", "Low", "Limited reported impact.", "No clear risk signal reported.", kind="card_shipments")
        core_before = deepcopy(self.store.snapshot()[1])
        case_before = dict(zip(core_before[CASES][0], core_before[CASES][1]))
        assignments_before = deepcopy(self.api.tabs["Assignments"])
        rows = self.api.tabs[CASES]["rows"]
        keep = [i for i, name in enumerate(rows[0]) if name not in TRIAGE_COLUMNS]
        self.api.tabs[CASES]["rows"] = [[row[i] for i in keep] for row in rows]
        self.classifier.complete = Mock(return_value=json.dumps(triage_output("Low", "High")))
        with patch.object(self.classifier, "classify", side_effect=AssertionError("must not replace valid classification")):
            result = self.cycle()
        self.assertEqual((result["classified"], result["assessed"], result["sent"], result["errors"]), (1, 0, 0, 0))
        after = self.store.snapshot()[1]
        saved = dict(zip(after[CASES][0], after[CASES][1]))
        for field in ["Case ID", *CLASSIFICATION_COLUMNS, "Draft Resolution Plan", "Lookup Evidence", "Lookup Request"]:
            self.assertEqual(saved[field], case_before[field])
        self.assertEqual(after[LOG], core_before[LOG])
        self.assertEqual(saved["Review Required"], "Yes")
        self.assertEqual(self.api.tabs["Assignments"], assignments_before)
        self.assertEqual(self.delivery.attempts, 1)
        self.assertIn("Assess triage only", self.classifier.complete.call_args.args[0])
        self.assertEqual(self.cycle()["sent"], 0)
        self.classifier.complete.assert_called_once()

    def test_bad_triage_does_not_save_or_send_and_remains_retryable(self):
        self.run_report("I can still use my old card while a replacement is in transit.", "Low", "Low",
            "The customer retains access.", "No clear policy-risk signal reported.", kind="card_shipments")
        rows = self.api.tabs[CASES]["rows"]
        rows[1][rows[0].index("Triage Reason")] = ""
        before = deepcopy(self.api.tabs[CASES])
        self.classifier.complete = Mock(return_value=json.dumps({**triage_output(), "risk_reason": ""}))
        self.assertEqual(self.cycle()["errors"], 1)
        self.assertEqual(self.api.tabs[CASES], before)
        self.assertEqual(self.delivery.attempts, 1)
        self.classifier.complete.return_value = json.dumps(triage_output("Low", "Low"))
        self.assertEqual(self.cycle()["errors"], 0)
        self.assertEqual(self.delivery.attempts, 1)

    def test_followup_updates_flags_on_same_case_and_sends_one_update(self):
        self.run_report("My card is a day late, but I retain access with no financial impact.", "Low", "Low",
            "Limited delay reported.", "No clear risk signal in this report.", kind="card_shipments")
        permanent = self.store.snapshot()[1][CASES][1][0]
        original = self.gmail.emails[0]
        body = "The card is still missing. I now have no payment access and cannot obtain essential medication."
        self.gmail.emails.append(replace(original, message_id="followup-impact", received_ms=original.received_ms + 1000, body=body))
        def changed(prompt, payload):
            return json.dumps({"product": "Credit card", "issue_type": "Card delivery delay", "summary": body,
                "excerpt_id": payload["excerpts"][-1]["excerpt_id"],
                "severity": "High", "potential_compliance_risk": "Medium",
                "severity_reason": "The follow-up reports serious harm from lost access; the harm is not independently verified.",
                "risk_reason": "The reported service disruption is a plausible policy concern requiring verification."})
        self.classifier.complete = Mock(side_effect=changed)
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["classified"], counts["assessed"], counts["sent"], counts["errors"]), (1, 1, 1, 1, 0))
        rows = self.store.snapshot()[1][CASES]
        saved = dict(zip(rows[0], rows[1]))
        self.assertEqual(saved["Case ID"], permanent)
        self.assertEqual(saved["Review Required"], "Yes")
        message = self.delivery.sent[-1]["message"]
        self.assertTrue(str(message["Subject"]).startswith("[Update] [" + permanent + "]"))
        self.assertIn("Severity: High", message.get_content())
        self.assertIn("Potential Compliance Risk: Medium", message.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 2)
