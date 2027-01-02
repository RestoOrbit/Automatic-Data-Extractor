"""Secure IMAP/SSL email inbox ingestor for extracting PDF attachments from back-office emails."""

import asyncio
import email
import html
import imaplib
import re
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header
from email.utils import parsedate_to_datetime

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_MAX_BODY_CHARS = 20_000
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TEXT_REPORT_HINT_RE = re.compile(
    r"(?:\blane\s+total\b.*(?:\baverage\s+time\b|\btotal\s+cars\b))|(?:\bshift\s*[12]\s+report\b.*\blane\s+total\b)",
    re.IGNORECASE | re.DOTALL,
)
_HME_DAY_REPORT_SUBJECT_RE = re.compile(
    r"\b(?:summary\s+)?day\s+report\b",
    re.IGNORECASE,
)
_HME_SUMMARY_BY_DAY_BODY_RE = re.compile(
    r"\bsummary\s+report\s+by\s+day\b(?!part)",
    re.IGNORECASE,
)
_HME_FULL_DAY_BODY_RE = re.compile(
    r"(?:^|\n)\s*(?:day\s+summary\s+report|day\s+report)\b",
    re.IGNORECASE,
)
_HME_SHIFT_1_OR_2_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:shift[\s_:#-]*[12]|daypart[\s_:#-]*[12]|dp[\s_:#-]*[12]|(?:1st|first|2nd|second)[\s_-]*shift)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_HME_NON_SHIFT12_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:shift|daypart|dp)[\s_:#-]*[3-9]\b",
    re.IGNORECASE,
)


def _looks_like_text_report(text: str) -> bool:
    """Return True if a plain-text body/attachment contains a supported text report (e.g. HME Shift Report)."""
    if not text:
        return False
    return bool(_TEXT_REPORT_HINT_RE.search(text))


def _is_hme_zoom_email(sender: str, subject: str) -> bool:
    """Return True only for HME ZOOM / HME ZOOM Nitro emails (never PAR POS or other senders)."""
    sender_lower = (sender or "").lower()
    subject_lower = (subject or "").lower()
    return (
        "hmeqsr.com" in sender_lower
        or "hme zoom" in sender_lower
        or "hme zoom" in subject_lower
    )


def _should_ignore_hme_email(sender: str, subject: str, body: str = "") -> bool:
    """Ignore full-day HME ZOOM 'Summary Day Report' and non-Shift-1/2 HME reports.

    All stores fetch only Shift 1 and Shift 2 HME ZOOM reports (Daypart 1 / Daypart 2 or Shift 1 / Shift 2).
    """
    if not _is_hme_zoom_email(sender, subject):
        return False

    if _HME_DAY_REPORT_SUBJECT_RE.search(subject or ""):
        return True
    if _HME_SUMMARY_BY_DAY_BODY_RE.search(body or ""):
        return True

    combined = f"{subject or ''}\n{body or ''}"
    if _HME_NON_SHIFT12_RE.search(combined) and not _HME_SHIFT_1_OR_2_RE.search(combined):
        return True
    if _HME_FULL_DAY_BODY_RE.search(body or "") and not _HME_SHIFT_1_OR_2_RE.search(combined):
        return True

    return False


@dataclass
class EmailPdfAttachment:
    """In-memory PDF or text-report attachment extracted from an email message."""

    filename: str
    content: bytes
    size_bytes: int
    content_type: str = "application/pdf"


@dataclass
class IngestedEmailMessage:
    """Email envelope metadata along with its plain-text body and PDF attachments."""

    uid: str
    message_id: str | None
    subject: str
    sender: str
    received_at: datetime | None
    body: str = ""
    recipients: list[str] = field(default_factory=list)
    attachments: list[EmailPdfAttachment] = field(default_factory=list)


def _html_to_text(raw_html: str) -> str:
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    cleaned = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    return "\n".join(" ".join(line.split()) for line in cleaned.splitlines() if line.strip())


