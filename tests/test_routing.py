"""Fictional directory and mocked Gmail delivery; never sends live email."""

import base64
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from email import policy
from email.parser import BytesParser
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router.gmail_sender import GmailSender, SENDER
from complaint_router.intake import ProcessingError
from complaint_router.routing import ASSIGNMENTS, RoutingStore, intended_record, route_command, run_routes
from complaint_router.routing_policy import TEAMS, resolve
from complaint_router.sheets_store import CASES, SheetsStore
from test_sheets import FakeSheets
from complaint_router.assess import PLAN, PLAN_IDS, FINGERPRINT, classification_fingerprint

HEADERS = ["Case ID", "Product", "Issue Type", "Agent 2 Summary", "Classified Message IDs", PLAN, PLAN_IDS, FINGERPRINT]
DIRECTORY = [{"Team": team, "Email": name + "@example.invalid"} for name, team in
             (("card", "Card Services"), ("loan", "Loan Servicing"), ("banking", "Banking Services"))]


def case(number=1, product="Credit card"):
    result = dict(zip(HEADERS[:5], [f"CASE-{number}", product, "Fictional reported issue",
                "The customer reports a fictional issue.", json.dumps([f"fictional-{number}"])]))
    result.update({PLAN: "Unverified proposal for team review. Verify records; if confirmed, evaluate correction. Draft customer reply: We can review this report.",
                   PLAN_IDS: result["Classified Message IDs"], FINGERPRINT: classification_fingerprint(result)})
    return result


class DeliveryGmail:
    def __init__(self, account=SENDER):
        self.account = account
        self.sent = []
        self.attempts = 0
        self.searches = 0
        self.fail = None
        self.on_send = None
        self.hide_sent = False

    def users(self):
        return self

    def messages(self):
        return self

    def getProfile(self, **kwargs):
        return Mock(execute=Mock(return_value={"emailAddress": self.account}))

    def send(self, **kwargs):
        def execute(**execute_kwargs):
            assert execute_kwargs == {"num_retries": 0}
            self.attempts += 1
            if self.fail == "before":
                self.fail = None
                raise TimeoutError("fictional network interruption before acceptance")
            message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(kwargs["body"]["raw"]))
            item = {"id": f"sent-{len(self.sent) + 1}", "message": message}
            self.sent.append(item)
            if self.on_send:
                self.on_send()
            if self.fail == "after":
                self.fail = None
                raise TimeoutError("fictional response lost after acceptance")
            return {"id": item["id"]}
        return Mock(execute=execute)

    def list(self, **kwargs):
        self.searches += 1
        self.last_query = kwargs
        query = kwargs["q"].removeprefix("rfc822msgid:")
        results = [] if self.hide_sent else [{"id": item["id"]} for item in self.sent
                    if str(item["message"]["Message-ID"]).strip("<>") == query]
        return Mock(execute=Mock(return_value={"messages": results}))

    def get(self, **kwargs):
        item = next(item for item in self.sent if item["id"] == kwargs["id"])
        message = item["message"]
        value = {"id": item["id"], "internalDate": "1736164800000", "labelIds": ["SENT"],
                 "payload": {"headers": [{"name": name, "value": str(message[name])}
                             for name in ("Message-ID", "From", "To", "Subject")]}}
        return Mock(execute=Mock(return_value=value))


