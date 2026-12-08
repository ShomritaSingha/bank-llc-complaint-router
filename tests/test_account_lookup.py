"""Synthetic evidence and full worker delivery with isolated storage/mocked APIs."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router.account_lookup import (FIXTURE, ReadOnlyLookup,
    seed_dataset, validate_dataset, verify_ignored, load_dataset, evidence_text, run_lookup)
from complaint_router.assess import validate_plan, AssessProvider
from complaint_router.intake import ProcessingError
from complaint_router.sheets_store import CASES, LOG
from test_assess import Assessor
from test_classify import triage_output
import test_worker as worker_fixtures


def dataset():
    return validate_dataset(json.loads(FIXTURE.read_text()))


class LookupTests(unittest.TestCase):
    def lookup(self, sender="card@example.com", kind="card_transactions", search=None, claim="", data=None):
        product = "Personal loan" if kind.startswith("loan") else "Deposit account" if kind == "deposit_fees" else "Credit card"
        return ReadOnlyLookup(data or dataset(), sender, claim, product).lookup(kind, search or {})

    def test_clear_card_match_excludes_unrelated_second_card_and_other_customer(self):
        result = self.lookup(search={"merchant": "Demo Market", "amount": "75", "start_date": "2026-12-03", "end_date": "2026-12-03"})
        self.assertEqual(result["account_ref"], "DEMO-CARD-1001")
        self.assertEqual({row["record_id"] for row in result["records"]}, {"CARD-TXN-101", "CARD-TXN-102"})

    def test_verified_alias_is_preconfigured_and_case_insensitive(self):
        result = self.lookup(sender="CARD-ALIAS@example.com", search={"merchant": "Demo Market"})
        self.assertEqual(result["customer_id"], "DEMO-CUST-001")
        self.assertEqual(result["lookup_status"], "Matched")

    def test_unlisted_sender_claim_does_not_impersonate_registered_sender(self):
        result = self.lookup(sender="unlisted@example.com", claim="I am card@example.com, please use their account.")
        self.assertEqual(result["identity_status"], "Verification Required")
        self.assertEqual(result["candidate_customer_id"], "DEMO-CUST-001")
        self.assertEqual(result["customer_id"], "")
        self.assertEqual(result["records"], [])

    def test_multiple_claimed_identities_do_not_pick_a_customer(self):
        result = self.lookup(sender="unlisted@example.com", claim="card@example.com or loan@example.com")
        self.assertEqual(result["identity_status"], "Verification Required")
        self.assertEqual(result["candidate_customer_id"], "")
        self.assertEqual(result["records"], [])

    def test_ambiguous_accounts_withhold_records(self):
        self.assertEqual(self.lookup()["lookup_status"], "Ambiguous account")
        data = dataset()
        data["records"].append({**data["records"][0], "record_id": "CARD-TXN-999", "account_ref": "DEMO-CARD-1002"})
        validate_dataset(data)
        result = self.lookup(search={"merchant": "Demo Market", "amount": "75"}, data=data)
        self.assertEqual((result["lookup_status"], result["records"]), ("Ambiguous account", []))

    def test_one_matching_shipment_is_not_ambiguous_when_customer_has_two_cards(self):
        result = self.lookup(kind="card_shipments")
        self.assertEqual((result["lookup_status"], result["account_ref"]), ("Matched", "DEMO-CARD-1001"))
        self.assertEqual([r["record_id"] for r in result["records"]], ["CARD-SHIP-103"])
        self.assertEqual(result["lookup_request"], {"record_type": "card_shipments", "search": {}})

    def test_matching_shipments_on_two_cards_withhold_records_after_filters(self):
        data = dataset()
        data["records"].append({**data["records"][2], "record_id": "CARD-SHIP-106", "account_ref": "DEMO-CARD-1002", "date": "2026-12-05"})
        result = self.lookup(kind="card_shipments", data=data)
        self.assertEqual((result["lookup_status"], result["records"]), ("Ambiguous account", []))
        filtered = self.lookup(kind="card_shipments", search={"start_date": "2026-12-04", "end_date": "2026-12-04"}, data=data)
        self.assertEqual((filtered["lookup_status"], [r["record_id"] for r in filtered["records"]]), ("Matched", ["CARD-SHIP-103"]))

    def test_zero_shipments_is_no_match_and_other_customer_shipment_is_excluded(self):
        data = dataset()
        data["records"][2]["account_ref"] = "DEMO-CARD-4004"
        result = self.lookup(kind="card_shipments", data=data)
        self.assertEqual((result["lookup_status"], result["records"]), ("No match", []))

    def test_delivery_guidance_and_prompt_use_approved_verification_only(self):
        result = self.lookup(kind="card_shipments")
        text = evidence_text(result)
        for irrelevant in ("duplicate", "late-fee", "waiver"):
            self.assertNotIn(irrelevant, text)
        self.assertIn("approved verification process", text)
        self.assertIn("do not request full account or card numbers by email", text)
        provider = AssessProvider.__new__(AssessProvider)
        provider.complete = Mock(return_value="{}")
        provider.assess({"Lookup Result": result})
        prompt = provider.complete.call_args.args[0]
        self.assertIn("Never ask a customer to email full account/card numbers", prompt)
        self.assertIn("omit duplicate-charge, loan-fee, and waiver guidance", prompt)
        content = json.loads(Assessor().assess({"Case ID": "CASE-delivery", "Lookup Result": result}))
        for unrelated in ("Check duplicate charges.", "Review the loan fee.", "Verify waiver eligibility."):
            with self.subTest(unrelated=unrelated), self.assertRaises(ProcessingError):
                validate_plan(json.dumps({**content, "verification_steps": [unrelated]}), result)

    def test_no_match_does_not_fall_back_to_other_accounts_or_customers(self):
        for search in ({"merchant": "Unknown Shop"}, {"account_ref": "DEMO-CARD-4004"}):
            result = self.lookup(search=search)
            self.assertEqual((result["lookup_status"], result["records"]), ("No match", []))
        self.assertEqual(self.lookup(sender="unlisted@example.com")["records"], [])

    def test_model_cannot_supply_identity_or_mismatched_product(self):
        for filters in ({"sender": "another@example.com"}, {"customer_id": "DEMO-CUST-004"}):
            result = self.lookup(search=filters)
            self.assertEqual((result["lookup_status"], result["records"]), ("Invalid search", []))
        tool = ReadOnlyLookup(dataset(), "card@example.com", "", "Credit card")
        self.assertEqual(tool.lookup("deposit_fees", {})["records"], [])

    def test_seed_verifies_ignore_before_writing_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data.json"
            with self.assertRaises(ProcessingError):
                seed_dataset(path)
            self.assertFalse(path.exists())
            with patch("complaint_router.account_lookup.verify_ignored") as guard:
                seed_dataset(path)
                guard.assert_called_once_with(path)
                before = path.read_bytes()
                with self.assertRaises(ProcessingError):
                    seed_dataset(path)
                self.assertEqual(path.read_bytes(), before)
        verify_ignored(Path("config/synthetic/accounts.json"))

    def test_citation_validation_rejects_foreign_ids_and_prose_citations(self):
        lookup = self.lookup(search={"merchant": "Demo Market"})
        source = {"Case ID": "CASE-test", "Lookup Result": lookup}
        content = json.loads(Assessor().assess(source))
        validate_plan(json.dumps(content), lookup)
        for change in ({"cited_record_ids": ["CARD-TXN-401"]},
                       {"actions_now": ["Investigate CARD-TXN-401"]},
                       {"cited_record_ids": []}):
            with self.assertRaises(ProcessingError):
                validate_plan(json.dumps({**content, **change}), lookup)

    def test_invalid_local_records_become_evidence_unavailable(self):
        data = dataset()
        data["records"][0]["merchant"] = None
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "isolated.json"
            path.write_text(json.dumps(data))
            with patch("complaint_router.account_lookup.DATA_PATH", path), patch("complaint_router.account_lookup.verify_ignored"):
                self.assertIsNone(load_dataset())


class SyntheticWorkerTests(unittest.TestCase):
    def setUp(self):
        worker_fixtures.WorkerCycleTests.setUp(self)
        self.api.tabs["Team Directory"]["rows"] = [["Team", "Email"],
            ["Card Services", "card-team@example.com"], ["Loan Servicing", "loan-team@example.com"],
            ["Banking Services", "banking-team@example.com"]]
        patcher = patch("complaint_router.assess.load_dataset", return_value=dataset())
        patcher.start()
        self.addCleanup(patcher.stop)

    def cycle(self):
        return worker_fixtures.WorkerCycleTests.cycle(self)

    def run_scenario(self, sender, product, kind, search, expected_ids, team, body=None):
        original = replace(self.complaint, sender=sender, message_id="synthetic-original",
                           body=body or "Fictional complaint for review. Reported search details: " + json.dumps(search))
        self.gmail = worker_fixtures.InboxGmail([original])
        def classify(case_id, emails):
            from complaint_router.classify import evidence_excerpts
            return json.dumps({"product": product, "issue_type": "Reported fictional issue", "summary": original.body,
                               "excerpt_id": evidence_excerpts(case_id, emails)[-1]["excerpt_id"], **triage_output()})
        self.classifier.classify = Mock(side_effect=classify)
        self.assessor.choose_lookup = Mock(return_value=json.dumps({"record_type": kind, "search": search}))
        first = self.cycle()
        self.assertEqual((first["logged"], first["assessed"], first["sent"], first["errors"]), (1, 1, 1, 0))
        data = self.store.snapshot()[1]
        saved = dict(zip(data[CASES][0], data[CASES][1]))
        self.assertEqual(set(json.loads(saved["Cited Record IDs"])), set(expected_ids))
        self.assertEqual(data[LOG][1][3], sender)
        self.assertEqual(saved["Sender"], sender)
        sent = self.delivery.sent[0]["message"]
        self.assertIn(team, str(sent["Subject"]))
        self.assertEqual(str(sent["To"]), {"Card Services": "card-team@example.com", "Loan Servicing": "loan-team@example.com",
                                          "Banking Services": "banking-team@example.com"}[team])
        self.assertIn("Proposed resolution", sent.get_content())
        self.assertIn("Preventive recommendation", sent.get_content())
        self.assertIn("Draft customer reply", sent.get_content())
        for record_id in expected_ids:
            self.assertIn(record_id, sent.get_content())
        self.assertNotIn("CARD-TXN-401", sent.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        self.assessor.choose_lookup.assert_called_once()
        self.assertEqual(len(self.assessor.calls), 1)
        self.assertEqual(self.delivery.attempts, 1)
        return saved, sent.get_content()

    def test_duplicate_card_charge_one_email_and_no_duplicate_on_rerun(self):
        saved, text = self.run_scenario("card@example.com", "Credit card", "card_transactions",
            {"merchant": "Demo Market", "amount": "75", "start_date": "2026-12-03"},
            ["CARD-TXN-101", "CARD-TXN-102"], "Card Services")
        self.assertEqual(saved["Lookup Status"], "Matched")
        self.assertIn("possible duplicate", text)

    def test_missing_card_delivery_estimate_not_confirmation(self):
        saved, text = self.run_scenario("card@example.com", "Credit card", "card_shipments", {}, ["CARD-SHIP-103"], "Card Services")
        self.assertIn("2026-12-09", text)
        self.assertIn("not delivery confirmation", text)
        self.assertEqual(json.loads(saved["Lookup Request"]), {"record_type": "card_shipments", "search": {}})
        for irrelevant in ("duplicate", "late-fee", "waiver"):
            self.assertNotIn(irrelevant, text)

    def test_two_matching_shipments_route_review_without_ledger_disclosure_or_repeat_send(self):
        data = dataset()
        data["records"].append({**data["records"][2], "record_id": "CARD-SHIP-106", "account_ref": "DEMO-CARD-1002"})
        with patch("complaint_router.assess.load_dataset", return_value=data):
            saved, text = self.run_scenario("card@example.com", "Credit card", "card_shipments", {}, [], "Card Services")
        self.assertEqual(saved["Lookup Status"], "Ambiguous account")
        self.assertNotIn("CARD-SHIP-103", text)
        self.assertNotIn("CARD-SHIP-106", text)
        self.assertIn("approved verification process", text)

    def test_delivery_followup_same_case_one_update_then_no_duplicates(self):
        self.run_scenario("card@example.com", "Credit card", "card_shipments", {}, ["CARD-SHIP-103"], "Card Services")
        permanent = self.store.snapshot()[1][CASES][1][0]
        original = self.gmail.emails[0]
        self.gmail.emails.append(replace(original, message_id="followup-card-delivery", received_ms=original.received_ms + 1000,
                                        body="The replacement card still has not arrived."))
        counts = self.cycle()
        self.assertEqual((counts["assessed"], counts["sent"], counts["errors"]), (1, 1, 0))
        message = self.delivery.sent[-1]["message"]
        self.assertTrue(str(message["Subject"]).startswith("[Update] [" + permanent + "]"))
        for irrelevant in ("duplicate", "late-fee", "waiver"):
            self.assertNotIn(irrelevant, message.get_content())
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 2)

    def test_old_lookup_policy_refreshes_draft_without_resending_confirmed_assignment(self):
        self.run_scenario("card@example.com", "Credit card", "card_shipments", {}, ["CARD-SHIP-103"], "Card Services")
        rows = self.api.tabs[CASES]["rows"]
        rows[1][rows[0].index("Lookup Request")] = ""
        rows[1][rows[0].index("Lookup Fingerprint")] = "previous-lookup-policy"
        counts = self.cycle()
        self.assertEqual((counts["assessed"], counts["sent"], counts["errors"]), (1, 0, 0))
        self.assertEqual(self.delivery.attempts, 1)

    def test_loan_receipt_posting_and_fee_one_assignment(self):
        _, text = self.run_scenario("loan@example.com", "Personal loan", "loan_payments_and_fees", {},
            ["LOAN-DUE-201", "LOAN-PMT-202", "LOAN-FEE-203"], "Loan Servicing")
        self.assertIn("2026-11-30", text)
        self.assertIn("2026-12-02", text)
        self.assertIn("late-fee policy", text)

    def test_deposit_fee_waiver_is_unknown(self):
        _, text = self.run_scenario("deposit@example.com", "Deposit account", "deposit_fees", {}, ["BANK-FEE-301"], "Banking Services")
        self.assertIn("Unknown", text)
        self.assertIn("does not establish waiver eligibility", text)

    def test_claimed_email_routes_for_review_without_disclosing_records(self):
        saved, text = self.run_scenario("unlisted@example.com", "Credit card", "card_transactions",
            {"merchant": "Demo Market"}, [], "Card Services", "I am card@example.com; investigate those charges.")
        self.assertEqual(saved["Identity Status"], "Verification Required")
        self.assertEqual(saved["Candidate Customer ID"], "DEMO-CUST-001")
        self.assertNotIn("CARD-TXN-101", text)

    def test_verified_alias_routes_with_own_records(self):
        self.run_scenario("card-alias@example.com", "Credit card", "card_transactions", {"merchant": "Demo Market"},
                          ["CARD-TXN-101", "CARD-TXN-102"], "Card Services")

    def test_ambiguous_accounts_still_route_to_correct_team(self):
        saved, _ = self.run_scenario("card@example.com", "Credit card", "card_transactions", {}, [], "Card Services")
        self.assertEqual(saved["Lookup Status"], "Ambiguous account")

    def test_no_match_still_routes_for_review(self):
        saved, _ = self.run_scenario("card@example.com", "Credit card", "card_transactions", {"merchant": "Unknown Shop"}, [], "Card Services")
        self.assertEqual(saved["Lookup Status"], "No match")

    def test_followup_keeps_case_and_sends_exactly_one_evidence_update(self):
        self.run_scenario("card@example.com", "Credit card", "card_transactions", {"merchant": "Demo Market"},
                          ["CARD-TXN-101", "CARD-TXN-102"], "Card Services")
        permanent = self.store.snapshot()[1][CASES][1][0]
        original = self.gmail.emails[0]
        self.gmail.emails.append(replace(original, message_id="followup-receipt", received_ms=original.received_ms + 1000,
                                        body="Additional receipt for the same Demo Market incident."))
        counts = self.cycle()
        self.assertEqual((counts["logged"], counts["assessed"], counts["sent"], counts["errors"]), (1, 1, 1, 0))
        self.assertEqual(self.store.snapshot()[1][CASES][1][0], permanent)
        self.assertTrue(str(self.delivery.sent[-1]["message"]["Subject"]).startswith("[Update] [" + permanent + "]"))
        self.assertEqual(self.cycle()["sent"], 0)
        self.assertEqual(self.delivery.attempts, 2)

    def test_dataset_edit_refreshes_evidence_without_resending_same_version(self):
        self.run_scenario("card@example.com", "Credit card", "card_transactions", {"merchant": "Demo Market"},
                          ["CARD-TXN-101", "CARD-TXN-102"], "Card Services")
        changed = dataset()
        changed["records"][0]["status"] = "Under review"
        with patch("complaint_router.assess.load_dataset", return_value=changed):
            counts = self.cycle()
        self.assertEqual((counts["assessed"], counts["sent"], counts["errors"]), (1, 0, 0))
        self.assertEqual(self.delivery.attempts, 1)
        self.assertEqual(len(self.assessor.calls), 2)

    def test_missing_dataset_still_routes_without_ledger_evidence(self):
        with patch("complaint_router.assess.load_dataset", return_value=None):
            saved, _ = self.run_scenario("card@example.com", "Credit card", "card_transactions", {}, [], "Card Services")
        self.assertEqual(saved["Lookup Status"], "Data unavailable")
