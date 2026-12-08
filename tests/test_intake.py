"""Fictional, credential-free tests of Agent 1 orchestration and SDK wiring."""

import base64
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from complaint_router.intake import (
    AGENT_1_SYSTEM_PROMPT, Email, ProcessingError, run_preview, validate_decision,
)
from complaint_router.intake_command import run_intake
from complaint_router.intake_demo import MockProvider, demo_emails
from complaint_router.intake_gmail import extract_body, read_newest_emails
from complaint_router.intake_provider import DEFAULT_MODEL, GroqProvider


def answer(kind="NEW_COMPLAINT", matched=None, reason="The customer reports a separate incident."):
    return json.dumps({"decision": kind, "matched_case_id": matched, "reason": reason})


class PreviewTests(unittest.TestCase):
    def preview(self, emails, provider):
        output = io.StringIO()
        with redirect_stdout(output):
            result = run_preview(emails, provider)
        return result, output.getvalue()

    def test_acceptance_scenario_exact_totals_and_links(self):
        provider = MockProvider()
        provider.decide = Mock(wraps=provider.decide)
        result, out = self.preview(demo_emails(), provider)
        self.assertEqual((result.examined, len(result.cases), result.errors), (6, 2, 0))
        self.assertEqual(dict(result.counts), {"NEW_COMPLAINT": 2, "FOLLOW_UP": 1,
                         "UNRELATED": 1, "GENERAL_INQUIRY": 1, "NEEDS_CLARIFICATION": 1})
        self.assertEqual([case.case_id for case in result.cases], ["PREVIEW-001", "PREVIEW-002"])
        self.assertEqual([email.message_id for email in result.cases[0].emails], ["demo-A", "demo-C"])
        self.assertEqual([email.message_id for email in result.cases[1].emails], ["demo-B"])
        self.assertEqual(provider.decide.call_count, 6)
        self.assertEqual(provider.decide.call_args_list[3].args[1], [])  # Other sender.
        candidates_f = provider.decide.call_args_list[5].args[1]
        self.assertEqual(len(candidates_f), 2)
        self.assertEqual(len(candidates_f[0]["messages"]), 2)  # Updated with receipt.
        self.assertIn("MOCK", out)
        self.assertIn("reset on restart", out)
        self.assertIn("Emails examined: 6 | Distinct cases created: 2", out)

    def test_new_incident_in_old_thread_creates_separate_case(self):
        a = demo_emails()[0]
        other = replace(a, message_id="new-incident", received_ms=a.received_ms + 1,
                        body="Tuesday's card payment also has not posted; this is a separate payment.")
        provider = Mock(name="unused")
        provider.name, provider.model = "MOCK", "scripted"
        provider.decide.side_effect = [answer(), answer()]
        result, _ = self.preview([other, a], provider)
        self.assertEqual(len(result.cases), 2)
        self.assertEqual(result.cases[0].emails[0].thread_id, result.cases[1].emails[0].thread_id)
        self.assertEqual(provider.decide.call_args_list[0].args[0].message_id, a.message_id)

    def test_invalid_case_reference_is_error_and_never_mutates_state(self):
        provider = Mock(name="unused")
        provider.name, provider.model = "MOCK", "scripted"
        provider.decide.side_effect = [answer(), answer("FOLLOW_UP", "PREVIEW-999")]
        result, out = self.preview(demo_emails()[:2], provider)
        self.assertEqual((len(result.cases), result.errors), (1, 1))
        self.assertEqual(len(result.cases[0].emails), 1)
        self.assertEqual(result.counts["FOLLOW_UP"], 0)
        self.assertIn("PROCESSING_ERROR", out)

    def test_cross_sender_case_reference_rejected(self):
        a, b = demo_emails()[:2]
        b = replace(b, sender="another@example.invalid")
        provider = Mock(name="unused")
        provider.name, provider.model = "MOCK", "scripted"
        provider.decide.side_effect = [answer(), answer("FOLLOW_UP", "PREVIEW-001")]
        result, _ = self.preview([a, b], provider)
        self.assertEqual(provider.decide.call_args_list[1].args[1], [])
        self.assertEqual(result.errors, 1)

    def test_failed_provider_call_is_separate_and_next_email_continues(self):
        provider = Mock(name="unused")
        provider.name, provider.model = "MOCK", "scripted"
        provider.decide.side_effect = [RuntimeError("fictional secret response"), answer()]
        result, out = self.preview(demo_emails()[:2], provider)
        self.assertEqual((result.examined, len(result.cases), result.errors), (2, 1, 1))
        self.assertEqual(result.cases[0].case_id, "PREVIEW-001")
        self.assertNotIn("fictional secret response", out)

    def test_message_id_identity_and_state_reset(self):
        emails = demo_emails() + [demo_emails()[0]]
        first, _ = self.preview(emails, MockProvider())
        second, _ = self.preview(emails, MockProvider())
        self.assertEqual(first.examined, 6)
        self.assertEqual(second.cases[0].case_id, "PREVIEW-001")

    def test_bodies_not_routine_logs(self):
        email = replace(demo_emails()[0], body="FICTIONAL PRIVATE BODY SENTINEL")
        _, out = self.preview([email], MockProvider())
        self.assertNotIn(email.body, out)
        self.assertNotIn(AGENT_1_SYSTEM_PROMPT, out)

    def test_missing_sender_is_processing_error(self):
        result, _ = self.preview([replace(demo_emails()[0], sender="")], MockProvider())
        self.assertEqual((result.errors, len(result.cases)), (1, 0))


