import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from nlp_engine import (
    CommandParser,
    extract_email,
    extract_number,
    extract_folder,
    parse_spelled_input,
    vote_spelled_alternatives,
    nato_spell_out,
    normalize,
)


class TestEmailExtraction(unittest.TestCase):
    def test_symbol_form(self):
        self.assertEqual(extract_email("my email is john@gmail.com"), "john@gmail.com")

    def test_spoken_at_and_dot(self):
        self.assertEqual(
            extract_email("my email is john dot smith at gmail dot com"),
            "john.smith@gmail.com",
        )

    def test_no_email_present(self):
        self.assertIsNone(extract_email("read my inbox"))

    def test_natural_lead_ins_are_stripped(self):
        self.assertEqual(extract_email("it's chidi at yahoo dot com"), "chidi@yahoo.com")
        self.assertEqual(extract_email("that's chidi at yahoo dot com"), "chidi@yahoo.com")
        self.assertEqual(extract_email("my email address is chidi at yahoo dot com"), "chidi@yahoo.com")

    def test_name_split_by_a_pause_is_not_truncated(self):
        """Regression test for a real reported bug: a short pause between
        a name and a trailing number (a very common pattern -- birth
        years, ages) was making the browser transcribe them as separate
        words, and the old extractor kept only the LAST word touching
        '@', silently dropping the name and returning something like
        '20@gmail.com' instead of 'chukwu20@gmail.com'."""
        self.assertEqual(extract_email("chukwu twenty at gmail dot com"), "chukwu20@gmail.com")
        self.assertEqual(extract_email("my email is ada eze at yahoo dot com"), "adaeze@yahoo.com")
        self.assertEqual(
            extract_email("my email address is oluwaseun twenty twenty at outlook dot com"),
            "oluwaseun2020@outlook.com",
        )
        self.assertEqual(extract_email("chidi ninety five at gmail dot com"), "chidi95@gmail.com")

    def test_literal_at_symbol_already_in_transcript_still_collapses_the_name(self):
        """Regression test for real reported (and screenshotted) failures:
        the browser sometimes renders "at" directly as a literal '@' in
        the transcript rather than the word "at" -- e.g. hearing "chukwu
        twenty at gmail dot com" but transcribing it as "chukwu
        20@gmail.com" or even "EGBULONEU 20@gmail.com". Because
        "20@gmail.com" is ALREADY a syntactically valid-looking email on
        its own, a naive extractor would return it immediately and never
        notice the name sitting right in front of it. extract_email must
        still collapse the name in -- this is not conditional on "at"
        having been spoken as a word."""
        self.assertEqual(extract_email(normalize("EGBULONEU 20@gmail.com")), "egbuloneu20@gmail.com")
        self.assertEqual(extract_email(normalize("Vybz Centra 20@gmail.com")), "vybzcentra20@gmail.com")

    def test_hesitation_filler_words_are_dropped_not_joined_in(self):
        self.assertEqual(extract_email("uh 20 at gmail dot com"), "20@gmail.com")
        self.assertEqual(
            extract_email(normalize("um my email is uh chukwu at gmail dot com")), "chukwu@gmail.com"
        )

    def test_embedding_in_an_unrelated_long_sentence_is_a_known_tradeoff(self):
        """Deliberate, documented tradeoff: collapsing every word before
        '@' (needed to fix the truncation bug above) means an email
        address genuinely embedded deep inside an unrelated sentence gets
        joined together too. This isn't a realistic response to "what is
        your email address?" (the only context this function is actually
        used in), and the result is at least recognizably garbled rather
        than a plausible-looking wrong address, so it's caught by the
        read-back/confirmation step rather than silently accepted."""
        self.assertEqual(extract_email("send it to jane at yahoo dot com please"), "sendittojane@yahoo.com")


