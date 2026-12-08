"""Independent impact/risk flags; no legal conclusions or routing decisions."""

from complaint_router.intake import ProcessingError

TRIAGE_COLUMNS = ["Severity", "Potential Compliance Risk", "Triage Reason", "Review Required"]
LABELS = ("Low", "Medium", "High", "Unknown")
MODEL_FIELDS = {"severity", "potential_compliance_risk", "severity_reason", "risk_reason"}
RUBRIC = """Apply these rubrics INDEPENDENTLY, using only the linked customer reports:
Severity measures reported impact: Low = limited impact or routine service delay;
Medium = material disruption, loss of access, or meaningful financial impact;
High = reported active financial loss or serious harm;
Unknown = too little information to assess impact.
Potential compliance risk measures signals needing policy review:
Low = enough information to assess, with no clear risk signal;
Medium = a plausible concern needs verification;
High = a strong signal, such as a reported unauthorized transaction or improper
disclosure of account information;
Unknown = too little information to assess risk.
A routine delivery delay can be Low severity and Low risk. High risk does NOT
automatically imply High severity: assess impact separately. Never infer harm or
unauthorized activity from missing information. Write a short severity_reason and
risk_reason grounded in the linked excerpts, distinguishing customer-reported
facts from verified findings. These are triage flags, not compliance findings or
legal conclusions. Return exact labels Low, Medium, High, or Unknown. Python
computes Review Required; do not return or override that field."""


def review_required(severity, risk):
    return "Yes" if severity in ("High", "Unknown") or risk in ("High", "Unknown") else "No"


def triage_values(result):
    if not isinstance(result, dict) or set(result) != MODEL_FIELDS:
        raise ProcessingError("Agent 2 returned invalid triage fields; prior results retained.")
    severity, risk = result["severity"], result["potential_compliance_risk"]
    if severity not in LABELS or risk not in LABELS:
        raise ProcessingError("Agent 2 returned an invalid severity or risk label; prior results retained.")
    for name in ("severity_reason", "risk_reason"):
        if not isinstance(result[name], str) or not result[name].strip() or len(result[name]) > 500:
            raise ProcessingError("Agent 2 must supply separate brief severity and risk rationales.")
    reason = (f"Severity ({severity}): {result['severity_reason'].strip()}\n"
              f"Potential compliance risk ({risk}): {result['risk_reason'].strip()}\n"
              "Triage flags based on linked customer reports; not verified compliance findings.")
    return dict(zip(TRIAGE_COLUMNS, (severity, risk, reason, review_required(severity, risk))))


def valid_saved_triage(case):
    severity, risk = case.get("Severity"), case.get("Potential Compliance Risk")
    return (severity in LABELS and risk in LABELS and isinstance(case.get("Triage Reason"), str)
            and bool(case["Triage Reason"].strip()) and case.get("Review Required") == review_required(severity, risk))


def email_triage(case):
    """Older rows stay readable and conservative; never trust a model's No flag."""
    severity = case.get("Severity") if case.get("Severity") in LABELS else "Unknown"
    risk = case.get("Potential Compliance Risk") if case.get("Potential Compliance Risk") in LABELS else "Unknown"
    return dict(zip(TRIAGE_COLUMNS, (severity, risk,
        case.get("Triage Reason") or "Triage not yet recorded. Team review required; no verified compliance finding.",
        review_required(severity, risk))))
