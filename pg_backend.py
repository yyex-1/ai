"""Explicit PostgreSQL backend for a separate synthetic application schema.

Small compatibility boundary for the application's existing parameterized SQL.
Never opens SQLite. Mutating transactions share one schema-scoped advisory lock
so state revisions, CSV batches, quota reservations and backups stay consistent.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import psycopg
from psycopg import sql
from psycopg.rows import dict_row


class BackendUnavailable(RuntimeError):
    pass


def schema_name():
    name = os.getenv('PG_SCHEMA', '')
    if os.getenv('DATA_SCOPE') != 'synthetic' or not re.fullmatch(r'xuexu_synthetic_[a-z0-9_]{1,36}', name):
        raise BackendUnavailable('云端当前只允许独立合成数据schema，未连接正式数据')
    return name


def raw_connection():
    name = schema_name()
    url = os.getenv('DATABASE_URL', '')
    parsed = urlsplit(url)
    if parsed.scheme not in ('postgres', 'postgresql') or not (
            (parsed.hostname or '').endswith('.supabase.co') or (parsed.hostname or '').endswith('.pooler.supabase.com')):
        raise BackendUnavailable('缺少有效的合成 PostgreSQL 配置，不会回退到 SQLite')
    ca = Path(os.getenv('DATABASE_SSLROOTCERT', Path(__file__).with_name('supabase-root.crt')))
    if not ca.is_file():
        raise BackendUnavailable('缺少 PostgreSQL TLS 根证书')
    conn = None
    try:
        conn = psycopg.connect(url, sslmode='verify-full', sslrootcert=str(ca),
                               connect_timeout=10, prepare_threshold=None, autocommit=True, row_factory=dict_row)
        with conn.pipeline():
            conn.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(name)))
            conn.execute("SET statement_timeout TO '30000ms'")
            conn.execute("SET lock_timeout TO '20000ms'")
        return conn
    except psycopg.Error:
        if conn is not None:conn.close()
        raise BackendUnavailable('云端数据库暂不可用；本次未确认保存，请刷新核对') from None


def write_lock_id():
    return int.from_bytes(hashlib.sha256(schema_name().encode()).digest()[:8], 'big', signed=True)


class Row(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class Cursor:
    def __init__(self, cursor, inserted_id=None):
        self.cursor = cursor
        self.lastrowid = inserted_id

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return Row(row) if row is not None else None

    def fetchall(self):
        return [Row(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


def translate(query):
    # A deliberately narrow set of DDL differences, only for application SQL.
    query = re.sub(r'INTEGER PRIMARY KEY AUTOINCREMENT', 'BIGSERIAL PRIMARY KEY', query, flags=re.I)
    query = re.sub(r'\bINTEGER\b', 'BIGINT', query, flags=re.I)
    query = re.sub(r'\bBLOB\b', 'BYTEA', query, flags=re.I)
    query = re.sub(r'\s+COLLATE NOCASE', '', query, flags=re.I)
    query = query.replace('(unixepoch())', '(extract(epoch from now())::bigint)')
    # Preserve '?' in string/quoted identifiers. Escape literal '%' for libpq.
    query = query.replace('%', '%%')
    return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\?",
                  lambda match: '%s' if match[0] == '?' else match[0], query)


class Connection:
    def __init__(self):
        self.raw = raw_connection()
        self.transaction_open = False
        self.depth = 0

    def begin(self, write=False):
        if not self.transaction_open:
            self.raw.execute('BEGIN' if write else 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
            self.transaction_open = True
            if write:
                self.raw.execute('SELECT pg_advisory_xact_lock(%s)', (write_lock_id(),))

    def execute(self, query, params=()):
        normalized = query.strip().rstrip(';').upper()
        try:
            if normalized in ('BEGIN', 'BEGIN IMMEDIATE'):
                self.begin(write=normalized == 'BEGIN IMMEDIATE')
                return Cursor(self.raw.cursor())
            if 'sqlite_master' in query:
                # Only known table-existence checks are supported; never introspect public.
                name = re.search(r"name\s*=\s*'([a-z_]+)'", query)
                if name:
                    return Cursor(self.raw.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=%s AND table_name=%s', (schema_name(), name[1])))
                raise BackendUnavailable('不支持的旧数据库目录查询')
            statement = translate(query)
            inserting_user = bool(re.match(r'\s*INSERT INTO users\s*\(', query, re.I)) and 'RETURNING' not in query.upper()
            if inserting_user:
                statement += ' RETURNING id'
            cur = self.raw.execute(statement, tuple(params))
            identifier = cur.fetchone()['id'] if inserting_user else None
            return Cursor(cur, identifier)
        except psycopg.IntegrityError:
            raise sqlite3.IntegrityError('云端记录约束冲突') from None
        except psycopg.Error:
            raise BackendUnavailable('云端数据操作未确认成功，请刷新核对后重试') from None

    def executemany(self, query, rows):
        try:
            self.raw.cursor().executemany(translate(query), rows)
        except psycopg.IntegrityError:
            raise sqlite3.IntegrityError('云端记录约束冲突') from None
        except psycopg.Error:
            raise BackendUnavailable('云端批量保存未确认成功，请刷新核对') from None

    def executescript(self, script):
        with self:
            try:
                with self.raw.pipeline():
                    for statement in script.split(';'):
                        if statement.strip():
                            self.raw.execute(translate(statement), ())
            except psycopg.Error:
                raise BackendUnavailable('云端结构初始化失败，不会切换到本地数据库') from None

    def commit(self):
        if self.transaction_open:
            try:
                self.raw.execute('COMMIT')
            except psycopg.Error:
                self.raw.close()
                raise BackendUnavailable('数据库提交结果尚未确认，请刷新核对；不要直接重复操作') from None
            finally:
                self.transaction_open = False

    def rollback(self):
        if self.transaction_open:
            try:
                if not self.raw.closed:
                    self.raw.execute('ROLLBACK')
            except psycopg.Error:
                self.raw.close()
            finally:
                self.transaction_open = False

    def close(self):
        try:
            self.rollback()
        finally:
            self.raw.close()

    def __enter__(self):
        self.begin(write=True)
        self.depth += 1
        return self

    def __exit__(self, kind, value, traceback):
        self.depth -= 1
        if kind:
            self.rollback()
        elif not self.depth:
            self.commit()


def initialize():
    name = schema_name()
    conn = raw_connection()
    try:
        conn.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(name)))
        conn.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM PUBLIC, anon, authenticated').format(sql.Identifier(name)))
        conn.execute(sql.SQL('ALTER DEFAULT PRIVILEGES IN SCHEMA {} REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated').format(sql.Identifier(name)))
        conn.execute(sql.SQL('ALTER DEFAULT PRIVILEGES IN SCHEMA {} REVOKE ALL ON SEQUENCES FROM PUBLIC, anon, authenticated').format(sql.Identifier(name)))
    finally:
        conn.close()
    from contextlib import closing
    with closing(Connection()) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT NOT NULL UNIQUE,
          email TEXT UNIQUE,email_verified INTEGER NOT NULL DEFAULT 0,password_hash TEXT NOT NULL,
          created_at INTEGER NOT NULL,role TEXT NOT NULL DEFAULT 'student' CHECK(role IN ('student','teacher')));
        CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower ON users(lower(username));
        CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower ON users(lower(email));
        CREATE TABLE IF NOT EXISTS app_settings(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
          profile_json TEXT NOT NULL,semester_json TEXT NOT NULL,preferences_json TEXT NOT NULL,draft_json TEXT,revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS courses(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,id TEXT NOT NULL,
          name TEXT NOT NULL,teacher TEXT NOT NULL,room TEXT NOT NULL,day INTEGER NOT NULL,start_time TEXT NOT NULL,end_time TEXT NOT NULL,
          week_from INTEGER NOT NULL,week_to INTEGER NOT NULL,parity TEXT NOT NULL,PRIMARY KEY(user_id,id));
        CREATE TABLE IF NOT EXISTS events(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,id TEXT NOT NULL,
          name TEXT NOT NULL,event_date TEXT NOT NULL,start_time TEXT NOT NULL,end_time TEXT NOT NULL,type TEXT NOT NULL,
          done INTEGER NOT NULL CHECK(done IN (0,1)),reminder_minutes INTEGER,PRIMARY KEY(user_id,id));
        CREATE TABLE IF NOT EXISTS chat_messages(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          position INTEGER NOT NULL,role TEXT NOT NULL,message TEXT NOT NULL,PRIMARY KEY(user_id,position));
        CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          csrf_token TEXT NOT NULL,expires_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS account_tokens(token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          purpose TEXT NOT NULL CHECK(purpose IN ('verify','reset')),email TEXT NOT NULL,expires_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS model_configs(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
          model_name TEXT NOT NULL,api_key_ciphertext BLOB NOT NULL,updated_at INTEGER NOT NULL DEFAULT (unixepoch()));
        CREATE TABLE IF NOT EXISTS rate_limits(key TEXT PRIMARY KEY,started_at INTEGER NOT NULL,hits INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY,user_id INTEGER NOT NULL);
        ALTER TABLE events ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';
        ''')


def lock_down():
    """Run after all application tables are initialized, never touches public."""
    conn = raw_connection()
    try:
        rows = conn.execute('SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=%s', (schema_name(),)).fetchall()
        with conn.pipeline():
            for row in rows:
                table = sql.Identifier(schema_name(), row['tablename'])
                conn.execute(sql.SQL('ALTER TABLE {} ENABLE ROW LEVEL SECURITY').format(table))
                conn.execute(sql.SQL('REVOKE ALL ON TABLE {} FROM PUBLIC, anon, authenticated').format(table))
    finally:
        conn.close()
