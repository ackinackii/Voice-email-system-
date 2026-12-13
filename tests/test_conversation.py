import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config  # noqa: E402
import conversation  # noqa: E402
import database  # noqa: E402
from session_manager import SessionStore  # noqa: E402


def make_fake_client():
    """A stand-in for email_handler.EmailClient with canned responses."""
    fake = MagicMock()
    fake.test_login.return_value = (True, None)
    fake.count_unread.return_value = 2
    fake.fetch_inbox_summary.return_value = [
        {"uid": "101", "from_name": "Alice Doe", "from_email": "alice@example.com",
         "subject": "Project update", "date": "Mon, 1 Jan 2026 10:00:00", "seen": False},
        {"uid": "102", "from_name": "Bob Smith", "from_email": "bob@example.com",
         "subject": "Meeting tomorrow", "date": "Mon, 1 Jan 2026 09:00:00", "seen": True},
    ]
    fake.fetch_message.return_value = {
        "uid": "101", "from_name": "Alice Doe", "from_email": "alice@example.com",
        "subject": "Project update", "date": "Mon, 1 Jan 2026 10:00:00",
        "body": "Here is the update you asked for.",
    }
    return fake


class ConversationTestCase(unittest.TestCase):
    def setUp(self):
        # Fresh, isolated database per test method -- see test_database.py
        # for why this is set directly on the Config class rather than via
        # an environment variable.
        tmp_dir = tempfile.mkdtemp(prefix="voice_email_test_conv_")
        config.Config.DATABASE_PATH = os.path.join(tmp_dir, "test.db")
        database.init_db()
        self.store = SessionStore()
        _, self.session = self.store.create()
        self.fake_client = make_fake_client()

    def login(self):
        """Drive the session through a successful login using the fake client,
        including the explicit 'log in' confirmation step."""
        with patch("conversation.EmailClient", return_value=self.fake_client):
            conversation.handle_command(self.session, "my email is john@gmail.com")
            conversation.handle_command(self.session, "hunter2 app password")
            result = conversation.handle_command(self.session, "log in")
        return result


class TestLoginFlow(ConversationTestCase):
    def test_successful_login(self):
        result = self.login()
        self.assertTrue(result.get("authenticated") is not False)
        self.assertEqual(self.session.state, "idle")
        self.assertEqual(self.session.email_address, "john@gmail.com")
        self.assertIn("login successful", result["reply"].lower())

    def test_password_step_does_not_log_in_by_itself(self):
        """Providing a password alone must NOT attempt the login -- an
        explicit 'log in' is required, mirroring the typed form's
        Log In button."""
        with patch("conversation.EmailClient", return_value=self.fake_client) as mock_ctor:
            conversation.handle_command(self.session, "my email is john@gmail.com")
            result = conversation.handle_command(self.session, "hunter2 app password")
        self.assertEqual(self.session.state, "awaiting_login_confirmation")
        self.assertIsNone(self.session.email_address)
        mock_ctor.assert_not_called()
        self.assertIn("log in", result["reply"].lower())

    def test_saying_something_else_at_confirmation_reprompts_without_trying(self):
        with patch("conversation.EmailClient", return_value=self.fake_client) as mock_ctor:
            conversation.handle_command(self.session, "my email is john@gmail.com")
            conversation.handle_command(self.session, "hunter2 app password")
            result = conversation.handle_command(self.session, "wait what")
        self.assertEqual(self.session.state, "awaiting_login_confirmation")
        mock_ctor.assert_not_called()
        self.assertFalse(result.get("success", True))

    def test_cancel_at_confirmation_restarts_login(self):
        with patch("conversation.EmailClient", return_value=self.fake_client) as mock_ctor:
            conversation.handle_command(self.session, "my email is john@gmail.com")
            conversation.handle_command(self.session, "hunter2 app password")
            result = conversation.handle_command(self.session, "cancel")
        self.assertEqual(self.session.state, "awaiting_login_email")
        mock_ctor.assert_not_called()
        self.assertIsNone(self.session.context.get("pending_password"))

    def test_unrecognized_provider_asks_for_it(self):
        result = conversation.handle_command(self.session, "my email is john at example dot org")
        self.assertEqual(self.session.state, "awaiting_provider")
        self.assertIn("provider", result["reply"].lower())

    def test_invalid_email_reprompts(self):
        result = conversation.handle_command(self.session, "asdkjhasd")
        self.assertEqual(self.session.state, "awaiting_login_email")
        self.assertFalse(result.get("success", True))

    def test_failed_login_returns_to_email_prompt(self):
        bad_client = make_fake_client()
        bad_client.test_login.return_value = (False, "I could not log in with that email and app password.")
        with patch("conversation.EmailClient", return_value=bad_client):
            conversation.handle_command(self.session, "my email is john@gmail.com")
            conversation.handle_command(self.session, "wrong password")
            result = conversation.handle_command(self.session, "log in")
        self.assertEqual(self.session.state, "awaiting_login_email")
        self.assertFalse(result.get("success", True))

    def test_remembered_email_shortcut_skips_straight_to_confirmation(self):
        """If the browser remembers a previous email (session.context set
        by app.py from the last_email cookie), saying something that
        ISN'T an email at the email prompt is treated as the password for
        the remembered account."""
        self.session.context["remembered_email"] = "returning@gmail.com"
        with patch("conversation.EmailClient", return_value=self.fake_client):
            result = conversation.handle_command(self.session, "hunter2 app password")
            self.assertEqual(self.session.state, "awaiting_login_confirmation")
            final = conversation.handle_command(self.session, "log in")
        self.assertEqual(self.session.email_address, "returning@gmail.com")
        self.assertIn("login successful", final["reply"].lower())


