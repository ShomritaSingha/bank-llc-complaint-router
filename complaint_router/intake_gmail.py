"""Read selected Gmail bodies without fetching attachments or changing mail."""

import base64
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr
from html.parser import HTMLParser

from complaint_router.inbox import fetch_snapshot
from complaint_router.intake import Email


class HtmlText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
        elif tag in ("p", "br", "div", "li", "tr") and not self.hidden:
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "div", "li", "tr") and not self.hidden:
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def header(payload: dict, name: str) -> str:
    return next((item["value"] for item in payload.get("headers", [])
                 if item["name"].lower() == name.lower()), "")


def extract_body(payload: dict) -> str:
    def collect(part):
        if part.get("filename") or header(part, "Content-Disposition").lower().startswith("attachment"):
            return [], []
        if part.get("mimeType") in ("text/plain", "text/html"):
            data = part.get("body", {}).get("data")
            if data is None:  # Never request attachmentId content.
                return [], []
            info = Message()
            info["Content-Type"] = header(part, "Content-Type")
            charset = info.get_content_charset() or "utf-8"
            raw = base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
            try:
                text = raw.decode(charset, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            return ([text], []) if part["mimeType"] == "text/plain" else ([], [text])
        # Attached emails are not the customer's current message body.
        if part.get("mimeType") == "message/rfc822":
            return [], []
        plain, html = [], []
        for child in part.get("parts", []):
            child_plain, child_html = collect(child)
            plain.extend(child_plain)
            html.extend(child_html)
        return plain, html

    plain, html = collect(payload)
    if any(text.strip() for text in plain):
        return "\n".join(plain).strip()
    parser = HtmlText()
    parser.feed("\n".join(html))
    return "\n".join(line.strip() for line in "".join(parser.text).splitlines() if line.strip())


def read_newest_emails(service, limit: int | None = 10, *, skip_ids=None) -> list[Email]:
    # Step 2 already lists every INBOX message and sorts by received timestamp.
    newest = fetch_snapshot(service, {}).messages[:limit]
    emails = []
    for item in reversed(newest):
        if skip_ids is not None and item.id in skip_ids:
            continue
        data = service.users().messages().get(
            userId="me", id=item.id, format="full",
            fields="id,threadId,internalDate,payload",
        ).execute()
        payload = data.get("payload", {})
        sender = parseaddr(header(payload, "From"))[1].casefold()
        subject = str(make_header(decode_header(header(payload, "Subject")))).strip()
        emails.append(Email(data["id"], data["threadId"], sender,
                            int(data["internalDate"]), subject or "(No subject)", extract_body(payload)))
    return emails
