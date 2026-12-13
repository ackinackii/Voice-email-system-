# Voice-Based Email System for Visually Impaired Persons

## Live demo

**Try it here:** https://voice-email-system-y2ya.onrender.com

Use Chrome (the Web Speech API needs it) and allow microphone access. Log in with a Gmail address and a Gmail **app password** (not your normal password — create one under Google Account → Security → App passwords). Note: the free hosting tier blocks outgoing email ports, so reading and voice navigation work live, while sending is restricted by the host; run locally for the full send flow. The free tier also sleeps when idle, so the first visit may take about a minute to wake.

A hands-free, voice-controlled email client built with Python Flask and
the browser's Web Speech API, implementing the design in the accompanying
final year project report ("Design and Implementation of a Voice-Based
Email System for Visually Impaired Persons," Mmeremikwu Chima,
University of Agriculture and Environmental Sciences, Umuagwo).

For a full step-by-step setup, testing and deployment walkthrough, see
**Voice Email System - Installation, Testing and Deployment Guide.docx**
that came with this project. This README is a shorter technical
reference for the code itself.

**Want to test it without installing anything locally?** Open
`Voice_Email_System_Colab_Tests.ipynb` in Google Colab, upload this
zip when prompted, and it runs the full 78-test suite plus an
interactive text-based conversation simulator (including the "spell it"
login flow) with zero local setup.

## Two pages: Login, then Dashboard

The system is two real, separate pages, connected by ordinary redirects:

- **`/` -- the login screen.** Log in by voice or by typing. Nothing here
  requires being logged in.
- **`/dashboard` -- the voice command screen.** Everything email-related
  (read, compose, reply, delete, folders). The server redirects you here
  automatically the moment login succeeds, and redirects you back to `/`
  if you try to load it without being logged in.

Every reply from the system -- on both pages -- is **spoken aloud AND
shown as text** at the same time (see "Voice + text together" below);
nothing in the normal flow is ever communicated on screen only.

## Hands-free from the moment you log in

The dashboard's microphone starts listening automatically the instant
you arrive there -- no extra click needed after logging in. This is
deliberate: arriving on `/dashboard` always follows a genuine action you
just took (speaking through login, or pressing the typed form's Log In
button), so there's no reason to make you find and press the button
again before the system will talk to you. The button remains there as a
manual on/off toggle for whenever you want to stop it yourself; the
login page still starts with one click, since that's the very first
interaction on the site and browsers are stricter about audio before any
interaction has happened at all.

Every message the system has for you -- a prompt, a success, a failure,
even a dropped network connection or a blocked microphone -- is spoken
aloud AND shown as text, using the exact same code path
(`say()` in login.js / dashboard.js) every time. Nothing is ever
communicated on screen only.

## Recognition accuracy improvements

Three real, reported problems and what was done about them:

1. **A name got silently truncated to just a trailing number** (e.g.
   "chukwu20@gmail.com" coming back as "20@gmail.com"). Root cause: the
   old extractor only kept the single word touching "@", silently
   dropping everything said before a natural pause. Fixed in
   `nlp_engine.extract_email` -- it now reconstructs the whole local part
   from everything said before "@" (including converting spoken number
   words like "twenty" to digits), not just the last word.
2. **The browser's #1 speech-recognition guess isn't always the best
   one.** The recognizer actually returns several ranked alternative
   transcriptions per utterance; the system now asks for up to 5
   (`voice-controller.js`, `maxAlternatives`) and, at the two points this
   matters most (giving an email address, giving a compose recipient),
   tries every alternative and keeps the most *complete* usable result --
   not just the first one that happens to look syntactically valid, which
   could still be a truncated fragment.
3. **A misheard letter/NATO word during spelling was being inserted as
   garbage** instead of being recognized as a mangled letter. Fixed with
   a `difflib`-based fuzzy match in `nlp_engine.parse_spelled_input`: an
   unrecognized word before "@" is matched against the known
   letter/NATO vocabulary and only kept if it's a close match; otherwise
   it's dropped (shortening the result) rather than corrupting it.

Every failure to recognize an email address now also echoes back what
was actually heard (`"I did not catch a valid email address. I heard:
'...'"`), so it's immediately obvious *why* it failed rather than just
that it did. The same alternative-scanning now also covers the short
keyword confirmations ("send", "cancel", "delete", "log in", "yes") --
recovering a misheard one-word confirmation the same way. Every outcome
message was also reviewed for completeness: sending confirms *who* it
went to, deleting confirms *whose* email was removed, and every failure
message ends with a concrete next step rather than a bare "that didn't
work."