class TestSpelledInputParsing(unittest.TestCase):
    def test_nato_alphabet(self):
        self.assertEqual(
            parse_spelled_input("charlie hotel uniform kilo whiskey uniform at gmail dot com"),
            "chukwu@gmail.com",
        )

    def test_plain_letters(self):
        self.assertEqual(parse_spelled_input("c h i d i at gmail dot com"), "chidi@gmail.com")

    def test_fuzzy_recovers_a_slightly_misheard_nato_word(self):
        self.assertEqual(
            parse_spelled_input("charlie hotell uniform kilo whiskey uniform at gmail dot com"),
            "chukwu@gmail.com",
        )
        self.assertEqual(
            parse_spelled_input("charlie hotel unaform kilo whiskey uniform at gmail dot com"),
            "chukwu@gmail.com",
        )

    def test_unrecognizable_word_before_at_is_dropped_not_inserted(self):
        # A completely unrelated word should shorten the result, never
        # get inserted as literal garbage into the middle of a name.
        result = parse_spelled_input("charlie zzqqxx uniform kilo whiskey uniform at gmail dot com")
        self.assertIsNotNone(result)
        self.assertNotIn("zzqqxx", result)

    def test_domain_words_kept_literally_after_at(self):
        self.assertEqual(parse_spelled_input("c h i d i at yahoo dot com"), "chidi@yahoo.com")
        self.assertEqual(parse_spelled_input("c h i d i at outlook dot com"), "chidi@outlook.com")

    def test_gibberish_returns_none(self):
        self.assertIsNone(parse_spelled_input("this is complete gibberish with no symbols"))


class TestVotedSpelledAlternatives(unittest.TestCase):
    """vote_spelled_alternatives() replaced the old approach of parsing
    only the browser's #1 transcript (or picking one alternative
    wholesale). These are regression tests for the reported real-world
    symptom: the recognizer occasionally swaps one acoustically similar
    letter for another -- e.g. hearing "A" (alpha) as "E" (echo) -- in
    an otherwise-correct spelling."""

    def test_recovers_when_top_alternative_mishears_one_letter(self):
        # Top guess (rank 0) mishears the first letter, alpha -> echo.
        # Two lower-ranked alternatives hear it correctly. Every
        # alternative independently produces a syntactically valid,
        # SAME-LENGTH email, so this exercises the position-by-position
        # vote, not just "pick the longest".
        alternatives = [
            "echo delta echo at gmail dot com",   # wrong: ede@gmail.com
            "alpha delta echo at gmail dot com",  # right: ade@gmail.com
            "alpha delta echo at gmail dot com",  # right: ade@gmail.com
        ]
        self.assertEqual(vote_spelled_alternatives(alternatives), "ade@gmail.com")

    def test_single_alternative_parsing_would_have_kept_the_wrong_letter(self):
        # Demonstrates the actual bug being fixed: parsing only the top
        # alternative (the old behaviour) returns the wrong address.
        top_only = "echo delta echo at gmail dot com"
        self.assertEqual(parse_spelled_input(top_only), "ede@gmail.com")
        # vote_spelled_alternatives(), given the full N-best list, gets
        # the same case right (see test above).

    def test_falls_back_to_best_single_attempt_when_lengths_disagree(self):
        # Alternatives disagree on STRUCTURE (a dropped word), not just
        # a substituted letter -- there's nothing to align position by
        # position, so this should fall back to the single most complete
        # valid attempt rather than raising or returning nonsense.
        alternatives = [
            "charlie hotel uniform kilo whiskey uniform at gmail dot com",  # chukwu@gmail.com
            "charlie hotel uniform at gmail dot com",  # chu@gmail.com (shorter -- dropped words)
        ]
        self.assertEqual(vote_spelled_alternatives(alternatives), "chukwu@gmail.com")

    def test_no_valid_alternative_returns_none(self):
        self.assertIsNone(vote_spelled_alternatives(["complete gibberish", "more gibberish"]))

    def test_empty_list_returns_none(self):
        self.assertIsNone(vote_spelled_alternatives([]))


class TestNatoSpellOut(unittest.TestCase):
    """nato_spell_out() drives the spoken confirmation read-back -- it
    should read words (alpha, echo...), not bare letters, since bare
    letters spoken aloud are exactly the ambiguity this whole feature
    exists to avoid."""

    def test_reads_back_words_not_bare_letters(self):
        self.assertEqual(
            nato_spell_out("ade@gmail.com"),
            "alpha, delta, echo, at, gmail, dot, com",
        )

    def test_covers_digits_in_the_local_part(self):
        self.assertEqual(nato_spell_out("a2@yahoo.com"), "alpha, two, at, yahoo, dot, com")

    def test_domain_is_read_as_whole_words_not_spelled_out(self):
        # The domain should never be spelled letter-by-letter -- only
        # the local part, which is the part actually built from
        # ambiguous individual letters.
        self.assertEqual(nato_spell_out("ade@outlook.com"), "alpha, delta, echo, at, outlook, dot, com")


