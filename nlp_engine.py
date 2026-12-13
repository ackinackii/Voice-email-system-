"""
nlp_engine.py
--------------
The "Processing Layer / NLP Module" from Chapter 2, Section 2.3.2:
tokenisation, intent classification, named-entity recognition (e-mail
addresses, numbers) and slot filling.

Design choice: a deterministic, rule-based (regex + keyword) classifier
rather than a statistical/neural model. Chapter 1 (Scope of the Study)
intentionally keeps the command vocabulary small and fixed, and a
transparent rule-based approach is:
  - free of extra dependencies (fits "free, open-source, lightweight")
  - instant, with no model-loading cost (matters for real-time voice UX)
  - fully traceable, which matters for testing WER-adjacent behaviour
    against a fixed set of test phrases (Section 2.3.8.1)

Every voice turn is parsed against the CURRENT conversation state first
(e.g. "awaiting_compose_subject"), because during a multi-turn flow like
composing an e-mail almost everything the user says is data, not a new
top-level command -- see flowcharts 3.12 and 3.13.

N-BEST ALTERNATIVES: the browser's speech recognizer returns several
ranked guesses per utterance, not just one (voice-controller.js asks for
up to 5). CommandParser.parse() accepts either a single string (for
backward compatibility and for callers that only have one transcript) or
a list of candidate transcripts ordered best-first. For the handful of
states where there's an objective way to tell whether a candidate
"worked" (an email address was found in it, a folder name was found in
it, etc.), every alternative is tried in order and the first one that
works wins -- this alone recovers a meaningful fraction of cases where
the browser's #1 guess mangled an unfamiliar name but a lower-ranked
guess got it right. States with no such objective test (free-text
subject/body, the password itself) just use the top alternative, exactly
as before.
"""

import difflib
import re
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Entity extraction helpers
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_LEAD_IN_RE = re.compile(
    r"^\s*(it'?s|it is|that'?s|that is|(my |the |your )?(e[\s\-]?mail\s*(address)?|address)\s*(is|s)?)\s+"
)

# "Spell it out" vocabulary. A generic en-US speech model is trained
# overwhelmingly on common English words, so a name it has never seen --
# many Nigerian given names among them -- is exactly the kind of input
# most likely to be misheard as something else entirely (this is the same
# gap documented for Nigerian-accented *English* words in Section 2.4 of
# the report; an out-of-vocabulary name is an even harder case than an
# accented pronunciation of a known word). Individual letters and NATO
# phonetic alphabet words, by contrast, are a tiny, well-separated
# vocabulary that speech engines recognize reliably regardless of the
# word being spelled -- so letting a user spell a hard name out, instead
# of saying it as a whole word, is a real accuracy improvement, not just
# a fallback.
_NATO_WORDS = {
    "alpha": "a", "bravo": "b", "charlie": "c", "delta": "d", "echo": "e",
    "foxtrot": "f", "golf": "g", "hotel": "h", "india": "i", "juliet": "j",
    "juliett": "j", "kilo": "k", "lima": "l", "mike": "m", "november": "n",
    "oscar": "o", "papa": "p", "quebec": "q", "romeo": "r", "sierra": "s",
    "tango": "t", "uniform": "u", "victor": "v", "whiskey": "w", "whisky": "w",
    "xray": "x", "yankee": "y", "zulu": "z",
}
_LETTER_WORDS = {
    "a": "a", "ay": "a", "eh": "a", "b": "b", "be": "b", "bee": "b",
    "c": "c", "cee": "c", "see": "c", "sea": "c",
    "d": "d", "dee": "d", "e": "e", "ee": "e", "f": "f", "ef": "f", "eff": "f",
    "g": "g", "gee": "g", "h": "h", "aitch": "h", "haitch": "h",
    "i": "i", "eye": "i", "j": "j", "jay": "j", "k": "k", "kay": "k",
    "l": "l", "el": "l", "elle": "l", "m": "m", "em": "m", "n": "n", "en": "n",
    "o": "o", "oh": "o", "p": "p", "pee": "p", "q": "q", "cue": "q", "queue": "q",
    "r": "r", "ar": "r", "s": "s", "es": "s", "ess": "s", "t": "t", "tee": "t",
    "u": "u", "you": "u", "v": "v", "vee": "v", "w": "w",
    "x": "x", "ex": "x", "y": "y", "why": "y", "z": "z", "zee": "z", "zed": "z",
}
_ONES_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "for": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
}
_TEEN_WORDS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
# Every individual number word (0-99) maps directly to its digit string;
# _collapse_local_part additionally combines an adjacent tens+ones PAIR
# ("twenty" "three" -> "23") rather than concatenating them separately.
_DIGIT_WORDS = {
    **{k: str(v) for k, v in _ONES_WORDS.items()},
    **{k: str(v) for k, v in _TEEN_WORDS.items()},
    **{k: str(v) for k, v in _TENS_WORDS.items()},
}
_SYMBOL_WORDS = {
    "at": "@", "dot": ".", "period": ".", "point": ".",
    "dash": "-", "hyphen": "-", "underscore": "_",
}
_DOUBLE_U_VARIANTS = ("double u", "double you", "doubleu")

