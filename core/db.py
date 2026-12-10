"""SQLite storage for every user: plans, food, memory, messages, chat sessions, caches, scores, LLM traces.

Every function opens its own short-lived connection, so the module is safe to call
from any thread (the Telegram bot runs slow calls in asyncio.to_thread workers).
Every user-owned row has a `user_id`; functions take it as their first argument.
Wearable tokens and calendar links are stored encrypted (core/crypto.py); only connectors/tokens.py reads them.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from core.config import DB_PATH, TZ, env_optional

# Module-level so `--fixtures` runs can point everything at demo.db.
_db_path: Path = DB_PATH


def set_db_path(path: Path) -> None:
    global _db_path
    _db_path = path


def db_path() -> Path:
    return _db_path


# No ";" inside comments: init_db splits this on ";" to run it inside one transaction.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_chat_id TEXT UNIQUE,
    name             TEXT,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id          INTEGER PRIMARY KEY REFERENCES users(id),
    timezone         TEXT NOT NULL,      -- IANA name, e.g. America/Chicago
    enabled_modules  TEXT NOT NULL,      -- JSON list, e.g. ["training", "nutrition"]
    goal_template    TEXT NOT NULL,      -- key in config/score.yaml
    goal_rigor       TEXT NOT NULL,      -- light / moderate / intense
    score_cutoff     TEXT NOT NULL,      -- HH:MM local, the day's score is final after this
    goals_path       TEXT NOT NULL,      -- the person's goals file, relative to the repo root
    session_gap_min  INTEGER NOT NULL,   -- a new chat session starts after this many quiet minutes
    ask_before_changes INTEGER NOT NULL DEFAULT 1,  -- 1: changes to plans, goals, settings and deletes wait for a yes
    wearable         TEXT,               -- oura / whoop / apple / google / none (NULL: not asked yet)
    ical_url_enc     TEXT                -- their calendar feed, encrypted (core/crypto.py), NULL = no calendar
);

CREATE TABLE IF NOT EXISTS daily_log (
    user_id           INTEGER NOT NULL,
    date              TEXT NOT NULL,     -- YYYY-MM-DD
    metrics_json      TEXT,              -- the day's Oura metrics + baseline
    food_targets_json TEXT,              -- full-day targets computed by the nutrition module
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (user_id, date)
);

CREATE TABLE IF NOT EXISTS plans (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL DEFAULT 1,
    chat_session_id  INTEGER,            -- the chat session the check-in started in
    date             TEXT NOT NULL,      -- YYYY-MM-DD (core.day.day_of at check-in time)
    checkin_at       TEXT,               -- ISO local time the check-in started
    thread_id        TEXT,               -- LangGraph thread of the planner run
    status           TEXT NOT NULL,      -- awaiting_checkin / awaiting_confirm / planned / abandoned / expired
    source           TEXT NOT NULL,      -- planned (kept for older rows)
    energy           INTEGER,            -- 1-5, NULL = not answered
    soreness         INTEGER,            -- 0-5, NULL = not answered
    note             TEXT,               -- the check-in comment
    plan_json        TEXT,               -- final plan after policy_check
    llm_plan_json    TEXT,               -- what the LLM proposed
    overridden       INTEGER,            -- 0/1
    override_reasons TEXT,               -- JSON list of overrides
    completed        INTEGER,            -- 1 = done, NULL = not reported
    feeling          TEXT,
    done_at          TEXT,               -- ISO local time it was reported done
    actual_start     TEXT,               -- ISO local, from Oura when it recorded the workout
    actual_end       TEXT,
    done_by          TEXT,               -- chat / oura / mixed (who marked it done)
    details_json     TEXT,               -- numbers and reasons behind the plan
    requested_json   TEXT                -- what they asked for, and a pending consult (training planner)
);

CREATE TABLE IF NOT EXISTS plan_blocks_done (
    plan_id      INTEGER NOT NULL,
    block_index  INTEGER NOT NULL,       -- position in plan_json.blocks (0 for a single-block plan)
    start        TEXT NOT NULL,          -- ISO local
    end          TEXT NOT NULL,
    minutes      INTEGER NOT NULL,
    done_by      TEXT NOT NULL,          -- oura / chat
    created_at   TEXT NOT NULL,
    PRIMARY KEY (plan_id, block_index)
);

CREATE TABLE IF NOT EXISTS manual_workouts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    workout_type  TEXT NOT NULL,         -- HIIT / easy_run / long_run / walk / mobility / strength / yoga / other
    start         TEXT NOT NULL,         -- ISO local
    end           TEXT NOT NULL,         -- ISO local
    minutes       INTEGER,               -- as stated, NULL = length not given
    feeling       TEXT,
    plan_id       INTEGER,               -- the plan it completed, if any
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS food_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL DEFAULT 1,
    timestamp         TEXT NOT NULL,     -- when it was eaten: ISO local time with offset
    raw_text          TEXT NOT NULL,
    entry_type        TEXT,              -- meal / snack / drink / supplement
    est_protein_g     REAL,
    est_fiber_g       REAL,
    est_carbs_g       REAL,
    est_calories      REAL,
    est_caffeine_mg   REAL,
    alcohol_drinks    REAL,              -- standard drinks
    confidence        TEXT,              -- low / med / high
    logged_at         TEXT,              -- when the entry was saved
    updated_at        TEXT,              -- last edit
    user_numbers_json TEXT,              -- JSON list of fields the person stated (never re-estimated)
    nutrition_json    TEXT               -- JSON list of items: grams, numbers, USDA food or "approximate" (Part F)
);

CREATE TABLE IF NOT EXISTS memory (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    text        TEXT NOT NULL,
    kind        TEXT NOT NULL,           -- goal / diet / preference / instruction / context
    start_date  TEXT,                    -- YYYY-MM-DD inclusive, NULL = always
    end_date    TEXT,                    -- YYYY-MM-DD inclusive, NULL = always
    created_at  TEXT NOT NULL,
    intensity_cap INTEGER                -- "keep it light" while the fact applies: 3 light, 2 very light, NULL none
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    started_at    TEXT NOT NULL,
    last_user_at  TEXT NOT NULL,
    thread_id     TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL,
    chat_session_id  INTEGER NOT NULL,
    ts               TEXT NOT NULL,
    role             TEXT NOT NULL,      -- user / assistant
    text             TEXT NOT NULL,      -- a voice note is kept as its transcript (the audio never is)
    source           TEXT,               -- voice for a transcribed voice note, else NULL (typed)
    platform_id      TEXT                -- the chat app's id of a message the coach sent (a reply to it quotes it)
);

CREATE TABLE IF NOT EXISTS oura_cache (
    user_id     INTEGER PRIMARY KEY,     -- one cached fetch per user (the newest)
    fetched_at  TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,
    raw_json    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oura_history_cache (
    user_id     INTEGER PRIMARY KEY,     -- one cached range fetch per user (history questions, up to 90 days)
    fetched_at  TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,           -- exclusive, like oura_cache
    raw_json    TEXT NOT NULL            -- daily endpoints only (no heartrate)
);

CREATE TABLE IF NOT EXISTS unclassified_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    ts          TEXT NOT NULL,
    text        TEXT NOT NULL,           -- a message no skill fitted (routed to "other"), for the weekly review
    reason      TEXT
);

CREATE TABLE IF NOT EXISTS daily_scores (
    user_id          INTEGER NOT NULL,
    day              TEXT NOT NULL,
    score            INTEGER NOT NULL,
    components_json  TEXT NOT NULL,
    final            INTEGER NOT NULL,   -- 1 = stored after the cutoff, never recomputed
    computed_at      TEXT NOT NULL,
    PRIMARY KEY (user_id, day)
);

CREATE TABLE IF NOT EXISTS meal_suggestions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    day         TEXT NOT NULL,
    dish        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

-- Questions the coach asks once and never again (e.g. their body weight for fueling amounts).
CREATE TABLE IF NOT EXISTS questions_asked (
    user_id   INTEGER NOT NULL,
    question  TEXT NOT NULL,
    asked_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, question)
);

-- Onboarding v2 (core/onboarding.py): each answer saved the moment it's given, and where they are in the questions.
CREATE TABLE IF NOT EXISTS profile (
    user_id     INTEGER NOT NULL,
    key         TEXT NOT NULL,
    value_json  TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'user',     -- user | default (filled in by "just give me the plan")
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS onboarding (
    user_id     INTEGER PRIMARY KEY,
    status      TEXT NOT NULL,                    -- asking | review | done
    retries     INTEGER NOT NULL DEFAULT 0,       -- unclear answers to the current question
    started_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- The daily question's answer (core/daily.py): a typed device score, or how they feel and slept. One row a day.
CREATE TABLE IF NOT EXISTS daily_checkins (
    user_id       INTEGER NOT NULL,
    day           TEXT NOT NULL,
    asked_at      TEXT,
    energy        INTEGER,
    soreness      INTEGER,
    sleep_hours   REAL,
    score         REAL,                         -- a device score they typed (Whoop recovery %)
    score_source  TEXT,
    answered_at   TEXT,
    plan_json     TEXT,                         -- the day plan sent: {"session", "type", "start", "minutes"}
    PRIMARY KEY (user_id, day)
);

-- Every message the coach sends first, or chose not to send, and why (core/nudges.py).
CREATE TABLE IF NOT EXISTS nudge_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER NOT NULL,
    day       TEXT NOT NULL,
    kind      TEXT NOT NULL,                    -- daily_question, day_plan, activity_check…
    text      TEXT NOT NULL,
    status    TEXT NOT NULL,                    -- sent | skipped
    reason    TEXT NOT NULL,
    at        TEXT NOT NULL
);

-- Apple Watch via iOS Shortcuts (core/apple.py): a token per person (hashed for lookup, encrypted to show it again),
-- every payload received, and each day's numbers computed from the raw samples.
CREATE TABLE IF NOT EXISTS ingest_tokens (
    user_id     INTEGER PRIMARY KEY,
    token_hash  TEXT NOT NULL UNIQUE,
    token_enc   TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ingest_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER,
    kind          TEXT,
    payload_hash  TEXT,
    status        TEXT NOT NULL,              -- saved | duplicate | refused
    detail        TEXT,
    received_at   TEXT NOT NULL
);
-- Device data that comes to us (not fetched): one row per person, day and source, in the neutral shape. The Apple
-- adapter (connectors/apple.py) writes it, and a native app will write the same rows. data_points: how much the day's
-- payload held (a second payload replaces it only if it holds more).
CREATE TABLE IF NOT EXISTS health_days (
    user_id      INTEGER NOT NULL,
    day          TEXT NOT NULL,
    source       TEXT NOT NULL,
    sleep_hours  REAL,
    bedtime      TEXT,
    wake         TEXT,
    sleep_from   TEXT,                        -- whose sleep it was (apple_watch, or whoop via Apple Health)
    hrv_ms       REAL,
    resting_hr   REAL,
    steps        INTEGER,
    data_points  INTEGER NOT NULL DEFAULT 0,
    received_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, day, source)
);
-- Workouts a device sent us (Apple Watch through Shortcuts), in the neutral shape.
CREATE TABLE IF NOT EXISTS device_workouts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    source       TEXT NOT NULL,
    workout_type TEXT NOT NULL,               -- easy_run / long_run / strength / HIIT / other
    start        TEXT NOT NULL,
    end          TEXT NOT NULL,
    minutes      INTEGER,                     -- NULL: the duration wasn't recorded
    avg_hr       REAL,
    max_hr       REAL,
    intensity    TEXT,                        -- hard / moderate / light, from heart rate
    kcal         REAL,
    distance_km  REAL,
    created_at   TEXT NOT NULL
);
-- A session they said yes to for a later day (the Add button under the offer to add it to tomorrow): that day's
-- plan uses it (core/day_plan.py). One per person and day, and a newer yes replaces it.
CREATE TABLE IF NOT EXISTS scheduled_sessions (
    user_id       INTEGER NOT NULL,
    day           TEXT NOT NULL,
    workout_type  TEXT NOT NULL,
    minutes       INTEGER NOT NULL,
    intensity     INTEGER,
    start         TEXT,                        -- HH:MM in their time zone
    created_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, day)
);
-- A day changed by what their body said (core/body_signals.py): the session that day (rest, easier, or raised), read
-- first by the day plan and the 3-day view. One per person and day.
CREATE TABLE IF NOT EXISTS day_adjust (
    user_id       INTEGER NOT NULL,
    day           TEXT NOT NULL,
    kind          TEXT NOT NULL,              -- pain | sore | headache | ill | data | great
    session_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, day)
);
-- Their body weight over time (onboarding v3, part E): each saved weight, from them or their device. The weekly
-- fat-loss check reads it (modules/nutrition/deficit.py).
CREATE TABLE IF NOT EXISTS body_weights (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    day         TEXT NOT NULL,
    kg          REAL NOT NULL,
    source      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
-- The plan's days as they were before their last schedule edit, for [Undo] (one per person, replaced each edit).
CREATE TABLE IF NOT EXISTS plan_undo (
    user_id     INTEGER PRIMARY KEY,
    goal_id     INTEGER NOT NULL,
    days_json   TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
-- One post-workout message per workout, whichever sources recorded it.
CREATE TABLE IF NOT EXISTS post_workout_sent (
    user_id  INTEGER NOT NULL,
    start    TEXT NOT NULL,
    end      TEXT NOT NULL,
    sent_at  TEXT NOT NULL
);

-- Weather per ZIP (core/weather.py): the last forecast fetched, reused for an hour. Not about a person.
CREATE TABLE IF NOT EXISTS weather_cache (
    zip         TEXT PRIMARY KEY,
    data_json   TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);

-- Goal programs (modules/goals): a goal, the answers it was built from, its days, and every change to them.
CREATE TABLE IF NOT EXISTS goals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    text          TEXT NOT NULL,           -- the goal in their own words
    template      TEXT,                    -- programs/library/<name>.yaml, NULL when none fits
    variant       TEXT,
    event_date    TEXT,                    -- YYYY-MM-DD, NULL for an undated goal
    status        TEXT NOT NULL,           -- setting_up / proposed / active / not_feasible / ended
    preview_json  TEXT,                    -- feasibility + what the plan would be, shown before they say yes
    asked_at      TEXT,                    -- when the "set it up?" question was sent
    options_json  TEXT,                    -- when an adjustment no longer fits: the options code found
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_answers (
    goal_id     INTEGER NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT,                      -- JSON
    source      TEXT NOT NULL,             -- user / data
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (goal_id, key)
);

CREATE TABLE IF NOT EXISTS program_days (
    goal_id        INTEGER NOT NULL,
    date           TEXT NOT NULL,
    week           INTEGER NOT NULL,       -- the plan's week
    tweek          INTEGER NOT NULL,       -- the template's week
    phase          TEXT NOT NULL,
    anchor         INTEGER NOT NULL,       -- 1 = the week's long-session (or event) day
    sessions_json  TEXT NOT NULL,          -- [{discipline, type, amount, minutes, intensity, status, ...}]
    PRIMARY KEY (goal_id, date)
);

CREATE TABLE IF NOT EXISTS program_adjustments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id     INTEGER NOT NULL,
    day         TEXT NOT NULL,
    kind        TEXT NOT NULL,             -- dropped / moved / held / repeat / skipped
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

-- Injuries and limits, structured (programs/profile.Limit): the generator and policy_check read them.
CREATE TABLE IF NOT EXISTS limits (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    body_area      TEXT NOT NULL,
    kind           TEXT NOT NULL,          -- pain / injury / condition
    avoid_json     TEXT NOT NULL,          -- movements from config/movements.yaml
    intensity_cap  INTEGER,
    start_date     TEXT,
    end_date       TEXT,                   -- NULL = until they say it's better
    created_at     TEXT NOT NULL,
    ended_at       TEXT
);

-- A long-term direction ("run and lift together") and the rules it became, from config/direction_rules.yaml.
CREATE TABLE IF NOT EXISTS direction_goals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    ended_at    TEXT
);

CREATE TABLE IF NOT EXISTS direction_rules (
    direction_id  INTEGER NOT NULL,
    key           TEXT NOT NULL,
    value_json    TEXT NOT NULL,
    proposed_at   TEXT NOT NULL,
    confirmed_at  TEXT,                    -- only confirmed rules are read
    PRIMARY KEY (direction_id, key)
);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER,
    created_at   TEXT NOT NULL,
    kind         TEXT NOT NULL,          -- plan / food / checkin / agent / agent_rewrite / judge ...
    model        TEXT NOT NULL,
    input_json   TEXT NOT NULL,          -- messages sent to the LLM
    output_json  TEXT,                   -- parsed output (NULL if the call failed)
    job          TEXT,                   -- config/models.yaml job: classifier / agent / structured / judge ...
    input_tokens  INTEGER,
    output_tokens INTEGER,
    latency_ms    INTEGER,
    audio_seconds REAL,                  -- transcribe runs: the note's length (priced per minute)
    cached_input_tokens INTEGER,         -- the part of input_tokens read from OpenAI's prompt cache
    cache_write_tokens  INTEGER          -- the part of input_tokens written to it (priced apart)
);

-- M5: one row per user and wearable. Tokens are encrypted (core/crypto.py). Oura refresh tokens are single-use,
-- so every new pair is saved in one statement right after a refresh (connectors/tokens.py, under a lock).
CREATE TABLE IF NOT EXISTS wearable_connections (
    user_id       INTEGER NOT NULL,
    source        TEXT NOT NULL,         -- oura / whoop / google / apple
    access_enc    TEXT,
    refresh_enc   TEXT,
    expires_at    TEXT,
    scopes        TEXT,
    status        TEXT NOT NULL,         -- connected / failed / revoked
    last_sync_at  TEXT,
    last_error    TEXT,                  -- the error type only, never a message with a url in it
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, source)
);

-- M5 Part B: each platform message is handled once (a retried webhook can't log twice).
CREATE TABLE IF NOT EXISTS inbound_seen (
    user_id     INTEGER NOT NULL,
    channel     TEXT NOT NULL,           -- telegram
    message_id  TEXT NOT NULL,           -- the platform's id
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (user_id, channel, message_id)
);

-- M5 Part B: everything saved from one of their messages (food, workouts, facts) shares a change set, with each
-- row's state before and after, so "no, it's X" reverts and re-applies it in one transaction (core/changesets.py).
CREATE TABLE IF NOT EXISTS change_sets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    message_id    INTEGER,               -- messages.id of their message that caused the writes
    source        TEXT,                  -- voice / NULL (typed)
    created_at    TEXT NOT NULL,         -- when their message came in (local)
    corrected_at  TEXT                   -- the latest correction of it
);

CREATE TABLE IF NOT EXISTS change_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    set_id       INTEGER NOT NULL,
    table_name   TEXT NOT NULL,          -- food_log / manual_workouts / memory
    row_id       INTEGER NOT NULL,
    before_json  TEXT,                   -- NULL: the row was added by this message
    after_json   TEXT                    -- NULL: the row is gone (undone by a correction)
);

-- Their own coaching rules on top of their rules file (user_settings.goals_path): diet, rest days, caps.
CREATE TABLE IF NOT EXISTS user_rules (
    user_id     INTEGER PRIMARY KEY,
    rules_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- A new chat becomes a user only with an unused invite code (scripts/invite.py).
CREATE TABLE IF NOT EXISTS invites (
    code        TEXT PRIMARY KEY,
    note        TEXT,                    -- who it is for, in the admin's words
    created_at  TEXT NOT NULL,
    used_by     INTEGER,
    used_at     TEXT
);

-- A change waiting for their yes (core/changes.py): what it is in plain words, and how code applies it.
CREATE TABLE IF NOT EXISTS pending_changes (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL,
    chat_session_id  INTEGER,
    kind             TEXT NOT NULL,      -- a key in core/changes.APPLY
    args_json        TEXT NOT NULL,
    description      TEXT NOT NULL,      -- "remove 2 eggs (8:10am) from today's log"
    created_at       TEXT NOT NULL,
    status           TEXT NOT NULL,      -- waiting / applied / cancelled / expired
    decided_at       TEXT
);

-- Error alerts sent to the admin: at most one per kind per hour (core/alerts.py).
CREATE TABLE IF NOT EXISTS alerts_sent (
    kind      TEXT PRIMARY KEY,
    sent_at   TEXT NOT NULL,
    held      INTEGER NOT NULL DEFAULT 0  -- alerts of this kind held back since the last one sent
);

-- Facts about this database file itself ("moved_to": it was copied to the host, so this copy must not run).
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Nightly database backups (core/maintenance.py).
CREATE TABLE IF NOT EXISTS backups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    file        TEXT NOT NULL,
    uploaded    INTEGER NOT NULL,        -- 1 once it is off the host
    detail      TEXT
)
"""

