/**
 * login.js
 * ---------
 * Drives the login screen only (templates/index.html). Handles the full
 * voice login conversation (email or "spell it", password, then an
 * explicit "log in" to confirm) via /api/command, speaks every reply
 * aloud as well as showing it on screen -- including error conditions,
 * never left as on-screen-only text -- and hands off to /dashboard the
 * moment login actually succeeds.
 */

document.addEventListener("DOMContentLoaded", () => {
  const micButton = document.getElementById("mic-button");
  const micLabel = document.getElementById("mic-label");
  const statusEl = document.getElementById("status-text");
  const logEl = document.getElementById("conversation-log");
  const togglePassword = document.getElementById("toggle-password");
  const passwordInput = document.getElementById("login-password");

  if (!micButton) return;

  let rate = 1.0;
  let hasGreeted = false;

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
   * system message (prompt, failure, or error) should go through, so
   * nothing is ever communicated on screen only. */
  async function say(text) {
    appendLog("system", text);
    statusEl.textContent = text;
    await vc.speak(text, rate);
  }

  if (togglePassword && passwordInput) {
    togglePassword.addEventListener("click", () => {
      const isHidden = passwordInput.type === "password";
      passwordInput.type = isHidden ? "text" : "password";
      togglePassword.textContent = isHidden ? "Hide" : "Show";
      togglePassword.setAttribute("aria-pressed", isHidden ? "true" : "false");
    });
  }

  const vc = new VoiceController({
    onTranscript: handleTranscript,
    onListeningChange: (listening) => {
      micButton.classList.toggle("listening", listening);
      micButton.setAttribute("aria-pressed", listening ? "true" : "false");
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
    if (!hasGreeted) {
      // Speak the exact greeting already shown on screen (server-rendered,
      // so it already reflects a remembered email if there is one) --
      // and do it as the very first speak() call triggered directly by
      // this click, which is the reliable way to get audio to actually
      // play on the very first page a person lands on.
      hasGreeted = true;
      const greeting = statusEl.textContent.trim();
      appendLog("system", greeting);
      vc.begin(greeting);
    } else {
      vc.begin();
    }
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

    if (data.voice_speed) rate = data.voice_speed;

    if (data.authenticated) {
      // Login just succeeded. Speak the confirmation, then hand off to
      // the dashboard -- a real page navigation, so the dashboard starts
      // with a clean, correctly-scoped voice loop of its own (and starts
      // listening immediately on arrival there, with no extra click needed).
      vc.active = false; // don't let speak()'s finish() try to restart listening here
      await say(data.reply);
      window.location.href = "/dashboard";
      return;
    }

    await say(data.reply);
  }
});