class ValidationTests(unittest.TestCase):
    def test_reject_empty_malformed_extra_wrong_fields_and_invalid_references(self):
        bad = [None, "", "not JSON", "```json\n{}\n```", "[]", "null", "{}",
               answer("OTHER"), answer("FOLLOW_UP", "PREVIEW-999"), answer("FOLLOW_UP"),
               answer("NEW_COMPLAINT", "PREVIEW-001"), answer(reason=""), answer(reason=42),
               answer(reason="x" * 501),
               '{"decision":"NEW_COMPLAINT","decision":"UNRELATED","matched_case_id":null,"reason":"Demo."}',
               json.dumps({"decision": "UNRELATED", "matched_case_id": None, "reason": "Demo.", "extra": True})]
        for content in bad:
            with self.subTest(content=content):
                with self.assertRaises(ProcessingError):
                    validate_decision(content, {"PREVIEW-001"})

    def test_accept_candidate_and_non_case_decisions(self):
        self.assertEqual(validate_decision(answer("FOLLOW_UP", "PREVIEW-001"), {"PREVIEW-001"})["decision"], "FOLLOW_UP")
        for kind in ("NEW_COMPLAINT", "GENERAL_INQUIRY", "UNRELATED", "NEEDS_CLARIFICATION"):
            self.assertEqual(validate_decision(answer(kind), set())["decision"], kind)


