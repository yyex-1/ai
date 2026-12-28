"""Deterministic reminder tests. Fresh marked synthetic data; no outside network."""
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote
import copy
import json
import shutil
import subprocess
import sys
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import local_test
name='verify-r9-api-'+uuid.uuid4().hex[:12]
target=local_test.dataset(name,create=True)
local_test.configure(target);local_test.validate_runtime();local_test.install_boundaries(target)
import reminders
import storage
import server
from fastapi.testclient import TestClient

result={'scope':'new marked synthetic dataset; OS-local controlled clock; external connections blocked',
        'checks':[],'passed':False,'real_os_notification_tested':False}
def check(value,label):
    if not value:raise AssertionError(label)
    result['checks'].append(label)
def get(client):return client.get('/api/state').json()
def put(client,events=None,enabled=True):
    data=get(client)
    if events is not None:data['events']=copy.deepcopy(events)
    data['preferences']['reminders_enabled']=enabled
    response=client.put('/api/state',json=data)
    check(response.status_code==200,'state update accepted')
    return response.json()['state']
def event(identifier,start='10:00',end='10:30',lead=10,date='2027-01-05'):
    return {'id':identifier,'name':'虚构提醒 '+identifier,'date':date,'start':start,'end':end,
            'type':'personal','done':False,'reminder':lead,'notes':'仅合成的私密备注，不应出现在提醒接口'}
def poll(client):
    response=client.post('/api/reminders/poll',json={})
    check(response.status_code==200,'authenticated poll accepted')
    return response.json()
def item(client,identifier):
    data=client.get('/api/reminders').json()
    return next(e for key in ('today','missed','upcoming') for e in data[key] if e['id']==identifier)
def act(client,entry,operation,**extra):
    return client.post('/api/reminders/action',json={'event_id':entry['id'],'occurrence':entry['occurrence'] or 'off',
        'version':entry['version'] or 0,'action':operation,**extra})