# The M3.1 sessions table, created only while migrating an M2 database (M2 had no sessions table).
LEGACY_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, checkin_at TEXT, thread_id TEXT,
    status TEXT NOT NULL, source TEXT NOT NULL, energy INTEGER, soreness INTEGER, note TEXT,
    plan_json TEXT, llm_plan_json TEXT, overridden INTEGER, override_reasons TEXT, completed INTEGER,
    feeling TEXT, done_at TEXT, actual_start TEXT, actual_end TEXT, done_by TEXT, details_json TEXT
)
"""

DAILY_LOG_FIELDS = {"metrics_json", "food_targets_json"}
# M2 kept per-plan fields in daily_log; M3 moved them to sessions.
OLD_DAILY_LOG_COLUMNS = ["food_notes", "checkin_json", "plan", "policy_json", "completed", "feeling"]
# Columns added to sessions in M3.1.
M31_SESSION_COLUMNS = ["done_by", "details_json"]
FOOD_FIELDS = ["entry_type", "est_protein_g", "est_fiber_g", "est_carbs_g", "est_calories",
               "est_caffeine_mg", "alcohol_drinks", "confidence"]

# What user 1 starts with. goals.yaml stays the source of their training and nutrition numbers.
DEFAULT_SETTINGS = {
    "timezone": "America/Chicago",
    "enabled_modules": ["training", "nutrition", "goals"],
    "goal_template": "endurance_body_comp",
    "goal_rigor": "moderate",
    "score_cutoff": "21:00",
    "goals_path": "goals.yaml",
    "session_gap_min": 15,
}
SEED_MEMORY = [("Vegetarian, eats eggs", "diet"), ("Prefers Indian food", "preference")]
# Everyone after user 1 starts from the shared coaching rules; their answers go in user_rules.
NEW_USER_SETTINGS = {**DEFAULT_SETTINGS, "goals_path": "config/coaching_defaults.yaml"}


@contextmanager
def connect():
    """A connection that commits on success, rolls back on error, and always closes."""
    conn = sqlite3.connect(_db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _stamp() -> str:
    """Save time with microseconds, so entries saved in the same second keep their order."""
    return datetime.now(TZ).isoformat(timespec="microseconds")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value is not None else None


def _columns(conn, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if table in _tables(conn) else 0


# --- setup and migration ----------------------------------------------------

def backup_db() -> Path:
    """Copy the database next to itself as <name>.backup-YYYYMMDD-HHMMSS.db and return the path."""
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    dest = _db_path.with_name(f"{_db_path.stem}.backup-{stamp}{_db_path.suffix}")
    src, dst = sqlite3.connect(_db_path), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def _needs_migration() -> bool:
    """True for any database from before M3.2 (it has tables but no `users` table)."""
    if not _db_path.exists():
        return False
    with connect() as conn:
        tables = _tables(conn)
    return bool(tables) and "users" not in tables


def _needs_m4() -> bool:
    """True for a database that still needs an M4 or M5 step (see _m4_steps, _m5_steps)."""
    if not _db_path.exists():
        return False
    with connect() as conn:
        return bool(_m4_steps(conn) or _m5_steps(conn))


def _legacy_to_m31(conn) -> None:
    """M2 -> M3: per-plan fields move from daily_log to sessions; food_log gains logged_at.
    M3 -> M3.1: sessions gains done_by and details_json."""
    conn.execute(LEGACY_SESSIONS)
    daily = _columns(conn, "daily_log")
    if "plan" in daily:
        for row in conn.execute("SELECT * FROM daily_log WHERE plan IS NOT NULL").fetchall():
            checkin = json.loads(row["checkin_json"]) if row["checkin_json"] else {}
            policy = json.loads(row["policy_json"]) if "policy_json" in daily and row["policy_json"] else {}
            conn.execute(
                "INSERT INTO sessions (date, checkin_at, status, source, energy, soreness, plan_json, "
                "llm_plan_json, overridden, override_reasons, completed, feeling) "
                "VALUES (?, ?, 'planned', 'planned', ?, ?, ?, ?, ?, ?, ?, ?)",
                (row["date"], row["updated_at"], checkin.get("energy"), checkin.get("soreness"), row["plan"],
                 json.dumps(policy["llm_plan"]) if "llm_plan" in policy else None,
                 int(policy.get("overridden", False)), json.dumps(policy.get("overrides", [])),
                 row["completed"] if "completed" in daily else None,
                 row["feeling"] if "feeling" in daily else None),
            )
    if daily and "food_targets_json" not in daily:
        conn.execute("ALTER TABLE daily_log ADD COLUMN food_targets_json TEXT")
    for column in OLD_DAILY_LOG_COLUMNS:
        if column in daily:
            conn.execute(f"ALTER TABLE daily_log DROP COLUMN {column}")
    sessions = _columns(conn, "sessions")
    for column in M31_SESSION_COLUMNS:
        if column not in sessions:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} TEXT")
    food = _columns(conn, "food_log")
    if food and "logged_at" not in food:
        conn.execute("ALTER TABLE food_log ADD COLUMN logged_at TEXT")
        conn.execute("UPDATE food_log SET logged_at = timestamp")


def _m31_to_m32(conn) -> None:
    """M3.1 -> M3.2: user_id everywhere, sessions -> plans, unplanned sessions -> manual_workouts,
    daily_log keyed by (user_id, date), active context notes -> memory. Runs before SCHEMA,
    so the renamed tables are not shadowed by new empty ones."""
    conn.execute("ALTER TABLE sessions RENAME TO plans")
    conn.execute("ALTER TABLE plans ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    conn.execute("ALTER TABLE plans ADD COLUMN chat_session_id INTEGER")
    conn.execute("ALTER TABLE plans ADD COLUMN requested_json TEXT")
    tables = _tables(conn)
    if "daily_log" in tables:
        conn.execute("ALTER TABLE daily_log RENAME TO daily_log_m31")
    if "food_log" in tables:
        conn.execute("ALTER TABLE food_log ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
        conn.execute("ALTER TABLE food_log ADD COLUMN updated_at TEXT")
        conn.execute("ALTER TABLE food_log ADD COLUMN user_numbers_json TEXT")
    if "runs" in tables:
        conn.execute("ALTER TABLE runs ADD COLUMN user_id INTEGER")
        conn.execute("UPDATE runs SET user_id = 1")


def _m31_copy_rows(conn) -> None:
    """The row moves that need the new tables (called after SCHEMA has created them)."""
    if "daily_log_m31" in _tables(conn):
        conn.execute("INSERT INTO daily_log (user_id, date, metrics_json, food_targets_json, updated_at) "
                     "SELECT 1, date, metrics_json, food_targets_json, updated_at FROM daily_log_m31")
        conn.execute("DROP TABLE daily_log_m31")
    conn.execute(
        "INSERT INTO manual_workouts (user_id, workout_type, start, end, minutes, feeling, created_at) "
        "SELECT user_id, COALESCE(json_extract(plan_json, '$.workout_type'), 'other'), actual_start, actual_end, "
        "json_extract(plan_json, '$.duration_min'), feeling, COALESCE(done_at, actual_end) "
        "FROM plans WHERE source = 'unplanned' AND actual_start IS NOT NULL")
    conn.execute("DELETE FROM plans WHERE source = 'unplanned'")
    if "context_notes" in _tables(conn):
        # Expired notes would never apply again, so only still-active ones become memory.
        # context_notes itself is left in place.
        today = datetime.now(TZ).date().isoformat()
        conn.execute("INSERT INTO memory (user_id, text, kind, start_date, end_date, created_at) "
                     "SELECT 1, note, 'context', start_date, end_date, created_at FROM context_notes "
                     "WHERE end_date >= ?", (today,))


def _seed_first_user(conn) -> None:
    """User 1 (the Telegram chat in .env) with default settings and diet facts, once."""
    if conn.execute("SELECT 1 FROM users").fetchone():
        return
    conn.execute("INSERT INTO users (id, telegram_chat_id, name, created_at) VALUES (1, ?, NULL, ?)",
                 (env_optional("TELEGRAM_CHAT_ID"), _now()))
    from core import crypto
    s, url = DEFAULT_SETTINGS, env_optional("GCAL_ICAL_URL")
    conn.execute(
        "INSERT INTO user_settings (user_id, timezone, enabled_modules, goal_template, goal_rigor, score_cutoff, "
        "goals_path, session_gap_min, wearable, ical_url_enc) VALUES (1, ?, ?, ?, ?, ?, ?, ?, 'oura', ?)",
        (s["timezone"], json.dumps(s["enabled_modules"]), s["goal_template"], s["goal_rigor"],
         s["score_cutoff"], s["goals_path"], s["session_gap_min"], crypto.encrypt(url) if url else None))
    for text, kind in SEED_MEMORY:
        conn.execute("INSERT INTO memory (user_id, text, kind, created_at) VALUES (1, ?, ?, ?)",
                     (text, kind, _stamp()))


RUNS_M4_COLUMNS = {"job": "TEXT", "input_tokens": "INTEGER", "output_tokens": "INTEGER", "latency_ms": "INTEGER"}


def _m4_steps(conn) -> list[str]:
    """M3.2 -> M4 changes this database still needs (empty when it is current)."""
    tables, steps = _tables(conn), []
    if "memory" in tables and "intensity_cap" not in _columns(conn, "memory"):
        steps.append("memory.intensity_cap")
    if "runs" in tables and set(RUNS_M4_COLUMNS) - _columns(conn, "runs"):
        steps.append("runs.job/tokens/latency")
    if "context_notes" in tables:
        steps.append("drop context_notes")
    if "users" in tables and "goals" not in tables:
        steps.append("enable goals for user 1")
    if "food_log" in tables and "nutrition_json" not in _columns(conn, "food_log"):
        steps.append("food_log.nutrition_json")
    return steps


def _m4_migrate(conn, steps: list[str]) -> None:
    """M3.2 -> M4: memory gains intensity_cap, runs gains job/tokens/latency; context_notes is dropped once every still-active note is
    in memory (aborts otherwise, so no note is lost); user 1 gets the goals module the first time the goal tables
    appear. Runs after SCHEMA, guarded step by step (`steps` = what _m4_steps found before the schema ran)."""
    if "intensity_cap" not in _columns(conn, "memory"):
        conn.execute("ALTER TABLE memory ADD COLUMN intensity_cap INTEGER")
    runs = _columns(conn, "runs")
    for column, kind in RUNS_M4_COLUMNS.items():
        if column not in runs:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {kind}")
    if "context_notes" in _tables(conn):
        today = datetime.now(TZ).date().isoformat()
        missing = conn.execute(
            "SELECT COUNT(*) FROM context_notes n WHERE n.end_date >= ? AND NOT EXISTS (SELECT 1 FROM memory m "
            "WHERE m.user_id = 1 AND m.kind = 'context' AND m.text = n.note AND m.start_date IS n.start_date "
            "AND m.end_date IS n.end_date)", (today,)).fetchone()[0]
        if missing:
            raise RuntimeError(f"{missing} active context note(s) are not in memory; context_notes was not dropped.")
        conn.execute("DROP TABLE context_notes")
    if "nutrition_json" not in _columns(conn, "food_log"):          # Part F: where each number came from
        conn.execute("ALTER TABLE food_log ADD COLUMN nutrition_json TEXT")
    if "enable goals for user 1" in steps:       # once, when the goal tables first appear (Part E)
        row = conn.execute("SELECT enabled_modules FROM user_settings WHERE user_id = 1").fetchone()
        if row:
            modules = json.loads(row["enabled_modules"])
            if "goals" not in modules:
                conn.execute("UPDATE user_settings SET enabled_modules = ? WHERE user_id = 1",
                             (json.dumps(modules + ["goals"]),))


SETTINGS_M5_COLUMNS = {"ask_before_changes": "INTEGER NOT NULL DEFAULT 1", "wearable": "TEXT", "ical_url_enc": "TEXT"}
# Part B columns: (table, column, type)
# Fix pass 1 adds the cache token columns of runs (Responses API usage).
M5_COLUMNS = [("messages", "source", "TEXT"), ("messages", "platform_id", "TEXT"), ("runs", "audio_seconds", "REAL"),
              ("runs", "cached_input_tokens", "INTEGER"), ("runs", "cache_write_tokens", "INTEGER")]


def _m5_steps(conn) -> list[str]:
    """M4 -> M5 changes this database still needs (empty when it is current)."""
    tables, steps = _tables(conn), []
    if "user_settings" in tables and set(SETTINGS_M5_COLUMNS) - _columns(conn, "user_settings"):
        steps.append("user_settings.ask_before_changes/wearable/ical_url_enc")
    if "tokens" in tables:
        steps.append("tokens -> wearable_connections")
    steps += [f"{table}.{column}" for table, column, _ in M5_COLUMNS
              if table in tables and column not in _columns(conn, table)]
    return steps


def _m5_migrate(conn, steps: list[str]) -> None:
    """M4 -> M5: user_settings gains the ask-before-changes setting, the wearable and an encrypted calendar link
    (user 1's from GCAL_ICAL_URL, once); user 1's Oura token pair moves into wearable_connections, encrypted, and
    the old single-row tokens table is dropped (the backup taken before this still has it). Runs after SCHEMA."""
    from core import crypto
    settings = _columns(conn, "user_settings")
    for column, kind in SETTINGS_M5_COLUMNS.items():
        if column not in settings:
            conn.execute(f"ALTER TABLE user_settings ADD COLUMN {column} {kind}")
    if "user_settings.ask_before_changes/wearable/ical_url_enc" in steps:
        url = env_optional("GCAL_ICAL_URL")
        conn.execute("UPDATE user_settings SET wearable = 'oura', ical_url_enc = ? WHERE user_id = 1",
                     (crypto.encrypt(url) if url else None,))
    for table, column, kind in M5_COLUMNS:
        if f"{table}.{column}" in steps:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    if "tokens" in _tables(conn):
        row = conn.execute("SELECT * FROM tokens WHERE id = 1").fetchone()
        if row:
            conn.execute(
                "INSERT INTO wearable_connections (user_id, source, access_enc, refresh_enc, expires_at, status, "
                "updated_at) VALUES (1, 'oura', ?, ?, ?, 'connected', ?) ON CONFLICT(user_id, source) DO NOTHING",
                (crypto.encrypt(row["access_token"]), crypto.encrypt(row["refresh_token"]), row["expires_at"],
                 row["updated_at"]))
            moved = conn.execute("SELECT access_enc FROM wearable_connections WHERE user_id = 1 AND source = 'oura'"
                                 ).fetchone()
            if moved is None:
                raise RuntimeError("The Oura tokens were not copied; the tokens table was not dropped.")
        conn.execute("DROP TABLE tokens")


def _run_schema(conn) -> None:
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def init_db() -> None:
    """Create tables. An older database is backed up first, then migrated in one transaction
    (never without a backup). Row counts are checked before the migration commits."""
    migrate = _needs_migration()
    if migrate or _needs_m4():
        backup = backup_db()  # raises if it fails, so the migration never runs without a backup
        print(f"Backed up {_db_path.name} to {backup} before migrating.")
    conn = sqlite3.connect(_db_path, timeout=10, isolation_level=None)  # explicit BEGIN/COMMIT below
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN")
        try:
            m4_steps = _m4_steps(conn)          # before the schema creates the new tables
            m5_steps = _m5_steps(conn)
            if migrate:
                food_before = _count(conn, "food_log")
                _legacy_to_m31(conn)
                plans_before = _count(conn, "sessions")
                _m31_to_m32(conn)
            _run_schema(conn)
            if migrate:
                _m31_copy_rows(conn)
            _m4_migrate(conn, m4_steps)
            _m5_migrate(conn, m5_steps)
            _seed_first_user(conn)
            if migrate:
                food_after = _count(conn, "food_log")
                plans_after = _count(conn, "plans") + _count(conn, "manual_workouts")
                if (food_after, plans_after) != (food_before, plans_before):
                    raise RuntimeError(f"Migration row check failed (food {food_before}->{food_after}, "
                                       f"plans {plans_before}->{plans_after}); nothing was changed.")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


# --- users ------------------------------------------------------------------

def get_user_row(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT u.*, s.* FROM users u JOIN user_settings s ON s.user_id = u.id "
                           "WHERE u.id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def add_user(telegram_chat_id: str | None, name: str | None = None, timezone: str | None = None) -> int:
    """A new person with the shared coaching rules (no saved facts, no wearable yet). Returns their id."""
    s = {**NEW_USER_SETTINGS, **({"timezone": timezone} if timezone else {})}
    with connect() as conn:
        user_id = conn.execute("INSERT INTO users (telegram_chat_id, name, created_at) VALUES (?, ?, ?)",
                               (telegram_chat_id, name, _now())).lastrowid
        conn.execute(
            "INSERT INTO user_settings (user_id, timezone, enabled_modules, goal_template, goal_rigor, score_cutoff, "
            "goals_path, session_gap_min) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, s["timezone"], json.dumps(s["enabled_modules"]), s["goal_template"], s["goal_rigor"],
             s["score_cutoff"], s["goals_path"], s["session_gap_min"]))
    return user_id


def user_id_for_telegram_chat(chat_id: str) -> int | None:
    with connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE telegram_chat_id = ?", (str(chat_id),)).fetchone()
    return row["id"] if row else None


def all_user_ids() -> list[int]:
    with connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM users ORDER BY id")]


def set_setting(user_id: int, column: str, value) -> None:
    """One user_settings value. Only the columns a person can change themselves."""
    if column not in ("ask_before_changes", "wearable", "timezone"):
        raise ValueError(f"Not a setting a person changes: {column}")
    with connect() as conn:
        conn.execute(f"UPDATE user_settings SET {column} = ? WHERE user_id = ?", (value, user_id))


def get_user_rules(user_id: int) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT rules_json FROM user_rules WHERE user_id = ?", (user_id,)).fetchone()
    return json.loads(row["rules_json"]) if row else {}


def set_user_rules(user_id: int, rules: dict) -> None:
    """Replace their rules (callers merge first: core/users.update_rules)."""
    with connect() as conn:
        conn.execute("INSERT INTO user_rules (user_id, rules_json, updated_at) VALUES (?, ?, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET rules_json = excluded.rules_json, "
                     "updated_at = excluded.updated_at", (user_id, json.dumps(rules), _now()))


# --- invites ----------------------------------------------------------------

def add_invite(code: str, note: str | None = None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO invites (code, note, created_at) VALUES (?, ?, ?)", (code, note, _now()))


def use_invite(code: str, telegram_chat_id: str, name: str | None = None, timezone: str | None = None) -> int | None:
    """A new user for this chat if the code exists and is unused (in one transaction), else None."""
    with connect() as conn:
        row = conn.execute("SELECT used_by FROM invites WHERE code = ?", (code,)).fetchone()
        if row is None or row["used_by"] is not None:
            return None
        if conn.execute("SELECT 1 FROM users WHERE telegram_chat_id = ?", (str(telegram_chat_id),)).fetchone():
            return None
        s = {**NEW_USER_SETTINGS, **({"timezone": timezone} if timezone else {})}
        user_id = conn.execute("INSERT INTO users (telegram_chat_id, name, created_at) VALUES (?, ?, ?)",
                               (str(telegram_chat_id), name, _now())).lastrowid
        conn.execute(
            "INSERT INTO user_settings (user_id, timezone, enabled_modules, goal_template, goal_rigor, score_cutoff, "
            "goals_path, session_gap_min) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, s["timezone"], json.dumps(s["enabled_modules"]), s["goal_template"], s["goal_rigor"],
             s["score_cutoff"], s["goals_path"], s["session_gap_min"]))
        conn.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE code = ?", (user_id, _now(), code))
    return user_id


def invites() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM invites ORDER BY created_at")]


# --- wearable connections (encrypted tokens; read and written only by connectors/tokens.py) -----

def get_connection(user_id: int, source: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM wearable_connections WHERE user_id = ? AND source = ?",
                           (user_id, source)).fetchone()
    return dict(row) if row else None


def connections(user_id: int | None = None) -> list[dict]:
    """Every connection (or one user's), tokens left out: what /status and the sync jobs need."""
    sql = ("SELECT user_id, source, status, expires_at, scopes, last_sync_at, last_error, updated_at "
           "FROM wearable_connections")
    with connect() as conn:
        rows = (conn.execute(sql + " WHERE user_id = ? ORDER BY source", (user_id,)) if user_id is not None
                else conn.execute(sql + " ORDER BY user_id, source")).fetchall()
    return [dict(r) for r in rows]


def save_connection(user_id: int, source: str, access_enc: str | None, refresh_enc: str | None,
                    expires_at: str | None, scopes: str | None = None, status: str = "connected") -> None:
    """Store a token pair (already encrypted) in one statement: both or neither."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO wearable_connections (user_id, source, access_enc, refresh_enc, expires_at, scopes, status, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, source) DO UPDATE SET "
            "access_enc = excluded.access_enc, refresh_enc = excluded.refresh_enc, expires_at = excluded.expires_at, "
            "scopes = COALESCE(excluded.scopes, scopes), status = excluded.status, last_error = NULL, "
            "updated_at = excluded.updated_at",
            (user_id, source, access_enc, refresh_enc, expires_at, scopes, status, _now()))


def mark_sync(user_id: int, source: str, error: str | None = None, at: datetime | None = None) -> None:
    """A sync finished (error None) or failed (error = the exception type only)."""
    when = _iso(at) if at else _now()
    with connect() as conn:
        if error is None:
            conn.execute("UPDATE wearable_connections SET last_sync_at = ?, last_error = NULL, status = 'connected' "
                         "WHERE user_id = ? AND source = ?", (when, user_id, source))
        else:
            conn.execute("UPDATE wearable_connections SET last_error = ?, status = 'failed', updated_at = ? "
                         "WHERE user_id = ? AND source = ?", (error, when, user_id, source))


def delete_connection(user_id: int, source: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM wearable_connections WHERE user_id = ? AND source = ?", (user_id, source))


def calendar_url_enc(user_id: int) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT ical_url_enc FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
    return row["ical_url_enc"] if row else None


def set_calendar_url_enc(user_id: int, value: str | None) -> None:
    with connect() as conn:
        conn.execute("UPDATE user_settings SET ical_url_enc = ? WHERE user_id = ?", (value, user_id))


# --- daily log --------------------------------------------------------------

def upsert_daily_log(user_id: int, day: date, **fields) -> None:
    """Insert or update one day's log. Dict/list values are stored as JSON."""
    unknown = set(fields) - DAILY_LOG_FIELDS
    if unknown:
        raise ValueError(f"Unknown daily_log fields: {unknown}")
    values = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    columns = ["user_id", "date", *values, "updated_at"]
    params = [user_id, day.isoformat(), *values.values(), _now()]
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns[2:])
    with connect() as conn:
        conn.execute(
            f"INSERT INTO daily_log ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
            f"ON CONFLICT(user_id, date) DO UPDATE SET {updates}",
            params,
        )


def get_daily_log(user_id: int, day: date) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM daily_log WHERE user_id = ? AND date = ?",
                            (user_id, day.isoformat())).fetchone()


