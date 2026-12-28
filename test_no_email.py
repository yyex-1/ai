"""Default username-only mode, using synthetic users and temporary databases."""
from contextlib import closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import accounts
import config
import mailer
import server
import storage

PASSWORD = 'synthetic password for testing'
NEW_PASSWORD = 'another synthetic testing password'


class UsernameOnlyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # No feature flag: test the actual shipped default.
        env = patch.dict(os.environ, {'STUDY_ENV_FILE': ''}, clear=True)
        env.start(); self.addCleanup(env.stop)
        database = patch.object(storage, 'DB_PATH', Path(temp.name) / 'test.sqlite3')
        database.start(); self.addCleanup(database.stop)
        self.client = TestClient(server.app)
        self.client.__enter__(); self.addCleanup(self.client.__exit__, None, None, None)
        self.client.headers['X-Xuexu-Request'] = '1'

    def register(self, name='user_a', client=None):
        client = client or self.client
        reply = client.post('/api/auth/register', json={'username':name, 'password':PASSWORD},
                            headers={'X-Xuexu-Request':'1'})
        self.assertEqual(reply.status_code, 200, reply.text)
        client.headers.update({'X-Xuexu-Request':'1','X-CSRF-Token':reply.json()['csrf_token']})
        return reply.json()

    def test_username_registration_login_logout_and_isolation(self):
        auth = self.register()
        self.assertIsNone(auth['user']['email'])
        self.assertFalse(auth['email_auth_enabled'])
        state = self.client.get('/api/state').json()
        state['profile']['nickname'] = 'Private synthetic A'
        self.assertEqual(self.client.put('/api/state',json=state).status_code,200)
        with TestClient(server.app) as second:
            self.register('user_b',second)
            self.assertNotEqual(second.get('/api/state').json()['profile']['nickname'],'Private synthetic A')
            self.assertNotIn('Private synthetic A',second.get('/api/state?user_id='+str(auth['user']['id'])).text)
        self.assertEqual(self.client.post('/api/auth/logout',json={}).status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'identifier':'USER_A','password':PASSWORD}).status_code,200)
        self.assertEqual(self.client.get('/api/state').json()['profile']['nickname'],'Private synthetic A')

    def test_existing_email_record_is_preserved_but_login_uses_username(self):
        uid = accounts.create_user('existing_user', PASSWORD, 'existing@example.com')
        with closing(storage.connect()) as db, db:
            db.execute('UPDATE users SET email_verified=1 WHERE id=?',(uid,))
        failed = self.client.post('/api/auth/login',json={'identifier':'existing@example.com','password':PASSWORD})
        self.assertEqual(failed.status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'identifier':'existing_user','password':PASSWORD}).status_code,200)
        self.assertEqual(accounts.public_user(uid)['email'],'existing@example.com')
        self.assertTrue(accounts.public_user(uid)['email_verified'])

    def test_email_endpoints_cannot_send_or_consume_existing_tokens(self):
        uid = self.register()['user']['id']
        token = accounts.make_email_token(uid,'verify','unused@example.com')
        with closing(storage.connect()) as db:
            before = {table:db.execute('SELECT * FROM '+table).fetchall()
                      for table in ('users','account_tokens','sessions','rate_limits')}
        with patch.object(mailer,'send_token') as send, patch.object(mailer,'send_reset_notice') as notice:
            for route,data in [('verify-email/request',{'email':'unused@example.com'}),
                               ('verify-email',{'token':token}),
                               ('forgot-password',{'email':'unused@example.com'}),
                               ('reset-password',{'token':token,'new_password':NEW_PASSWORD})]:
                result = self.client.post('/api/auth/'+route,json=data)
                self.assertEqual(result.status_code,403)
                self.assertIn('已停用',result.json()['error'])
            send.assert_not_called(); notice.assert_not_called()
        with closing(storage.connect()) as db:
            for table,rows in before.items():
                self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM '+table)], [tuple(row) for row in rows])

    def test_stale_smtp_configuration_cannot_enable_mail(self):
        with patch.dict(os.environ,{'SMTP_HOST':'smtp.example.com','SMTP_FROM':'test@example.com',
                                    'PUBLIC_BASE_URL':'http://localhost:8765'}):
            self.assertFalse(config.email_auth_enabled())
            self.assertFalse(mailer.configured())
            with patch.object(mailer.smtplib,'SMTP') as smtp, patch.object(mailer.smtplib,'SMTP_SSL') as ssl:
                with self.assertRaises(RuntimeError):
                    mailer.send_message('unused@example.com','Synthetic subject','Synthetic body')
                smtp.assert_not_called(); ssl.assert_not_called()
            self.assertEqual(self.client.get('/api/auth/config').json(),{
                'email_auth_enabled':False,'mail_configured':False,'registration_open':True})

    def test_change_password_revokes_all_sessions_without_changing_data(self):
        self.register()
        state = self.client.get('/api/state').json()
        state['profile']['nickname'] = 'Password change keeps data'
        self.assertEqual(self.client.put('/api/state',json=state).status_code,200)
        saved = self.client.get('/api/state').json()
        with TestClient(server.app) as other:
            other.post('/api/auth/login',json={'identifier':'user_a','password':PASSWORD},headers={'X-Xuexu-Request':'1'})
            invalid = self.client.post('/api/auth/change-password',json={'current_password':'wrong','new_password':NEW_PASSWORD})
            self.assertEqual(invalid.status_code,401)
            self.assertEqual(self.client.get('/api/state').json(),saved)
            self.assertEqual(self.client.post('/api/auth/change-password',json={'current_password':PASSWORD,'new_password':NEW_PASSWORD}).status_code,200)
            self.assertEqual(other.get('/api/state').status_code,401)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'identifier':'user_a','password':PASSWORD}).status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'identifier':'user_a','password':NEW_PASSWORD}).status_code,200)
        self.assertEqual(self.client.get('/api/state').json(),saved)

    def test_campus_registration_limit_still_protects_each_username(self):
        encoded = accounts.hash_password(PASSWORD)
        with patch.object(accounts,'hash_password',return_value=encoded):
            for i in range(50):
                self.register('classmate_'+str(i))
            for _ in range(4):
                self.assertEqual(self.client.post('/api/auth/register',json={'username':'classmate_0','password':PASSWORD}).status_code,409)
            self.assertEqual(self.client.post('/api/auth/register',json={'username':'CLASSMATE_0','password':PASSWORD}).status_code,429)

    def test_email_parameter_rejected_and_registration_can_be_closed(self):
        result = self.client.post('/api/auth/register',json={'username':'user_a','email':'test@example.com','password':PASSWORD})
        self.assertEqual(result.status_code,400)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0],0)
        with patch.dict(os.environ,{'REGISTRATION_OPEN':'false'}):
            self.assertEqual(self.client.post('/api/auth/register',json={'username':'user_a','password':PASSWORD}).status_code,403)


if __name__ == '__main__':
    unittest.main()
