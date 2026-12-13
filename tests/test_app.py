import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config  # noqa: E402


def make_fake_client():
    fake = MagicMock()
    fake.test_login.return_value = (True, None)
    fake.count_unread.return_value = 0
    return fake


class AppRouteTestCase(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="voice_email_test_app_")
        config.Config.DATABASE_PATH = os.path.join(tmp_dir, "test.db")
        config.Config.SECRET_KEY = "test-secret-key"

        import app as app_module
        import database
        self.app_module = app_module
        database.init_db()
        self.app_module.app.testing = True
        self.client = self.app_module.app.test_client()

    def voice_login(self, email="voice@gmail.com", password="hunter2", provider=None):
        """Drive a full voice login (email/provider, password, explicit
        'log in') through /api/command, mirroring what login.js does."""
        fake_client = make_fake_client()
        with patch("conversation.EmailClient", return_value=fake_client):
            self.client.post("/api/command", json={"transcript": f"my email is {email}"})
            if provider:
                self.client.post("/api/command", json={"transcript": provider})
            self.client.post("/api/command", json={"transcript": password})
            resp = self.client.post("/api/command", json={"transcript": "log in"})
        return resp, fake_client

    # -- page rendering / auth gating -------------------------------------

    def test_login_page_loads_when_logged_out(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"login-panel", resp.data)
        self.assertIn(b"mic-button", resp.data)

    def test_dashboard_redirects_to_login_when_logged_out(self):
        resp = self.client.get("/dashboard", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/"))

    def test_login_page_redirects_to_dashboard_when_already_logged_in(self):
        self.voice_login()
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/dashboard"))

    def test_dashboard_loads_when_logged_in(self):
        self.voice_login()
        resp = self.client.get("/dashboard")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"mic-button", resp.data)
        self.assertIn(b"inbox-panel", resp.data)

    def test_settings_and_help_pages_load(self):
        self.assertEqual(self.client.get("/settings").status_code, 200)
        self.assertEqual(self.client.get("/help").status_code, 200)

    def test_status_when_logged_out(self):
        resp = self.client.get("/api/status")
        data = resp.get_json()
        self.assertFalse(data["authenticated"])

    # -- voice login through /api/command, including the confirm step ------

    def test_voice_login_requires_explicit_confirmation(self):
        fake_client = make_fake_client()
        with patch("conversation.EmailClient", return_value=fake_client) as mock_ctor:
            self.client.post("/api/command", json={"transcript": "my email is voice@gmail.com"})
            resp = self.client.post("/api/command", json={"transcript": "hunter2"})
        self.assertFalse(resp.get_json()["authenticated"])
        mock_ctor.assert_not_called()  # password alone must not attempt login

    def test_voice_login_full_flow_succeeds_and_sets_cookie(self):
        resp, fake_client = self.voice_login()
        data = resp.get_json()
        self.assertTrue(data["authenticated"])
        self.assertIn("login successful", data["reply"].lower())
        self.assertIn("last_email=voice@gmail.com", resp.headers.get("Set-Cookie", ""))

    def test_multiple_transcript_alternatives_recover_a_truncated_top_guess(self):
        """End-to-end regression test (real HTTP request/response) for a
        reported bug: the browser's top speech-recognition guess mangled
        a name into just a trailing number."""
        resp = self.client.post("/api/command", json={
            "transcripts": ["20 at gmail dot com", "chukwu 20 at gmail dot com"],
        })
        self.assertIn("chukwu20@gmail.com", resp.get_json()["reply"])

    def test_legacy_single_transcript_field_still_accepted(self):
        resp = self.client.post("/api/command", json={"transcript": "help"})
        self.assertEqual(resp.status_code, 200)

    # -- typed login --------------------------------------------------------

    def test_typed_login_missing_fields(self):
        resp = self.client.post("/login", data={"email": "", "app_password": ""}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Please enter a valid email address", resp.data)

    def test_typed_login_unrecognized_provider(self):
        resp = self.client.post(
            "/login",
            data={"email": "someone@unknownmailhost.example", "app_password": "xxxx", "provider": ""},
            follow_redirects=True,
        )
        self.assertIn(b"could not recognize your email provider", resp.data)

    def test_typed_login_success_redirects_to_dashboard(self):
        fake_client = make_fake_client()
        with patch("conversation.EmailClient", return_value=fake_client):
            resp = self.client.post(
                "/login",
                data={"email": "typed@gmail.com", "app_password": "abcd efgh ijkl mnop", "provider": ""},
                follow_redirects=False,
            )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/dashboard"))
        self.assertIn("last_email=typed@gmail.com", resp.headers.get("Set-Cookie", ""))

        status = self.client.get("/api/status").get_json()
        self.assertTrue(status["authenticated"])
        self.assertEqual(status["email"], "typed@gmail.com")

    def test_typed_login_failure_shows_error_and_stays_on_login_page(self):
        bad_client = make_fake_client()
        bad_client.test_login.return_value = (False, "I could not log in with that email and app password.")
        with patch("conversation.EmailClient", return_value=bad_client):
            resp = self.client.post(
                "/login",
                data={"email": "typed@gmail.com", "app_password": "wrong", "provider": ""},
                follow_redirects=True,
            )
        self.assertIn(b"Login failed", resp.data)
        status = self.client.get("/api/status").get_json()
        self.assertFalse(status["authenticated"])

    def test_typed_login_then_voice_commands_work_on_same_session(self):
        """A user who logs in by typing should be able to immediately
        continue by voice on the dashboard -- both paths populate the
        exact same session."""
        fake_client = make_fake_client()
        fake_client.fetch_inbox_summary.return_value = [
            {"uid": "1", "from_name": "Ada", "from_email": "ada@example.com",
             "subject": "Hi", "date": "", "seen": True},
        ]
        with patch("conversation.EmailClient", return_value=fake_client):
            self.client.post(
                "/login",
                data={"email": "typed@gmail.com", "app_password": "abcd", "provider": "gmail"},
            )
            resp = self.client.post("/api/command", json={"transcript": "read my inbox"})
        data = resp.get_json()
        self.assertTrue(data["authenticated"])
        self.assertIn("1 emails", data["reply"])

    def test_explicit_provider_choice_overrides_autodetect(self):
        """A gmail.com address explicitly submitted as 'yahoo' should be
        attempted against Yahoo's servers, not auto-detected as Gmail --
        the form's explicit choice always wins."""
        fake_client = make_fake_client()
        with patch("conversation.EmailClient", return_value=fake_client) as mock_ctor:
            self.client.post(
                "/login",
                data={"email": "someone@gmail.com", "app_password": "xxxx", "provider": "yahoo"},
            )
        used_provider_cfg = mock_ctor.call_args[0][2]
        self.assertEqual(used_provider_cfg["imap_host"], "imap.mail.yahoo.com")

    # -- remembered email ("last_email" cookie) ------------------------------

    def test_remembered_email_prefills_login_form(self):
        self.client.set_cookie("last_email", "returning@gmail.com")
        resp = self.client.get("/")
        self.assertIn(b'value="returning@gmail.com"', resp.data)
        self.assertIn(b"Not returning@gmail.com", resp.data)

    def test_remembered_email_included_in_status(self):
        self.client.set_cookie("last_email", "returning@gmail.com")
        data = self.client.get("/api/status").get_json()
        self.assertEqual(data["last_email"], "returning@gmail.com")

    def test_remembered_email_lets_password_skip_the_email_step(self):
        self.client.set_cookie("last_email", "returning@gmail.com")
        fake_client = make_fake_client()
        with patch("conversation.EmailClient", return_value=fake_client):
            first = self.client.post("/api/command", json={"transcript": "hunter2"})
            self.assertEqual(first.get_json()["state"], "awaiting_login_confirmation")
            resp = self.client.post("/api/command", json={"transcript": "log in"})
        data = resp.get_json()
        self.assertTrue(data["authenticated"])

    def test_forget_email_clears_cookie(self):
        self.client.set_cookie("last_email", "returning@gmail.com")
        resp = self.client.post("/forget-email", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        set_cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn("last_email=", set_cookie)
        # A deleted cookie is re-sent with an expiry in the past / empty value.
        self.assertTrue("Expires=" in set_cookie or set_cookie.startswith("last_email=;"))

    # -- logout --------------------------------------------------------------

    def test_logout_form_clears_session(self):
        self.voice_login()
        self.assertTrue(self.client.get("/api/status").get_json()["authenticated"])

        resp = self.client.post("/logout-form", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self.client.get("/api/status").get_json()["authenticated"])

    def test_dashboard_unreachable_after_logout(self):
        self.voice_login()
        self.client.post("/logout-form")
        resp = self.client.get("/dashboard", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
