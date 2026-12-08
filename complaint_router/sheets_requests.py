"""Bounded Sheets quota retries with sanitized API/operation diagnostics."""

import random
import time

from complaint_router.intake import ProcessingError


class SheetsRequestError(ProcessingError):
    def __init__(self, operation, status, attempts):
        self.operation = operation
        self.status = status
        self.attempts = attempts
        super().__init__(f"Google Sheets API {operation} failed (HTTP {status}); {attempts} attempts. Retry next cycle.")


def execute(request, operation, *, sleep=time.sleep, jitter=random.random):
    """Retry only explicit 429 rejections; never retry an uncertain transport write.

    Four attempts total, with 2/4/8 second exponential delays plus <=1s jitter.
    No generic retry wrapper is applied to Gmail or Groq.
    """
    for attempt in range(4):
        try:
            return request.execute()
        except Exception as error:
            status = getattr(getattr(error, "resp", None), "status", None)
            if not isinstance(status, int) or not 400 <= status <= 599:
                raise
            if status != 429 or attempt == 3:
                raise SheetsRequestError(operation, status, attempt + 1) from None
            # Respect a numeric Retry-After, but bound each pause to 30 seconds.
            try:
                retry_after = float(error.resp.get("retry-after", 0))
            except (ValueError, TypeError, AttributeError):
                retry_after = 0
            sleep(min(30, max(2 ** (attempt + 1) + jitter(), retry_after)))
