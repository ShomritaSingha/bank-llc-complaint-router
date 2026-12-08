"""Idempotent additive expansion. Existing identities, records and IDs survive."""

from copy import deepcopy
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile

from complaint_router.account_lookup import DATA_PATH, FIXTURE, validate_dataset, verify_ignored
from complaint_router.intake import ProcessingError

NEW_RECORD_IDS = {"CARD-TXN-106", "CARD-TXN-107", "BANK-FEE-104", "LOAN-DUE-104", "LOAN-PMT-105",
                  "LOAN-FEE-106", "LOAN-DUE-107", "LOAN-PMT-108", "LOAN-FEE-109"}


def expand_dataset(data):
    result = deepcopy(validate_dataset(data))
    template = validate_dataset(json.loads(FIXTURE.read_text()))
    if not any(row["customer_id"] == "DEMO-CUST-001" for row in result["customers"]):
        raise ProcessingError("Synthetic expansion requires DEMO-CUST-001; existing data was preserved.")
    refs = {"DEMO-ACCT-1003", "DEMO-LOAN-1004"}
    for account in template["accounts"]:
        if account["account_ref"] not in refs:
            continue
        current = next((row for row in result["accounts"] if row["account_ref"] == account["account_ref"]), None)
        if current and (current["customer_id"] != account["customer_id"] or current["product"] != account["product"]):
            raise ProcessingError("Synthetic account ID conflict; existing data was preserved.")
        if current is None:
            result["accounts"].append(deepcopy(account))
    def event(record):
        return tuple(record.get(name) for name in ("account_ref", "record_type", "date", "merchant", "status", "received_date", "posted_date", "fee_type", "currency")) + (
            Decimal(record["amount"]) if "amount" in record else None,)
    id_map = {}
    for record in template["records"]:
        if record["record_id"] not in NEW_RECORD_IDS:
            continue
        equivalent = next((row for row in result["records"] if event(row) == event(record)), None)
        if equivalent is not None:
            id_map[record["record_id"]] = equivalent["record_id"]
            continue
        if any(row["record_id"] == record["record_id"] for row in result["records"]):
            raise ProcessingError("Synthetic record ID conflict; existing data was preserved.")
        result["records"].append(deepcopy(record))
        id_map[record["record_id"]] = record["record_id"]
    return validate_dataset(result), id_map


def expand_local(path=DATA_PATH):
    verify_ignored(path)  # Before any local edit; never read or overwrite .env.
    before = path.read_bytes()
    data = json.loads(before)
    expanded, ids = expand_dataset(data)
    if expanded == data:
        return 0, ids
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".accounts-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            json.dump(expanded, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != before:
            raise ProcessingError("Synthetic data changed during expansion; retry with the current file.")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return len(expanded["records"]) - len(data["records"]), ids