class TestNumberExtraction(unittest.TestCase):
    def test_digit(self):
        self.assertEqual(extract_number("read email 3"), 3)

    def test_word(self):
        self.assertEqual(extract_number("read email three"), 3)

    def test_ordinal_word(self):
        self.assertEqual(extract_number("open the second email"), 2)

    def test_missing(self):
        self.assertIsNone(extract_number("read my inbox"))


class TestFolderExtraction(unittest.TestCase):
    def test_sent(self):
        self.assertEqual(extract_folder("go to sent folder"), "sent")

    def test_trash(self):
        self.assertEqual(extract_folder("navigate to trash"), "trash")


class TestIntentClassification(unittest.TestCase):
    def setUp(self):
        self.parser = CommandParser()

    def test_read_inbox(self):
        self.assertEqual(self.parser.parse("read my inbox", "idle").name, "read_inbox")
        self.assertEqual(self.parser.parse("check my inbox please", "idle").name, "read_inbox")

    def test_read_email_with_number(self):
        intent = self.parser.parse("read email 2", "idle")
        self.assertEqual(intent.name, "read_email")
        self.assertEqual(intent.params["number"], 2)

    def test_compose(self):
        self.assertEqual(self.parser.parse("compose new email", "idle").name, "compose_email")
        self.assertEqual(self.parser.parse("write an email", "idle").name, "compose_email")

    def test_reply(self):
        self.assertEqual(self.parser.parse("reply", "idle").name, "reply_email")

    def test_delete_with_number(self):
        intent = self.parser.parse("delete email 4", "idle")
        self.assertEqual(intent.name, "delete_email")
        self.assertEqual(intent.params["number"], 4)

    def test_navigate_folder(self):
        intent = self.parser.parse("go to sent folder", "idle")
        self.assertEqual(intent.name, "navigate_folder")
        self.assertEqual(intent.params["folder"], "sent")

    def test_help_and_logout(self):
        self.assertEqual(self.parser.parse("help", "idle").name, "help")
        self.assertEqual(self.parser.parse("log out", "idle").name, "logout")

    def test_unknown(self):
        self.assertEqual(self.parser.parse("what is the weather today", "idle").name, "unknown")

    def test_empty(self):
        self.assertEqual(self.parser.parse("", "idle").name, "empty")
        self.assertEqual(self.parser.parse("   ", "idle").name, "empty")

    def test_login_email_state(self):
        intent = self.parser.parse("john at gmail dot com", "awaiting_login_email")
        self.assertEqual(intent.name, "provide_email")
        self.assertEqual(intent.params["email"], "john@gmail.com")

    def test_login_email_state_help_still_works(self):
        intent = self.parser.parse("help", "awaiting_login_email")
        self.assertEqual(intent.name, "help")

    def test_compose_subject_skip(self):
        intent = self.parser.parse("skip", "awaiting_compose_subject")
        self.assertEqual(intent.name, "provide_subject")
        self.assertEqual(intent.params["subject"], "")

    def test_send_confirmation(self):
        self.assertEqual(self.parser.parse("send", "awaiting_send_confirmation").name, "confirm_send")
        self.assertEqual(self.parser.parse("cancel", "awaiting_send_confirmation").name, "cancel")
        self.assertEqual(
            self.parser.parse("maybe later", "awaiting_send_confirmation").name,
            "unrecognized_confirmation",
        )

    def test_delete_confirmation(self):
        self.assertEqual(self.parser.parse("delete", "awaiting_delete_confirmation").name, "confirm_delete")
        self.assertEqual(self.parser.parse("cancel", "awaiting_delete_confirmation").name, "cancel")

    def test_confirmation_states_recover_from_a_lower_ranked_alternative(self):
        """A misheard top guess for a short confirmation word ('send'
        heard as 'cent') can still be recovered if a lower-ranked
        alternative got it right."""
        self.assertEqual(
            self.parser.parse(["cent", "send"], "awaiting_send_confirmation").name, "confirm_send"
        )
        self.assertEqual(
            self.parser.parse(["yes lit", "log in"], "awaiting_login_confirmation").name, "confirm_login"
        )
        self.assertEqual(
            self.parser.parse(["belete", "delete"], "awaiting_delete_confirmation").name, "confirm_delete"
        )

    def test_set_voice_speed(self):
        intent = self.parser.parse("set voice speed to fast", "idle")
        self.assertEqual(intent.name, "set_voice_speed")
        self.assertEqual(intent.params["speed"], "fast")


if __name__ == "__main__":
    unittest.main()