# Combined vocabulary used for fuzzy-matching a mis-heard letter/NATO word
# during the *name* part of spelling -- see parse_spelled_input().
_SPELLING_VOCAB = {**_NATO_WORDS, **_LETTER_WORDS}
_FUZZY_CUTOFF = 0.75  # difflib similarity ratio; conservative on purpose


def _spell_chars(text):
    """Do the word-by-word resolution that turns a spelled-out utterance
    into a list of characters (letters, digits, symbols, and whole
    domain words) -- the shared first half of both parse_spelled_input()
    (a single transcript) and vote_spelled_alternatives() (several
    ranked transcripts of the same utterance, aligned and voted
    position-by-position). Returns a raw, unvalidated, unjoined list;
    callers turn it into a final answer via _validate_spelled_candidate().

    Two different rules apply before vs. after the "at" (@):
      - BEFORE @ (the name being spelled): only letters, NATO words,
        digits and symbols are accepted. An unrecognized word here is
        treated as a mis-heard single letter/NATO word (e.g. "hotell" for
        "hotel") and fuzzy-matched against the known vocabulary; if
        nothing is a close enough match, the word is dropped rather than
        inserted verbatim -- inserting a garbled word into the middle of
        a name would silently corrupt it, whereas dropping it just
        shortens the name, which the read-back confirmation step will
        catch.
      - AFTER @ (the domain): ordinary whole words are kept as-is, since
        people say well-known domains normally ("gmail", "yahoo") rather
        than spelling them out, and a speech engine already recognizes
        those words reliably.
    """
    if not text:
        return []
    normalized = " " + text.lower().strip() + " "
    for phrase in _DOUBLE_U_VARIANTS:
        normalized = normalized.replace(f" {phrase} ", " w ")
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    words = normalized.split()

    chars = []
    seen_at = False
    for word in words:
        if word in _SYMBOL_WORDS:
            symbol = _SYMBOL_WORDS[word]
            chars.append(symbol)
            if symbol == "@":
                seen_at = True
            continue
        if word in _DIGIT_WORDS:
            chars.append(_DIGIT_WORDS[word])
            continue
        if word.isdigit():
            chars.append(word)
            continue

        if seen_at:
            # Domain part: keep whole words (gmail, yahoo, outlook, com...)
            chars.append(word)
            continue

        # Name part: strict vocabulary, with a fuzzy fallback for a
        # near-miss mishearing of a known letter/NATO word.
        if word in _NATO_WORDS:
            chars.append(_NATO_WORDS[word])
        elif word in _LETTER_WORDS:
            chars.append(_LETTER_WORDS[word])
        else:
            close = difflib.get_close_matches(word, _SPELLING_VOCAB.keys(), n=1, cutoff=_FUZZY_CUTOFF)
            if close:
                chars.append(_SPELLING_VOCAB[close[0]])
            # else: silently drop -- see docstring above.
    return chars


def _validate_spelled_candidate(chars):
    """Join a resolved character list into a candidate email address and
    apply the plausibility checks parse_spelled_input() has always used.
    Returns the joined string, or None if it doesn't look like an email
    address."""
    candidate = "".join(chars)
    if "@" not in candidate:
        return None
    local, _, domain = candidate.partition("@")
    if not local or "." not in domain:
        return None
    return candidate


