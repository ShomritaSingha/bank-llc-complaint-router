"""Read-only dashboard counts, saved-evidence status, and UI refresh tests."""

from copy import deepcopy
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from complaint_router.dashboard import (
    AWAITING, PENDING, REVIEW, ROUTED, UNCERTAIN, DashboardReadError,
    DashboardRefresh, build_dashboard, combine_dashboard_data, filter_cases, load_dashboard, read_dashboard, redact_addresses,
    category_counts, complaint_category, complaint_subject, filter_complaints,
    filter_case_scope, recent_activity, routing_label, status_counts, time_to_route,
)
from test_sheets import FakeSheets


def email(message_id="original", case_id="CASE-1", decision="NEW_COMPLAINT", received="2026-12-01T10:00:00Z"):
    return {"Gmail Message ID": message_id, "Thread ID": "fictional-thread", "Received Time": received,
            "Subject": "Fictional payment report", "Intake Decision": decision, "Linked Case ID": case_id,
            "Original Message": "Fictional full body must not reach the dashboard.", "Sender": "customer@example.invalid"}


def case(case_id="CASE-1", ids='["original"]'):
    return {"Case ID": case_id, "Product": "Credit card", "Issue Type": "Payment not posted",
            "Agent 2 Summary": "The customer reports an unposted card payment.", "Classified Message IDs": ids,
            "Evidence": "unposted card payment", "Evidence Message ID": "original",
            "Last Activity": "2026-12-01T10:00:00Z"}


def assignment(ids='["original"]', status="Routed", sent_id="fictional-sent-1", **extra):
    return {"Case ID": "CASE-1", "Classified Message IDs": ids, "Team": "Card Services", "Delivery Status": status,
            "Gmail Sent-Message ID": sent_id, "Sent Time": "2026-12-01T10:01:00Z", "Reason": "Fictional saved reason.",
            "Recipient": "teammate@example.invalid", **extra}


def fixtures():
    return [email()], [case()], [assignment()]


