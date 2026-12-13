"""
conversation.py
------------------
The "brain" of the system: ties CommandParser (nlp_engine.py), EmailClient
(email_handler.py), VoiceSession (session_manager.py) and the database
together, one voice turn at a time.

handle_command() is the single entry point and directly implements the
Voice Command Processing Flowchart (Figure 3.12):

    speak -> STT (done in the browser) -> NLP determines intent
    -> intent recognized? -> execute email operation -> generate
       response -> TTS (done in the browser) -> user hears feedback
    -> not recognized -> ask user to repeat

Every dispatched intent maps to one function named `_handle_<intent>`.
Composing and sending an e-mail (Figure 3.13) is a chain of these
handlers moving the session through:

    idle --compose_email-->
    awaiting_compose_recipient --provide_recipient-->
    awaiting_compose_subject --provide_subject-->
    awaiting_compose_body --provide_body-->
    awaiting_send_confirmation --confirm_send/cancel--> idle
"""

import time

import database
from config import Config
from email_handler import EmailClient, EmailError, detect_provider
from nlp_engine import CommandParser, Intent, nato_spell_out

parser = CommandParser()

HELP_TEXT = (
    "Here is what you can say. Read my inbox. Read email, followed by a "
    "number. Compose new email. Reply. Delete this email. Go to inbox, "
    "sent, or trash. Settings. Or, log out."
)

SPEED_LABELS = {"slow": 0.75, "normal": 1.0, "fast": 1.3}


def handle_command(session, transcripts):
    """Parse and execute one voice turn, returning a dict with at least a
    'reply' key (text for the browser to speak) and a 'success' key (used
    only for the command_history log, per Table 3.2).

    `transcripts` may be a single string (every earlier caller, and every
    state where there's only one sensible reading of what was said) or a
    list of ranked alternative transcripts best-first (the browser's
    speech recognizer returns several guesses per utterance -- see
    nlp_engine.CommandParser.parse). Only the top-ranked transcript is
    ever written to command_history; trying the alternatives is entirely
    nlp_engine's job, for the handful of states where it can tell whether
    a candidate actually worked."""
    if isinstance(transcripts, str):
        transcripts = [transcripts]
    transcripts = [t for t in (transcripts or []) if t]
    top_raw = transcripts[0] if transcripts else ""

    start = time.perf_counter()
    intent = parser.parse(transcripts, session.state)
    result = _dispatch(session, intent)
    elapsed_ms = int((time.perf_counter() - start) * 1000)

    database.log_command(
        user_id=session.email_address or "anonymous",
        command_text=top_raw,
        recognized_intent=intent.name,
        success=result.get("success", True),
        processing_time_ms=elapsed_ms,
    )
    return result


def _dispatch(session, intent):
    handler = globals().get(f"_handle_{intent.name}", _handle_unknown)
    try:
        return handler(session, intent)
    except EmailError as exc:
        return {"reply": str(exc), "success": False}
    except Exception:
        # Last line of defence: the voice loop must never die silently.
        return {
            "reply": "Something went wrong on my end. Please try that again.",
            "success": False,
        }


# ============================================================ login flow ==

def _heard_note(raw_text):
    """A short 'I heard: ...' clause for failure messages, so the person
    can immediately see what the speech recognizer actually captured
    instead of only being told it didn't work. Genuinely diagnostic --
    e.g. it's the difference between a vague "try again" and realizing
    "oh, it heard '20' instead of my name, let me try spelling it"."""
    heard = (raw_text or "").strip()
    return f" I heard: \"{heard}\"." if heard else ""


def _handle_provide_email(session, intent):
    email = intent.params.get("email")

    if not email:
        # Nothing that looked like an email address was recognized. If
        # this browser has a remembered email from a previous login (see
        # app.py's `last_email` cookie), treat whatever was just said as
        # the password for THAT account instead of asking the person to
        # repeat their address -- this is what makes "just say your app
        # password" work for returning users.
        remembered = session.context.get("remembered_email")
        if remembered:
            session.context["pending_email"] = remembered
            session.context["pending_provider"] = detect_provider(remembered)
            return _receive_password(session, intent.raw_text)
        return {
            "reply": "I did not catch a valid email address." + _heard_note(intent.raw_text) +
                      " Please say your full email address, for example, john at "
                      "gmail dot com -- or say spell it to enter it letter by letter instead.",
            "success": False,
        }

    provider = detect_provider(email)
    session.context["pending_email"] = email
    if provider is None:
        session.state = "awaiting_provider"
        return {
            "reply": "I could not recognize your email provider. Please say "
                      "Gmail, Outlook, or Yahoo."
        }
    session.context["pending_provider"] = provider
    session.state = "awaiting_login_password"
    return {"reply": f"Got it. Your email address is {email}. Now please say your app password."}


