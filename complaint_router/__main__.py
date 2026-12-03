"""Run the starter or the read-only Gmail inbox checker."""

import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    inbox = commands.add_parser("check-inbox", help="Read the demo Gmail inbox")
    inbox.add_argument("--watch", action="store_true", help="Poll every 15 seconds")
    args = parser.parse_args()
    if args.command is None:
        print("Bank LLC complaint router is ready.")
        return 0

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