class ProjectionTests(unittest.TestCase):
    def test_combined_counts_exclude_synthetic_timing(self):
        live = build_dashboard(*fixtures(), workbook="live")
        demo_id = "CASE-DEMO-1"
        demo = build_dashboard(
            [email(case_id=demo_id)], [case(case_id=demo_id)],
            [{**assignment(), "Case ID": demo_id}], workbook="demo",
        )
        combined = combine_dashboard_data(live, demo)
        self.assertEqual(combined.metrics["Unique cases"], 2)
        self.assertEqual(combined.team_counts["Card Services"], 2)
        self.assertEqual([item["Source"] for item in combined.cases], ["Live", "Synthetic demo"])
        self.assertEqual([item["Case ID"] for item in time_to_route(combined.cases)], ["CASE-1"])

    def test_new_complaint_awaits_classification(self):
        data = build_dashboard([email()], [{"Case ID": "CASE-1"}], [])
        self.assertEqual(data.cases[0]["Status"], AWAITING)
        self.assertEqual(data.metrics["Emails logged"], 1)
        self.assertEqual(data.metrics["Unique cases"], 1)
        self.assertEqual(data.metrics["Cases with confirmed assignment"], 0)
        self.assertEqual(data.team_counts, {"Card Services": 0, "Loan Servicing": 0, "Banking Services": 0})

    def test_classified_unsent_is_pending(self):
        data = build_dashboard([email()], [case()], [])
        self.assertEqual(data.cases[0]["Status"], PENDING)

    def test_confirmed_assignment_is_routed(self):
        data = build_dashboard(*fixtures())
        self.assertEqual(data.cases[0]["Status"], ROUTED)
        self.assertEqual(data.metrics["Cases with confirmed assignment"], 1)
        self.assertEqual(data.team_counts["Card Services"], 1)
        self.assertEqual(data.team_counts["Loan Servicing"], 0)

    def test_followup_keeps_old_delivery_but_current_version_awaits_classification(self):
        logs, summaries, history = fixtures()
        logs.append(email("receipt", decision="FOLLOW_UP", received="2026-12-02T11:00:00Z"))
        data = build_dashboard(logs, summaries, history)
        self.assertEqual(data.cases[0]["Status"], AWAITING)
        self.assertEqual(data.metrics["Follow-ups"], 1)
        self.assertEqual(data.metrics["Cases with confirmed assignment"], 1)
        self.assertEqual(len(data.cases[0]["emails"]), 2)
        self.assertEqual(len(data.cases[0]["assignments"]), 1)
        self.assertEqual(data.cases[0]["Latest activity"], "2026-12-02T11:00:00+00:00")

    def test_classified_followup_pending_then_update_does_not_double_count(self):
        logs, summaries, history = fixtures()
        logs.append(email("receipt", decision="FOLLOW_UP", received="2026-12-02T11:00:00Z"))
        summaries[0]["Classified Message IDs"] = '["receipt", "original"]'
        self.assertEqual(build_dashboard(logs, summaries, history).cases[0]["Status"], PENDING)
        history.append(assignment('["original", "receipt"]', sent_id="fictional-sent-2", **{"Sent Time": "2026-12-02T11:01:00Z"}))
        data = build_dashboard(logs, summaries, history)
        self.assertEqual(data.cases[0]["Status"], ROUTED)
        self.assertEqual(data.metrics["Cases with confirmed assignment"], 1)
        self.assertEqual(data.team_counts["Card Services"], 1)

    def test_missing_sent_id_is_not_confirmed(self):
        data = build_dashboard([email()], [case()], [assignment(sent_id="")])
        self.assertEqual(data.metrics["Cases with confirmed assignment"], 0)
        self.assertEqual(data.cases[0]["Status"], REVIEW)

    def test_recorded_uncertainty_and_reason_are_displayed(self):
        for status, expected in (("Sending", UNCERTAIN), ("Needs review", REVIEW)):
            data = build_dashboard([email()], [case()], [assignment(status=status, sent_id="", Reason="Sent lookup remains uncertain.")])
            self.assertEqual(data.cases[0]["Status"], expected)
            self.assertEqual(data.cases[0]["Reason"], "Sent lookup remains uncertain.")

    def test_exact_case_ids_not_sender_or_thread(self):
        logs = [email(), email("other-message", "CASE-2")]
        data = build_dashboard(logs, [case(), case("CASE-2", '["other-message"]')], [assignment()])
        self.assertEqual([row["Status"] for row in data.cases], [ROUTED, PENDING])
        self.assertEqual([len(row["emails"]) for row in data.cases], [1, 1])

    def test_filters_team_status_case_id(self):
        data = build_dashboard(*fixtures())
        self.assertEqual(len(filter_cases(data.cases, "Card Services", ROUTED, "case-1")), 1)
        self.assertEqual(filter_cases(data.cases, "Loan Servicing"), [])

    def test_empty_initialized_data_is_success_not_a_read_error(self):
        data = build_dashboard([], [], [])
        self.assertEqual(sum(data.metrics.values()), 0)
        self.assertEqual(data.last_activity, "")

    def test_cross_case_or_unknown_classified_ids_require_review(self):
        for ids in ('["not-linked"]', 'bad-json'):
            self.assertEqual(build_dashboard([email()], [case(ids=ids)], []).cases[0]["Status"], REVIEW)

    def test_personal_addresses_redacted(self):
        self.assertEqual(redact_addresses("Contact customer@example.invalid about this report."),
                         "Contact [address hidden] about this report.")

    def test_category_counts_distinct_ids_and_subject_search(self):
        logs = [email(), email("receipt", decision="FOLLOW_UP", received="2026-12-02T11:00:00Z"),
                email("loan-email", "CASE-2")]
        logs[1]["Subject"] = "Receipt for Monday"
        second = {**case("CASE-2", '["loan-email"]'), "Product": "Personal loan"}
        data = build_dashboard(logs, [case(), second], [])
        self.assertEqual(category_counts(data.cases + [data.cases[0]]), {"All": 2, "Credit Card": 1, "Loan": 1, "Banking": 0})
        self.assertEqual(complaint_subject(data.cases[0]), "Fictional payment report")
        self.assertEqual(complaint_category(data.cases[1]), "Loan")
        self.assertEqual([row["Case ID"] for row in filter_complaints(data.cases, search="receipt")], ["CASE-1"])
        self.assertEqual(filter_complaints(data.cases, "Loan", "CASE-1"), [])