# --- plans (check-ins and the workouts planned from them) --------------------

def _plan(row) -> dict | None:
    if row is None:
        return None
    p = dict(row)
    for key in ("plan_json", "llm_plan_json", "override_reasons", "details_json", "requested_json"):
        p[key] = json.loads(p[key]) if p[key] else None
    return p


def _with_blocks_done(conn, plans: list[dict]) -> list[dict]:
    """Each plan gets `blocks_done`: {block_index: {start, end, minutes, done_by}} (empty if none)."""
    for p in plans:
        rows = conn.execute("SELECT * FROM plan_blocks_done WHERE plan_id = ? ORDER BY block_index",
                            (p["id"],)).fetchall()
        p["blocks_done"] = {r["block_index"]: {k: r[k] for k in ("start", "end", "minutes", "done_by")}
                            for r in rows}
    return plans


def _plans(conn, where: str, params: tuple, order: str = "id") -> list[dict]:
    rows = conn.execute(f"SELECT * FROM plans WHERE {where} ORDER BY {order}", params).fetchall()
    return _with_blocks_done(conn, [_plan(r) for r in rows])


def start_plan(user_id: int, day: date, thread_id: str, checkin_at: datetime,
               chat_session_id: int | None = None, requested: dict | None = None, replace_open: bool = True) -> int:
    """Open a check-in. It replaces any older check-in or question waiting for an answer and, with
    `replace_open`, the day's plans with nothing done yet (a new check-in means a new plan)."""
    with connect() as conn:
        conn.execute("UPDATE plans SET status = 'abandoned' WHERE user_id = ? "
                     "AND status IN ('awaiting_checkin', 'awaiting_confirm')", (user_id,))
        if replace_open:
            conn.execute("UPDATE plans SET status = 'abandoned' WHERE user_id = ? AND date = ? AND status = 'planned' "
                         "AND completed IS NULL AND id NOT IN (SELECT plan_id FROM plan_blocks_done)",
                         (user_id, day.isoformat()))
        cur = conn.execute(
            "INSERT INTO plans (user_id, chat_session_id, date, checkin_at, thread_id, status, source, requested_json) "
            "VALUES (?, ?, ?, ?, ?, 'awaiting_checkin', 'planned', ?)",
            (user_id, chat_session_id, day.isoformat(), _iso(checkin_at), thread_id,
             json.dumps(requested) if requested else None),
        )
    return cur.lastrowid


