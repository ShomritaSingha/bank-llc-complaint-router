"""Official Groq SDK adapter; no automatic mock fallback."""

from dataclasses import asdict
import json
import os
import subprocess

from complaint_router.intake import AGENT_1_SYSTEM_PROMPT, ProcessingError

DEFAULT_MODEL = "openai/gpt-oss-120b"


class GroqProvider:
    name = "Groq (LIVE)"

    def __init__(self):
        from dotenv import load_dotenv
        from groq import Groq

        ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", ".env"],
                                 capture_output=True, check=False)
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", ".env"],
                                 capture_output=True, check=False)
        if ignored.returncode != 0 or tracked.returncode != 1:
            raise ProcessingError(".env must be Git-ignored and untracked. Run from the repository root.")
        # Explicit project-local file; never override an existing shell setting.
        load_dotenv(dotenv_path=".env", override=False)
        if not os.environ.get("GROQ_API_KEY", "").strip():
            raise ProcessingError("Missing GROQ_API_KEY. Enter it locally in .env; see README.")
        self.model = os.environ.get("INTAKE_MODEL", DEFAULT_MODEL).strip()
        if not self.model:
            raise ProcessingError("INTAKE_MODEL is empty. Set it in .env or remove it to use the default.")
        self.client = Groq()

    def decide(self, email, candidates) -> str | None:
        return self.complete(AGENT_1_SYSTEM_PROMPT, {
            "email": asdict(email), "candidate_cases": candidates,
        })

    def complete(self, system_prompt, user_data) -> str | None:
        from groq import APIConnectionError, APIStatusError, AuthenticationError, RateLimitError

        try:
            completion = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_data, ensure_ascii=False)},
                ],
                stream=False,
                reasoning_effort="medium",
                max_completion_tokens=2048,
                response_format={"type": "json_object"},
            )
            return completion.choices[0].message.content
        except AuthenticationError:
            raise ProcessingError("Groq authentication failed. Check the key in your local .env.") from None
        except RateLimitError:
            raise ProcessingError("Groq rate limit reached. Wait and retry the preview later.") from None
        except APIConnectionError:
            raise ProcessingError("Cannot reach Groq. Check your network and retry.") from None
        except APIStatusError as error:
            raise ProcessingError(f"Groq request failed (HTTP {error.status_code}). Check model access and provider status.") from None
        except (IndexError, AttributeError):
            raise ProcessingError("Groq returned no final answer.") from None
