"""Credential-free persistence tests: fake Sheets API and fictional messages."""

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

from complaint_router.intake import ProcessingError
from complaint_router.intake_demo import demo_emails
from complaint_router.intake_save import run_saved
from complaint_router.sheets_store import CASES, HEADERS, LOG, SheetsStore, workbook_lock

ACCOUNT = "demo@example.invalid"


class FakeSheets:
    def __init__(self):
        self.tabs = {"Existing Notes": {"properties": {"title": "Existing Notes", "sheetId": 0,
                     "gridProperties": {"rowCount": 1000, "columnCount": 12}}, "rows": [["Preserve me"]]}}
        self.writes = []
        self.fail = None

    def spreadsheets(self):
        return self

    def values(self):
        return self

    def batchGet(self, **kwargs):
        ranges = kwargs["ranges"]
        values = [{"range": value, "values": deepcopy(self.tabs[value.split("'", 2)[1]]["rows"])}
                  for value in ranges]
        return Mock(execute=Mock(return_value={"valueRanges": values}))

    def get(self, **kwargs):
        if "range" in kwargs:
            title = kwargs["range"].split("'", 2)[1]
            value = {"values": deepcopy(self.tabs[title]["rows"])}
        else:
            value = {"sheets": [{"properties": deepcopy(tab["properties"])} for tab in self.tabs.values()]}
        return Mock(execute=Mock(return_value=value))

    def batchUpdate(self, **kwargs):
        def execute():
            requests = kwargs["body"]["requests"]
            self.writes.append(deepcopy(requests))
            failure = self.fail
            self.fail = None
            if failure == "before":
                raise TimeoutError("fictional request failed before apply")
            tabs = deepcopy(self.tabs)
            for request in requests:
                if "addSheet" in request:
                    properties = deepcopy(request["addSheet"]["properties"])
                    if properties["title"] in tabs:
                        raise ValueError("duplicate tab")
                    tabs[properties["title"]] = {"properties": properties, "rows": []}
                elif "updateSheetProperties" in request:
                    properties = request["updateSheetProperties"]["properties"]
                    tab = next(tab for tab in tabs.values() if tab["properties"]["sheetId"] == properties["sheetId"])
                    tab["properties"]["gridProperties"].update(properties["gridProperties"])
                else:
                    update = request["updateCells"]
                    tab = next(tab for tab in tabs.values() if tab["properties"]["sheetId"] == update["start"]["sheetId"])
                    index = update["start"]["rowIndex"]
                    values = [cell["userEnteredValue"]["stringValue"] for cell in update["rows"][0]["values"]]
                    while len(tab["rows"]) <= index:
                        tab["rows"].append([])
                    start = update["start"].get("columnIndex", 0)
                    row = tab["rows"][index]
                    row += [""] * max(0, start + len(values) - len(row))
                    row[start:start + len(values)] = values
            self.tabs = tabs  # Publish the fake batch atomically.
            if failure == "after":
                raise TimeoutError("fictional response lost after apply")
            return {}
        return Mock(execute=execute)