def abandon_pending(user_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE plans SET status = 'abandoned' WHERE user_id = ? AND status = 'awaiting_checkin'",
                     (user_id,))


def pending_plan(user_id: int) -> dict | None:
    """The check-in waiting for an energy/soreness answer, if any (at most one)."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND status = 'awaiting_checkin'", (user_id,), "id DESC LIMIT 1")
    return found[0] if found else None


def thread_exists(thread_id: str) -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM plans WHERE thread_id = ?", (thread_id,)).fetchone() is not None


def finish_plan(plan_id: int, checkin: dict, plan: dict, llm_plan: dict, overrides: list[dict],
                details: dict) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE plans SET status = 'planned', energy = ?, soreness = ?, note = ?, plan_json = ?, "
            "llm_plan_json = ?, overridden = ?, override_reasons = ?, details_json = ? WHERE id = ?",
            (checkin.get("energy"), checkin.get("soreness"), checkin.get("note"), json.dumps(plan),
             json.dumps(llm_plan), int(bool(overrides)), json.dumps(overrides), json.dumps(details), plan_id),
        )


def get_plan(plan_id: int) -> dict | None:
    with connect() as conn:
        found = _plans(conn, "id = ?", (plan_id,))
    return found[0] if found else None


# --- a consult: "…I'd suggest a walk instead. Still want HIIT?" ----------------

def ask_confirm(plan_id: int, checkin: dict, requested: dict) -> None:
    """The plan they asked for breaks a rule: wait for their yes or no (requested_json holds the
    request and the code-built suggestion, so the question can expire without an LLM call)."""
    with connect() as conn:
        conn.execute("UPDATE plans SET status = 'awaiting_confirm', energy = ?, soreness = ?, note = ?, "
                     "requested_json = ? WHERE id = ?",
                     (checkin.get("energy"), checkin.get("soreness"), checkin.get("note"),
                      json.dumps(requested, default=str), plan_id))


def pending_confirm(user_id: int) -> dict | None:
    """The consult question waiting for a yes or no, if any (at most one)."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND status = 'awaiting_confirm'", (user_id,), "id DESC LIMIT 1")
    return found[0] if found else None


def expire_consults(user_id: int, now: datetime, ttl: timedelta) -> list[dict]:
    """Questions unanswered for `ttl` expire: status `expired`, no plan is made, nothing is sent, and
    nothing counts toward the score (only `planned` rows do). Returns them."""
    with connect() as conn:
        waiting = _plans(conn, "user_id = ? AND status = 'awaiting_confirm'", (user_id,))
        expired = [p for p in waiting if now - datetime.fromisoformat(p["requested_json"]["asked_at"]) >= ttl]
        for p in expired:
            conn.execute("UPDATE plans SET status = 'expired' WHERE id = ?", (p["id"],))
    return expired


def expired_consult(user_id: int, day: date) -> dict | None:
    """The day's latest question that expired unanswered, if any."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND date = ? AND status = 'expired'", (user_id, day.isoformat()),
                       "id DESC LIMIT 1")
    return found[0] if found else None


def latest_open_plan(user_id: int, day: date) -> dict | None:
    """The day's most recent plan that has not been marked done."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND date = ? AND status = 'planned' AND completed IS NULL",
                       (user_id, day.isoformat()), "id DESC LIMIT 1")
    return found[0] if found else None


def latest_planned(user_id: int, day: date) -> dict | None:
    """The day's most recent plan (done or not)."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND date = ? AND status = 'planned'", (user_id, day.isoformat()),
                       "id DESC LIMIT 1")
    return found[0] if found else None


def open_plans(user_id: int, day: date) -> list[dict]:
    """The day's plans not marked done, oldest first."""
    with connect() as conn:
        return _plans(conn, "user_id = ? AND date = ? AND status = 'planned' AND completed IS NULL",
                      (user_id, day.isoformat()))


def done_strength_plans(user_id: int) -> list[dict]:
    """Plans with strength in them and something done, oldest first (for the split rotation)."""
    with connect() as conn:
        return _plans(conn, "user_id = ? AND status = 'planned' AND plan_json LIKE '%\"strength\"%' "
                            "AND (completed = 1 OR id IN (SELECT plan_id FROM plan_blocks_done))",
                      (user_id,), "date, id")


def latest_checkin(user_id: int, day: date) -> dict | None:
    """The day's most recent plan whose check-in was answered."""
    with connect() as conn:
        found = _plans(conn, "user_id = ? AND date = ? AND status = 'planned' "
                             "AND (energy IS NOT NULL OR soreness IS NOT NULL)",
                       (user_id, day.isoformat()), "id DESC LIMIT 1")
    return found[0] if found else None


def count_planned(user_id: int, day: date) -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM plans WHERE user_id = ? AND date = ? AND status = 'planned'",
                            (user_id, day.isoformat())).fetchone()[0]


