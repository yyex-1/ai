"""Isolated business/security checks with an explicitly mocked model transport.

These tests prove application logic only, never real Ark availability/quality.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import calendar_agent as agent
import model_config
import server
import storage


class CalendarAgentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        env=patch.dict(os.environ,{'STUDY_ENV_FILE':''},clear=True);env.start();self.addCleanup(env.stop)
        path=patch.object(storage,'DB_PATH',Path(tmp.name)/'synthetic.sqlite3');path.start();self.addCleanup(path.stop)
        self.a=TestClient(server.app);self.a.__enter__();self.addCleanup(self.a.__exit__,None,None,None)
        self.b=TestClient(server.app);self.b.__enter__();self.addCleanup(self.b.__exit__,None,None,None)
        self.password=secrets.token_urlsafe(24)
        self.uids=[]
        for i,c in enumerate((self.a,self.b)):
            r=c.post('/api/auth/register',json={'username':'synthetic_agent_'+str(i),'password':self.password},headers={'X-Xuexu-Request':'1'})
            self.assertEqual(r.status_code,200);self.uids.append(r.json()['user']['id'])
            c.headers.update({'X-Xuexu-Request':'1','X-CSRF-Token':r.json()['csrf_token']})
        self.intent={'action':'create','title':'合成开会','date':'2026-12-20','start':'17:00','notes':'合成备注'}

    def state(self,c=None):return (c or self.a).get('/api/state').json()

    def propose(self,text='2026年12月20日下午五点开会',intent=None,client=None,**kwargs):
        body={'request_id':secrets.token_hex(16),'message':text,'consent':True,**kwargs}
        with patch('model_config.call_calendar_tool',return_value=self.intent if intent is None else intent) as model:
            r=(client or self.a).post('/api/agent/chat',json=body)
        self.assertEqual(r.status_code,200,r.text)
        return r.json(),model

    def confirm(self,p,client=None,**kwargs):
        return (client or self.a).post('/api/agent/confirm',json={'request_id':p['request_id'],'confirm':True,**kwargs})

    def test_real_model_not_configured_is_honest_and_manual_calendar_stays_available(self):
        r=self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会','consent':True})
        self.assertEqual(r.json()['status'],'failed');self.assertIn('尚未配置',r.json()['reply'])
        state=self.state();state['profile']['nickname']='合成同学';self.assertEqual(self.a.put('/api/state',json=state).status_code,200)
        self.assertEqual(self.state()['events'],[])

    def test_ambiguity_then_preview_confirm_replay_relogin_and_delete(self):
        p,_=self.propose('我今天五点开会')
        self.assertEqual(p['status'],'clarify');self.assertEqual(self.state()['events'],[])
        p,_=self.propose('下午五点',clarification_for=p['request_id'])
        self.assertEqual(p['status'],'pending');self.assertEqual(self.state()['events'],[])
        self.assertEqual(self.a.post('/api/agent/confirm',json={'request_id':p['request_id']}).status_code,400)
        result=self.confirm(p);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.confirm(p).json()['replayed'],True);self.assertEqual(len(self.state()['events']),1)
        self.a.post('/api/auth/logout',json={})
        r=self.a.post('/api/auth/login',json={'identifier':'synthetic_agent_0','password':self.password});self.a.headers['X-CSRF-Token']=r.json()['csrf_token']
        event=self.state()['events'][0];self.assertEqual(event['notes'],'合成备注')
        p,_=self.propose('删除合成开会',intent={'action':'delete','target_id':event['id']})
        self.assertEqual(len(self.state()['events']),1)
        self.assertEqual(self.confirm(p).status_code,200);self.assertEqual(self.state()['events'],[])

    def test_same_request_id_calls_model_once_and_cannot_change_message(self):
        rid=secrets.token_hex(16);p,model=self.propose(request_id=rid)
        self.assertEqual(model.call_count,1)
        with patch('model_config.call_calendar_tool') as again:
            r=self.a.post('/api/agent/chat',json={'request_id':rid,'message':'2026年12月20日下午五点开会','consent':True})
            self.assertEqual(r.json()['request_id'],rid);again.assert_not_called()
        self.assertEqual(self.a.post('/api/agent/chat',json={'request_id':rid,'message':'另一个指令','consent':True}).status_code,409)

    def test_cancel_and_cancelled_confirmation_leave_data_unchanged(self):
        before=self.state();p,_=self.propose()
        self.assertEqual(self.a.post('/api/agent/cancel',json={'request_id':p['request_id']}).json()['status'],'cancelled')
        self.assertEqual(self.confirm(p).status_code,409);self.assertEqual(self.state(),before)

    def test_revised_proposal_supersedes_old_pending_confirmation(self):
        old,_=self.propose()
        new,_=self.propose('改为下午六点',intent={**self.intent,'start':'18:00'},clarification_for=old['request_id'])
        self.assertEqual(new['status'],'pending');self.assertEqual(self.confirm(old).status_code,409)
        self.assertEqual(self.confirm(new).status_code,200);self.assertEqual(self.state()['events'][0]['start'],'18:00')

    def test_cross_account_proposal_confirmation_cancel_and_history_denied(self):
        p,_=self.propose()
        self.assertEqual(self.confirm(p,self.b).status_code,404)
        self.assertEqual(self.b.post('/api/agent/cancel',json={'request_id':p['request_id']}).status_code,404)
        self.assertEqual(self.b.get('/api/agent/history').json()['turns'],[])
        self.assertEqual(self.confirm(p).status_code,200);event=self.state()['events'][0]
        p,_=self.propose('删除合成开会',intent={'action':'delete','target_id':event['id']},client=self.b)
        self.assertEqual(p['status'],'clarify');self.assertEqual(len(self.state()['events']),1)

    def test_revision_change_blocks_confirmation_without_partial_write(self):
        p,_=self.propose();state=self.state();state['profile']['nickname']='其他页面修改'
        self.assertEqual(self.a.put('/api/state',json=state).status_code,200)
        self.assertEqual(self.confirm(p).status_code,409);self.assertEqual(self.state()['events'],[])

    def test_conflict_preview_and_backend_recheck(self):
        p,_=self.propose();self.assertEqual(self.confirm(p).status_code,200)
        intent={**self.intent,'title':'另一合成会','start':'17:30','end':'18:30'}
        p,_=self.propose(intent=intent)
        self.assertEqual(p['status'],'blocked');self.assertIn('冲突',p['reply'])
        self.assertEqual(self.confirm(p).status_code,409);self.assertEqual(len(self.state()['events']),1)

    def test_update_preserves_original_until_confirmation(self):
        p,_=self.propose();self.assertEqual(self.confirm(p).status_code,200);old=self.state()['events'][0]
        p,_=self.propose('把合成开会改为下午六点',intent={'action':'update','target_id':old['id'],'start':'18:00','notes':'已改备注'})
        self.assertEqual(self.state()['events'][0],old);self.assertEqual(p['proposal']['after']['end'],'19:00')
        self.assertEqual(self.confirm(p).status_code,200)
        event=self.state()['events'][0];self.assertEqual(event['id'],old['id']);self.assertEqual(event['start'],'18:00');self.assertEqual(event['notes'],'已改备注')

    def test_concurrent_double_confirmation_commits_once(self):
        p,_=self.propose()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(lambda _:agent.confirm(self.uids[0],{'request_id':p['request_id'],'confirm':True}),range(2)))
        self.assertEqual(sum(bool(r.get('replayed')) for r in results),1);self.assertEqual(len(self.state()['events']),1)

    def test_expired_preview_is_not_executable(self):
        p,_=self.propose()
        with closing(storage.connect()) as db,db:db.execute('UPDATE agent_requests SET expires_at=? WHERE user_id=?',(int(time.time())-1,self.uids[0]))
        self.assertEqual(self.confirm(p).status_code,409);self.assertEqual(self.state()['events'],[])

    def test_model_failure_invalid_output_and_secret_input_do_not_write(self):
        with patch('model_config.call_calendar_tool',side_effect=model_config.ModelConfigError('合成方舟不可用',502)):
            r=self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会','consent':True})
        self.assertEqual(r.json()['status'],'failed')
        p,_=self.propose(intent={'action':'execute_python','code':'unsupported synthetic action'});self.assertEqual(p['status'],'failed')
        self.assertEqual(self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'API_KEY=synthetic-do-not-store','consent':True}).status_code,400)
        self.assertEqual(self.state()['events'],[])

    def test_query_needs_no_confirmation_and_sends_minimal_data(self):
        state=self.state();state['profile']['studentId']='PRIVATE_SYNTHETIC_ID';self.a.put('/api/state',json=state)
        p,model=self.propose('查询今天日程',intent={'action':'query','date':'2026-12-20'})
        self.assertEqual(p['status'],'answered');self.assertEqual(self.state()['events'],[])
        prompt=json.dumps(model.call_args.args[1],ensure_ascii=False)
        self.assertNotIn('PRIVATE_SYNTHETIC_ID',prompt);self.assertNotIn(self.password,prompt)

    def test_clear_history_keeps_confirmed_idempotency_record(self):
        p,_=self.propose();self.confirm(p)
        self.assertEqual(self.a.post('/api/agent/reset',json={}).status_code,200)
        self.assertEqual(self.a.get('/api/agent/history').json()['turns'],[])
        self.assertTrue(self.confirm(p).json()['replayed']);self.assertEqual(len(self.state()['events']),1)

    def test_anonymous_and_csrf_and_consent_are_enforced(self):
        with TestClient(server.app) as anon:
            self.assertEqual(anon.get('/api/agent/history').status_code,401)
            self.assertEqual(anon.post('/api/agent/confirm',json={},headers={'X-Xuexu-Request':'1'}).status_code,401)
        old=self.a.headers.pop('X-CSRF-Token');self.assertEqual(self.a.post('/api/agent/confirm',json={}).status_code,403);self.a.headers['X-CSRF-Token']=old
        self.assertEqual(self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会'}).status_code,400)


if __name__=='__main__':unittest.main()