def _handle_provide_provider(session, intent):
    session.context["pending_provider"] = intent.params["provider"]
    session.state = "awaiting_login_password"
    return {"reply": "Thank you. Now please say your app password."}


def attempt_login(session, email, provider_key, password):
    """Do the actual authentication work: create an EmailClient, test the
    credentials, and if they're good, populate the session and persist
    bookkeeping to the database. Used by BOTH the voice login flow
    (_handle_confirm_login below) and the typed-login form (app.py:
    POST /login) -- there is exactly one place this happens, so voice
    and typed login can never drift apart or behave differently.

    Returns (success: bool, error_message: str | None).
    """
    if not email or not provider_key or not password:
        return False, "missing email, provider, or password"
    if provider_key not in Config.PROVIDERS:
        return False, "unrecognized email provider"

    provider_cfg = Config.PROVIDERS[provider_key]
    client = EmailClient(email, password, provider_cfg)
    ok, error = client.test_login()
    if not ok:
        return False, error

    session.email_address = email
    session.client = client
    session.state = "idle"
    session.context["current_folder"] = "inbox"

    database.upsert_user(email)
    database.update_login(email, session.token)
    user = database.get_user(email)
    if user:
        session.voice_speed = user.get("voice_speed") or 1.0
        session.default_folder = user.get("default_folder") or "inbox"
        session.context["current_folder"] = session.default_folder

    return True, None


def _handle_provide_password(session, intent):
    return _receive_password(session, intent.params.get("password", ""))


def _receive_password(session, raw_password):
    """Store the spoken/typed password and ask for an explicit 'log in'
    before actually trying it -- this mirrors the typed form (which
    doesn't submit until its Log In button is pressed), gives the person
    a chance to correct a misheard password before it's sent to the mail
    server, and keeps the confirm-before-action pattern consistent with
    sending and deleting elsewhere in the system. The password itself is
    never read back or repeated -- only acknowledged."""
    email = session.context.get("pending_email")
    provider_key = session.context.get("pending_provider")
    password = (raw_password or "").strip()

    if not email or not provider_key or not password:
        session.state = "awaiting_login_email"
        return {"reply": "Let's start over. Please say your email address.", "success": False}

    session.context["pending_password"] = password
    session.state = "awaiting_login_confirmation"
    return {"reply": "Got it. Say log in to continue, or say cancel to start over."}


def _handle_confirm_login(session, intent):
    email = session.context.get("pending_email")
    provider_key = session.context.get("pending_provider")
    password = session.context.pop("pending_password", None)

    if not email or not provider_key or not password:
        session.state = "awaiting_login_email"
        return {"reply": "Let's start over. Please say your email address.", "success": False}

    success, error = attempt_login(session, email, provider_key, password)
    if not success:
        session.state = "awaiting_login_email"
        return {
            "reply": f"Login failed: {error} Make sure you used an app password, not your "
                      f"regular email password. Let's try again -- please say your email "
                      f"address, or use the typed login form on this page instead.",
            "success": False,
        }

    unread = session.client.count_unread(session.context["current_folder"])
    return {
        "reply": f"Login successful. You have {unread} unread emails. "
                 f"What do you want to do?",
        "authenticated": True,
        "just_logged_in": True,
        "voice_speed": session.voice_speed,
    }


# ---------------------------------------------------- spell-it-out login ==

def _handle_spell_email(session, intent):
    session.state = "awaiting_spelled_email"
    return {
        "reply": "Okay, let's spell it out. Say each letter of your email "
                 "address one after another, then say at, then the domain, "
                 "then say dot and the ending. For example: charlie hotel "
                 "uniform kilo whiskey uniform, at, gmail, dot, com. Letters "
                 "that sound alike, especially A, E, and I, are much easier "
                 "for me to get right if you say a word instead of the bare "
                 "letter -- alpha for A, echo for E, india for I. Go ahead "
                 "whenever you're ready."
    }