def mark_block_done(plan_id: int, block_index: int, start: datetime, end: datetime, minutes: int,
                    done_by: str, done_at: datetime, feeling: str | None = None) -> None:
    """One block of a plan is done (a block already done keeps its first record). When every block
    is, the plan is completed: actual_start/end span the blocks, done_by is oura, chat or mixed."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO plan_blocks_done (plan_id, block_index, start, end, minutes, done_by, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (plan_id, block_index, _iso(start), _iso(end), minutes, done_by, _stamp()))
        if feeling:
            conn.execute("UPDATE plans SET feeling = ? WHERE id = ?", (feeling, plan_id))
        plan = _plans(conn, "id = ?", (plan_id,))[0]
        blocks = (plan["plan_json"] or {}).get("blocks") or [None]
        done = plan["blocks_done"]
        if len(done) < len(blocks):
            return
        by = {d["done_by"] for d in done.values()}
        starts = [datetime.fromisoformat(d["start"]) for d in done.values()]
        ends = [datetime.fromisoformat(d["end"]) for d in done.values()]
        conn.execute("UPDATE plans SET completed = 1, done_at = ?, actual_start = ?, actual_end = ?, done_by = ? "
                     "WHERE id = ?", (_iso(done_at), _iso(min(starts)), _iso(max(ends)),
                                      by.pop() if len(by) == 1 else "mixed", plan_id))


def set_feeling(plan_id: int, feeling: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE plans SET feeling = ? WHERE id = ?", (feeling, plan_id))


def mark_done(plan_id: int, feeling: str | None, done_at: datetime,
              actual_start: datetime | None, actual_end: datetime | None, done_by: str = "chat") -> None:
    """The whole plan done at once, without per-block records (older rows and tests)."""
    with connect() as conn:
        conn.execute(
            "UPDATE plans SET completed = 1, feeling = ?, done_at = ?, actual_start = ?, actual_end = ?, "
            "done_by = ? WHERE id = ?",
            (feeling, _iso(done_at), _iso(actual_start), _iso(actual_end), done_by, plan_id),
        )


def plans_between(user_id: int, start: date, end: date) -> list[dict]:
    """Plans with start <= date <= end (abandoned and pending ones excluded)."""
    with connect() as conn:
        return _plans(conn, "user_id = ? AND date BETWEEN ? AND ? AND status = 'planned'",
                      (user_id, start.isoformat(), end.isoformat()))


def delete_plan(plan_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))


# --- manual workouts (exercise Oura missed, added in chat) --------------------

def add_manual_workout(user_id: int, workout_type: str, start: datetime, end: datetime,
                       minutes: int | None, feeling: str | None, plan_id: int | None = None) -> dict:
    row = {"user_id": user_id, "workout_type": workout_type, "start": _iso(start), "end": _iso(end),
           "minutes": minutes, "feeling": feeling, "plan_id": plan_id, "created_at": _stamp()}
    with connect() as conn:
        cur = conn.execute(f"INSERT INTO manual_workouts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           list(row.values()))
    return {"id": cur.lastrowid, **row}


def manual_workouts_between(user_id: int, start: datetime, end: datetime) -> list[dict]:
    """Manual workouts that started in [start, end), oldest first."""
    return _rows_between("manual_workouts", "start", user_id, start, end)


def delete_manual_workout(workout_id: int, user_id: int) -> None:
    """Delete one of their chat-logged workouts (only theirs: the id alone never deletes)."""
    with connect() as conn:
        conn.execute("DELETE FROM manual_workouts WHERE id = ? AND user_id = ?", (workout_id, user_id))


def update_manual_workout(user_id: int, workout_id: int, fields: dict) -> None:
    """Change one of their chat-logged workouts (type, start, end, minutes, feeling): theirs only."""
    allowed = {k: v for k, v in fields.items() if k in ("workout_type", "start", "end", "minutes", "feeling")}
    if not allowed:
        return
    with connect() as conn:
        conn.execute(f"UPDATE manual_workouts SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ? AND user_id = ?",
                     [_iso(v) if isinstance(v, datetime) else v for v in allowed.values()] + [workout_id, user_id])


def revoke_connection(user_id: int, source: str) -> None:
    """Stop reading one device: its tokens cleared, status revoked (what it already gave stays)."""
    with connect() as conn:
        conn.execute("UPDATE wearable_connections SET status = 'revoked', access_enc = NULL, refresh_enc = NULL "
                     "WHERE user_id = ? AND source = ?", (user_id, source))


def delete_ingest_token(user_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM ingest_tokens WHERE user_id = ?", (user_id,))


def _rows_between(table: str, column: str, user_id: int, start: datetime, end: datetime) -> list[dict]:
    """Rows whose ISO-with-offset `column` falls in [start, end). Compared as datetimes, not strings,
    so a change of UTC offset (daylight saving) cannot misplace a row."""
    lo, hi = (start - timedelta(days=1)).date().isoformat(), (end + timedelta(days=1)).date().isoformat()
    with connect() as conn:
        rows = conn.execute(f"SELECT * FROM {table} WHERE user_id = ? AND substr({column}, 1, 10) BETWEEN ? AND ? "
                            f"ORDER BY {column}, id", (user_id, lo, hi)).fetchall()
    return [dict(r) for r in rows if start <= datetime.fromisoformat(r[column]) < end]


# --- saved memory -----------------------------------------------------------

def add_memory(user_id: int, text: str, kind: str, start_date: date | None = None,
               end_date: date | None = None, intensity_cap: int | None = None) -> dict:
    row = {"user_id": user_id, "text": text, "kind": kind,
           "start_date": start_date.isoformat() if start_date else None,
           "end_date": end_date.isoformat() if end_date else None, "created_at": _stamp(),
           "intensity_cap": intensity_cap}
    with connect() as conn:
        cur = conn.execute(f"INSERT INTO memory ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           list(row.values()))
    return {"id": cur.lastrowid, **row}


def list_memory(user_id: int, day: date | None = None) -> list[dict]:
    """All facts, or (with `day`) the ones that apply that day: undated facts plus dated ones covering it."""
    with connect() as conn:
        if day is None:
            rows = conn.execute("SELECT * FROM memory WHERE user_id = ? ORDER BY id", (user_id,)).fetchall()
        else:
            d = day.isoformat()
            rows = conn.execute(
                "SELECT * FROM memory WHERE user_id = ? AND (start_date IS NULL OR start_date <= ?) "
                "AND (end_date IS NULL OR end_date >= ?) ORDER BY id", (user_id, d, d)).fetchall()
    return [dict(r) for r in rows]


def delete_memory(user_id: int, memory_ids: list[int]) -> list[dict]:
    """Delete these facts (only the user's own) and return what was removed."""
    with connect() as conn:
        marks = ", ".join("?" * len(memory_ids))
        rows = conn.execute(f"SELECT * FROM memory WHERE user_id = ? AND id IN ({marks}) ORDER BY id",
                            (user_id, *memory_ids)).fetchall()
        conn.execute(f"DELETE FROM memory WHERE user_id = ? AND id IN ({marks})", (user_id, *memory_ids))
    return [dict(r) for r in rows]


# --- food log ---------------------------------------------------------------

def ask_once(user_id: int, question: str) -> bool:
    """True the first time this question is asked of this user (and records it); False ever after."""
    with connect() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO questions_asked (user_id, question, asked_at) VALUES (?, ?, ?)",
                           (user_id, question, _stamp()))
    return cur.rowcount == 1


def add_food(user_id: int, raw_text: str, estimate: dict, eaten_at: datetime,
             user_numbers: list[str] | None = None, items: list[dict] | None = None) -> dict:
    """Save one food entry (every call is a new row, repeats included) and return it."""
    row = {"user_id": user_id, "timestamp": _iso(eaten_at), "raw_text": raw_text,
           **{f: estimate.get(f) for f in FOOD_FIELDS}, "logged_at": _stamp(),
           "user_numbers_json": json.dumps(user_numbers or []),
           "nutrition_json": json.dumps(items, default=str) if items is not None else None}
    with connect() as conn:
        cur = conn.execute(f"INSERT INTO food_log ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           list(row.values()))
    return {"id": cur.lastrowid, **row}


def food_between(user_id: int, start: datetime, end: datetime) -> list[dict]:
    """Food eaten in [start, end), oldest first."""
    return _rows_between("food_log", "timestamp", user_id, start, end)


def get_food(user_id: int, entry_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM food_log WHERE user_id = ? AND id = ?", (user_id, entry_id)).fetchone()
    return dict(row) if row else None


def update_food(user_id: int, entry_id: int, fields: dict) -> dict | None:
    """Change fields of one entry in place (never a new row). Returns the updated entry."""
    allowed = set(FOOD_FIELDS) | {"raw_text", "timestamp", "user_numbers_json", "nutrition_json"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Unknown food_log fields: {unknown}")
    values = {k: _iso(v) if isinstance(v, datetime) else v for k, v in fields.items()}
    values["updated_at"] = _stamp()
    with connect() as conn:
        conn.execute(f"UPDATE food_log SET {', '.join(f'{k} = ?' for k in values)} WHERE user_id = ? AND id = ?",
                     (*values.values(), user_id, entry_id))
    return get_food(user_id, entry_id)


def food_by_ids(user_id: int, entry_ids: list[int]) -> list[dict]:
    """These entries (only the user's own), oldest first."""
    if not entry_ids:
        return []
    with connect() as conn:
        marks = ", ".join("?" * len(entry_ids))
        rows = conn.execute(f"SELECT * FROM food_log WHERE user_id = ? AND id IN ({marks}) ORDER BY timestamp",
                            (user_id, *entry_ids)).fetchall()
    return [dict(r) for r in rows]


def delete_food(user_id: int, entry_ids: list[int]) -> list[dict]:
    """Delete these entries (only the user's own) and return what was removed."""
    with connect() as conn:
        marks = ", ".join("?" * len(entry_ids))
        rows = conn.execute(f"SELECT * FROM food_log WHERE user_id = ? AND id IN ({marks}) ORDER BY timestamp",
                            (user_id, *entry_ids)).fetchall()
        conn.execute(f"DELETE FROM food_log WHERE user_id = ? AND id IN ({marks})", (user_id, *entry_ids))
    return [dict(r) for r in rows]


# --- meal ideas (so suggestions don't repeat) -------------------------------

def add_meal_suggestions(user_id: int, day: date, dishes: list[str]) -> None:
    with connect() as conn:
        conn.executemany("INSERT INTO meal_suggestions (user_id, day, dish, created_at) VALUES (?, ?, ?, ?)",
                         [(user_id, day.isoformat(), d, _stamp()) for d in dishes])


def meal_suggestions_since(user_id: int, since: date) -> list[dict]:
    """Dishes suggested on `since` or later, oldest first."""
    with connect() as conn:
        rows = conn.execute("SELECT day, dish FROM meal_suggestions WHERE user_id = ? AND day >= ? ORDER BY id",
                            (user_id, since.isoformat())).fetchall()
    return [dict(r) for r in rows]


def last_food(user_id: int) -> dict | None:
    """The most recently saved entry."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM food_log WHERE user_id = ? ORDER BY logged_at DESC, id DESC LIMIT 1",
                           (user_id,)).fetchone()
    return dict(row) if row else None


# --- chat sessions and messages ---------------------------------------------

def latest_chat_session(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM chat_sessions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                           (user_id,)).fetchone()
    return dict(row) if row and _in_context(user_id, row["started_at"]) else None


def add_chat_session(user_id: int, started_at: datetime, thread_id: str) -> dict:
    with connect() as conn:
        cur = conn.execute("INSERT INTO chat_sessions (user_id, started_at, last_user_at, thread_id) "
                           "VALUES (?, ?, ?, ?)", (user_id, _iso(started_at), _iso(started_at), thread_id))
    return {"id": cur.lastrowid, "user_id": user_id, "started_at": _iso(started_at),
            "last_user_at": _iso(started_at), "thread_id": thread_id}


def touch_chat_session(session_id: int, at: datetime) -> None:
    with connect() as conn:
        conn.execute("UPDATE chat_sessions SET last_user_at = ? WHERE id = ?", (_iso(at), session_id))


def chat_thread_exists(thread_id: str) -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM chat_sessions WHERE thread_id = ?", (thread_id,)).fetchone() is not None


def add_message(user_id: int, chat_session_id: int, ts: datetime, role: str, text: str,
                source: str | None = None) -> int:
    row = {"user_id": user_id, "chat_session_id": chat_session_id, "ts": _iso(ts), "role": role, "text": text}
    if source is not None:              # voice only (a database not yet migrated still logs typed messages)
        row["source"] = source
    with connect() as conn:
        cur = conn.execute(f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           list(row.values()))
    return cur.lastrowid


def latest_user_message(user_id: int) -> dict | None:
    """Their newest message (the one being answered while its tools run)."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM messages WHERE user_id = ? AND role = 'user' ORDER BY id DESC LIMIT 1",
                           (user_id,)).fetchone()
    return dict(row) if row else None


# --- inbound messages seen (a platform message is handled once) ---------------

def first_delivery(user_id: int, channel: str, message_id: str) -> bool:
    """True the first time this platform message arrives; False for a repeat (a retried webhook)."""
    with connect() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO inbound_seen (user_id, channel, message_id, seen_at) "
                           "VALUES (?, ?, ?, ?)", (user_id, channel, str(message_id), _stamp()))
    return cur.rowcount == 1


# --- change sets (what one message saved, for "no, it's X") -------------------

CHANGE_TABLES = {"food_log", "manual_workouts", "memory"}


def change_set_for(user_id: int, message: dict | None, created_at: datetime) -> int:
    """The change set of this message of theirs (made the first time something is saved from it)."""
    with connect() as conn:
        if message is not None:
            row = conn.execute("SELECT id FROM change_sets WHERE user_id = ? AND message_id = ?",
                               (user_id, message["id"])).fetchone()
            if row:
                return row["id"]
        cur = conn.execute("INSERT INTO change_sets (user_id, message_id, source, created_at) VALUES (?, ?, ?, ?)",
                           (user_id, message["id"] if message else None, message.get("source") if message else None,
                            _iso(created_at)))
    return cur.lastrowid


def add_change_item(user_id: int, set_id: int, table: str, row_id: int, before: dict | None,
                    after: dict | None) -> None:
    if table not in CHANGE_TABLES:
        raise ValueError(f"change sets don't cover {table}")
    with connect() as conn:
        conn.execute("INSERT INTO change_items (user_id, set_id, table_name, row_id, before_json, after_json) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (user_id, set_id, table, row_id,
                                                   None if before is None else json.dumps(before, default=str),
                                                   None if after is None else json.dumps(after, default=str)))


