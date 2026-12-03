# Bank LLC complaint router

Our team is building a complaint-routing system for the fictional Bank LLC.
Later milestones will read complaints from a demo Gmail inbox, track cases in
Google Sheets, and route them to Card Services, Loan Servicing, or Banking
Services.

Step 1 provides an installable Python package, a working module entry point,
and one smoke test. Gmail, Sheets, LLMs, LangGraph, agents, workers, and a
frontend are outside this milestone. No real complaint data belongs in this
public repository.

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

The program prints exactly:

```text
Bank LLC complaint router is ready.
```

The test checks the entry point's exit code, exact output (including its newline),
and empty error output. Run `deactivate` when finished with the virtual environment.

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
