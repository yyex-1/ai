"""Reject newer local database formats before initialization can change them."""
SCHEMA_VERSION = 3
LOCAL_RELEASE_VERSION = 2


def check(db):
    if db.execute('PRAGMA user_version').fetchone()[0] > SCHEMA_VERSION:
        raise ValueError('数据库来自较新版本，已停止。请使用匹配的新代码，或将更新前备份恢复到新目录；不能强行降级。')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='local_release_contract'").fetchone():
        row = db.execute('SELECT version FROM local_release_contract WHERE id=1').fetchone()
        if row and row[0] > LOCAL_RELEASE_VERSION:
            raise ValueError('本地数据格式比代码新，已停止；请恢复匹配的代码和备份。')


def record(db):
    db.execute('CREATE TABLE IF NOT EXISTS local_release_contract(id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL)')
    db.execute('INSERT INTO local_release_contract VALUES(1,?) ON CONFLICT(id) DO UPDATE SET version=MAX(version,excluded.version)', (LOCAL_RELEASE_VERSION,))