# --- onboarding v2 (core/onboarding.py) --------------------------------------

def profile_answers(user_id: int) -> dict:
    """{key: value} of everything they answered in onboarding."""
    with connect() as conn:
        rows = conn.execute("SELECT key, value_json FROM profile WHERE user_id = ?", (user_id,)).fetchall()
    return {r["key"]: json.loads(r["value_json"]) for r in rows}


def clear_profile(user_id: int) -> None:
    """Their onboarding answers (a fresh reset's chat cut stays: CONTEXT_FROM)."""
    with connect() as conn:
        conn.execute("DELETE FROM profile WHERE user_id = ? AND key != ?", (user_id, CONTEXT_FROM))


# A fresh reset (scripts/reset_onboarding.py --fresh) starts the chat context over: every message stays in the table,
# but nothing from before this moment is read as context (the session it would continue, the earlier sessions, the
# coach's last question, a quoted message, what an earlier message saved).
CONTEXT_FROM = "_context_from"


def start_context_at(user_id: int, at: datetime) -> None:
    set_profile(user_id, CONTEXT_FROM, at.isoformat(), "code", at)


def context_from(user_id: int) -> datetime | None:
    with connect() as conn:
        row = conn.execute("SELECT value_json FROM profile WHERE user_id = ? AND key = ?",
                           (user_id, CONTEXT_FROM)).fetchone()
    return datetime.fromisoformat(json.loads(row["value_json"])) if row else None


def _in_context(user_id: int, at: str) -> bool:
    cut = context_from(user_id)
    return cut is None or datetime.fromisoformat(at) >= cut.replace(microsecond=0)


def delete_profile_keys(user_id: int, keys) -> None:
    """Forget these answers (a new goal asks its questions again: onboarding.start_goal)."""
    keys = list(keys)
    if not keys:
        return
    with connect() as conn:
        conn.execute(f"DELETE FROM profile WHERE user_id = ? AND key IN ({','.join('?' * len(keys))})",
                     (user_id, *keys))


def set_profile(user_id: int, key: str, value, source: str = "user", when: datetime | None = None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO profile (user_id, key, value_json, source, updated_at) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(user_id, key) DO UPDATE SET value_json = excluded.value_json, "
                     "source = excluded.source, updated_at = excluded.updated_at",
                     (user_id, key, json.dumps(value), source, _iso(when or datetime.now(TZ))))


def daily_checkin(user_id: int, day: date) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM daily_checkins WHERE user_id = ? AND day = ?", (user_id, day.isoformat())).fetchone()
    if not row:
        return None
    found = dict(row)
    found["plan_json"] = json.loads(found["plan_json"]) if found["plan_json"] else None
    return found


def set_daily_checkin(user_id: int, day: date, **values) -> dict:
    """Create or update today's row with the given columns."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO daily_checkins (user_id, day) VALUES (?, ?)", (user_id, day.isoformat()))
        for column, value in values.items():
            if column not in ("asked_at", "energy", "soreness", "sleep_hours", "score", "score_source", "answered_at",
                              "plan_json"):
                raise ValueError(column)
            stored = _iso(value) if isinstance(value, datetime) else json.dumps(value) if isinstance(value, dict) \
                else value
            conn.execute(f"UPDATE daily_checkins SET {column} = ? WHERE user_id = ? AND day = ?",
                         (stored, user_id, day.isoformat()))
    return daily_checkin(user_id, day)


def log_nudge(user_id: int, day: date, kind: str, text: str, status: str, reason: str, at: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO nudge_log (user_id, day, kind, text, status, reason, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (user_id, day.isoformat(), kind, text, status, reason, _iso(at)))


def nudges_on(user_id: int, day: date, status: str | tuple = "sent") -> list[dict]:
    statuses = (status,) if isinstance(status, str) else status
    with connect() as conn:
        rows = conn.execute(f"SELECT * FROM nudge_log WHERE user_id = ? AND day = ? AND status IN "
                            f"({','.join('?' * len(statuses))}) ORDER BY id",
                            (user_id, day.isoformat(), *statuses)).fetchall()
    return [dict(r) for r in rows]


def last_user_message_at(user_id: int) -> datetime | None:
    with connect() as conn:
        row = conn.execute("SELECT ts FROM messages WHERE user_id = ? AND role = 'user' ORDER BY id DESC LIMIT 1",
                           (user_id,)).fetchone()
    return datetime.fromisoformat(row["ts"]) if row else None


def ingest_token_user(token_hash: str) -> int | None:
    with connect() as conn:
        row = conn.execute("SELECT user_id FROM ingest_tokens WHERE token_hash = ?", (token_hash,)).fetchone()
    return row["user_id"] if row else None


def ingest_token(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM ingest_tokens WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def set_ingest_token(user_id: int, token_hash: str, token_enc: str, now: datetime) -> None:
    """A new token replaces the old one (the old one stops working at once)."""
    with connect() as conn:
        conn.execute("INSERT INTO ingest_tokens (user_id, token_hash, token_enc, created_at) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET token_hash = excluded.token_hash, "
                     "token_enc = excluded.token_enc, created_at = excluded.created_at",
                     (user_id, token_hash, token_enc, _iso(now)))


def log_ingest(user_id: int | None, kind: str | None, payload_hash: str | None, status: str, detail: str,
               now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO ingest_log (user_id, kind, payload_hash, status, detail, received_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (user_id, kind, payload_hash, status, detail, _iso(now)))


def ingest_seen(user_id: int, kind: str, payload_hash: str) -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM ingest_log WHERE user_id = ? AND kind = ? AND payload_hash = ? AND "
                            "status = 'saved' LIMIT 1", (user_id, kind, payload_hash)).fetchone() is not None


def ingests_since(user_id: int, since: datetime) -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM ingest_log WHERE user_id = ? AND received_at >= ?",
                            (user_id, _iso(since))).fetchone()[0]


def health_day(user_id: int, day: date, source: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM health_days WHERE user_id = ? AND day = ? AND source = ?",
                           (user_id, day.isoformat(), source)).fetchone()
    return dict(row) if row else None


def health_days(user_id: int, source: str, start: date, end: date) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM health_days WHERE user_id = ? AND source = ? AND day BETWEEN ? AND ? "
                            "ORDER BY day", (user_id, source, start.isoformat(), end.isoformat())).fetchall()
    return [dict(r) for r in rows]


def set_health_day(user_id: int, day: date, source: str, values: dict, data_points: int, now: datetime) -> bool:
    """Save one day from a device; a later payload for the same day replaces it only if it holds more data. Returns
    whether it was saved."""
    found = health_day(user_id, day, source)
    if found and found["data_points"] >= data_points and found["data_points"] > 0:
        return False
    cols = ("sleep_hours", "bedtime", "wake", "sleep_from", "hrv_ms", "resting_hr", "steps")
    with connect() as conn:
        conn.execute("DELETE FROM health_days WHERE user_id = ? AND day = ? AND source = ?",
                     (user_id, day.isoformat(), source))
        conn.execute(f"INSERT INTO health_days (user_id, day, source, {', '.join(cols)}, data_points, received_at) "
                     f"VALUES (?, ?, ?, {', '.join('?' * len(cols))}, ?, ?)",
                     (user_id, day.isoformat(), source, *(values.get(c) for c in cols), data_points, _iso(now)))
    return True


def add_device_workout(user_id: int, source: str, w: dict, now: datetime) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO device_workouts (user_id, source, workout_type, start, end, minutes, avg_hr, max_hr, intensity, "
            "kcal, distance_km, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, source, w["workout_type"], _iso(w["start"]), _iso(w["end"]), w.get("minutes"), w.get("avg_hr"),
             w.get("max_hr"), w.get("intensity"), w.get("kcal"), w.get("distance_km"), _iso(now)))
    return {**w, "id": cur.lastrowid, "source": source}


def device_workouts_between(user_id: int, start: datetime, end: datetime) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM device_workouts WHERE user_id = ? AND start < ? AND end > ? ORDER BY start",
                            (user_id, _iso(end), _iso(start))).fetchall()
    return [dict(r) for r in rows]


def post_workout_windows(user_id: int, since: datetime) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM post_workout_sent WHERE user_id = ? AND end >= ?",
                            (user_id, _iso(since))).fetchall()
    return [dict(r) for r in rows]


def set_day_adjust(user_id: int, day: date, kind: str, session: dict, now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO day_adjust (user_id, day, kind, session_json, created_at) "
                     "VALUES (?, ?, ?, ?, ?)", (user_id, day.isoformat(), kind, json.dumps(session), _iso(now)))


def clear_day_adjust(user_id: int, day: date) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM day_adjust WHERE user_id = ? AND day = ?", (user_id, day.isoformat()))


def day_adjust(user_id: int, day: date) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM day_adjust WHERE user_id = ? AND day = ?",
                           (user_id, day.isoformat())).fetchone()
    return {**dict(row), "session": json.loads(row["session_json"])} if row else None


def day_adjusts_between(user_id: int, start: date, end: date) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM day_adjust WHERE user_id = ? AND day BETWEEN ? AND ? ORDER BY day",
                            (user_id, start.isoformat(), end.isoformat())).fetchall()
    return [{**dict(r), "session": json.loads(r["session_json"])} for r in rows]


def set_plan_undo(user_id: int, goal_id: int, days: list[dict], now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO plan_undo (user_id, goal_id, days_json, created_at) VALUES (?, ?, ?, ?)",
                     (user_id, goal_id, json.dumps(days, default=str), _iso(now)))


def plan_undo(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM plan_undo WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def clear_plan_undo(user_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM plan_undo WHERE user_id = ?", (user_id,))


def device_picks() -> list[tuple[str, int]]:
    """How many people picked each device in onboarding (profile `devices`), most first: [("oura", 3), ...]."""
    counts: dict[str, int] = {}
    with connect() as conn:
        try:
            rows = conn.execute("SELECT value_json FROM profile WHERE key = 'devices'").fetchall()
        except sqlite3.OperationalError:
            return []
    for row in rows:
        for device in json.loads(row["value_json"] or "[]") or []:
            counts[device] = counts.get(device, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def set_scheduled_session(user_id: int, day: date, workout_type: str, minutes: int, intensity: int | None,
                          start: str | None, now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO scheduled_sessions (user_id, day, workout_type, minutes, intensity, start, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (user_id, day.isoformat(), workout_type, minutes, intensity, start, _iso(now)))


def scheduled_session(user_id: int, day: date) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM scheduled_sessions WHERE user_id = ? AND day = ?",
                           (user_id, day.isoformat())).fetchone()
    return dict(row) if row else None


def add_post_workout_sent(user_id: int, start: datetime, end: datetime, now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO post_workout_sent (user_id, start, end, sent_at) VALUES (?, ?, ?, ?)",
                     (user_id, _iso(start), _iso(end), _iso(now)))


def weather_cache(zip_code: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM weather_cache WHERE zip = ?", (zip_code,)).fetchone()
    return {"data": json.loads(row["data_json"]), "fetched_at": datetime.fromisoformat(row["fetched_at"])} if row else None


def save_weather_cache(zip_code: str, data: dict, fetched_at: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO weather_cache (zip, data_json, fetched_at) VALUES (?, ?, ?) ON CONFLICT(zip) DO UPDATE "
                     "SET data_json = excluded.data_json, fetched_at = excluded.fetched_at",
                     (zip_code, json.dumps(data), _iso(fetched_at)))


def onboarding_state(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM onboarding WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def set_onboarding(user_id: int, status: str, now: datetime, retries: int = 0) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO onboarding (user_id, status, retries, started_at, updated_at) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET status = excluded.status, retries = excluded.retries, "
                     "updated_at = excluded.updated_at", (user_id, status, retries, _iso(now), _iso(now)))


def saved_from(user_id: int, message_id: int) -> bool:
    """Whether anything was saved from this message of theirs (its change set has items)."""
    with connect() as conn:
        return conn.execute("SELECT 1 FROM change_items i JOIN change_sets s ON s.id = i.set_id "
                            "WHERE s.user_id = ? AND s.message_id = ? LIMIT 1", (user_id, message_id)).fetchone() \
            is not None


def change_sets_since(user_id: int, since: datetime) -> list[dict]:
    """Change sets made at `since` or later, newest first, each with its items
    ({"table", "row_id", "before", "after"}, in the order saved) and its message's text."""
    cut = context_from(user_id)
    with connect() as conn:
        sets = conn.execute("SELECT s.*, m.text AS message_text, m.chat_session_id FROM change_sets s LEFT JOIN messages m "
                            "ON m.id = s.message_id WHERE s.user_id = ? ORDER BY s.id DESC", (user_id,)).fetchall()
        found = []
        for s in sets:
            if datetime.fromisoformat(s["created_at"]) < since or (cut and datetime.fromisoformat(s["created_at"]) < cut):
                continue
            items = conn.execute("SELECT * FROM change_items WHERE set_id = ? ORDER BY id", (s["id"],)).fetchall()
            found.append({**dict(s), "items": [
                {"id": i["id"], "table": i["table_name"], "row_id": i["row_id"],
                 "before": json.loads(i["before_json"]) if i["before_json"] else None,
                 "after": json.loads(i["after_json"]) if i["after_json"] else None} for i in items]})
    return found


