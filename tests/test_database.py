import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config  # noqa: E402
import database  # noqa: E402


class TestDatabase(unittest.TestCase):
    def setUp(self):
        # A brand-new database file for every single test method (not just
        # every module): Config.DATABASE_PATH is a class attribute, so we
        # set it directly here rather than via an environment variable --
        # env vars are only read once, at config.py's first import, which
        # is unreliable once other test modules may import it first.
        tmp_dir = tempfile.mkdtemp(prefix="voice_email_test_db_")
        config.Config.DATABASE_PATH = os.path.join(tmp_dir, "test.db")
        database.init_db()

    def test_upsert_and_get_user(self):
        database.upsert_user("john@gmail.com")
        user = database.get_user("john@gmail.com")
        self.assertIsNotNone(user)
        self.assertEqual(user["user_id"], "john@gmail.com")
        self.assertEqual(user["default_folder"], "inbox")
        self.assertEqual(user["voice_speed"], 1.0)

    def test_upsert_is_idempotent(self):
        database.upsert_user("jane@yahoo.com")
        database.upsert_user("jane@yahoo.com")
        # should not raise, and should still be exactly one row
        with database.get_connection() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE user_id = ?", ("jane@yahoo.com",)
            ).fetchone()["c"]
        self.assertEqual(count, 1)

    def test_update_login_and_clear_token(self):
        database.upsert_user("sam@outlook.com")
        database.update_login("sam@outlook.com", "abc123")
        user = database.get_user("sam@outlook.com")
        self.assertEqual(user["session_token"], "abc123")
        self.assertIsNotNone(user["last_login"])

        database.clear_session_token("sam@outlook.com")
        user = database.get_user("sam@outlook.com")
        self.assertIsNone(user["session_token"])

    def test_update_preferences(self):
        database.upsert_user("prefs@gmail.com")
        database.update_preferences("prefs@gmail.com", voice_speed=1.3, default_folder="sent")
        user = database.get_user("prefs@gmail.com")
        self.assertEqual(user["voice_speed"], 1.3)
        self.assertEqual(user["default_folder"], "sent")

    def test_log_command_and_history(self):
        database.upsert_user("logger@gmail.com")
        database.log_command("logger@gmail.com", "read my inbox", "read_inbox", True, 42)
        database.log_command("logger@gmail.com", "blah blah", "unknown", False, 10)

        history = database.get_command_history(user_id="logger@gmail.com")
        self.assertEqual(len(history), 2)
        # most recent first
        self.assertEqual(history[0]["command_text"], "blah blah")
        self.assertFalse(history[0]["success"])
        self.assertEqual(history[1]["recognized_intent"], "read_inbox")

    def test_settings_roundtrip(self):
        self.assertIsNone(database.get_setting("theme"))
        database.set_setting("theme", "dark", "UI theme")
        self.assertEqual(database.get_setting("theme"), "dark")
        database.set_setting("theme", "light")
        self.assertEqual(database.get_setting("theme"), "light")
        self.assertEqual(database.get_setting("missing_key", default="fallback"), "fallback")


if __name__ == "__main__":
    unittest.main()
