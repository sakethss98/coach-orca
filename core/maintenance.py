"""Nightly backups and pruning, run by the always-on process (server.py's scheduler).

Backups: SQLite's backup API copies the database and the chat checkpoints (safe while the bot writes) into
data/backups/, then `rclone` uploads them off the host to BACKUP_REMOTE (e.g. "spaces:coach-backups"; configured
on the host through rclone's own RCLONE_CONFIG_* variables, ideally a `crypt` remote so the copy is encrypted).
The newest 7 nights are kept, here and there. Without BACKUP_REMOTE the copy stays local and /status says so.

Restore (README "Host setup"): stop the process, copy a backup over oura_coach.db (and checkpoints.db), start it.

Pruning: chat checkpoints (LangGraph threads) of sessions idle for over 30 days are deleted; the messages table
keeps the transcript.
"""
import logging
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import db
from core.config import CHECKPOINT_DB_PATH, ROOT, env_optional

BACKUP_DIR = ROOT / "data" / "backups"
KEEP = 7
PRUNE_AFTER = timedelta(days=30)
log = logging.getLogger(__name__)


def _copy(src: Path, dest: Path) -> None:
    source, target = sqlite3.connect(src), sqlite3.connect(dest)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def _keep_newest(folder: Path, keep: int = KEEP) -> None:
    nights = sorted(p for p in folder.iterdir() if p.is_dir())
    for old in nights[:-keep]:
        shutil.rmtree(old)


def upload(folder: Path, remote: str) -> None:
    """Copy one night's folder to the remote, then keep only its newest 7 nights there."""
    subprocess.run(["rclone", "copy", str(folder), f"{remote}/{folder.name}"], check=True, capture_output=True,
                   timeout=600)
    listed = subprocess.run(["rclone", "lsf", "--dirs-only", remote], check=True, capture_output=True, text=True,
                            timeout=120).stdout.split()
    for old in sorted(d.rstrip("/") for d in listed)[:-KEEP]:
        subprocess.run(["rclone", "purge", f"{remote}/{old}"], check=True, capture_output=True, timeout=600)


def backup(now: datetime | None = None, checkpoints: Path = CHECKPOINT_DB_PATH, remote: str | None = None) -> dict:
    """One night's backup. Returns {"folder", "uploaded", "detail"} and records it in the backups table."""
    now = now or datetime.now(timezone.utc)
    remote = remote if remote is not None else env_optional("BACKUP_REMOTE")
    folder = BACKUP_DIR / f"{now:%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    _copy(db.db_path(), folder / db.db_path().name)
    if checkpoints.exists():
        _copy(checkpoints, folder / checkpoints.name)
    _keep_newest(BACKUP_DIR)
    uploaded, detail = False, "no BACKUP_REMOTE set: kept on this host only"
    if remote:
        try:
            upload(folder, remote)
            uploaded, detail = True, None
        except Exception as e:
            detail = f"upload failed ({type(e).__name__})"
    db.add_backup(folder.name, uploaded, detail, now)
    return {"folder": folder, "uploaded": uploaded, "detail": detail}


def prune_checkpoints(checkpoints: Path = CHECKPOINT_DB_PATH, now: datetime | None = None) -> int:
    """Delete the LangGraph checkpoints of chat sessions idle for over 30 days. Returns how many threads."""
    now = now or datetime.now(timezone.utc)
    threads = db.chat_threads_idle_since(now - PRUNE_AFTER)
    if not threads or not checkpoints.exists():
        return 0
    conn = sqlite3.connect(checkpoints, timeout=10)
    try:
        with conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in ("checkpoints", "writes"):
                if table in tables:
                    conn.executemany(f"DELETE FROM {table} WHERE thread_id = ?", [(t,) for t in threads])
    finally:
        conn.close()
    return len(threads)
