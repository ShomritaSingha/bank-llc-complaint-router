"""Two read-only workbooks, overlapping identifiers, 13+250 UI and live timing."""

from copy import deepcopy
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

from complaint_router.dashboard import (load_dashboard, category_counts,
    filter_complaints, filter_case_scope, team_case_counts, status_counts, time_to_route, recent_activity, case_key)
from complaint_router.routing_policy import TEAMS
from test_dashboard import email, case, assignment
from test_sheets import FakeSheets


def workbook(size, synthetic=False):
    api = FakeSheets()
    logs, cases, assignments = [], [], []
    for i in range(size):
        identifier, message = f"CASE-{i}", f"message-{i}"
        product = list(TEAMS)[i % 3]
        logs.append({**email(message, identifier), "Subject": ("Synthetic sample " if synthetic else "Live complaint ") + str(i)})
        cases.append({**case(identifier, '["' + message + '"]'), "Product": product,
                      "Draft Resolution Plan": ("Synthetic draft " if synthetic else "Live draft ") + str(i)})
        assignments.append(assignment('["' + message + '"]', sent_id=f"sent-{i}", **{
            "Case ID": identifier, "Team": TEAMS[product], "Sent Time": "2030-12-01T10:01:00Z" if synthetic else "2026-12-01T10:01:00Z"}))
    for i, (title, rows) in enumerate((("Email Log", logs), ("Complaint Summary", cases), ("Assignments", assignments)), 1):
        names = list(rows[0])
        api.tabs[title] = {"properties": {"title": title, "sheetId": i,
            "gridProperties": {"rowCount": 1000, "columnCount": 30}},
            "rows": [names, *[[row.get(name, "") for name in names] for row in rows]]}
    return api


class MultiSheets:
    def __init__(self):
        self.books = {"live": workbook(13), "demo": workbook(250, True)}

    def spreadsheets(self):
        return self

    def values(self):
        return self

    def get(self, **kwargs):
        return self.books[kwargs["spreadsheetId"]].get(**kwargs)

    def batchGet(self, **kwargs):
        return self.books[kwargs["spreadsheetId"]].batchGet(**kwargs)

    def batchUpdate(self, **kwargs):
        raise AssertionError("The dashboard must never write")


class DashboardSourceTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st
        st.cache_resource.clear()

    def load(self, service):
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="live"), \
             patch("complaint_router.sheets_auth.connect", return_value=service), \
             patch.dict("os.environ", {"DEMO_GOOGLE_SHEETS_SPREADSHEET_ID": "demo"}):
            return load_dashboard()

    def test_hosting_uses_existing_service_account_with_readonly_scope(self):
        service = MultiSheets()
        credentials = Mock()
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="live"), \
             patch("complaint_router.sheets_auth.connect", side_effect=AssertionError("no desktop auth")), \
             patch("google.oauth2.service_account.Credentials.from_service_account_info", return_value=credentials) as auth, \
             patch("googleapiclient.discovery.build", return_value=service) as build, \
             patch.dict("os.environ", {"DASHBOARD_SERVICE_ACCOUNT_JSON": '{"project_id": "fictional"}',
                                      "DEMO_GOOGLE_SHEETS_SPREADSHEET_ID": "demo"}):
            result = load_dashboard()
        self.assertEqual(result.source_counts, {"Live": 13, "Synthetic demo": 250})
        auth.assert_called_once_with({"project_id": "fictional"},
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        build.assert_called_once_with("sheets", "v4", credentials=credentials, cache_discovery=False)
        self.assertTrue(all(not book.writes for book in service.books.values()))

    def test_invalid_hosting_json_has_safe_error_without_desktop_fallback(self):
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="live"), \
             patch("complaint_router.sheets_auth.connect", side_effect=AssertionError("no fallback")), \
             patch.dict("os.environ", {"DASHBOARD_SERVICE_ACCOUNT_JSON": "not valid json"}):
            with self.assertRaisesRegex(Exception, "Invalid dashboard service account JSON"):
                load_dashboard()

    def test_13_plus_250_are_distinct_even_with_overlapping_case_and_email_ids(self):
        service = MultiSheets()
        before = deepcopy({name: book.tabs for name, book in service.books.items()})
        result = self.load(service)
        self.assertEqual(result.source_counts, {"Live": 13, "Synthetic demo": 250})
        self.assertEqual(result.metrics["Unique cases"], 263)
        self.assertEqual(category_counts(result.cases)["All"], 263)
        self.assertEqual(len({case_key(row) for row in result.cases}), 263)
        self.assertEqual(sum(team_case_counts(result.cases).values()), 263)
        self.assertEqual(sum(result.team_counts.values()), 263)
        self.assertEqual(status_counts(result.cases)["Routing"]["Routed"], 263)
        matching = [row for row in result.cases if row["Case ID"] == "CASE-0"]
        self.assertEqual({row["Source"] for row in matching}, {"Live", "Synthetic demo"})
        self.assertEqual({row["Draft Resolution Plan"] for row in matching}, {"Live draft 0", "Synthetic draft 0"})
        self.assertEqual({name: book.tabs for name, book in service.books.items()}, before)
        self.assertTrue(all(not book.writes for book in service.books.values()))

    def test_synthetic_cases_never_enter_time_to_route(self):
        result = self.load(MultiSheets())
        self.assertEqual(len(time_to_route(result.cases)), 13)
        self.assertTrue(all(row["Minutes to route"] == 1 for row in time_to_route(result.cases)))
        demos = [row for row in result.cases if row["Source"] == "Synthetic demo"]
        self.assertEqual(time_to_route(demos), [])
        self.assertEqual(len(filter_complaints(result.cases, search="Synthetic sample")), 250)
        self.assertEqual(len(filter_case_scope(result.cases, date(2026, 12, 1), date(2026, 12, 1))), 263)

    def test_activity_keys_do_not_collide_across_workbooks(self):
        result = self.load(MultiSheets())
        events = recent_activity(result.cases, limit=1000)
        self.assertEqual(len(events), 526)
        self.assertEqual(len({event["key"] for event in events}), 526)
        self.assertTrue(any(event["Source"] == "Synthetic demo" for event in events))

    def test_demo_failure_is_not_silently_counted_as_empty(self):
        service = MultiSheets()
        del service.books["demo"].tabs["Complaint Summary"]
        with self.assertRaisesRegex(Exception, "Synthetic demo workbook"):
            self.load(service)

    def test_worker_spreadsheet_setting_is_independent(self):
        from complaint_router.sheets_auth import spreadsheet_id
        with patch.dict("os.environ", {"GOOGLE_SHEETS_SPREADSHEET_ID": "live", "DEMO_GOOGLE_SHEETS_SPREADSHEET_ID": "demo"}), \
             patch("dotenv.load_dotenv"):
            self.assertEqual(spreadsheet_id(), "live")

    def test_clearing_filters_shows_263_and_demo_selection_is_read_only(self):
        from streamlit.testing.v1 import AppTest
        service = MultiSheets()
        snapshot = self.load(service)
        with patch("complaint_router.dashboard.load_dashboard", return_value=snapshot), \
             patch("groq.Groq", side_effect=AssertionError("no models")), \
             patch("complaint_router.gmail_sender.connect", side_effect=AssertionError("no sending")):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=20)
            self.assertFalse(app.exception)
            self.assertEqual(app.button(key="choose_total").label, "Total complaints: 263")
            self.assertIn("Showing 263 of 263 complaints", " ".join(row.value for row in app.markdown))
            self.assertIn("Synthetic demo", " ".join(row.value for row in app.caption))
            self.assertEqual(app.tabs[1].metric[0].value, "1.00 min")
            demo = next(row for row in snapshot.cases if row["Source"] == "Synthetic demo" and row["Case ID"] == "CASE-0")
            app.text_input(key="complaint_search").input("CASE-0").run()
            app.button(key="open_" + case_key(demo)).click().run()
            self.assertIn("Synthetic draft 0", [row.value for row in app.text])
            self.assertNotIn("Live draft 0", [row.value for row in app.text])
            app.selectbox(key="complaint_category").select("Loan").run()
            app.text_input(key="complaint_search").input("no-such-case").run()
            app.date_input(key="complaint_dates").set_value((date(2020, 1, 1), date(2020, 1, 1))).run()
            app.button(key="clear_filters").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.button(key="choose_total").label, "Total complaints: 263")
            self.assertEqual(app.text_input(key="complaint_search").value, "")
            self.assertEqual(app.selectbox(key="complaint_category").value, "All")
            self.assertIn("Showing 263 of 263 complaints", " ".join(row.value for row in app.markdown))
            app.button(key="refresh").click().run()
            self.assertEqual(app.button(key="choose_total").label, "Total complaints: 263")
        self.assertTrue(all(not book.writes for book in service.books.values()))