class PolicyTests(unittest.TestCase):
    def test_three_mappings_and_optional_directory_columns(self):
        for product, team in TEAMS.items():
            directory = [dict(row, Product=product, Dept=team) if row["Team"] == team else row for row in DIRECTORY]
            plan = resolve(case(product=product), directory, "fictional-workbook")
            self.assertEqual((plan.team, plan.status), (team, "Ready"))
            self.assertEqual(plan.recipient, next(row["Email"] for row in DIRECTORY if row["Team"] == team))

    def test_missing_invalid_ambiguous_and_conflicting_recipients(self):
        invalid = ("", "bad", "bad@", "person@example.invalid,other@example.invalid",
                   "Name <person@example.invalid>", "person@example.invalid\nBcc: hidden@example.invalid", ".a@example.invalid")
        for email in invalid:
            with self.subTest(email=email):
                plan = resolve(case(), [{"Team": "Card Services", "Email": email}], "fictional")
                self.assertEqual(plan.status, "Needs review")
                self.assertEqual(plan.recipient, "")
        for directory in ([], DIRECTORY + [DIRECTORY[0]]):
            self.assertEqual(resolve(case(), directory, "fictional").status, "Needs review")

    def test_optional_directory_annotations_do_not_override_team_lookup(self):
        for row, product, annotation in zip(DIRECTORY, TEAMS, ("credit card", "loan", "banking general")):
            plan = resolve(case(product=product), [{**row, "Product": annotation, "Dept": "Local notes"}], "fictional")
            self.assertEqual((plan.status, plan.recipient), ("Ready", row["Email"]))

    def test_unclassified_unknown_and_conflicting_case_department(self):
        self.assertEqual(resolve({"Case ID": "CASE-1"}, DIRECTORY, "fictional").status, "Awaiting classification")
        self.assertEqual(resolve(case(product="Unknown"), DIRECTORY, "fictional").status, "Needs review")
        self.assertEqual(resolve({**case(), "Dept": "Banking Services"}, DIRECTORY, "fictional").status, "Needs review")
        self.assertEqual(resolve({**case(), "Classified Message IDs": "bad JSON"}, DIRECTORY, "fictional").status, "Needs review")

    def test_stable_notification_for_case_and_message_set(self):
        a = resolve({**case(), "Classified Message IDs": '["a", "b"]'}, DIRECTORY, "fictional")
        b = resolve({**case(), "Classified Message IDs": '["b", "a"]'}, DIRECTORY, "fictional")
        self.assertEqual(a.notification_id, b.notification_id)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = FakeSheets()
        self.set_tab(CASES, HEADERS, [list(case(number, product).values()) for number, product in enumerate(TEAMS, 1)])
        self.set_tab("Team Directory", ["Team", "Email"], [list(row.values()) for row in DIRECTORY])
        self.store = RoutingStore(SheetsStore(self.api, "fictional-routing-workbook", Path(self.temp.name)))
        self.gmail = DeliveryGmail()
        self.sender = GmailSender(self.gmail)

    def set_tab(self, title, headers, data):
        sheet_id = max(tab["properties"]["sheetId"] for tab in self.api.tabs.values()) + 1
        self.api.tabs[title] = {"properties": {"title": title, "sheetId": sheet_id,
            "gridProperties": {"rowCount": 1000, "columnCount": 26}}, "rows": [headers, *data]}

    def run_routes(self, **kwargs):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            counts = run_routes(self.store, sender=self.sender, **kwargs)
        return counts, out.getvalue(), err.getvalue()

    def test_dry_run_no_writes_sends_or_llm(self):
        before = deepcopy(self.api.tabs)
        with patch("groq.Groq", side_effect=AssertionError("routing cannot initialize Groq")) as groq:
            _, out, _ = self.run_routes(dry_run=True)
        groq.assert_not_called()
        self.assertIn("CASE-1", out)
        self.assertIn("Card Services", out)
        self.assertEqual(self.api.tabs, before)
        self.assertFalse(self.store.store.directory.exists())
        self.assertEqual((self.gmail.attempts, self.gmail.searches), (0, 0))
        self.assertEqual(self.api.writes, [])

    def test_single_case_and_fixed_template(self):
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-2")
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(self.gmail.attempts, 1)
        message = self.gmail.sent[0]["message"]
        self.assertEqual(str(message["From"]), "Bank LLC Complaint Desk <" + SENDER + ">")
        self.assertEqual(str(message["To"]), "loan@example.invalid")
        self.assertEqual(str(message["Subject"]), "[CASE-2] Loan Servicing — Fictional reported issue")
        body = message.get_content()
        self.assertIn("Hi Loan Servicing,\n\nCase ID: CASE-2", body)
        self.assertIn("Requested action: Please review this case and investigate the reported issue.", body)
        self.assertNotIn("Cc", message)
        self.assertNotIn("Bcc", message)
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Routed")

    def test_send_all_duplicate_prevention_zero_llm_calls(self):
        with patch("groq.Groq", side_effect=AssertionError("routing cannot call Groq")):
            counts, _, _ = self.run_routes(dry_run=False)
            again, _, _ = self.run_routes(dry_run=False)
        self.assertEqual((counts["sent"], again["sent"], again["skipped"]), (3, 0, 3))
        self.assertEqual(self.gmail.attempts, 3)
        self.assertEqual(len(self.store.assignments()), 3)

    def test_missing_or_stale_draft_blocks_new_send_without_model_call(self):
        row = self.api.tabs[CASES]["rows"][1]
        for name in (PLAN, PLAN_IDS, FINGERPRINT):
            original = row[HEADERS.index(name)]
            row[HEADERS.index(name)] = ""
            with patch("groq.Groq", side_effect=AssertionError("routing cannot draft")):
                counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
            self.assertEqual((counts["sent"], counts["awaiting_draft"]), (0, 1))
            row[HEADERS.index(name)] = original
        self.assertEqual(self.gmail.attempts, 0)

    def test_changing_saved_draft_never_resends_confirmed_notification(self):
        self.run_routes(dry_run=False, case_id="CASE-1")
        before = deepcopy(self.store.assignments()[0])
        self.api.tabs[CASES]["rows"][1][HEADERS.index(PLAN)] = "Updated unverified proposal for human review."
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual((counts["sent"], counts["skipped"]), (0, 1))
        self.assertEqual(self.store.assignments()[0], before)
        self.assertEqual(self.gmail.attempts, 1)

    def test_wrong_sender_stops_before_assignment_writes(self):
        self.gmail.account = "wrong@example.invalid"
        before = deepcopy(self.api.tabs)
        with self.assertRaisesRegex(ProcessingError, "account mismatch"):
            self.run_routes(dry_run=False)
        self.assertEqual(self.api.tabs, before)
        self.assertEqual(self.gmail.attempts, 0)

    def test_followup_update_and_unchanged_rerun(self):
        self.run_routes(dry_run=False, case_id="CASE-1")
        row = self.api.tabs[CASES]["rows"][1]
        row[4] = '["fictional-1", "fictional-receipt"]'
        row[3] = "The customer now provides the fictional receipt."
        row[HEADERS.index(PLAN_IDS)] = row[4]
        row[HEADERS.index(FINGERPRINT)] = classification_fingerprint(dict(zip(HEADERS, row)))
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(counts["sent"], 1)
        message = self.gmail.sent[-1]["message"]
        self.assertTrue(str(message["Subject"]).startswith("[Update] [CASE-1]"))
        self.assertIn("now provides", message.get_content())
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(self.gmail.attempts, 2)
        self.assertEqual(len(self.store.assignments()), 2)

    def test_send_accepted_response_lost_then_reconciled(self):
        self.gmail.fail = "after"
        first, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(first["review"], 1)
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Needs review")
        recovered, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(recovered["reconciled"], 1)
        self.assertEqual(self.gmail.attempts, 1)
        self.assertEqual(self.store.assignments()[0]["Gmail Sent-Message ID"], "sent-1")
        self.assertEqual(self.gmail.last_query["labelIds"], ["SENT"])

    def test_no_sent_match_stays_review_without_resending(self):
        self.gmail.fail = "before"
        self.run_routes(dry_run=False, case_id="CASE-1")
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(self.gmail.attempts, 1)
        self.assertEqual(counts["review"], 1)
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Needs review")

    def test_uncertain_sheet_success_recovered_without_resending(self):
        self.gmail.on_send = lambda: setattr(self.api, "fail", "before")
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(counts["errors"], 1)
        self.assertTrue(self.store.store.pending.exists())
        recovered, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(recovered["skipped"], 1)
        self.assertEqual(self.gmail.attempts, 1)
        self.assertFalse(self.store.store.pending.exists())

    def test_intent_write_failure_does_not_send_and_retries_safely(self):
        self.store.init_assignments()
        self.api.fail = "before"
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(self.gmail.attempts, 0)
        recovered, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(recovered["sent"], 1)
        self.assertEqual(len(self.store.assignments()), 1)

    def test_ambiguous_sent_matches_never_resend(self):
        self.gmail.fail = "after"
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.gmail.sent.append({**self.gmail.sent[0], "id": "sent-duplicate"})
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(self.gmail.attempts, 1)
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Needs review")
        self.assertGreater(counts["errors"], 0)

    def test_directory_change_cannot_resend_same_notification(self):
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.api.tabs["Team Directory"]["rows"][1][1] = "replacement@example.invalid"
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual((counts["review"], self.gmail.attempts), (1, 1))

    def test_unresolved_previous_version_blocks_new_update(self):
        self.gmail.fail = "before"
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.api.tabs[CASES]["rows"][1][4] = '["fictional-1", "new-followup"]'
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual((counts["review"], self.gmail.attempts), (1, 1))

    def test_legacy_assignment_rows_and_extra_columns_preserved(self):
        self.set_tab(ASSIGNMENTS, ["Case ID", "Delivery Status", "Manual Notes"], [["CASE-old", "Routed", "Keep me"]])
        self.run_routes(dry_run=False, case_id="CASE-1")
        rows = self.api.tabs[ASSIGNMENTS]["rows"]
        self.assertEqual(rows[1][:3], ["CASE-old", "Routed", "Keep me"])
        self.assertEqual(len(self.store.assignments()), 2)

    def test_cli_dry_run_never_authorizes_sender_or_takes_writer_lock(self):
        before = deepcopy(self.api.tabs)
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="fictional-workbook"), \
             patch("complaint_router.sheets_auth.connect", return_value=self.api) as sheets, \
             patch("complaint_router.gmail_sender.connect") as send_auth, \
             patch("complaint_router.routing.workbook_lock") as lock, redirect_stdout(io.StringIO()):
            self.assertEqual(route_command(dry_run=True), 0)
        sheets.assert_called_once_with(persist_token=False, allow_authorization=False)
        send_auth.assert_not_called()
        lock.assert_not_called()
        self.assertEqual(self.api.tabs, before)

    def test_uncertain_sending_marker_never_retries_the_send(self):
        self.store.init_assignments()
        original = self.store.write
        calls = 0
        def write(record):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.api.fail = "before"
            return original(record)
        with patch.object(self.store, "write", side_effect=write):
            self.run_routes(dry_run=False, case_id="CASE-1")
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual((self.gmail.attempts, counts["review"]), (0, 1))
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Needs review")

    def test_sent_match_with_wrong_recipient_is_not_confirmed(self):
        self.gmail.fail = "after"
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.gmail.sent[0]["message"].replace_header("To", "wrong@example.invalid")
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual((self.gmail.attempts, counts["review"]), (1, 1))
        self.assertEqual(self.store.assignments()[0]["Delivery Status"], "Needs review")

    def test_case_headers_are_resolved_by_name_not_position(self):
        rows = self.api.tabs[CASES]["rows"]
        order = [3, 1, 4, 0, 2, *range(5, len(HEADERS))]
        self.api.tabs[CASES]["rows"] = [[row[i] for i in order] for row in rows]
        counts, _, _ = self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(str(self.gmail.sent[0]["message"]["To"]), "card@example.invalid")

    def test_unknown_requested_case_cannot_send_other_cases(self):
        with self.assertRaises(ProcessingError):
            self.run_routes(dry_run=False, case_id="CASE-absent")
        self.assertEqual(self.gmail.attempts, 0)
        self.assertNotIn(ASSIGNMENTS, self.api.tabs)

    def test_cli_single_case_send_uses_existing_sheets_and_separate_sender(self):
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="fictional-routing-workbook"), \
             patch("complaint_router.sheets_auth.connect", return_value=self.api) as sheets, \
             patch("complaint_router.gmail_sender.connect", return_value=self.gmail), \
             patch("complaint_router.routing.SheetsStore", return_value=self.store.store), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(route_command(dry_run=False, case_id="CASE-3"), 0)
        sheets.assert_called_once_with(persist_token=True, allow_authorization=True)
        self.assertEqual(self.gmail.attempts, 1)
        self.assertEqual(str(self.gmail.sent[0]["message"]["To"]), "banking@example.invalid")

    def test_pending_assignment_header_edit_blocks_recovery(self):
        self.store.init_assignments()
        self.api.fail = "before"
        self.run_routes(dry_run=False, case_id="CASE-1")
        self.api.tabs[ASSIGNMENTS]["rows"][0][0] = "Changed header"
        with self.assertRaisesRegex(ProcessingError, "headers changed"):
            self.run_routes(dry_run=False, case_id="CASE-1")
        self.assertEqual(self.gmail.attempts, 0)
        self.assertTrue(self.store.store.pending.exists())

    def test_actual_directory_title_case_and_lowercase_product_header(self):
        tab = self.api.tabs.pop("Team Directory")
        tab["properties"]["title"] = "Team directory"
        tab["rows"][0].append("product")
        for row, annotation in zip(tab["rows"][1:], ("credit card", "loan", "banking general")):
            row.append(annotation)
        self.api.tabs["Team directory"] = tab
        plans = self.store.plans()
        self.assertEqual([plan.status for plan in plans], ["Ready"] * 3)
        self.assertEqual([plan.recipient for plan in plans], [row["Email"] for row in DIRECTORY])
        self.assertEqual(self.api.writes, [])

    def test_directory_headers_are_case_and_space_insensitive(self):
        self.api.tabs["Team Directory"]["rows"][0] = [" team ", "EMAIL"]
        self.assertTrue(all(plan.status == "Ready" for plan in self.store.plans()))

    def test_missing_or_ambiguous_directory_tab_is_explicit(self):
        tab = self.api.tabs.pop("Team Directory")
        with self.assertRaisesRegex(ProcessingError, "tab is missing"):
            self.store.plans()
        self.api.tabs["Team Directory"] = tab
        self.api.tabs["Team directory"] = deepcopy(tab)
        self.api.tabs["Team directory"]["properties"]["title"] = "Team directory"
        with self.assertRaisesRegex(ProcessingError, "tab is ambiguous"):
            self.store.plans()

    def test_missing_or_ambiguous_directory_headers_are_explicit(self):
        self.api.tabs["Team Directory"]["rows"][0] = ["Team", "Address"]
        with self.assertRaisesRegex(ProcessingError, "missing required"):
            self.store.plans()
        self.api.tabs["Team Directory"]["rows"][0] = ["Team", "team"]
        with self.assertRaisesRegex(ProcessingError, "ambiguous headers"):
            self.store.plans()


