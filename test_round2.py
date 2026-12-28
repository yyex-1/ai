"""Round two regressions. Every database and mail transport is isolated."""
import copy
from contextlib import closing
import io
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
import accounts
import config
import mailer
from proxy_security import TrustedProxyMiddleware
import server
import storage

PASSWORD='test only password phrase 123'


class RoundTwoTests(unittest.TestCase):
    def setUp(self):
        # Historical email regressions use explicit opt-in, never the default.
        self.email_mode=patch.dict(os.environ,{'EMAIL_AUTH_ENABLED':'true'})
        self.email_mode.start();self.addCleanup(self.email_mode.stop)
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patch=patch.object(storage,'DB_PATH',Path(self.temp.name)/'test.sqlite3')
        self.patch.start();self.addCleanup(self.patch.stop)
        self.client=TestClient(server.app)
        self.client.__enter__();self.addCleanup(self.client.__exit__,None,None,None)
        reply=self.client.post('/api/auth/register',json={'username':'round2_user','email':'user@example.com','password':PASSWORD},
                               headers={'X-Xuexu-Request':'1'})
        self.assertEqual(reply.status_code,200)
        self.uid=reply.json()['user']['id']
        self.client.headers.update({'X-Xuexu-Request':'1','X-CSRF-Token':reply.json()['csrf_token']})

    def state(self):
        return self.client.get('/api/state').json()

    def save(self,state,status=200):
        response=self.client.put('/api/state',json=state)
        self.assertEqual(response.status_code,status,response.text)
        return response.json().get('state')

    def event(self,id='event-a',start='18:00',end='19:00',date='2026-12-09',**extra):
        return {'id':id,'name':'Synthetic event','date':date,'start':start,'end':end,'done':False,'type':'study',**extra}

    def test_half_hours_save_and_invalid_values_are_atomic(self):
        state=self.state();state['preferences']['limit']=1.5
        saved=self.save(state)
        self.assertEqual(self.state()['preferences']['limit'],1.5)
        for invalid in (0,0.25,1.2,12.5,True,'1.5',None):
            with self.subTest(value=invalid):
                broken=copy.deepcopy(saved);broken['preferences']['limit']=invalid
                broken['profile']['nickname']='must not persist'
                self.save(broken,400)
                self.assertEqual(self.state(),saved)
        for valid in (0.5,12):
            saved['preferences']['limit']=valid;saved=self.save(saved)

    def test_direct_event_create_edit_self_touching_and_done(self):
        state=self.state();state['events']=[self.event()];saved=self.save(state)
        saved['events'][0]['name']='Changed title';saved=self.save(saved)
        # Same event must not conflict with itself.
        saved['events'][0].update(start='18:15',end='19:15');saved=self.save(saved)
        candidate=copy.deepcopy(saved);candidate['events'].append(self.event('b','19:00','20:00'))
        self.save(candidate,400);self.assertEqual(self.state(),saved)
        candidate=copy.deepcopy(saved);candidate['events'].append(self.event('b','19:15','20:00'))
        saved=self.save(candidate)  # Adjacent boundaries are allowed.
        saved['events'][0]['done']=True;saved=self.save(saved)
        saved['events'][1].update(start='18:30',end='19:00');saved=self.save(saved)
        # Existing completion semantics are preserved, not made stricter.
        saved['events'][0]['done']=False;saved=self.save(saved)
        saved['profile']['nickname']='Unrelated edit';self.save(saved)

    def test_edit_into_another_unfinished_event_is_atomic(self):
        state=self.state();state['events']=[self.event(),self.event('b','20:00','21:00')]
        saved=self.save(state);broken=copy.deepcopy(saved)
        broken['events'][1].update(start='18:30',end='19:30')
        self.save(broken,400);self.assertEqual(self.state(),saved)

    def test_course_weeks_parity_and_outside_semester(self):
        state=self.state();state['semester']={'name':'Synthetic semester','start':'2026-09-07','weeks':18}
        state['courses']=[{'id':'c','name':'Synthetic course','teacher':'','room':'','day':3,
                          'start':'18:00','end':'19:00','from':1,'to':3,'parity':'odd'}]
        saved=self.save(state)
        for date,status in [('2026-09-09',400),('2026-09-16',200),('2026-09-23',400),('2026-09-30',200),('2026-09-02',200)]:
            with self.subTest(date=date):
                candidate=copy.deepcopy(saved);candidate['events']=[self.event(date=date)]
                result=self.save(candidate,status)
                if result:saved=result
                else:self.assertEqual(self.state(),saved)

    def test_course_edit_can_keep_preexisting_event_but_new_event_cannot_overlap(self):
        state=self.state();state['semester']={'name':'Synthetic semester','start':'2026-09-07','weeks':18}
        state['events']=[self.event()];saved=self.save(state)
        saved['courses']=[{'id':'c','name':'Synthetic course','teacher':'','room':'','day':3,
                          'start':'18:00','end':'19:00','from':1,'to':18,'parity':'all'}]
        saved=self.save(saved)  # Matches existing confirmed course-edit behavior.
        saved['profile']['nickname']='Still editable';saved=self.save(saved)
        broken=copy.deepcopy(saved);broken['events'].append(self.event('b','18:30','18:45'))
        self.save(broken,400)

    def test_fifty_registrations_share_ip_but_target_and_ip_abuse_are_limited(self):
        # This test targets throttling policy. Expensive hash performance is tested separately.
        encoded=accounts.hash_password(PASSWORD)
        with patch.object(accounts,'hash_password',return_value=encoded):
            for i in range(50):
                reply=self.client.post('/api/auth/register',json={'username':f'classmate_{i}',
                    'email':f'classmate_{i}@example.com','password':PASSWORD})
                self.assertEqual(reply.status_code,200,reply.text)
            for i in range(5):
                reply=self.client.post('/api/auth/register',json={'username':f'abuse_{i}',
                    'email':'repeat@example.com','password':PASSWORD})
                self.assertIn(reply.status_code,(200,409))
            reply=self.client.post('/api/auth/register',json={'username':'abuse_6','email':'repeat@example.com','password':PASSWORD})
            self.assertEqual(reply.status_code,429)
            for i in range(19):
                self.client.post('/api/auth/register',json={'username':'bad name','email':f'bad_{i}@example.com','password':PASSWORD})
            reply=self.client.post('/api/auth/register',json={'username':'last_valid','email':'last@example.com','password':PASSWORD})
            self.assertEqual(reply.status_code,429)

    def test_closed_registration(self):
        with patch.dict(os.environ,{'REGISTRATION_OPEN':'false'}):
            self.assertFalse(self.client.get('/api/auth/config').json()['registration_open'])
            self.assertEqual(self.client.post('/api/auth/register',json={}).status_code,403)

    def test_known_unknown_and_unverified_reset_have_same_public_response(self):
        with closing(storage.connect()) as db,db:
            db.execute('UPDATE users SET email_verified=1 WHERE id=?',(self.uid,))
        with patch.object(mailer,'configured',return_value=True),patch.object(mailer,'send_token') as valid,patch.object(mailer,'send_reset_notice') as notice:
            known=self.client.post('/api/auth/forgot-password',json={'email':'user@example.com'})
            unknown=self.client.post('/api/auth/forgot-password',json={'email':'unknown@example.com'})
            self.assertEqual(known.status_code,200);self.assertEqual(known.json(),unknown.json())
            self.assertEqual(valid.call_count,1);self.assertEqual(notice.call_count,1)
        with closing(storage.connect()) as db,db:
            db.execute('UPDATE users SET email_verified=0 WHERE id=?',(self.uid,))
        with patch.object(mailer,'configured',return_value=True),patch.object(mailer,'send_token') as valid,patch.object(mailer,'send_reset_notice') as notice:
            reply=self.client.post('/api/auth/forgot-password',json={'email':'user@example.com'})
            self.assertEqual(reply.json(),known.json());valid.assert_not_called();notice.assert_called_once()

    def test_real_transport_failure_status_does_not_reveal_registered_email(self):
        with closing(storage.connect()) as db,db:db.execute('UPDATE users SET email_verified=1 WHERE id=?',(self.uid,))
        captured=io.StringIO();handler=logging.StreamHandler(captured);logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler,handler)
        secret='do-not-log-provider-secret'
        with patch.object(mailer,'configured',return_value=True),patch.object(mailer,'send_token',side_effect=RuntimeError(secret)),patch.object(mailer,'send_reset_notice',side_effect=RuntimeError(secret)):
            known=self.client.post('/api/auth/forgot-password',json={'email':'user@example.com'})
            unknown=self.client.post('/api/auth/forgot-password',json={'email':'unknown@example.com'})
            self.assertEqual(known.status_code,503);self.assertEqual(known.json(),unknown.json())
        self.assertNotIn(secret,captured.getvalue());self.assertNotIn(secret,known.text)

    def test_failed_resend_keeps_previous_link(self):
        old=accounts.make_email_token(self.uid,'verify','user@example.com')
        with patch.object(mailer,'configured',return_value=True),patch.object(mailer,'send_token',side_effect=OSError('sensitive error')):
            response=self.client.post('/api/auth/verify-email/request',json={})
            self.assertEqual(response.status_code,503)
        self.assertEqual(self.client.post('/api/auth/verify-email',json={'token':old}).status_code,200)


