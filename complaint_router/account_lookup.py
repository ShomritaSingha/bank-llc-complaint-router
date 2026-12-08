"""Read-only synthetic ledger lookup. Sender identity is bound by Python."""

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import subprocess

from complaint_router.intake import ProcessingError

DATA_PATH = Path("config/synthetic/accounts.json")
FIXTURE = Path(__file__).with_name("fixtures") / "synthetic_accounts.json"
PRODUCTS = {"card_transactions": "Credit card", "card_shipments": "Credit card",
            "loan_payments": "Personal loan", "loan_fees": "Personal loan",
            "loan_payments_and_fees": "Personal loan", "deposit_fees": "Deposit account"}
FILTERS = {"account_ref", "merchant", "amount", "start_date", "end_date", "status"}
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def verify_ignored(path):
    ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", str(path)], capture_output=True)
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", str(path)], capture_output=True)
    if ignored.returncode != 0 or tracked.returncode != 1:
        raise ProcessingError("Synthetic local data must be Git-ignored and untracked before use.")


def validate_dataset(data):
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("dataset version")
    if any(not isinstance(data.get(name), list) for name in ("customers", "accounts", "records")):
        raise ValueError("dataset directories")
    owners, identities, accounts, records = set(), set(), {}, set()
    for customer in data["customers"]:
        if not isinstance(customer["customer_id"], str) or not customer["customer_id"].strip() or not isinstance(customer["senders"], list) or not isinstance(customer.get("verified_aliases", []), list):
            raise ValueError("invalid customer")
        if customer["customer_id"] in owners:
            raise ValueError("duplicate customer")
        owners.add(customer["customer_id"])
        for address in customer["senders"] + customer.get("verified_aliases", []):
            if not isinstance(address, str) or not EMAIL.fullmatch(address) or address.casefold() in identities:
                raise ValueError("ambiguous identity")
            identities.add(address.casefold())
    for account in data["accounts"]:
        if not isinstance(account["account_ref"], str) or not account["account_ref"].strip() or account["product"] not in PRODUCTS.values():
            raise ValueError("invalid account")
        if account["account_ref"] in accounts or account["customer_id"] not in owners:
            raise ValueError("invalid account")
        accounts[account["account_ref"]] = account
    for record in data["records"]:
        if not isinstance(record["record_id"], str) or not record["record_id"].strip() or record["record_type"] == "loan_payments_and_fees":
            raise ValueError("invalid record")
        for key in ("status", "merchant", "fee_type", "waiver_eligibility", "authorization", "decline_reason", "incident_id"):
            if (key == "status" or key in record) and (not isinstance(record.get(key), str) or not record[key].strip()):
                raise ValueError("invalid record text")
        if record["record_id"] in records or record["account_ref"] not in accounts:
            raise ValueError("invalid record")
        records.add(record["record_id"])
        if PRODUCTS.get(record["record_type"]) != record["product"] or record["product"] != accounts[record["account_ref"]]["product"]:
            raise ValueError("invalid product")
        for key in ("date", "received_date", "posted_date", "estimated_delivery"):
            if key in record:
                date.fromisoformat(record[key])
        if "amount" in record:
            if not isinstance(record["amount"], str) or not Decimal(record["amount"]).is_finite() or Decimal(record["amount"]) < 0 or record.get("currency") != "USD":
                raise ValueError("invalid amount")
    return data


def load_dataset():
    """A missing/invalid ledger is evidence unavailable, never an identity fallback."""
    try:
        verify_ignored(DATA_PATH)
        return validate_dataset(json.loads(DATA_PATH.read_text()))
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation, ProcessingError):
        return None


