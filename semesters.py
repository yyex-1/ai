"""Account-owned semester archives; the existing state remains the current term."""
from contextlib import closing
import json
import uuid

import storage
from validation import default_state,validate_state,integer
from attachments import FileError


def initialize():
    with closing(storage.connect()) as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS user_semesters (
                id TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                semester_json TEXT NOT NULL,courses_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS semesters_owner ON user_semesters(user_id);
            CREATE TABLE IF NOT EXISTS current_semesters (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                semester_id TEXT NOT NULL REFERENCES user_semesters(id)
            );
        ''')


def enabled(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='user_semesters'").fetchone() is not None


def current_id(db,user_id):
    if not enabled(db):
        return None
    row=db.execute('SELECT semester_id FROM current_semesters WHERE user_id=?',(user_id,)).fetchone()
    return row[0] if row else None


def sync_current(db,user_id,state):
    if not enabled(db):
        return
    identifier=current_id(db,user_id)
    fields=(json.dumps(state['semester'],ensure_ascii=False),json.dumps(state['courses'],ensure_ascii=False))
    if identifier is None:
        identifier=uuid.uuid4().hex
        db.execute('INSERT INTO user_semesters VALUES (?,?,?,?)',(identifier,user_id,*fields))
        db.execute('INSERT INTO current_semesters VALUES (?,?)',(user_id,identifier))
    else:
        db.execute('UPDATE user_semesters SET semester_json=?,courses_json=? WHERE id=? AND user_id=?',(*fields,identifier,user_id))


def decode(row):
    return {'id':row['id'],'semester':json.loads(row['semester_json']),'courses':json.loads(row['courses_json'])}


def get(db,user_id,identifier):
    row=db.execute('SELECT * FROM user_semesters WHERE id=? AND user_id=?',(identifier,user_id)).fetchone()
    if not row:
        raise FileError('学期不存在或无权访问',404)
    return decode(row)


def check_revision(db,user_id,revision):
    integer(revision,'数据版本',0,2**53-2)
    actual=db.execute('SELECT revision FROM app_settings WHERE user_id=?',(user_id,)).fetchone()
    if not actual or actual[0]!=revision:
        raise storage.StaleStateError


def list_terms(user_id):
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        state=storage.read_state(user_id)
        sync_current(db,user_id,state)
        active=current_id(db,user_id)
        rows=db.execute('SELECT * FROM user_semesters WHERE user_id=? ORDER BY id',(user_id,)).fetchall()
    return {'current_id':active,'revision':state['revision'],'semesters':[decode(row) for row in rows]}


def other_terms(db,user_id):
    if not enabled(db):
        return []
    active=current_id(db,user_id)
    return [decode(row) for row in db.execute('SELECT * FROM user_semesters WHERE user_id=? AND id<>?',(user_id,active or ''))]


def validate_term(semester,courses):
    state=default_state()
    state.update(semester=semester,courses=courses)
    valid=validate_state(state)
    if not valid['semester']['name'] or not valid['semester']['start']:
        raise ValueError('请填写学期名称和第一教学周周一日期')
    return valid['semester'],valid['courses']


def create(user_id,data):
    term,_=validate_term(data.get('semester'),[])
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        check_revision(db,user_id,data.get('revision'))
        sync_current(db,user_id,storage.read_state(user_id))
        identifier=uuid.uuid4().hex
        db.execute('INSERT INTO user_semesters VALUES (?,?,?,?)',(identifier,user_id,json.dumps(term,ensure_ascii=False),'[]'))
        db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(user_id,))
    return {'ok':True,'id':identifier,'state':storage.read_state(user_id)}


def select(user_id,identifier,data):
    if data.get('confirm') is not True:
        raise ValueError('切换学期需要明确确认')
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        check_revision(db,user_id,data.get('revision'))
        state=storage.read_state(user_id)
        sync_current(db,user_id,state)
        target=get(db,user_id,identifier)
        if current_id(db,user_id)==identifier:
            return {'ok':True,'state':state}
        state.update(semester=target['semester'],courses=target['courses'])
        db.execute('UPDATE current_semesters SET semester_id=? WHERE user_id=?',(identifier,user_id))
        saved=storage.write_state_in_transaction(state,user_id,db)
    return {'ok':True,'state':saved}


def edit(user_id,identifier,data):
    if data.get('confirm') is not True:
        raise ValueError('修改学期需要明确确认')
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        check_revision(db,user_id,data.get('revision'))
        target=get(db,user_id,identifier)
        term,courses=validate_term(data.get('semester'),target['courses'])
        if current_id(db,user_id)==identifier:
            state=storage.read_state(user_id)
            state['semester']=term
            saved=storage.write_state_in_transaction(state,user_id,db)
        else:
            db.execute('UPDATE user_semesters SET semester_json=? WHERE id=? AND user_id=?',(json.dumps(term,ensure_ascii=False),identifier,user_id))
            db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(user_id,))
            saved=None
    return {'ok':True,'state':saved or storage.read_state(user_id)}


def delete(user_id,identifier,data):
    if data.get('confirm') is not True:
        raise ValueError('删除学期及其课表需要明确确认')
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        check_revision(db,user_id,data.get('revision'))
        get(db,user_id,identifier)
        if current_id(db,user_id)==identifier:
            raise ValueError('不能删除当前学期，请先切换到其他学期')
        db.execute('DELETE FROM user_semesters WHERE id=? AND user_id=?',(identifier,user_id))
        db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(user_id,))
    return {'ok':True,'state':storage.read_state(user_id)}
