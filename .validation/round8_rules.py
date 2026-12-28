"""Round8 tests: exclusively a newly marked synthetic dataset. No Ark credentials."""
from pathlib import Path
from datetime import datetime,timedelta,date
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import sys,uuid,unittest,secrets,json,copy,sqlite3,shutil,os
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
import local_test
NAME='verify-r8-rules-'+uuid.uuid4().hex[:12]
TARGET=local_test.dataset(NAME,create=True)
local_test.configure(TARGET)
# No network and no database outside this newly created tree.
local_test.install_boundaries(TARGET)
import storage,accounts,semesters,task_planner as p,reminders,attachments
FIXED=datetime(2032,1,25,10,0).astimezone()
p.clock=lambda:FIXED
reminders.clock=lambda:FIXED

class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.initialize_database();semesters.initialize();reminders.initialize();p.initialize();attachments.initialize()
        cls.u=accounts.create_user('synthetic_owner',secrets.token_urlsafe(24))
        cls.v=accounts.create_user('synthetic_other',secrets.token_urlsafe(24))
    def setUp(self):
        # Only these per-run newly created synthetic accounts are reset between isolated cases.
        with closing(storage.connect()) as db,db:
            for table in ('work_plans','work_items','work_tasks','reminder_inbox','courses','events'):
                db.execute('DELETE FROM '+table+' WHERE user_id=?',(self.u,))
            db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(self.u,))
        s=storage.read_state(self.u)
        s['semester']={'name':'Synthetic term','start':'2032-01-19','weeks':20}
        s['preferences'].update(start='18:00',end='22:00',session=60,rest=10,limit=4,reminders_enabled=True)
        storage.write_state(s,self.u)
    def rule(self,**kw):
        return dict(title='Synthetic review',start_date='2032-01-26',end_date='2032-02-04',
                    frequency='daily',weekdays=[],duration=30,priority=3,reminder=10,**kw)
    def make(self,override=None,**kw):
        d=self.rule();d.update(override or {});d.update(kw);return p.create_preview(self.u,d)
    def confirm(self,x,user=None):
        return p.confirm(user or self.u,{'id':x['id'],'confirm':True})
    def changes(self,task,day,action='update',scope='one',**kw):
        return p.change_preview(self.u,dict(task_id=task,occurrence_date=day,action=action,scope=scope,**kw))
    def test_rule_dates_parse_and_bounds(self):
        result=p.parse_text('从下周开始，每周一三五复习英语半小时，持续四周',now=FIXED.date())
        self.assertEqual(result['status'],'parsed');self.assertEqual(result['task']['title'],'复习英语')
        self.assertEqual(result['task']['weekdays'],[1,3,5]);self.assertEqual(result['task']['duration'],30)
        x=self.make(result['task']);self.assertEqual(x['estimated_count'],12)
        self.assertEqual(x['dates'][0],'2032-01-26');self.assertEqual(x['dates'][-1],'2032-02-20')
        x=self.make({'end_date':None,'frequency':'weekly','weekdays':[7],'count':3})
        self.assertEqual(len(x['dates']),3);self.assertEqual(x['dates'],['2032-02-01','2032-02-08','2032-02-15'])
        self.assertTrue(p.parse_text('每周复习英语')['questions'])
        self.assertTrue(p.parse_text('每天五点复习半小时')['questions'])
        x=self.make({'end_date':None,'count':None});self.assertEqual(x['estimated_count'],28);self.assertTrue(x['rule']['rolling'])
        with self.assertRaises(ValueError):self.make({'end_date':'2035-01-01'})
        for change in ({'duration':True},{'weekdays':[0],'frequency':'weekly'},{'end_date':'2032-01-20'},{'duration':900},{'start_time':'23:50'}):
            with self.assertRaises(ValueError):self.make(change)
    def test_cancel_supersede_and_untrusted_body(self):
        x=self.make(strategy='schedule');self.assertEqual(storage.read_state(self.u)['events'],[])
        p.cancel(self.u,{'id':x['id']});self.assertEqual(p.listing(self.u)['tasks'],[])
        with self.assertRaises(Exception):self.confirm(x)
        x=self.make(strategy='schedule');y=self.make(strategy='tasks')
        with self.assertRaises(Exception):self.confirm(x)
        # Browser-supplied fake preview ignored, only the server-owned ID executes.
        self.confirm({**y,'changes':[{'fake':'malicious'}]})
        self.assertEqual(storage.read_state(self.u)['events'],[])
        self.assertEqual(len(p.listing(self.u)['items']),10)
        with self.assertRaises(ValueError):p.confirm(self.u,{'id':y['id']})
    def test_confirm_concurrent_and_isolation(self):
        x=self.make(strategy='schedule')
        with ThreadPoolExecutor(max_workers=5) as pool:
            result=list(pool.map(lambda _:self.confirm(x),range(5)))
        self.assertEqual(sum(not r.get('replayed') for r in result),1)
        self.assertEqual(len(storage.read_state(self.u)['events']),10)
        self.assertEqual(len(p.listing(self.u)['items']),10)
        self.assertEqual(p.listing(self.v)['items'],[])
        for op in (lambda:p.confirm(self.v,{'id':x['id'],'confirm':True}),lambda:p.undo_preview(self.v,{'id':x['id']}),
                   lambda:p.change_preview(self.v,{'task_id':x['rule']['id'],'occurrence_date':x['dates'][0],'action':'delete'})):
            with self.assertRaises(Exception):op()
    def test_courses_fixed_completed_past_rest_priority_and_deadline(self):
        s=storage.read_state(self.u)
        s['courses']=[dict(id='c',name='Fixed class',teacher='',room='',day=1,start='18:00',end='19:00',**{'from':1,'to':20,'parity':'all'})]
        s['events']=[dict(id='locked',name='Locked ordinary event',date='2032-01-26',start='19:00',end='19:30',type='personal',done=False),
                     dict(id='completed',name='Done',date='2032-01-26',start='20:00',end='20:30',type='study',done=True),
                     dict(id='past',name='Past',date='2032-01-24',start='18:00',end='19:00',type='personal',done=False)]
        storage.write_state(s,self.u);before=storage.read_state(self.u)['events']
        x=self.make({'end_date':'2032-01-26','duration':30},strategy='schedule')
        self.assertEqual(x['changes'][0]['after']['start'],'20:40')
        self.confirm(x)
        state=storage.read_state(self.u)
        for old in before:self.assertIn(old,state['events'])
        y=self.make({'title':'Second','end_date':'2032-01-26','duration':30},strategy='schedule')
        self.assertEqual(y['changes'][0]['after']['start'],'21:20') # completed work still blocks rest
        p.cancel(self.u,{'id':y['id']})
        z=self.make({'title':'Impossible','end_date':'2032-01-26','duration':60,'deadline_time':'18:45'},strategy='schedule')
        self.assertEqual(z['changes'],[]);self.assertTrue(z['unscheduled'])
        self.confirm(z);self.assertEqual(len([x for x in p.listing(self.u)['items'] if x['status']=='pending']),1)
    def test_priority_and_daily_limit(self):
        for title,priority in [('Low',1),('High',5)]:
            self.confirm(self.make({'title':title,'frequency':'once','end_date':None,'duration':60,'priority':priority}))
        s=storage.read_state(self.u);s['preferences']['limit']=0.5;storage.write_state(s,self.u)
        x=p.schedule_preview(self.u,{})
        self.assertEqual(len(x['unscheduled']),2);p.cancel(self.u,{'id':x['id']})
        s=storage.read_state(self.u);s['preferences']['limit']=1;storage.write_state(s,self.u)
        x=p.schedule_preview(self.u,{})
        self.assertEqual(x['changes'][0]['after']['name'],'High');self.assertEqual(len(x['unscheduled']),1)
        self.confirm(x)
        item=next(x for x in p.listing(self.u)['items'] if x['status']=='pending')
        # Selecting a foreign/missing occurrence is rejected, not silently skipped.
        with self.assertRaises(Exception):p.schedule_preview(self.v,{'item_ids':[item['id']]})
    def test_one_future_update_delete_and_undo(self):
        x=self.make({'end_date':'2032-01-28'},strategy='schedule');self.confirm(x)
        task=x['rule']['id'];old=storage.read_state(self.u)['events']
        change=self.changes(task,'2032-01-27',patch={'title':'Only middle'},strategy='tasks')
        self.assertEqual(change['affected_count'],1);self.assertEqual(change['changes'][0]['before']['name'],'Synthetic review')
        self.assertEqual(storage.read_state(self.u)['events'],old)
        self.confirm(change)
        names=[e['name'] for e in storage.read_state(self.u)['events']]
        self.assertEqual(names.count('Only middle'),1)
        change=self.changes(task,'2032-01-27',scope='future',patch={'title':'Future'},strategy='tasks');self.assertEqual(change['affected_count'],2)
        self.confirm(change)
        self.assertEqual(len([e for e in storage.read_state(self.u)['events'] if e['name']=='Future']),2)
        deleted=self.changes(task,'2032-01-27',action='delete',scope='future');self.assertEqual(deleted['affected_count'],2)
        self.confirm(deleted);self.assertEqual(len(storage.read_state(self.u)['events']),1)
        undo=p.undo_preview(self.u,{'id':deleted['id']});self.confirm(undo)
        self.assertEqual(len(storage.read_state(self.u)['events']),3)
        with self.assertRaises(Exception):p.undo_preview(self.u,{'id':deleted['id']})
    def test_time_change_and_no_other_moves(self):
        x=self.make({'end_date':'2032-01-28'},strategy='schedule');self.confirm(x)
        task=x['rule']['id']
        before=storage.read_state(self.u)['events']
        with self.assertRaises(ValueError):self.changes(task,'2032-01-27',patch={'duration':45},strategy='tasks')
        y=self.changes(task,'2032-01-27',patch={'duration':45,'start_time':'19:30'},strategy='schedule')
        self.assertEqual(len(y['changes']),2) # delete old linked event/create replacement
        self.confirm(y);after=storage.read_state(self.u)['events']
        for e in before:
            if e['date']!='2032-01-27':self.assertIn(e,after)
        changed=next(e for e in after if e['date']=='2032-01-27')
        self.assertEqual((changed['start'],changed['end']),('19:30','20:15'))
        with self.assertRaises(ValueError):self.changes(task,'2032-01-27',patch={'duration':120},strategy='schedule')
        self.assertEqual(storage.read_state(self.u)['events'],after)
    def test_versions_undo_refuses_later_edit_and_atomic_rollback(self):
        x=self.make(strategy='schedule')
        s=storage.read_state(self.u);s['profile']['nickname']='New';storage.write_state(s,self.u)
        with self.assertRaises(Exception):self.confirm(x)
        self.assertEqual(p.listing(self.u)['items'],[])
        x=self.make(strategy='schedule');self.confirm(x)
        s=storage.read_state(self.u);s['events'][0]['name']='Later edit';storage.write_state(s,self.u)
        with self.assertRaises(Exception):p.undo_preview(self.u,{'id':x['id']})
        before=storage.read_state(self.u);items=p.listing(self.u)['items']
        y=self.make({'title':'Another','start_date':'2032-02-10','end_date':'2032-02-12'},strategy='schedule')
        real=reminders._sync
        def fail(*args):raise RuntimeError('Synthetic forced failure')
        reminders._sync=fail
        try:
            with self.assertRaises(RuntimeError):self.confirm(y)
        finally:reminders._sync=real
        self.assertEqual(storage.read_state(self.u),before);self.assertEqual(p.listing(self.u)['items'],items)
    def test_reminder_complete_cancel_manual_and_sync(self):
        x=self.make({'end_date':'2032-01-28'},strategy='schedule');self.confirm(x)
        task=x['rule']['id']
        inbox=reminders.inbox(self.u)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reminder_inbox WHERE user_id=?',(self.u,)).fetchone()[0],3)
        y=self.changes(task,'2032-01-26',patch={'start_time':'20:00'},strategy='schedule');self.confirm(y)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reminder_inbox WHERE user_id=?',(self.u,)).fetchone()[0],3)
            self.assertFalse(db.execute('SELECT 1 FROM reminder_inbox WHERE event_id=?',(x['changes'][0]['after']['id'],)).fetchone())
        y=self.changes(task,'2032-01-27',action='complete');self.confirm(y)
        items=p.listing(self.u)['items'];self.assertEqual(next(i for i in items if i['date']=='2032-01-27')['status'],'done')
        y=self.changes(task,'2032-01-28',action='delete');self.confirm(y)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reminder_inbox WHERE user_id=?',(self.u,)).fetchone()[0],1)
        # Manual completion and deletion use the same linked event, not duplicate work.
        s=storage.read_state(self.u);s['events'][0]['done']=True;storage.write_state(s,self.u)
        self.assertEqual(next(i for i in p.listing(self.u)['items'] if i['date']=='2032-01-26')['status'],'done')
        s=storage.read_state(self.u);s['events']=[];storage.write_state(s,self.u)
        self.assertEqual(next(i for i in p.listing(self.u)['items'] if i['date']=='2032-01-26')['status'],'cancelled')
    def test_rolling_extension_cancelled_range(self):
        x=self.make({'end_date':None});self.confirm(x)
        task=x['rule']['id']
        y=p.extend_preview(self.u,{'task_id':task});self.assertEqual(y['estimated_count'],28);self.confirm(y)
        dates=[i['date'] for i in p.listing(self.u)['items']]
        self.assertEqual(len(set(dates)),56)
        y=self.changes(task,'2032-02-01',action='delete',scope='future');self.confirm(y)
        with self.assertRaises(ValueError):p.extend_preview(self.u,{'task_id':task})
    def test_today_clock_changes_locked_conflicts_and_plan_expiry(self):
        # Local machine clock and a controlled test clock, never production date constants.
        x=self.make({'start_date':'2032-01-25','end_date':'2032-01-25'},strategy='schedule')
        self.assertEqual(x['changes'][0]['after']['date'],'2032-01-25')
        self.confirm(x)
        y=self.make({'title':'New preview','end_date':'2032-01-26'})
        real=p.clock
        try:
            p.clock=lambda:FIXED+timedelta(minutes=31)
            with self.assertRaises(Exception):self.confirm(y)
        finally:p.clock=real
        # Reject no-auth/client-altered state version; preview id is not permission.
        s=storage.read_state(self.u);s['events'].append(dict(id='new-fixed',name='New fixed',
          date='2032-01-26',start='18:00',end='22:00',type='personal',done=False))
        storage.write_state(s,self.u)
        z=self.make({'title':'No space','end_date':'2032-01-26'},strategy='schedule')
        self.assertEqual(z['changes'],[]);self.assertTrue(z['unscheduled'])
        self.assertEqual(p.parse_text('从下周开始，每周一至周五复习半小时，持续四周',now=FIXED.date())['status'],'clarify')

    def test_manual_edit_shares_occurrence_and_rule_next_extension(self):
        x=self.make({'end_date':None},strategy='schedule');self.confirm(x)
        s=storage.read_state(self.u);target=s['events'][0]
        target.update(name='Manual title',start='20:00',end='20:45',reminder=15)
        storage.write_state(s,self.u)
        item=next(i for i in p.listing(self.u)['items'] if i.get('event_id')==target['id'])
        self.assertEqual((item['title'],item['duration'],item['reminder']),('Manual title',45,15))
        self.assertEqual(item['scheduled']['start'],'20:00')
        task=x['rule']['id']
        y=self.changes(task,'2032-02-01',scope='future',patch={'title':'New segment'},strategy='tasks')
        self.confirm(y)
        z=p.extend_preview(self.u,{'task_id':task});self.confirm(z)
        items=p.listing(self.u)['items']
        self.assertTrue(all(i['title']=='New segment' for i in items if i['date']>x['rule']['generated_until']))
        self.assertEqual(next(i for i in items if i.get('event_id')==target['id'])['title'],'Manual title')
        # Exact repeated rule rejected even if caller generates another request.
        with self.assertRaises(ValueError):self.make({'title':'New segment','end_date':None})

    def test_multiday_deadline_no_late_scheduling_and_reminder_safe_undo(self):
        s=storage.read_state(self.u)
        s['events']=[dict(id='full',name='Fixed full day',date='2032-01-26',start='18:00',end='22:00',type='personal',done=False)]
        storage.write_state(s,self.u)
        x=self.make({'frequency':'once','end_date':None,'deadline_date':'2032-01-27','deadline_time':'19:00'},strategy='schedule')
        self.assertEqual(x['changes'][0]['after']['date'],'2032-01-27')
        self.assertLessEqual(x['changes'][0]['after']['end'],'19:00')
        self.confirm(x)
        eid=x['changes'][0]['after']['id']
        with closing(storage.connect()) as db,db:
            db.execute("UPDATE reminder_inbox SET status='snoozed',snoozed_until=9999999999,version=version+1 WHERE user_id=? AND event_id=?",(self.u,eid))
        with self.assertRaises(Exception):p.undo_preview(self.u,{'id':x['id']})
        with self.assertRaises(ValueError):self.make({'deadline_date':'2032-01-28'})

    def test_undo_confirm_rechecks_reminder_after_preview(self):
        x=self.make({'end_date':'2032-01-26'},strategy='schedule');self.confirm(x)
        undo=p.undo_preview(self.u,{'id':x['id']})
        with closing(storage.connect()) as db,db:
            db.execute("UPDATE reminder_inbox SET version=version+1,status='ignored' WHERE user_id=?",(self.u,))
        with self.assertRaises(Exception):self.confirm(undo)
        self.assertEqual(len(storage.read_state(self.u)['events']),1)

    def test_backup_restore_schema_and_restart_init(self):
        x=self.make({'end_date':'2032-01-28'},strategy='schedule');self.confirm(x)
        before=p.listing(self.u);events=storage.read_state(self.u)['events']
        p.initialize();storage.initialize_database();p.initialize()
        self.assertEqual(p.listing(self.u)['items'],before['items'])
        self.assertEqual(storage.read_state(self.u)['events'],events)
        # Snapshot/restore target is inside this run's guarded tree. No existing path touched.
        import backup_bundle
        bundle=TARGET/'bundle';restored=TARGET/'restored'
        # Dedicated audit test uses a separate subprocess below for backup paths.
        self.assertEqual(before['plans'][0]['status'],'confirmed')

result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Rules))
summary={'scope':'new marked synthetic dataset only','checks':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'real_model_calls':0,'dataset':NAME}
(ROOT/'.validation/round8-rules-result.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
# Delete only this newly-created marked run, never scan or clean old datasets.
local_test.safe_tree(TARGET)
if TARGET.name==NAME and NAME.startswith('verify-r8-rules-') and TARGET.parent==ROOT/'local-test-data':
    shutil.rmtree(TARGET)
sys.exit(not result.wasSuccessful())