def _handle_provide_spelled_email(session, intent):
    email = intent.params.get("email")
    if not email:
        return {
            "reply": "I could not put that together into an email address." + _heard_note(intent.raw_text) +
                      " Let's try spelling it again, one letter at a time -- "
                      "or say cancel to use the typed login form on this page instead.",
            "success": False,
        }
    session.context["spelled_candidate"] = email
    session.state = "awaiting_spelled_email_confirmation"
    # Read back with NATO words (charlie, echo...), not bare letters (c,
    # e...) -- a spoken word is far more distinguishable by ear than a
    # spoken single letter, so this gives a real chance to catch a
    # misheard letter (e.g. an A that was actually heard as an E) before
    # it gets confirmed, instead of just repeating the same ambiguous
    # sound back.
    spoken_out = nato_spell_out(email)
    return {"reply": f"I heard: {spoken_out}. Is that correct? Say yes, or say no to try again."}


def _handle_confirm_spelled_email(session, intent):
    email = session.context.get("spelled_candidate")
    session.context["spelled_candidate"] = None
    if not email:
        session.state = "awaiting_login_email"
        return {"reply": "Let's start over. Please say your email address.", "success": False}
    # Reuse the normal path exactly (provider detection, etc.) by handing
    # it the same shape of intent a successfully-recognized dictation
    # would have produced.
    return _handle_provide_email(session, Intent("provide_email", {"email": email}, email))


def _handle_retry_spelled_email(session, intent):
    session.context["spelled_candidate"] = None
    session.state = "awaiting_spelled_email"
    return {"reply": "No problem. Let's spell it again, one letter at a time."}


# ======================================================== reading email ==

def _handle_read_inbox(session, intent):
    folder = session.context.get("current_folder", "inbox")
    listing = session.client.fetch_inbox_summary(folder, limit=Config.MAX_INBOX_FETCH)
    session.context["last_listing"] = listing

    if not listing:
        return {"reply": f"Your {folder} folder is empty.", "data": {"emails": []}}

    spoken = []
    for i, m in enumerate(listing[: Config.SPOKEN_SUMMARY_LIMIT], start=1):
        tag = "unread, " if not m["seen"] else ""
        spoken.append(f"Email {i}: {tag}from {m['from_name']}, subject {m['subject']}.")
    more = ""
    remaining = len(listing) - Config.SPOKEN_SUMMARY_LIMIT
    if remaining > 0:
        more = f" There are {remaining} more. Say read email, followed by a number, to hear any of them."

    # Joined with newlines, not spaces: the conversation log renders
    # this text with white-space: pre-line (see style.css), so each
    # email becomes its own visible line instead of one run-on
    # paragraph. TTS treats the newlines as natural pauses, so the
    # spoken version isn't affected.
    reply = f"You have {len(listing)} emails in your {folder}.\n" + "\n".join(spoken) + more
    return {"reply": reply, "data": {"emails": listing, "folder": folder}}


def _handle_navigate_folder(session, intent):
    folder = intent.params.get("folder")
    if not folder:
        return {"reply": "Please say, go to inbox, go to sent, or go to trash.", "success": False}
    session.context["current_folder"] = folder
    session.context["selected_uid"] = None
    session.context["selected_email"] = None
    return _handle_read_inbox(session, intent)


def _handle_read_email(session, intent):
    number = intent.params.get("number") or 1
    listing = session.context.get("last_listing") or []
    if not listing:
        listing = session.client.fetch_inbox_summary(
            session.context["current_folder"], limit=Config.MAX_INBOX_FETCH
        )
        session.context["last_listing"] = listing
    if not listing:
        return {"reply": "There are no emails to read here.", "success": False}
    if number < 1 or number > len(listing):
        return {
            "reply": f"I only have {len(listing)} emails listed. Please say a "
                     f"number between 1 and {len(listing)}.",
            "success": False,
        }

    target = listing[number - 1]
    email = session.client.fetch_message(
        target["uid"], session.context["current_folder"], mark_seen=True
    )
    session.context["selected_uid"] = target["uid"]
    session.context["selected_email"] = email
    if listing and number - 1 < len(listing):
        listing[number - 1]["seen"] = True

    spoken_body = email["body"]
    if len(spoken_body) > Config.MAX_SPOKEN_BODY_CHARS:
        spoken_body = spoken_body[: Config.MAX_SPOKEN_BODY_CHARS] + \
            "... The message continues. You can read the rest on screen, or say reply to respond."

    # A blank line before "Message:" gives the conversation log a clear
    # break between the header and the body (rendered via
    # white-space: pre-line -- see style.css), instead of one dense,
    # unbroken block of text.
    reply = (f"Email {number}, from {email['from_name']}, subject {email['subject']}.\n\n"
             f"Message: {spoken_body}")
    return {"reply": reply, "data": {"email": email}}