class Provider:
    name, model = "MOCK", "fictional persistence scenario"

    def __init__(self):
        self.calls = []
        self.fail = False

    def decide(self, email, candidates):
        self.calls.append((email, deepcopy(candidates)))
        if self.fail:
            raise ProcessingError("Fictional provider failure.")
        kind, case_id = "NEW_COMPLAINT", None
        if email.message_id in ("demo-C", "later-followup"):
            kind = "FOLLOW_UP"
            case_id = next(case["case_id"] for case in candidates if "credit card" in case["issue_description"])
        elif email.message_id == "demo-D":
            kind = "UNRELATED"
        elif email.message_id == "demo-E":
            kind = "GENERAL_INQUIRY"
        return json.dumps({"decision": kind, "matched_case_id": case_id,
                           "reason": "Fictional evidence supplied by the customer."})


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.api = FakeSheets()
        self.store = SheetsStore(self.api, "fictional-workbook", self.root)
        self.store.init()

    def run_saved(self, emails, provider=None, store=None):
        provider = provider or Provider()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = run_saved(emails, provider, store or self.store, ACCOUNT)
        return result, provider, out.getvalue(), err.getvalue()

    def test_init_twice_preserves_tabs_headers_and_data(self):
        self.run_saved(demo_emails()[:1])
        before = deepcopy(self.api.tabs)
        writes = len(self.api.writes)
        self.store.init()
        self.assertEqual(self.api.tabs, before)
        self.assertEqual(len(self.api.writes), writes)
        self.assertEqual(self.api.tabs[LOG]["rows"][0], HEADERS[LOG])
        self.assertEqual(self.api.tabs[CASES]["rows"][0], HEADERS[CASES])
        self.assertEqual(self.api.tabs["Existing Notes"]["rows"], [["Preserve me"]])

    def test_incompatible_headers_never_overwritten(self):
        self.api.tabs[LOG]["rows"][0] = ["Someone else's data"]
        before = deepcopy(self.api.tabs)
        with self.assertRaises(ProcessingError):
            self.store.init()
        self.assertEqual(self.api.tabs, before)

    def test_five_email_run_twice_then_restart_followup_alone(self):
        emails = demo_emails()[:5]
        counts, provider, _, _ = self.run_saved(list(reversed(emails)))
        self.assertEqual((counts["logged"], counts["cases"], counts["followups"], counts["errors"]), (5, 2, 1, 0))
        self.assertEqual(len(provider.calls), 5)
        self.assertEqual([email.message_id for email, _ in provider.calls], [email.message_id for email in emails])
        initial = deepcopy(self.api.tabs)
        again, second, _, _ = self.run_saved(emails)
        self.assertEqual((again["logged"], again["cases"], again["skipped"]), (0, 0, 5))
        self.assertEqual(second.calls, [])
        self.assertEqual(self.api.tabs, initial)
        self.assertEqual(len(self.api.tabs[LOG]["rows"]), 6)
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 3)
        case_id = self.api.tabs[CASES]["rows"][1][0]
        self.assertTrue(case_id.startswith("CASE-"))
        self.assertNotEqual(case_id, self.api.tabs[CASES]["rows"][2][0])
        later = replace(emails[2], message_id="later-followup", received_ms=emails[-1].received_ms + 100000)
        restarted = SheetsStore(self.api, "fictional-workbook", self.root)
        counts, third, _, _ = self.run_saved([later], store=restarted)
        self.assertEqual((counts["logged"], counts["cases"], counts["followups"]), (1, 0, 1))
        self.assertEqual(len(third.calls[0][1]), 2)
        self.assertEqual(self.api.tabs[LOG]["rows"][-1][8], case_id)
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 3)
        self.assertGreater(self.api.tabs[CASES]["rows"][1][5], initial[CASES]["rows"][1][5])

    def test_unknown_outcome_before_or_after_apply_replays_without_duplicates(self):
        for failure in ("before", "after"):
            with self.subTest(failure=failure):
                api = FakeSheets()
                store = SheetsStore(api, "workbook-" + failure, self.root)
                store.init()
                api.fail = failure
                counts, _, _, _ = self.run_saved(demo_emails()[:1], store=store)
                self.assertEqual(counts["errors"], 1)
                self.assertTrue(store.pending.exists())
                plan = json.loads(store.pending.read_text())
                planned_case = plan["edits"][0]["after"][0]
                restart = SheetsStore(api, "workbook-" + failure, self.root)
                recovered, provider, _, _ = self.run_saved(demo_emails()[:1], store=restart)
                self.assertEqual((recovered["recovered"], recovered["skipped"], recovered["errors"]), (1, 1, 0))
                self.assertEqual(provider.calls, [])
                self.assertFalse(store.pending.exists())
                self.assertEqual(len(api.tabs[LOG]["rows"]), 2)
                self.assertEqual(len(api.tabs[CASES]["rows"]), 2)
                self.assertEqual(api.tabs[CASES]["rows"][1][0], planned_case)
                self.assertEqual(api.writes[-1], api.writes[-2])

    def test_failed_provider_remains_eligible_for_retry(self):
        provider = Provider()
        provider.fail = True
        counts, _, _, _ = self.run_saved(demo_emails()[:1], provider)
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(len(self.api.tabs[LOG]["rows"]), 1)
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 1)
        self.assertFalse(self.store.pending.exists())
        retry, _, _, _ = self.run_saved(demo_emails()[:1])
        self.assertEqual((retry["logged"], retry["cases"]), (1, 1))

    def test_failed_write_stops_batch_until_recovered(self):
        self.api.fail = "before"
        counts, provider, _, _ = self.run_saved(demo_emails()[:2])
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(counts["errors"], 1)

    def test_followup_timeout_is_atomic_and_retry_updates_same_case(self):
        self.run_saved(demo_emails()[:2])
        self.api.fail = "after"
        self.run_saved([demo_emails()[2]])
        counts, provider, _, _ = self.run_saved([demo_emails()[2]])
        self.assertEqual((counts["errors"], counts["skipped"], counts["recovered"]), (0, 1, 1))
        self.assertEqual(provider.calls, [])
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 3)
        self.assertEqual(len(self.api.tabs[LOG]["rows"]), 4)

    def test_recovery_refuses_conflicting_external_edit(self):
        self.api.fail = "before"
        self.run_saved(demo_emails()[:1])
        self.api.tabs[LOG]["rows"].append(["external"] + [""] * 9)
        counts, provider, _, _ = self.run_saved(demo_emails()[:1])
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(provider.calls, [])
        self.assertTrue(self.store.pending.exists())

    def test_literal_formula_like_subject_and_original_message(self):
        email = replace(demo_emails()[0], subject='=HYPERLINK("https://example.invalid")', body="=1+1\n+fictional text")
        counts, _, _, _ = self.run_saved([email])
        self.assertEqual(counts["errors"], 0)
        row = self.api.tabs[LOG]["rows"][1]
        self.assertEqual((row[4], row[5]), (email.subject, email.body))
        for request in self.api.writes[-1]:
            for cell in request["updateCells"]["rows"][0]["values"]:
                self.assertEqual(set(cell["userEnteredValue"]), {"stringValue"})

    def test_closed_cases_and_other_senders_or_accounts_not_candidates(self):
        self.run_saved(demo_emails()[:2])
        _, data = self.store.snapshot()
        self.assertEqual(len(self.store.candidates(data, "customer@example.invalid", ACCOUNT)), 2)
        data[CASES][1][3] = "CLOSED"
        self.assertEqual(len(self.store.candidates(data, "customer@example.invalid", ACCOUNT)), 1)
        self.assertEqual(self.store.candidates(data, "other@example.invalid", ACCOUNT), [])
        self.assertEqual(self.store.candidates(data, "customer@example.invalid", "other@example.invalid"), [])

    def test_duplicate_ids_refused_without_new_writes(self):
        self.run_saved(demo_emails()[:1])
        self.api.tabs[LOG]["rows"].append(list(self.api.tabs[LOG]["rows"][1]))
        counts, provider, _, _ = self.run_saved(demo_emails()[:1])
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(provider.calls, [])

    def test_local_writer_lock(self):
        with workbook_lock(self.store.directory):
            with self.assertRaises(ProcessingError):
                with workbook_lock(self.store.directory):
                    pass

    def test_non_case_decisions_are_logged_without_case_rows(self):
        provider = Provider()
        for index, kind in enumerate(("GENERAL_INQUIRY", "UNRELATED", "NEEDS_CLARIFICATION")):
            provider.decide = Mock(return_value=json.dumps({"decision": kind, "matched_case_id": None,
                                                           "reason": "Fictional non-case message."}))
            email = replace(demo_emails()[0], message_id=f"non-case-{index}")
            counts, _, _, _ = self.run_saved([email], provider)
            self.assertEqual((counts["logged"], counts["cases"], counts["errors"]), (1, 0, 0))
            self.assertEqual(self.api.tabs[LOG]["rows"][-1][6], kind)
            self.assertEqual(self.api.tabs[LOG]["rows"][-1][8], "")
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 1)

    def test_invalid_followup_reference_stays_retryable(self):
        provider = Provider()
        provider.decide = Mock(return_value=json.dumps({"decision": "FOLLOW_UP", "matched_case_id": "CASE-UNKNOWN",
                                                       "reason": "Fictional invalid match."}))
        counts, _, _, _ = self.run_saved(demo_emails()[:1], provider)
        self.assertEqual((counts["logged"], counts["errors"]), (0, 1))
        self.assertEqual(len(self.api.tabs[LOG]["rows"]), 1)
        self.assertFalse(self.store.pending.exists())

    def test_capacity_growth_and_recovery_use_same_fixed_rows(self):
        self.api.tabs[LOG]["properties"]["gridProperties"]["rowCount"] = 1
        self.api.tabs[CASES]["properties"]["gridProperties"]["rowCount"] = 1
        self.api.fail = "after"
        self.run_saved(demo_emails()[:1])
        counts, _, _, _ = self.run_saved(demo_emails()[:1])
        self.assertEqual((counts["recovered"], counts["errors"]), (1, 0))
        self.assertEqual(len(self.api.tabs[LOG]["rows"]), 2)
        self.assertEqual(len(self.api.tabs[CASES]["rows"]), 2)


