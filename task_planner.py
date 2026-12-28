"""Local rule-based task planning. Models never execute plans or access the DB.

Tasks describe work; each occurrence links to at most one ordinary calendar
event. Server-owned immutable previews are confirmed atomically with the same
state revision as the calendar. No existing event is automatically moved.
"""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
import copy
import json
import re
import uuid
import os

import storage
from validation import integer, time_value, text_value, validate_event_changes
from attachments import FileError

MAX_ITEMS = 370
ROLLING_DAYS = 28


def clock():
    return datetime.now().astimezone()


def uid(prefix):
    return prefix + uuid.uuid4().hex


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def initialize():
    if os.getenv('STORAGE_BACKEND', 'sqlite') != 'sqlite':
        return
    with closing(storage.connect()) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS work_tasks(
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(user_id,id));
        CREATE TABLE IF NOT EXISTS work_items(
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id TEXT NOT NULL, task_id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(user_id,id),
            FOREIGN KEY(user_id,task_id) REFERENCES work_tasks(user_id,id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS work_plans(
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
            created REAL NOT NULL, result TEXT, PRIMARY KEY(user_id,id));
        CREATE INDEX IF NOT EXISTS work_plans_user ON work_plans(user_id,status);
        """)


@contextmanager
def transaction():
    if os.getenv('STORAGE_BACKEND', 'sqlite') != 'sqlite':
        raise FileError('本轮任务排程只支持本地 SQLite，不自动连接云端', 503)
    with closing(storage.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        yield db


def _state(db, user):
    return storage.read_state_in_transaction(db, user)


def _records(db, user):
    tasks = [json.loads(r['payload']) for r in db.execute(
        'SELECT payload FROM work_tasks WHERE user_id=? ORDER BY id', (user,))]
    items = [json.loads(r['payload']) for r in db.execute(
        'SELECT payload FROM work_items WHERE user_id=? ORDER BY id', (user,))]
    return tasks, items


def _effective(items, state):
    events = {e['id']: e for e in state['events']}
    for item in items:
        if item.get('event_id'):
            e = events.get(item['event_id'])
            item['status'] = 'done' if e and e['done'] else 'scheduled' if e else 'cancelled'
            if e:
                item.update(title=e['name'],duration=_minute(e['end'])-_minute(e['start']),
                            reminder=e.get('reminder'))
                item['scheduled'] = {k:e[k] for k in ('date','start','end')}
    return items


def _minute(t):
    return int(t[:2])*60 + int(t[3:])


def _hhmm(m):
    if not 0 <= m < 1440:
        raise ValueError('时段不能跨过本地午夜')
    return f'{m//60:02d}:{m%60:02d}'


def _date(value, field='日期'):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError(field+'须为 YYYY-MM-DD')
    date.fromisoformat(value)
    return value


def normalize(data):
    title = text_value(data.get('title'), '任务名称', required=True, limit=100)
    start = _date(data.get('start_date'), '开始日期')
    end = _date(data['end_date'], '结束日期') if data.get('end_date') else None
    if end and end < start:
        raise ValueError('结束日期不能早于开始日期')
    kind = data.get('frequency', 'weekly')
    if kind not in ('daily','weekly','once'):
        raise ValueError('重复规则须为每天、每周或单次')
    weekdays = data.get('weekdays', [])
    if not isinstance(weekdays, list):
        raise ValueError('星期须为数组，1=周一，7=周日')
    weekdays = sorted({integer(x, '星期', 1, 7) for x in weekdays})
    if kind == 'weekly' and not weekdays:
        raise ValueError('每周重复请至少选择一个星期')
    count = data.get('count')
    if count in ('', None):
        count = None
    else:
        count = integer(count, '重复次数', 1, MAX_ITEMS)
    duration = integer(data.get('duration', 30), '每次时长', 5, 720)
    reminder = data.get('reminder', None)
    if reminder is not None:
        reminder = integer(reminder, '提前提醒分钟', 0, 10080)
    start_time = time_value(data['start_time'], '固定开始时间') if data.get('start_time') else None
    if start_time and _minute(start_time)+duration >= 1440:
        raise ValueError('任务不能跨本地午夜')
    deadline_time = time_value(data.get('deadline_time', '23:59'), '当次截止时间')
    deadline_date = _date(data['deadline_date'], '截止日期') if data.get('deadline_date') else None
    if deadline_date and (kind!='once' or deadline_date<start):
        raise ValueError('单独截止日期只用于单次任务，且不能早于开始日期')
    return dict(title=title, start_date=start, end_date=end, frequency=kind,
                weekdays=weekdays, count=count, duration=duration,
                priority=integer(data.get('priority', 3), '优先级', 1, 5),
                reminder=reminder, start_time=start_time, deadline_time=deadline_time,deadline_date=deadline_date,
                timezone='本机时区 '+clock().tzname()+clock().strftime(' UTC%z'))


def _dates(rule, after=None):
    start = date.fromisoformat(after or rule['start_date'])
    initial = date.fromisoformat(rule['start_date'])
    end = date.fromisoformat(rule['end_date']) if rule['end_date'] else None
    rolling = not end and not rule['count'] and rule['frequency'] != 'once'
    until = min(end or date.max, start+timedelta(days=ROLLING_DAYS-1)) if rolling else end
    if rule['frequency'] == 'once':
        return [initial.isoformat()], False, initial.isoformat()
    out = []
    # Even weekly count=370 completes within 2590 days. Explicit ranges are bounded.
    for offset in range(370*7+7):
        d = start+timedelta(days=offset)
        if until and d > until:
            break
        if rule['frequency']=='daily' or d.isoweekday() in rule['weekdays']:
            out.append(d.isoformat())
            if rule['count'] and len(out)>=rule['count']:
                break
            if len(out)>MAX_ITEMS:
                raise ValueError('日期范围超过370次，请缩短范围或使用无结束日期的28天滚动规则')
    else:
        raise ValueError('重复范围过大，请缩短日期范围')
    if not out:
        raise ValueError('所选范围内没有发生日期')
    return out, rolling, (until.isoformat() if rolling else out[-1])


def _new_items(task, dates):
    return [dict(id=uid('occ-'), task_id=task['id'], date=d,
                 title=task['title'], duration=task['duration'], priority=task['priority'],
                 deadline=(task.get('deadline_date') or d)+'T'+task['deadline_time'], start_time=task['start_time'],
                 reminder=task['reminder'], status='pending', event_id=None) for d in dates]


def _courses(state, others, day):
    target = date.fromisoformat(day)
    for term in [state, *others]:
        if not term['semester']['start']:
            continue
        week = (target-date.fromisoformat(term['semester']['start'])).days//7+1
        for c in term['courses']:
            if (c['day']==(target.weekday()+1)%7 and c['from']<=week<=c['to']
                and (c['parity']=='all' or week%2==(c['parity']=='odd'))):
                yield c


def _arrange(state, items, events, others, selected):
    now = clock()
    pref = state['preferences']
    failed = []
    changes = []
    active = [x for x in items if x['id'] in selected and x['status']=='pending']
    if len(active)>MAX_ITEMS:
        raise ValueError('单次排程最多370次，请选择较短的任务范围')
    for item in sorted(active, key=lambda x:(-x['priority'], x['deadline'], x['date'], x['id'])):
        reason = None
        first = max(date.fromisoformat(item['date']), now.date())
        last = date.fromisoformat(item['deadline'][:10])
        if last < now.date():
            reason = '已过截止日期，未自动延后'
        elif (last-first).days > 89:
            reason = '超出本次90天排程窗口，请临近后再次预览'
        elif item['duration'] > pref['session']:
            reason = '超过偏好的单次学习时长；请修改任务或学习偏好，本版不自动拆分'
        elif item.get('start_time') and item['duration']+_minute(item['start_time']) > _minute(item['deadline'][11:]):
            reason = '指定时间超过当次截止时间'
        candidate = None
        if not reason:
            for n in range((last-first).days+1):
                day = (first+timedelta(days=n)).isoformat()
                dayevents = [e for e in events if e['date']==day]
                total = sum(_minute(e['end'])-_minute(e['start']) for e in dayevents if e['type']=='study')
                if total+item['duration'] > pref['limit']*60:
                    continue
                low = _minute(pref['start'])
                high = _minute(pref['end'])
                if day==now.date().isoformat():
                    low = max(low, (now.hour*60+now.minute+5)//5*5)
                if day==last.isoformat():
                    high = min(high, _minute(item['deadline'][11:]))
                starts = [_minute(item['start_time'])] if item.get('start_time') else range((low+4)//5*5, high-item['duration']+1, 5)
                for minute in starts:
                    finish = minute+item['duration']
                    if minute<low or finish>high:
                        continue
                    occupied = False
                    for e in [*dayevents, *_courses(state, others, day)]:
                        rest = pref['rest'] if e.get('type')=='study' else 0
                        if minute<_minute(e['end'])+rest and _minute(e['start'])-rest<finish:
                            occupied = True
                            break
                    if not occupied:
                        candidate = dict(id=uid('work-'),name=item['title'],date=day,start=_hhmm(minute),
                                         end=_hhmm(finish),type='study',done=False)
                        if item.get('reminder') is not None:
                            candidate['reminder'] = item['reminder']
                        break
                if candidate:
                    break
        if candidate:
            events.append(candidate)
            item.update(event_id=candidate['id'],status='scheduled',
                        scheduled={k:candidate[k] for k in ('date','start','end')})
            changes.append(dict(kind='create', before=None, after=candidate,
                                reason='利用空闲时段；保留全部已有安排', item_id=item['id']))
        else:
            failed.append(dict(item_id=item['id'],title=item['title'],date=item['date'],
                               reason=reason or '截止前没有同时满足课程、已有日程、休息与学习偏好的空闲时间'))
    return changes, failed


def _others(db, user):
    import semesters
    return semesters.other_terms(db, user)


def _check_events(state, changes, others):
    new = copy.deepcopy(state)
    byid = {e['id']:e for e in new['events']}
    for c in changes:
        if c['before']:
            old = byid.get(c['before']['id'])
            if old != c['before']:
                raise FileError('原日程已变化，请重新生成预览', 409)
            del byid[c['before']['id']]
        if c['after']:
            byid[c['after']['id']] = c['after']
    new['events'] = list(byid.values())
    validate_event_changes(new, state['events'], others)
    return new


def _save_preview(db, user, state, before, after, changes, unscheduled, description, extra=None):
    _check_events(state, changes, _others(db,user))
    db.execute("UPDATE work_plans SET status='superseded' WHERE user_id=? AND status='pending'",(user,))
    identifier = uid('plan-')
    p = dict(id=identifier,status='pending',revision=state['revision'],
             description=description,timezone='本机时区 '+clock().tzname()+clock().strftime(' UTC%z'),
             before_tasks=before[0],before_items=before[1],after_tasks=after[0],after_items=after[1],
             changes=changes,unscheduled=unscheduled,kept=len(state['events'])-sum(c['before'] is not None for c in changes),
             expires=clock().timestamp()+1800,created=clock().isoformat(),**(extra or {}))
    db.execute('INSERT INTO work_plans(user_id,id,status,payload,created) VALUES(?,?,?,?,?)',
               (user,identifier,'pending',dump(p),clock().timestamp()))
    return _public(p)


def _public(p):
    # Never accept a browser-supplied plan body back for execution.
    return {k:v for k,v in p.items() if not k.startswith(('before_','after_'))}


def create_preview(user, data):
    rule = normalize(data)
    if rule['start_date'] < clock().date().isoformat():
        raise ValueError('新任务开始日期不能早于本机今天')
    dates, rolling, until = _dates(rule)
    strategy = data.get('strategy', 'tasks')
    if strategy not in ('tasks','schedule'):
        raise ValueError('请选择只保存任务或同时采用排程')
    with transaction() as db:
        state = _state(db,user)
        tasks, olditems = _records(db,user)
        items = _effective(copy.deepcopy(olditems),state)
        if any(all(t.get(k)==v for k,v in rule.items() if k!='timezone') and not t.get('stop_after') for t in tasks):
            raise ValueError('相同任务规则已存在，请查看现有任务；未重复创建')
        if len(tasks)>=100 or len(items)+len(dates)>10000:
            raise ValueError('本地任务数量达到保护上限，请缩小范围')
        task = dict(rule,id=uid('task-'),rolling=rolling,generated_until=until,status='active')
        added = _new_items(task, dates)
        items += added
        changes, failed = [], []
        if strategy=='schedule':
            changes, failed = _arrange(state,items,copy.deepcopy(state['events']),_others(db,user),{x['id'] for x in added})
        return _save_preview(db,user,state,(tasks,olditems),(tasks+[task],items),changes,failed,
            '创建重复任务' if rule['frequency']!='once' else '创建待完成任务',
            dict(rule=task,estimated_count=len(dates),dates=dates,strategy=strategy,
                 pending_count=sum(x['status']=='pending' for x in added),
                 impact='已有安排全部保留，不自动移动。未排入时间的任务仍保留为待完成。'))


def schedule_preview(user, data):
    with transaction() as db:
        state = _state(db,user)
        tasks, olditems = _records(db,user)
        items = _effective(copy.deepcopy(olditems),state)
        selected = data.get('item_ids')
        if selected is not None:
            if not isinstance(selected,list) or not selected or len(selected)>1000 or any(not isinstance(x,str) for x in selected):
                raise ValueError('请选择有效的任务次数')
            if set(selected)-{x['id'] for x in items}:
                raise FileError('任务不存在或无权访问',404)
        else:
            selected = [x['id'] for x in items if x['status']=='pending']
        changes, failed = _arrange(state,items,copy.deepcopy(state['events']),_others(db,user),set(selected))
        return _save_preview(db,user,state,(tasks,olditems),(tasks,items),changes,failed,'按偏好排程',
                             dict(impact='移动0条已有安排；不移动课程、锁定/普通日程、完成事项或过去日程。'))


def _event_changes(beforeevents, afterevents):
    a,b = {e['id']:e for e in beforeevents},{e['id']:e for e in afterevents}
    return [dict(kind='delete' if k not in b else 'create' if k not in a else 'update',
                 before=a.get(k),after=b.get(k),reason='用户选择的任务范围变更')
            for k in sorted(a.keys()|b.keys()) if a.get(k)!=b.get(k)]


def change_preview(user, data):
    task_id = text_value(data.get('task_id'),'任务编号',required=True,limit=100)
    action = data.get('action')
    scope = data.get('scope','one')
    if scope not in ('one','future'):
        raise ValueError('请选择仅本次或本次及以后')
    target_date = _date(data.get('occurrence_date'), '本次日期')
    if action not in ('update','delete','complete'):
        raise ValueError('变更类型无效')
    with transaction() as db:
        state = _state(db,user)
        tasks, olditems = _records(db,user)
        aftertasks = copy.deepcopy(tasks)
        task = next((t for t in aftertasks if t['id']==task_id),None)
        if not task:
            raise FileError('任务不存在或无权访问',404)
        items = _effective(copy.deepcopy(olditems),state)
        chosen = [x for x in items if x['task_id']==task_id and
                  (x['date']==target_date if scope=='one' else x['date']>=target_date)]
        if not chosen:
            raise FileError('所选范围没有任务',404)
        if any(x['status'] in ('done','cancelled') or
               (x.get('scheduled',{}).get('date',x['date'])+'T'+x.get('scheduled',{}).get('start','23:59')) <= clock().strftime('%Y-%m-%dT%H:%M')
               for x in chosen):
            raise FileError('范围包含完成、取消或过去的任务；请仅选择尚未发生的有效范围',409)
        events = copy.deepcopy(state['events'])
        strategy = data.get('strategy','tasks')
        if strategy not in ('tasks','schedule'):
            raise ValueError('变更选择无效')
        patch = data.get('patch',{})
        if not isinstance(patch,dict) or set(patch)-{'title','duration','priority','start_time','deadline_time','reminder'}:
            raise ValueError('只能修改任务标题、时长、优先级、固定时间、截止时间或提醒')
        if action=='update' and not patch:
            raise ValueError('请填写修改内容')
        # Future rule segment retains past occurrences and applies to later rolling extensions.
        if action=='update':
            normalized = normalize({**task,**patch})
            if scope=='future':
                task.update({k:normalized[k] for k in patch})
                task['rule_effective_from']=target_date
        if action=='delete' and scope=='future':
            task['stop_after']=(date.fromisoformat(target_date)-timedelta(days=1)).isoformat()
        for item in chosen:
            event = next((e for e in events if e['id']==item.get('event_id')),None)
            if action=='delete':
                if event:
                    events.remove(event)
                item.update(status='cancelled',event_id=None)
                item.pop('scheduled',None)
            elif action=='complete':
                if event:
                    event['done']=True
                item['status']='done'
            else:
                for k,v in patch.items():
                    if k=='deadline_time':
                        item['deadline']=item['date']+'T'+normalized[k]
                    else:
                        item[k]=normalized[k]
                if event:
                    event['name']=item['title']
                    if item['reminder'] is None:
                        event.pop('reminder',None)
                    else:
                        event['reminder']=item['reminder']
                    proposed_start = item.get('start_time') or event['start']
                    timing_changed = proposed_start!=event['start'] or _minute(event['end'])-_minute(event['start'])!=item['duration'] or event['date']+'T'+event['end']>item['deadline']
                    if timing_changed:
                        if strategy=='tasks':
                            raise ValueError('该任务已关联日程；时长/时间/截止变化必须选择同时采用计划调整，或取消变更')
                        # Only the explicitly selected occurrences may change; all other events remain fixed.
                        events.remove(event)
                        item.update(event_id=None,status='pending')
                        item.pop('scheduled',None)
        failed = []
        if action=='update' and strategy=='schedule':
            _, failed = _arrange(state,items,events,_others(db,user),{x['id'] for x in chosen if x['status']=='pending'})
            if failed:
                raise ValueError('所选任务无法全部重新安排；原日程未变。请修改时间、缩短时长或扩大允许时段。'+failed[0]['reason'])
        changes = _event_changes(state['events'],events)
        return _save_preview(db,user,state,(tasks,olditems),(aftertasks,items),changes,failed,
            {'update':'修改任务','delete':'取消任务','complete':'完成任务'}[action],
            dict(affected_count=len(chosen),affected_dates=[x['date'] for x in chosen],scope=scope,
                 strategy=strategy,impact='只改变所选次数，其余安排保持；删除仅释放空位，不重排其他任务。'))


def extend_preview(user,data):
    with transaction() as db:
        state = _state(db,user)
        tasks,olditems = _records(db,user)
        aftertasks = copy.deepcopy(tasks)
        task = next((t for t in aftertasks if t['id']==data.get('task_id')),None)
        if not task:
            raise FileError('任务不存在或无权访问',404)
        if not task['rolling']:
            raise ValueError('该规则已有结束日期或次数，不需要滚动生成')
        start = max(date.fromisoformat(task['generated_until'])+timedelta(days=1),clock().date())
        if start>clock().date()+timedelta(days=60):
            raise ValueError('已生成足够的近期任务，请临近后再扩展')
        dates,_,until = _dates(task,start.isoformat())
        if task.get('stop_after'):
            dates=[d for d in dates if d<=task['stop_after']]
        dates=[d for d in dates if not any(x['task_id']==task['id'] and x['date']==d for x in olditems)]
        if not dates:
            raise ValueError('规则已停止或没有需要新增的次数')
        if len(olditems)+len(dates)>10000:
            raise ValueError('任务次数达到保护上限')
        task['generated_until']=until
        items = _effective(copy.deepcopy(olditems),state)+_new_items(task,dates)
        return _save_preview(db,user,state,(tasks,olditems),(aftertasks,items),[],[],'滚动生成后续28天',
                             dict(estimated_count=len(dates),dates=dates,rule=task,
                                  impact='只生成待完成任务；如需安排时间，请再预览排程。'))


def listing(user):
    with transaction() as db:
        state = _state(db,user)
        tasks,items = _records(db,user)
        plans = []
        for row in db.execute("SELECT id,status,payload,result FROM work_plans WHERE user_id=? ORDER BY created DESC LIMIT 12",(user,)):
            p = _public(json.loads(row['payload']))
            p.update(status=row['status'],result={k:v for k,v in json.loads(row['result']).items() if k!='reminder_snapshot'} if row['result'] else None)
            plans.append(p)
        return dict(tasks=tasks,items=_effective(items,state),plans=plans,now=clock().isoformat(),
                    timezone='本机时区 '+clock().tzname()+clock().strftime(' UTC%z'),revision=state['revision'])


def invalidate_previews(user):
    with transaction() as db:
        db.execute("UPDATE work_plans SET status='superseded' WHERE user_id=? AND status='pending'",(user,))


def cancel(user,data):
    with transaction() as db:
        row=db.execute('SELECT status FROM work_plans WHERE user_id=? AND id=?',(user,data.get('id'))).fetchone()
        if not row:
            raise FileError('预览不存在或无权访问',404)
        if row['status']=='confirmed':
            raise FileError('已执行的计划请使用安全撤销',409)
        db.execute("UPDATE work_plans SET status='cancelled' WHERE user_id=? AND id=? AND status='pending'",(user,data['id']))
    return dict(ok=True)


def confirm(user,data):
    if data.get('confirm') is not True:
        raise ValueError('必须明确确认后才能执行')
    with transaction() as db:
        row=db.execute('SELECT * FROM work_plans WHERE user_id=? AND id=?',(user,data.get('id'))).fetchone()
        if not row:
            raise FileError('预览不存在或无权访问',404)
        if row['status']=='confirmed':
            return {k:v for k,v in dict(json.loads(row['result']),replayed=True).items() if k!='reminder_snapshot'}
        if row['status']!='pending':
            raise FileError('预览已取消、被新方案替代或已撤销，请重新预览',409)
        p=json.loads(row['payload'])
        state=_state(db,user)
        if p['expires']<clock().timestamp():
            raise FileError('预览已过期，请重新生成',409)
        if state['revision']!=p['revision']:
            raise FileError('日历、课程、任务或偏好已更新，请重新生成预览',409)
        if 'before_reminders' in p:
            current_reminders=[dict(r) for r in db.execute('SELECT * FROM reminder_inbox WHERE user_id=? ORDER BY event_id',(user,))]
            if current_reminders!=p['before_reminders']:
                raise FileError('预览后提醒状态发生变化，请重新生成撤销预览',409)
        tasks,items=_records(db,user)
        if dump(tasks)!=dump(p['before_tasks']) or dump(items)!=dump(p['before_items']):
            raise FileError('任务已更新，请重新生成预览',409)
        for c in p['changes']:
            if c['after'] and (not c['before'] or any(c['after'][k]!=c['before'][k] for k in ('date','start','end'))):
                if c['after']['date']+'T'+c['after']['start']<=clock().strftime('%Y-%m-%dT%H:%M'):
                    raise FileError('计划时间已经过去，请重新预览',409)
        new=_check_events(state,p['changes'],_others(db,user))
        # Same transaction and shared revision as manual calendar/CSV/agent updates.
        storage.write_state_in_transaction(new,user,db)
        db.execute('DELETE FROM work_items WHERE user_id=?',(user,))
        db.execute('DELETE FROM work_tasks WHERE user_id=?',(user,))
        for t in p['after_tasks']:
            db.execute('INSERT INTO work_tasks VALUES(?,?,?)',(user,t['id'],dump(t)))
        for item in p['after_items']:
            db.execute('INSERT INTO work_items VALUES(?,?,?,?)',(user,item['id'],item['task_id'],dump(item)))
        import reminders
        reminders._sync(db,user)
        reminder_snapshot=[dict(r) for r in db.execute('SELECT * FROM reminder_inbox WHERE user_id=? ORDER BY event_id',(user,))]
        result=dict(ok=True,id=p['id'],status='confirmed',revision=state['revision']+1,
                    changes=len(p['changes']),message='变更已整批保存',reminder_snapshot=reminder_snapshot)
        db.execute("UPDATE work_plans SET status='confirmed',result=? WHERE user_id=? AND id=?",(dump(result),user,p['id']))
        if p.get('undo_of'):
            db.execute("UPDATE work_plans SET status='undone' WHERE user_id=? AND id=?",(user,p['undo_of']))
        return {k:v for k,v in result.items() if k!='reminder_snapshot'}


def undo_preview(user,data):
    with transaction() as db:
        row=db.execute('SELECT * FROM work_plans WHERE user_id=? AND id=?',(user,data.get('id'))).fetchone()
        if not row:
            raise FileError('操作不存在或无权访问',404)
        if row['status']!='confirmed':
            raise FileError('该操作未执行或已撤销',409)
        p=json.loads(row['payload'])
        if p.get('undo_of'):
            raise ValueError('撤销操作不能再撤销；请创建新的任务变更')
        state=_state(db,user)
        result=json.loads(row['result'])
        current_reminders=[dict(r) for r in db.execute('SELECT * FROM reminder_inbox WHERE user_id=? ORDER BY event_id',(user,))]
        if current_reminders!=result.get('reminder_snapshot',[]):
            raise FileError('提醒状态此后已变化，不能覆盖后续操作；请手动调整任务',409)
        if state['revision']!=result['revision']:
            raise FileError('此后已有其他修改，为保护新内容不能自动撤销；请手动修改所需任务',409)
        tasks,items=_records(db,user)
        if dump(tasks)!=dump(sorted(p['after_tasks'],key=lambda x:x['id'])) or dump(items)!=dump(sorted(p['after_items'],key=lambda x:x['id'])):
            raise FileError('任务已变化，不能覆盖后续修改',409)
        changes=[dict(kind='undo',before=c['after'],after=c['before'],reason='安全撤销本次变更') for c in reversed(p['changes'])]
        return _save_preview(db,user,state,(tasks,items),(p['before_tasks'],p['before_items']),changes,[],
                             '撤销本次变更',dict(undo_of=p['id'],before_reminders=current_reminders,impact='恢复本次变更；若出现后续修改将拒绝执行。'))


def _number(text):
    if text.isdigit():
        return int(text)
    values={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
    if text in values:
        return values[text]
    if '十' in text:
        a,b=text.split('十')
        return values.get(a,1)*10+values.get(b,0)
    raise ValueError('无法识别数量，请使用数字')


def parse_text(message, now=None):
    """Deterministic local grammar. Unsupported/ambiguous details ask, never guess."""
    text=text_value(message,'重复任务描述',required=True,limit=500)
    now=now or clock().date()
    if isinstance(now,datetime):
        now=now.date()
    questions=[]
    frequency='daily' if '每天' in text or '每日' in text else 'weekly' if '每周' in text else None
    if not frequency:
        questions.append('请说明每天，或每周哪些星期重复。')
    weekdays=[]
    m=re.search(r'每周\s*([周一二三四五六日天、，,\s]+)',text)
    if m:
        weekdays=sorted({{'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'日':7,'天':7}[c] for c in m.group(1) if c in '一二三四五六日天'})
    if frequency=='weekly' and re.search(r'每周.*?[一二三四五六日天]\s*(?:至|到|[-—])',text):
        questions.append('星期范围请逐项列出，例如每周一二三四五；当前不会猜测范围。')
        weekdays=[]
    if frequency=='weekly' and not weekdays:
        questions.append('请列出重复的星期，例如每周一三五。')
    start=None
    explicit=re.search(r'从\s*(\d{4}-\d{2}-\d{2})\s*开始',text)
    if explicit:
        start=_date(explicit.group(1))
    elif '下周' in text:
        start=(now+timedelta(days=7-now.weekday())).isoformat()
    elif '明天' in text:
        start=(now+timedelta(days=1)).isoformat()
    elif '今天' in text:
        start=now.isoformat()
    else:
        questions.append('请说明开始日期，例如从下周开始、今天或从 YYYY-MM-DD 开始。')
    duration=None
    dm=re.search(r'([\d一二两三四五六七八九十]+)\s*分钟|([\d.]+|[一二两三四])\s*小时|半小时',text)
    if dm:
        duration=30 if dm.group(0)=='半小时' else _number(dm.group(1)) if dm.group(1) else int(float(dm.group(2))*60) if re.fullmatch(r'[\d.]+',dm.group(2)) else _number(dm.group(2))*60
    else:
        questions.append('请说明每次时长，例如半小时或45分钟。')
    end=None
    count=None
    weeks=re.search(r'持续\s*([\d一二两三四五六七八九十]+)\s*周',text)
    until=re.search(r'(?:到|至|截止)\s*(\d{4}-\d{2}-\d{2})',text)
    times=re.search(r'(?:共|重复)\s*([\d一二两三四五六七八九十]+)\s*次',text)
    if weeks and start:
        end=(date.fromisoformat(start)+timedelta(days=7*_number(weeks.group(1))-1)).isoformat()
    elif until:
        end=_date(until.group(1))
    elif times:
        count=_number(times.group(1))
    elif not any(x in text for x in ('无限','一直','不设结束')):
        questions.append('请说明结束日期、持续几周、重复次数，或明确不设结束日期（每次只生成28天）。')
    title=text
    for pattern in (r'从.*?开始[，,\s]*',r'(?:每天|每日|每周\s*[周一二三四五六日天、，,\s]+)',
                    r'持续\s*[\d一二两三四五六七八九十]+\s*周.*',r'(?:共|重复)\s*[\d一二两三四五六七八九十]+\s*次.*',
                    r'(?:到|至|截止)\s*\d{4}-\d{2}-\d{2}.*',
                    r'([\d一二两三四五六七八九十]+)\s*分钟|([\d.]+|[一二两三四])\s*小时|半小时',
                    r'不设结束日期|无限重复|一直重复'):
        title=re.sub(pattern,'',title)
    title=title.strip(' ，,。；;')
    # Explicit time parsing is deliberately limited to HH:MM; ambiguous hour phrases ask.
    tm=re.search(r'(?:在|于)?\s*(\d{1,2}:\d{2})',text)
    start_time=None
    if tm:
        start_time=time_value(tm.group(1).zfill(5),'固定开始时间')
        title=re.sub(r'(?:在|于)?\s*\d{1,2}:\d{2}','',title).strip(' ，,。')
    elif re.search(r'[零一二两三四五六七八九十\d]+点',text):
        questions.append('固定时间请填写24小时制 HH:MM；当前不会猜测上午或下午。')
    if not title:
        questions.append('请补充任务名称。')
    return dict(status='clarify' if questions else 'parsed',questions=questions,
                task=dict(title=title,start_date=start,end_date=end,count=count,
                          frequency=frequency,weekdays=weekdays,duration=duration,
                          start_time=start_time,priority=3,reminder=None,deadline_time='23:59'),
                note='仅本机规则解析，未调用模型；未指定开始时间的任务可保存为待完成，再按偏好排程。')
