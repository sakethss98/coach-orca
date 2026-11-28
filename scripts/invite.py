"""Make an invite code for a new tester, or list the codes: python scripts/invite.py [--note "who"] [--list]

The tester opens the bot in Telegram and sends "/start <code>" (or taps https://t.me/<bot username>?start=<code>).
Each code works once. Codes are not secrets the way tokens are, but share each one only with its person.
"""
import argparse
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import db  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--note", help="who the code is for (only you see it)")
    parser.add_argument("--list", action="store_true", help="list every code and whether it was used")
    args = parser.parse_args()
    db.init_db()
    if args.list:
        for row in db.invites():
            used = f"used by user {row['used_by']} on {row['used_at'][:10]}" if row["used_by"] else "unused"
            print(f"{row['code']}  {used}  {row['note'] or ''}")
        return
    code = secrets.token_urlsafe(6)
    db.add_invite(code, args.note)
    print(f"Invite code: {code}\nThey send this to the bot: /start {code}")


if __name__ == "__main__":
    main()
