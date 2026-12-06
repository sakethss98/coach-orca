"""Nightly backups and pruning, run by the always-on process (server.py's scheduler).

Backups: SQLite's backup API copies the database and the chat checkpoints (safe while the bot writes) into
data/backups/, then `rclone` uploads them off the host to BACKUP_REMOTE (e.g. "spaces:coach-backups"; configured
on the host through rclone's own RCLONE_CONFIG_* variables, ideally a `crypt` remote so the copy is encrypted).
The newest 7 nights are kept, here and there. Without BACKUP_REMOTE the copy stays local and /status says so.

Restore (README "Restore", scripts/restore.py): `check_restore` restores a night into a scratch folder and proves it
works (integrity, rows, the pending migration, every stored secret decrypts with this key, chats read back), never
touching the live files; `apply_restore` (process stopped) keeps the live files aside and copies the night in.

Pruning: chat checkpoints (LangGraph threads) of sessions idle for over 7 days are deleted; the messages table
keeps the transcript.
"""
import hashlib
import logging
import shutil
import tempfile
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import db
from core.config import CHECKPOINT_DB_PATH, ROOT, env_optional

BACKUP_DIR = ROOT / "data" / "backups"
KEEP = 7
PRUNE_AFTER = timedelta(days=7)          # was 30: the agent's context now comes from the messages table (2026-12-05)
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
    """Delete the LangGraph checkpoints of chat sessions idle for over 7 days. Returns how many threads."""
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


# --- restore ----------------------------------------------------------------------------------------------------

DB_NAME, CHECKPOINTS_NAME = "oura_coach.db", "checkpoints.db"
COUNTED = ("users", "messages", "food_log", "plans", "goals", "memory", "wearable_connections", "daily_scores")


def fetch_remote(night: str, remote: str, dest: Path) -> Path:
    """Download one night's folder from the remote (rclone) into dest/<night>."""
    target = dest / night
    subprocess.run(["rclone", "copy", f"{remote}/{night}", str(target)], check=True, capture_output=True, timeout=600)
    return target


def remote_nights(remote: str) -> list[str]:
    listed = subprocess.run(["rclone", "lsf", "--dirs-only", remote], check=True, capture_output=True, text=True,
                            timeout=120).stdout.split()
    return sorted(d.rstrip("/") for d in listed)


def key_fingerprint() -> str:
    """A short fingerprint of the encryption key in use (never the key): compare copies without showing them."""
    from core import crypto
    key = env_optional("COACH_SECRET_KEY") or crypto.KEY_FILE.read_text().strip()
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def _counts(path: Path) -> tuple[str, dict]:
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in COUNTED if t in tables}
        return conn.execute("PRAGMA integrity_check").fetchone()[0], counts
    finally:
        conn.close()


def check_restore(folder: Path, db_name: str = DB_NAME) -> dict:
    """Restore a night's backup into a scratch folder and check it can run: never touches the live files.
    Returns {"ok", "integrity", "counts", "migrated", "secrets", "unreadable", "threads", "problems"}."""
    from core import crypto
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        _copy(folder / db_name, scratch / db_name)
        integrity, counts = _counts(scratch / db_name)
        if integrity != "ok":
            problems.append(f"{db_name} integrity: {integrity}")
        before = db.db_path()
        db.set_db_path(scratch / db_name)
        try:
            db.init_db()                                     # runs any pending migration on the copy (backup first)
            migrated = True
        except Exception as e:
            migrated = False
            problems.append(f"migration failed ({type(e).__name__})")
        finally:
            db.set_db_path(before)
        secrets = unreadable = 0
        conn = sqlite3.connect(scratch / db_name)
        try:
            values = [v for row in conn.execute("SELECT access_enc, refresh_enc FROM wearable_connections")
                      for v in row if v]
            values += [r[0] for r in conn.execute("SELECT ical_url_enc FROM user_settings WHERE ical_url_enc IS NOT NULL")]
        finally:
            conn.close()
        for value in values:
            secrets += 1
            try:
                crypto.decrypt(value)
            except crypto.SecretUnreadable:
                unreadable += 1
        if unreadable:
            problems.append(f"{unreadable} of {secrets} stored secrets don't decrypt with this key")
        threads = 0
        if (folder / CHECKPOINTS_NAME).exists():
            _copy(folder / CHECKPOINTS_NAME, scratch / CHECKPOINTS_NAME)
            cp_integrity, _ = _counts(scratch / CHECKPOINTS_NAME)
            if cp_integrity != "ok":
                problems.append(f"{CHECKPOINTS_NAME} integrity: {cp_integrity}")
            conn = sqlite3.connect(scratch / CHECKPOINTS_NAME)
            try:
                threads = conn.execute("SELECT COUNT(DISTINCT thread_id) FROM checkpoints").fetchone()[0]
            finally:
                conn.close()
        else:
            problems.append(f"no {CHECKPOINTS_NAME} in the backup")
    return {"ok": not problems, "integrity": integrity, "counts": counts, "migrated": migrated, "secrets": secrets,
            "unreadable": unreadable, "threads": threads, "problems": problems}


def apply_restore(folder: Path, live_db: Path, live_checkpoints: Path, now: datetime | None = None,
                  db_name: str = DB_NAME) -> list[Path]:
    """Put a night's backup in place of the live files (the process must be stopped). The live files are kept
    next to them as <name>.before-restore-<time>.db first. Returns the kept paths."""
    stamp = f"{(now or datetime.now()):%Y%m%d-%H%M%S}"
    kept = []
    for name, live in ((db_name, live_db), (CHECKPOINTS_NAME, live_checkpoints)):
        if not (folder / name).exists():
            continue
        if live.exists():
            aside = live.with_name(f"{live.stem}.before-restore-{stamp}.db")
            _copy(live, aside)
            kept.append(aside)
        _copy(folder / name, live)
    return kept