class TestSpellItOut(ConversationTestCase):
    def test_spell_trigger_and_successful_flow(self):
        result = conversation.handle_command(self.session, "spell it")
        self.assertEqual(self.session.state, "awaiting_spelled_email")
        self.assertIn("spell", result["reply"].lower())

        result = conversation.handle_command(
            self.session, "charlie hotel uniform kilo whiskey uniform at gmail dot com"
        )
        self.assertEqual(self.session.state, "awaiting_spelled_email_confirmation")
        # Read back as NATO words (charlie, hotel, uniform...), not bare
        # letters -- a spoken word is far more distinguishable by ear
        # than a spoken single letter, which is the whole point of
        # reading it back at all.
        self.assertIn("charlie, hotel, uniform, kilo, whiskey, uniform", result["reply"])

        with patch("conversation.EmailClient", return_value=self.fake_client):
            confirm_result = conversation.handle_command(self.session, "yes")
        self.assertEqual(self.session.state, "awaiting_login_password")
        self.assertIn("chukwu@gmail.com", confirm_result["reply"])

    def test_spell_reject_and_retry(self):
        conversation.handle_command(self.session, "spell it")
        conversation.handle_command(self.session, "c h i d i at gmail dot com")
        result = conversation.handle_command(self.session, "no")
        self.assertEqual(self.session.state, "awaiting_spelled_email")

    def test_spell_gibberish_asks_to_retry(self):
        conversation.handle_command(self.session, "spell it")
        result = conversation.handle_command(self.session, "uhh i don't know")
        self.assertFalse(result.get("success", True))
        self.assertEqual(self.session.state, "awaiting_spelled_email")


