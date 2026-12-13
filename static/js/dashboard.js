/**
 * dashboard.js
 * -------------
 * Drives the main, authenticated voice command screen
 * (templates/dashboard.html). Every reply from /api/command is both
 * shown in the conversation log AND spoken aloud -- this page assumes
 * the person using it cannot see the screen, so nothing is ever
 * communicated visually only. That includes error conditions: a network
 * failure, a blocked microphone, or a recognition error are spoken
 * exactly the same way a normal reply is, never left as on-screen-only
 * text.
 *
 * The microphone starts listening automatically on page load, rather
 * than waiting for a first click. Arriving on this page always follows
 * a genuine user action moments earlier -- pressing the mic and logging
 * in by voice, or pressing the typed form's Log In button -- so there's
 * no need to make a now-signed-in user find and press the button again
 * before the system will talk to them. The button remains a manual
 * on/off toggle for whenever they want to stop or restart it themselves.
 */

document.addEventListener("DOMContentLoaded", () => {
  const micButton = document.getElementById("mic-button");
  const micLabel = document.getElementById("mic-label");
  const statusEl = document.getElementById("status-text");
  const logEl = document.getElementById("conversation-log");
  const inboxPanel = document.getElementById("inbox-panel");
  const inboxList = document.getElementById("inbox-list");
  const emailPanel = document.getElementById("email-detail");
  const emailBody = document.getElementById("email-detail-body");
  const navLogoutForm = document.getElementById("nav-logout-form");

  if (!micButton) return;

  let rate = 1.0;

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function appendLog(speaker, text) {
    const item = document.createElement("p");
    item.className = "log-entry " + (speaker === "user" ? "log-user" : "log-system");
    const who = speaker === "user" ? "You said" : "System";
    item.innerHTML = "<strong>" + who + ":</strong> " + escapeHtml(text);
    logEl.appendChild(item);
    logEl.scrollTop = logEl.scrollHeight;
  }

  /** Show AND speak a system message together -- the single path every
   * system message (success, failure, or error) should go through, so
   * nothing is ever communicated on screen only. */
  async function say(text) {
    appendLog("system", text);
    statusEl.textContent = text;
    await vc.speak(text, rate);
  }

  function renderInbox(emails) {
    if (!emails) return;
    inboxList.innerHTML = "";
    inboxPanel.hidden = false;
    if (!emails.length) {
      const li = document.createElement("li");
      li.className = "email-item";
      li.textContent = "This folder is empty.";
      inboxList.appendChild(li);
      return;
    }
    emails.forEach((m, i) => {
      const li = document.createElement("li");
      li.className = "email-item " + (m.seen ? "read" : "unread");
      li.textContent = (i + 1) + ". " + m.from_name + " \u2014 " + m.subject;
      inboxList.appendChild(li);
    });
  }

  function renderEmail(email) {
    if (!email) return;
    emailPanel.hidden = false;
    emailBody.innerHTML =
      "<p><strong>From:</strong> " + escapeHtml(email.from_name) +
      " (" + escapeHtml(email.from_email) + ")</p>" +
      "<p><strong>Subject:</strong> " + escapeHtml(email.subject) + "</p>" +
      "<p><strong>Date:</strong> " + escapeHtml(email.date) + "</p>" +
      '<p class="email-body">' + escapeHtml(email.body) + "</p>";
  }

  const vc = new VoiceController({
    onTranscript: handleTranscript,
    onListeningChange: (listening) => {
      micButton.classList.toggle("listening", listening);
      micButton.setAttribute("aria-pressed", listening ? "true" : "false");
      micLabel.textContent = vc.active ? "Stop listening" : "Start listening";
      if (listening) {
        statusEl.textContent = "Listening\u2026";
      } else if (vc.active && !vc._speaking) {
        statusEl.textContent = "Processing\u2026";
      }
    },
    onSpeakingChange: (speaking) => {
      micButton.classList.toggle("speaking", speaking);
      if (speaking) statusEl.textContent = "Speaking\u2026";
    },
    onError: (message) => {
      // Recognition/microphone errors (e.g. permission blocked) are
      // spoken too -- speechSynthesis doesn't need microphone access, so
      // it still works even when recognition itself is the problem.
      say(message);
    },
  });

  micButton.addEventListener("click", () => {
    if (vc.active) {
      vc.end();
      micLabel.textContent = "Start listening";
      say("Microphone off. Click the button to start again.");
      return;
    }
    micLabel.textContent = "Stop listening";
    vc.begin();
  });

  async function handleTranscript(alternatives) {
    const candidates = Array.isArray(alternatives) ? alternatives : [alternatives];
    const topText = candidates[0] || "";
    appendLog("user", topText);
    statusEl.textContent = "Processing\u2026";

    let data;
    try {
      const res = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ transcripts: candidates }),
      });
      data = await res.json();
    } catch (err) {
      await say("I could not reach the server. Please check your connection and try again.");
      if (vc.active) vc._safeStart();
      return;
    }

    if (data.data && data.data.emails) renderInbox(data.data.emails);
    if (data.data && data.data.email) renderEmail(data.data.email);

    if (!data.authenticated) {
      // Logged out (by voice, e.g. "log out") -- confirm, then send the
      // person back to the login page.
      vc.active = false;
      await say(data.reply);
      window.location.href = "/";
      return;
    }

    await say(data.reply);
  }

  async function doLogout() {
    vc.end();
    try {
      const res = await fetch("/api/logout", { method: "POST" });
      const data = await res.json();
      await say(data.reply);
    } catch (err) {
      await say("Could not log out right now. Please check your connection and try again.");
      return;
    }
    window.location.href = "/";
  }

  if (navLogoutForm) {
    navLogoutForm.hidden = false; // always logged in on this page
    navLogoutForm.addEventListener("submit", (event) => {
      event.preventDefault();
      doLogout();
    });
  }

  // Start listening immediately -- see the file-level comment above for
  // why this is safe to do without waiting for a click on this page.
  const greeting = "You're signed in. Say a command, such as read my inbox, compose new email, or help.";
  appendLog("system", greeting);
  micLabel.textContent = "Stop listening";
  vc.begin(greeting);
});
