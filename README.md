Warning: truncated output (original token count: 14122)
Total output lines: 1091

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
Agent 2 classifies saved cases with supporting evidence. Team routing uses fixed
Python rules. An optional polling worker runs intake, classification, and team
assignment delivery in order. A local read-only Streamlit dashboard displays
the saved workbook. Customer acknowledgments remain for later steps. Keep all demos fictional
and real complaint data out of this public repository.

## Architecture

The Python worker runs intake, classification, and routing in order and resumes
unfinished work from Sheets. LangGraph handles the **saved-intake eligibility
check and Agent 2 handoff**; polling, case persistence, recipient lookup, and
email delivery are ordinary Python.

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
    LG --> H["Agent 2 · Groq product, issue, summary, quoted evidence<br/>Python skips unchanged cases and validates output"]
    H -->|Save validated classification| G
    H -->|Current validated case| I["Python router · product-to-team rules, no LLM calls"]
    H -->|Classification fails| R["Hold this case; retry next worker cycle"]
    R --> B
    J[("Google Sheets · Team Directory")] -->|Unique matching team email| I

    I --> N["Python delivery guard<br/>Verify Bank LLC sender; skip unchanged notifications"]
    N -->|Persist intent before sending| L[("Google Sheets · Assignments")]
    L -->|Existing delivery state| N
    N -->|Ready notification with saved intent| S["Gmail send · Bank LLC Complaint Desk"]
    S --> K["Responsible team's inbox"]
    S -->|Confirmed Gmail sent-message ID and time| L
    S -->|Uncertain outcome; next run| U["Reconcile Gmail Sent by stable outbound ID<br/>Otherwise Needs review; no automatic resend"]
    U --> L

    G --> M["Streamlit dashboard · read-only saved records"]
    L --> M
```

- **Groq powers the two agents.** Python handles case IDs, recipient lookup, and email delivery; routing makes no LLM calls.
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
6. …4622 tokens truncated…*before** Gmail is called. A second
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
[timestamp] emails logged: 1 | cases classified: 1 | assignments sent: 1 | errors: 0
```

Counts describe confirmed new work in that cycle. Reconciled previous deliveries
are not counted as newly sent emails. Errors include failed stages and routing
items needing review. Continuous mode retries ordinary failures after the usual
delay. If errors persist, stop the worker and use the unchanged standalone
commands to inspect verbose intake/classification errors or routing dry-run
reasons. Sheets remains the record of completed work across worker restarts.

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
The selected dates and case status apply to cards, table, status strip, and chart
and are preserved across manual/15-second refreshes. The chart/feed also respect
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

Below the table, **Time to route** shows minutes from the original complaint's
receipt to its first confirmed assignment, with exact case IDs and team names
in chart tooltips. Follow-up update emails do not restart this timer. Cases
without valid receipt/confirmation times or with negative timing are omitted.
**Recent activity** lists the five newest saved complaint/follow-up receipt and
confirmed-assignment events, newest first, using Eastern timestamp labels. It
does not invent classification/resolution timestamps that Sheets does not store.
Click an event to open its case without changing the active filters. The panels
sit beside each other on desktop and stack on narrow screens.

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

### Optional Agent 3 assessment

After classification, stop the polling worker with Ctrl+C so the assessment
command can use the workbook's single-writer lock. Start with one case.

```sh
python -m complaint_router assess --save --case-id CASE-REPLACE-WITH-YOUR-ID
```

Omit `--case-id` to review all classified cases. Agent 3 sends the saved
classification and its supporting quote to Groq and adds assessment columns to
**Complaint Summary**. An unchanged case is skipped without a model call, and a
case awaiting classification is skipped until its linked emails are classified.
Run assessment again after classifying a follow-up to refresh its draft.
`ASSESS_MODEL` can override the model in the local environment.

The assessment proposes severity, potential compliance risk, a root-cause
hypothesis, verification steps, remediation, a customer response, and prevention.
All outputs require human review. The command sends no emails. The polling
worker continues to route assignments independently of this optional review.
