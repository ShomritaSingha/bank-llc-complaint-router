"""CLI boundary: live data transfer is explicit; offline mode is never implicit."""

import sys

from complaint_router.intake import ProcessingError, run_preview


def run_intake(*, demo: bool, limit: int = 10) -> int:
    provider = None
    try:
        if demo:
            from complaint_router.intake_demo import MockProvider, demo_emails

            result = run_preview(demo_emails(), MockProvider())
        else:
            from complaint_router.gmail_auth import SetupError, connect
            from complaint_router.intake_gmail import read_newest_emails
            from complaint_router.intake_provider import GroqProvider

            provider = GroqProvider()  # Validate local configuration before OAuth.
            print("LIVE preview sends selected subjects, bodies, and sender-specific case context to Groq.", flush=True)
            try:
                service = connect()
                account = service.users().getProfile(userId="me", fields="emailAddress").execute()["emailAddress"]
                print(f"Connected account: {account}", flush=True)
                emails = read_newest_emails(service, limit)
            except SetupError as error:
                print(f"Gmail setup failed: {error}", file=sys.stderr)
                return 1
            except Exception as error:
                status = getattr(getattr(error, "resp", None), "status", None)
                reason = f"HTTP {status}" if status else type(error).__name__
                print(f"Gmail intake read failed ({reason}). Check authorization and network; "
                      "no preview completed.", file=sys.stderr)
                return 1
            result = run_preview(emails, provider)
        return 1 if result.errors else 0
    except KeyboardInterrupt:
        print("\nPreview stopped; temporary state discarded.")
        return 130
    except ProcessingError as error:
        print(f"Intake setup failed: {error}", file=sys.stderr)
        return 1
    except Exception:
        print("Intake failed. Check installed dependencies and provider configuration; "
              "no mock fallback was used.", file=sys.stderr)
        return 1
    finally:
        if provider is not None:
            provider.client.close()