def _extract_email_body(msg: email.message.Message) -> str:
    """Extract plain-text body (preferring text/plain, falling back to stripped text/html)."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        content_type = (part.get_content_type() or "").lower()
        if content_type not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        decoded = payload.decode(charset, errors="replace")
        if content_type == "text/plain":
            plain_parts.append(decoded)
        else:
            html_parts.append(decoded)

    if plain_parts:
        text = "\n".join(plain_parts).strip()
    elif html_parts:
        text = _html_to_text("\n".join(html_parts))
    else:
        text = ""

    return text[:_MAX_BODY_CHARS]


def _decode_mime_header(raw_value: str | None) -> str:
    if not raw_value:
        return ""
    decoded_parts: list[str] = []
    for part, charset in decode_header(raw_value):
        if isinstance(part, bytes):
            decoded_parts.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            decoded_parts.append(str(part))
    return "".join(decoded_parts).strip()


class EmailIngestor:
    """Fetches matching emails over IMAP and extracts PDF attachments in-memory."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _connect(self) -> imaplib.IMAP4:
        if self._settings.IMAP_USE_SSL:
            client: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                self._settings.IMAP_HOST,
                self._settings.IMAP_PORT,
                timeout=20,
            )
        else:
            client = imaplib.IMAP4(
                self._settings.IMAP_HOST,
                self._settings.IMAP_PORT,
                timeout=20,
            )
        client.login(self._settings.IMAP_USER, self._settings.IMAP_PASSWORD)
        return client

    def _poll_sync(
        self,
        mailbox: str,
        search_criteria: str,
        max_messages: int,
    ) -> list[IngestedEmailMessage]:
        if not self._settings.IMAP_USER or not self._settings.IMAP_PASSWORD:
            raise ValueError("IMAP_USER and IMAP_PASSWORD must be configured to poll email")

        results: list[IngestedEmailMessage] = []
        client = self._connect()
        try:
            status_code, _ = client.select(mailbox, readonly=not self._settings.IMAP_MARK_AS_READ)
            if status_code != "OK":
                raise RuntimeError(f"Failed to select IMAP mailbox '{mailbox}'")

            typ, data = client.uid("search", None, search_criteria)
            if typ != "OK" or not data or not data[0]:
                return results

            uids = data[0].split()
            # Process most recent messages up to max_messages
            target_uids = uids[-max_messages:]

            sender_filters = [
                part.strip().lower()
                for part in self._settings.IMAP_SENDER_FILTER.split(",")
                if part.strip()
            ]
            subject_filter = self._settings.IMAP_SUBJECT_FILTER.strip().lower()

            for uid_bytes in target_uids:
                uid_str = uid_bytes.decode("ascii", errors="ignore")
                fetch_typ, msg_data = client.uid("fetch", uid_bytes, "(RFC822)")
                if fetch_typ != "OK" or not msg_data:
                    continue

                raw_email = None
                for response_part in msg_data:
                    if isinstance(response_part, tuple):
                        raw_email = response_part[1]
                        break
                if not raw_email:
                    continue

                msg = email.message_from_bytes(raw_email)
                subject = _decode_mime_header(msg.get("Subject"))
                sender = _decode_mime_header(msg.get("From"))
                message_id = _decode_mime_header(msg.get("Message-ID")) or None
                recipients = [
                    _decode_mime_header(val)
                    for val in (msg.get_all("To", []) + msg.get_all("Delivered-To", []))
                    if val
                ]

                sender_lower = sender.lower()
                if sender_filters and not any(flt in sender_lower for flt in sender_filters):
                    continue
                if subject_filter and subject_filter not in subject.lower():
                    continue
                if _should_ignore_hme_email(sender, subject):
                    logger.info(
                        "hme_email_ignored",
                        uid=uid_str,
                        sender=sender,
                        subject=subject,
                        reason="full_day_or_non_shift_report_subject",
                    )
                    continue

                received_at = None
                raw_date = msg.get("Date")
                if raw_date:
                    try:
                        received_at = parsedate_to_datetime(raw_date)
                    except Exception:
                        received_at = None

                attachments: list[EmailPdfAttachment] = []
                text_attachments: list[EmailPdfAttachment] = []
                for part in msg.walk():
                    if part.is_multipart():
                        continue
                    content_type = (part.get_content_type() or "").lower()
                    filename = _decode_mime_header(part.get_filename())
                    disposition = (part.get("Content-Disposition") or "").lower()

                    is_pdf = (
                        content_type == "application/pdf"
                        or filename.lower().endswith(".pdf")
                        or ("attachment" in disposition and filename.lower().endswith(".pdf"))
                    )
                    if is_pdf:
                        payload = part.get_payload(decode=True)
                        if payload:
                            attachments.append(
                                EmailPdfAttachment(
                                    filename=filename or f"email_{uid_str}.pdf",
                                    content=payload,
                                    size_bytes=len(payload),
                                    content_type="application/pdf",
                                )
                            )
                        continue

                    is_txt_attachment = (
                        "attachment" in disposition or bool(filename)
                    ) and (
                        filename.lower().endswith(".txt")
                        or (content_type == "text/plain" and "attachment" in disposition)
                    )
                    if is_txt_attachment:
                        payload = part.get_payload(decode=True)
                        if payload:
                            text_attachments.append(
                                EmailPdfAttachment(
                                    filename=filename or f"email_{uid_str}.txt",
                                    content=payload,
                                    size_bytes=len(payload),
                                    content_type="text/plain",
                                )
                            )

                body = _extract_email_body(msg)

                if _should_ignore_hme_email(sender, subject, body):
                    logger.info(
                        "hme_email_ignored",
                        uid=uid_str,
                        sender=sender,
                        subject=subject,
                        reason="full_day_or_non_shift_report_body",
                    )
                    continue

                if not attachments:
                    matching_txt = [
                        att
                        for att in text_attachments
                        if _looks_like_text_report(att.content.decode("utf-8", errors="replace"))
                    ]
                    if matching_txt:
                        attachments = matching_txt
                    elif _looks_like_text_report(body):
                        body_bytes = body.encode("utf-8")
                        attachments = [
                            EmailPdfAttachment(
                                filename=f"email_{uid_str}_report.txt",
                                content=body_bytes,
                                size_bytes=len(body_bytes),
                                content_type="text/plain",
                            )
                        ]
                    elif text_attachments:
                        attachments = text_attachments

                if attachments:
                    results.append(
                        IngestedEmailMessage(
                            uid=uid_str,
                            message_id=message_id,
                            subject=subject,
                            sender=sender,
                            received_at=received_at,
                            body=body,
                            recipients=recipients,
                            attachments=attachments,
                        )
                    )
        finally:
            try:
                client.close()
            except Exception:
                pass
            try:
                client.logout()
            except Exception:
                pass

        return results

    def _mark_processed_sync(self, mailbox: str, uids: list[str]) -> None:
        if not uids:
            return
        client = self._connect()
        try:
            client.select(mailbox, readonly=False)
            for uid in uids:
                if self._settings.IMAP_MARK_AS_READ:
                    client.uid("store", uid, "+FLAGS", r"(\Seen)")
                if self._settings.IMAP_MOVE_PROCESSED_FOLDER:
                    copy_res = client.uid("copy", uid, self._settings.IMAP_MOVE_PROCESSED_FOLDER)
                    if copy_res[0] == "OK":
                        client.uid("store", uid, "+FLAGS", r"(\Deleted)")
            if self._settings.IMAP_MOVE_PROCESSED_FOLDER:
                client.expunge()
        finally:
            try:
                client.close()
            except Exception:
                pass
            try:
                client.logout()
            except Exception:
                pass

    async def fetch_pdf_emails(
        self,
        mailbox: str | None = None,
        search_criteria: str | None = None,
        max_messages: int | None = None,
    ) -> list[IngestedEmailMessage]:
        """Async wrapper around IMAP polling."""
        target_mailbox = mailbox or self._settings.IMAP_MAILBOX
        criteria = search_criteria or self._settings.IMAP_SEARCH_CRITERIA
        limit = max_messages or self._settings.POLL_MAX_MESSAGES_PER_RUN
        return await asyncio.to_thread(self._poll_sync, target_mailbox, criteria, limit)

    async def mark_messages_processed(self, uids: list[str], mailbox: str | None = None) -> None:
        """Mark processed UIDs as seen and optionally archive them."""
        if not uids:
            return
        target_mailbox = mailbox or self._settings.IMAP_MAILBOX
        await asyncio.to_thread(self._mark_processed_sync, target_mailbox, uids)

    async def test_connection(self) -> dict:
        """Verify IMAP credentials and connectivity without modifying messages."""
        if not self._settings.IMAP_ENABLED:
            return {"enabled": False, "connected": False, "reason": "IMAP_ENABLED=false"}
        if not self._settings.IMAP_USER or not self._settings.IMAP_PASSWORD:
            return {"enabled": True, "connected": False, "reason": "Missing IMAP credentials"}

        def _ping() -> dict:
            client = self._connect()
            try:
                typ, _ = client.select(self._settings.IMAP_MAILBOX, readonly=True)
                return {"enabled": True, "connected": typ == "OK", "mailbox": self._settings.IMAP_MAILBOX}
            finally:
                try:
                    client.logout()
                except Exception:
                    pass

        try:
            return await asyncio.to_thread(_ping)
        except Exception as exc:
            logger.warning("imap_health_check_failed", error=str(exc))
            return {"enabled": True, "connected": False, "error": str(exc)}