def parse_spelled_input(text):
    """Reconstruct an email address from a single letter-by-letter or
    NATO phonetic alphabet spelling, e.g. "charlie hotel uniform kilo
    whiskey uniform at gmail dot com" -> "chukwu@gmail.com". Returns
    None if the result doesn't look like a plausible email address, so
    the caller can ask the person to try again rather than silently
    accepting garbage. See _spell_chars() for the word-resolution rules.
    """
    return _validate_spelled_candidate(_spell_chars(text))


def vote_spelled_alternatives(alternatives):
    """Reconstruct a spelled-out email address from MULTIPLE candidate
    transcripts of the same utterance -- the browser's ranked N-best
    guesses (see voice-controller.js) -- instead of parsing only one.

    Every alternative is resolved into its own character list
    independently via _spell_chars(). Among the alternatives that, on
    their own, already resolve to something plausible, when at least two
    of them agree on HOW MANY characters were spelled, the final answer
    is built position-by-position by majority vote across just that
    same-length group (ties go to whichever candidate includes the
    higher-ranked -- i.e. more confident -- alternative, since
    alternatives already arrive ordered best-first).

    This recovers a case single-alternative parsing cannot: the
    recognizer's #1 guess mishearing exactly one letter -- the classic
    failure mode for acoustically similar letters, e.g. "A" heard as
    "E" -- while a lower-ranked alternative gets that one letter right
    but might rank lower overall for unrelated reasons. Neither single
    alternative is fully correct on its own; voting combines the correct
    parts of both instead of having to gamble on picking one wholesale.

    When the alternatives disagree on length (a dropped or inserted
    word, not just a substituted one), there is nothing to align
    position-by-position, so this falls back to the single most complete
    valid attempt -- the same behaviour parse_spelled_input() always
    had.
    """
    candidates = []  # (char_list, rank) for attempts valid on their own
    for rank, raw in enumerate(alternatives):
        chars = _spell_chars(raw)
        if _validate_spelled_candidate(chars) is not None:
            candidates.append((chars, rank))

    if not candidates:
        return None

    by_length = {}
    for chars, rank in candidates:
        by_length.setdefault(len(chars), []).append((chars, rank))

    # Prefer the length most attempts agree on; ties go to whichever
    # length's group contains the best (lowest-numbered) rank.
    best_length = max(
        by_length,
        key=lambda length: (len(by_length[length]), -min(r for _, r in by_length[length])),
    )
    group = sorted(by_length[best_length], key=lambda item: item[1])

    if len(group) == 1:
        return _validate_spelled_candidate(group[0][0])

    voted = []
    for i in range(best_length):
        votes = {}
        for chars, rank in group:
            votes.setdefault(chars[i], []).append(rank)
        winner = max(votes, key=lambda ch: (len(votes[ch]), -min(votes[ch])))
        voted.append(winner)

    return _validate_spelled_candidate(voted)


# Canonical NATO/word read-back for confirming a spelled-out email by
# voice. A spoken WORD ("echo") is far more distinguishable by ear than
# a spoken single LETTER ("e") -- this is the entire reason the NATO
# alphabet exists -- so reading a candidate address back this way,
# rather than as bare letters, gives the person a real chance to catch
# a misheard letter before they confirm it, instead of just re-hearing
# the same ambiguous sound that may have caused the mistake.
_NATO_READBACK = {
    "a": "alpha", "b": "bravo", "c": "charlie", "d": "delta", "e": "echo",
    "f": "foxtrot", "g": "golf", "h": "hotel", "i": "india", "j": "juliet",
    "k": "kilo", "l": "lima", "m": "mike", "n": "november", "o": "oscar",
    "p": "papa", "q": "quebec", "r": "romeo", "s": "sierra", "t": "tango",
    "u": "uniform", "v": "victor", "w": "whiskey", "x": "xray", "y": "yankee",
    "z": "zulu",
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
    "@": "at", ".": "dot", "-": "dash", "_": "underscore",
}