# ======================================================= composing email ==

def _handle_compose_email(session, intent):
    session.context["draft"] = {}
    session.state = "awaiting_compose_recipient"
    return {"reply": "Okay, let's compose a new email. Who is this to? Please say the recipient's email address."}


def _handle_reply_email(session, intent):
    selected = session.context.get("selected_email")
    if not selected:
        return {
            "reply": "Please open an email first. Say, read email, followed by a number.",
            "success": False,
        }
    subject = selected["subject"]
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    session.context["draft"] = {
        "to": selected["from_email"] or "",
        "subject": subject,
        "quote": selected.get("body", ""),
    }
    session.state = "awaiting_compose_body"
    return {"reply": f"Replying to {selected['from_name']} about {subject}. Please say your reply message."}


def _handle_provide_recipient(session, intent):
    email = intent.params.get("email")
    if not email:
        return {
            "reply": "I did not catch a valid email address." + _heard_note(intent.raw_text) +
                      " Please say it again, for example, jane at yahoo dot com.",
            "success": False,
        }
    session.context["draft"]["to"] = email
    session.state = "awaiting_compose_subject"
    return {"reply": f"Sending to {email}. What is the subject? You can say skip to leave it blank."}


def _handle_provide_subject(session, intent):
    session.context["draft"]["subject"] = intent.params.get("subject", "")
    session.state = "awaiting_compose_body"
    return {"reply": "Please say the message you want to send."}


def _handle_provide_body(session, intent):
    session.context["draft"]["body"] = intent.params.get("body", "")
    session.state = "awaiting_send_confirmation"
    draft = session.context["draft"]
    subject_part = draft.get("subject") or "(no subject)"
    return {
        "reply": f"Sending to {draft.get('to')} with subject {subject_part}, "
                 f"and message: {draft.get('body')}. Say send to confirm, or cancel to cancel."
    }


def _handle_confirm_send(session, intent):
    draft = session.context.get("draft", {})
    session.state = "idle"
    if not draft.get("to"):
        return {
            "reply": "There is no email to send. Say compose new email to start one.",
            "success": False,
        }

    body = draft.get("body", "")
    if draft.get("quote"):
        body = f"{body}\n\n--- Original message ---\n{draft['quote']}"

    session.client.send_message(draft["to"], draft.get("subject", ""), body)
    recipient = draft["to"]
    session.context["draft"] = {}
    return {"reply": f"Email sent successfully to {recipient}."}


# ========================================================= deleting email ==

def _handle_delete_email(session, intent):
    number = intent.params.get("number")
    listing = session.context.get("last_listing") or []
    target = None

    if number:
        if number < 1 or number > len(listing):
            return {
                "reply": f"I only have {len(listing)} emails listed. Please "
                         f"say delete, followed by a valid number.",
                "success": False,
            }
        target = listing[number - 1]
    elif session.context.get("selected_email"):
        target = session.context["selected_email"]

    if not target:
        return {
            "reply": "Which email? Please say delete, followed by a number, "
                     "or open an email first.",
            "success": False,
        }

    session.context["pending_delete"] = target
    session.state = "awaiting_delete_confirmation"
    subject = target.get("subject", "(no subject)")
    sender = target.get("from_name", target.get("from_email", "unknown sender"))
    return {"reply": f"Delete the email from {sender} titled {subject}? Say delete to confirm, or cancel to keep it."}


def _handle_confirm_delete(session, intent):
    target = session.context.get("pending_delete")
    session.state = "idle"
    if not target:
        return {
            "reply": "There is nothing pending to delete. Say delete this email, or delete "
                      "followed by a number, to choose one first.",
            "success": False,
        }

    session.client.delete_message(target["uid"], session.context["current_folder"])

    if session.context.get("selected_uid") == target["uid"]:
        session.context["selected_uid"] = None
        session.context["selected_email"] = None
    session.context["last_listing"] = [
        m for m in session.context.get("last_listing", []) if m["uid"] != target["uid"]
    ]
    session.context["pending_delete"] = None
    sender = target.get("from_name", target.get("from_email", "that sender"))
    return {"reply": f"Email from {sender} deleted."}