class ConfigurationTests(unittest.TestCase):
    def test_explicit_env_and_external_values_win_without_executing_shell(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,{},clear=True):
            path=Path(temp)/'.env'
            path.write_text('APP_ENV=development\nSMTP_PASSWORD="literal # $value"\nPUBLIC_BASE_URL=http://localhost:9\n',encoding='utf-8')
            os.environ['APP_ENV']='production'
            self.assertTrue(config.load_environment(path))
            self.assertEqual(os.environ['APP_ENV'],'production')
            self.assertEqual(os.environ['SMTP_PASSWORD'],'literal # $value')

    def test_bad_env_line_never_echoes_secret(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'.env';path.write_text('secret should not appear',encoding='utf-8')
            with self.assertRaises(ValueError) as error:config.load_environment(path)
            self.assertNotIn('secret',str(error.exception))

    def test_smtp_and_brevo_configuration_fail_closed(self):
        with patch.dict(os.environ,{'EMAIL_AUTH_ENABLED':'true'},clear=True):
            self.assertFalse(mailer.configured())
            os.environ.update(PUBLIC_BASE_URL='http://localhost:9',SMTP_FROM='demo@example.com',SMTP_HOST='smtp.example.com',SMTP_PORT='invalid')
            self.assertFalse(mailer.configured())
            os.environ.update(SMTP_PORT='465',SMTP_SECURITY='ssl')
            self.assertTrue(mailer.configured())
            os.environ.update(MAIL_PROVIDER='brevo')
            self.assertFalse(mailer.configured())
            os.environ['BREVO_API_KEY']='not-a-real-key';self.assertTrue(mailer.configured())

    def test_proxy_trust_and_client_header_spoofing(self):
        async def echo(scope,receive,send):
            body=json.dumps({'client':scope['client'][0],'scheme':scope['scheme']}).encode()
            await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
            await send({'type':'http.response.body','body':body})
        app=TrustedProxyMiddleware(echo,(ipaddress.ip_network('10.0.0.0/24'),))
        for peer,header,expected in [('198.51.100.3','203.0.113.7','198.51.100.3'),
                                     ('10.0.0.5','203.0.113.7','203.0.113.7'),
                                     ('10.0.0.5','192.0.2.9, 203.0.113.7, 10.0.0.8','203.0.113.7'),
                                     ('10.0.0.5','not-an-ip','10.0.0.5')]:
            client=TestClient(app,client=(peer,5000))
            try:
                response=client.get('/',headers={'X-Forwarded-For':header,'X-Forwarded-Proto':'https'})
                self.assertEqual(response.json()['client'],expected)
                self.assertEqual(response.json()['scheme'],'https' if peer=='10.0.0.5' else 'http')
            finally:
                client.close()

    def test_trusting_every_address_is_rejected(self):
        for value in ('*','0.0.0.0/0','::/0'):
            with patch.dict(os.environ,{'TRUSTED_PROXY_IPS':value}),self.assertRaises(ValueError):
                config.trusted_proxies()


class MailTransportTests(unittest.TestCase):
    def setUp(self):
        self.environment=patch.dict(os.environ,{
            'EMAIL_AUTH_ENABLED':'true',
            'MAIL_PROVIDER':'smtp','PUBLIC_BASE_URL':'http://localhost:8766',
            'SMTP_HOST':'smtp.example.com','SMTP_PORT':'465','SMTP_SECURITY':'ssl',
            'SMTP_FROM':'sender@example.com','SMTP_USERNAME':'sender@example.com',
            'SMTP_PASSWORD':'synthetic-authorization-code',
        },clear=True)
        self.environment.start();self.addCleanup(self.environment.stop)

    def test_smtp_ssl_uses_timeout_and_checks_recipient_acceptance(self):
        with patch.object(mailer.smtplib,'SMTP_SSL') as smtp:
            connection=smtp.return_value.__enter__.return_value
            connection.send_message.return_value={}
            mailer.send_token('receiver@example.com','verify','synthetic-token')
            self.assertEqual(smtp.call_args.kwargs['timeout'],10)
            self.assertIn('context',smtp.call_args.kwargs)
            connection.login.assert_called_once_with('sender@example.com','synthetic-authorization-code')
            message=connection.send_message.call_args.args[0]
            self.assertIn('/#verify-token=synthetic-token',message.get_content())
            self.assertNotIn('synthetic-authorization-code',message.get_content())
            connection.send_message.return_value={'receiver@example.com':(550,b'rejected')}
            with self.assertRaises(RuntimeError):
                mailer.send_reset_notice('receiver@example.com')

    def test_starttls_happens_before_login_and_send(self):
        os.environ.update(SMTP_SECURITY='starttls',SMTP_PORT='587')
        with patch.object(mailer.smtplib,'SMTP') as smtp:
            connection=smtp.return_value.__enter__.return_value
            connection.send_message.return_value={}
            mailer.send_reset_notice('receiver@example.com')
            self.assertEqual([c[0] for c in connection.method_calls],['starttls','login','send_message'])

    def test_brevo_uses_only_fixed_https_endpoint_and_no_secret_in_body(self):
        os.environ.update(MAIL_PROVIDER='brevo',BREVO_API_KEY='synthetic-api-secret')
        response=MagicMock(status=201)
        response.read.return_value=b'{"messageId":"test-only"}'
        opener=MagicMock();opener.open.return_value.__enter__.return_value=response
        with patch.object(mailer.urllib.request,'build_opener',return_value=opener) as build:
            mailer.send_token('receiver@example.com','reset','test-token')
        self.assertIsInstance(build.call_args.args[0],mailer.NoRedirect)
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.brevo.com/v3/smtp/email')
        self.assertEqual(opener.open.call_args.kwargs['timeout'],10)
        self.assertNotIn(b'synthetic-api-secret',request.data)
        self.assertIn('synthetic-api-secret',dict(request.header_items()).values())

    def test_brevo_rejects_unconfirmed_response_and_redirect(self):
        os.environ.update(MAIL_PROVIDER='brevo',BREVO_API_KEY='synthetic-api-secret')
        response=MagicMock(status=201);response.read.return_value=b'{}'
        opener=MagicMock();opener.open.return_value.__enter__.return_value=response
        with patch.object(mailer.urllib.request,'build_opener',return_value=opener),self.assertRaises(RuntimeError):
            mailer.send_reset_notice('receiver@example.com')
        with self.assertRaises(RuntimeError):
            mailer.NoRedirect().redirect_request(None,None,302,'found',{},'https://unrelated.example.com')

    def test_plaintext_mail_is_not_allowed(self):
        os.environ['SMTP_SECURITY']='none'
        with patch.object(mailer.smtplib,'SMTP') as smtp,self.assertRaises(RuntimeError):
            mailer.send_reset_notice('receiver@example.com')
        smtp.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