def fake_workbook():
    api = FakeSheets()
    for number, (title, records) in enumerate(zip((" email LOG ", "Complaint Summary", "Assignments"), fixtures()), 1):
        headers = list(records[0])
        api.tabs[title] = {"properties": {"title": title, "sheetId": number,
            "gridProperties": {"rowCount": 1000, "columnCount": 26}},
            "rows": [headers, *[[record.get(header, "") for header in headers] for record in records]]}
    return api


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        from streamlit import cache_resource

        cache_resource.clear()
        self.addCleanup(cache_resource.clear)

    def test_dashboard_batches_tab_reads(self):
        api = fake_workbook()
        with patch.object(api, "get", wraps=api.get) as metadata, \
             patch.object(api, "batchGet", wraps=api.batchGet) as batch:
            read_dashboard(api, "live")
        self.assertEqual(metadata.call_count, 1)
        self.assertEqual(batch.call_count, 1)
        self.assertEqual(len(batch.call_args.kwargs["ranges"]), 3)
        self.assertEqual(api.writes, [])

    def test_shared_refresh_backs_off_on_429_and_recovers(self):
        error = OSError("private response")
        error.resp = Mock(status=429)
        saved, recovered = object(), object()
        loader = Mock(side_effect=[saved, error, error, recovered])
        refresh = DashboardRefresh()
        with patch("complaint_router.dashboard.monotonic", return_value=100) as now:
            self.assertEqual(refresh.read(loader), (saved, ""))
            now.return_value = 160
            data, warning = refresh.read(loader)
            self.assertIs(data, saved)
            self.assertIn("HTTP 429", warning)
            self.assertNotIn("private response", warning)
            now.return_value = 219
            self.assertEqual(refresh.read(loader), (saved, warning))
            self.assertEqual(loader.call_count, 2)
            now.return_value = 220
            self.assertIn("120 seconds", refresh.read(loader)[1])
            now.return_value = 339
            self.assertIs(refresh.read(loader)[0], saved)
            self.assertEqual(loader.call_count, 3)
            now.return_value = 340
            self.assertEqual(refresh.read(loader), (recovered, ""))

    def test_refresh_reads_only_and_discards_body_and_personal_columns(self):
        api = fake_workbook()
        before = deepcopy(api.tabs)
        with patch("groq.Groq", side_effect=AssertionError("dashboard must not initialize Groq")), \
             patch("complaint_router.gmail_sender.connect", side_effect=AssertionError("no Gmail authorization")), \
             patch("complaint_router.worker.worker_command", side_effect=AssertionError("no worker")), \
             patch("complaint_router.sheets_store.SheetsStore.recover", side_effect=AssertionError("no recovery writes")):
            first = read_dashboard(api, "fictional-dashboard-workbook")
            second = read_dashboard(api, "fictional-dashboard-workbook")
        self.assertEqual(first.metrics, second.metrics)
        self.assertEqual(api.tabs, before)
        self.assertEqual(api.writes, [])
        self.assertNotIn("Original Message", first.cases[0]["emails"][0])
        self.assertNotIn("Sender", first.cases[0]["emails"][0])
        self.assertNotIn("Recipient", first.cases[0]["assignments"][0])

    def test_existing_read_authorization_never_persists_or_prompts(self):
        with patch("complaint_router.sheets_auth.spreadsheet_id", return_value="fictional-workbook"), \
             patch("complaint_router.sheets_auth.connect", return_value=fake_workbook()) as connect:
            load_dashboard()
        connect.assert_called_once_with(persist_token=False, allow_authorization=False)

    def test_missing_assignments_is_empty_history_without_creating_tab(self):
        api = fake_workbook()
        del api.tabs["Assignments"]
        data = read_dashboard(api, "fictional-workbook")
        self.assertTrue(data.missing_assignments)
        self.assertEqual(data.cases[0]["Status"], PENDING)
        self.assertEqual(api.writes, [])

    def test_read_error_and_missing_schema_do_not_return_zero_metrics(self):
        api = Mock()
        api.spreadsheets.return_value.get.side_effect = OSError("fictional API failure")
        with self.assertRaises(OSError):
            read_dashboard(api, "fictional-workbook")
        with self.assertRaises(DashboardReadError):
            read_dashboard(FakeSheets(), "fictional-uninitialized-workbook")

    def test_duplicate_case_ids_are_data_error(self):
        with self.assertRaises(DashboardReadError):
            build_dashboard([email()], [case(), case()], [])

    def test_app_refresh_and_filter_have_no_effects_and_keep_last_good_data(self):
        from streamlit.testing.v1 import AppTest

        api = fake_workbook()
        loader = Mock(side_effect=lambda: read_dashboard(api, "fictional-dashboard-workbook"))
        with patch("complaint_router.dashboard.load_dashboard", loader), \
             patch("complaint_router.dashboard.monotonic", return_value=100) as now, \
             patch("complaint_router.gmail_sender.connect", side_effect=AssertionError("no send auth")), \
             patch("groq.Groq", side_effect=AssertionError("no Groq")):
            path = str(Path(__file__).resolve().parents[1] / "app.py")
            app = AppTest.from_file(path).run(timeout=20)
            other_session = AppTest.from_file(path).run(timeout=20)
            self.assertFalse(app.exception)
            self.assertEqual(len(app.tabs[0].metric), 7)
            self.assertEqual(len(other_session.tabs[0].metric), 7)
            self.assertNotIn("Running", " ".join(element.value for element in app.caption))
            app.selectbox(key="routing_team").select("Loan Servicing").run()
            self.assertFalse(app.exception)
            app.selectbox(key="routing_team").select("All teams").run()
            app.button(key="refresh").click().run()
            self.assertEqual(loader.call_count, 1)
            now.return_value = 160
            app.run()
            self.assertEqual(loader.call_count, 2)
            prior = next(element.value for element in app.caption if "Last successful data refresh" in element.value)
            loader.side_effect = OSError("fictional private API response")
            now.return_value = 220
            app.button(key="refresh").click().run()
            self.assertTrue(app.warning)
            self.assertIn(prior, [element.value for element in app.caption])
            self.assertNotIn("fictional private API response", app.warning[0].value)
        self.assertEqual(api.writes, [])

    def test_queue_pages_combined_data_and_opens_saved_resolution(self):
        from streamlit.testing.v1 import AppTest

        api = fake_workbook()
        summary = api.tabs["Complaint Summary"]["rows"]
        summary[0].extend(["Draft Resolution Plan", "Assessed Message IDs", "Lookup Status", "Cited Record IDs",
                           "Severity", "Potential Compliance Risk", "Review Required", "Triage Reason"])
        summary[1].extend(["Actions the team can take now:\n- Check the ledger.\n\nWhat to verify:\n- Posting date.",
                           '["original"]', "Matched", "CARD-TXN-101", "High", "Medium", "Yes", "Review the reported loss."])
        live = read_dashboard(api, "live")
        demo = build_dashboard([], [case(f"DEMO-{index:03}") for index in range(250)], [], "demo")
        data = combine_dashboard_data(live, demo)
        with patch("complaint_router.dashboard.load_dashboard", return_value=data):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=20)
            self.assertFalse(app.exception)
            self.assertIn("Showing 251 of 251 complaints", " ".join(element.value for element in app.markdown))
            queue_buttons = lambda: [button for button in app.button if (button.key or "").startswith("open_")]
            self.assertEqual(len(queue_buttons()), 5)
            next(button for button in app.button if button.label == "Next").click().run()
            self.assertEqual(app.number_input(key="queue_page").value, 2)
            app.number_input(key="queue_page").set_value(51).run()
            self.assertEqual(len(queue_buttons()), 1)
            self.assertIn("Rows 251–251", " ".join(element.value for element in app.markdown))
            app.selectbox(key="source_filter").select("Live").run()
            self.assertIn("Showing 1 of 251 complaints", " ".join(element.value for element in app.markdown))
            app.button(key="open_CASE-1").click().run()
            self.assertFalse(app.exception)
            markdown = " ".join(element.value for element in app.markdown)
            self.assertIn("Suggested next action", markdown)
            self.assertIn("Severity <b>High</b>", markdown)
            self.assertIn("Potential compliance risk <b>Medium</b>", markdown)
            self.assertIn("Review required <b>Yes</b>", markdown)
            self.assertEqual([tab.label for tab in app.tabs], ["Complaints", "Routing activity"])
            self.assertNotIn("Latest confirmed live assignment", [heading.value for heading in app.tabs[0].subheader])
            self.assertEqual(app.tabs[1].metric[0].value, "1.0 min")
            self.assertIn("Cited records: CARD-TXN-101", " ".join(element.value for element in app.text))
            app.selectbox(key="source_filter").select("All sources").run()
            self.assertEqual(app.number_input(key="queue_page").value, 1)
        self.assertEqual(api.writes, [])

    def test_app_initial_read_failure_does_not_show_zero_metrics(self):
        from streamlit.testing.v1 import AppTest

        with patch("complaint_router.dashboard.load_dashboard", side_effect=OSError("fictional unavailable Sheets")):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=20)
        self.assertFalse(app.exception)
        self.assertTrue(app.warning)
        self.assertEqual(len(app.metric), 0)
        self.assertNotIn("fictional unavailable Sheets", app.warning[0].value)

    def test_cards_dropdown_search_and_refresh_preserve_state_without_side_effects(self):
        from streamlit.testing.v1 import AppTest

        api = fake_workbook()
        with patch("complaint_router.dashboard.load_dashboard", side_effect=lambda: read_dashboard(api, "fictional-workbook")), \
             patch("groq.Groq", side_effect=AssertionError("no Groq")), \
             patch("complaint_router.gmail_sender.connect", side_effect=AssertionError("no email")):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=20)
            self.assertFalse(app.exception)
            app.button(key="choose_banking").click().run()
            self.assertEqual(app.selectbox(key="complaint_category").value, "Banking")
            self.assertIn("Showing 0 of 1 complaints", " ".join(element.value for element in app.markdown))
            app.button(key="choose_credit").click().run()
            app.text_input(key="complaint_search").input("fictional payment").run()
            app.button(key="refresh").click().run()
            self.assertEqual(app.selectbox(key="complaint_category").value, "Credit Card")
            self.assertEqual(app.text_input(key="complaint_search").value, "fictional payment")
            self.assertIn("Showing 1 of 1 complaints", " ".join(element.value for element in app.markdown))
            app.button(key="open_CASE-1").click().run()
            self.assertIn("Receiving team: Card Services", " ".join(element.value for element in app.text))
            app.button(key="choose_total").click().run()
            self.assertEqual(app.selectbox(key="complaint_category").value, "All")
            self.assertFalse(app.exception)
        self.assertEqual(api.writes, [])

    def test_banking_classification_is_distinct_from_pending_team_delivery(self):
        from streamlit.testing.v1 import AppTest

        api = fake_workbook()
        rows = api.tabs['Complaint Summary']['rows']
        rows[1][rows[0].index('Product')] = 'Deposit account'
        del api.tabs['Assignments']
        with patch('complaint_router.dashboard.load_dashboard', side_effect=lambda: read_dashboard(api, 'fictional-workbook')):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py')).run(timeout=20)
            app.button(key='choose_banking').click().run()
            app.button(key='open_CASE-1').click().run()
        self.assertFalse(app.exception)
        details = ' '.join(element.value for element in app.text)
        self.assertIn('Classification: Banking · Receiving team: Banking Services', details)
        self.assertIn('Routing status: Pending routing', details)
        self.assertEqual(api.writes, [])

    def test_date_and_case_status_filters_persist_and_event_opens_case(self):
        from streamlit.testing.v1 import AppTest

        api = fake_workbook()
        rows = api.tabs['Complaint Summary']['rows']
        rows[0].append('Status')
        rows[1].append('Resolved')
        with patch('complaint_router.dashboard.load_dashboard', side_effect=lambda: read_dashboard(api, 'fictional-workbook')), \
             patch('groq.Groq', side_effect=AssertionError('no Groq')), \
             patch('complaint_router.gmail_sender.connect', side_effect=AssertionError('no send')):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py')).run(timeout=20)
            app.selectbox(key='case_status_filter').select('Open').run()
            self.assertEqual(app.button(key='choose_total').label, 'Total complaints: 0')
            app.selectbox(key='case_status_filter').select('Resolved').run()
            app.date_input(key='complaint_dates').set_value((date(2026, 12, 1), date(2026, 12, 1))).run()
            self.assertEqual(app.button(key='choose_total').label, 'Total complaints: 1')
            app.button(key='refresh').click().run()
            self.assertEqual(app.selectbox(key='case_status_filter').value, 'Resolved')
            self.assertEqual(app.date_input(key='complaint_dates').value, (date(2026, 12, 1), date(2026, 12, 1)))
            app.button(key='activity_sent:fictional-sent-1').click().run()
            self.assertEqual(app.session_state['selected_case'], 'CASE-1')
            self.assertFalse(app.exception)
        self.assertEqual(api.writes, [])


