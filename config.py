"""
config.py
---------
Central configuration for the Voice-Based Email System.

Values here implement the technology choices fixed in Chapter 1 (Scope of
the Study) and the security design in Chapter 3, Section 3.11:
  - Python 3.9+ / Flask
  - SQLite for storage
  - Gmail, Outlook and Yahoo as the supported providers (via IMAP/SMTP)
  - 1-hour session timeout, no passwords ever written to disk

Nothing secret should be hard-coded here. Values are read from environment
variables (see .env.example) with safe local-development fallbacks.
"""

import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load variables from a .env file next to this one (see .env.example).
# Using an explicit path (rather than a bare load_dotenv()) means this
# works the same way regardless of the current working directory the
# process was started from -- which matters once this runs under a WSGI
# server (e.g. PythonAnywhere) rather than `python app.py` locally.
load_dotenv(os.path.join(BASE_DIR, ".env"))


class Config:
    # --- Flask / session -------------------------------------------------
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-secret-change-this-in-production")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # The browser cookie only ever holds an opaque session token, never a
    # password -- see session_manager.py and Section 3.11 of the report.

    # --- Storage -----------------------------------------------------------
    DATABASE_PATH = os.environ.get(
        "DATABASE_PATH", os.path.join(BASE_DIR, "instance", "voice_email.db")
    )

    # --- Behaviour (Section 3.11 / Table 3.1) -------------------------------
    SESSION_TIMEOUT_SECONDS = int(os.environ.get("SESSION_TIMEOUT_SECONDS", 3600))  # 1 hour
    MAX_INBOX_FETCH = int(os.environ.get("MAX_INBOX_FETCH", 10))   # emails pulled per listing
    SPOKEN_SUMMARY_LIMIT = 5     # emails actually read aloud before "say a number for more"
    MAX_SPOKEN_BODY_CHARS = 600  # long emails are truncated for text-to-speech, shown in full on screen

    # --- Supported e-mail providers (Section 1.5 / Section 2.3.7) ----------
    # "folders" maps the system's three supported folders (Section 1.5:
    # "inbox, sent, trash") to each provider's real IMAP mailbox names,
    # which are not identical across providers.
    PROVIDERS = {
        "gmail": {
            "label": "Gmail",
            "domains": ["gmail.com", "googlemail.com"],
            "imap_host": "imap.gmail.com",
            "imap_port": 993,
            "smtp_host": "smtp.gmail.com",
            "smtp_port": 587,
            "folders": {
                "inbox": "INBOX",
                "sent": '"[Gmail]/Sent Mail"',
                "trash": '"[Gmail]/Trash"',
            },
        },
        "outlook": {
            "label": "Outlook / Hotmail",
            "domains": ["outlook.com", "hotmail.com", "live.com", "msn.com"],
            "imap_host": "outlook.office365.com",
            "imap_port": 993,
            "smtp_host": "smtp.office365.com",
            "smtp_port": 587,
            "folders": {
                "inbox": "INBOX",
                "sent": '"Sent Items"',
                "trash": '"Deleted Items"',
            },
        },
        "yahoo": {
            "label": "Yahoo Mail",
            "domains": ["yahoo.com", "yahoo.co.uk", "yahoo.co.in", "ymail.com", "rocketmail.com"],
            "imap_host": "imap.mail.yahoo.com",
            "imap_port": 993,
            "smtp_host": "smtp.mail.yahoo.com",
            "smtp_port": 587,
            "folders": {
                "inbox": "INBOX",
                "sent": "Sent",
                "trash": "Trash",
            },
        },
    }