def nato_spell_out(email):
    """Render a reconstructed email address as a spoken NATO/word
    read-back, e.g. "ade@gmail.com" -> "alpha, delta, echo, at, gmail,
    dot, com". Mirrors the same before/after-@ asymmetry _spell_chars()
    parses with: the local part is spelled out character-by-character
    (each letter/digit/symbol becomes its own clearly distinguishable
    word), while the domain is read back as whole words separated by
    "dot", the way a person would naturally say "gmail dot com" -- not
    spelled out letter-by-letter, which would make an already-long
    confirmation far longer without helping (domain words are common
    English words a speech engine already recognizes reliably)."""
    if not email or "@" not in email:
        return ", ".join(_NATO_READBACK.get(ch, ch) for ch in (email or ""))
    local, _, domain = email.partition("@")
    words = [_NATO_READBACK.get(ch, ch) for ch in local]
    words.append("at")
    for i, part in enumerate(domain.split(".")):
        if i > 0:
            words.append("dot")
        words.append(part)
    return ", ".join(words)


_NUMBER_WORDS = {
    "one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3,
    "four": 4, "fourth": 4, "five": 5, "fifth": 5, "six": 6, "sixth": 6,
    "seven": 7, "seventh": 7, "eight": 8, "eighth": 8, "nine": 9, "ninth": 9,
    "ten": 10, "tenth": 10,
}


