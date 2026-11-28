"""Mark this machine's database as moved to the host, so it never runs here again (README "Host setup").

    python scripts/move_to_host.py --copy-to <folder>   # stop the bot first: a consistent copy of both databases,
                                                         # marked as moved here (not in the copy)
    python scripts/move_to_host.py --unmark              # undo the mark (only if the host copy is not in use)

Oura refresh tokens are single-use: if this copy and the host's both ran, whichever refreshed second would be
locked out. After --copy-to, server.py / bot.py refuse to start on this machine.
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import db  # noqa: E402
from core.config import CHECKPOINT_DB_PATH, DB_PATH  # noqa: E402


def copy(src: Path, dest: Path) -> None:
    source, target = sqlite3.connect(src), sqlite3.connect(dest)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--copy-to", type=Path, help="folder to write the copies into (then upload them to the host)")
    group.add_argument("--unmark", action="store_true", help="allow this copy to run again")
    parser.add_argument("--host", default="the host", help="where it is going, for the message shown here later")
    args = parser.parse_args()
    db.init_db()
    if args.unmark:
        db.set_meta("moved_to", None)
        print("This copy may run again. Make sure the host copy is stopped first.")
        return
    if db.get_meta("moved_to"):
        sys.exit(f"Already moved to {db.get_meta('moved_to')}; nothing copied.")
    args.copy_to.mkdir(parents=True, exist_ok=True)
    copy(DB_PATH, args.copy_to / DB_PATH.name)
    if CHECKPOINT_DB_PATH.exists():
        copy(CHECKPOINT_DB_PATH, args.copy_to / CHECKPOINT_DB_PATH.name)
    db.set_meta("moved_to", f"{args.host} on {datetime.now():%Y-%m-%d %H:%M}")
    print(f"Copied to {args.copy_to}/ and marked this copy as moved: it won't start here again.\n"
          "Next: upload both files and data/gssi_index/ to the host, and put COACH_SECRET_KEY (the value in\n"
          "data/secret.key) into the host's secret store, or the host can't read the stored tokens.")


if __name__ == "__main__":
    main()
