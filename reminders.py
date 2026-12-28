"""Account-owned, local SQLite reminder inbox. No background worker or network calls."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
import uuid

import storage
from attachments import FileError
from validation import integer


def clock():
    return datetime.now().astimezone()


def initialize():
    if os.getenv('STORAGE_BACKEND', 'sqlite') != 'sqlite':
        return
    with closing(storage.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS reminder_inbox (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            event_id TEXT NOT NULL, occurrence TEXT NOT NULL,
            signature TEXT NOT NULL, due_at REAL NOT NULL, snoozed_until REAL,
            status TEXT NOT NULL CHECK(status IN ('pending','shown','snoozed','ignored')),
            version INTEGER NOT NULL DEFAULT 0, shown_at REAL,
            PRIMARY KEY(user_id,event_id))''')


def _local_time(event):
    # Naive calendar values belong to the server computer's OS local timezone.
    # astimezone() applies the computer's rules for the event's calendar date.
    return datetime.fromisoformat(event['date']+'T'+event['start']).astimezone()


def _connect():
    if os.getenv('STORAGE_BACKEND', 'sqlite') != 'sqlite':
        raise FileError('此提醒版本只支持本机 SQLite 测试入口', 503)
    return storage.connect()


def _sync(db, user_id):
    prefs_row = db.execute('SELECT preferences_json FROM app_settings WHERE user_id=?', (user_id,)).fetchone()
    if not prefs_row:
        raise FileError('账号资料不存在', 404)
    prefs = json.loads(prefs_row['preferences_json'])
    events = [dict(row) for row in db.execute('''SELECT id,name,event_date AS date,
        start_time AS start,end_time AS end,done,reminder_minutes AS reminder
        FROM events WHERE user_id=? ORDER BY event_date,start_time,id''', (user_id,))]
    old = {row['event_id']: dict(row) for row in db.execute(
        'SELECT * FROM reminder_inbox WHERE user_id=?', (user_id,))}
    valid = set()
    for event in events:
        # None means explicitly off. Never turn it into a default reminder.
        if event['done'] or event['reminder'] is None:
            continue
        valid.add(event['id'])
        due = _local_time(event).timestamp() - event['reminder'] * 60
        signature = json.dumps([event['date'],event['start'],event['reminder'],due], separators=(',', ':'))
        previous = old.get(event['id'])
        if previous and previous['signature'] == signature:
            continue
        db.execute('DELETE FROM reminder_inbox WHERE user_id=? AND event_id=?', (user_id,event['id']))
        db.execute('''INSERT INTO reminder_inbox
            (user_id,event_id,occurrence,signature,due_at,status) VALUES (?,?,?,?,?,'pending')''',
            (user_id,event['id'],uuid.uuid4().hex,signature,due))
    for event_id in old.keys() - valid:
        db.execute('DELETE FROM reminder_inbox WHERE user_id=? AND event_id=?', (user_id,event_id))
    return prefs, events


def _snapshot(db, user_id, prefs, events, now):
    rows = {row['event_id']: dict(row) for row in db.execute(
        'SELECT * FROM reminder_inbox WHERE user_id=?', (user_id,))}
    today, upcoming, missed = [], [], []
    for event in events:
        if event['done']:
            continue
        entry = rows.get(event['id'])
        item = {key:event[key] for key in ('id','name','date','start','end','reminder')}
        item.update(status=entry['status'] if entry else 'off', occurrence=entry['occurrence'] if entry else None,
                    version=entry['version'] if entry else None,
                    due_at=entry['due_at'] if entry else None,
                    snoozed_until=entry['snoozed_until'] if entry else None)
        start = _local_time(event).timestamp()
        due = (entry['snoozed_until'] or entry['due_at']) if entry else None
        item['effective_due_at'] = due
        item['due_local'] = datetime.fromtimestamp(due).astimezone().isoformat() if due is not None else None
        if event['date'] == now.date().isoformat():
            today.append(item)
        if now.timestamp() < start <= now.timestamp()+3600:
            upcoming.append(item)
        if entry and entry['status'] != 'ignored' and due <= now.timestamp():
            missed.append(item)
    return {'user_id':user_id, 'now':now.isoformat(), 'today_date':now.date().isoformat(),
            'timezone':f'本机时区 {now.tzname()} (UTC{now.strftime("%z")})',
            'enabled':prefs.get('reminders_enabled', False),
            'desktop_enabled':prefs.get('reminder_desktop', False),
            'sound_enabled':prefs.get('reminder_sound', False),
            'today':today, 'upcoming':upcoming, 'missed':missed}


def inbox(user_id, claim=False):
    now = clock()
    with closing(_connect()) as db, db:
        # Serializes competing tabs and schedule writes. Delivery is at-most-once
        # for an occurrence, not a promise of OS notification delivery.
        db.execute('BEGIN IMMEDIATE')
        prefs, events = _sync(db,user_id)
        fresh = []
        if claim and prefs.get('reminders_enabled'):
            for row in db.execute('''SELECT * FROM reminder_inbox WHERE user_id=?
                AND status IN ('pending','snoozed') AND COALESCE(snoozed_until,due_at)<=?
                ORDER BY COALESCE(snoozed_until,due_at),event_id''', (user_id,now.timestamp())).fetchall():
                db.execute("UPDATE reminder_inbox SET status='shown',shown_at=?,version=version+1 WHERE user_id=? AND event_id=?",
                           (now.timestamp(),user_id,row['event_id']))
                fresh.append(row['event_id'])
        result = _snapshot(db,user_id,prefs,events,now)
        result['delivered'] = fresh
        return result


def action(user_id, data):
    identifier = data.get('event_id')
    if not isinstance(identifier,str) or not 1 <= len(identifier) <= 100:
        raise FileError('日程编号无效')
    operation = data.get('action')
    if operation not in ('snooze','ignore','done'):
        raise FileError('提醒操作无效')
    version = integer(data.get('version'), '提醒版本', 0, 2**53-2)
    now = clock()
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _sync(db,user_id)
        row = db.execute('SELECT * FROM reminder_inbox WHERE user_id=? AND event_id=?', (user_id,identifier)).fetchone()
        # Today's no-reminder events can also be completed, using an explicit off token.
        off = data.get('occurrence') == 'off' and operation == 'done'
        if off:
            event=db.execute('SELECT done,reminder_minutes FROM events WHERE user_id=? AND id=?',(user_id,identifier)).fetchone()
            if not event or event['done'] or event['reminder_minutes'] is not None:
                raise FileError('日程已变化，请刷新提醒列表',409)
        elif not row or row['occurrence'] != data.get('occurrence'):
            raise FileError('提醒不存在、已取消或无权访问',404)
        elif row['version'] != version:
            raise FileError('其他页面已处理此提醒，请刷新后再操作',409)
        if operation == 'snooze':
            minutes = integer(data.get('minutes'), '稍后提醒分钟数', 1, 1440)
            if row['status']=='ignored':
                raise FileError('此提醒已忽略；修改日程提醒设置后可重新启用',409)
            db.execute("UPDATE reminder_inbox SET status='snoozed',snoozed_until=?,version=version+1 WHERE user_id=? AND event_id=?",
                       (now.timestamp()+minutes*60,user_id,identifier))
        elif operation == 'ignore':
            db.execute("UPDATE reminder_inbox SET status='ignored',snoozed_until=NULL,version=version+1 WHERE user_id=? AND event_id=?",(user_id,identifier))
        else:
            db.execute('UPDATE events SET done=1 WHERE user_id=? AND id=?',(user_id,identifier))
            db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(user_id,))
            db.execute('DELETE FROM reminder_inbox WHERE user_id=? AND event_id=?',(user_id,identifier))
    return {'ok':True, 'inbox':inbox(user_id), 'state':storage.read_state(user_id) if operation=='done' else None}


def settings(user_id, data):
    allowed = {'desktop_enabled':'reminder_desktop','sound_enabled':'reminder_sound'}
    if not data or set(data)-set(allowed) or any(not isinstance(v,bool) for v in data.values()):
        raise FileError('提醒偏好格式无效')
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT preferences_json FROM app_settings WHERE user_id=?',(user_id,)).fetchone()
        if not row:
            raise FileError('账号不存在',404)
        prefs=json.loads(row['preferences_json'])
        for key,value in data.items():
            prefs[allowed[key]]=value
        db.execute('UPDATE app_settings SET preferences_json=?,revision=revision+1 WHERE user_id=?',
                   (json.dumps(prefs,ensure_ascii=False),user_id))
    return {'ok':True,'state':storage.read_state(user_id), 'inbox':inbox(user_id)}