class TestMultiAlternativeRecovery(ConversationTestCase):
    """Regression tests for a real reported bug: the browser's speech
    recognizer's TOP guess would sometimes mangle a name down to just a
    trailing number (e.g. hearing only "20 at gmail dot com" instead of
    "chukwu 20 at gmail dot com"), and the old code only ever looked at
    that one top guess. handle_command now accepts a list of ranked
    alternative transcripts and picks the most complete usable one."""

    def test_top_guess_truncated_but_a_lower_ranked_alternative_is_complete(self):
        alternatives = [
            "20 at gmail dot com",                 # top guess: name dropped
            "chukwu 20 at gmail dot com",           # a lower-ranked guess: complete
        ]
        result = conversation.handle_command(self.session, alternatives)
        self.assertIn("chukwu20@gmail.com", result["reply"])
        self.assertEqual(self.session.context["pending_email"], "chukwu20@gmail.com")

    def test_a_syntactically_valid_top_guess_does_not_block_a_more_complete_one(self):
        """Specifically guards against a "first success wins" bug: '20 at
        gmail dot com' is ALREADY a syntactically valid email on its own
        (20@gmail.com), so a naive "first alternative that parses"
        approach would stop there and never consider the better one."""
        alternatives = ["20 at gmail dot com", "chukwu 20 at gmail dot com"]
        result = conversation.handle_command(self.session, alternatives)
        self.assertNotIn("is 20@gmail.com", result["reply"])  # i.e. NOT the truncated form
        self.assertIn("chukwu20@gmail.com", result["reply"])

    def test_single_string_still_works_unchanged(self):
        result = conversation.handle_command(self.session, "my email is chukwu@gmail.com")
        self.assertEqual(self.session.context["pending_email"], "chukwu@gmail.com")

    def test_failure_echoes_back_what_was_heard(self):
        result = conversation.handle_command(self.session, "twenty")
        self.assertFalse(result.get("success", True))
        self.assertIn("I heard", result["reply"])
        self.assertIn("twenty", result["reply"])
        self.assertIn("spell it", result["reply"])

    def test_idle_command_recovery_uses_a_better_alternative(self):
        self.login()
        alternatives = ["red my in box", "read my inbox"]
        result = conversation.handle_command(self.session, alternatives)
        self.assertIn("2 emails", result["reply"])


class TestReadingEmail(ConversationTestCase):
    def test_read_inbox(self):
        self.login()
        result = conversation.handle_command(self.session, "read my inbox")
        self.assertIn("2 emails", result["reply"])
        self.assertEqual(len(result["data"]["emails"]), 2)

    def test_read_specific_email(self):
        self.login()
        conversation.handle_command(self.session, "read my inbox")
        result = conversation.handle_command(self.session, "read email 1")
        self.assertIn("Alice Doe", result["reply"])
        self.assertEqual(self.session.context["selected_uid"], "101")

    def test_read_email_out_of_range(self):
        self.login()
        conversation.handle_command(self.session, "read my inbox")
        result = conversation.handle_command(self.session, "read email 9")
        self.assertFalse(result.get("success", True))

    def test_navigate_folder(self):
        self.login()
        result = conversation.handle_command(self.session, "go to sent folder")
        self.assertEqual(self.session.context["current_folder"], "sent")
        self.fake_client.fetch_inbox_summary.assert_called_with("sent", limit=10)


