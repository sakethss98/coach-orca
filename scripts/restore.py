"""Restore a nightly backup (README "Restore").

By default this is a drill: the night is restored into a scratch folder and checked (integrity, rows, the pending
migration, every stored token and calendar link decrypts with this host's key, chats read back). The live files are
never touched. With --apply (the coach stopped first) the night replaces the live files, which are kept aside.

Usage:
  python scripts/restore.py --list                       # nights on BACKUP_REMOTE (and here)
  python scripts/restore.py --remote 20261201-093000     # drill: download from BACKUP_REMOTE and check
  python scripts/restore.py --local 20261201-093000      # drill on a night in data/backups/
  python scripts/restore.py --remote 20261201-093000 --apply   # the real restore (stop the coach first)
  python scripts/restore.py --key-fingerprint            # 12 characters to compare key copies (never the key)
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import maintenance  # noqa: E402
from core.config import CHECKPOINT_DB_PATH, DB_PATH, env_optional  # noqa: E402


def _running() -> bool:
    """The coach's systemd unit is active (on the host); False where there is no systemd."""
    if not shutil.which("systemctl"):
        return False
    return subprocess.run(["systemctl", "is-active", "--quiet", "oura-coach"]).returncode == 0


def main() -> None:
    p = argparse.ArgumentParser()
    where = p.add_mutually_exclusive_group()
    where.add_argument("--remote", metavar="NIGHT", help="a night on BACKUP_REMOTE")
    where.add_argument("--local", metavar="NIGHT", help="a night in data/backups/")
    p.add_argument("--list", action="store_true")
    p.add_argument("--apply", action="store_true", help="replace the live files (the coach must be stopped)")
    p.add_argument("--key-fingerprint", action="store_true")
    args = p.parse_args()
    remote = env_optional("BACKUP_REMOTE")
    if args.key_fingerprint:
        print(f"key fingerprint: {maintenance.key_fingerprint()}")
        return
    if args.list:
        local = sorted(d.name for d in maintenance.BACKUP_DIR.iterdir() if d.is_dir()) \
            if maintenance.BACKUP_DIR.exists() else []
        print("here:  ", ", ".join(local) or "none")
        print("remote:", ", ".join(maintenance.remote_nights(remote)) if remote else "no BACKUP_REMOTE set")
        return
    if not (args.remote or args.local):
        p.error("give --remote NIGHT or --local NIGHT (see --list)")
    with tempfile.TemporaryDirectory() as tmp:
        if args.remote:
            if not remote:
                sys.exit("No BACKUP_REMOTE set.")
            folder = maintenance.fetch_remote(args.remote, remote, Path(tmp))
            print(f"Downloaded {args.remote} from the remote.")
        else:
            folder = maintenance.BACKUP_DIR / args.local
        if not (folder / maintenance.DB_NAME).exists():
            sys.exit(f"No {maintenance.DB_NAME} in that night's backup.")
        report = maintenance.check_restore(folder)
        print(f"integrity: {report['integrity']}; migration: {'ok' if report['migrated'] else 'FAILED'}; "
              f"secrets decrypt: {report['secrets'] - report['unreadable']} of {report['secrets']}; "
              f"chat threads: {report['threads']}")
        print("rows: " + ", ".join(f"{t} {n}" for t, n in report["counts"].items()))
        print(f"key fingerprint: {maintenance.key_fingerprint()}")
        if not report["ok"]:
            sys.exit("NOT restorable: " + "; ".join(report["problems"]))
        print("Restorable.")
        if args.apply:
            if _running():
                sys.exit("The coach is running: `sudo systemctl stop oura-coach` first.")
            kept = maintenance.apply_restore(folder, DB_PATH, CHECKPOINT_DB_PATH)
            print("Restored. The files it replaced: " + (", ".join(str(k) for k in kept) or "none"))
            print("Start it: `sudo systemctl start oura-coach`, then /status from the admin chat.")


if __name__ == "__main__":
    main()
