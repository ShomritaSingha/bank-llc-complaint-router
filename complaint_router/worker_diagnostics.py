"""Worker diagnostics contain identifiers and trusted reasons, never provider text."""

from collections import Counter
import re

from complaint_router.intake import ProcessingError
from complaint_router.sheets_requests import SheetsRequestError


# Exact application messages only: exception strings can contain customer data,
# request URLs, credentials, or model output. Never echo an unknown message.
SAFE_REASONS = frozenset({
    "Only the original unlinked clarification row may be reconsidered.",
    "Intake review history is invalid; original data preserved.",
    "Saved Gmail message ID was not found; no changes made.",
    "Saved intake sender/account is missing; original data preserved.",
    "Saved intake timestamp is invalid; original data preserved.",
    "Saved intake changed during reconsideration; retry with current data.",
    "Agent 2 returned invalid triage fields; prior results retained.",
    "Agent 2 returned an invalid severity or risk label; prior results retained.",
    "Agent 2 must supply separate brief severity and risk rationales.",
    "Synthetic data changed during assessment; retry with current evidence.",
    "Agent 2 has no nonempty source excerpts for this case.",
    "Agent 2 returned missing or invalid excerpt selection fields.",
    "Agent 2 selected an invalid or out-of-case excerpt ID.",
    "Agent 3 returned an invalid resolution proposal; previous draft retained.",
    "Agent 3 requires an existing permanent case ID.",
    "Agent 3 requires classification of the latest linked messages.",
    "Case data changed during assessment; retry with current classification.",
    "A saved Agent 3 draft must match the latest classification before sending.",
    "Model returned empty or malformed JSON.",
    "Model output must contain exactly decision, matched_case_id, and reason.",
    "Model returned an invalid decision.",
    "Model must supply a brief, nonempty reason (up to 500 characters).",
    "FOLLOW_UP references a case outside this sender's supplied candidates.",
    "Only FOLLOW_UP may contain a matched case ID.",
    "Missing GROQ_API_KEY. Enter it locally in .env; see README.",
    "INTAKE_MODEL is empty. Set it in .env or remove it to use the default.",
    "Groq authentication failed. Check the key in your local .env.",
    "Groq rate limit reached. Wait and retry the preview later.",
    "Cannot reach Groq. Check your network and retry.",
    "Groq returned no final answer.",
    "Linked email account/sender does not match the case; review the workbook.",
    "Linked email has an invalid received timestamp.",
    "Case has no linked original complaint; classification was not changed.",
    "Agent 2 returned empty or malformed JSON.",
    "Agent 2 returned unexpected classification fields.",
    "Agent 2 returned an invalid or overlong classification field.",
    "Agent 2 returned an unsupported product label.",
    "Agent 2 evidence is not a verbatim quote from the cited linked email.",
    "Case data changed during classification; retry with current evidence.",
    "Saved case has no eligible intake event for Agent 2.",
    "Existing email row has incompatible account/decision; review it locally.",
    "Existing email references a missing or mismatched case; review workbook consistency.",
    "Email has no usable sender address.",
    "Agent 2 classification is incomplete.",
    "Missing or invalid permanent case ID.",
    "Unknown or unsupported product; no team was inferred.",
    "Classified Gmail message IDs are malformed.",
    "Case department conflicts with the product mapping.",
    "Team Directory has no unique matching team row.",
    "Team Directory must contain one valid bare email address.",
    "Assignment header contains a line break.",
    "Recorded assignment differs from current case/directory; no automatic reassignment.",
    "Routed record is missing Gmail delivery confirmation.",
    "Previous send requires Sent reconciliation; no automatic resend.",
    "Previous notifications are unresolved or the classified message set is not a follow-up extension.",
})


def safe_reason(error):
    if isinstance(error, SheetsRequestError):
        return str(error)
    if isinstance(error, ProcessingError) and str(error) in SAFE_REASONS:
        return str(error)
    status = getattr(getattr(error, "resp", None), "status", None)
    if isinstance(status, int) and 400 <= status <= 599:
        return f"Service request failed (HTTP {status}); check authorization, quota, and service access."
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return "Service connection or local I/O failed; retry after checking connectivity and local state."
    return "Provider, validation, or Sheets operation failed; retry required. Use standalone read-only checks."


class CycleCounts(Counter):
    def __init__(self):
        super().__init__(logged=0, classified=0, sent=0, errors=0, review=0, awaiting=0)
        self.diagnostics = []

    def report(self, stage, status, case_id=None, reason="", error=None):
        case = case_id if isinstance(case_id, str) and re.fullmatch(r"CASE-[A-Za-z0-9-]{1,80}", case_id) else "-"
        self.diagnostics.append((stage, status, case, safe_reason(error) if error is not None else reason))