now=[datetime(2027,1,5,9,49).astimezone()]
try:
 with patch.object(reminders,'clock',side_effect=lambda:now[0]):
  # Simulate a pre-round-9 account before the additive reminder table exists.
  storage.initialize_database()
  legacy_id=server.accounts.create_user('r9_legacy_'+uuid.uuid4().hex[:10],uuid.uuid4().hex+'!Synthetic')
  with closing(storage.connect()) as db,db:
    check(not db.execute("SELECT 1 FROM sqlite_master WHERE name='reminder_inbox'").fetchone(),'synthetic legacy schema starts without reminder table')
    prefs=json.loads(db.execute('SELECT preferences_json FROM app_settings WHERE user_id=?',(legacy_id,)).fetchone()[0])
    prefs.pop('reminder_desktop',None);prefs.pop('reminder_sound',None);prefs['reminders_enabled']=True
    db.execute('UPDATE app_settings SET preferences_json=? WHERE user_id=?',(json.dumps(prefs),legacy_id))
    db.execute('INSERT INTO events(user_id,id,name,event_date,start_time,end_time,type,done,reminder_minutes,notes) VALUES (?,?,?,?,?,?,?,?,?,?)',
       (legacy_id,'legacy','合成升级前日程','2027-01-05','10:00','10:30','personal',0,10,'合成备注'))
  legacy_state=storage.read_state(legacy_id)
  reminders.initialize()
  check(storage.read_state(legacy_id)==legacy_state,'additive reminder schema leaves preexisting synthetic account and events unchanged')
  legacy_inbox=reminders.inbox(legacy_id)
  check(len(legacy_inbox['today'])==1 and not legacy_inbox['desktop_enabled'] and not legacy_inbox['sound_enabled'],'old preferences use safe enhancement defaults and existing reminder is readable')
  with closing(storage.connect()) as db,db:db.execute('DELETE FROM users WHERE id=?',(legacy_id,))
  # The legacy fixture is now cleaned; the business checks use two new users.
  with TestClient(server.app,base_url='http://127.0.0.1') as a,TestClient(server.app,base_url='http://127.0.0.1') as b,TestClient(server.app,base_url='http://127.0.0.1') as anon:
    password=uuid.uuid4().hex+'!Synthetic'
    accounts=[]
    for client in (a,b):
        username='r9_'+uuid.uuid4().hex[:16]
        response=client.post('/api/auth/register',json={'username':username,'password':password},headers={'X-Xuexu-Request':'1'})
        check(response.status_code==200,'new synthetic account registered')
        auth=response.json();accounts.append((auth['user']['id'],username))
        client.headers.update({'X-Xuexu-Request':'1','X-CSRF-Token':auth['csrf_token']})
    first=event('early');off=event('off','11:00','11:30',None)
    put(a,[first,off]);put(b,[])
    check(poll(a)['delivered']==[],'lead reminder never fires early')
    now[0]+=timedelta(minutes=1)
    inbox=poll(a)
    check(inbox['delivered']==['early'] and len(inbox['today'])==2,'lead deadline delivers and off event remains in today list')
    check(inbox['timezone'].startswith('本机时区') and inbox['now'].endswith(now[0].isoformat()[-6:]),'explicit OS-local time and UTC offset returned')
    check('notes' not in json.dumps(inbox) and '私密备注' not in json.dumps(inbox,ensure_ascii=False),'reminder response omits private notes')
    check(poll(a)['delivered']==[],'repeat polling never redelivers')
    reminders.initialize();reminders.initialize()
    check(poll(a)['delivered']==[] and len(get(a)['events'])==2,'additive schema reinitialization preserves events and claims')
    check(b.get('/api/reminders').json()['today']==[],'second account has empty private inbox')
    check(act(b,item(a,'early'),'ignore').status_code==404,'cross-account reminder action rejected')
    check(anon.get('/api/reminders').status_code==401 and anon.post('/api/reminders/poll',json={},headers={'X-Xuexu-Request':'1'}).status_code==401,'anonymous reading and polling rejected')
    check(a.post('/api/reminders/poll',json={},headers={'X-CSRF-Token':'invalid'}).status_code==403,'polling rejects wrong CSRF')
    check(a.post('/api/reminders/poll',json={},headers={'X-CSRF-Token':''}).status_code==403,'polling rejects missing CSRF')
    check(a.post('/api/reminders/settings',json={'sound_enabled':'true'}).status_code==400,'nonboolean opt-in rejected')
    check(a.post('/api/reminders/settings',json={'sound_enabled':False,'desktop_enabled':False}).status_code==200,'explicit optional enhancement preferences persist')
    old=item(a,'early')
    check(act(a,old,'snooze',minutes=10).status_code==200,'snooze accepted')
    snoozed=item(a,'early')
    check(snoozed['snoozed_until']==now[0].timestamp()+600 and snoozed['version']>old['version'],'snooze records new deadline and version')
    check(act(a,old,'ignore').status_code==409,'stale tab cannot overwrite snooze')
    now[0]+=timedelta(minutes=9)
    check(poll(a)['delivered']==[],'snoozed reminder stays quiet before deadline')
    now[0]+=timedelta(minutes=1)
    check(poll(a)['delivered']==['early'] and poll(a)['delivered']==[],'snooze produces exactly one new delivery')
    check(act(a,item(a,'early'),'ignore').status_code==200,'ignore current occurrence accepted')
    now[0]+=timedelta(hours=1)
    check(poll(a)['delivered']==[] and not poll(a)['missed'],'ignored and off events never alert')
    check(act(a,item(a,'off'),'done').status_code==200 and next(e for e in get(a)['events'] if e['id']=='off')['done'],'today off event can be completed')
    # Time and lead edits invalidate the old occurrence; cosmetic edits do not.
    now[0]=datetime(2027,1,5,12,0).astimezone()
    put(a,[event('start','12:00','12:30',0)])
    check(poll(a)['delivered']==['start'],'zero-minute reminder fires at start')
    token=item(a,'start');edited=get(a)['events'];edited[0]['name']='修改标题';edited[0]['end']='12:45'
    put(a,edited)
    check(poll(a)['delivered']==[] and item(a,'start')['occurrence']==token['occurrence'],'title/end edit does not re-alert same occurrence')
    edited[0]['start']='13:00';edited[0]['end']='13:30';put(a,edited)
    check(act(a,token,'done').status_code==404 and poll(a)['delivered']==[],'reschedule invalidates old action and deadline')
    now[0]=datetime(2027,1,5,13,0).astimezone()
    check(poll(a)['delivered']==['start'],'rescheduled event fires at new start')
    check(act(a,item(a,'start'),'done').status_code==200 and poll(a)['missed']==[],'completion cancels active reminder and updates calendar')
    put(a,[event('delete','14:00','14:30',0)]);before=item(a,'delete');put(a,[])
    now[0]=datetime(2027,1,5,14,1).astimezone()
    check(poll(a)['delivered']==[] and act(a,before,'snooze',minutes=10).status_code==404,'deleted event cannot trigger or be snoozed')
    # Lead time crosses a day, and absence is caught up in one grouped claim.
    now[0]=datetime(2027,1,5,6,9).astimezone()
    put(a,[event('tomorrow','06:10','06:30',1440,'2027-01-06')])
    check(poll(a)['delivered']==[],'cross-day lead remains pending before prior-day deadline')
    now[0]+=timedelta(minutes=1)
    check(poll(a)['delivered']==['tomorrow'],'24-hour lead triggers on preceding day')
    now[0]=datetime(2027,1,5,22,55).astimezone()
    put(a,[event('night','22:50','23:00',0)])
    poll(a);check(act(a,item(a,'night'),'snooze',minutes=120).status_code==200,'snooze may cross midnight')
    now[0]=datetime(2027,1,6,0,54).astimezone();check(poll(a)['delivered']==[],'cross-midnight snooze is not early')
    now[0]+=timedelta(minutes=1);check(poll(a)['delivered']==['night'],'cross-midnight snooze fires once on new day')
    put(a,[event('miss1','08:00','08:30',0),event('miss2','09:00','09:30',10)],enabled=False)
    check(poll(a)['delivered']==[],'disabled global setting suppresses overdue alerts')
    put(a,enabled=True)
    late=poll(a)
    check(set(late['delivered'])=={'miss1','miss2'} and len(late['missed'])==2,'missed previous-day reminders caught up as one batch')
    check(poll(a)['delivered']==[],'catch-up does not repeat as separate alerts')
    # Same event IDs are legal in another account but never share occurrence tokens.
    put(b,[event('miss1','08:00','08:30',0)])
    other=item(b,'miss1')
    check(other['occurrence']!=item(a,'miss1')['occurrence'] and act(a,other,'ignore').status_code==404,'same event ID across accounts remains isolated')
    # Ten tabs/requests race a single SQLite transaction claim.
    now[0]=datetime(2027,1,7,10,0).astimezone()
    put(a,[event('race','10:00','10:30',0,'2027-01-07')])
    with ThreadPoolExecutor(max_workers=10) as pool:
        deliveries=list(pool.map(lambda _:reminders.inbox(accounts[0][0],claim=True)['delivered'],range(10)))
    check(sum(len(x) for x in deliveries)==1,'10 concurrent claimers deliver same occurrence exactly once')
    # Real new Python process opens the SAME synthetic DB and sees persisted receipt/snooze.
    current=item(a,'race');check(act(a,current,'snooze',minutes=10).status_code==200,'restart fixture stores snooze')
    args=[sys.executable,'-I',str(ROOT/'.validation/round9_restart_check.py'),name,str(accounts[0][0]),now[0].isoformat()]
    output=subprocess.run(args,capture_output=True,text=True,timeout=40,cwd=ROOT)
    check(output.returncode==0,'fresh Python process retains snooze and account settings')
    restored=json.loads(output.stdout)
    check(restored['snoozed'] and restored['no_delivery'],'restart has no duplicate or premature alert')
    # Logout/login reuses server-side inbox rather than browser state.
    check(a.post('/api/auth/logout',json={}).status_code==200,'logout succeeds')
    response=a.post('/api/auth/login',json={'identifier':accounts[0][1],'password':password})
    check(response.status_code==200,'same synthetic account can log in again')
    a.headers['X-CSRF-Token']=response.json()['csrf_token']
    check(item(a,'race')['snoozed_until']==now[0].timestamp()+600 and poll(a)['delivered']==[],'relogin preserves new snooze deadline')
    raw=b'kind,value\nsynthetic,round9\n'
    upload=a.post('/api/files',content=raw,headers={'Content-Type':'application/octet-stream','X-File-Name':quote('synthetic-reminder.csv')})
    check(upload.status_code==200,'paired backup fixture includes harmless synthetic CSV attachment')
    worker=subprocess.run([sys.executable,'-I',str(ROOT/'.validation/round9_backup_verify.py'),name,str(accounts[0][0])],
                           capture_output=True,text=True,timeout=60,cwd=ROOT)
    check(worker.returncode==0,'paired backup restored to a new isolated target and verified')
    result['backup_restore']=json.loads(worker.stdout)
    check(result['backup_restore']['passed'],'restored reminder deadline, event, attachment hash and session cleanup match')
    result['passed']=True
except Exception as exc:
 result.update(error_type=type(exc).__name__,error=str(exc)[:240])
finally:
 if local_test.dataset(name)==target and target.parent==ROOT/'local-test-data':shutil.rmtree(target)
 result.update(count=len(result['checks']),synthetic_dataset_removed=not target.exists())
 (ROOT/'.validation/round9-api-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps(result,ensure_ascii=False))
sys.exit(0 if result['passed'] and result['synthetic_dataset_removed'] else 1)
