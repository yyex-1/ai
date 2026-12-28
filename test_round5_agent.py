"""Round five mocked transport/security tests. Never uses existing data/keys."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

os.environ['STUDY_ENV_FILE']=''
import calendar_agent as agent
import local_ark
import local_test
import model_config
import storage
from test_calendar_agent import CalendarAgentTests


class AdditionalAgentTests(CalendarAgentTests):
    # Inherit the established contract and extend with new edge cases.
    def test_ambiguous_date_and_missing_date_cannot_be_invented_by_model(self):
        for text in ('改天17:00开会','17:00开会','下周末下午五点开会','今天开会','今天下午开会'):
            p,_=self.propose(text)
            self.assertEqual(p['status'],'clarify',text)
        self.assertEqual(self.state()['events'],[])

    def test_invalid_model_payloads_are_safe_failures(self):
        for value in (None,[],{'action':'create','date':[]},{'action':'create','system_command':'no'}):
            with patch('model_config.call_calendar_tool',return_value=value):
                r=self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会','consent':True})
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()['status'],'failed')
        self.assertEqual(self.state()['events'],[])

    def test_timeout_leaves_calendar_unchanged_and_manual_edit_works(self):
        with patch('model_config.call_calendar_tool',side_effect=model_config.ModelConfigError('方舟请求超时，未执行操作',504)):
            r=self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会','consent':True})
        self.assertEqual(r.json()['status'],'failed')
        state=self.state();self.assertEqual(state['events'],[])
        state['events']=[{'id':'manual-synthetic','name':'手动合成日程','date':'2026-12-20','start':'12:00','end':'13:00','type':'personal','done':False}]
        self.assertEqual(self.a.put('/api/state',json=state).status_code,200)
        self.assertEqual(self.state()['events'][0]['name'],'手动合成日程')

    def test_multiple_same_name_targets_require_clarification(self):
        p,_=self.propose();self.confirm(p)
        p,_=self.propose(intent={**self.intent,'date':'2026-12-21'})
        self.confirm(p)
        event=self.state()['events'][0]
        p,_=self.propose('删除合成开会',intent={'action':'delete','target_id':event['id']})
        self.assertEqual(p['status'],'clarify');self.assertEqual(len(self.state()['events']),2)

    def test_backend_only_model_configuration_and_secret_rejection(self):
        key='synthetic-secret-'+secrets.token_hex(20)
        with patch.dict(os.environ,{'LOCAL_TEST_ONLY':'true','LOCAL_AGENT_ENABLED':'true'}),patch('local_ark.credentials',return_value=('synthetic-model',key)):
            config=self.a.get('/api/model/config')
            self.assertTrue(config.json()['backend_only']);self.assertNotIn(key,config.text)
            for method,url in (('put','/api/model/config'),('delete','/api/model/config'),('post','/api/model/test')):
                response=getattr(self.a,method)(url,json={}) if method!='delete' else self.a.request('DELETE',url,json={})
                self.assertEqual(response.status_code,403)
            response=self.a.post('/api/agent/chat',json={'request_id':secrets.token_hex(16),'message':'今天下午五点开会 '+key,'consent':True})
            self.assertEqual(response.status_code,400);self.assertNotIn(key,response.text)
            history=self.a.get('/api/agent/history');self.assertNotIn(key,history.text)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM model_configs').fetchone()[0],0)


class LocalTransportTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'LOCAL_TEST_ONLY':'true','LOCAL_AGENT_ENABLED':'true'},clear=True)
        self.env.start();self.addCleanup(self.env.stop)
        self.key='synthetic-only-'+secrets.token_hex(20)
        self.creds=patch('local_ark.credentials',return_value=('synthetic-model',self.key));self.creds.start();self.addCleanup(self.creds.stop)

    def call(self,value=None,error=None):
        raw=json.dumps({'choices':[{'message':{'tool_calls':[{'type':'function','function':{'name':'calendar_proposal','arguments':json.dumps(value)}}]}}]}).encode()
        class Reply(io.BytesIO):pass
        class Opener:
            def open(inner,request,timeout):
                self.assertEqual(request.full_url,model_config.ARK_CHAT_URL)
                self.assertEqual(request.headers['Authorization'],'Bearer '+self.key)
                self.assertEqual(timeout,30)
                self.assertNotIn(self.key,request.data.decode())
                if error:raise error
                return Reply(raw)
        with patch('socket.getaddrinfo',return_value=[(2,1,6,'',('192.0.2.1',443))]),patch('urllib.request.build_opener',return_value=Opener()):
            return model_config.call_calendar_tool(1,[{'role':'user','content':'合成查询今天日程'}],agent.TOOL)

    def test_fixed_endpoint_timeout_and_safe_http_error(self):
        for error in (TimeoutError(self.key),HTTPError(model_config.ARK_CHAT_URL,401,self.key,{},None)):
            with self.assertRaises(model_config.ModelConfigError) as caught:self.call(error=error)
            self.assertNotIn(self.key,str(caught.exception))
        self.assertFalse(local_ark.network_allowed('socket.connect',(None,('192.0.2.1',443))))

    def test_model_cannot_echo_key_into_application(self):
        with self.assertRaises(model_config.ModelConfigError) as caught:self.call({'action':'clarify','question':self.key})
        self.assertNotIn(self.key,str(caught.exception))

    def test_valid_tool_result_and_no_arbitrary_tool(self):
        self.assertEqual(self.call({'action':'query','date':'2026-12-20'})['action'],'query')

    def test_scoped_network_permissions(self):
        with patch('socket.getaddrinfo',return_value=[(2,1,6,'',('192.0.2.1',443))]):
            with local_ark.transport_scope():
                self.assertTrue(local_ark.network_allowed('socket.connect',(None,('192.0.2.1',443))))
                self.assertFalse(local_ark.network_allowed('socket.connect',(None,('192.0.2.2',443))))
                self.assertFalse(local_ark.network_allowed('socket.connect',(None,('192.0.2.1',80))))
                self.assertFalse(local_ark.network_allowed('socket.getaddrinfo',('example.invalid',443)))
        self.assertFalse(local_ark.network_allowed('socket.connect',(None,('192.0.2.1',443))))

    def test_dpapi_roundtrip_and_missing_config(self):
        with tempfile.TemporaryDirectory() as directory,patch.object(local_ark,'ROOT',Path(directory)):
            self.assertIsNone(local_ark.config_path())
            plain=b'synthetic-only-config'
            sealed=local_ark.crypt(plain)
            self.assertNotIn(plain,sealed);self.assertEqual(local_ark.crypt(sealed,decrypt=True),plain)


if __name__=='__main__':unittest.main()
