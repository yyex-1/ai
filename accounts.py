"""Passwords, persistent opaque sessions, single-use email tokens and throttling."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import threading
from contextlib import closing

import storage
import config

_password_slots = threading.BoundedSemaphore(2)


def derive(password, salt):
    # Bound expensive hashing memory, but let a small class login burst queue.
    if not _password_slots.acquire(timeout=8):
        raise AccountError("登录请求较多，请稍后重试",429)
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=256*1024*1024)
    finally:
        _password_slots.release()


class AccountError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def validate_password(password):
    if not isinstance(password, str) or not 15 <= len(password) <= 128:
        raise AccountError("密码须为 15—128 个字符，可以使用长句或多个单词")
    return password


def hash_password(password):
    password = validate_password(password)
    salt = secrets.token_bytes(16)
    derived = derive(password,salt)
    return f"scrypt${salt.hex()}${derived.hex()}"


def check_password(password, encoded):
    if not isinstance(password, str) or len(password) > 128:
        return False
    _,salt,expected = encoded.split("$")
    actual = derive(password,bytes.fromhex(salt))
    return hmac.compare_digest(actual.hex(), expected)


def normalize_email(email):
    if not isinstance(email, str):
        raise AccountError("请输入有效邮箱")
    email = email.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", email):
        raise AccountError("请输入有效邮箱")
    return email


def create_user(username, password, email=None, role="student"):
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{3,30}", username):
        raise AccountError("用户名须为 3—30 位字母、数字或下划线")
    username = username.lower()
    email = normalize_email(email) if email is not None else None
    if role not in ("student", "teacher"):
        raise AccountError("请选择学生或老师身份")
    encoded = hash_password(password)
    try:
        with closing(storage.connect()) as db, db:
            result = db.execute("INSERT INTO users(username,email,password_hash,created_at,role) VALUES (?,?,?,?,?)",
                                (username,email,encoded,int(time.time()),role))
            user_id = result.lastrowid
            storage.insert_empty_state(db, user_id)
    except sqlite3.IntegrityError as exc:
        label = '用户名或邮箱' if config.email_auth_enabled() else '用户名'
        raise AccountError(f"{label}不可用，请更换后重试", 409) from exc
    return user_id


def public_user(user_id):
    with closing(storage.connect()) as db:
        r = db.execute("SELECT id,username,email,email_verified,role FROM users WHERE id=?", (user_id,)).fetchone()
        if r is None:
            raise AccountError("请先登录", 401)
        return {**dict(r), "email_verified": bool(r["email_verified"])}


def authenticate(identifier, password):
    message = '用户名、邮箱或密码不正确' if config.email_auth_enabled() else '用户名或密码不正确'
    if not isinstance(identifier, str):
        raise AccountError(message, 401)
    with closing(storage.connect()) as db:
        if config.email_auth_enabled():
            user = db.execute("SELECT * FROM users WHERE username=? OR email=?", (identifier.strip().lower(),)*2).fetchone()
        else:
            user = db.execute("SELECT * FROM users WHERE username=?", (identifier.strip().lower(),)).fetchone()
    # Perform the same expensive operation even if the account does not exist.
    dummy = "scrypt$" + "00"*16 + "$" + "00"*64
    valid = check_password(password, user["password_hash"] if user else dummy)
    if not user or not valid:
        raise AccountError(message, 401)
    return user["id"]


def new_session(user_id):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(storage.connect()) as db, db:
        db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (digest(token), user_id, csrf, now+7*86400))
    return token, csrf


def session_for(token):
    if not token or len(token) > 100:
        raise AccountError("请先登录", 401)
    with closing(storage.connect()) as db:
        row = db.execute("SELECT user_id,csrf_token FROM sessions WHERE token_hash=? AND expires_at>?",
                         (digest(token),int(time.time()))).fetchone()
    if row is None:
        raise AccountError("登录已过期，请重新登录", 401)
    return dict(row)


def revoke_session(token):
    with closing(storage.connect()) as db, db:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token or ""),))


def throttle(key, maximum=10, window=600):
    now = int(time.time())
    key = digest(key)
    with closing(storage.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("DELETE FROM rate_limits WHERE started_at<?", (now-86400,))
        db.execute("INSERT INTO rate_limits VALUES (?,?,1) ON CONFLICT(key) DO UPDATE SET hits=CASE WHEN rate_limits.started_at<=? THEN 1 ELSE rate_limits.hits+1 END, started_at=CASE WHEN rate_limits.started_at<=? THEN ? ELSE rate_limits.started_at END",
                   (key,now,now-window,now-window,now))
        count = db.execute("SELECT hits FROM rate_limits WHERE key=?", (key,)).fetchone()[0]
    if count > maximum:
        raise AccountError("操作过于频繁，请稍后再试", 429)


def make_email_token(user_id, purpose, email, replace=True):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(storage.connect()) as db, db:
        db.execute('DELETE FROM account_tokens WHERE expires_at<=?', (now,))
        if replace:
            db.execute('DELETE FROM account_tokens WHERE user_id=? AND purpose=?', (user_id,purpose))
        db.execute("INSERT INTO account_tokens VALUES (?,?,?,?,?)", (digest(token),user_id,purpose,email,now+(1800 if purpose=='reset' else 86400)))
    return token


def consume_email_token(token, purpose, password=None):
    if not isinstance(token, str) or len(token)>100:
        raise AccountError("链接无效或已过期")
    encoded = hash_password(password) if purpose=="reset" else None
    with closing(storage.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT t.*, u.email AS current_email FROM account_tokens t JOIN users u ON u.id=t.user_id WHERE token_hash=? AND purpose=? AND expires_at>?",
                         (digest(token),purpose,int(time.time()))).fetchone()
        if not row or (purpose=="reset" and row["email"] != row["current_email"]):
            raise AccountError("链接无效或已过期，请重新申请")
        if purpose=="reset":
            db.execute("UPDATE users SET password_hash=? WHERE id=?", (encoded,row["user_id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (row["user_id"],))
        else:
            # The new address is assigned only after its owner verifies it.
            try:
                db.execute("UPDATE users SET email=?,email_verified=1 WHERE id=?", (row["email"],row["user_id"]))
            except sqlite3.IntegrityError as exc:
                raise AccountError("邮箱已被其他账号使用") from exc
        db.execute("DELETE FROM account_tokens WHERE user_id=?", (row["user_id"],))


def change_password(user_id, current, new):
    with closing(storage.connect()) as db:
        row = db.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
    if not check_password(current,row["password_hash"]):
        raise AccountError("当前密码不正确", 401)
    encoded = hash_password(new)
    with closing(storage.connect()) as db, db:
        changed=db.execute("UPDATE users SET password_hash=? WHERE id=? AND password_hash=?", (encoded,user_id,row["password_hash"]))
        if changed.rowcount != 1:
            raise AccountError("密码已发生变化，请重新登录后操作",403)
        db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.execute("DELETE FROM account_tokens WHERE user_id=?", (user_id,))
