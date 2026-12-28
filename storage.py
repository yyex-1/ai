"""SQLite storage with mandatory ownership and a non-destructive v1 migration."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import config  # Loads an explicit .env before paths are selected.
from contextlib import closing
from pathlib import Path

from validation import default_state, validate_state, validate_event_changes, integer

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("STUDY_DB_PATH", ROOT / "instance" / "study_sequence.sqlite3"))


class StaleStateError(Exception):
    pass


def connect():
    if os.getenv('STORAGE_BACKEND', 'sqlite') == 'postgres':
        import pg_backend
        return pg_backend.Connection()
    if os.getenv('STORAGE_BACKEND', 'sqlite') != 'sqlite':
        raise ValueError('STORAGE_BACKEND 只能为 sqlite 或 postgres，不自动切换数据库')
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize_database():
    if os.getenv('STORAGE_BACKEND', 'sqlite') == 'postgres':
        import pg_backend
        pg_backend.initialize()
        return
    with closing(connect()) as db:
        import local_compat
        local_compat.check(db)  # Must precede WAL, backups and every schema/data write.
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "users" in tables and "events" in tables:
            user_cols = {r[1] for r in db.execute("PRAGMA table_info(users)")}
            event_cols = {r[1] for r in db.execute("PRAGMA table_info(events)")}
            if "role" not in user_cols or "reminder_minutes" not in event_cols:
                backup = DB_PATH.with_name(DB_PATH.stem + f".before-schema-{time.time_ns()}.sqlite3")
                with closing(sqlite3.connect(backup)) as target:
                    db.backup(target)
        if "app_settings" in tables and "users" not in tables:
            backup = DB_PATH.with_name(DB_PATH.stem + f".before-accounts-{time.time_ns()}.sqlite3")
            with closing(sqlite3.connect(backup)) as target:
                db.backup(target)
            with db:
                db.execute("BEGIN IMMEDIATE")
                for name in ("app_settings", "courses", "events", "chat_messages"):
                    db.execute(f"ALTER TABLE {name} RENAME TO legacy_{name}")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                email TEXT UNIQUE COLLATE NOCASE,
                email_verified INTEGER NOT NULL DEFAULT 0,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                profile_json TEXT NOT NULL, semester_json TEXT NOT NULL,
                preferences_json TEXT NOT NULL, draft_json TEXT,
                revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS courses (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                id TEXT NOT NULL, name TEXT NOT NULL, teacher TEXT NOT NULL, room TEXT NOT NULL,
                day INTEGER NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
                week_from INTEGER NOT NULL, week_to INTEGER NOT NULL, parity TEXT NOT NULL,
                PRIMARY KEY (user_id,id)
            );
            CREATE TABLE IF NOT EXISTS events (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                id TEXT NOT NULL, name TEXT NOT NULL, event_date TEXT NOT NULL,
                start_time TEXT NOT NULL, end_time TEXT NOT NULL, type TEXT NOT NULL,
                done INTEGER NOT NULL CHECK(done IN (0,1)), reminder_minutes INTEGER,
                PRIMARY KEY(user_id,id)
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, role TEXT NOT NULL, message TEXT NOT NULL,
                PRIMARY KEY(user_id,position)
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS account_tokens (
                token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL CHECK(purpose IN ('verify','reset')),
                email TEXT NOT NULL, expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS model_configs (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                model_name TEXT NOT NULL, api_key_ciphertext BLOB NOT NULL,
                updated_at INTEGER NOT NULL DEFAULT (unixepoch())
            );
            CREATE TABLE IF NOT EXISTS rate_limits (
                key TEXT PRIMARY KEY, started_at INTEGER NOT NULL, hits INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY, user_id INTEGER NOT NULL);
            PRAGMA user_version=3;
        """)
        user_columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
        if "role" not in user_columns:
            db.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'student' CHECK(role IN ('student','teacher'))")
        event_columns = {r[1] for r in db.execute("PRAGMA table_info(events)")}
        if "reminder_minutes" not in event_columns:
            db.execute("ALTER TABLE events ADD COLUMN reminder_minutes INTEGER")
        if "notes" not in event_columns:
            db.execute("ALTER TABLE events ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
        # Add reminder defaults to old account preference blobs during migration.
        for row in db.execute("SELECT user_id, preferences_json FROM app_settings").fetchall():
            prefs = json.loads(row["preferences_json"])
            prefs.setdefault("reminders_enabled", False)
            prefs.setdefault("reminder_lead", 10)
            db.execute("UPDATE app_settings SET preferences_json=? WHERE user_id=?",
                       (json.dumps(prefs, ensure_ascii=False), row["user_id"]))
        if os.getenv('LOCAL_TEST_ONLY') == 'true':
            local_compat.record(db)
        db.commit()


def insert_empty_state(db, user_id):
    s = default_state()
    db.execute("INSERT INTO app_settings(user_id,profile_json,semester_json,preferences_json) VALUES (?,?,?,?)",
               (user_id, *(json.dumps(s[k], ensure_ascii=False) for k in ("profile", "semester", "preferences"))))


def read_state(user_id):
    with closing(connect()) as db:
        db.execute("BEGIN")
        return read_state_in_transaction(db, user_id)


def read_state_in_transaction(db, user_id):
    row = db.execute("SELECT * FROM app_settings WHERE user_id=?", (user_id,)).fetchone()
    if row is None:
        raise ValueError("账号数据不存在")
    result = {k: json.loads(row[c]) for k,c in (
        ("profile","profile_json"),("semester","semester_json"),("preferences","preferences_json"))}
    result.update(draft=json.loads(row["draft_json"]) if row["draft_json"] else None, revision=row["revision"])
    result["courses"] = [dict(r) for r in db.execute(
        'SELECT id,name,teacher,room,day,start_time AS start,end_time AS end,week_from AS "from",week_to AS "to",parity FROM courses WHERE user_id=? ORDER BY day,start_time', (user_id,))]
    result["events"] = [{**{k:v for k,v in dict(r).items() if k not in ("reminder_minutes","notes")},
                          **({"notes":r['notes']} if r['notes'] else {}),
                          **({"reminder":r["reminder_minutes"]} if r["reminder_minutes"] is not None else {}),
                          "done":bool(r["done"])} for r in db.execute(
        'SELECT id,name,event_date AS date,start_time AS start,end_time AS end,type,done,reminder_minutes,notes FROM events WHERE user_id=? ORDER BY event_date,start_time', (user_id,))]
    result["messages"] = [dict(r) for r in db.execute(
        'SELECT role,message AS text FROM chat_messages WHERE user_id=? ORDER BY position', (user_id,))]
    return result


def write_state(data, user_id):
    with closing(connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        return write_state_in_transaction(data,user_id,db)


def write_state_in_transaction(data,user_id,db):
    """Caller owns BEGIN IMMEDIATE; imports and semester switches commit atomically."""
    state = validate_state(data)
    revision = integer(data.get("revision"), "数据版本", 0, 2**53-2)
    current = db.execute('SELECT revision FROM app_settings WHERE user_id=?', (user_id,)).fetchone()
    if current is None or current['revision'] != revision:
        raise StaleStateError
    previous_events = [dict(row) for row in db.execute(
        'SELECT id,event_date AS date,start_time AS start,end_time AS end,done FROM events WHERE user_id=?', (user_id,))]
    import semesters
    others=semesters.other_terms(db,user_id)
    validate_event_changes(state, previous_events, others)
    updated = db.execute("UPDATE app_settings SET profile_json=?,semester_json=?,preferences_json=?,draft_json=?,revision=revision+1 WHERE user_id=? AND revision=?",
        (*(json.dumps(state[k], ensure_ascii=False) for k in ("profile","semester","preferences")),
         json.dumps(state["draft"], ensure_ascii=False) if state["draft"] else None, user_id, revision))
    if updated.rowcount != 1:
        raise StaleStateError
    for table in ("courses", "events", "chat_messages"):
        db.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
    db.executemany("INSERT INTO courses VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (user_id, *(c[k] for k in ("id","name","teacher","room","day","start","end","from","to","parity"))) for c in state["courses"]])
    db.executemany("INSERT INTO events(user_id,id,name,event_date,start_time,end_time,type,done,reminder_minutes,notes) VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (user_id, *(e[k] for k in ("id","name","date","start","end","type")), int(e["done"]), e.get("reminder"),e.get('notes','')) for e in state["events"]])
    db.executemany("INSERT INTO chat_messages VALUES (?,?,?,?)", [
        (user_id, i, m["role"], m["text"]) for i,m in enumerate(state["messages"])])
    semesters.sync_current(db,user_id,state)
    return {**state, "revision": revision + 1}


def read_legacy_state():
    """Only the offline owner-setup command may read unassigned legacy records."""
    with closing(connect()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_app_settings'").fetchone():
            return None
        row = db.execute("SELECT * FROM legacy_app_settings WHERE id=1").fetchone()
        result = {k: json.loads(row[c]) for k,c in (
            ("profile","profile_json"),("semester","semester_json"),("preferences","preferences_json"))}
        result.update(draft=json.loads(row["draft_json"]) if row["draft_json"] else None, revision=0)
        result["courses"] = [dict(r) for r in db.execute('SELECT id,name,teacher,room,day,start_time AS start,end_time AS end,week_from AS "from",week_to AS "to",parity FROM legacy_courses')]
        result["events"] = [{**dict(r), "done": bool(r["done"])} for r in db.execute('SELECT id,name,event_date AS date,start_time AS start,end_time AS end,type,done FROM legacy_events')]
        result["messages"] = [dict(r) for r in db.execute('SELECT role,message AS text FROM legacy_chat_messages ORDER BY position')]
        return result
