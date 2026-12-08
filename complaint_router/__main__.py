"""Run the starter or the read-only Gmail inbox checker."""

import argparse
import json
import sys


def positive_limit(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("limit must be a positive integer") from None
    if number < 1:
        raise argparse.ArgumentTypeError("limit must be a positive integer")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    demo_data = commands.add_parser("demo-data", help="Generate Git-ignored local synthetic account records")
    demo_data.add_argument("action", choices=["init", "validate", "expand"])
    demo_data.add_argument("--card-sender")
    demo_data.add_argument("--loan-sender")
    demo_data.add_argument("--deposit-sender")
    inbox = commands.add_parser("check-inbox", help="Read the demo Gmail inbox")
    inbox.add_argument("--watch", action="store_true", help="Poll every 15 seconds")
    intake = commands.add_parser("intake", help="Preview Agent 1 intake decisions")
    mode = intake.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="Send demo Gmail content to Groq")
    mode.add_argument("--demo", action="store_true", help="Run six offline MOCK fixtures")
    mode.add_argument("--save", action="store_true", help="Persist intake decisions in Google Sheets")
    intake.add_argument("--limit", type=positive_limit, default=10,
                        help="Newest inbox messages for live preview/save (default: 10)")
    intake.add_argument("--retry-message-id", help="Reconsider one saved, unlinked NEEDS_CLARIFICATION row; requires --save")
    sheets = commands.add_parser("sheets", help="Set up persistent case tracking")
    sheets.add_subparsers(dest="sheets_command", required=True).add_parser("init", help="Create tracking tabs safely")
    classify = commands.add_parser("classify", help="Classify saved cases with Agent 2")
    classify.add_argument("--save", action="store_true", required=True, help="Save validated classification to Sheets")
    assess = commands.add_parser("assess", help="Save Agent 3's draft resolution plan; sends no emails")
    assess.add_argument("--save", action="store_true", required=True)
    assess.add_argument("--case-id", required=True, help="Exact permanent case ID")
    route = commands.add_parser("route", help="Route classified cases without an LLM")
    route_mode = route.add_mutually_exclusive_group(required=True)
    route_mode.add_argument("--dry-run", action="store_true", help="Read and show plans; no writes or Gmail send authorization")
    route_mode.add_argument("--send", action="store_true", help="Send ready assignments from Bank LLC")
    route.add_argument("--case-id", help="Restrict routing to one exact permanent case ID")
    worker = commands.add_parser("worker", help="Run intake, classification, resolution drafting, and routing every 15 seconds")
    worker.add_argument("--once", action="store_true", help="Run one live cycle and stop")
    args = parser.parse_args()
    if args.command == "intake" and args.retry_message_id and not args.save:
        parser.error("--retry-message-id requires intake --save")
    if args.command == "demo-data":
        from complaint_router.account_lookup import seed_dataset, load_dataset
        from complaint_router.intake import ProcessingError
        mapping = {name: value for name, value in (("DEMO-CUST-001", args.card_sender),
                   ("DEMO-CUST-002", args.loan_sender), ("DEMO-CUST-003", args.deposit_sender)) if value}
        try:
            if args.action == "expand":
                from complaint_router.expand_demo import expand_local
                added, ids = expand_local()
                print(f"Synthetic records added: {added}. Existing mappings and records preserved.")
                print("Expansion record IDs: " + json.dumps(ids, sort_keys=True))
                return 0
            if args.action == "validate":
                if load_dataset() is None:
                    print("Local synthetic dataset is unavailable or invalid; no identities were printed.", file=sys.stderr)
                    return 1
                print("Local synthetic dataset is valid and Git-ignored. No identities were printed.")
                return 0
            seed_dataset(senders=mapping)
            print("Created Git-ignored config/synthetic/accounts.json. Demo identities were not printed.")
            return 0
        except (ProcessingError, ValueError) as error:
            print("Demo data setup failed; verify the ignored path and existing local dataset.", file=sys.stderr)
            return 1
    if args.command is None:
        print("Bank LLC complaint router is ready.")
        return 0
    if args.command == "intake":
        if args.save:
            if args.retry_message_id:
                from complaint_router.intake_retry import retry_command
                return retry_command(args.retry_message_id)
            from complaint_router.intake_save import save_command

            return save_command(args.limit)
        from complaint_router.intake_command import run_intake

        return run_intake(demo=args.demo, limit=args.limit)
    if args.command == "sheets":
        from complaint_router.intake_save import sheets_command

        return sheets_command()
    if args.command == "classify":
        from complaint_router.classify import classify_command

        return classify_command()
    if args.command == "route":
        from complaint_router.routing import route_command

        return route_command(dry_run=args.dry_run, case_id=args.case_id)
    if args.command == "assess":
        from complaint_router.assess import assess_command

        return assess_command(args.case_id)
    if args.command == "worker":
        from complaint_router.worker import worker_command

        return worker_command(once=args.once)

    from complaint_router.gmail_auth import connect
    from complaint_router.inbox import run_checks, timestamp

    try:
        print(f"[{timestamp()}] Connecting to Gmail...", flush=True)
        service = connect()
        try:
            account = service.users().getProfile(
                userId="me", fields="emailAddress"
            ).execute()["emailAddress"]
        except Exception as error:
            print(f"[{timestamp()}] Gmail account lookup failed ({type(error).__name__}). "
                  "Check your network, Gmail API access, and authorization.", file=sys.stderr)
            return 1
        print(f"Connected account: {account}", flush=True)
        return run_checks(service, watch=args.watch)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    except Exception as error:
        # Do not expose OAuth responses, credential contents, or request URLs.
        from complaint_router.gmail_auth import SetupError

        detail = str(error) if isinstance(error, SetupError) else (
            f"Gmail authorization failed ({type(error).__name__}). "
            "Check your network and Google OAuth setup; see README troubleshooting."
        )
        print(f"[{timestamp()}] {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
