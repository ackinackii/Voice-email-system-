"""
analyze_logs.py
-----------------
A small reporting script over the command_history table (Table 3.2).

This is not part of the running web application -- it's a standalone
tool you can run after a testing session to help fill in Chapter Four
(Results / Testing) of the report: it prints a breakdown that lines up
with the evaluation metrics described in Section 2.3.8 (task completion
rate, average processing time, most common intents/commands).

Usage:
    python analyze_logs.py                 all users, last 500 commands
    python analyze_logs.py user@gmail.com   just that user
"""

import sys
from collections import Counter

import database


def main():
    database.init_db()
    user_id = sys.argv[1] if len(sys.argv) > 1 else None
    rows = database.get_command_history(user_id=user_id, limit=2000)

    if not rows:
        print("No commands logged yet. Use the system for a bit, then run this again.")
        return

    total = len(rows)
    successes = sum(1 for r in rows if r["success"])
    intents = Counter(r["recognized_intent"] for r in rows)
    avg_ms = sum(r["processing_time_ms"] or 0 for r in rows) / total

    print(f"Command history report{' for ' + user_id if user_id else ''}")
    print("=" * 60)
    print(f"Total commands logged:     {total}")
    print(f"Successful:                 {successes} ({successes / total:.1%})")
    print(f"Unrecognized / failed:      {total - successes} ({(total - successes) / total:.1%})")
    print(f"Average processing time:    {avg_ms:.1f} ms")
    print()
    print("Commands by recognized intent:")
    for intent, count in intents.most_common():
        print(f"  {intent:<28} {count:>5}  ({count / total:.1%})")
    print()
    print("Most common unrecognized phrases (check these against nlp_engine.py):")
    unknowns = [r["command_text"] for r in rows if r["recognized_intent"] == "unknown"]
    for phrase, count in Counter(unknowns).most_common(10):
        print(f"  \"{phrase}\"  x{count}")


if __name__ == "__main__":
    main()
