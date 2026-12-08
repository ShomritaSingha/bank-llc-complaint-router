# Same-sender live demo

All records and complaints below are fictional. Send from the already configured demo Gmail identity for DEMO-CUST-001. Tracked fixtures use card@example.com; private mappings remain only in ignored local configuration.

CARD-TXN-104 and CARD-TXN-105 already identify Demo Cafe and Demo Transit purchases. They were preserved. The approved new IDs are CARD-TXN-106 ($180 Electronics) and CARD-TXN-107 ($62 Pharmacy decline).

As of December 7, 2026, January 2027 has not occurred. The requested January loan cycle is retained as LOAN-DUE-104, LOAN-PMT-105 and LOAN-FEE-106. Use the separate November 2026 cycle below for a past-date live demo: LOAN-DUE-107, LOAN-PMT-108 and LOAN-FEE-109. Both cycles belong to DEMO-LOAN-1004 under DEMO-CUST-001.

## Preparation

Stop any worker before editing the ignored dataset. From the repository root:

```sh
source .venv/bin/activate
python -m complaint_router demo-data expand
python -m complaint_router demo-data validate
python -m unittest discover -s tests -p 'test_same_sender.py' -v
python -m unittest discover -s tests
```

Expansion verifies that config/synthetic/accounts.json is Git-ignored and untracked before editing. It preserves customer mappings and existing records, reuses equivalent records, refuses ID conflicts, writes atomically, and is idempotent. The current local dataset has already been expanded.

## Exact messages

Send the first four messages separately. For the follow-up, replace CASE_ID_FOR_DECLINE in both the subject and body with the permanent case ID generated for the $62 Pharmacy decline. Do not use the Electronics case ID.

### 1. Unauthorized

**Expected team:** Card Services

**Expected record IDs:** `CARD-TXN-106`

**Subject**

```text
Unauthorized $180 charge — Demo Electronics — December 6
```

**Body**

```text
I did not authorize the $180 charge posted at Demo Electronics on December 6, 2026 on my Bank LLC credit card. Please investigate this charge. I have not received confirmation of a refund, dispute, or any other action.
```

### 2. Decline

**Expected team:** Card Services

**Expected record IDs:** `CARD-TXN-107`

**Subject**

```text
$62 card purchase declined — Demo Pharmacy — December 7
```

**Body**

```text
My $62 purchase at Demo Pharmacy was declined on December 7, 2026 on my Bank LLC credit card. Please check the decline reason. This is a separate incident from my Demo Electronics complaint; please open a new case.
```

### 3. Maintenance

**Expected team:** Banking Services

**Expected record IDs:** `BANK-FEE-104`

**Subject**

```text
$12 maintenance fee — December 4
```

**Body**

```text
A $12 monthly maintenance fee posted to my Bank LLC deposit account DEMO-ACCT-1003 on December 4, 2026. Please review whether I qualify for a waiver. I have not received confirmation that a waiver or refund was applied.
```

### 4. Loan

**Expected team:** Loan Servicing

**Expected record IDs:** `LOAN-DUE-107`, `LOAN-PMT-108`, `LOAN-FEE-109`

**Subject**

```text
$25 loan late fee — November 2026 payment
```

**Body**

```text
My Bank LLC personal loan DEMO-LOAN-1004 payment was due November 5, 2026. Payment was received November 4 and posted November 6. A $25 late fee was assessed November 6. Please review the receipt and posting dates and whether the fee applies. I have not received confirmation of a waiver or refund.
```

### 5. Followup

**Expected team:** Card Services

**Expected record IDs:** `CARD-TXN-107`

**Subject**

```text
Follow-up to CASE_ID_FOR_DECLINE — $62 Demo Pharmacy decline
```

**Body**

```text
Follow-up to CASE_ID_FOR_DECLINE: I am adding information about the same $62 purchase declined at Demo Pharmacy on December 7, 2026. I still do not know the decline reason. Please keep this with the same case. This is not a follow-up about the $180 Demo Electronics charge.
```

## Expected behavior

- The $180 charge and $62 decline produce distinct cases, despite the same sender or thread. The deposit fee and loan fee also have distinct case IDs.
- The follow-up retains the Pharmacy decline case ID and cites only CARD-TXN-107; it produces one update after classification and drafting. Unchanged reruns send nothing.
- Posted status establishes the Electronics charge posted, not authorization. Declined status establishes the Pharmacy purchase was declined, not its cause. Waiver eligibility stays unknown. No hold, refund, dispute or remedy is established as completed.
- Optional null, empty, or omitted dates/merchants do not make a query Invalid search. Amount-only lookup can identify 180 or 62. Multiple unrelated incidents on one account produce Ambiguous incident with records withheld; no match also routes for team review.
- Matching $75 Demo Market charges remain a coherent possible-duplicate set. Loan incident_id links each due/payment/fee cycle; a date/amount anchor expands only its own cycle, never January and November together.
- The existing schema has no structured related-case reference. An explicit different earlier case remains in the original Email Log text for context; it does not become matched_case_id for a distinct new incident.

The tests use isolated storage and mocked intake, Groq and Gmail. They verify state transitions and evidence isolation, not live model decision quality. No live messages were sent during implementation.

After review, the existing worker command runs the live pipeline and can send internal assignments:

```sh
python -m complaint_router worker --once
```

The assigned recipient still comes only from Team Directory. Existing notification identifiers, send reservations and Gmail Sent reconciliation remain unchanged.
