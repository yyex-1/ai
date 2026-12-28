"""Account boundaries and mail flows; isolated databases and fake mail delivery."""
import copy
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import accounts
import model_config
import server
import storage
from validation import default_state

PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a different long password phrase"


class AccountTests(unittest.TestCase):
    def setUp(self):
        # Retain regressions for dormant email mode; the shipped default is off.
        self.email_mode=patch.dict(os.environ,{'EMAIL_AUTH_ENABLED':'true'})
        self.email_mode.start();self.addCleanup(self.email_mode.stop)
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"accounts.sqlite3"
        self.patch=patch.object(storage,"DB_PATH",self.path)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.notice_patch=patch.object(server.mailer, 'send_reset_notice')
        self.notice_sender=self.notice_patch.start()
        self.addCleanup(self.notice_patch.stop)
        self.client=TestClient(server.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)

    def register(self, name="student_a", email="a@example.com", client=None, role="student"):
        client=client or self.client
        response=client.post('/api/auth/register',json={"username":name,"email":email,"password":PASSWORD,"role":role},headers={"X-Xuexu-Request":"1"})
        self.assertEqual(response.status_code,200,response.text)
        client.headers['X-Xuexu-Request']='1'
        client.headers['X-CSRF-Token']=response.json()['csrf_token']
        return response.json()

    def test_teacher_role_is_only_an_identity_label(self):
        teacher=self.register("teacher_a","teacher@example.com",role="teacher")
        self.assertEqual(teacher["user"]["role"],"teacher")
        self.assertEqual(self.client.get('/api/state').json()["events"],[])
        self.assertEqual(self.client.get('/api/state').json()["courses"],[])
        self.assertEqual(self.login('teacher_a').json()["user"]["role"],"teacher")
        result=self.client.post('/api/auth/register',json={"username":"bad_role","email":"bad@example.com","password":PASSWORD,"role":"admin"},headers={"X-Xuexu-Request":"1"})
        self.assertEqual(result.status_code,400)

    def test_model_key_is_encrypted_and_scoped_to_its_account(self):
        user=self.register()["user"]
        with patch.dict(os.environ,{"MODEL_CONFIG_ENCRYPTION_KEY":"11"*32}):
            saved=model_config.save_config(user["id"],"ep-test","secret-model-key")
            self.assertTrue(saved["configured"])
            self.assertNotIn("secret-model-key",str(saved))
            with closing(storage.connect()) as db:
                encrypted=db.execute("SELECT api_key_ciphertext FROM model_configs WHERE user_id=?",(user["id"],)).fetchone()[0]
            self.assertNotIn(b"secret-model-key",encrypted)
            self.assertEqual(model_config.decrypt(encrypted,user["id"]),"secret-model-key")
            with self.assertRaises(model_config.ModelConfigError):
                model_config.decrypt(encrypted,user["id"]+1)
            class FakeResponse:
                def __enter__(self): return self
                def __exit__(self,*args): return False
                def read(self,limit): return b'{"choices":[{"message":{"content":"OK"}}]}'
            with patch("model_config.urllib.request.urlopen",return_value=FakeResponse()) as send:
                self.assertTrue(model_config.test_connection(user["id"])["ok"])
            request=send.call_args.args[0]
            self.assertEqual(request.full_url,model_config.ARK_CHAT_URL)
            self.assertEqual(json.loads(request.data)["messages"],[{"role":"user","content":"Reply with OK."}])
            with TestClient(server.app) as other:
                second=self.register("student_b","b@example.com",other)["user"]
                self.assertFalse(other.get('/api/model/config').json()["configured"])
                self.assertFalse(model_config.get_config(second["id"])["configured"])

    def test_model_settings_api_requires_session_and_encryption_key(self):
        self.assertEqual(self.client.get('/api/model/config').status_code,401)
        self.register()
        data={"provider":"volcengine","model_name":"ep-test","api_key":"secret-model-key"}
        self.assertFalse(self.client.get('/api/model/config').json()["configured"])
        missing=self.client.put('/api/model/config',json=data)
        self.assertEqual(missing.status_code,503)
        with patch.dict(os.environ,{"MODEL_CONFIG_ENCRYPTION_KEY":"22"*32}):
            saved=self.client.put('/api/model/config',json=data)
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertTrue(saved.json()["configured"])
            self.assertNotIn("secret-model-key",saved.text)
            self.assertEqual(self.client.get('/api/model/config').json()["model_name"],"ep-test")

    def login(self, identifier="student_a", password=PASSWORD, client=None):
        return (client or self.client).post('/api/auth/login',json={"identifier":identifier,"password":password},headers={"X-Xuexu-Request":"1"})

    def test_anonymous_cannot_read_or_write_state(self):
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.put('/api/state',json={},headers={"X-Xuexu-Request":"1"}).status_code,401)
        for path in ('/storage.py','/accounts.py','/.env','/instance/study_sequence.sqlite3','/data/course-import-draft.json'):
            self.assertEqual(self.client.get(path).status_code,404)

    def test_username_email_login_and_duplicate_rejected(self):
        self.register()
        self.assertEqual(self.login('STUDENT_A').status_code,200)
        self.assertEqual(self.login('A@EXAMPLE.COM').status_code,200)
        self.assertEqual(self.login(password='incorrect password').status_code,401)
        for name,email in [('STUDENT_A','b@example.com'),('another','A@EXAMPLE.COM')]:
            result=self.client.post('/api/auth/register',json={"username":name,"email":email,"password":PASSWORD})
            self.assertEqual(result.status_code,409)

    def test_two_users_cannot_read_or_replace_each_others_data(self):
        self.register()
        a=self.client.get('/api/state').json()
        a['profile']['nickname']='A private name'
        a['semester']={"name":"A semester","start":"2026-09-07","weeks":18}
        a['courses']=[{"id":"same-id","name":"Private course","teacher":"","room":"A101","day":1,"start":"08:00","end":"09:35","from":1,"to":18,"parity":"all"}]
        a['events']=[{"id":"same-id","name":"Private task","date":"2026-12-09","start":"18:00","end":"19:00","type":"study","done":False}]
        a['messages']=[{"role":"user","text":"Private chat"}]
        saved=self.client.put('/api/state',json=a).json()['state']
        with TestClient(server.app) as b:
            self.register('student_b','b@example.com',b)
            bstate=b.get('/api/state').json()
            self.assertEqual(bstate['courses'],[])
            self.assertEqual(bstate['messages'],[])
            bstate.update(user_id=1,profile={**bstate['profile'],'nickname':'B name'})
            bstate['events']=[{**a['events'][0],"name":"B task"}]
            self.assertEqual(b.put('/api/state?user_id=1',json=bstate).status_code,200)
            self.assertEqual(self.client.get('/api/state').json(),saved)

    def test_hashes_salts_cookie_and_invalid_sessions(self):
        self.register()
        other=accounts.create_user('student_b',PASSWORD,'b@example.com')
        with closing(storage.connect()) as db:
            hashes=[r[0] for r in db.execute('SELECT password_hash FROM users')]
            token_hash=db.execute('SELECT token_hash FROM sessions').fetchone()[0]
        self.assertTrue(all(PASSWORD not in h for h in hashes))
        self.assertNotEqual(hashes[0],hashes[1])
        cookie=self.client.cookies.get(server.COOKIE_NAME)
        self.assertNotEqual(token_hash,cookie)
        self.assertEqual(token_hash,accounts.digest(cookie))
        with TestClient(server.app) as stranger:
            stranger.cookies.set(server.COOKIE_NAME,'forged-token')
            self.assertEqual(stranger.get('/api/state').status_code,401)
        self.assertEqual(self.client.post('/api/auth/logout',json={}).status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        with self.assertRaises(accounts.AccountError):accounts.session_for(cookie)

    def test_cross_site_and_missing_csrf_are_rejected(self):
        self.register()
        state=self.client.get('/api/state').json()
        self.assertEqual(self.client.put('/api/state',json=state,headers={'Origin':'https://evil.example'}).status_code,403)
        self.assertEqual(self.client.put('/api/state',json=state,headers={'X-CSRF-Token':'wrong'}).status_code,403)
        with TestClient(server.app) as anon:
            self.assertEqual(anon.post('/api/auth/login',json={}).status_code,403)

    def test_mail_unconfigured_has_no_fake_success(self):
        self.register()
        with patch.object(server.mailer,'configured',return_value=False):
            self.assertEqual(self.client.post('/api/auth/forgot-password',json={'email':'a@example.com'}).status_code,503)
            self.assertEqual(self.client.post('/api/auth/verify-email/request',json={}).status_code,503)

    def test_email_verify_reset_replay_and_session_revocation(self):
        auth=self.register()
        captured=[]
        def capture(email,purpose,token):captured.append((email,purpose,token))
        with patch.object(server.mailer,'configured',return_value=True), patch.object(server.mailer,'send_token',side_effect=capture):
            self.assertEqual(self.client.post('/api/auth/verify-email/request',json={}).status_code,200)
            verify_token=captured.pop()[2]
            self.assertEqual(self.client.post('/api/auth/verify-email',json={'token':verify_token}).status_code,200)
            self.assertEqual(self.client.post('/api/auth/verify-email',json={'token':verify_token}).status_code,400)
            known=self.client.post('/api/auth/forgot-password',json={'email':'a@example.com'})
            unknown=self.client.post('/api/auth/forgot-password',json={'email':'unknown@example.com'})
            self.assertEqual(known.json(),unknown.json())
            self.assertEqual(len(captured),1)
            token=captured[0][2]
            with closing(storage.connect()) as db:
                self.assertNotEqual(db.execute('SELECT token_hash FROM account_tokens').fetchone()[0],token)
            result=self.client.post('/api/auth/reset-password',json={'token':token,'new_password':NEW_PASSWORD})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.client.get('/api/state').status_code,401)
            self.assertEqual(self.client.post('/api/auth/reset-password',json={'token':token,'new_password':PASSWORD}).status_code,400)
            self.assertEqual(self.login(password=PASSWORD).status_code,401)
            self.assertEqual(self.login(password=NEW_PASSWORD).status_code,200)

    def test_expired_tokens_and_unverified_email_cannot_reset(self):
        auth=self.register()
        token=accounts.make_email_token(auth['user']['id'],'reset','a@example.com')
        with closing(storage.connect()) as db,db:
            db.execute('UPDATE account_tokens SET expires_at=0')
        self.assertEqual(self.client.post('/api/auth/reset-password',json={'token':token,'new_password':NEW_PASSWORD}).status_code,400)
        with patch.object(server.mailer,'configured',return_value=True),patch.object(server.mailer,'send_token') as send:
            self.client.post('/api/auth/forgot-password',json={'email':'a@example.com'})
            send.assert_not_called()

    def test_change_password_revokes_all_sessions(self):
        self.register()
        with TestClient(server.app) as other:
            self.assertEqual(self.login(client=other).status_code,200)
            response=self.client.post('/api/auth/change-password',json={'current_password':PASSWORD,'new_password':NEW_PASSWORD})
            self.assertEqual(response.status_code,200)
            self.assertEqual(other.get('/api/state').status_code,401)
            self.assertEqual(self.client.get('/api/state').status_code,401)

    def test_binding_new_email_requires_current_password(self):
        auth=self.register()
        with patch.object(server.mailer,'configured',return_value=True),patch.object(server.mailer,'send_token') as send:
            self.assertEqual(self.client.post('/api/auth/verify-email/request',json={'email':'new@example.com'}).status_code,403)
            self.assertEqual(self.client.post('/api/auth/verify-email/request',json={'email':'new@example.com','current_password':PASSWORD}).status_code,200)
            token=send.call_args.args[2]
            self.assertEqual(accounts.public_user(auth['user']['id'])['email'],'a@example.com')
            self.client.post('/api/auth/verify-email',json={'token':token})
            self.assertEqual(accounts.public_user(auth['user']['id'])['email'],'new@example.com')

    def test_rate_limit_and_weak_password(self):
        result=self.client.post('/api/auth/register',json={'username':'weak_user','email':'weak@example.com','password':'short'},headers={'X-Xuexu-Request':'1'})
        self.assertEqual(result.status_code,400)
        for _ in range(10):accounts.throttle('limited-key')
        with self.assertRaises(accounts.AccountError) as error:accounts.throttle('limited-key')
        self.assertEqual(error.exception.status,429)


