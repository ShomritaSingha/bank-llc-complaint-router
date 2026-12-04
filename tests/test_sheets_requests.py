"""Quota handling and cycle-scoped reads with fictional Sheets responses."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError
from httplib2 import Response

from complaint_router.sheets_requests import execute, SheetsRequestError
from complaint_router.sheets_store import SheetsStore, CASES
from complaint_router.worker_diagnostics import safe_reason
from test_sheets import FakeSheets


def quota_error(status=429, retry_after=None):
    headers = {"status": str(status)}
    if retry_after is not None:
        headers["retry-after"] = retry_after
    return HttpError(Response(headers), b'{"error":{"message":"fictional private request details"}}')


class SheetsRetryTests(unittest.TestCase):
    def test_429_then_success_and_bounded_exponential_backoff(self):
        request = Mock()
        request.execute.side_effect = [quota_error(), quota_error(), quota_error(), {"values": []}]
        sleep = Mock()
        self.assertEqual(execute(request, "spreadsheets.values.get", sleep=sleep, jitter=lambda: 0), {"values": []})
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4, 8])
        self.assertEqual(request.execute.call_count, 4)

    def test_exhaustion_reports_exact_operation_without_raw_payload(self):
        request = Mock()
        request.execute.side_effect = quota_error()
        sleep = Mock()
        with self.assertRaises(SheetsRequestError) as caught:
            execute(request, "spreadsheets.values.batchGet", sleep=sleep, jitter=lambda: 0)
        self.assertEqual(request.execute.call_count, 4)
        self.assertIn("Google Sheets API spreadsheets.values.batchGet", safe_reason(caught.exception))
        self.assertIn("HTTP 429", safe_reason(caught.exception))
        self.assertNotIn("private", safe_reason(caught.exception))

    def test_retry_after_is_respected_but_capped(self):
        for value, expected in (("10", 10), ("9999", 30), ("invalid", 2)):
            request = Mock()
            request.execute.side_effect = [quota_error(retry_after=value), {}]
            sleep = Mock()
            execute(request, "spreadsheets.get", sleep=sleep, jitter=lambda: 0)
            sleep.assert_called_once_with(expected)

    def test_no_retry_for_uncertain_write_or_other_http_error(self):
        for error in (TimeoutError("fictional lost write response"), quota_error(403), quota_error(503)):
            request = Mock()
            request.execute.side_effect = error
            sleep = Mock()
            with self.assertRaises(Exception):
                execute(request, "spreadsheets.batchUpdate", sleep=sleep)
            request.execute.assert_called_once()
            sleep.assert_not_called()


class SheetsReadSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = FakeSheets()
        self.store = SheetsStore(self.api, "fictional-read-cache", Path(self.temp.name))
        self.store.init()

    def test_repeated_snapshots_use_one_metadata_and_one_batch_read(self):
        with patch.object(self.api, "get", wraps=self.api.get) as get, \
             patch.object(self.api, "batchGet", wraps=self.api.batchGet) as batch:
            with self.store.read_session():
                first = self.store.snapshot()
                first[1][CASES][0][0] = "caller mutation"
                for _ in range(20):
                    self.assertEqual(self.store.snapshot()[1][CASES][0][0], "Case ID")
            self.assertEqual(get.call_count, 1)
            self.assertEqual(batch.call_count, 1)
            self.assertEqual(len(batch.call_args.kwargs["ranges"]), 2)

    def test_next_cycle_and_explicit_refresh_observe_external_changes(self):
        with self.store.read_session():
            self.store.snapshot()
            self.api.tabs[CASES]["rows"].append(["CASE-new", "fictional@example.invalid"])
            self.assertEqual(len(self.store.snapshot()[1][CASES]), 1)
            self.assertEqual(len(self.store.snapshot(refresh=True)[1][CASES]), 2)
        with self.store.read_session():
            self.assertEqual(len(self.store.snapshot()[1][CASES]), 2)

    def test_confirmed_writes_update_cache_without_more_reads(self):
        with patch.object(self.api, "get", wraps=self.api.get) as get, \
             patch.object(self.api, "batchGet", wraps=self.api.batchGet) as batch:
            with self.store.read_session():
                properties, data = self.store.snapshot()
                row = ["CASE-new", "fictional@example.invalid", "Fictional issue", "OPEN", "", "", ""]
                self.store.commit_edits([(CASES, 1, row)], properties, data)
                self.assertEqual(self.store.snapshot()[1][CASES][1], row)
            self.assertEqual((get.call_count, batch.call_count), (1, 1))

    def test_uncertain_write_invalidates_cache_and_preserves_recovery(self):
        with self.store.read_session():
            properties, data = self.store.snapshot()
            self.api.fail = "after"
            with self.assertRaises(TimeoutError):
                self.store.commit_edits([(CASES, 1, ["CASE-new"] + [""] * 6)], properties, data)
            self.assertTrue(self.store.pending.exists())
            self.assertEqual(len(self.store.snapshot()[1][CASES]), 2)
            self.store.recover()
            self.assertFalse(self.store.pending.exists())
            self.assertEqual(len(self.store.snapshot()[1][CASES]), 2)
