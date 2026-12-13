/**
 * voice-controller.js
 * ---------------------
 * Thin wrapper around the browser's Web Speech API implementing the
 * "Input Layer" (STT) and "Output Layer" (TTS) from Chapter 2, Section
 * 2.3.1 and 2.3.3.
 *
 * Design choice: recognition runs in short (non-continuous) bursts,
 * restarted automatically after every reply, rather than one long
 * continuous recognition session. Chrome's continuous mode is known to
 * behave inconsistently across versions, while restart-after-each-turn
 * is reliable and keeps the system fully hands-free: once the mic button
 * is pressed, the system keeps listening again after every response
 * until the user presses it a second time.
 *
 * IMPORTANT correctness note (fixes a real bug where replies were shown
 * as text but never spoken): recognition must NOT restart until speech
 * has actually finished playing. The browser fires the recognizer's
 * `onend` event almost immediately after `onresult` -- well before the
 * server has even replied, let alone before speak() has been called.
 * Restarting the microphone from `onend` on any kind of timer is a race:
 * it wins on a fast reply and loses on a slow one (anything involving a
 * real IMAP round-trip easily takes longer than a fixed short delay),
 * and once recognition and speech synthesis are both active at the same
 * time, browsers can silently drop or cut off the spoken reply. The fix
 * is a single `_awaitingReply` flag: it is set the instant a transcript
 * is captured and is only cleared once speak() genuinely completes, so
 * `onend` can only auto-restart listening when there is truly nothing
 * pending -- not on a guess about timing.
 */

class VoiceController {
  constructor(options) {
    options = options || {};
    this.onTranscript = options.onTranscript || function () {};
    this.onListeningChange = options.onListeningChange || function () {};
    this.onSpeakingChange = options.onSpeakingChange || function () {};
    this.onError = options.onError || function () {};

    this.active = false;         // master hands-free loop on/off
    this._speaking = false;      // speechSynthesis is actively playing an utterance
    this._awaitingReply = false; // a transcript was captured; a reply (and speech) is coming
    this.rate = 1.0;

    const SpeechRecognitionImpl = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.supported = !!SpeechRecognitionImpl && !!window.speechSynthesis;
    if (!this.supported) return;

    this.recognition = new SpeechRecognitionImpl();
    this.recognition.continuous = false;
    this.recognition.interimResults = false;
    this.recognition.maxAlternatives = 5;
    this.recognition.lang = "en-US";

    this.recognition.onresult = (event) => {
      // The recognizer returns several ranked guesses per utterance, not
      // just one. Passing all of them through lets the server retry a
      // lower-ranked alternative when the top guess doesn't produce a
      // usable result (e.g. it mangled an unfamiliar name but a
      // lower-ranked guess got it right) -- see nlp_engine.py.
      const alternatives = [];
      for (let i = 0; i < event.results[0].length; i++) {
        alternatives.push(event.results[0][i].transcript);
      }
      this._awaitingReply = true;
      this.onTranscript(alternatives);
    };

    this.recognition.onstart = () => this.onListeningChange(true);

    this.recognition.onend = () => {
      this.onListeningChange(false);
      // Only auto-restart here when NOTHING is pending -- i.e. recognition
      // ended with no result (silence, a brief error, user paused). If a
      // transcript was captured, restarting is entirely speak()'s job
      // (see `finish` below), once the reply has actually been spoken.
      if (this.active && !this._awaitingReply && !this._speaking) {
        setTimeout(() => {
          if (this.active && !this._awaitingReply && !this._speaking) this._safeStart();
        }, 300);
      }
    };

    this.recognition.onerror = (event) => {
      this.onListeningChange(false);
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        this.active = false;
        this.onError("Microphone access was blocked. Please allow microphone access in your browser and click the button again.");
        return;
      }
      if (event.error === "no-speech" || event.error === "aborted") {
        return; // benign -- the onend restart logic above handles this
      }
      this.onError("Voice recognition error: " + event.error + ". Trying again.");
    };

    // Chrome has a long-standing bug where speechSynthesis can silently
    // enter a stuck "paused" state after periods of inactivity. Nudging
    // it periodically is a well-known, harmless workaround.
    this._resumeTimer = setInterval(() => {
      if (window.speechSynthesis && window.speechSynthesis.paused) {
        window.speechSynthesis.resume();
      }
    }, 4000);

    // Voices load asynchronously and are sometimes empty on the very
    // first call in a page's lifetime; touching this early reduces the
    // chance of the first utterance being silently dropped.
    if (window.speechSynthesis) window.speechSynthesis.getVoices();
  }

  /** Start the hands-free loop. If `introText` is given, it's spoken
   * first (directly inside this call -- which should be a click/tap
   * handler -- since keeping the very first speak() call inside a
   * genuine user gesture's call stack is the most reliable way to avoid
   * a browser silently refusing to play audio); listening begins right
   * after that utterance finishes. Without `introText`, listening starts
   * immediately, as before. */
  begin(introText) {
    if (!this.supported) {
      this.onError("Your browser does not support the Web Speech API. Please use Google Chrome or Microsoft Edge.");
      return;
    }
    this.active = true;
    if (introText) {
      this.speak(introText); // speak()'s finish() calls _safeStart() once done
    } else {
      this._safeStart();
    }
  }

  end() {
    this.active = false;
    this._awaitingReply = false;
    if (this.recognition) {
      try { this.recognition.stop(); } catch (e) { /* already stopped */ }
    }
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    this.onListeningChange(false);
  }

  _safeStart() {
    if (this._speaking) return; // never listen while we're talking
    try {
      this.recognition.start();
    } catch (e) {
      // start() throws if recognition is already running -- safe to ignore
    }
  }

  /**
   * Speak `text` aloud and resolve once finished (the text reply is
   * always shown on screen too, regardless of whether audio plays --
   * see the app-level code that calls this). Automatically resumes
   * listening afterward if the hands-free loop is still active.
   */
  speak(text, rate) {
    return new Promise((resolve) => {
      if (!window.speechSynthesis || !text) {
        this._awaitingReply = false;
        resolve();
        return;
      }
      // Stop any recognition that might still be spinning up, and clear
      // any stale utterances, before we start a new one.
      try { this.recognition.stop(); } catch (e) { /* ignore */ }
      window.speechSynthesis.cancel();

      const utterance = new SpeechSynthesisUtterance(text);
      utterance.rate = rate || this.rate || 1.0;
      this._speaking = true;
      this.onSpeakingChange(true);

      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        this._speaking = false;
        this._awaitingReply = false;
        this.onSpeakingChange(false);
        resolve();
        if (this.active) this._safeStart();
      };
      utterance.onend = finish;
      utterance.onerror = finish;

      // Belt-and-braces: if the browser never fires onend/onerror at all
      // (an occasional Chrome failure mode), don't let the hands-free
      // loop stall forever -- fall back after a generous timeout scaled
      // to the length of the reply.
      const fallbackMs = Math.max(4000, text.length * 90);
      setTimeout(finish, fallbackMs);

      window.speechSynthesis.speak(utterance);
    });
  }
}
