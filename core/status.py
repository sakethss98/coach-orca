"""The admin's /status: uptime, last sync per user and source, the last backup, the next jobs, MCP servers.
Plain facts built in code (no model). Never a token, a url or a message text."""
from datetime import datetime, timezone

from core import db, mcp_tools


def _ago(then: str | None, now: datetime) -> str:
    if not then:
        return "never"
    seconds = (now - datetime.fromisoformat(then)).total_seconds()
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 129600:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def _uptime(started: datetime, now: datetime) -> str:
    minutes = int((now - started).total_seconds() // 60)
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    return f"{days}d {hours}h {minutes}m" if days else f"{hours}h {minutes}m"


def build(started: datetime, jobs: list[tuple[str, datetime | None]], now: datetime | None = None,
          mcp: dict[str, bool] | None = None) -> str:
    """`jobs`: (name, next run) from the scheduler. `mcp`: {server: up}, read now when not given."""
    now = now or datetime.now(timezone.utc)
    lines = [f"Up {_uptime(started, now)}."]
    users = db.all_user_ids()
    lines.append(f"Users: {len(users)}.")
    syncs = db.connections()
    if syncs:
        lines.append("Last sync:")
        for c in syncs:
            failed = f", failing ({c['last_error']})" if c["last_error"] else ""
            lines.append(f"- user {c['user_id']} {c['source']}: {_ago(c['last_sync_at'], now)}{failed}")
    else:
        lines.append("Last sync: no wearable connected.")
    backup = db.last_backup()
    if backup:
        where = "off the host" if backup["uploaded"] else (backup["detail"] or "on this host only")
        lines.append(f"Last backup: {_ago(backup['created_at'], now)}, {where}.")
    else:
        lines.append("Last backup: none yet.")
    picks = db.device_picks()
    if picks:                    # what people said they wear in onboarding (demand for devices we don't read yet)
        lines.append("Devices picked: " + ", ".join(f"{name} {n}" for name, n in picks) + ".")
    last_day = db.get_meta("coach_day_last")
    lines.append(f"Coach day (every 15 min): last ran {_ago(last_day, now)}." if last_day
                 else "Coach day (every 15 min): hasn't run yet.")
    if jobs:
        lines.append("Next jobs:")
        lines += [f"- {name}: {when.astimezone(timezone.utc):%a %H:%M} UTC" if when else f"- {name}: paused"
                  for name, when in sorted(jobs, key=lambda j: (j[1] is None, j[1] or now))]
    servers = mcp if mcp is not None else mcp_tools.status()
    lines.append("MCP: " + ", ".join(f"{name} {'up' if up else 'down'}" for name, up in servers.items()) + ".")
    return "\n".join(lines)
