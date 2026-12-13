"""
app.py
-------
Flask application entry point for the Voice-Based Email System.

Run locally with:
    python app.py

The full step-by-step setup, testing and deployment guide is in the
accompanying Word document / README.md.

Route map:
    GET  /                  login screen (Figure 3.6) -- voice or typed;
                             redirects to /dashboard if already logged in
    POST /login              typed-login form submission
    POST /forget-email        clear the "remembered email" cookie
    GET  /dashboard          main voice command screen (Figures 3.5, 3.7,
                             3.8, 3.9 are states of this one page -- see
                             README "Design notes"); redirects to / if
                             not logged in
    GET  /settings           settings screen (Figure 3.10)
    POST /settings           save voice speed / default folder
    GET  /help                help screen (Figure 3.11)
    POST /api/command         main voice-turn endpoint (Figure 3.12/3.13)
    GET  /api/status           whether the browser's session is authenticated
    POST /api/logout           end the session (used by the dashboard's
                                Log Out control)
"""

import os

from flask import Flask, flash, get_flashed_messages, jsonify, redirect, render_template, request, session, url_for

import conversation
import database
from config import Config
from email_handler import detect_provider
from session_manager import session_store

REMEMBER_EMAIL_DAYS = 180


def create_app():
    application = Flask(__name__)
    application.config.from_object(Config)
    database.init_db()
    return application


app = create_app()


def _current_session():
    """Look up (but do not create) the VoiceSession for this browser."""
    return session_store.get(session.get("token"))


def _get_or_create_session():
    voice_session = _current_session()
    if voice_session is None:
        token, voice_session = session_store.create()
        session["token"] = token
        session.permanent = True
        last_email = request.cookies.get("last_email")
        if last_email:
            # Enables "just say your app password" for a returning user --
            # see conversation._handle_provide_email. This is only ever an
            # email address, never a password; nothing sensitive is stored
            # in the cookie.
            voice_session.context["remembered_email"] = last_email
    return voice_session


def _remember_email(response, email):
    response.set_cookie(
        "last_email", email,
        max_age=60 * 60 * 24 * REMEMBER_EMAIL_DAYS,
        httponly=True, samesite="Lax",
    )
    return response


# ------------------------------------------------------------------ pages --

@app.route("/")
def index():
    voice_session = _current_session()
    if voice_session and voice_session.email_address:
        return redirect(url_for("dashboard"))
    return render_template("index.html", last_email=request.cookies.get("last_email"))


@app.route("/dashboard")
def dashboard():
    voice_session = _current_session()
    if not (voice_session and voice_session.email_address):
        return redirect(url_for("index"))
    return render_template("dashboard.html", email=voice_session.email_address)


@app.route("/login", methods=["POST"])
def typed_login():
    """Log in by typing an email address and app password, as an
    alternative to speaking them (Part C of the deployment guide covers
    both). Both paths call the exact same conversation.attempt_login(),
    so a typed login and a voice login are indistinguishable to the rest
    of the system from this point on."""
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("app_password") or ""
    provider_choice = (request.form.get("provider") or "").strip().lower()

    if not email or "@" not in email:
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("index"))
    if not password:
        flash("Please enter your app password.", "error")
        return redirect(url_for("index"))

    provider_key = provider_choice if provider_choice in Config.PROVIDERS else detect_provider(email)
    if not provider_key:
        flash("We could not recognize your email provider. Please choose Gmail, "
              "Outlook, or Yahoo from the dropdown and try again.", "error")
        return redirect(url_for("index"))

    voice_session = _get_or_create_session()
    success, error = conversation.attempt_login(voice_session, email, provider_key, password)

    if not success:
        flash(f"Login failed: {error}", "error")
        return redirect(url_for("index"))

    flash("Logged in successfully.", "success")
    response = redirect(url_for("dashboard"))
    return _remember_email(response, email)


