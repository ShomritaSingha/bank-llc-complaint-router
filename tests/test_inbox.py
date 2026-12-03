"""Credential-free Gmail API doubles; all messages and accounts are fictional."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from complaint_router import gmail_auth
from complaint_router.__main__ import main
from complaint_router.inbox import fetch_snapshot, run_checks


def message(number, subject=None):
    return {
        "id": f"fictional-{number}", "threadId": "same-fictional-thread",
        "internalDate": str(1735689600000 + number * 1000),
        "payload": {"headers": [
            {"name": "From", "value": "sender@example.invalid"},
            {"name": "Subject", "value": subject if subject is not None else f"Demo subject {number}"},
        ]},
    }


class FakeGmail:
    """Only the read methods used by Step 2 exist on this double."""

    def __init__(self, messages=(), total=None):
        self.data = {item["id"]: item for item in messages}
        self.total = len(self.data) if total is None else total
        self.calls = []
        self.failure = False

    def users(self):
        return self

    def labels(self):
        return self

    def messages(self):
        return self

    def getProfile(self, **kwargs):
        return Mock(execute=Mock(return_value={"emailAddress": "demo@example.invalid"}))

    def get(self, **kwargs):
        self.calls.append(("get", kwargs))
        if self.failure:
            return Mock(execute=Mock(side_effect=OSError("fictional API failure")))
        if kwargs["id"] == "INBOX":
            data = {"messagesTotal": self.total}
        else:
            data = self.data[kwargs["id"]]
        return Mock(execute=Mock(return_value=data))

    def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        # Deliberately oldest first and paginated: caller must sort metadata.
        ids = list(self.data)
        start = int(kwargs.get("pageToken") or 0)
        end = start + 6
        data = {"messages": [{"id": item} for item in ids[start:end]], "resultSizeEstimate": 999}
        if end < len(ids):
            data["nextPageToken"] = str(end)
        return Mock(execute=Mock(return_value=data))


class InboxTests(unittest.TestCase):
    def run_check(self, service, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run_checks(service, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def test_two_messages_same_sender_and_thread_remain_separate(self):
        service = FakeGmail([message(1, "First demo email"), message(2, "Second demo email")])
        code, out, err = self.run_check(service)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("Total inbox messages: 2", out)
        self.assertRegex(out, r"1\. \d{4}-\d{2}-\d{2}T.* — Second demo email")
        self.assertRegex(out, r"2\. \d{4}-\d{2}-\d{2}T.* — First demo email")
        self.assertLess(out.index("Second demo email"), out.index("First demo email"))
        for method, kwargs in service.calls:
            if method == "list":
                self.assertEqual(kwargs["labelIds"], ["INBOX"])
                self.assertNotIn("q", kwargs)
            elif kwargs["id"] != "INBOX":
                self.assertEqual(kwargs["format"], "metadata")
                self.assertEqual(kwargs["metadataHeaders"], ["Subject"])
                self.assertEqual(kwargs["fields"], "id,internalDate,payload/headers")

    def test_more_than_ten_messages_total_and_newest_ten(self):
        service = FakeGmail([message(n) for n in range(1, 14)], total=13)
        code, out, err = self.run_check(service)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Total inbox messages: 13", out)
        rows = [line for line in out.splitlines() if " — " in line]
        self.assertEqual(len(rows), 10)
        self.assertTrue(rows[0].endswith("Demo subject 13"))
        self.assertTrue(rows[-1].endswith("Demo subject 4"))
        self.assertEqual(len([call for call in service.calls if call[0] == "list"]), 3)

    def test_empty_inbox(self):
        code, out, err = self.run_check(FakeGmail())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Total inbox messages: 0", out)
        self.assertIn("Inbox is empty.", out)

    def test_api_failure_is_not_empty_and_returns_failure(self):
        service = FakeGmail()
        service.failure = True
        code, out, err = self.run_check(service)
        self.assertEqual(code, 1)
        self.assertIn("Gmail check failed", err)
        self.assertNotIn("Total inbox messages: 0", out)
        self.assertNotIn("Inbox is empty.", out)

    def test_missing_total_is_failure_not_empty(self):
        service = FakeGmail()
        with patch.object(service, "get", return_value=Mock(execute=Mock(return_value={}))):
            code, out, err = self.run_check(service)
        self.assertEqual(code, 1)
        self.assertNotIn("Inbox is empty.", out)
        self.assertIn("Gmail check failed", err)

    def test_missing_and_encoded_subjects(self):
        missing = message(1)
        missing["payload"] = {}
        service = FakeGmail([missing, message(2, "=?utf-8?b?RGVtbyBjYWbDqQ==?=")])
        _, out, _ = self.run_check(service)
        self.assertIn("(No subject)", out)
        self.assertIn("Demo café", out)

    def test_repeated_watch_poll_and_new_arrival(self):
        service = FakeGmail([message(1)])
        polls = 0

        def sleep(seconds):
            nonlocal polls
            self.assertEqual(seconds, 15)
            polls += 1
            if polls == 2:
                service.data["fictional-2"] = message(2)
                service.total = 2
            if polls == 3:
                raise KeyboardInterrupt

        code, out, err = self.run_check(service, watch=True, sleep=sleep)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.count("Demo subject 1"), 1)
        self.assertEqual(out.count("Demo subject 2"), 1)
        self.assertEqual(out.count("Check succeeded."), 3)
        self.assertIn("No new inbox messages.", out)
        self.assertIn("Total inbox messages: 2", out)
        self.assertIn("Stopped watching.", out)
        gets = [kwargs for method, kwargs in service.calls if method == "get" and kwargs["id"] != "INBOX"]
        self.assertEqual(len(gets), 2)

    def test_watch_failure_recovery_preserves_seen_ids(self):
        service = FakeGmail([message(1)])
        polls = 0

        def sleep(seconds):
            nonlocal polls
            polls += 1
            service.failure = polls == 1
            if polls == 3:
                raise KeyboardInterrupt

        code, out, err = self.run_check(service, watch=True, sleep=sleep)
        self.assertEqual(code, 0)
        self.assertIn("Gmail check failed", err)
        self.assertEqual(out.count("Demo subject 1"), 1)
        self.assertNotIn("Inbox is empty.", out)

    def test_watch_burst_over_ten_and_returning_id(self):
        service = FakeGmail([message(1)])
        polls = 0

        def sleep(seconds):
            nonlocal polls
            polls += 1
            if polls == 1:
                service.data = {item["id"]: item for item in [message(n) for n in range(1, 14)]}
                service.total = 13
            elif polls == 2:
                service.data.pop("fictional-1")
                service.total = 12
            elif polls == 3:
                service.data["fictional-1"] = message(1)
                service.total = 13
            else:
                raise KeyboardInterrupt

        code, out, err = self.run_check(service, watch=True, sleep=sleep)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("New inbox messages: 12", out)
        subjects = [line.split(" — ")[1] for line in out.splitlines() if " — " in line]
        self.assertEqual(len(subjects), 13)
        self.assertEqual(len(set(subjects)), 13)

    def test_inbox_changes_to_empty_during_check_is_failure(self):
        code, out, err = self.run_check(FakeGmail(total=2))
        self.assertEqual(code, 1)
        self.assertIn("Gmail check failed", err)
        self.assertNotIn("Inbox is empty.", out)

    def test_failed_metadata_does_not_update_cache(self):
        service = FakeGmail([message(1)])
        cache = {}
        service.data["fictional-1"].pop("internalDate")
        with self.assertRaises(KeyError):
            fetch_snapshot(service, cache)
        self.assertEqual(cache, {})


class AuthAndCliTests(unittest.TestCase):
    def test_actual_secret_paths_ignored_and_untracked(self):
        gmail_auth.verify_ignored()

    def test_ignore_guard_stops_before_oauth(self):
        with patch("complaint_router.gmail_auth.subprocess.run", return_value=Mock(returncode=0)):
            with self.assertRaises(gmail_auth.SetupError):
                gmail_auth.connect()

    def test_cli_prints_connected_account(self):
        out = io.StringIO()
        with patch("sys.argv", ["complaint_router", "check-inbox"]), redirect_stdout(out):
            with patch.object(gmail_auth, "connect", return_value=FakeGmail()):
                self.assertEqual(main(), 0)
        self.assertIn("Connected account: demo@example.invalid", out.getvalue())

    def test_authorization_failure_is_clear_and_nonzero(self):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.argv", ["complaint_router", "check-inbox"]), redirect_stdout(out), redirect_stderr(err):
            with patch.object(gmail_auth, "connect", side_effect=ValueError("not safe to display")):
                self.assertEqual(main(), 1)
        self.assertIn("Gmail authorization failed", err.getvalue())
        self.assertNotIn("not safe to display", err.getvalue())
        self.assertNotIn("Inbox is empty.", out.getvalue())

    def test_desktop_oauth_readonly_and_private_token(self):
        with tempfile.TemporaryDirectory() as directory:
            client = Path(directory) / "credentials.json"
            token = Path(directory) / "token.json"
            client.write_text('{"installed": {}}')
            credentials = Mock()
            credentials.granted_scopes = gmail_auth.SCOPES
            credentials.to_json.return_value = json.dumps({"scopes": gmail_auth.SCOPES})
            flow = Mock()
            flow.run_local_server.return_value = credentials
            with patch.object(gmail_auth, "CREDENTIALS", client), patch.object(gmail_auth, "TOKEN", token), \
                 patch.object(gmail_auth, "verify_ignored") as guard, \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file", return_value=flow) as factory, \
                 patch("google_auth_httplib2.AuthorizedHttp"), patch("googleapiclient.discovery.build"):
                gmail_auth.connect()
            guard.assert_called_once()
            factory.assert_called_once_with(str(client), gmail_auth.SCOPES)
            self.assertEqual(flow.run_local_server.call_args.kwargs["prompt"], "select_account consent")
            self.assertEqual(token.stat().st_mode & 0o777, 0o600)

    def test_cli_missing_credentials_exits_without_browser(self):
        with patch.object(gmail_auth, "CREDENTIALS", Path("config/gmail/absent-credentials.json")):
            with self.assertRaisesRegex(gmail_auth.SetupError, "Missing desktop OAuth client"):
                gmail_auth.connect()

    def test_cached_token_refresh_uses_no_browser(self):
        with tempfile.TemporaryDirectory() as directory:
            client = Path(directory) / "credentials.json"
            token = Path(directory) / "token.json"
            client.write_text('{"installed": {}}')
            token.write_text(json.dumps({"scopes": gmail_auth.SCOPES}))
            credentials = Mock(valid=False, expired=True, refresh_token="fictional-test-value")
            credentials.granted_scopes = gmail_auth.SCOPES
            credentials.to_json.return_value = json.dumps({"scopes": gmail_auth.SCOPES})
            with patch.object(gmail_auth, "CREDENTIALS", client), patch.object(gmail_auth, "TOKEN", token), \
                 patch.object(gmail_auth, "verify_ignored"), \
                 patch("google.oauth2.credentials.Credentials.from_authorized_user_info", return_value=credentials), \
                 patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file") as browser, \
                 patch("google_auth_httplib2.AuthorizedHttp"), patch("googleapiclient.discovery.build"):
                gmail_auth.connect()
            credentials.refresh.assert_called_once()
            browser.assert_not_called()

    def test_cached_broader_scopes_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            client = Path(directory) / "credentials.json"
            token = Path(directory) / "token.json"
            client.write_text('{"installed": {}}')
            token.write_text(json.dumps({"scopes": ["https://www.googleapis.com/auth/gmail.modify"]}))
            with patch.object(gmail_auth, "CREDENTIALS", client), patch.object(gmail_auth, "TOKEN", token), \
                 patch.object(gmail_auth, "verify_ignored"):
                with self.assertRaisesRegex(gmail_auth.SetupError, "different scopes"):
                    gmail_auth.connect()