class SheetsAuthTests(unittest.TestCase):
    def test_separate_sheets_token_scopes_and_ignored_paths(self):
        from complaint_router import gmail_auth, sheets_auth

        self.assertNotEqual(gmail_auth.TOKEN, sheets_auth.TOKEN)
        self.assertEqual(gmail_auth.SCOPES, ["https://www.googleapis.com/auth/gmail.readonly"])
        self.assertEqual(sheets_auth.SCOPES, ["https://www.googleapis.com/auth/spreadsheets"])
        sheets_auth.verify_local_paths()

    def test_spreadsheet_id_loaded_without_exposing_configuration(self):
        from complaint_router.sheets_auth import spreadsheet_id

        with patch.dict(os.environ, {"GOOGLE_SHEETS_SPREADSHEET_ID": "fictional-workbook"}, clear=True), patch("dotenv.load_dotenv"):
            self.assertEqual(spreadsheet_id(), "fictional-workbook")
        with patch.dict(os.environ, {}, clear=True), patch("dotenv.load_dotenv"):
            with self.assertRaisesRegex(Exception, "GOOGLE_SHEETS_SPREADSHEET_ID"):
                spreadsheet_id()

    def test_sheets_oauth_does_not_touch_gmail_token(self):
        from complaint_router import sheets_auth

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client, token = root / "credentials.json", root / "sheets/token.json"
            gmail = root / "gmail-token.json"
            client.write_text('{"installed":{}}')
            gmail.write_text("fictional unchanged Gmail token")
            credentials = Mock()
            credentials.granted_scopes = sheets_auth.SCOPES
            credentials.to_json.return_value = json.dumps({"scopes": sheets_auth.SCOPES})
            flow = Mock()
            flow.run_local_server.return_value = credentials
            with patch.object(sheets_auth, "CREDENTIALS", client), patch.object(sheets_auth, "TOKEN", token), \
                 patch.object(sheets_auth, "STATE_DIR", token.parent), patch.object(sheets_auth, "verify_local_paths"), \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file", return_value=flow) as factory, \
                 patch("google_auth_httplib2.AuthorizedHttp"), patch("googleapiclient.discovery.build"):
                sheets_auth.connect()
            factory.assert_called_once_with(str(client), sheets_auth.SCOPES)
            self.assertEqual(gmail.read_text(), "fictional unchanged Gmail token")
            self.assertEqual(token.stat().st_mode & 0o777, 0o600)