@app.route("/forget-email", methods=["POST"])
def forget_email():
    """Clear the remembered email address for this browser (a plain form
    so it works without JavaScript, consistent with the rest of the
    login screen)."""
    response = redirect(url_for("index"))
    response.delete_cookie("last_email")
    return response


@app.route("/logout-form", methods=["POST"])
def logout_form():
    """Non-JS fallback for logging out (the dashboard also offers 'log
    out' by voice, and its nav bar's Log out button calls /api/logout
    via fetch for a smoother in-page experience)."""
    token = session.get("token")
    voice_session = session_store.get(token)
    if voice_session and voice_session.email_address:
        database.clear_session_token(voice_session.email_address)
    session_store.destroy(token)
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


@app.route("/settings", methods=["GET"])
def settings_page():
    voice_session = _current_session()
    prefs = {"voice_speed": 1.0, "default_folder": "inbox"}
    logged_in = bool(voice_session and voice_session.email_address)
    if logged_in:
        user = database.get_user(voice_session.email_address)
        if user:
            prefs = {"voice_speed": user["voice_speed"], "default_folder": user["default_folder"]}
    return render_template("settings.html", prefs=prefs, logged_in=logged_in,
                            email=voice_session.email_address if voice_session else None)


@app.route("/settings", methods=["POST"])
def save_settings():
    voice_session = _current_session()
    try:
        voice_speed = float(request.form.get("voice_speed", 1.0))
    except ValueError:
        voice_speed = 1.0
    default_folder = request.form.get("default_folder", "inbox")
    if default_folder not in ("inbox", "sent", "trash"):
        default_folder = "inbox"

    if voice_session and voice_session.email_address:
        database.update_preferences(voice_session.email_address, voice_speed, default_folder)
        voice_session.voice_speed = voice_speed
        voice_session.default_folder = default_folder

    return redirect(url_for("settings_page"))


@app.route("/help")
def help_page():
    return render_template("help.html")


# -------------------------------------------------------------------- api --

@app.route("/api/command", methods=["POST"])
def api_command():
    payload = request.get_json(silent=True) or {}
    transcripts = payload.get("transcripts")
    if not transcripts:
        single = (payload.get("transcript") or "").strip()
        transcripts = [single] if single else []
    transcripts = [t.strip() for t in transcripts if t and t.strip()]

    voice_session = _get_or_create_session()

    if not transcripts:
        return jsonify({
            "reply": "I did not hear anything. Please try again.",
            "state": voice_session.state,
            "authenticated": bool(voice_session.email_address),
        })

    result = conversation.handle_command(voice_session, transcripts)

    if result.get("logout"):
        token = session.get("token")
        if voice_session.email_address:
            database.clear_session_token(voice_session.email_address)
        session_store.destroy(token)
        session.clear()
        result["state"] = "awaiting_login_email"
        result["authenticated"] = False
        return jsonify(result)

    result.setdefault("state", voice_session.state)
    result["authenticated"] = bool(voice_session.email_address)
    response = jsonify(result)
    if result.get("just_logged_in") and voice_session.email_address:
        response = _remember_email(response, voice_session.email_address)
    return response


@app.route("/api/status")
def api_status():
    voice_session = _current_session()
    return jsonify({
        "authenticated": bool(voice_session and voice_session.email_address),
        "email": voice_session.email_address if voice_session else None,
        "state": voice_session.state if voice_session else "awaiting_login_email",
        "voice_speed": voice_session.voice_speed if voice_session else 1.0,
        "last_email": request.cookies.get("last_email"),
    })


@app.route("/api/logout", methods=["POST"])
def api_logout():
    token = session.get("token")
    voice_session = session_store.get(token)
    if voice_session and voice_session.email_address:
        database.clear_session_token(voice_session.email_address)
    session_store.destroy(token)
    session.clear()
    return jsonify({"reply": "You have been logged out. Goodbye.", "authenticated": False,
                     "state": "awaiting_login_email"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