class TestComposeAndSend(ConversationTestCase):
    def test_full_compose_flow(self):
        self.login()
        r1 = conversation.handle_command(self.session, "compose new email")
        self.assertEqual(self.session.state, "awaiting_compose_recipient")

        r2 = conversation.handle_command(self.session, "jane at yahoo dot com")
        self.assertEqual(self.session.state, "awaiting_compose_subject")
        self.assertEqual(self.session.context["draft"]["to"], "jane@yahoo.com")

        r3 = conversation.handle_command(self.session, "skip")
        self.assertEqual(self.session.state, "awaiting_compose_body")

        r4 = conversation.handle_command(self.session, "please call me back today")
        self.assertEqual(self.session.state, "awaiting_send_confirmation")

        r5 = conversation.handle_command(self.session, "send")
        self.assertEqual(self.session.state, "idle")
        self.assertIn("sent successfully", r5["reply"].lower())
        self.assertIn("jane@yahoo.com", r5["reply"])  # confirms WHO it was sent to, not just that it worked
        self.fake_client.send_message.assert_called_once()
        args = self.fake_client.send_message.call_args[0]
        self.assertEqual(args[0], "jane@yahoo.com")

        for r in (r1, r2, r3, r4, r5):
            self.assertIsInstance(r["reply"], str)
            self.assertTrue(len(r["reply"]) > 0)

    def test_cancel_mid_compose(self):
        self.login()
        conversation.handle_command(self.session, "compose new email")
        conversation.handle_command(self.session, "jane at yahoo dot com")
        result = conversation.handle_command(self.session, "cancel")
        self.assertEqual(self.session.state, "idle")
        self.assertEqual(self.session.context["draft"], {})

    def test_unrecognized_confirmation_reprompts_without_sending(self):
        self.login()
        conversation.handle_command(self.session, "compose new email")
        conversation.handle_command(self.session, "jane at yahoo dot com")
        conversation.handle_command(self.session, "skip")
        conversation.handle_command(self.session, "hello there")
        result = conversation.handle_command(self.session, "maybe")
        self.assertEqual(self.session.state, "awaiting_send_confirmation")
        self.fake_client.send_message.assert_not_called()

    def test_compose_recipient_also_recovers_literal_at_symbol_case(self):
        """Regression test matching the exact screenshot: the bug also
        showed up when giving a compose recipient ('Vybz Centra
        20@gmail.com' -> the system replying 'Sending to
        20@gmail.com'), not just at login."""
        self.login()
        conversation.handle_command(self.session, "compose new email")
        result = conversation.handle_command(self.session, "Vybz Centra 20@gmail.com")
        self.assertIn("vybzcentra20@gmail.com", result["reply"])

    def test_reply_prefills_recipient_and_subject(self):
        self.login()
        conversation.handle_command(self.session, "read my inbox")
        conversation.handle_command(self.session, "read email 1")
        result = conversation.handle_command(self.session, "reply")
        self.assertEqual(self.session.state, "awaiting_compose_body")
        self.assertEqual(self.session.context["draft"]["to"], "alice@example.com")
        self.assertTrue(self.session.context["draft"]["subject"].startswith("Re:"))

    def test_reply_without_open_email_fails_gracefully(self):
        self.login()
        result = conversation.handle_command(self.session, "reply")
        self.assertFalse(result.get("success", True))
        self.assertEqual(self.session.state, "idle")


class TestDelete(ConversationTestCase):
    def test_delete_with_confirmation(self):
        self.login()
        conversation.handle_command(self.session, "read my inbox")
        r1 = conversation.handle_command(self.session, "delete email 2")
        self.assertEqual(self.session.state, "awaiting_delete_confirmation")

        r2 = conversation.handle_command(self.session, "delete")
        self.assertEqual(self.session.state, "idle")
        self.assertIn("deleted", r2["reply"].lower())
        self.assertIn("Bob Smith", r2["reply"])  # confirms WHOSE email was deleted, not just that it worked
        self.fake_client.delete_message.assert_called_once_with("102", "inbox")

    def test_delete_cancelled(self):
        self.login()
        conversation.handle_command(self.session, "read my inbox")
        conversation.handle_command(self.session, "delete email 1")
        result = conversation.handle_command(self.session, "cancel")
        self.assertEqual(self.session.state, "idle")
        self.fake_client.delete_message.assert_not_called()


class TestMiscIntents(ConversationTestCase):
    def test_help_before_login(self):
        result = conversation.handle_command(self.session, "help")
        self.assertIn("email address", result["reply"].lower())

    def test_help_after_login(self):
        self.login()
        result = conversation.handle_command(self.session, "help")
        self.assertIn("read my inbox", result["reply"].lower())

    def test_set_voice_speed(self):
        self.login()
        result = conversation.handle_command(self.session, "set voice speed to fast")
        self.assertEqual(result["voice_speed"], 1.3)
        self.assertEqual(self.session.voice_speed, 1.3)

    def test_logout_flags_result(self):
        self.login()
        result = conversation.handle_command(self.session, "log out")
        self.assertTrue(result.get("logout"))

    def test_unknown_command_logs_failure(self):
        self.login()
        conversation.handle_command(self.session, "what is the capital of France")
        history = database.get_command_history(user_id="john@gmail.com", limit=1)
        self.assertEqual(history[0]["recognized_intent"], "unknown")
        self.assertFalse(history[0]["success"])


if __name__ == "__main__":
    unittest.main()