def seed_dataset(path=DATA_PATH, senders=None):
    verify_ignored(path)  # MUST precede mkdir, opening, or writing local mappings.
    if path.exists():
        raise ProcessingError("Local synthetic dataset already exists; edit it locally instead of overwriting it.")
    data = json.loads(FIXTURE.read_text())
    for customer in data["customers"]:
        if senders and customer["customer_id"] in senders:
            customer["senders"] = [senders[customer["customer_id"]]]
            customer["verified_aliases"] = []  # Aliases require explicit local verification.
    validate_dataset(data)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("x", encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(data, stream, indent=2)
        stream.write("\n")


def lookup_fingerprint(data, sender, emails):
    return hashlib.sha256(json.dumps({"lookup_policy_version": 3, "data": data, "sender": sender,
        "emails": emails}, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


class ReadOnlyLookup:
    def __init__(self, data, original_sender, complaint_text, product):
        self._data = deepcopy(data)
        self._product = product
        self._customer = None
        self._identity = "Unlisted sender"
        self._candidate = ""
        if data is None:
            return
        for customer in data["customers"]:
            if original_sender.casefold() in [value.casefold() for value in customer["senders"] + customer.get("verified_aliases", [])]:
                self._customer = customer["customer_id"]
                self._identity = "Verified demo mapping"
                return
        claimed = {address.casefold() for address in EMAIL.findall(complaint_text)}
        candidates = {customer["customer_id"] for customer in data["customers"]
                      if claimed.intersection(value.casefold() for value in customer["senders"] + customer.get("verified_aliases", []))}
        if candidates:
            self._identity = "Verification Required"
            self._candidate = next(iter(candidates)) if len(candidates) == 1 else ""

    def lookup(self, record_type, search):
        """No sender/customer argument exists; model filters cannot change identity."""
        result = {"identity_status": self._identity, "customer_id": self._customer or "",
                  "candidate_customer_id": self._candidate, "lookup_status": "No match",
                  "account_ref": "", "records": [], "reason": "No matching records in this sender's scope.",
                  "record_type": record_type if isinstance(record_type, str) else "invalid",
                  "lookup_request": {"record_type": record_type, "search": deepcopy(search)}}
        if self._data is None:
            return dict(result, lookup_status="Data unavailable", reason="Local synthetic data is missing or invalid; team verification required.")
        if not self._customer:
            return dict(result, lookup_status="Identity verification required" if self._candidate or self._identity == "Verification Required" else "No identity match",
                        reason="No ledger records released. Use the team's approved identity verification process before investigating an account.")
        if record_type not in PRODUCTS or PRODUCTS[record_type] != self._product or not isinstance(search, dict) or set(search) - FILTERS:
            return dict(result, lookup_status="Invalid search", reason="Unsupported search details; team review required.")
        try:
            # Omitted, null, and blank OPTIONAL filters all mean unspecified.
            # Identity keys are rejected above, never silently dropped.
            search = {key: value.strip() if isinstance(value, str) else value
                      for key, value in search.items() if value is not None}
            if isinstance(search.get("amount"), (int, float)) and not isinstance(search["amount"], bool):
                search["amount"] = str(search["amount"])
            search = {key: value for key, value in search.items() if value != ""}
            if any(not isinstance(value, str) or len(value) > 160 for value in search.values()):
                raise ValueError
            start = date.fromisoformat(search["start_date"]) if search.get("start_date") else None
            end = date.fromisoformat(search["end_date"]) if search.get("end_date") else None
            amount = Decimal(search["amount"]) if search.get("amount") else None
            if (amount is not None and (not amount.is_finite() or amount < 0)) or (start and end and start > end):
                raise ValueError
        except (ValueError, InvalidOperation):
            return dict(result, lookup_status="Invalid search", reason="Invalid dates or amount; team review required.")
        accounts = [account for account in self._data["accounts"] if account["customer_id"] == self._customer and account["product"] == self._product
                    and (not search.get("account_ref") or account["account_ref"] == search["account_ref"])]
        scoped_refs = {account["account_ref"] for account in accounts}
        kinds = {"loan_payments", "loan_fees"} if record_type == "loan_payments_and_fees" else {record_type}
        matches = []
        for record in self._data["records"]:
            if record["account_ref"] not in scoped_refs or record["record_type"] not in kinds:
                continue
            if any(search.get(name) and record.get(name, "").casefold() != search[name].casefold() for name in ("merchant", "status")):
                continue
            if amount is not None and ("amount" not in record or Decimal(record["amount"]) != amount):
                continue
            dates = [date.fromisoformat(record[key]) for key in ("date", "received_date", "posted_date") if record.get(key)]
            if not any((not start or value >= start) and (not end or value <= end) for value in dates):
                continue
            matches.append(record)
        matched_accounts = {record["account_ref"] for record in matches}
        # Decide ambiguity AFTER sender scoping and relevant-record filtering.
        # Owning a second card does not imply a second matching shipment.
        if len(matched_accounts) > 1:
            return dict(result, lookup_status="Ambiguous account", reason="Matching records reference multiple accounts. Use the team's approved verification process. No records released.")
        if not matches:
            return result
        # One account can contain several unrelated incidents. Identical posted
        # charges are a coherent possible-duplicate set; other events stay apart.
        def incident(record):
            if record.get("incident_id"):
                return (record["account_ref"], record["incident_id"])
            if record_type == "card_transactions":
                return (record["account_ref"], record["date"], record.get("merchant", "").casefold(),
                        Decimal(record["amount"]), record["status"].casefold())
            if record_type == "deposit_fees":
                return (record["account_ref"], record["date"], record.get("fee_type", ""), record.get("amount"))
            return (record["account_ref"],)  # Legacy single-cycle loan and shipment records.
        incidents = {incident(record) for record in matches}
        if len(incidents) > 1:
            return dict(result, lookup_status="Ambiguous incident", reason="Multiple incidents match the supplied details. Use approved verification to identify the relevant incident. No records released.")
        if record_type == "loan_payments_and_fees" and all(record.get("incident_id") for record in matches):
            # A $25 fee filter can anchor one cycle; include only its explicitly
            # linked due/payment/fee records, even if their receipt dates differ.
            matches = [record for record in self._data["records"] if record["account_ref"] in scoped_refs
                       and record["record_type"] in kinds and incident(record) in incidents]
        return dict(result, lookup_status="Matched", account_ref=next(iter(matched_accounts)), records=deepcopy(matches),
                    reason="Synthetic records matched within the original sender's verified demo scope.")


def run_lookup(provider, source, tool):
    try:
        selection = json.loads(provider.choose_lookup(source))
        if not isinstance(selection, dict) or set(selection) != {"record_type", "search"}:
            raise ValueError
        return tool.lookup(selection["record_type"], selection["search"])
    except (ValueError, TypeError):
        return tool.lookup("invalid", {})


def lookup_guidance(result):
    notes = {
        "card_transactions": [],
        "card_shipments": ["A shipment estimate is not delivery confirmation.",
                           "Check dispatch and carrier tracking; confirm delivery or loss through approved records before proposing a remedy."],
        "loan_payments": ["Receipt and posting dates do not alone establish how a payment was applied; check the applicable records."],
        "loan_fees": ["A recorded fee does not establish whether it was valid; verify applicable terms and effective payment dates."],
        "loan_payments_and_fees": ["Payment receipt and posting dates do not alone establish which late-fee policy applied."],
        "deposit_fees": ["A posted fee does not establish waiver eligibility; verify applicable terms and records."],
    }.get(result.get("record_type"), [])
    records = result.get("records", [])
    if result.get("record_type") == "card_transactions":
        if any(row.get("status") == "Posted" for row in records):
            notes.append("A posted status supports that a charge posted; it does not establish cardholder authorization.")
        if any(row.get("status") == "Declined" for row in records):
            notes.append("A declined status supports that a purchase was declined; it does not establish the decline reason.")
        notes.append("No hold, refund, dispute, or other action is established unless an explicit record supports it.")
    if result.get("record_type") == "card_transactions" and len(records) >= 2 and all(row.get("status") == "Posted" for row in records):
        notes.append("Two posted charges support a possible duplicate, not a confirmed duplicate or refund.")
    return [*notes, "If identity or account confirmation is needed, use the team's approved verification process; do not request full account or card numbers by email."]


def evidence_text(result):
    lines = [f"Identity: {result['identity_status']}", f"Lookup: {result['lookup_status']}", result["reason"]]
    if result["customer_id"]:
        lines.append("Scoped demo customer: " + result["customer_id"])
    if result["candidate_customer_id"]:
        lines.append("Candidate demo customer (unverified): " + result["candidate_customer_id"])
    if result["account_ref"]:
        lines.append("Matched demo account: " + result["account_ref"])
    for record in result["records"]:
        lines.append(json.dumps(record, sort_keys=True))
    lines += lookup_guidance(result)
    return "\n".join(lines)