def part(text, kind="text/plain", **extra):
    return {"mimeType": kind, "body": {"data": base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")}, **extra}


class GmailBodyTests(unittest.TestCase):
    def test_plain_preferred_over_html_and_attachments_skipped(self):
        payload = {"mimeType": "multipart/mixed", "parts": [
            {"mimeType": "multipart/alternative", "parts": [part("Plain card report"), part("<p>HTML report</p>", "text/html")]},
            part("ATTACHED SECRET", filename="receipt.txt"),
            part("ATTACHED NO NAME", headers=[{"name": "Content-Disposition", "value": "attachment"}]),
            {"mimeType": "message/rfc822", "parts": [part("Attached email")]},
        ]}
        self.assertEqual(extract_body(payload), "Plain card report")

    def test_html_only_with_entities_and_hidden_content(self):
        payload = part("<head><title>Ignore</title></head><p>Loan &amp; card</p><script>ignore()</script><p>Deducted twice.</p>", "text/html")
        self.assertEqual(extract_body(payload), "Loan & card\nDeducted twice.")

    def test_declared_charset_and_empty_payload(self):
        payload = part("placeholder", headers=[{"name": "Content-Type", "value": "text/plain; charset=iso-8859-1"}])
        payload["body"]["data"] = base64.urlsafe_b64encode("café".encode("iso-8859-1")).decode()
        self.assertEqual(extract_body(payload), "café")
        self.assertEqual(extract_body({}), "")
        self.assertEqual(extract_body({"mimeType": "text/plain", "body": {"attachmentId": "fictional"}}), "")

    def test_select_newest_n_first_then_read_oldest_first(self):
        service = Mock()
        users = service.users.return_value
        users.labels.return_value.get.return_value.execute.return_value = {"messagesTotal": 12}
        messages = users.messages.return_value
        messages.list.return_value.execute.side_effect = [
            {"messages": [{"id": str(n)} for n in range(1, 7)], "nextPageToken": "next"},
            {"messages": [{"id": str(n)} for n in range(7, 13)]},
        ]

        def get(**kwargs):
            n = int(kwargs["id"])
            payload = part(f"Fictional body {n}", headers=[
                {"name": "From", "value": "Demo Customer <CUSTOMER@example.invalid>"},
                {"name": "Subject", "value": f"Fictional subject {n}"},
            ])
            return Mock(execute=Mock(return_value={"id": str(n), "threadId": "fictional-thread",
                        "internalDate": str(n * 1000), "payload": payload}))

        messages.get.side_effect = get
        emails = read_newest_emails(service, 3)
        self.assertEqual([email.message_id for email in emails], ["10", "11", "12"])
        self.assertEqual(emails[0].sender, "customer@example.invalid")
        self.assertEqual(emails[0].body, "Fictional body 10")
        full_calls = [call.kwargs for call in messages.get.call_args_list if call.kwargs["format"] == "full"]
        self.assertEqual([call["id"] for call in full_calls], ["10", "11", "12"])
        for call in messages.list.call_args_list:
            self.assertEqual(call.kwargs["labelIds"], ["INBOX"])
            self.assertNotIn("q", call.kwargs)
        users.messages.return_value.modify.assert_not_called()
        users.messages.return_value.send.assert_not_called()
        users.messages.return_value.attachments.assert_not_called()


class GroqTests(unittest.TestCase):
    def make_provider(self, client, **env):
        with patch.dict(os.environ, {"GROQ_API_KEY": "fictional-test-key", **env}, clear=True), \
             patch("dotenv.load_dotenv") as load, patch("groq.Groq", return_value=client):
            provider = GroqProvider()
        load.assert_called_once_with(dotenv_path=".env", override=False)
        return provider

    def test_sdk_parameters_prompt_separation_and_one_call(self):
        client = Mock()
        client.chat.completions.create.return_value.choices = [Mock(message=Mock(content=answer()))]
        provider = self.make_provider(client)
        self.assertEqual(provider.model, DEFAULT_MODEL)
        email = demo_emails()[0]
        self.assertEqual(provider.decide(email, []), answer())
        client.chat.completions.create.assert_called_once()
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual((kwargs["stream"], kwargs["reasoning_effort"], kwargs["max_completion_tokens"]), (False, "medium", 2048))
        self.assertEqual(kwargs["messages"][0], {"role": "system", "content": AGENT_1_SYSTEM_PROMPT})
        supplied = json.loads(kwargs["messages"][1]["content"])
        self.assertEqual(supplied["email"]["message_id"], email.message_id)
        self.assertEqual(supplied["candidate_cases"], [])

    def test_model_override(self):
        self.assertEqual(self.make_provider(Mock(), INTAKE_MODEL="fictional-model").model, "fictional-model")

    def test_missing_key_and_blank_model_fail_without_request(self):
        for env in ({}, {"GROQ_API_KEY": "fictional-test-key", "INTAKE_MODEL": " "}):
            with patch.dict(os.environ, env, clear=True), patch("dotenv.load_dotenv"), patch("groq.Groq") as factory:
                with self.assertRaises(ProcessingError):
                    GroqProvider()
                factory.assert_not_called()

    def test_auth_rate_limit_connection_and_provider_errors_are_safe(self):
        import groq
        import httpx

        request = httpx.Request("POST", "https://example.invalid")
        errors = [
            (groq.AuthenticationError("SECRET", response=httpx.Response(401, request=request), body=None), "authentication failed"),
            (groq.RateLimitError("SECRET", response=httpx.Response(429, request=request), body=None), "rate limit"),
            (groq.APIConnectionError(request=request), "Cannot reach Groq"),
            (groq.InternalServerError("SECRET", response=httpx.Response(500, request=request), body=None), "HTTP 500"),
        ]
        for error, text in errors:
            client = Mock()
            client.chat.completions.create.side_effect = error
            with self.assertRaisesRegex(ProcessingError, text) as raised:
                self.make_provider(client).decide(demo_emails()[0], [])
            self.assertNotIn("SECRET", str(raised.exception))


class IntakeCliTests(unittest.TestCase):
    def test_offline_command_without_credentials(self):
        env = {key: value for key, value in os.environ.items() if key not in ("GROQ_API_KEY", "INTAKE_MODEL")}
        result = subprocess.run([sys.executable, "-m", "complaint_router", "intake", "--demo"],
                                capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("MOCK", result.stdout)
        self.assertIn("Distinct cases created: 2", result.stdout)

    def test_live_failure_does_not_fall_back_to_mock_or_connect_gmail(self):
        out, err = io.StringIO(), io.StringIO()
        with patch("complaint_router.intake_provider.GroqProvider", side_effect=ProcessingError("Missing GROQ_API_KEY.")), \
             patch("complaint_router.gmail_auth.connect") as gmail, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(run_intake(demo=False), 1)
        gmail.assert_not_called()
        self.assertNotIn("MOCK", out.getvalue())
        self.assertIn("Missing GROQ_API_KEY", err.getvalue())

    def test_gmail_failure_is_nonzero_and_no_provider_request(self):
        provider = Mock(name="unused")
        with patch("complaint_router.intake_provider.GroqProvider", return_value=provider), \
             patch("complaint_router.gmail_auth.connect", side_effect=OSError("secret")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run_intake(demo=False), 1)
        provider.decide.assert_not_called()
        self.assertIn("Gmail intake read failed", err.getvalue())
        self.assertNotIn("secret", err.getvalue())

    def test_requires_mode_and_positive_limit(self):
        for args in (["intake"], ["intake", "--preview", "--limit", "0"], ["intake", "--demo", "--preview"]):
            result = subprocess.run([sys.executable, "-m", "complaint_router", *args], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)

    def test_env_ignored_but_example_publishable(self):
        self.assertEqual(subprocess.run(["git", "check-ignore", "--quiet", ".env"]).returncode, 0)
        self.assertEqual(subprocess.run(["git", "check-ignore", "--quiet", ".env.example"]).returncode, 1)
        self.assertEqual(Path(".env.example").read_text(), "GROQ_API_KEY=\nINTAKE_MODEL=openai/gpt-oss-120b\nGOOGLE_SHEETS_SPREADSHEET_ID=\nDEMO_GOOGLE_SHEETS_SPREADSHEET_ID=\nCLASSIFY_MODEL=\n")