def normalize(text):
    """Lowercase and strip stray punctuation while keeping the characters
    an e-mail address needs (@ . -) and apostrophes, so contractions
    ("it's", "that's", "don't") survive as one word instead of being
    split in two by the punctuation strip -- several patterns elsewhere
    (e.g. recognizing "it's" as a lead-in to an email address) depend on
    the apostrophe still being there."""
    text = (text or "").lower().strip()
    text = re.sub(r"[^\w\s@.\-']", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_email(text):
    """Find an e-mail address in text, tolerating the way the Web Speech
    API sometimes transcribes '@' and '.' as the spoken words "at" and
    "dot" (e.g. "john dot smith at gmail dot com") -- AND the way it
    sometimes renders "at" as a literal "@" directly in the transcript
    with no space, attached straight to whatever word came right before
    it (e.g. hearing "twenty at gmail" and transcribing it as
    "twenty@gmail").

    An email local part cannot contain spaces, so this always
    reconstructs the local part from EVERY word before '@' (also
    converting spoken digit words to digits, and dropping hesitation
    filler like "uh"/"um") rather than only keeping the one word
    immediately adjacent to '@'. That distinction matters: a naive regex
    match against "chukwu twenty@gmail.com" only matches
    "twenty@gmail.com" -- it would silently return that half-address as
    if it were correct, instead of the "chukwu20@gmail.com" that was
    actually meant. This reconstruction is tried FIRST, before any
    "already looks like a valid email" shortcut, specifically because
    "twenty@gmail.com" alone already looks perfectly valid on its own --
    a shortcut that returns as soon as something merely looks valid would
    never get the chance to notice a more complete answer was available.
    """
    if not text:
        return None

    spoken = re.sub(r"\s+at\s+", "@", text)
    spoken = re.sub(r"\s+dot\s+", ".", spoken)

    if "@" in spoken:
        before, _, after = spoken.partition("@")
        local = _collapse_local_part(before)
        if local:
            match = _EMAIL_RE.search(f"{local}@{after.strip()}")
            if match:
                return match.group(0)

    # Fall back to a plain substring match anywhere in the text, in case
    # the reconstruction above didn't produce a valid-looking result.
    match = _EMAIL_RE.search(spoken)
    if match:
        return match.group(0)
    match = _EMAIL_RE.search(text)
    return match.group(0) if match else None


_FILLER_WORDS = {"uh", "um", "er", "ah", "erm", "hmm"}


def _collapse_local_part(before_at_text):
    """Turn everything said before '@' into one contiguous local-part
    string: drop hesitation filler ("uh", "um"...), strip a common
    lead-in phrase ("my email is...", "it's..."), combine an adjacent
    tens+ones word pair into one number ("twenty" "three" -> "23", not
    "20" then "3" concatenated as "203"), convert any other spoken digit
    word to digits, and drop characters that can't appear in an email
    local part -- instead of only keeping the single word that happened
    to sit right next to '@'. Filler words are removed BEFORE the
    lead-in phrase check specifically so a filler sitting in front of
    the lead-in ("um my email is...") doesn't stop the lead-in from
    being recognized."""
    words = [w for w in before_at_text.strip().split() if w not in _FILLER_WORDS]
    stripped = _LEAD_IN_RE.sub("", " ".join(words))
    words = stripped.split()
    parts = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in _TENS_WORDS and i + 1 < len(words) and words[i + 1] in _ONES_WORDS:
            parts.append(str(_TENS_WORDS[word] + _ONES_WORDS[words[i + 1]]))
            i += 2
            continue
        if word in _DIGIT_WORDS:
            parts.append(_DIGIT_WORDS[word])
        else:
            parts.append(re.sub(r"[^A-Za-z0-9._%+\-]", "", word))
        i += 1
    return "".join(parts)


def extract_number(text):
    """Return the first digit or number-word found (e.g. 'read email
    three' -> 3), used to resolve which item in the last inbox listing
    the user means."""
    for word in text.split():
        if word.isdigit():
            return int(word)
        if word in _NUMBER_WORDS:
            return _NUMBER_WORDS[word]
    return None


def extract_folder(text):
    for folder in ("inbox", "sent", "trash"):
        if folder in text:
            return folder
    return None


def extract_speed(text):
    for word in ("slow", "normal", "fast"):
        if word in text:
            return word
    return None


def extract_provider(text):
    for provider in ("gmail", "outlook", "hotmail", "yahoo"):
        if provider in text:
            return "outlook" if provider == "hotmail" else provider
    return None


# ---------------------------------------------------------------------------
# Intent representation
# ---------------------------------------------------------------------------

@dataclass
class Intent:
    name: str
    params: dict = field(default_factory=dict)
    raw_text: str = ""


# Top-level (idle-state) intents. Order matters: more specific patterns are
# checked before general ones. Each value is a tuple of regexes; any match
# is enough.
_INTENT_RULES = [
    ("help", (r"\bhelp\b", r"what can (i|you) say", r"list (of )?commands",
               r"available commands")),
    ("logout", (r"\blog\s*out\b", r"\bsign\s*out\b", r"\bexit\b")),
    ("cancel", (r"\bcancel\b", r"\bnever\s*mind\b", r"\bstop\b", r"\bgo back\b")),
    ("set_voice_speed", (r"\bvoice speed to (slow|normal|fast)\b",
                           r"\bset speed to (slow|normal|fast)\b",
                           r"\bspeak (slow|slower|fast|faster)\b")),
    ("set_default_folder", (r"\bdefault folder to (inbox|sent|trash)\b",
                              r"\bmake (my |the )?default folder (inbox|sent|trash)\b",
                              r"\balways (open|start) (on|at|in) (the )?(inbox|sent|trash)\b")),
    ("go_settings", (r"\bsettings\b", r"\bpreferences\b")),
    ("go_home", (r"\bhome\b", r"\bmain menu\b")),
    ("read_inbox", (r"\bread (my |the )?inbox\b", r"\bcheck (my |the )?inbox\b",
                     r"\bopen (my |the )?inbox\b", r"\bwhats in my inbox\b",
                     r"\bany new (email|emails|mail)\b")),
    # Note: a bare "new email/mail" pattern is deliberately NOT matched
    # here -- it would swallow "compose new email" (below), since
    # read_inbox is checked first. "any new email" is specific enough
    # to avoid that collision.
    ("navigate_folder", (r"\bgo to (the )?(inbox|sent|trash)\b",
                          r"\bnavigate to (the )?(inbox|sent|trash)\b",
                          r"\bopen (the )?(inbox|sent|trash) folder\b",
                          r"\bswitch to (the )?(inbox|sent|trash)\b",
                          r"\bshow (me )?(the )?(inbox|sent|trash)\b")),
    ("read_email", (r"\bread (email|message)\b", r"\bopen (email|message)\b",
                     r"\bplay (email|message)\b")),
    ("compose_email", (r"\bcompose\b", r"\bnew email\b", r"\bwrite (an? )?email\b",
                        r"\bcreate (an? )?email\b", r"\bsend a new email\b")),
    ("reply_email", (r"\breply\b", r"\brespond\b", r"\banswer this\b")),
    ("delete_email", (r"\bdelete\b", r"\bremove (this |the )?email\b",
                       r"\btrash (this |the )?email\b")),
]
_INTENT_RULES_DICT = dict(_INTENT_RULES)


def _as_list(transcripts):
    """Normalize the parse() input to a non-empty-first list of candidate
    strings, best guess first. Accepts a single string (back-compat with
    every earlier caller) or a list of alternative transcripts."""
    if isinstance(transcripts, str):
        transcripts = [transcripts]
    return [t for t in (transcripts or []) if t and t.strip()]


class CommandParser:
    """Rule-based intent classifier and slot filler."""

    def parse(self, transcripts, state="idle"):
        alternatives = _as_list(transcripts)
        if not alternatives:
            return Intent("empty", {}, transcripts if isinstance(transcripts, str) else "")

        top_raw = alternatives[0]
        top_text = normalize(top_raw)

        state_handler = getattr(self, f"_parse_{state}", None)
        if state_handler:
            return state_handler(top_text, top_raw, alternatives)
        return self._parse_idle(top_text, top_raw, alternatives)

    # -- helpers: try each alternative until one produces a usable result --

    @staticmethod
    def _first_hit(alternatives, extractor):
        """Run `extractor(normalized_text, raw_text)` against each
        alternative transcript in order and return the first non-None
        result, or None if nothing worked. Used where there's no
        reliable way to call one successful match "more complete" than
        another (matching a provider name, a yes/no confirmation) -- here
        the recognizer's own confidence ranking (alternatives[0] is its
        best guess) is respected as-is."""
        for raw in alternatives:
            result = extractor(normalize(raw), raw)
            if result is not None:
                return result
        return None

    @staticmethod
    def _best_hit(alternatives, extractor, score=len):
        """Run `extractor(normalized_text, raw_text)` against EVERY
        alternative (not stopping at the first success) and return the
        highest-scoring non-None result. Used specifically for email
        extraction: the top (highest-confidence) alternative succeeding
        at all does NOT mean it's the best answer -- it can still be a
        truncated fragment (e.g. the recognizer mangling an unfamiliar
        name down to just a trailing number, which is still a
        "successful", syntactically valid extraction on its own). The
        default score prefers the longer/more complete reconstruction,
        since a truncated address is exactly the failure mode this
        exists to catch."""
        best, best_score = None, -1
        for raw in alternatives:
            result = extractor(normalize(raw), raw)
            if result is None:
                continue
            s = score(result)
            if s > best_score:
                best, best_score = result, s
        return best

    @staticmethod
    def _local_part_length(email):
        """Score an extracted email by how much of it sits before '@' --
        used to prefer the more complete of several candidate
        extractions over one that's merely syntactically valid."""
        return len(email.split("@", 1)[0]) if email and "@" in email else 0

    @staticmethod
    def _any_match(alternatives, pattern):
        """True if ANY alternative transcript (not just the top guess)
        matches `pattern` once normalized. Used for short keyword
        confirmations ("send", "cancel", "delete", "yes", "log in") --
        these are short enough that alternatives rarely disagree in
        meaning, so recovering from the top guess mishearing a single
        short word is a safe, low-risk win."""
        return any(re.search(pattern, normalize(raw)) for raw in alternatives)

    # -- multi-turn (non-idle) states ------------------------------------

    def _parse_awaiting_login_email(self, text, raw, alternatives):
        if self._matches(text, _INTENT_RULES_DICT["help"]):
            return Intent("help", {}, raw)
        if re.search(r"\bspell\b", text):
            return Intent("spell_email", {}, raw)
        email = self._best_hit(alternatives, lambda t, r: extract_email(t), score=self._local_part_length)
        return Intent("provide_email", {"email": email}, raw)

    def _parse_awaiting_spelled_email(self, text, raw, alternatives):
        if self._matches(text, _INTENT_RULES_DICT["cancel"]):
            return Intent("cancel", {}, raw)
        # Spelling uses the RAW transcript of each alternative (not the
        # lower-cased/punctuation-stripped `text`), since word boundaries
        # and case are irrelevant here but a stripped character could
        # change the result. vote_spelled_alternatives() aligns every
        # alternative position-by-position and votes (see its
        # docstring), which recovers from a single mis-heard letter more
        # often than picking one alternative's answer wholesale.
        email = vote_spelled_alternatives(alternatives)
        return Intent("provide_spelled_email", {"email": email}, raw)

    def _parse_awaiting_spelled_email_confirmation(self, text, raw, alternatives):
        if re.search(r"\b(yes|yeah|yep|correct|right|confirm)\b", text):
            return Intent("confirm_spelled_email", {}, raw)
        if re.search(r"\b(no|nope|wrong|incorrect)\b", text) or self._matches(text, _INTENT_RULES_DICT["cancel"]):
            return Intent("retry_spelled_email", {}, raw)
        return Intent("unrecognized_confirmation", {}, raw)

    def _parse_awaiting_provider(self, text, raw, alternatives):
        provider = self._first_hit(alternatives, lambda t, r: extract_provider(t))
        if provider:
            return Intent("provide_provider", {"provider": provider}, raw)
        return Intent("unknown", {}, raw)

    def _parse_awaiting_login_password(self, text, raw, alternatives):
        # Passwords are not lower-cased/stripped of punctuation -- app
        # passwords are case-sensitive -- and there's no way to validate
        # a password without attempting a real login, so alternatives
        # aren't tried here; the top (most confident) transcript is used,
        # exactly as before.
        return Intent("provide_password", {"password": (raw or "").strip()}, raw)

    def _parse_awaiting_login_confirmation(self, text, raw, alternatives):
        if self._any_match(alternatives, r"\b(log\s*in|sign\s*in|yes|yeah|yep|confirm|continue)\b"):
            return Intent("confirm_login", {}, raw)
        if self._any_match(alternatives, r"\b(no|cancel|start over|nope)\b"):
            return Intent("cancel", {}, raw)
        return Intent("unrecognized_confirmation", {}, raw)

    def _parse_awaiting_compose_recipient(self, text, raw, alternatives):
        if self._matches(text, _INTENT_RULES_DICT["cancel"]):
            return Intent("cancel", {}, raw)
        email = self._best_hit(alternatives, lambda t, r: extract_email(t), score=self._local_part_length)
        return Intent("provide_recipient", {"email": email}, raw)

    def _parse_awaiting_compose_subject(self, text, raw, alternatives):
        if self._matches(text, _INTENT_RULES_DICT["cancel"]):
            return Intent("cancel", {}, raw)
        if "skip" in text:
            return Intent("provide_subject", {"subject": ""}, raw)
        return Intent("provide_subject", {"subject": (raw or "").strip()}, raw)

    def _parse_awaiting_compose_body(self, text, raw, alternatives):
        if self._matches(text, _INTENT_RULES_DICT["cancel"]):
            return Intent("cancel", {}, raw)
        return Intent("provide_body", {"body": (raw or "").strip()}, raw)

    def _parse_awaiting_send_confirmation(self, text, raw, alternatives):
        if self._any_match(alternatives, r"\bcancel\b"):
            return Intent("cancel", {}, raw)
        if self._any_match(alternatives, r"\bsend\b"):
            return Intent("confirm_send", {}, raw)
        return Intent("unrecognized_confirmation", {}, raw)

    def _parse_awaiting_delete_confirmation(self, text, raw, alternatives):
        if self._any_match(alternatives, r"\b(cancel|no)\b"):
            return Intent("cancel", {}, raw)
        if self._any_match(alternatives, r"\b(delete|confirm|yes)\b"):
            return Intent("confirm_delete", {}, raw)
        return Intent("unrecognized_confirmation", {}, raw)

    # -- idle state: generic top-level commands --------------------------

    def _parse_idle(self, text, raw, alternatives):
        for candidate_raw in alternatives:
            candidate_text = normalize(candidate_raw)
            for name, patterns in _INTENT_RULES:
                if self._matches(candidate_text, patterns):
                    intent = Intent(name, {}, raw)
                    if name in ("read_email", "delete_email"):
                        intent.params["number"] = extract_number(candidate_text)
                    elif name in ("navigate_folder", "set_default_folder"):
                        intent.params["folder"] = extract_folder(candidate_text)
                    elif name == "set_voice_speed":
                        intent.params["speed"] = extract_speed(candidate_text)
                    return intent
        return Intent("unknown", {}, raw)

    @staticmethod
    def _matches(text, patterns):
        return any(re.search(p, text) for p in patterns)
