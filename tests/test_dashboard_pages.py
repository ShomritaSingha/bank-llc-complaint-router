"""Five-row pages, scoped selection, saved detail, routing-only timing and shared reads."""

from copy import deepcopy
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from complaint_router.dashboard import (DashboardRefresh, DashboardReadError, build_dashboard, combine_dashboards,
    read_dashboard, latest_live_route, time_to_route, case_key)
from test_dashboard import email, case, assignment, fake_workbook
from test_dashboard_sources import MultiSheets

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class SharedSnapshotTests(unittest.TestCase):
    def test_saved_detail_columns_are_read_without_loading_personal_columns(self):
        api = fake_workbook()
        rows = api.tabs["Complaint Summary"]["rows"]
        fields = {"Severity": "High", "Potential Compliance Risk": "Medium", "Review Required": "Yes",
                  "Triage Reason": "Customer-reported impact requires review.", "Draft Resolution Plan": "Verify records first.",
                  "Assessed Message IDs": '["original"]', "Cited Record IDs": '["CARD-TXN-107"]', "Lookup Status": "Matched"}
        rows[0].extend(fields)
        rows[1].extend(fields.values())
        result = read_dashboard(api, "live").cases[0]
        for name, value in fields.items():
            self.assertEqual(result[name], value)
        self.assertTrue(result["Plan current"])
        self.assertNotIn("Sender", result)
        self.assertNotIn("Original Message", result["emails"][0])
        self.assertEqual(api.writes, [])

    def test_multiple_readers_share_one_snapshot_until_next_minute(self):
        manager = DashboardRefresh()
        loader = Mock(return_value=object())
        with patch("complaint_router.dashboard.monotonic", return_value=100) as now:
            first = manager.read(loader)[0]
            self.assertIs(manager.read(loader)[0], first)
            loader.assert_called_once()
            now.return_value = 159
            manager.read(loader)
            loader.assert_called_once()
            now.return_value = 160
            manager.read(loader)
            self.assertEqual(loader.call_count, 2)

    def test_429_retains_snapshot_and_exponentially_backs_off_to_five_minutes(self):
        manager = DashboardRefresh()
        loader = Mock(return_value=object())
        with patch("complaint_router.dashboard.monotonic", return_value=100) as now:
            saved = manager.read(loader)[0]
            loader.side_effect = DashboardReadError("private response must not be printed", status=429)
            current = 160
            for delay in (60, 120, 240, 300, 300):
                now.return_value = current
                data, error = manager.read(loader)
                self.assertIs(data, saved)
                self.assertIn(f"{delay} seconds", error)
                self.assertNotIn("private response", error)
                calls = loader.call_count
                now.return_value = current + delay - 1
                manager.read(loader)
                self.assertEqual(loader.call_count, calls)
                current += delay
            loader.side_effect = None
            now.return_value = current
            self.assertEqual(manager.read(loader)[1], "")

    def test_each_workbook_uses_one_metadata_and_one_batch_request(self):
        service = MultiSheets()
        with patch.object(service, "get", wraps=service.get) as get, patch.object(service, "batchGet", wraps=service.batchGet) as batch:
            read_dashboard(service, "live")
            read_dashboard(service, "demo")
        self.assertEqual((get.call_count, batch.call_count), (2, 2))
        self.assertTrue(all("range" not in call.kwargs for call in get.call_args_list))
        self.assertTrue(all(len(call.kwargs["ranges"]) == 3 for call in batch.call_args_list))


class LatestRoutingTests(unittest.TestCase):
    def test_latest_first_live_send_excludes_followup_and_demo_and_preserves_saved_dates(self):
        logs = [email(), email("receipt", decision="FOLLOW_UP", received="2026-12-04T10:00:00Z"),
                email("newer-original", "CASE-2", received="2026-12-02T12:00:00Z")]
        summaries = [case(ids='["original","receipt"]'), case("CASE-2", '["newer-original"]')]
        history = [assignment(**{"Is Update": "no"}),
                   assignment('["original","receipt"]', sent_id="update", **{"Sent Time": "2026-12-05T10:00:00Z", "Is Update": "yes"}),
                   assignment('["newer-original"]', sent_id="second", **{"Case ID": "CASE-2", "Sent Time": "2026-12-02T12:05:00Z", "Is Update": "no"})]
        before = deepcopy(history)
        live = build_dashboard(logs, summaries, history, "live")
        demo = build_dashboard([email()], [case()], [assignment(**{"Sent Time": "2030-12-01T12:00:00Z"})], "demo")
        combined = combine_dashboards(live, demo)
        result = latest_live_route(combined.cases)
        self.assertEqual(result["Case ID"], "CASE-2")
        self.assertEqual(result["Sent Time"], "2026-12-02T12:05:00Z")
        self.assertEqual(result["Received Time"], "2026-12-02T12:00:00Z")
        self.assertEqual(result["Minutes to route"], 5)
        self.assertEqual(history, before)
        self.assertEqual(len(time_to_route(combined.cases)), 2)

    def test_update_only_or_invalid_first_send_has_no_timing(self):
        for row in (assignment(**{"Is Update": "yes"}), assignment(**{"Sent Time": "bad"}),
                    assignment(**{"Sent Time": "2026-12-01T09:00:00Z"})):
            self.assertIsNone(latest_live_route(build_dashboard(*([email()], [case()], [row])).cases))


class DashboardPageTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st
        st.cache_resource.clear()

    def snapshot(self):
        service = MultiSheets()
        return combine_dashboards(read_dashboard(service, "live"), read_dashboard(service, "demo"))

    def test_pages_never_exceed_five_and_filters_and_clear_reset(self):
        from streamlit.testing.v1 import AppTest
        with patch("complaint_router.dashboard.load_dashboard", return_value=self.snapshot()):
            app = AppTest.from_file(APP).run(timeout=20)
            buttons = lambda: [button for button in app.button if str(button.key).startswith("open_")]
            self.assertEqual(len(buttons()), 5)
            self.assertTrue(app.button(key="previous_page").disabled)
            self.assertIn("Page 1 of 53", [row.value for row in app.caption])
            app.button(key="next_page").click().run()
            self.assertEqual(app.session_state["queue_page"], 2)
            self.assertEqual(len(buttons()), 5)
            app.button(key="previous_page").click().run()
            self.assertEqual(app.session_state["queue_page"], 1)
            app.session_state["queue_page"] = 53
            app.run()
            self.assertEqual(len(buttons()), 3)
            self.assertTrue(app.button(key="next_page").disabled)
            app.text_input(key="complaint_search").input("CASE-0").run()
            self.assertEqual(app.session_state["queue_page"], 1)
            self.assertEqual(len(buttons()), 2)
            self.assertNotEqual(buttons()[0].key, buttons()[1].key)
            self.assertFalse(any(box.label == "Open case detail" for box in app.selectbox))
            app.button(key="clear_filters").click().run()
            self.assertEqual(app.session_state["queue_page"], 1)
            self.assertEqual(len(buttons()), 5)
            self.assertEqual(app.button(key="choose_total").label, "Total complaints: 263")
            app.selectbox(key="source_filter").select("Synthetic demo").run()
            app.button(key="next_page").click().run()
            app.selectbox(key="complaint_category").select("Loan").run()
            self.assertEqual(app.session_state["queue_page"], 1)
            self.assertFalse(app.exception)

    def test_scoped_click_details_redact_plan_and_history_is_collapsed(self):
        from streamlit.testing.v1 import AppTest
        snapshot = self.snapshot()
        selected = next(row for row in snapshot.cases if row.get("Source") == "Synthetic demo" and row["Case ID"] == "CASE-0")
        selected.update({"Severity": "High", "Potential Compliance Risk": "Medium", "Review Required": "Yes",
                         "Cited Record IDs": '["CARD-TXN-107"]',
                         "Draft Resolution Plan": "Actions the team can take now:\n- Ask customer@example.com through approved channels.\n\nWhat to verify:\n- Decline reason."})
        with patch("complaint_router.dashboard.load_dashboard", return_value=snapshot), \
             patch("groq.Groq", side_effect=AssertionError("no model")), \
             patch("complaint_router.gmail_sender.connect", side_effect=AssertionError("no Gmail")):
            app = AppTest.from_file(APP).run(timeout=20)
            app.text_input(key="complaint_search").input("CASE-0").run()
            app.button(key="open_" + case_key(selected)).click().run()
            details = " ".join(row.value for row in app.text)
            self.assertIn("Severity: High", details)
            self.assertIn("Potential Compliance Risk: Medium", details)
            self.assertIn("Review Required: Yes", details)
            self.assertIn("CARD-TXN-107", details)
            self.assertIn("[address hidden]", details)
            self.assertNotIn("customer@example.com", details)
            self.assertIn("Source: Synthetic demo", [row.value for row in app.caption])
            history = next(row for row in app.expander if row.label == "Evidence and assignment history")
            self.assertFalse(history.proto.expanded)
            self.assertEqual([tab.label for tab in app.tabs], ["Complaints", "Routing activity"])
            self.assertFalse(any("Time to Route" in row.value for row in app.tabs[0].caption))
            self.assertEqual(len(app.tabs[1].metric), 1)
            self.assertIn("Draft · Requires human review.", [row.value for row in app.caption])
            app.button(key="open_CASE-0").click().run()
            self.assertIn("Live draft 0", [row.value for row in app.text])
            self.assertNotIn("Ask [address hidden] through approved channels.", [row.value for row in app.text])
            self.assertFalse(app.exception)

    def test_two_sessions_and_refresh_clicks_share_one_loader_call(self):
        from streamlit.testing.v1 import AppTest
        loader = Mock(return_value=self.snapshot())
        with patch("complaint_router.dashboard.load_dashboard", loader), patch("complaint_router.dashboard.monotonic", return_value=100):
            first = AppTest.from_file(APP).run(timeout=20)
            second = AppTest.from_file(APP).run(timeout=20)
            second.button(key="refresh").click().run()
            self.assertFalse(first.exception)
            self.assertFalse(second.exception)
            loader.assert_called_once()