# ================================================================ misc ==

def _handle_cancel(session, intent):
    previous_state = session.state
    session.context["draft"] = {}
    session.context["pending_delete"] = None
    session.context["pending_password"] = None
    session.state = "idle" if session.email_address else "awaiting_login_email"
    if previous_state in ("awaiting_compose_recipient", "awaiting_compose_subject",
                           "awaiting_compose_body", "awaiting_send_confirmation"):
        return {"reply": "Okay, I have cancelled that email."}
    if previous_state == "awaiting_delete_confirmation":
        return {"reply": "Okay, I will not delete that email."}
    if previous_state == "awaiting_login_confirmation":
        return {"reply": "Okay, let's start over. Please say your email address."}
    if previous_state in ("awaiting_spelled_email", "awaiting_spelled_email_confirmation"):
        session.state = "awaiting_login_email"
        return {"reply": "Okay. Please say your email address, or say spell it to try spelling again."}
    if previous_state == "idle":
        return {"reply": "There is nothing to cancel right now."}
    return {"reply": "Okay, cancelled."}


def _handle_unrecognized_confirmation(session, intent):
    if session.state == "awaiting_send_confirmation":
        return {"reply": "Sorry, please say send to send the email, or cancel to discard it.", "success": False}
    if session.state == "awaiting_delete_confirmation":
        return {"reply": "Sorry, please say delete to confirm, or cancel to keep the email.", "success": False}
    if session.state == "awaiting_login_confirmation":
        return {"reply": "Sorry, please say log in to continue, or cancel to start over.", "success": False}
    if session.state == "awaiting_spelled_email_confirmation":
        return {"reply": "Sorry, please say yes if that was correct, or no to spell it again.", "success": False}
    return {"reply": "Sorry, I did not understand. Say help to hear the available commands.", "success": False}


def _handle_help(session, intent):
    if session.email_address:
        return {"reply": HELP_TEXT}
    return {
        "reply": "Please say your email address to log in, for example, john "
                  "at gmail dot com. If it's hard to pronounce, say spell it "
                  "to enter it letter by letter instead. You can also type "
                  "your email and app password into the login form on this page."
    }


def _handle_go_settings(session, intent):
    return {
        "reply": "You can open the Settings page from the menu to change your "
                  "voice speed or default folder. You can also say, set voice "
                  "speed to slow, normal, or fast, or, set default folder to "
                  "inbox, sent, or trash, right here.",
    }


def _handle_go_home(session, intent):
    return {"reply": "You're on the home screen. Say help to hear the available commands."}


def _handle_set_voice_speed(session, intent):
    speed_word = intent.params.get("speed") or "normal"
    rate = SPEED_LABELS.get(speed_word, 1.0)
    session.voice_speed = rate
    if session.email_address:
        database.update_preferences(session.email_address, voice_speed=rate)
    return {"reply": f"Voice speed set to {speed_word}.", "voice_speed": rate}


def _handle_set_default_folder(session, intent):
    folder = intent.params.get("folder")
    if not folder:
        return {"reply": "Please say, set default folder to inbox, sent, or trash.", "success": False}
    session.default_folder = folder
    if session.email_address:
        database.update_preferences(session.email_address, default_folder=folder)
    return {"reply": f"Your default folder is now {folder}. You'll open here automatically next time you log in."}


def _handle_logout(session, intent):
    return {"reply": "Logging you out. Goodbye.", "logout": True}


def _handle_unknown(session, intent):
    if not session.email_address:
        if session.state == "awaiting_login_email":
            return {
                "reply": "I did not catch that. Please say your email address "
                          "to log in, for example, john at gmail dot com, or "
                          "say spell it to enter it letter by letter.",
                "success": False,
            }
        return {"reply": "Sorry, I did not understand. Say help to hear what you can say here.", "success": False}
    return {
        "reply": "Sorry, I did not understand that command. You can say things "
                  "like: read my inbox, compose new email, or reply. Say help "
                  "to hear the full list of commands.",
        "success": False,
    }


def _handle_empty(session, intent):
    return {"reply": "I did not hear anything. Please try again.", "success": False}