class DashboardAnalyticsTests(unittest.TestCase):
    def test_original_date_eastern_not_followup_date_and_dst(self):
        logs = [email(received='2026-07-05T03:30:00Z'), email('receipt', decision='FOLLOW_UP', received='2026-07-07T12:00:00Z')]
        data = build_dashboard(logs, [case()], [])
        self.assertEqual(len(filter_case_scope(data.cases, date(2026, 7, 4), date(2026, 7, 4))), 1)
        self.assertEqual(filter_case_scope(data.cases, date(2026, 7, 5), date(2026, 7, 7)), [])
        winter = build_dashboard([email(received='2026-12-02T04:30:00Z')], [case()], [])
        self.assertEqual(len(filter_case_scope(winter.cases, date(2026, 12, 1), date(2026, 12, 1))), 1)

    def test_case_status_and_distinct_strip_counts(self):
        logs = [email(), email('receipt', decision='FOLLOW_UP', received='2026-12-02T12:00:00Z'), email('other', 'CASE-2')]
        summaries = [case(), {**case('CASE-2', '["other"]'), 'Status': 'CLOSED'}]
        data = build_dashboard(logs, summaries, [assignment()])
        self.assertEqual(len(filter_case_scope(data.cases, case_status='Open')), 1)
        self.assertEqual(len(filter_case_scope(data.cases, case_status='Resolved')), 1)
        counts = status_counts(data.cases + [data.cases[0]])
        self.assertEqual(counts['Case status'], {'Open': 1, 'Resolved': 1})
        self.assertEqual(counts['Routing'], {'Awaiting routing': 2, 'Routed': 0, 'Needs review': 0})

    def test_followup_update_pending_before_and_after_classification(self):
        logs = [email(), email('receipt', decision='FOLLOW_UP', received='2026-12-02T12:00:00Z')]
        summary = case()
        data = build_dashboard(logs, [summary], [assignment()])
        self.assertEqual(routing_label(data.cases[0]), 'Update pending')
        summary['Classified Message IDs'] = '["original", "receipt"]'
        data = build_dashboard(logs, [summary], [assignment()])
        self.assertEqual(routing_label(data.cases[0]), 'Update pending')
        history = [assignment(), assignment('["original", "receipt"]', sent_id='update', **{'Sent Time': '2026-12-02T12:05:00Z'})]
        data = build_dashboard(logs, [summary], history)
        self.assertEqual(routing_label(data.cases[0]), 'Routed')
        self.assertEqual(len(data.cases[0]['assignments']), 2)

    def test_chart_uses_first_confirmation_not_update_and_respects_scope(self):
        logs = [email(), email('receipt', decision='FOLLOW_UP', received='2026-12-02T12:00:00Z')]
        history = [assignment(), assignment('["original", "receipt"]', sent_id='update', **{'Sent Time': '2026-12-02T12:05:00Z'})]
        data = build_dashboard(logs, [case(ids='["original", "receipt"]')], history)
        rows = time_to_route(data.cases)
        self.assertEqual(rows[0]['Minutes to route'], 1)
        self.assertEqual(time_to_route(filter_case_scope(data.cases, date(2026, 12, 2), date(2026, 12, 2))), [])
        self.assertEqual(time_to_route(build_dashboard([email()], [case()], [assignment(sent_id='')]).cases), [])
        bad = assignment(**{'Sent Time': '2026-12-01T09:00:00Z'})
        self.assertEqual(time_to_route(build_dashboard([email()], [case()], [bad]).cases), [])

    def test_feed_five_latest_saved_events_with_exact_case_and_team(self):
        logs = [email(str(i), decision='NEW_COMPLAINT' if i == 0 else 'FOLLOW_UP',
                      received=f'2026-12-01T10:0{i}:00Z') for i in range(7)]
        data = build_dashboard(logs, [case(ids='["0", "1", "2", "3", "4", "5", "6"]')], [])
        events = recent_activity(data.cases)
        self.assertEqual(len(events), 5)
        self.assertEqual(events[0]['key'], 'email:6')
        self.assertEqual(events[-1]['key'], 'email:2')
        self.assertTrue(all(event['Case ID'] == 'CASE-1' and event['Team'] == 'Card Services' for event in events))
