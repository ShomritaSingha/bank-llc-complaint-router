"""Deterministic acceptance fixtures, not evidence of real model behavior."""

import json

from complaint_router.intake import Email


def demo_emails() -> list[Email]:
    fixtures = [
        ("A", "card", "My credit card payment from Monday hasn’t posted."),
        ("B", "loan", "My personal loan installment was deducted twice."),
        ("C", "card", "Here’s the receipt for Monday’s card payment."),
        ("D", "device", "Finish setting up your Mac."),
        ("E", "hours", "What time does customer service open?"),
        ("F", "new-thread", "Any update?"),
    ]
    return [Email(f"demo-{letter}", thread,
                  "notifications@example.invalid" if letter == "D" else "customer@example.invalid",
                  1736164800000 + index * 1000, subject, subject)
            for index, (letter, thread, subject) in enumerate(fixtures)]


class MockProvider:
    name = "MOCK (offline fictional fixtures; no Gmail or Groq calls)"
    model = "scripted acceptance scenario"

    def decide(self, email, candidates):
        # Intentional scripted responses: exercise real validation and linking,
        # without pretending these decisions were produced by a language model.
        answers = {
            "demo-A": ("NEW_COMPLAINT", None, "The customer reports an unposted Monday card payment."),
            "demo-B": ("NEW_COMPLAINT", None, "The customer reports a separate duplicate loan deduction."),
            "demo-C": ("FOLLOW_UP", "PREVIEW-001", "The receipt refers to the earlier Monday card payment."),
            "demo-D": ("UNRELATED", None, "Device setup is unrelated to Bank LLC customer service."),
            "demo-E": ("GENERAL_INQUIRY", None, "The customer asks opening hours without reporting a problem."),
            "demo-F": ("NEEDS_CLARIFICATION", None, "Both card and loan cases are candidates; no incident is identified."),
        }
        decision, case_id, reason = answers[email.message_id]
        return json.dumps({"decision": decision, "matched_case_id": case_id, "reason": reason})
