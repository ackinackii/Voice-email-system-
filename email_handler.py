"""
email_handler.py
------------------
The "Email Protocol Module (IMAP/SMTP)" from Chapter 2, Section 2.3.2 and
Chapter 2, Sections 2.3.7.1-2.3.7.2. Wraps Python's built-in imaplib and
smtplib so the rest of the application never issues raw IMAP/SMTP
commands directly.

Object-oriented design (per Section 3.2, OOADM): EmailClient represents
"the email server that handles communication" as a single object with a
small, task-oriented interface (fetch_inbox_summary, fetch_message,
send_message, delete_message) that mirrors the nine use cases in
Figure 3.4.

IMAP messages are addressed by UID (via the IMAP `UID SEARCH` / `UID
FETCH` / `UID STORE` commands), not by sequence number. Sequence numbers
can silently shift when the mailbox changes (e.g. after a delete +
expunge), which would make "read email 3" refer to the wrong message
later in a session; UIDs stay stable for the life of the mailbox.
"""

import imaplib
import smtplib
import socket
import ssl
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr
import re

from config import Config


class EmailError(Exception):
    """Raised for any user-facing e-mail operation failure. The message is
    written to be spoken aloud by the text-to-speech engine, so it is kept
    short and free of jargon."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _decode(value):
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _strip_html(html):
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    return text.strip()


def detect_provider(email_address):
    """Return the provider key ('gmail' / 'outlook' / 'yahoo') for an
    e-mail address by its domain, or None if it isn't one of the three
    providers supported by this project (Section 1.5, Scope of the Study)."""
    if not email_address or "@" not in email_address:
        return None
    domain = email_address.split("@")[-1].lower()
    for key, cfg in Config.PROVIDERS.items():
        if domain in cfg["domains"]:
            return key
    return None


# ---------------------------------------------------------------------------
# EmailClient
# ---------------------------------------------------------------------------

class EmailClient:
    """One authenticated user's connection details for a single provider.
    A fresh IMAP/SMTP connection is opened and closed for every operation
    (rather than held open for the life of the session). This is simpler
    and more robust for a system of this scale: it avoids stale/idle
    connection bugs and matches how each voice command is already a
    short, self-contained request/response cycle."""

    def __init__(self, email_address, app_password, provider_cfg):
        self.email_address = email_address
        self.app_password = app_password
        self.cfg = provider_cfg

    # -- connection -------------------------------------------------------

    def _imap_connect(self):
        try:
            conn = imaplib.IMAP4_SSL(self.cfg["imap_host"], self.cfg["imap_port"], timeout=15)
        except (socket.gaierror, socket.timeout, OSError, ssl.SSLError):
            raise EmailError("I could not reach the mail server. Please check your internet connection.")
        try:
            conn.login(self.email_address, self.app_password)
        except imaplib.IMAP4.error:
            try:
                conn.logout()
            except Exception:
                pass
            raise EmailError("I could not log in with that email and app password.")
        return conn

    def test_login(self):
        try:
            conn = self._imap_connect()
        except EmailError as exc:
            return False, str(exc)
        try:
            conn.logout()
        except Exception:
            pass
        return True, None

    def _folder_name(self, folder_key):
        return self.cfg["folders"].get(folder_key, "INBOX")

    # -- reading ------------------------------------------------------------

    def count_unread(self, folder_key="inbox"):
        conn = self._imap_connect()
        try:
            conn.select(self._folder_name(folder_key), readonly=True)
            status, data = conn.search(None, "UNSEEN")
            if status != "OK" or not data or not data[0]:
                return 0
            return len(data[0].split())
        finally:
            self._safe_logout(conn)

    def fetch_inbox_summary(self, folder_key="inbox", limit=10):
        """Return the most recent `limit` messages as light-weight summary
        dicts (uid, from_name, from_email, subject, date, seen), without
        marking anything as read (BODY.PEEK)."""
        conn = self._imap_connect()
        try:
            conn.select(self._folder_name(folder_key), readonly=True)
            status, data = conn.uid("search", None, "ALL")
            if status != "OK" or not data or not data[0]:
                return []
            uids = data[0].split()
            uids = uids[-limit:][::-1]  # most recent first

            messages = []
            for uid in uids:
                status, msg_data = conn.uid(
                    "fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] FLAGS)"
                )
                if status != "OK" or not msg_data or msg_data[0] is None:
                    continue
                header_bytes = msg_data[0][1]
                msg = message_from_bytes(header_bytes)
                flags_raw = msg_data[0][0]
                flags_raw = flags_raw.decode(errors="ignore") if isinstance(flags_raw, bytes) else str(flags_raw)
                sender_name, sender_email = parseaddr(_decode(msg.get("From", "")))
                messages.append({
                    "uid": uid.decode() if isinstance(uid, bytes) else str(uid),
                    "from_name": sender_name or sender_email or "Unknown sender",
                    "from_email": sender_email,
                    "subject": _decode(msg.get("Subject", "")) or "(no subject)",
                    "date": msg.get("Date", ""),
                    "seen": "\\Seen" in flags_raw,
                })
            return messages
        finally:
            self._safe_logout(conn)

    def fetch_message(self, uid, folder_key="inbox", mark_seen=True):
        """Fetch one full message by UID. RFC822 (used when mark_seen=True)
        marks the message \\Seen as a side effect, same as a normal mail
        client opening a message; BODY.PEEK[] (mark_seen=False) does not."""
        conn = self._imap_connect()
        try:
            conn.select(self._folder_name(folder_key), readonly=False)
            uid_bytes = uid.encode() if isinstance(uid, str) else uid
            fetch_cmd = "(RFC822)" if mark_seen else "(BODY.PEEK[])"
            status, msg_data = conn.uid("fetch", uid_bytes, fetch_cmd)
            if status != "OK" or not msg_data or msg_data[0] is None:
                raise EmailError("I could not find that email. It may have been moved or deleted.")
            raw = msg_data[0][1]
            msg = message_from_bytes(raw)
            body = self._extract_body(msg)
            sender_name, sender_email = parseaddr(_decode(msg.get("From", "")))
            return {
                "uid": uid if isinstance(uid, str) else uid.decode(),
                "from_name": sender_name or sender_email or "Unknown sender",
                "from_email": sender_email,
                "subject": _decode(msg.get("Subject", "")) or "(no subject)",
                "date": msg.get("Date", ""),
                "body": body,
            }
        finally:
            self._safe_logout(conn)

    @staticmethod
    def _extract_body(msg):
        if msg.is_multipart():
            plain, html = None, None
            for part in msg.walk():
                content_type = part.get_content_type()
                disposition = str(part.get("Content-Disposition") or "")
                if "attachment" in disposition:
                    continue
                if content_type == "text/plain" and plain is None:
                    payload = part.get_payload(decode=True) or b""
                    plain = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                elif content_type == "text/html" and html is None:
                    payload = part.get_payload(decode=True) or b""
                    html = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            if plain and plain.strip():
                return plain.strip()
            if html:
                return _strip_html(html)
            return "(this email has no readable text content)"

        payload = msg.get_payload(decode=True)
        if payload is None:
            return str(msg.get_payload()).strip()
        text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
        if msg.get_content_type() == "text/html":
            return _strip_html(text)
        return text.strip()

    # -- writing --------------------------------------------------------------

    def send_message(self, to_address, subject, body):
        msg = EmailMessage()
        msg["From"] = self.email_address
        msg["To"] = to_address
        msg["Subject"] = subject or "(no subject)"
        msg.set_content(body)
        try:
            context = ssl.create_default_context()
            with smtplib.SMTP(self.cfg["smtp_host"], self.cfg["smtp_port"], timeout=15) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(self.email_address, self.app_password)
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            raise EmailError("I could not send the email because the login was rejected.")
        except smtplib.SMTPRecipientsRefused:
            raise EmailError("The recipient address was rejected by the mail server. Please check it and try again.")
        except smtplib.SMTPException:
            raise EmailError("I could not send the email due to a mail server error.")
        except (socket.gaierror, socket.timeout, OSError, ssl.SSLError):
            raise EmailError("I could not reach the mail server to send your email.")

    def delete_message(self, uid, folder_key="inbox"):
        conn = self._imap_connect()
        try:
            conn.select(self._folder_name(folder_key), readonly=False)
            uid_bytes = uid.encode() if isinstance(uid, str) else uid
            conn.uid("store", uid_bytes, "+FLAGS", "\\Deleted")
            conn.expunge()
        finally:
            self._safe_logout(conn)

    @staticmethod
    def _safe_logout(conn):
        try:
            conn.close()
        except Exception:
            pass
        try:
            conn.logout()
        except Exception:
            pass