def apply_correction(user_id: int, set_id: int, ops: list[dict], corrected_at: datetime) -> dict[int, int]:
    """One transaction: every op, then the change set's items say what each row is now. Ops:
    {"op": "update", "table", "id", "fields", "item"}, {"op": "delete", "table", "id", "item"},
    {"op": "restore", "table", "id", "fields" (the before state), "item"}, {"op": "insert", "table", "row"}.
    Returns {op index: new row id} for inserts. Nothing is changed if any op fails."""
    new_ids = {}
    with connect() as conn:
        for n, op in enumerate(ops):
            table = op["table"]
            if table not in CHANGE_TABLES:
                raise ValueError(f"change sets don't cover {table}")
            if op["op"] in ("update", "restore"):
                fields = {k: v for k, v in op["fields"].items() if k not in ("id", "user_id")}
                conn.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in fields)} WHERE user_id = ? AND id = ?",
                             (*fields.values(), user_id, op["id"]))
                after = dict(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (op["id"],)).fetchone())
                conn.execute("UPDATE change_items SET after_json = ? WHERE id = ?",
                             (json.dumps(after, default=str), op["item"]))
            elif op["op"] == "delete":
                conn.execute(f"DELETE FROM {table} WHERE user_id = ? AND id = ?", (user_id, op["id"]))
                conn.execute("UPDATE change_items SET after_json = NULL WHERE id = ?", (op["item"],))
            elif op["op"] == "insert":
                row = {**op["row"], "user_id": user_id}
                cur = conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                                   list(row.values()))
                new_ids[n] = cur.lastrowid
                after = dict(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (cur.lastrowid,)).fetchone())
                conn.execute("INSERT INTO change_items (user_id, set_id, table_name, row_id, before_json, after_json) "
                             "VALUES (?, ?, ?, ?, NULL, ?)", (user_id, set_id, table, cur.lastrowid,
                                                              json.dumps(after, default=str)))
            else:
                raise ValueError(op["op"])
        conn.execute("UPDATE change_sets SET corrected_at = ? WHERE id = ?", (_iso(corrected_at), set_id))
    return new_ids


def current_row(table: str, user_id: int, row_id: int) -> dict | None:
    if table not in CHANGE_TABLES:
        raise ValueError(f"change sets don't cover {table}")
    with connect() as conn:
        row = conn.execute(f"SELECT * FROM {table} WHERE user_id = ? AND id = ?", (user_id, row_id)).fetchone()
    return dict(row) if row else None


def previous_session_last_message(user_id: int, chat_session_id: int) -> dict | None:
    """The last message of the user's chat session before this one, or None."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM messages WHERE user_id = ? AND chat_session_id = (SELECT MAX(id) FROM chat_sessions "
            "WHERE user_id = ? AND id < ?) ORDER BY ts DESC, id DESC LIMIT 1",
            (user_id, user_id, chat_session_id)).fetchone()
    return dict(row) if row and _in_context(user_id, row["ts"]) else None


def messages_since(user_id: int, since: datetime, before_session: int | None = None, scan: int = 500) -> list[dict]:
    """Their messages (both ways) from `since` on, oldest first; only chat sessions before `before_session` when
    given (the current one is the agent's own thread). One person's rows only. Times are compared as times (rows
    may carry different UTC offsets), over their newest `scan` rows. Nothing from before a fresh reset."""
    cut = context_from(user_id)
    since = max(since, cut) if cut else since
    with connect() as conn:
        rows = conn.execute("SELECT * FROM messages WHERE user_id = ? AND (? IS NULL OR chat_session_id < ?) "
                            "ORDER BY id DESC LIMIT ?", (user_id, before_session, before_session, scan)).fetchall()
    found = [dict(r) for r in rows if datetime.fromisoformat(r["ts"]) >= since]
    return sorted(found, key=lambda r: (datetime.fromisoformat(r["ts"]), r["id"]))


def set_platform_id(user_id: int, platform_id: str, text: str | None = None) -> None:
    """The chat app's id of the coach's message just sent: on its newest row without one (that text, when given)."""
    with connect() as conn:
        row = conn.execute("SELECT id FROM messages WHERE user_id = ? AND role = 'assistant' AND platform_id IS NULL "
                           "AND (? IS NULL OR text = ?) ORDER BY id DESC LIMIT 1", (user_id, text, text)).fetchone()
        if row:
            conn.execute("UPDATE messages SET platform_id = ? WHERE id = ?", (str(platform_id), row["id"]))


def message_by_platform_id(user_id: int, platform_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM messages WHERE user_id = ? AND platform_id = ? ORDER BY id DESC LIMIT 1",
                           (user_id, str(platform_id))).fetchone()
    return dict(row) if row and _in_context(user_id, row["ts"]) else None


def messages_around(user_id: int, message_id: int) -> list[dict]:
    """The message before it, it, and the one after (theirs or the coach's), oldest first. One person's rows only."""
    with connect() as conn:
        before = conn.execute("SELECT * FROM messages WHERE user_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                              (user_id, message_id)).fetchone()
        it = conn.execute("SELECT * FROM messages WHERE user_id = ? AND id = ?", (user_id, message_id)).fetchone()
        after = conn.execute("SELECT * FROM messages WHERE user_id = ? AND id > ? ORDER BY id LIMIT 1",
                             (user_id, message_id)).fetchone()
    return [dict(r) for r in (before, it, after) if r and _in_context(user_id, r["ts"])]


def session_messages(chat_session_id: int, limit: int | None = None) -> list[dict]:
    """The session's messages, oldest first (the newest `limit` if given)."""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM messages WHERE chat_session_id = ? ORDER BY id DESC LIMIT ?",
                            (chat_session_id, -1 if limit is None else limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


# --- Oura cache -------------------------------------------------------------

def save_oura_cache(user_id: int, start: date, end: date, raw: dict, fetched_at: datetime) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO oura_cache (user_id, fetched_at, start_date, end_date, raw_json) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET fetched_at = excluded.fetched_at, start_date = excluded.start_date, "
            "end_date = excluded.end_date, raw_json = excluded.raw_json",
            (user_id, _iso(fetched_at), start.isoformat(), end.isoformat(), json.dumps(raw)))


def get_oura_cache(user_id: int) -> dict | None:
    """{"fetched_at", "start_date", "end_date", "raw"} of the user's newest fetch, or None."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM oura_cache WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    return {"fetched_at": datetime.fromisoformat(row["fetched_at"]), "start_date": date.fromisoformat(row["start_date"]),
            "end_date": date.fromisoformat(row["end_date"]), "raw": json.loads(row["raw_json"])}


def save_oura_history(user_id: int, start: date, end: date, raw: dict, fetched_at: datetime) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO oura_history_cache (user_id, fetched_at, start_date, end_date, raw_json) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET fetched_at = excluded.fetched_at, "
            "start_date = excluded.start_date, end_date = excluded.end_date, raw_json = excluded.raw_json",
            (user_id, _iso(fetched_at), start.isoformat(), end.isoformat(), json.dumps(raw)))


def get_oura_history(user_id: int) -> dict | None:
    """Like get_oura_cache, for the range fetch of history questions."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM oura_history_cache WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    return {"fetched_at": datetime.fromisoformat(row["fetched_at"]), "start_date": date.fromisoformat(row["start_date"]),
            "end_date": date.fromisoformat(row["end_date"]), "raw": json.loads(row["raw_json"])}


def add_unclassified(user_id: int, ts: datetime, text: str, reason: str | None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO unclassified_messages (user_id, ts, text, reason) VALUES (?, ?, ?, ?)",
                     (user_id, _iso(ts), text, reason))


def unclassified_since(user_id: int, since: datetime) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM unclassified_messages WHERE user_id = ? AND ts >= ? ORDER BY id",
                            (user_id, _iso(since))).fetchall()
    return [dict(r) for r in rows]


# --- daily scores (core/score.py) -------------------------------------------

def save_daily_score(user_id: int, day: date, result: dict, final: bool) -> None:
    """Store a day's score (overwrites a provisional one; a final score is never replaced)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO daily_scores (user_id, day, score, components_json, final, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, day) DO UPDATE SET score = excluded.score, "
            "components_json = excluded.components_json, final = excluded.final, computed_at = excluded.computed_at "
            "WHERE daily_scores.final = 0",
            (user_id, day.isoformat(), result["score"] if result["score"] is not None else 0,
             json.dumps(result), int(final), _stamp()))


def get_daily_score(user_id: int, day: date) -> dict | None:
    """{"score", "final", "result" (what compute_score returned), "computed_at"} or None."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM daily_scores WHERE user_id = ? AND day = ?",
                           (user_id, day.isoformat())).fetchone()
    if row is None:
        return None
    return {"score": row["score"], "final": bool(row["final"]), "result": json.loads(row["components_json"]),
            "computed_at": row["computed_at"]}


def final_scores_between(user_id: int, start: date, end: date) -> list[dict]:
    """Final scores with start <= day <= end that had something to score, oldest first."""
    with connect() as conn:
        rows = conn.execute("SELECT day, components_json FROM daily_scores WHERE user_id = ? AND final = 1 "
                            "AND day BETWEEN ? AND ? ORDER BY day", (user_id, start.isoformat(), end.isoformat()))
        found = [(r["day"], json.loads(r["components_json"])) for r in rows]
    return [{"day": d, "score": result["score"]} for d, result in found if result["score"] is not None]


def first_active_day(user_id: int) -> date | None:
    """The first day they used the coach (a message, food or a plan), or None."""
    with connect() as conn:
        found = [conn.execute(q, (user_id,)).fetchone()[0] for q in (
            "SELECT MIN(substr(ts, 1, 10)) FROM messages WHERE user_id = ?",
            "SELECT MIN(substr(timestamp, 1, 10)) FROM food_log WHERE user_id = ?",
            "SELECT MIN(date) FROM plans WHERE user_id = ?")]
    days = [date.fromisoformat(d) for d in found if d]
    return min(days) if days else None


# --- legacy (Phase 1 only: the old /undo and context-note flow) ---------------

def undo_last(user_id: int) -> dict | None:
    """Delete the most recently saved food entry or dated memory fact. Returns what was removed."""
    with connect() as conn:
        food = conn.execute("SELECT * FROM food_log WHERE user_id = ? ORDER BY logged_at DESC, id DESC LIMIT 1",
                            (user_id,)).fetchone()
        note = conn.execute("SELECT * FROM memory WHERE user_id = ? AND kind = 'context' "
                            "ORDER BY created_at DESC, id DESC LIMIT 1", (user_id,)).fetchone()
        if food is None and note is None:
            return None
        if note is None or (food is not None and food["logged_at"] >= note["created_at"]):
            conn.execute("DELETE FROM food_log WHERE id = ?", (food["id"],))
            return {"kind": "food", **dict(food)}
        conn.execute("DELETE FROM memory WHERE id = ?", (note["id"],))
        return {"kind": "note", **dict(note)}


# --- LLM run traces ---------------------------------------------------------

LOGGED_FIRST = {"user_id", "created_at", "kind", "model", "input_json", "output_json", "job", "input_tokens",
                "output_tokens", "latency_ms"}      # every runs table since M4 has these


def log_run(kind: str, model: str, input_data, output_data, user_id: int | None = None, job: str | None = None,
            input_tokens: int | None = None, output_tokens: int | None = None, latency_ms: int | None = None,
            audio_seconds: float | None = None, cached_input_tokens: int | None = None,
            cache_write_tokens: int | None = None) -> None:
    row = {"user_id": user_id, "created_at": _now(), "kind": kind, "model": model,
           "input_json": json.dumps(input_data, default=str),
           "output_json": None if output_data is None else json.dumps(output_data, default=str), "job": job,
           "input_tokens": input_tokens, "output_tokens": output_tokens, "latency_ms": latency_ms}
    # Only set when known, and only columns the table has: a database not yet migrated (init_db not run since the
    # columns were added) still logs the rest.
    for column, value in (("audio_seconds", audio_seconds), ("cached_input_tokens", cached_input_tokens),
                          ("cache_write_tokens", cache_write_tokens)):
        if value is not None:
            row[column] = value
    with connect() as conn:
        if set(row) - LOGGED_FIRST:
            have = {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}
            row = {k: v for k, v in row.items() if k in have}
        conn.execute(f"INSERT INTO runs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def recent_runs(limit: int = 5) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# --- goal programs (modules/goals) ------------------------------------------------------------------------

def _goal(row) -> dict | None:
    if row is None:
        return None
    g = dict(row)
    for key in ("preview_json", "options_json"):
        g[key] = json.loads(g[key]) if g[key] else None
    return g


def add_goal(user_id: int, text: str, template: str | None, event_date: date | None, status: str) -> dict:
    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO goals (user_id, text, template, event_date, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, text, template, event_date.isoformat() if event_date else None, status, now, now))
    return get_goal(cur.lastrowid)