class AuthorizationTests(unittest.TestCase):
    def test_send_authorization_preserves_existing_tokens(self):
        from complaint_router import gmail_auth, gmail_sender, sheets_auth
        self.assertEqual(gmail_sender.SCOPES, ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.send"])
        self.assertNotIn(gmail_sender.TOKEN, (gmail_auth.TOKEN, sheets_auth.TOKEN))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = root / "credentials.json"
            client.write_text('{"installed":{}}')
            old_read, old_sheets = root / "gmail-token.json", root / "sheets-token.json"
            old_read.write_text("fictional read credentials")
            old_sheets.write_text("fictional Sheets credentials")
            token = root / "send/token.json"
            credentials = Mock()
            credentials.granted_scopes = gmail_sender.SCOPES
            credentials.to_json.return_value = json.dumps({"scopes": gmail_sender.SCOPES})
            flow = Mock()
            flow.run_local_server.return_value = credentials
            with patch.object(gmail_sender, "CREDENTIALS", client), patch.object(gmail_sender, "TOKEN", token), \
                 patch.object(gmail_sender.subprocess, "run", side_effect=[Mock(returncode=0), Mock(returncode=1)] * 2), \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file", return_value=flow) as factory, \
                 patch("google_auth_httplib2.AuthorizedHttp"), patch("googleapiclient.discovery.build"):
                gmail_sender.connect()
            factory.assert_called_once_with(str(client), gmail_sender.SCOPES)
            self.assertEqual(old_read.read_text(), "fictional read credentials")
            self.assertEqual(old_sheets.read_text(), "fictional Sheets credentials")
            self.assertEqual(token.stat().st_mode & 0o777, 0o600)

    def test_dry_sheets_refresh_does_not_write_token(self):
        from complaint_router import sheets_auth
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client, token = root / "client.json", root / "token.json"
            client.write_text('{"installed":{}}')
            token.write_text(json.dumps({"scopes": sheets_auth.SCOPES}))
            original = token.read_bytes()
            credentials = Mock(valid=False, expired=True, refresh_token="fictional")
            credentials.granted_scopes = sheets_auth.SCOPES
            with patch.object(sheets_auth, "CREDENTIALS", client), patch.object(sheets_auth, "TOKEN", token), \
                 patch.object(sheets_auth, "verify_local_paths"), \
                 patch("google.oauth2.credentials.Credentials.from_authorized_user_info", return_value=credentials), \
                 patch("google_auth_httplib2.AuthorizedHttp"), patch("googleapiclient.discovery.build"):
                sheets_auth.connect(persist_token=False, allow_authorization=False)
            credentials.refresh.assert_called_once()
            credentials.to_json.assert_not_called()
            self.assertEqual(token.read_bytes(), original)

    def test_dry_sheets_without_token_never_opens_browser(self):
        from complaint_router import sheets_auth
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = root / "client.json"
            client.write_text('{"installed":{}}')
            with patch.object(sheets_auth, "CREDENTIALS", client), patch.object(sheets_auth, "TOKEN", root / "absent.json"), \
                 patch.object(sheets_auth, "verify_local_paths"), \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file") as browser:
                with self.assertRaisesRegex(Exception, "Dry run requires existing Sheets authorization"):
                    sheets_auth.connect(persist_token=False, allow_authorization=False)
            browser.assert_not_called()