class MigrationTests(unittest.TestCase):
    def test_legacy_data_is_backed_up_and_never_given_to_first_registration(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(storage,'DB_PATH',Path(tmp)/'old.sqlite3'):
            initial=default_state()
            initial['profile']['nickname']='Legacy owner'
            with closing(sqlite3.connect(storage.DB_PATH)) as db, db:
                db.executescript('CREATE TABLE app_settings(id INTEGER PRIMARY KEY,profile_json TEXT,semester_json TEXT,preferences_json TEXT,draft_json TEXT,revision INTEGER); CREATE TABLE courses(id TEXT,name TEXT,teacher TEXT,room TEXT,day INTEGER,start_time TEXT,end_time TEXT,week_from INTEGER,week_to INTEGER,parity TEXT); CREATE TABLE events(id TEXT,name TEXT,event_date TEXT,start_time TEXT,end_time TEXT,type TEXT,done INTEGER); CREATE TABLE chat_messages(position INTEGER,role TEXT,message TEXT);')
                db.execute('INSERT INTO app_settings VALUES (1,?,?,?,?,0)',(*(json.dumps(initial[k]) for k in ('profile','semester','preferences')),None))
            storage.initialize_database()
            self.assertEqual(len(list(Path(tmp).glob('*.before-accounts-*.sqlite3'))),1)
            user_id=accounts.create_user('first_user',PASSWORD,'first@example.com')
            self.assertNotEqual(storage.read_state(user_id)['profile']['nickname'],'Legacy owner')
            self.assertEqual(storage.read_legacy_state()['profile']['nickname'],'Legacy owner')
            storage.initialize_database()
            self.assertEqual(len(list(Path(tmp).glob('*.before-accounts-*.sqlite3'))),1)


if __name__=='__main__':
    unittest.main(verbosity=2)
