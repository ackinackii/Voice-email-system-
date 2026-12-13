"""
database.py
------------
SQLite data-access layer implementing the schema from Chapter 3, Section
3.10 "Database Design of Proposed System":

  Table 3.1  users             (user_id, voice_speed, default_folder,
                                 session_token, last_login, created_at)
  Table 3.2  command_history   (command_id, user_id, command_text,
                                 recognized_intent, success,
                                 processing_time_ms, timestamp)
  Table 3.3  settings          (setting_key, setting_value, description)

Every function opens a short-lived connection and closes it again. SQLite
connections are not safe to share across threads, and Flask's development
and production servers may both use multiple threads, so a "connect,
use, close" pattern per call is the simplest correct approach for an
application of this size (see the README for the reasoning).

No password is ever written by this module -- see Section 3.11,
requirement 4 ("the system does not store any passwords in the
database"). Only the opaque session token is persisted, and only for
bookkeeping (Table 3.1); the token that actually grants access lives in
server memory only (session_manager.py).
"""

import os
import sqlite3
from contextlib import contextmanager

from config import Config


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id         TEXT PRIMARY KEY,
    voice_speed     REAL DEFAULT 1.0,
    default_folder  TEXT DEFAULT 'inbox',
    session_token   TEXT,
    last_login      TIMESTAMP,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS command_history (
    command_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              TEXT,
    command_text         TEXT,
    recognized_intent    TEXT,
    success               BOOLEAN,
    processing_time_ms   INTEGER,
    timestamp             TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS settings (
    setting_key    TEXT PRIMARY KEY,
    setting_value  TEXT,
    description    TEXT
);
"""


@contextmanager
def get_connection():
    conn = sqlite3.connect(Config.DATABASE_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    # Note: foreign key ENFORCEMENT is intentionally left off (SQLite's
    # default). command_history.user_id legitimately logs commands spoken
    # before login succeeds (e.g. a failed password, or "help" on the
    # login screen), when no matching users row exists yet. The REFERENCES
    # clause in the schema still documents the relationship (Table 3.2).
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Create the database file and tables if they do not already exist."""
    os.makedirs(os.path.dirname(Config.DATABASE_PATH), exist_ok=True)
    with get_connection() as conn:
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------- users --

def upsert_user(user_id):
    """Ensure a users row exists for this e-mail address (idempotent)."""
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO users (user_id, created_at) VALUES (?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id) DO NOTHING",
            (user_id,),
        )


def update_login(user_id, session_token):
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET session_token = ?, last_login = CURRENT_TIMESTAMP "
            "WHERE user_id = ?",
            (session_token, user_id),
        )


def clear_session_token(user_id):
    with get_connection() as conn:
        conn.execute("UPDATE users SET session_token = NULL WHERE user_id = ?", (user_id,))


def get_user(user_id):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def update_preferences(user_id, voice_speed=None, default_folder=None):
    fields, values = [], []
    if voice_speed is not None:
        fields.append("voice_speed = ?")
        values.append(voice_speed)
    if default_folder is not None:
        fields.append("default_folder = ?")
        values.append(default_folder)
    if not fields:
        return
    values.append(user_id)
    with get_connection() as conn:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE user_id = ?", values)


# ------------------------------------------------------- command_history --

def log_command(user_id, command_text, recognized_intent, success, processing_time_ms):
    """Record one voice command, per Table 3.2. Used for task-completion /
    WER-adjacent analysis in testing -- see analyze_logs.py."""
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO command_history "
            "(user_id, command_text, recognized_intent, success, processing_time_ms) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, command_text, recognized_intent, bool(success), processing_time_ms),
        )


def get_command_history(user_id=None, limit=500):
    with get_connection() as conn:
        # Ordered by command_id (not timestamp): SQLite's CURRENT_TIMESTAMP
        # only has 1-second resolution, so commands logged within the same
        # second would otherwise tie; the autoincrement id is a reliable
        # insertion-order tiebreaker.
        if user_id:
            rows = conn.execute(
                "SELECT * FROM command_history WHERE user_id = ? "
                "ORDER BY command_id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM command_history ORDER BY command_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]


# -------------------------------------------------------------- settings --

def set_setting(key, value, description=""):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (setting_key, setting_value, description) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value",
            (key, value, description),
        )


def get_setting(key, default=None):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT setting_value FROM settings WHERE setting_key = ?", (key,)
        ).fetchone()
        return row["setting_value"] if row else default