**Practical tips beyond what code can fix:** browser speech recognition
accuracy is fundamentally limited by microphone quality, background
noise, and how well-represented an accent or name is in the underlying
model (see Sections 2.3.5 and 2.4 of the report) -- no amount of
server-side post-processing fully overcomes a bad initial transcription.
For an address that keeps getting misheard: use `"spell it"` rather than
saying the name as a whole word (a speech engine is far more reliable at
recognizing individual letters/NATO words than an unfamiliar name), use
a headset microphone in a quiet room, or fall back to the typed login
form -- which sidesteps speech recognition for that field entirely.

## Logging in: voice or typed, with an explicit confirmation

Login has two equivalent input paths, and always ends with one explicit
confirmation step before it's actually attempted:

1. **Say your email address** (`"my email is john at gmail dot com"`),
   or say **`"spell it"`** to enter it letter by letter instead --
   useful for names a generic English speech engine doesn't recognize as
   a whole word (many Nigerian given names among them). Spelling accepts
   plain letters ("c h u k w u") or the NATO phonetic alphabet ("charlie
   hotel uniform kilo whiskey uniform") mixed with ordinary words for the
   domain ("at gmail dot com"), and always reads the result back
   ("I heard: c, h, u, k, w, u...") for you to confirm before it's used.
   *Or* type it into the form on the same page.
2. **Say (or type) your app password.** It is never read back or spoken
   again -- only acknowledged.
3. **Say "log in"** (or press the typed form's Log In button) to
   actually attempt it. Nothing is sent to the mail server until this
   explicit step, mirroring the confirm-before-acting pattern already
   used for sending and deleting mail elsewhere in the system, and
   giving you a chance to correct a misheard password first.

Returning users get a shortcut: once you've logged in successfully, this
browser remembers your email address (in a plain, non-sensitive cookie
-- never the password) for 180 days. Next time, the login screen greets
you by name and you can skip straight to "say your app password, then
say log in" -- no need to repeat your address. Saying a *different*
email address at that point switches accounts instead.

Both the voice path and the typed path funnel through the exact same
`conversation.attempt_login()` function, so they authenticate identically.

## Voice + text together, everywhere

Every single reply -- login prompts, command results, errors, "I didn't
understand that" -- is pushed through `VoiceController.speak()`
(`static/js/voice-controller.js`) at the same time it's appended to the
on-screen conversation log. This is not a cosmetic choice: the whole
point of the system (per Chapter 2 of the report) is that a blind or
low-vision user should never need the screen. If you only ever see text
appearing and never hear it, something is wrong -- see "Known issue we
fixed" below, since that exact symptom has a specific, understood cause.

## What you can say (once logged in, on `/dashboard`)

| Say | Does |
|---|---|
| "read my inbox" | reads your most recent emails aloud |
| "read email 3" | opens and reads email #3 from the last listing |
| "compose new email" | starts a new message (recipient -> subject -> body -> confirm) |
| "reply" | replies to the email you last opened |
| "delete this email" / "delete email 2" | deletes, after you confirm |
| "go to sent folder" / "go to trash" / "go to inbox" | switches folders |
| "set voice speed to fast" | slow / normal / fast |
| "set default folder to sent" | which folder opens automatically next login |
| "help" | reads the full command list |
| "log out" | ends the session, returns to the login screen |

If a command isn't understood, the system doesn't just say "try again"
-- it tells you concrete examples of what you can say right there, so
you can immediately retry with better information (see
`conversation._handle_unknown`).

Supported providers: **Gmail, Outlook/Hotmail, Yahoo Mail** (via standard
IMAP/SMTP with an app password -- see the deployment guide for how to
generate one). Matches the scope in Chapter 1: no attachments, no
calendar, no contacts, no search, single account only.

## Project structure

```
voice_email_system/
├── app.py                    Flask routes: / (login) and /dashboard, thin -- delegates below
├── config.py                  Settings + the 3 supported providers' IMAP/SMTP hosts
├── database.py                 SQLite layer -- Tables 3.1-3.3 exactly as designed
├── nlp_engine.py                Intent classification + slot filling + spelling parser
├── email_handler.py              IMAP/SMTP wrapper -- EmailClient class
├── session_manager.py            In-memory, token-keyed VoiceSession store
├── conversation.py               The state machine (Figures 3.12 / 3.13 + login confirm + spelling)
├── analyze_logs.py                Prints command_history stats (task completion rate, etc.)
├── templates/
│   ├── index.html                  Login screen
│   ├── dashboard.html               Voice command screen
│   ├── settings.html, help.html
│   └── base.html
├── static/css/style.css           Accessible, high-contrast styling
├── static/js/
│   ├── voice-controller.js          Web Speech API wrapper (shared by both pages)
│   ├── login.js                      Drives the login screen only
│   └── dashboard.js                   Drives the dashboard screen only
├── tests/                          Unit tests (no network / real mailbox required)
└── instance/                       SQLite database file is created here at runtime
```

## Quick start (local)

```bash
cd voice_email_system
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit .env and set SECRET_KEY
python app.py
```

Open **http://localhost:5000** in **Google Chrome** (best Web Speech API
support), allow microphone access when prompted, click the microphone
button, and say your email address. See the deployment guide for how to
create an app password first -- a normal Gmail/Outlook/Yahoo password
will not work.

## Running the tests

```bash
python -m unittest discover -s tests -t .
```

78 tests cover the NLP intent classifier (including the spelling
parser), the database layer, the full conversation state machine
(email/spelling -> password -> explicit login confirmation -> read
inbox -> compose -> send, reply, delete-with-confirmation, cancel), and
every Flask route including the login/dashboard redirect gating and the
remembered-email cookie -- all using a mocked `EmailClient`, so no real
mailbox or internet connection is needed to run them.

## Known issue we fixed: replies not being spoken

An earlier version of this system showed every reply as text but did
not reliably speak it aloud. The root cause was a race condition in
`voice-controller.js`: the browser's speech *recognizer* fires its
`onend` event almost immediately after capturing what you said -- well
before the server has replied, let alone before text-to-speech has
started. The old code used a fixed short delay to decide whether to
start listening again, which works by luck on a fast reply and silently
fails on a slower one (any real IMAP round-trip easily takes longer than
that delay), because once the microphone and the speech synthesizer are
both fighting for the browser's audio session, the spoken reply can get
silently dropped or cut off. The fix is a single flag, `_awaitingReply`,
that is set the instant a transcript is captured and only cleared once
speech has genuinely finished playing, so the microphone can never
restart while a reply is still pending. See the comment at the top of
`voice-controller.js` for the full explanation.

## Design notes / departures from the report's wireframes

The project report sketches seven separate screens (Figures 3.5-3.11).
This implementation uses **two real pages** -- `/` (Login, matching
Figure 3.6) and `/dashboard` (Home / Voice Command / Confirmation /
System Response, Figures 3.5 and 3.7-3.9, which are all *states* of one
continuous voice loop on that one page rather than separate URLs, since
forcing a reload mid-conversation would work against hands-free
operation). Settings and Help remain their own pages, since they're
low-frequency and benefit from being reachable by sighted testers or
keyboard/screen-reader navigation without interrupting a voice session.

Other implementation decisions worth knowing about for your defense:

- **Login requires an explicit "log in" before it's attempted** --
  deliberately not automatic on hearing a password, so a misheard
  password can be corrected before it's sent to the mail server, and so
  voice login matches the typed form's explicit Log In button.
- **IMAP messages are addressed by UID, not sequence number** (Section
  2.3.7.2 describes sequence-number `FETCH`/`STORE`). UIDs stay valid
  even after a delete shifts sequence numbers, which matters once a user
  has said "read email 3" and then deletes a different email.
- **Google Cloud Speech-to-Text fallback (mentioned as a stretch option
  in Section 1.5) is not included.** It requires a paid Google Cloud
  project and API key that this build cannot assume you have. The Web
  Speech API (the primary, required technology) is fully implemented.
  Adding the fallback is a natural "future work" item.
- **HTTPS (Section 3.11) is provided by the deployment platform**, not
  by the Flask code itself. PythonAnywhere terminates TLS for you
  automatically; see the deployment guide.
- **Sessions live in server memory** (`session_manager.py`), not just
  in the database, so credentials never touch disk. This means the app
  should run as a single worker process -- see the comment at the top
  of `session_manager.py`.
- **CSRF protection is not implemented** (would require an extra
  dependency such as Flask-WTF). Reasonable for a single-user
  accessibility tool; worth adding before any multi-user deployment.
- **The spelling parser is a best-effort heuristic**, not a guarantee --
  which is exactly why its result is always read back for confirmation
  rather than used directly. See `nlp_engine.parse_spelled_input`.

## Security measures implemented (Section 3.11)

1. App passwords only -- the system never asks for or stores your real
   email account password.
2. Random 32-character session tokens (`secrets.token_hex(16)`); the
   browser only ever holds the token, never the password.
3. Passwords are never written to the database -- see `database.py`;
   only the token and preferences are persisted. The remembered-login
   cookie holds only the email address, nothing sensitive.
4. Sessions expire after 1 hour of inactivity (`Config.SESSION_TIMEOUT_SECONDS`).
5. HTTPS in production, provided by the hosting platform (see above).

## License

Provided as-is for academic use as part of a final year project.
