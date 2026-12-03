# Bank LLC complaint router

Our team is building a complaint-routing system for the fictional Bank LLC.
The eventual system will track demo complaints in Google Sheets and route them
to Card Services, Loan Servicing, or Banking Services.

Step 1 provides the starter package. Step 2 adds a read-only Gmail inbox checker
with desktop OAuth and an optional 15-second watch mode. It displays the connected
account, check time, total individual inbox messages (read and unread), and the
10 most recent messages with received times and subjects. Messages from the same
sender or conversation remain separate. No subject or sender search is required.

Classification, LLM keys, case IDs, Sheets, replies, agents, workers, and a
frontend remain for later steps. Keep all demos fictional and real complaint
data out of this public repository.

## macOS setup

Install Python 3.10 or newer and Git first. Copy and paste these commands into
Terminal:

```sh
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
cd /Users/shomritasingha/Documents/bank-llc-complaint-router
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

The total comes specifically from the INBOX label's `messagesTotal`, not a
thread count or list estimate. Message listing uses only `labelIds=["INBOX"]`,
with no sender, subject, unread, or complaint filters. All pages are read so
messages cannot be missed at a page boundary. Only IDs, Gmail's `internalDate`
received timestamp, and Subject metadata are requested; no bodies, attachments,
or snippets are fetched. The app sorts by `internalDate` rather than assuming
list response order. Metadata is cached in memory during watch, so subsequent
polls fetch metadata only for previously unseen IDs. Large inboxes can therefore
make the initial check slower; the 15-second delay starts after each check ends.
Times display in your Mac's local timezone with a UTC offset.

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