def get_goal(goal_id: int) -> dict | None:
    with connect() as conn:
        return _goal(conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone())


def current_goal(user_id: int) -> dict | None:
    """Their latest goal that hasn't ended (setting up, proposed, active or not feasible)."""
    with connect() as conn:
        return _goal(conn.execute("SELECT * FROM goals WHERE user_id = ? AND status != 'ended' ORDER BY id DESC "
                                  "LIMIT 1", (user_id,)).fetchone())


def update_goal(goal_id: int, **fields) -> dict:
    for key in ("preview_json", "options_json"):
        if key in fields and fields[key] is not None:
            fields[key] = json.dumps(fields[key], default=str)
    if isinstance(fields.get("event_date"), date):
        fields["event_date"] = fields["event_date"].isoformat()
    fields["updated_at"] = _now()
    with connect() as conn:
        conn.execute(f"UPDATE goals SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     (*fields.values(), goal_id))
    return get_goal(goal_id)


def end_goals(user_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE goals SET status = 'ended', updated_at = ? WHERE user_id = ? AND status != 'ended'",
                     (_now(), user_id))


def set_goal_answer(goal_id: int, key: str, value, source: str) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO goal_answers (goal_id, key, value, source, updated_at) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT (goal_id, key) DO UPDATE SET value = excluded.value, source = excluded.source, "
                     "updated_at = excluded.updated_at", (goal_id, key, json.dumps(value, default=str), source, _now()))


def goal_answers(goal_id: int) -> dict[str, dict]:
    """{key: {"value", "source"}}"""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM goal_answers WHERE goal_id = ?", (goal_id,)).fetchall()
    return {r["key"]: {"value": json.loads(r["value"]), "source": r["source"]} for r in rows}


def save_program_days(goal_id: int, days: list[dict]) -> None:
    """Replace the goal's days with these (the generator's or adjust's days)."""
    with connect() as conn:
        conn.execute("DELETE FROM program_days WHERE goal_id = ?", (goal_id,))
        conn.executemany(
            "INSERT INTO program_days (goal_id, date, week, tweek, phase, anchor, sessions_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(goal_id, d["date"].isoformat(), d["week"], d["tweek"], d["phase"], int(bool(d["anchor"])),
              json.dumps(d["sessions"], default=str)) for d in days])


def program_days(goal_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM program_days WHERE goal_id = ? ORDER BY date", (goal_id,)).fetchall()
    return [{"date": date.fromisoformat(r["date"]), "week": r["week"], "tweek": r["tweek"], "phase": r["phase"],
             "anchor": bool(r["anchor"]), "sessions": json.loads(r["sessions_json"])} for r in rows]


def add_program_adjustments(goal_id: int, changes: list[dict]) -> None:
    with connect() as conn:
        conn.executemany("INSERT INTO program_adjustments (goal_id, day, kind, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                         [(goal_id, str(c["day"]), c["kind"], c["reason"], _stamp()) for c in changes])


def program_adjustments(goal_id: int) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM program_adjustments WHERE goal_id = ? ORDER BY id",
                                              (goal_id,)).fetchall()]


def add_limit(user_id: int, body_area: str, kind: str, avoid: list[str], intensity_cap: int | None,
              start_date: date | None, end_date: date | None) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO limits (user_id, body_area, kind, avoid_json, intensity_cap, start_date, end_date, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, body_area, kind, json.dumps(avoid), intensity_cap,
             start_date.isoformat() if start_date else None, end_date.isoformat() if end_date else None, _stamp()))
        row = conn.execute("SELECT * FROM limits WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _limit(row)


def _limit(row) -> dict:
    d = dict(row)
    d["avoid"] = json.loads(d.pop("avoid_json"))
    return d


def active_limits(user_id: int, day: date | None = None) -> list[dict]:
    """Limits not ended; with `day`, only those covering it."""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM limits WHERE user_id = ? AND ended_at IS NULL ORDER BY id",
                            (user_id,)).fetchall()
    found = [_limit(r) for r in rows]
    if day is not None:
        d = day.isoformat()
        found = [x for x in found if (not x["start_date"] or x["start_date"] <= d)
                 and (not x["end_date"] or x["end_date"] >= d)]
    return found


def end_limits(user_id: int, limit_ids: list[int]) -> list[dict]:
    with connect() as conn:
        marks = ", ".join("?" * len(limit_ids))
        conn.execute(f"UPDATE limits SET ended_at = ? WHERE user_id = ? AND id IN ({marks})",
                     (_stamp(), user_id, *limit_ids))
        rows = conn.execute(f"SELECT * FROM limits WHERE user_id = ? AND id IN ({marks})",
                            (user_id, *limit_ids)).fetchall()
    return [_limit(r) for r in rows]


def add_direction(user_id: int, text: str, rules: dict) -> dict:
    """A new direction goal (an earlier one ends) with its proposed, unconfirmed rules."""
    now = _stamp()
    with connect() as conn:
        conn.execute("UPDATE direction_goals SET ended_at = ? WHERE user_id = ? AND ended_at IS NULL", (now, user_id))
        cur = conn.execute("INSERT INTO direction_goals (user_id, text, created_at) VALUES (?, ?, ?)",
                           (user_id, text, now))
        conn.executemany("INSERT INTO direction_rules (direction_id, key, value_json, proposed_at) VALUES (?, ?, ?, ?)",
                         [(cur.lastrowid, k, json.dumps(v), now) for k, v in rules.items()])
    return current_direction(user_id)


def current_direction(user_id: int) -> dict | None:
    """{"id", "text", "rules": {key: value}, "confirmed": bool} for their direction goal, or None."""
    with connect() as conn:
        goal = conn.execute("SELECT * FROM direction_goals WHERE user_id = ? AND ended_at IS NULL ORDER BY id DESC "
                            "LIMIT 1", (user_id,)).fetchone()
        if goal is None:
            return None
        rows = conn.execute("SELECT * FROM direction_rules WHERE direction_id = ?", (goal["id"],)).fetchall()
    return {"id": goal["id"], "text": goal["text"], "rules": {r["key"]: json.loads(r["value_json"]) for r in rows},
            "confirmed": bool(rows) and all(r["confirmed_at"] for r in rows)}


def confirm_direction(direction_id: int, rules: dict) -> None:
    """Save the rules as confirmed (after their one round of edits)."""
    now = _stamp()
    with connect() as conn:
        conn.execute("DELETE FROM direction_rules WHERE direction_id = ?", (direction_id,))
        conn.executemany("INSERT INTO direction_rules (direction_id, key, value_json, proposed_at, confirmed_at) "
                         "VALUES (?, ?, ?, ?, ?)", [(direction_id, k, json.dumps(v), now, now) for k, v in rules.items()])


def confirmed_direction_rules(user_id: int) -> dict:
    d = current_direction(user_id)
    return d["rules"] if d and d["confirmed"] else {}


# --- pending changes (core/changes.py: one confirm step for changes and deletes) -----------------

def add_pending_change(user_id: int, chat_session_id: int | None, kind: str, args: dict, description: str,
                       now: datetime) -> int:
    """A change waiting for their yes. An earlier waiting change is cancelled: one question at a time."""
    with connect() as conn:
        conn.execute("UPDATE pending_changes SET status = 'cancelled', decided_at = ? "
                     "WHERE user_id = ? AND status = 'waiting'", (_iso(now), user_id))
        return conn.execute(
            "INSERT INTO pending_changes (user_id, chat_session_id, kind, args_json, description, created_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'waiting')",
            (user_id, chat_session_id, kind, json.dumps(args, default=str), description, _iso(now))).lastrowid


def waiting_change(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM pending_changes WHERE user_id = ? AND status = 'waiting' "
                           "ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["args"] = json.loads(out.pop("args_json"))
    return out


def decide_change(change_id: int, status: str, now: datetime) -> None:
    with connect() as conn:
        conn.execute("UPDATE pending_changes SET status = ?, decided_at = ? WHERE id = ?", (status, _iso(now), change_id))


def expire_changes(user_id: int, now: datetime, ttl: timedelta, ttl_by_kind: dict | None = None) -> int:
    """Changes left unanswered for `ttl` (or their kind's own, `ttl_by_kind`) expire: nothing is changed. Returns how
    many."""
    with connect() as conn:
        rows = conn.execute("SELECT id, kind, created_at FROM pending_changes WHERE user_id = ? AND status = 'waiting'",
                            (user_id,)).fetchall()
        old = [r["id"] for r in rows
               if now - datetime.fromisoformat(r["created_at"]) >= (ttl_by_kind or {}).get(r["kind"], ttl)]
        for change_id in old:
            conn.execute("UPDATE pending_changes SET status = 'expired', decided_at = ? WHERE id = ?",
                         (_iso(now), change_id))
    return len(old)


# --- alerts and backups (core/alerts.py, core/maintenance.py) ----------------

def alert_due(kind: str, now: datetime, every: timedelta) -> int | None:
    """None when an alert of this kind went out less than `every` ago (it is counted as held back); else how many
    were held back since the last one, and the kind's clock restarts now."""
    with connect() as conn:
        row = conn.execute("SELECT sent_at, held FROM alerts_sent WHERE kind = ?", (kind,)).fetchone()
        if row and now - datetime.fromisoformat(row["sent_at"]) < every:
            conn.execute("UPDATE alerts_sent SET held = held + 1 WHERE kind = ?", (kind,))
            return None
        held = row["held"] if row else 0
        conn.execute("INSERT INTO alerts_sent (kind, sent_at, held) VALUES (?, ?, 0) ON CONFLICT(kind) DO UPDATE "
                     "SET sent_at = excluded.sent_at, held = 0", (kind, _iso(now)))
    return held


def add_backup(file: str, uploaded: bool, detail: str | None, now: datetime) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO backups (created_at, file, uploaded, detail) VALUES (?, ?, ?, ?)",
                     (_iso(now), file, int(uploaded), detail))


def last_backup() -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM backups ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def chat_threads_idle_since(cutoff: datetime) -> list[str]:
    """Thread ids of chat sessions whose last message is older than `cutoff` (checkpoints to prune)."""
    with connect() as conn:
        rows = conn.execute("SELECT thread_id, last_user_at FROM chat_sessions").fetchall()
    return [r["thread_id"] for r in rows if datetime.fromisoformat(r["last_user_at"]) < cutoff]



def get_meta(key: str) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(key: str, value: str | None) -> None:
    with connect() as conn:
        if value is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        else:
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
                         "excluded.value", (key, value))


# --- deleting a person (Fix pass 1, /delete) ---------------------------------------------------------------------

# Rows that belong to a person through a parent row, not a user_id column: (table, column, parent table).
CHILD_ROWS = [("direction_rules", "direction_id", "direction_goals"), ("goal_answers", "goal_id", "goals"),
              ("program_adjustments", "goal_id", "goals"), ("program_days", "goal_id", "goals"),
              ("plan_blocks_done", "plan_id", "plans")]


def last_message(user_id: int, role: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM messages WHERE user_id = ? AND role = ? ORDER BY id DESC LIMIT 1",
                           (user_id, role)).fetchone()
    return dict(row) if row else None


def delete_user_data(user_id: int) -> list[str]:
    """Everything about one person, in one transaction: every table with a user_id column (food, plans, goals,
    memory, messages, the classifier's review store, model runs with their prompts, wearable tokens, settings...),
    the rows hanging off their goals and plans, the invite they used, and the user row itself.
    Returns their chat threads, for the caller to delete from the checkpoint store."""
    with connect() as conn:
        threads = [r[0] for r in conn.execute("SELECT thread_id FROM chat_sessions WHERE user_id = ?", (user_id,))]
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table, column, parent in CHILD_ROWS:
            if table in tables and parent in tables:
                conn.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT id FROM {parent} WHERE user_id = ?)",
                             (user_id,))
        for table in tables:
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            if "user_id" in columns:
                conn.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (user_id,))
        conn.execute("DELETE FROM invites WHERE used_by = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return threads


def add_body_weight(user_id: int, day: date, kg: float, source: str) -> None:
    """One weight for one day (a second one that day replaces it)."""
    with connect() as conn:
        conn.execute("DELETE FROM body_weights WHERE user_id = ? AND day = ?", (user_id, day.isoformat()))
        conn.execute("INSERT INTO body_weights (user_id, day, kg, source, created_at) VALUES (?, ?, ?, ?, ?)",
                     (user_id, day.isoformat(), round(kg, 2), source, _stamp()))


def body_weights(user_id: int, since: date) -> list[dict]:
    """[{"day", "kg", "source"}] from `since` on, oldest first."""
    with connect() as conn:
        rows = conn.execute("SELECT day, kg, source FROM body_weights WHERE user_id = ? AND day >= ? ORDER BY day",
                            (user_id, since.isoformat())).fetchall()
    return [{"day": date.fromisoformat(r["day"]), "kg": r["kg"], "source": r["source"]} for r in rows]
