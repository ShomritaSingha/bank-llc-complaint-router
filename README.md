# Bank LLC complaint router

**[Open the live ResolveAI dashboard](https://bank-llc-complaint-routing.streamlit.app/)**

Our team is building a complaint-routing system for the fictional Bank LLC.
The eventual system will track demo complaints in Google Sheets and route them
to Card Services, Loan Servicing, or Banking Services.

Step 1 provides the starter package. Step 2 adds a read-only Gmail inbox checker
with desktop OAuth and an optional 15-second watch mode. It displays the connected
account, check time, total individual inbox messages (read and unread), and the
10 most recent messages with received times and subjects. Messages from the same
sender or conversation remain separate. No subject or sender search is required.

Step 3A adds Agent 1's intake preview, using Groq or an explicitly offline mock
demo. It creates temporary cases in memory and links identifiable follow-ups.
Step 3B adds persistent case tracking in an existing Google Sheets workbook.
Agent 2 classifies saved cases with supporting evidence. Agent 3 saves a draft
resolution proposal for human review. Team routing uses fixed Python rules.
An optional polling worker runs intake, classification, resolution drafting, and team
assignment delivery in order. A local read-only Streamlit dashboard displays
the saved workbook. Customer acknowledgments remain for later steps. Keep all demos fictional
and real complaint data out of this public repository.

## Architecture

The Python worker runs intake, classification, resolution drafting, and routing in order and resumes
unfinished work from Sheets. LangGraph handles the **saved-intake eligibility
check and Agent 2 handoff**. Python runs Agent 3 after classification, validates
saved draft freshness, and handles polling, case persistence, recipient lookup,
and email delivery. Worker cycles batch Sheets reads and use bounded backoff
for HTTP 429 responses.

```mermaid
flowchart TD
    A["Bank LLC Gmail inbox"] --> B["Python worker<br/>Immediate cycle; wait 15 seconds after each cycle"]
    B -->|Unprocessed Gmail message IDs| C["Agent 1 · Groq intake and incident matching"]

    C -->|NEW_COMPLAINT| D["Python · Generate permanent CASE- reference"]
    C -->|FOLLOW_UP| E["Python · Link to existing case ID"]
    C -->|Inquiry, unrelated, or unclear| F["Log intake decision · no new case"]
    D --> G[("Google Sheets · Email Log and Complaint Summary")]
    E --> G
    F --> G
    G -->|Sender's open cases| C

    G -->|Saved NEW_COMPLAINT or FOLLOW_UP linked to a case| LG["LangGraph<br/>saved_intake eligibility → agent_2"]
    LG --> H["Agent 2 · Groq classification, severity, risk, excerpt selection<br/>Python validates source evidence and computes review flag"]
    H -->|Save validated classification| G
    H -->|Latest validated classification| A3["Agent 3 · Choose lookup, then draft plan and customer reply<br/>Python saves proposal tied to classification and lookup"]
    A3 -->|Record type and search details only| TOOL["Python read-only synthetic lookup<br/>Identity scoped to original Gmail sender or verified demo alias"]
    LEDGER[("Git-ignored synthetic customer, account, and ledger records")] --> TOOL
    TOOL -->|Scoped records or review outcome; no identity override| A3
    A3 -->|Save draft and source message IDs| G
    A3 -->|Draft matches latest classification| I["Python router · product-to-team rules, no LLM calls"]
    A3 -->|Drafting fails| R
    H -->|Classification fails| R["Hold this case; retry next worker cycle"]
    R --> B
    J[("Google Sheets · Team Directory")] -->|Unique matching team email| I

    I --> N["Python delivery guard<br/>Verify Bank LLC sender; skip unchanged notifications"]
    N -->|Persist intent before sending| L[("Google Sheets · Assignments")]
    L -->|Existing delivery state| N
    N -->|Ready notification with saved intent| S["One internal team email<br/>Case summary, proposed resolution, draft customer reply"]
    S --> K["Responsible team's inbox"]
    S -->|Confirmed Gmail sent-message ID and time| L
    S -->|Uncertain outcome; next run| U["Reconcile Gmail Sent by stable outbound ID<br/>Otherwise Needs review; no automatic resend"]
    U --> L

    G --> M["Streamlit dashboard · read-only saved records<br/>Complaint filters, full-width activity, selected case draft"]
    L --> M
```

- **Groq powers the three agents.** Python handles case IDs, recipient lookup, and email delivery; routing makes no LLM calls.
- **Case IDs link related emails.** A follow-up updates the original case, so it does not increase the unique complaint count.
- **The worker and Streamlit run separately.** The dashboard reads saved records, so refreshing it never triggers a model call or resends an email.

## macOS setup

Install Python 3.10 or newer and Git first. Copy and paste these commands into
Terminal:

```sh
mkdir -p "$HOME/Documents"
cd "$HOME/Documents"
git clone https://github.com/ShomritaSingha/bank-llc-complaint-router.git
cd bank-llc-complaint-router
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m complaint_router
python -m unittest discover -s tests -v
```

For this existing checkout, use these commands instead of cloning again:

```sh
cd "$HOME/Documents/bank-llc-complaint-router"
git pull --ff-only origin main
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
```

The program prints exactly:

```text
Bank LLC complaint router is ready.
```

The credential-free tests use fictional messages and mocked Gmail/OAuth calls;
they never sign in or read an inbox. The original smoke test also checks the
starter's exact output and exit code. Run `deactivate` when finished.

## Google setup for Step 2 (one time)

Follow Google's [Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python)
and [OAuth consent guide](https://developers.google.com/workspace/guides/configure-oauth-consent)
with these project-specific settings:

1. Create or select a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Open **APIs & Services → Library**, find **Gmail API**, and click **Enable**.
3. Open **Google Auth platform → Branding** and configure the app name (for example,
   `Bank LLC Demo Inbox`), support email, and developer contact email.
4. In **Audience**, choose **External** for a personal demo Gmail account. Keep
   the app in **Testing** and add the exact demo Gmail address under **Test users**.
   **Internal** is only suitable for accounts in your own Workspace organization;
   your organization may require administrator approval.
5. In **Data Access → Add or Remove Scopes**, add only
   `https://www.googleapis.com/auth/gmail.readonly` and save.
6. In **Clients → Create Client**, choose **Desktop app**, give it a name, create
   it, and download its JSON. Use a desktop client, not a web client or service account.
7. From the repository root, create the local directory and verify both actual
   paths are ignored **before copying credentials or authorizing**:

   ```sh
   mkdir -p config/gmail
   chmod 700 config/gmail
   git check-ignore -v config/gmail/credentials.json config/gmail/token.json
   git ls-files -- config/gmail/credentials.json config/gmail/token.json
   ```

   `check-ignore` must show a matching ignore rule for **both** paths. `ls-files`
   must print **nothing**. Stop and fix Git tracking if either check fails.
   The command repeats these checks before authorization and refuses unsafe paths.
8. Save the downloaded JSON as **`config/gmail/credentials.json`**. For example,
   replacing the quoted source path with your actual downloaded filename:

   ```sh
   cp "$HOME/Downloads/YOUR_DOWNLOADED_DESKTOP_CLIENT.json" config/gmail/credentials.json
   chmod 600 config/gmail/credentials.json
   git check-ignore -v config/gmail/credentials.json config/gmail/token.json
   ```

Do not paste the JSON into chat, a commit, or the README. OAuth will create
`config/gmail/token.json` locally with owner-only permissions; it is ignored too.
The app requests only Gmail read-only access and never changes read status,
labels, or messages, and never sends mail.

## Run Step 2 on macOS

Run from the repository root, with the virtual environment activated:

```sh
source .venv/bin/activate
python -m complaint_router check-inbox
```

The first run opens your browser and asks you to choose an account. Choose your
**demo Gmail account**, authorize the read-only permission, and return to Terminal.
Check the printed **Connected account** address before using the results.
The local browser callback times out after three minutes; rerun if needed.
Later runs reuse and refresh the local token.

For the initial snapshot followed by checks every 15 seconds:

```sh
python -m complaint_router check-inbox --watch
```

Press **Ctrl+C** to stop cleanly. Every check prints a timestamped status with
the updated inbox total. New message IDs are announced once per watch session;
an arrival burst of more than 10 is shown in full. The initial snapshot shows
at most 10. Restarting watch starts a new snapshot and new in-memory ID history.

- The total comes specifically from the INBOX label's `messagesTotal`, not a thread count or list estimate.
- Message listing uses only `labelIds=["INBOX"]`, with no sender, subject, unread, or complaint filters. All pages are read so
messages cannot be missed at a page boundary.
- Only IDs, Gmail's `internalDate` received timestamp, and Subject metadata are requested; no bodies, attachments, or snippets are fetched. The app sorts by `internalDate` rather than assuming list response order. Metadata is cached in memory during watch, so subsequent
polls fetch metadata only for previously unseen IDs.
Large inboxes can therefore make the initial check slower; the 15-second delay starts after each check ends.
- Times display in your Mac's local timezone with a UTC offset.

An empty inbox prints `Total inbox messages: 0` and `Inbox is empty.` A failed
check prints an error and never an empty snapshot. A one-time check exits with
status 1 on failure; watch reports failed polls and retries after 15 seconds.
Gmail reads are not atomic: if mail changes during a check, totals and rows can
briefly differ; an empty/nonempty inconsistency is reported as a failed check.

## Troubleshooting and verification status

- Missing credentials: finish the desktop OAuth setup and check the exact filename.
- Wrong account: remove the local token, then rerun and choose the demo account:

  ```sh
  rm -f config/gmail/token.json
  python -m complaint_router check-inbox
  ```

- Access blocked / `access_denied`: confirm the API is enabled in the same Cloud
  project as your desktop client and the demo account is an allowed test user.
  Complete consent for your own demo app; an organization may need admin approval.
- Expired/revoked authorization or changed scopes: remove the token as above
  and authorize again. Testing-mode credentials may require periodic reauthorization.
- Network or API error: check connectivity and Google API access, then rerun.
  Errors show their type or HTTP status without dumping credentials or OAuth responses.
- `SSL: CERTIFICATE_VERIFY_FAILED` with python.org Python on macOS: run the
  **Install Certificates.command** shipped in `/Applications/Python 3.x/`
  for your installed version, then retry. Do not disable TLS verification.

Automated tests do not establish a live connection. Live Gmail verification
requires your downloaded desktop client and local browser sign-in. After signing
in, confirm the account address and that both demo emails appear as separate rows
(provided they are among the 10 most recent inbox messages). No local secrets or
live inbox snapshots should be committed as evidence.

## Step 3A: Agent 1 intake preview

Use the existing checkout and working Gmail setup above. The published `main`
branch includes intake, classification, routing, the worker, and the dashboard.
From Terminal:

```sh
cd "$HOME/Documents/bank-llc-complaint-router"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m complaint_router intake --demo
```

The offline demo is clearly labeled **MOCK**. It uses six fictional messages,
scripted provider answers, and the same orchestration, validation, and case
linking as the live preview. It never loads `.env`, initializes Groq, or connects
to Gmail. Its expected results are:

| Message | Decision | Temporary reference |
| --- | --- | --- |
| A: Monday card payment has not posted | NEW_COMPLAINT | PREVIEW-001 |
| B: Loan installment deducted twice | NEW_COMPLAINT | PREVIEW-002 |
| C: Receipt for Monday's card payment | FOLLOW_UP | PREVIEW-001 |
| D: Finish setting up your Mac | UNRELATED | no case |
| E: Customer service opening hours | GENERAL_INQUIRY | no case |
| F: Any update? (new thread) | NEEDS_CLARIFICATION | no case |

Totals: **6 examined, 2 distinct new cases, 1 follow-up, 1 unrelated, 1 general
inquiry, 1 needing clarification, 0 processing errors**. These scripted results
demonstrate the workflow; they do not establish how a real Groq model will decide.

### Configure Groq locally

The dependencies include the official `groq` SDK and `python-dotenv`. Verify the
local secret paths are ignored and untracked before adding a key:

```sh
git check-ignore -v .env config/gmail/credentials.json config/gmail/token.json
git ls-files -- .env config/gmail/credentials.json config/gmail/token.json
```

The first command must show ignore rules for all three paths; the second must
print nothing. Only the empty template `.env.example` is committed.

Create `.env` only if it does not already exist. This command preserves an
existing file and uses a no-clobber write with private permissions for a new one:

```sh
if [ ! -e .env ]; then
  (umask 077; set -C; cat .env.example > .env)
fi
nano .env
```

In the local editor, set `GROQ_API_KEY` to your Groq key and keep
`INTAKE_MODEL=openai/gpt-oss-120b` unless you intentionally select another
compatible model. In nano, save with **Ctrl+O**, **Enter**, and exit with **Ctrl+X**.
Never paste the key into chat, a shell command, or a Git commit. The live command
loads the repository's `.env` before creating `Groq()`; existing shell environment
variables take precedence. Your Gmail credentials and token stay at their Step 2
paths, and the existing read-only authorization is reused.

### Run the live preview

**This command sends the selected email subjects and bodies, sender addresses,
Gmail IDs/thread IDs, and candidate-case context for that sender to Groq. Use the
dedicated demo inbox with fictional messages for this walkthrough.** Candidate
cases contain only earlier messages processed in this run for the same sender.

```sh
source .venv/bin/activate
python -m complaint_router intake --preview --limit 10
```

The default limit is 10; `--limit` must be a positive integer. The command selects
the newest N inbox messages, including read messages, then processes that batch
from oldest to newest. It fetches plain text when available and converts HTML-only
messages to text; it skips attachment content and never requests attachment
downloads. Gmail's `full` format is used for the selected messages' MIME payloads;
unselected messages are inspected only through Step 2's metadata listing.

The terminal labels **Groq (LIVE)** and the configured model, shows the connected
account, then prints each subject, decision, temporary case reference when
applicable, and a concise reason. Full bodies and raw prompts are not routine
logs. The inspectable system prompt is `AGENT_1_SYSTEM_PROMPT` in
`complaint_router/intake.py`; the email and candidate cases are supplied separately
as JSON in a user message.

Each successfully processed message uses one model call with `stream=False`,
`reasoning_effort="medium"`, and `max_completion_tokens=2048`. JSON mode is enabled;
Python additionally validates the exact fields, decision, reason, and case
reference before updating memory. Groq SDK transport retries may occur for
transient failures. The adapter reads the final answer from
`completion.choices[0].message.content`, not the model's reasoning field.
See the official [Groq SDK](https://github.com/groq/groq-python),
[reasoning parameters](https://console.groq.com/docs/reasoning), and
[JSON output documentation](https://console.groq.com/docs/structured-outputs).

One sender can have several cases, even within the same thread or product. A
thread is a clue, not an automatic merge rule. FOLLOW_UP can reference only a
candidate belonging to this sender. GENERAL_INQUIRY, UNRELATED, and
NEEDS_CLARIFICATION create no case. The final summary separates these business
decisions from PROCESSING_ERROR. Empty/malformed responses, invalid references,
authentication failures, rate limits, and provider/network failures are reported
without changing case state for that email. Processing continues for later
emails; the command exits 1 if any email failed. A Gmail selection/read failure
aborts the preview with an error, not a successful empty result. No live run
silently falls back to the mock provider.

Preview state lasts **one run only**: IDs start again at `PREVIEW-001` after
restart. Earlier complaints outside the selected batch are absent from candidate
context, so a follow-up may need clarification. No permanent tracker is written.
Neither command sends mail or changes Gmail messages, labels, or read status.

### Test and verification status

```sh
python -m unittest discover -s tests -v
python -m pip check
```

The credential-free suite includes the existing Step 2 tests and new tests for
the acceptance scenario, two incidents in one old thread, invalid/cross-sender
case references, provider errors, MIME bodies, newest-N ordering, and Groq SDK
request parameters. Tests use fictional content and mocks; they make no real
Groq calls. The offline acceptance scenario was verified. Real Groq decisions
still require your local key and a live preview run; no live model behavior is
claimed by these tests.

## Step 3B: persistent case tracking in Google Sheets

This milestone builds on the local Step 3A commit. Preview, demo, and inbox
commands still work as before. Only `intake --save` writes decisions and original
messages to your existing workbook; `sheets init` sets up its tracking tabs.

### Authorize the existing workbook on macOS

1. Activate the environment and ensure the package is installed:

   ```sh
   cd "$HOME/Documents/bank-llc-complaint-router"
   source .venv/bin/activate
   python -m pip install -e .
   ```

2. In the **same Google Cloud project** as your existing Desktop OAuth client,
   open **APIs & Services → Library → Google Sheets API → Enable**. Keep Gmail
   API enabled. Do not create a replacement desktop client.
3. Open **Google Auth platform → Data Access → Add or Remove Scopes**. Keep
   `https://www.googleapis.com/auth/gmail.readonly` and add
   `https://www.googleapis.com/auth/spreadsheets`. Save the configuration.
   In **Audience → Test users**, ensure the demo account is listed while the
   app is External/Testing. Workspace accounts may need administrator approval.
4. Ensure that demo account has **Editor** access to your existing workbook.
   The Sheets scope permits editing spreadsheets accessible to that account;
   the app targets only the ID you configure. See Google's
   [Sheets authorization scopes](https://developers.google.com/workspace/sheets/api/scopes).
5. Edit your existing `.env` locally; do not replace it with `.env.example`:

   ```sh
   nano .env
   ```

   Add or update only `GOOGLE_SHEETS_SPREADSHEET_ID=YOUR_WORKBOOK_ID`. Use the
   string between `/d/` and `/edit` in the workbook URL, not the full URL or a
   tab's `gid`. Preserve your existing Groq key and model settings. The committed
   `.env.example` contains only blank secret/ID placeholders.
6. Verify all local secret and recovery paths are ignored and untracked:

   ```sh
   git check-ignore -v .env config/gmail/credentials.json config/gmail/token.json config/sheets/token.json config/sheets/state/probe/pending.json
   git ls-files -- .env config/gmail/credentials.json config/gmail/token.json config/sheets
   ```

   The first command must show rules for every path; the second must print
   nothing. `config/` already ignores the Sheets token and recovery state.
7. Initialize the tabs:

   ```sh
   python -m complaint_router sheets init
   ```

   On first use, choose the **same demo Google account** in the browser and
   grant Sheets read/write consent. The existing desktop client at
   `config/gmail/credentials.json` is reused. The new token is stored separately
   at **`config/sheets/token.json`** with private permissions. The Gmail token at
   `config/gmail/token.json` is never changed or replaced; Gmail stays read-only.
   Subsequent runs refresh/reuse the Sheets token. If Sheets consent expires or
   is revoked, remove **only** `config/sheets/token.json`, then run init again.

`sheets init` creates `Email Log` and `Complaint Summary` with their headers if
missing. Run it twice to confirm setup; it leaves existing tracking rows and
unrelated tabs intact. A named tracking tab with incompatible headers causes a
clear error rather than overwriting existing data. After an initialization
timeout, rerun init: metadata is re-read before any missing tabs are created.

### Save intake decisions

This sends selected email content and the sender's stored open-case context to
Groq, and saves original message text and decisions in your configured workbook.
Use your dedicated demo inbox and workbook with fictional data.

```sh
python -m complaint_router intake --save --limit 10
```

The newest N inbox messages are selected and processed oldest first. Before a
Groq call, the app checks `Email Log` for that Gmail message ID. Completed emails
are skipped without a model call. Sender-specific open cases and their prior
linked messages come from Sheets, including complaints outside this Gmail batch.
Cases with status `OPEN`, `IN_PROGRESS`, or `PENDING` are candidates; `CLOSED`
and other statuses are excluded. Gmail account is recorded to keep inboxes apart.

NEW_COMPLAINT creates a permanent `CASE-` reference and case row. IDs are
deterministically generated in Python from workbook, Gmail account, and the
original Gmail message ID, so retries keep the same reference. FOLLOW_UP must
reference a supplied open candidate; it links to that permanent ID and advances
last activity without creating another case. GENERAL_INQUIRY, UNRELATED, and
NEEDS_CLARIFICATION only create an email log row. Failed model responses or
provider calls create no rows and remain eligible for retry.

### Distinct incidents and an explicit clarification retry

Agent 1 distinguishes **no matching case** from **insufficient incident details**.
A clear complaint identifying a distinct incident that matches none of the
sender's open cases is NEW_COMPLAINT. The same sender, product, broad issue
type, or thread does not establish a match. A subjectless body is sufficient;
the customer does not have to say "open a new case."

For example, given an existing $180 Demo Electronics dispute, leave the subject
blank and use this body unchanged:

```text
My $62 purchase was declined at Demo Pharmacy on December 7, 2026.
```

This is a new complaint. A later message adding information about that same
$62 decline is FOLLOW_UP to the Pharmacy case. "My card payment still isn’t
working" with multiple plausible cases remains NEEDS_CLARIFICATION.

Ordinary intake and worker polls continue to skip all logged Gmail message IDs,
including clarifications. To safely reconsider **one already-logged, unlinked
NEEDS_CLARIFICATION row**, stop the worker, copy its **Gmail Message ID** from
Email Log (not the thread ID), and run:

```sh
source .venv/bin/activate
python -m complaint_router intake --save --retry-message-id GMAIL_MESSAGE_ID
```

This reads the original saved sender, account, timestamp, subject, and body from
Sheets, even if the message is no longer in the inbox. Agent 1 is called with
current sender/account-scoped open cases. If it returns NEW_COMPLAINT, Python
creates the usual permanent deterministic case ID and updates **the existing
Email Log row**, without appending another message row or deleting anything.
FOLLOW_UP can instead link a validated candidate. If the incident is still
unclear, no case is forced. The optional **Intake Review History** column retains
each previous/new decision and reason, revision time, and resulting case ID.
Original message metadata, body, and custom cells are preserved.

The retry command uses the existing writer lock and recovery journal, rechecks
the snapshot after inference, and atomically writes the case and revised log
row. A row already linked to a case, or any decision other than an unlinked
NEEDS_CLARIFICATION, is skipped **before a model call**. Invalid responses do not
change the decision. An uncertain write is recovered before retry, preventing
another case or model call after an already-applied correction.

This command calls Groq and writes Sheets, but **does not send email** or run
Agents 2/3. After it reports a linked case, the existing worker resumes saved
classification, triage, synthetic lookup, drafting, and guarded team delivery:

```sh
python -m complaint_router worker --once
```

The worker command can send ready internal assignments. Unchanged reruns retain
the existing notification deduplication and Sent reconciliation rules. No
recovery files, message IDs, or sent-assignment rows need to be cleared.

Local credential-free regression commands:

```sh
python -m unittest discover -s tests -p 'test_intake_distinct.py' -v
python -m unittest discover -s tests
```

The new tests verify the subjectless original wording, distinct case IDs,
same-incident follow-up, genuine ambiguity, CARD-TXN-107-only evidence, one team
delivery per version, retained row/history, and uncertain-write recovery. They
mock model decisions and Gmail delivery; live Groq behavior still needs a local
retest with the saved message. No live email or workbook correction was performed
during implementation.

| Tab | Columns |
| --- | --- |
| Email Log | Gmail Message ID, Thread ID, Received Time, Sender, Subject, Original Message, Intake Decision, Reason, Linked Case ID, Gmail Account |
| Complaint Summary | Case ID, Sender, Issue Description, Status, Opened Time, Last Activity, Gmail Account |

Original Message is the decoded body used by Agent 1 (plain text preferred,
HTML converted to text, attachments skipped), with subject and sender stored
separately. Issue Description is a short extract from the initial complaint,
not a claim that the bank verified it. Times are UTC ISO timestamps. Every
written cell uses explicit `stringValue`, so formula-like email text stays
literal. Bodies beyond Sheets' 50,000-character cell limit are reported as
errors rather than silently truncated or marked processed.

The terminal summarizes newly logged emails, new cases, linked follow-ups,
previously processed messages, recovered writes, and errors. Exit status is 1
when any item fails. Recovery counts are separate from new rows in that run.

### Safe retry and recovery

Each email's log row and case creation/activity update are written together in
one [atomic Sheets batch](https://developers.google.com/workspace/sheets/api/guides/batchupdate).
Before sending, the app durably saves a private journal in
`config/sheets/state/<workbook-hash>/pending.json`, containing the validated
decision and exact target rows. A failed or uncertain write stops that save
batch. Rerun the same command on the same Mac: recovery replays those **same
cells** without another Groq call or new case ID, then checks the message log.
It never retries an append operation. Keep the journal until the app clears it;
it may contain fictional message text and is Git-ignored.

This demo supports **one writer per workbook**. A local lock prevents overlapping
commands on the same Mac. Do not run writers on multiple Macs, delete recovery
state, or sort/insert/delete rows in the managed tabs during saves or recovery.
Use filter views for inspection. If a pending target row was externally changed,
the app stops without overwriting it; preserve the journal and review the row
locally. Sheets has no compare-and-set transaction for concurrent independent
writers, so cross-Mac coordination is outside this milestone.

### Verify Step 3B

```sh
python -m unittest discover -s tests -v
python -m pip check
```

Mocked tests cover the five-email scenario (two complaints, one follow-up, one
general inquiry, one unrelated), a second run with zero new rows and zero model
calls, and a restarted process linking a new follow-up to a permanent case from
Sheets. They also cover atomic-write timeouts before/after acceptance, recovery,
literal formula-like text, initialization twice, and separate OAuth tokens.
The existing inbox, preview, and demo tests are included.

These checks use fake Sheets and Groq services. No live workbook write is
claimed by the test suite. After your local Sheets consent, run init and save,
inspect both tabs, then rerun save to verify the printed skip count against your
actual demo workbook. Acknowledgment emails, routing, and a dashboard are
outside Step 3B and are handled separately.

## Agent 2: classify saved cases

Agent 2 reads permanent cases from `Complaint Summary` and loads only their
linked `NEW_COMPLAINT` and `FOLLOW_UP` rows from `Email Log`, in received-time
order. Matching is by **exact permanent case ID**, not sender, product, or thread:
two card complaints from one sender remain two separate classification inputs.
Python copies the linked subjects and bodies into numbered literal excerpts of
at most 500 characters, with case-scoped excerpt IDs, source Gmail message IDs,
and received times. These excerpts are sent to the model; unrelated cases and
inferred descriptions are not added as evidence. Emails without a subject use
body excerpts normally.

Install the new LangGraph dependency in the existing environment:

```sh
cd "$HOME/Documents/bank-llc-complaint-router"
source .venv/bin/activate
python -m pip install -e .
```

The command reuses your existing Sheets desktop authorization and Groq key.
It needs no Gmail authorization or new Google scopes. Optionally edit `.env`
locally and add `CLASSIFY_MODEL=YOUR_COMPATIBLE_MODEL`. Leaving it absent or blank
uses the configured `INTAKE_MODEL` (which defaults to `openai/gpt-oss-120b`).
No `.env` values are replaced by installation or schema setup.

**The live command sends the saved case's linked email content to Groq and
writes classification results to your existing workbook. Use fictional demo
data.** Run:

```sh
python -m complaint_router classify --save
```

The command processes all permanent case IDs, including cases outside the newest
Gmail batch. Missing columns are appended safely to the existing summary tab:

| Column | Saved value |
| --- | --- |
| Product | Credit card, Personal loan, Deposit account, or Unknown |
| Issue Type | A short description of the reported issue |
| Agent 2 Summary | One or two factual sentences requested from the model |
| Evidence | A short verbatim quote from a linked email's subject or body |
| Evidence Message ID | The source Gmail message ID |
| Classified Message IDs | JSON list of the case's eligible message IDs, in received order |
| Severity | Low, Medium, High, or Unknown reported customer impact |
| Potential Compliance Risk | Independent Low, Medium, High, or Unknown policy-review signal |
| Triage Reason | Separate brief severity and risk rationales grounded in linked customer reports |
| Review Required | Python-computed Yes when either label is High or Unknown; otherwise No |

Existing row data, statuses, permanent IDs, and named custom columns are
preserved. Partial Agent 2 headers are reused, not duplicated. Unlabeled data or
incompatible base headers cause an error rather than being overwritten. Original
messages in `Email Log` are not rewritten. `sheets init` and future intake saves
continue to work after the extra columns have been added.

The inspectable `AGENT_2_SYSTEM_PROMPT` lives in `complaint_router/classify.py`.
It instructs the model to preserve details such as checking versus savings,
incorporate meaningful follow-up information, describe the customer's report,
and avoid unsupported cause/resolution claims. Python validates the exact JSON
fields, types, length bounds, and allowed product label. Groq returns only
`product`, `issue_type`, `summary`, one supplied `excerpt_id`, plus `severity`,
`potential_compliance_risk`, `severity_reason`, and `risk_reason`. Python rejects
missing, invalid, or out-of-case IDs and resolves the selection to the exact
original excerpt and Gmail message ID, saving them in the existing Evidence
columns. The model does not have to reproduce or format a quotation. Python
still verifies that the source belongs to this exact case and the selected text
occurs verbatim in its subject or body. This evidence check does not independently prove every
statement in the model's summary; review summaries against the linked emails.

An unchanged ordered message-ID list with an already valid saved result and triage is
skipped **before Groq is initialized or called**. New follow-ups change only
their own case's ID list. Model configuration changes alone do not invalidate a
case's saved result. `Email Log` is the original-message record: keep its original
subjects and bodies unchanged. Validation/provider errors preserve prior
classification fields and their old message-ID list, so an updated case remains
eligible for retry. The CLI reports classified, unchanged, and error counts and
returns status 1 if any case fails.

### Independent severity and potential compliance-risk triage

Agent 2 uses the same configured Groq model and linked complaint excerpts to
apply these rubrics independently. Labels describe reported impact and review
signals; they are **triage flags, not verified findings or legal conclusions**.

| Label | Severity: customer-reported impact | Potential Compliance Risk: policy-review signals |
| --- | --- | --- |
| Low | Limited impact or a routine service delay | Enough information to assess the complaint, with no clear risk signal |
| Medium | Material disruption, loss of access, or meaningful financial impact | A plausible concern needs verification |
| High | Reported active financial loss or serious harm | A strong signal, such as a reported unauthorized transaction or improper disclosure of account information |
| Unknown | Too little information to assess impact | Too little information to assess the risk |

High risk does not automatically mean High severity, and a missing detail does
not establish harm or wrongdoing. Triage Reason stores one short rationale for
each label, based on the case's linked reports and distinguishing those reports
from verified facts. Python validates both labels and rationales, then computes
**Review Required = Yes** if either label is **High or Unknown**, otherwise No.
The model cannot override this flag.

New/updated cases return classification and triage in one completion. Older
rows remain readable: missing triage is conservatively displayed as Unknown
with review required in team emails. `classify --save` backfills missing/invalid
triage for an unchanged valid case using a triage-only completion, preserving
its product, issue, summary, exact evidence, classified message IDs, and Agent 3
draft/lookup. Once both classification and triage are current, reruns skip Groq.
Invalid responses preserve existing data and leave that case eligible for retry.

High/Unknown flags do **not** block routing to the assigned internal team. The
same team email includes Severity, Potential Compliance Risk, Review Required,
and Triage Reason alongside the evidence-backed resolution plan. Flags are
frozen on the intended assignment before sending. They do not enter notification
IDs or delivery matching: backfilling/changing triage alone never resends an
already-confirmed assignment or rewrites its delivery history. A newly classified
follow-up retains the case ID and sends one update with its latest flags.

Exact local credential-free test commands:

```sh
source .venv/bin/activate
python -m unittest discover -s tests -p 'test_triage.py' -v
python -m unittest discover -s tests
```

Fixtures cover limited-impact delivery, unauthorized transactions, vague reports,
independent labels, Python review calculation, old-row backfill, invalid output,
and zero duplicate assignments. They use temporary Sheets storage, mocked Groq,
and mocked Gmail. No live email or workbook writes are performed by these tests.
Streamlit and CFPB evaluation are left for later.

### LangGraph handoff after saved intake

The existing command now hands eligible saved messages to Agent 2:

```sh
python -m complaint_router intake --save --limit 10
```

The [LangGraph StateGraph](https://docs.langchain.com/oss/python/langgraph/graph-api)
in `complaint_router/classify_graph.py` runs this sequence:

```text
saved_intake -> verify saved ID, decision, and case link
            -> Agent 2 for NEW_COMPLAINT/FOLLOW_UP with a case
            -> end for all other events
```

The graph calls the same `classify_case` function as the standalone CLI. Its
state contains IDs and decisions, not email bodies or API keys. Preview and
offline demo modes do not run Agent 2 or write classification fields.

Intake is committed before classification. An Agent 2 failure does not undo or
reprocess intake; eligible completed messages can retry classification when
intake skips them on a rerun. For cases outside the selected batch, rerun
`classify --save`. General inquiries, unrelated messages, clarification messages,
and unsaved events never trigger Agent 2. A new complaint followed by a receipt
in the same batch may classify that case once after each newly saved event.

Classification writes reuse Step 3B's private recovery journal, fixed row
positions, literal string cells, and one-writer-per-workbook lock. If a Sheets
write times out, keep `config/sheets/state` and rerun on the same Mac. Recovery
replays the validated write without another model call, then unchanged cases
are skipped. A provider or validation failure makes no classification write;
an uncertain write may already have been accepted and is resolved by recovery.
Do not sort, insert, or delete managed rows while a write is pending.

### Verification

```sh
python -m unittest discover -s tests -v
python -m pip check
```

Credential-free tests cover same-sender card cases, ordered follow-up evidence,
unchanged reruns with zero model calls, reclassification of only the changed
case through LangGraph, invalid/cross-case evidence, provider failures, safe
header extension, and write recovery. All previous inbox, intake, preview,
demo, and persistence tests are included. These tests mock Groq and Sheets;
they do not establish live model behavior or perform a live workbook write.
Team assignment, routing, acknowledgments, and outgoing emails are outside
this milestone.

## Team routing and assignment emails (no LLM calls)

Routing reads Agent 2's actual named columns from `Complaint Summary`: `Case ID`,
`Product`, `Issue Type`, `Agent 2 Summary`, and `Classified Message IDs`. It uses
ordinary Python only: no Groq client, language model, or LangGraph handoff runs.
Intake, preview, demo, and classification commands remain available; none
automatically triggers routing or sends assignment emails.

### Prepare Team Directory in your workbook

Create or use the **Team Directory** tab in the configured workbook. It must
have **Team** and **Email** headers and exactly one row for each responsible
team. Enter your teammates' actual addresses **only in the workbook**:

| Product mapping | Team value | Email cell |
| --- | --- | --- |
| Credit card | Card Services | Enter the responsible teammate's address locally |
| Personal loan | Loan Servicing | Enter the responsible teammate's address locally |
| Deposit account | Banking Services | Enter the responsible teammate's address locally |

The directory tab title and headers ignore capitalization and extra spaces
(for example, `Team directory` and lowercase `product` are accepted). Optional
**Product** and/or **Dept** columns are informational; labels such as `loan` or
`banking general` do not need to match Agent 2's product vocabulary. **Team** is
the only directory lookup key. Team values also ignore capitalization and extra
spaces. Each Email cell must
contain one bare address; display names, multiple addresses, missing/invalid
addresses and duplicate team rows require review. Missing/ambiguous directory
tabs or required headers produce an explicit setup error instead of an empty lookup.
Addresses are never taken from the customer/sender, Groq output, or `.env`.
Do not commit directory exports or teammates' real addresses.

Unclassified cases display **Awaiting classification**. Unknown products,
conflicting existing `Team`, `Dept`, `Department`, or `Assigned Team` case values,
and unsafe/missing recipients display **Needs review** with a reason. Blocked
cases are not sent. Existing case rows and Agent 2 output are not rewritten by
routing. These planning statuses are shown in the terminal; delivery attempts
are tracked separately in Assignments.

### First command: inspect without side effects

From the existing checkout with your environment active:

```sh
source .venv/bin/activate
python -m complaint_router route --dry-run
```

This prints case ID, product, issue, team, recipient, status, and reason for every
case. It performs **no workbook or local state writes, no sends, and no Gmail
send authorization**. It does not create Assignments, recover pending writes,
open OAuth in a browser, acquire a writer lock, or save refreshed tokens. It uses
the existing Sheets token, refreshing it in memory if needed. If Sheets needs
new consent, run the previously documented `sheets init` separately, then retry
dry run. A dry run never turns into a send as a fallback.

### Authorize the Bank LLC sender while preserving existing credentials

1. In the same Google Cloud project as the existing Desktop OAuth client,
   ensure **Gmail API** remains enabled. In **Google Auth platform → Data Access**,
   retain the existing Gmail read-only and Sheets scopes and add
   `https://www.googleapis.com/auth/gmail.send`.
2. In **Audience → Test users**, include **bankllcmaryland@gmail.com** while the
   OAuth app is in Testing. Use this exact Google account for sending; it must
   be accessible to you. The application does not use aliases to bypass this check.
3. Verify the new token and delivery recovery files are ignored/untracked:

   ```sh
   git check-ignore -v .env config/gmail/credentials.json config/gmail/token.json config/sheets/token.json config/gmail-send/token.json config/sheets/state/probe/pending.json
   git ls-files -- .env config/gmail/credentials.json config/gmail/token.json config/sheets/token.json config/gmail-send config/sheets/state
   ```

   The first command must match every path; the second must print nothing.
4. After reviewing a dry run, use an actual case ID from that output for the
   first live assignment (replace `CASE_ID`):

   ```sh
   python -m complaint_router route --send --case-id CASE_ID
   ```

   On first use, choose **bankllcmaryland@gmail.com** in the browser. The new send
   authorization requests `gmail.send` plus `gmail.readonly` for account identity
   and Sent reconciliation. It reuses `config/gmail/credentials.json` and saves
   a separate private token at **`config/gmail-send/token.json`**. It never
   replaces the working Gmail read token or Sheets token. If the wrong account
   was chosen, the command stops before assignment writes/sends; remove **only**
   `config/gmail-send/token.json`, rerun the single-case command, and select the
   required sender. Keep `.env` and the other credential files unchanged.

After inspecting the first message and Assignments row, send all ready cases:

```sh
python -m complaint_router route --send
```

Each run verifies the sending account through Gmail's profile API before any
assignment is sent. The From header is fixed to
`Bank LLC Complaint Desk <bankllcmaryland@gmail.com>`. Only the validated directory
email goes in To; there are no Cc/Bcc recipients. The fixed template is:

```text
Subject: [{{case_id}}] {{team}} — {{issue_type}}

Hi {{team}},

Case ID: {{case_id}}
Product: {{product}}
Issue: {{issue_type}}
Summary: {{agent_2_summary}}

Severity: {{severity}}
Potential Compliance Risk: {{potential_compliance_risk}}
Review Required: {{python_computed_yes_or_no}}
Triage Reason: {{reported_impact_and_risk_rationales}}
Triage flags only — not verified compliance findings.

Proposed resolution — for team review
{{saved_draft_resolution_plan_including_draft_customer_reply}}

Requested action: Please review this case and investigate the reported issue.

Bank LLC Complaint Desk
```

A newly classified follow-up retains the case ID and prefixes the subject with
`[Update]`. It uses the updated Agent 2 summary. The new classified ID set must
strictly extend the sets of earlier routed notifications. A directory/summary
change alone does not authorize a second email for the same message set; such
conflicts are shown for review instead of automatically reassigning the case.

### Delivery record and uncertain-send recovery

Only the send path creates or extends **Assignments**. Existing rows/custom
columns are preserved. It stores notification ID, case ID, classified message
IDs, team, recipient, delivery status, Gmail sent-message ID, sent time, reason,
and the exact template fields/outbound Message-ID. Writes use literal string
cells and the existing private Sheets recovery journal.

The notification identifier is stable for the workbook, permanent case ID, and
sorted classified Gmail message set. It becomes the outbound MIME `Message-ID`
and is saved with the intended assignment **before** Gmail is called. A second
confirmed Sheets write reserves the send attempt with status **Sending**.
Gmail requests use no application-level retries. Only a confirmed Gmail response
or a verified Sent match permits status **Routed**. Unchanged routed assignments
are skipped; one new classified follow-up produces one update notification.

If delivery is uncertain, a later run searches Gmail Sent using
`rfc822msgid:` and verifies the outbound Message-ID, sender, recipient, subject,
and SENT label. A single confirmed match records its Gmail ID/time without
resending. No match, conflicting matches, or a failed lookup leaves **Needs
review**; the application never treats absence from search as proof of
non-delivery. Later runs may reconcile after Gmail indexing catches up. Until
an earlier notification is resolved, a newer update for that case is blocked.
The Gmail API has no transactional send-and-Sheets-write operation, so the
application conservatively favors manual review over a duplicate email.

Keep `config/sheets/state` after any interrupted command. A saved Gmail
confirmation in a pending Sheets journal can be recovered without another send.
A crash after reserving a send but before making it may still require review;
do not reset markers or delete rows to force another attempt. Review Gmail Sent
and the record locally. The existing one-writer-per-workbook rule applies:
use one Mac/writer and do not sort or structurally edit managed rows during
sending/recovery. The standalone routing command does not start a polling loop;
the optional worker described below runs the pipeline. The local dashboard is
separate and does not run that pipeline.

### Verification

```sh
python -m unittest discover -s tests -v
python -m pip check
```

Tests use fictional directory addresses and mocked Gmail/Sheets. They cover
the three mappings, invalid/missing/ambiguous recipients, wrong account,
side-effect-free dry run, one-case sending, unchanged deduplication, follow-up
updates, uncertain delivery/Sent reconciliation, preserved OAuth tokens, and
pending-write recovery. Existing inbox, intake, preview, classification, and
persistence tests are included. No live assignment emails were sent during
implementation; first perform the dry run, then the explicit single-case test.
See Google's [sending guide](https://developers.google.com/workspace/gmail/api/guides/sending),
[Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), and
[Sent search documentation](https://developers.google.com/workspace/gmail/api/guides/filtering).

## Polling worker

### Agent 3: draft a resolution plan without sending email

Agent 3 uses the existing `GROQ_API_KEY` and the configured Agent 2 model
(`CLASSIFY_MODEL`, falling back to `INTAKE_MODEL`). For each changed case it first
chooses a record type and search details, Python runs a read-only scoped lookup,
then Agent 3 makes a second completion call to draft from the returned evidence.
It uses Agent 2's latest product, issue, summary, supporting quote, source message
ID, and classified message IDs. Python validates the proposal and record citations
before saving it. No new credentials or OAuth scopes are required.

From the repository root on macOS:

```sh
source .venv/bin/activate
python -m pip install -e .
python -m complaint_router assess --save --case-id CASE_ID
```

Replace `CASE_ID` with an exact permanent ID from Complaint Summary. The
standalone command saves a proposal in Sheets and **sends no email**. Stop a
running worker before using this command: it shares the workbook writer lock.
Existing inbox, intake, classification, and routing commands remain available.

Agent 3 safely appends these columns to the existing case tab, preserving data:

| Column | Saved value |
| --- | --- |
| Draft Resolution Plan | Actions now, verification steps, conditional remedies, and a draft customer reply for human review |
| Assessed Message IDs | Classified Gmail message IDs used for the draft |
| Assessment Fingerprint | Hash of the exact case ID and Agent 2 classification, including evidence |
| Identity Status | Verified demo mapping, Verification Required, or Unlisted sender |
| Lookup Customer ID | Customer ID released only for a configured sender/verified alias |
| Candidate Customer ID | Unique claimed customer for identity verification; no ledger access |
| Lookup Status | Matched, Ambiguous account, No match, identity verification required, or evidence unavailable |
| Cited Record IDs | Validated JSON list drawn only from the records returned by the lookup tool |
| Lookup Evidence | Read-only lookup outcome, scoped synthetic records, and interpretation limits |
| Lookup Fingerprint | Hash of the local dataset version, original sender, and linked email inputs |
| Lookup Request | Exact structured record type and search details submitted to the read-only tool |

### Synthetic data setup and offline demo

For four different complaints from the **same sender**, see
[the exact same-sender live-demo emails and expected record IDs](docs/same-sender-live-demo.md).
The expanded fixture adds $180 Electronics and $62 Pharmacy records under
`DEMO-CUST-001`, plus that customer's own deposit account and personal loan.
Existing `CARD-TXN-104/105` are preserved; the approved new card IDs are
`CARD-TXN-106/107`. The January 2027 loan cycle is retained, and a separate
November 2026 cycle supports past-date live checks as of December 7, 2026.

Update an existing ignored dataset without replacing identities or old records:

```sh
python -m complaint_router demo-data expand
python -m complaint_router demo-data validate
python -m unittest discover -s tests -p 'test_same_sender.py' -v
```

Missing/null/blank optional filters are treated as unspecified, not invalid.
After sender/product scoping, distinct transaction or fee incidents on even one
account produce `Ambiguous incident`; identical matching posted charges can be
a coherent possible-duplicate set. Explicit loan `incident_id` values keep the
November and January due/payment/fee records separate. An amount/date fee match
expands only its own linked cycle. Unknown authorization, decline reasons, and
waiver eligibility remain unverified. Earlier-case references remain in the
original email text because the current schema has no related-case column.

All ledger data is fictional. The packaged fixture
`complaint_router/fixtures/synthetic_accounts.json` contains separate customer
and account directories plus card transaction/shipment, loan due/payment/fee,
and deposit fee records. Stable IDs include `DEMO-CUST-001`, `DEMO-CARD-1001`,
`CARD-TXN-101/102`, `CARD-SHIP-103`, `LOAN-DUE-201`, `LOAN-PMT-202`,
`LOAN-FEE-203`, and `BANK-FEE-301`. It also includes unrelated purchases, a
second card, and a similar purchase belonging to another customer.

Create local data **once** from the repository root:

```sh
source .venv/bin/activate
python -m pip install -e .
python -m complaint_router demo-data init
python -m complaint_router demo-data validate
```

The ignored local path is `config/synthetic/accounts.json`. Initialization checks
that it is Git-ignored and untracked **before writing**, uses owner-only file
permissions, and refuses to overwrite an existing dataset. The supplied demo
sender mappings for this checkout were seeded locally; they are not in tracked
fixtures, tests, or documentation. To initialize another checkout with your own
demo identities, substitute locally verified values for these fictional examples:

```sh
python -m complaint_router demo-data init \
  --card-sender card@example.com \
  --loan-sender loan@example.com \
  --deposit-sender deposit@example.com
```

Stop the worker before editing the dataset. Edit the ignored JSON locally to change sender mappings, add records, or add an
explicitly verified address to a customer's `verified_aliases` list. Keep IDs
stable and unique; every record must reference an account owned by its customer
and have a compatible product and ISO date. Amounts are decimal USD strings.
Re-run `demo-data validate` after editing. Do not add an alias merely because an
email claims it: verify it outside this demo first. No Gmail dot/plus aliases
are inferred automatically. Never commit local mappings or real ledger data.

Agent 3's lookup accepts only a relevant record type and optional `account_ref`,
`merchant`, `amount`, `start_date`, `end_date`, and `status` filters copied from
the complaint. Python binds identity from the original NEW_COMPLAINT sender
in Email Log, not a model argument or an email address mentioned in text.
An unlisted sender claiming a unique registered address gets a candidate
customer ID and **Verification Required**; the original sender is unchanged and
all ledger records are withheld. Ambiguous accounts, unknown identities, no
matches, and missing/invalid local data produce review outcomes without releasing
another customer's records. They still get a review plan and route to the team
selected from the existing Team Directory. A model/draft validation failure still
holds that case for retry as before.

Shipment ambiguity is evaluated **after** scoping to the verified demo customer
and filtering matching shipment records. A second card without a matching
shipment does not make the result ambiguous. One matching card returns its
shipment records; matching shipments on multiple cards return Ambiguous account
with records withheld. Date/status/account filters are applied before counting
the matching cards. Identity or account checks use the team's approved
verification process; teams must not request full account/card numbers by email.
Delivery plans and assignment emails contain shipment-specific guidance, including
that an ETA is not confirmed delivery, without duplicate-charge, loan-fee, or
waiver boilerplate. Unrelated delivery-plan guidance is rejected for retry.

The lookup policy version is included in the fingerprint, so this correction
refreshes old saved drafts when assessment next runs. Already-confirmed
assignments keep their notification IDs and are not resent. Lookup-era drafts
without an audited Lookup Request must be reassessed before a new send. Historical
requests were not stored by the earlier version; the new column records future
requests without changing the original sender or releasing unverified records.

Offline scenarios (all sender examples use `example.com`):

| Report | Sender and lookup details | Expected evidence |
| --- | --- | --- |
| Possible duplicate card charge | `card@example.com`, Demo Market, $75, December 3, 2026 | `CARD-TXN-101`, `CARD-TXN-102`; possible duplicate, not proof |
| Missing card delivery | `card@example.com`, shipment lookup (account reference optional when only one card has matching shipments) | `CARD-SHIP-103`; in transit, December 9 estimate, not delivery confirmation |
| Loan late fee | `loan@example.com`, loan payments and fees | Due December 1; receipt November 30, posting and $25 fee December 2; policy must be checked |
| Maintenance fee | `deposit@example.com`, deposit fees | `BANK-FEE-301`, $12 posted December 4; waiver eligibility unknown |
| Multiple accounts | `card@example.com`, no account/search details | Ambiguous account; records withheld for team review |
| No match | `card@example.com`, merchant Unknown Shop | No records; review plan still routed |

Run the exact offline demo/regression commands; these use temporary Sheets
storage, mocked Gmail/Groq, and no live emails or workbook writes:

```sh
python -m unittest discover -s tests -p 'test_account_lookup.py' -v
python -m unittest discover -s tests -p 'test_assess.py' -v
python -m unittest discover -s tests -p 'test_worker.py' -v
python -m unittest discover -s tests
```

For a later authorized live draft-only check, use an existing classified case:

```sh
python -m complaint_router assess --save --case-id CASE_ID
```

This calls Groq and saves the lookup outcome and updated proposal to Sheets but
sends no email. The worker retains the flow: Gmail intake → Agent 2 → Agent 3
lookup and draft → **one internal team email containing the evidence, plan,
preventive recommendation, and customer-reply draft for human review**. Lookup
fingerprints make dataset edits refresh a draft; they do not change notification
IDs or authorize resending an already-routed classified message set. Follow-ups
remain linked to the original case and produce one update when newly classified.
Customer sending, Agent 2 triage changes, and Streamlit changes are outside this
milestone. HTTP 429 backoff, recovery journals, and the writer lock remain active.

The proposal uses conditional language for unverified causes and remedies. It is
not an approved resolution. The customer reply is included only in the internal
team email for review; this backend does not send customer replies.

An unchanged assessment skips Groq entirely. A new follow-up or a changed Agent 2
summary/evidence makes the previous draft stale, even when the message IDs are
unchanged. Failed drafting preserves the previous proposal, keeps the case
eligible for retry, and holds only that case. The worker performs assessment in
Python after the existing LangGraph Agent 2 handoff and before routing. A
standalone `route --send` also requires a matching saved draft for every new
notification, and never calls Groq to create one. Dry run shows
`Awaiting resolution plan` if it is missing or stale.

The draft is frozen in the intended Assignments record before a send attempt.
Notification IDs still use the permanent case ID and classified message set:
backfilling or changing a draft does **not** resend an already-routed assignment.
A newly classified follow-up needs a fresh draft, then gets one `[Update]`
email under the same case ID. Existing directory mismatch and uncertain-send
review holds remain in force. The Sheets batched-read/429 backoff fix and the
single-writer lock remain active.

Run the targeted and complete credential-free tests:

```sh
python -m unittest discover -s tests -p 'test_assess.py'
python -m unittest discover -s tests -p 'test_worker.py'
python -m unittest discover -s tests -p 'test_routing.py'
python -m unittest discover -s tests -p 'test_sheets_requests.py'
python -m unittest discover -s tests
```

After local review, the live backend command is:

```sh
python -m complaint_router worker --once
```

This command **can send ready team assignments**. Implementation verification
used mocked services only: live Groq drafting, real workbook column updates, and
receipt of the plan-bearing team email still need an authorized live check.
Streamlit and `app.py` are unchanged.

### Run the worker

The worker reuses saved intake, the existing LangGraph Agent 2 handoff, and the
ordinary Python router, in that order. **It is a live pipeline:** it sends demo
email content to Groq, writes cases/classifications to Sheets, and sends ready
team assignment emails from Bank LLC. It can resume existing ready assignments,
not only cases first seen in the current cycle. Use your dedicated fictional
demo inbox and workbook.

Prerequisites are the same working Gmail read, Groq, Sheets, and Bank LLC sending
configuration documented above. Ensure Team Directory is ready and inspect
`route --dry-run` before starting the live worker. The sending account must be
`bankllcmaryland@gmail.com`; a different account stops setup without processing
or sending. Existing tokens are reused independently; no `.env` values or OAuth
scopes are changed by the implementation.

From the existing checkout:

```sh
cd "$HOME/Documents/bank-llc-complaint-router"
source .venv/bin/activate
python -m pip install -e .
python -m complaint_router worker --once
```

`--once` completes exactly one cycle and exits (status 1 if it reports errors).
To run immediately and then keep polling:

```sh
python -m complaint_router worker
```

There is no initial 15-second wait. After a completed cycle, the worker waits
15 seconds before the next one; it never overlaps its own cycles. Press **Ctrl+C**
to stop cleanly and release the workbook lock. Preserve local recovery files
after interruption or an error.

Each cycle does the following:

1. Verify the sending account and recover pending fixed-position Sheets writes.
2. List the inbox, including read messages, and fetch bodies only for unprocessed
   Gmail IDs. All unprocessed inbox messages are considered, without a newest-10
   cap that could strand older arrivals. Saved intake runs oldest first.
3. Resume classification from Sheets for all permanent cases, including cases
   whose original emails are outside the current inbox. The existing LangGraph
   saved-intake eligibility check calls the same shared Agent 2 classification
   function as the standalone command. Each case is checked once per cycle,
   after all that cycle's intake has been saved.
4. Hold every failed classification case out of routing for that cycle, even if
   it still has an older saved summary. Other successfully classified or unchanged
   cases may proceed. The held case is retried on the next cycle; no second
   classification attempt is made for it in the same cycle.
5. Reuse the router's stable notification IDs, intended-send records, fixed
   template, and Gmail Sent reconciliation. An idle rerun does not resend routed
   assignments; a classified follow-up sends one update for its original case.

Groq providers are created lazily. Already logged messages never call intake
again, and unchanged cases skip classification before any model call. Idle
cycles make zero Groq calls and send zero emails, though they still read Gmail
and Sheets to check for work. A Gmail inbox-read failure does not prevent
resuming valid saved work from Sheets. An uncertain local/Sheets write stops
further stages until it can be recovered on a subsequent cycle. Uncertain email
delivery stays under the router's review/reconciliation rules; it is never
automatically resent.

The worker holds the existing workbook writer lock for its entire session,
including waits. Stop it before using standalone intake save, classify save,
or route send against the same workbook. Dry run remains read-only and can be
used for inspection. Use one writer/Mac per workbook and never delete recovery
files to force another attempt.

Routine stage chatter is suppressed, including email subjects, recipients,
model prompts, and case summaries. Each completed cycle prints one short line:

```text
[timestamp] emails logged: 1 | cases classified: 1 | assignments sent: 1 | drafts saved: 1 | awaiting draft: 0 | needs review: 0 | awaiting classification: 0 | errors: 0
```

Counts describe confirmed new work in that cycle. Reconciled previous deliveries
are not counted as newly sent emails. Needs review and Awaiting classification
are separate case counts, not errors. Errors count failed operations, including
an uncertain send attempt; later polls keep an unresolved delivery under review
without automatically retrying the send. `--once` exits with status 1 for actual
errors, not for review/awaiting cases alone.

When an issue occurs, sanitized diagnostic lines precede the cycle summary:

```text
[classification] Error | case: CASE-example | Agent 2 evidence is not a verbatim quote from the cited linked email.
[routing] Held | case: CASE-example | Classification or resolution drafting failed; assignment held until retry.
```

Diagnostics identify intake, classification, or routing, and include a permanent
case ID when available. Only trusted application reasons and HTTP status codes
are shown; raw provider exceptions, email subjects/bodies, addresses, prompts,
and credentials are suppressed. A failed classification holds only that case
for retry. Continuous mode retries ordinary failures after the usual delay.
Stop the worker before using standalone save/send commands. Use
`python -m complaint_router route --dry-run` for a read-only routing inspection;
`worker --once` is a live processing command and can send ready assignments.
Sheets remains the record of completed work across worker restarts.

Worker Sheets reads are consolidated within each cycle: one
`spreadsheets.get` for tab metadata and one `spreadsheets.values.batchGet` for
Email Log, Complaint Summary, Team Directory (using its normalized actual tab
name), and Assignments when present. Unchanged cases reuse this snapshot.
Confirmed fixed-cell writes update the in-memory records; failed/uncertain
writes discard the cache and retain the existing recovery journal. A new poll
reads fresh data. Classification still rereads after a model call to detect
changes during inference. Structural changes can require another read.

Sheets HTTP 429 responses get at most **four attempts**, waiting 2, 4, then 8
seconds plus up to one second of jitter. A numeric `Retry-After` can extend each
wait to at most 30 seconds (90 seconds total waiting in the worst case).
Exhaustion reports the exact API operation, for example
`Google Sheets API spreadsheets.values.batchGet failed (HTTP 429); 4 attempts`,
and leaves unfinished work eligible for the next cycle. The original repeated
reads could exhaust quota at `spreadsheets.values.get`. This retry policy
applies only to explicit Sheets 429 rejections: uncertain write responses keep
their recovery journal, and Gmail sends are never automatically retried.

Verification uses fictional Gmail, Sheets, Groq, and delivery doubles. Tests
cover complaint -> one case/one email, an idle zero-call poll, a same-case
follow-up/update, failed-classification holds, work resumed outside the inbox,
delivery reconciliation, immediate polling, `--once`, Ctrl+C, and lock exclusion.
No live emails were sent during worker development. Run the full regression
suite with:

```sh
python -m unittest discover -s tests -v
python -m pip check
```

All standalone inbox, preview, demo, intake, classification, and routing commands
remain available. The read-only dashboard below can run alongside the worker.

## Local read-only Streamlit dashboard

The dashboard can combine the live tracker with a separate synthetic demo
workbook. The worker continues to use **only** `GOOGLE_SHEETS_SPREADSHEET_ID`.
Configure the additional dashboard source in the ignored local `.env`:

```dotenv
GOOGLE_SHEETS_SPREADSHEET_ID=YOUR_LIVE_WORKBOOK_ID
DEMO_GOOGLE_SHEETS_SPREADSHEET_ID=YOUR_SYNTHETIC_DEMO_WORKBOOK_ID
```

The supplied demo workbook is configured in this checkout. Do not replace the
live ID with the demo ID. If the demo variable is omitted/blank, the dashboard
loads only live cases; identical live/demo IDs are rejected to prevent double
counting. Both sources must be readable by the existing Sheets authorization.
No OAuth prompt, token persistence, workbook write, worker, model, or email
operation is triggered by dashboard interaction.

Each workbook's Email Log, Complaint Summary, and Assignments are joined
independently before combining. Cases and activity entries use source-aware keys,
so even overlapping case/message IDs cannot merge a live case with a synthetic
one. Synthetic rows, detail, activity entries, and the team queue are labeled
**Synthetic demo**. The product cards, complaint table, and team queues include
both sources. Team metrics count all cases assigned to each product's team;
confirmed-assignment totals remain separately labeled and deduplicate updates
within each workbook.

**Clear filters** resets dates, case status, product category, search, and team
queue filters. With 13 live and 250 demo cases, the total card and unfiltered
table show **263**. Counts are computed from saved records, not hard-coded.
The source caption shows the workbook breakdown. Manual and 15-second refreshes
read both sources using batched tab reads; if either source fails, the UI reports
the failing source and retains the last successful combined snapshot rather
than silently treating that workbook as empty.

**Time to Route · Live only** excludes every Synthetic demo case, even when it
has synthetic assignment timestamps. It measures original complaint receipt to
the first saved confirmed assignment and respects the main complaint filters.
The timing chart stays removed; this is a compact routing-overview summary.

Verify locally:

```sh
python -m unittest discover -s tests -p 'test_dashboard_sources.py' -v
python -m unittest discover -s tests -p 'test_dashboard.py' -v
python -m streamlit run app.py
```

`app.py` displays your existing real workbook from
`GOOGLE_SHEETS_SPREADSHEET_ID` in `.env`. It reuses the existing Sheets token.
Opening the app, filtering, selecting a case, automatic refresh, and manual
refresh **never run agents, call Groq, write to Sheets, recover writes, or send
email**. The app never authorizes Gmail sending or opens Google OAuth. It has
no worker/start/send buttons.

Install the dependency and launch from the repository root:

```sh
cd "$HOME/Documents/bank-llc-complaint-router"
source .venv/bin/activate
python -m pip install -e .
python -m streamlit run app.py
```

Open **http://127.0.0.1:8501** in your browser. The repository's
`.streamlit/config.toml` binds the server to loopback and disables usage
telemetry. This milestone does not publish or deploy anything. Press Ctrl+C in
the dashboard terminal to stop it; this does not stop a separately running worker.
If port 8501 is occupied, append `--server.port 8502` to the launch command and
use that local port instead.

The dashboard uses `persist_token=False, allow_authorization=False`: it may
refresh an existing Sheets token in memory but never writes it to disk. If
Sheets authorization or setup is missing, the app shows an error; perform the
existing Google setup in a separate terminal before reopening/refreshing. Do not
delete or replace working credentials. `.env`, all tokens, and workbook data
remain local and uncommitted.

### Ten-minute demo flow

1. **ResolveAI overview:** the forest-green header and sage background lead into
   four clickable cards in a 2×2 desktop grid: Total complaints, Credit Card,
   Loan, and Banking. Counts use distinct permanent case IDs within the selected
   Eastern original-receipt dates and case status; they remain independent of
   category/search selections. Cards stack on narrow screens.
   Clicking a card synchronizes the category dropdown; Total clears the category.
2. **Classified complaints:** use the full-width search above the category
   dropdown to search by case ID or any linked email subject, including a receipt.
   The table shows one row per case: actual Case ID, original complaint email
   subject, a colored classification badge, and current routing status. The count below
   shows filtered X of total Y complaints. Search and category persist across
   automatic and manual refreshes. Unclassified/Unknown products appear in All.
3. **Case detail:** choose a case below the table. Show the full case ID, Agent 2 summary,
   supporting quote and source Gmail ID, linked email subjects/timestamps/intake
   decisions, receiving team, current routing status, confirmed send time when
   recorded, and assignment history. Banking classification and Banking Services
   routing are separate facts: a Banking case can still be Pending routing.
   The linked-email count makes it clear that
   multiple emails can belong to one permanent case ID.
4. If a separate worker saves a follow-up, watch the next data refresh update the
   queue. An earlier delivery remains visible in history while the current case
   waits for classification or routing. The dashboard itself never advances it.

The collapsed **Team routing overview** retains the emails/follow-ups/confirmed
assignment metrics, all three team counts (including zero), and the team/status
queue filters without crowding the main screen. Refresh and filtering remain
read-only; styling uses escaped saved text, not generated content or model calls.

**Date and case-status filters:** select a day/range using the original complaint
date picker, or clear it for all dates. Receipt timestamps are converted to
`America/New_York` before inclusive calendar-date comparison, including daylight
saving time. Follow-up dates never move a case into a new date bucket. Saved
`Status` values Closed/Resolved map to Resolved; other workflow values map to
Open. This is separate from delivery status and is not inferred from summaries.
The selected dates and case status apply to cards, table, status strip, and activity feed
and are preserved across manual/15-second refreshes. The feed also respects
the category and search selections. The collapsed routing queue also respects
the date/case-status scope; its aggregate workbook metrics remain labeled
workbook-level diagnostics.

The compact strip separates **Case status** (Open, Resolved) from **Routing**
(Awaiting routing, Routed, Needs review), counting unique permanent IDs. Awaiting
routing includes unclassified cases, unsent classifications, and pending updates;
Needs review includes uncertain delivery. A new follow-up is still one existing
case. The table displays **Update pending** when a previously delivered case has
a newer linked version awaiting classification or delivery. Earlier confirmation
stays in the case history; it never makes the new version appear Routed.

Below the table, full-width **Recent activity** lists the five newest saved complaint/follow-up receipt and
confirmed-assignment events, newest first, using Eastern timestamp labels. It
does not invent classification/resolution timestamps that Sheets does not store.
Click an event to open its case without changing the active filters. No routing
duration chart or case-detail duration metrics are displayed; saved event and send
timestamps remain visible. A compact **Time to Route · Live only** summary in the
routing overview uses original receipt to first confirmed assignment, excluding
all synthetic demo records.

Case detail reads **Draft Resolution Plan** from the exact selected Complaint
Summary case ID and displays its literal formatting under **Draft · Requires
human review.** A missing column or empty cell shows **No resolution plan drafted
yet.** Displaying or refreshing a saved draft never invokes Agent 3 or writes
to the workbook.

Full email bodies, sender addresses, and assignment recipient columns are not
included in the dashboard projection. Visible summaries, subjects, evidence,
and reasons also mask email-address text. The overview exposes aggregate counts;
it does not show personal addresses. Case details display only the requested
saved evidence and metadata, not full email bodies.

### How saved statuses and counts are derived

The reader locates `Email Log`, `Complaint Summary`, and `Assignments` by the same
case/space normalization used for the directory lookup, then reads their actual
headers. Joins use exact permanent case IDs and Gmail message IDs; sender or
thread similarity never merges cases. Missing/ambiguous tabs or required headers
are explicit data/setup errors. An absent Assignments tab is allowed before the
first delivery, without creating it.

| Queue status | Saved evidence |
| --- | --- |
| Awaiting classification | A linked NEW_COMPLAINT/FOLLOW_UP ID is absent from the saved classified ID set, or classification fields have not been saved |
| Pending routing | All eligible linked IDs are classified, but no matching latest-version delivery is confirmed |
| Routed | A matching latest-version assignment has status Routed, a Gmail sent-message ID, and the mapped team; any recorded template fields must agree |
| Delivery uncertain | A saved Sending/Delivery uncertain attempt is unresolved; its saved reason is shown |
| Needs review | A saved review reason, invalid confirmation, unknown product, conflicting department, or inconsistent case evidence requires attention |

Assignment updates are counted by unique case ID, not notification rows. The
overview's confirmed-assignment count includes a case with an earlier successful
delivery even while a follow-up is pending. Team counts use that case's **latest
confirmed team**, so each case contributes once. Current-version queue status
can therefore be Pending routing or Awaiting classification while an earlier
delivery still contributes to the confirmed-delivery metrics. History preserves
all attempts and updates.

The main view is a [Streamlit fragment](https://docs.streamlit.io/develop/api-reference/execution-flow/st.fragment)
that refreshes approximately every 15 seconds while the browser session is active.
**Refresh** reads immediately. Filter/selection interactions reuse the current
snapshot until the next refresh is due. The app shows the **last successful
data refresh** separately from **Last recorded activity**, derived from saved
received/activity/sent timestamps (displayed as ISO timestamps with UTC offsets).

The current worker persists no heartbeat or cycle-event table. The dashboard
therefore does **not** claim it is Running; case/email activity is not a worker
heartbeat. On a Sheets read error, an error banner appears and the last good
snapshot remains visible with a stale-data warning. Before any successful read,
the app shows no metrics instead of presenting a failed read as an empty workbook.
An initialized, successfully read empty workbook correctly shows zero counts.

### Dashboard verification

```sh
python -m unittest discover -s tests -v
python -m pip check
```

Fixtures cover a new complaint, a follow-up, classification without delivery,
confirmed delivery, update deduplication, exact-ID joins, filters, recorded
uncertainty, and zero-count teams. Streamlit AppTest exercises filtering and
refresh, including a failed refresh retaining the last snapshot. Tests block
Groq/Gmail initialization, verify no Sheets writes, and ensure personal/body
columns are discarded. A live read and local UI smoke check verified the real
workbook without starting agents or sending email.

## Team workflow

From the repository directory, start each change from the latest `main`:

```sh
git switch main
git pull --ff-only origin main
git switch -c feature/your-change
# Make your changes, then run the test.
python -m unittest discover -s tests -v
git add path/to/changed-file
git commit -m "Describe your change"
git push -u origin feature/your-change
```

On [GitHub](https://github.com/ShomritaSingha/bank-llc-complaint-router), open
**Pull requests → New pull request**, choose `main` as the base and your feature
branch as the compare branch, and request a teammate's review.

Anyone can view and clone this public repository. Teammates need collaborator
access to push branches directly; the owner will add them after receiving their
GitHub usernames. Until then, teammates can fork the repository and open a pull
request from their fork into this repository's `main`.

Keep API keys, local configuration, Gmail OAuth credentials, token files, and
real complaint data out of commits. `.gitignore` covers common local secret
filenames, but always review `git diff --cached` before committing.
