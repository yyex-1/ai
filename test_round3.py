"""Round-three acceptance checks; every test has a fresh isolated DB and files."""
import concurrent.futures
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

from fastapi.testclient import TestClient
import attachments
import backup_bundle
import course_import
import server
import storage

PASSWORD='synthetic round three password'
HEADER=','.join(course_import.HEADERS)+'\n'
ROW='示例课程,周一,08:00,09:00,1,18,每周,示例教师,示例教室\n'


class RoundThreeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'STUDY_ENV_FILE':''},clear=True);self.env.start();self.addCleanup(self.env.stop)
        self.db=patch.object(storage,'DB_PATH',self.root/'test.sqlite3');self.db.start();self.addCleanup(self.db.stop)
        self.client=TestClient(server.app);self.client.__enter__();self.addCleanup(self.client.__exit__,None,None,None)
        self.auth=self.register(self.client,'round3_a')

    def register(self,client,name,role='student'):
        r=client.post('/api/auth/register',json={'username':name,'password':PASSWORD,'role':role},headers={'X-Xuexu-Request':'1'})
        self.assertEqual(r.status_code,200,r.text)
        client.headers.update({'X-Xuexu-Request':'1','X-CSRF-Token':r.json()['csrf_token']})
        return r.json()

    def upload(self,data=None,name='示例.csv',client=None,status=200):
        r=(client or self.client).post('/api/files',content=data if data is not None else (HEADER+ROW).encode(),
            headers={'Content-Type':'application/octet-stream','X-File-Name':quote(name)})
        self.assertEqual(r.status_code,status,r.text)
        return r.json().get('file',r.json())

    def state(self):return self.client.get('/api/state').json()

    def term(self):
        state=self.state();state['semester']={'name':'测试秋学期','start':'2026-09-07','weeks':18}
        r=self.client.put('/api/state',json=state);self.assertEqual(r.status_code,200,r.text)
        return self.client.get('/api/semesters').json()['current_id']

    def preview(self,data=None,term=None):
        term=term or self.term();file=self.upload(data)
        r=self.client.post('/api/courses/import/preview',json={'file_id':file['id'],'semester_id':term,'revision':self.state()['revision']})
        self.assertEqual(r.status_code,200,r.text);return r.json()

    def plan(self,preview,choices=None):
        r=self.client.post('/api/courses/import/plan',json={'preview_id':preview['preview_id'],'choices':choices or {}})
        self.assertEqual(r.status_code,200,r.text);return r.json()

    def commit(self,plan,**kwargs):
        r=self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id'],**kwargs})
        self.assertEqual(r.status_code,200,r.text);return r.json()

    def test_file_formats_preview_and_download(self):
        from PIL import Image
        from pypdf import PdfWriter
        for fmt,ext in [('JPEG','jpg'),('PNG','png'),('WEBP','webp')]:
            buf=io.BytesIO();Image.new('RGB',(12,12),'purple').save(buf,format=fmt)
            item=self.upload(buf.getvalue(),'image.'+ext)
            response=self.client.get('/api/files/'+item['id']+'/preview');self.assertEqual(response.status_code,200)
            self.assertEqual(response.content,buf.getvalue())
        buf=io.BytesIO();pdf=PdfWriter();pdf.add_blank_page(width=100,height=100);pdf.write(buf)
        item=self.upload(buf.getvalue(),'sample.pdf')
        self.assertEqual(self.client.get('/api/files/'+item['id']+'/preview').status_code,415)
        r=self.client.get('/api/files/'+item['id']+'/download');self.assertEqual(r.content,buf.getvalue());self.assertIn('attachment',r.headers['content-disposition'])
        item=self.upload((HEADER+ROW).encode('gb18030'))
        r=self.client.get('/api/files/'+item['id']+'/preview');self.assertEqual(r.json()['encoding'],'GB18030')
        self.assertEqual(r.json()['rows'][1][0],'示例课程')

    def test_known_unpatched_sqlite_is_blocked_for_production(self):
        import config
        from hosting_preflight import wal_version_safe
        for version in ('3.49.1','3.51.2','3.50.6','3.44.5'):
            self.assertFalse(wal_version_safe(version))
        for version in ('3.51.3','3.52.0','3.50.7','3.44.6'):
            self.assertTrue(wal_version_safe(version))
        with patch.dict(os.environ,{'APP_ENV':'production','PUBLIC_BASE_URL':'https://example.test','ALLOWED_HOSTS':'example.test'}):
            with patch('hosting_preflight.wal_version_safe',return_value=False),self.assertRaisesRegex(ValueError,'SQLite'):
                config.validate_runtime()
            with patch('hosting_preflight.wal_version_safe',return_value=True):
                config.validate_runtime()

    def test_file_ownership_including_teacher_and_unauthenticated(self):
        item=self.upload()
        with TestClient(server.app) as other:
            self.register(other,'teacher_b','teacher')
            self.assertEqual(other.get('/api/files').json()['files'],[])
            for op,suffix in [('get','download'),('get','preview'),('delete','')]:
                r=other.request(op.upper(),'/api/files/'+item['id']+('/'+suffix if suffix else ''),**({'json':{}} if op=='delete' else {}))
                self.assertEqual(r.status_code,404)
        with TestClient(server.app) as anonymous:
            self.assertEqual(anonymous.get('/api/files/'+item['id']+'/download').status_code,401)
        self.assertEqual(self.client.get('/api/files/'+item['id']+'/download').status_code,200)

    def test_invalid_uploads_clean_up_and_never_use_name_as_path(self):
        for name in ['../a.csv','C:\\a.csv','a\n.csv','x\u202e.csv','evil.html']:
            self.upload(name=name,status=415 if name=='evil.html' else 400)
        for name,data in [('fake.png',b'not image'),('fake.pdf',b'%PDF-1.7\ninvalid'),('fake.csv',b'a,\x00')]:
            self.upload(data,name,status=415)
        self.upload(b'',status=400)
        self.assertEqual(self.client.get('/api/files').json()['quota']['used'],0)
        self.assertEqual(list((attachments.root()/'objects').iterdir()),[])
        self.assertEqual(list((attachments.root()/'pending').iterdir()),[])

    def test_single_personal_site_quotas_and_delete_release(self):
        size=len((HEADER+ROW).encode())
        with patch.dict(os.environ,{'FILE_MAX_BYTES':str(size),'USER_FILE_QUOTA_BYTES':str(size),'SITE_FILE_QUOTA_BYTES':str(size)}):
            self.upload((HEADER+ROW+'x').encode(),status=413)
            item=self.upload();self.upload(status=413)
            with TestClient(server.app) as second:
                self.register(second,'quota_b');self.upload(client=second,status=413)
            self.assertEqual(self.client.request('DELETE','/api/files/'+item['id'],json={}).status_code,200)
            self.assertEqual(self.client.get('/api/files').json()['quota']['used'],0);self.upload()

    def test_concurrent_quota_reservations_do_not_overbook(self):
        uid=self.auth['user']['id']
        with patch.dict(os.environ,{'FILE_MAX_BYTES':'100','USER_FILE_QUOTA_BYTES':'100','SITE_FILE_QUOTA_BYTES':'100'}):
            def reserve(_):
                try:return attachments.begin_upload(uid,'one.csv',60)[0]
                except attachments.FileError:return None
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                ids=list(pool.map(reserve,range(10)))
            self.assertEqual(len([i for i in ids if i]),1)
            for identifier in ids:
                if identifier:attachments.abort_upload(identifier,uid)

    def test_interrupted_and_failed_upload_recovery(self):
        uid=self.auth['user']['id'];identifier,_=attachments.begin_upload(uid,'broken.csv',100)
        attachments.path_for(identifier,True).write_bytes(b'a,b')
        with closing(storage.connect()) as db,db:db.execute('UPDATE attachments SET created_at=? WHERE id=?',(int(time.time())-4000,identifier))
        attachments.recover();self.assertFalse(attachments.path_for(identifier,True).exists())
        item=self.upload()
        original=Path.unlink
        def fail(path,*args,**kwargs):
            if path.name==item['id']:raise PermissionError('synthetic failure')
            return original(path,*args,**kwargs)
        with patch.object(Path,'unlink',fail):
            r=self.client.request('DELETE','/api/files/'+item['id'],json={});self.assertEqual(r.status_code,503)
        self.assertGreater(self.client.get('/api/files').json()['quota']['used'],0)
        attachments.recover();self.assertEqual(self.client.get('/api/files').json()['quota']['used'],0)

    def test_backend_reinitialize_retains_files_and_account(self):
        item=self.upload()
        with TestClient(server.app) as restarted:
            result=restarted.post('/api/auth/login',json={'identifier':'round3_a','password':PASSWORD},headers={'X-Xuexu-Request':'1'})
            self.assertEqual(result.status_code,200)
            self.assertEqual(restarted.get('/api/files/'+item['id']+'/download').content,(HEADER+ROW).encode())

    def test_csv_cancel_and_preview_never_write_courses(self):
        term=self.term();before=self.state();preview=self.preview(term=term);plan=self.plan(preview)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.client.request('DELETE','/api/courses/import/'+plan['plan_id'],json={}).status_code,200)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,404)

    def test_csv_exact_repeat_idempotent_confirmation_and_same_name_other_time(self):
        term=self.term();preview=self.preview((HEADER+ROW+ROW.replace('08:00,09:00','10:00,11:00')).encode(),term)
        plan=self.plan(preview);first=self.commit(plan);self.assertEqual(first['changed'],2)
        self.assertEqual(self.commit(plan),first);self.assertEqual(len(self.state()['courses']),2)
        again=self.preview((HEADER+ROW+ROW.replace('08:00,09:00','10:00,11:00')).encode(),term)
        repeated=self.commit(self.plan(again));self.assertEqual(repeated['changed'],0);self.assertEqual(len(self.state()['courses']),2)

    def test_csv_error_rows_are_explained_and_atomic(self):
        preview=self.preview((HEADER+ROW+ROW.replace('08:00','第1节')).encode())
        self.assertTrue(preview['has_errors']);self.assertEqual(preview['rows'][1]['line'],3)
        self.assertEqual(preview['rows'][1]['errors'][0]['field'],'开始时间')
        r=self.client.post('/api/courses/import/plan',json={'preview_id':preview['preview_id']});self.assertEqual(r.status_code,400)
        self.assertEqual(self.state()['courses'],[])

    def test_csv_parity_disjoint_weeks_and_encoding(self):
        rows=ROW.replace('每周','单周')+ROW.replace('每周','双周')
        preview=self.preview((HEADER+rows).encode('gb18030'))
        self.assertEqual(preview['encoding'],'GB18030');self.assertEqual(self.commit(self.plan(preview))['changed'],2)

    def test_manual_change_shows_diff_and_requires_explicit_replace(self):
        term=self.term();self.commit(self.plan(self.preview(term=term)))
        state=self.state();state['courses'][0]['start']='10:00';state['courses'][0]['end']='11:00'
        self.assertEqual(self.client.put('/api/state',json=state).status_code,200)
        preview=self.preview(term=term);entry=preview['rows'][0]
        self.assertIn('手动修改',entry['conflicts'][0]['reason'])
        plan=self.plan(preview,{'2':{'action':'replace','replace_ids':[entry['conflicts'][0]['course']['id']]}})
        self.assertEqual(self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,400)
        self.assertEqual(self.state()['courses'][0]['start'],'10:00')
        self.commit(plan,confirm_replace=True);self.assertEqual(len(self.state()['courses']),1);self.assertEqual(self.state()['courses'][0]['start'],'08:00')

    def test_plans_are_immutable_and_stale_revision_rejected(self):
        preview=self.preview();original=self.plan(preview);skipped=self.plan(preview,{'2':{'action':'skip'}})
        self.assertEqual(len(original['changes']),1);self.assertEqual(skipped['changes'],[])
        self.commit(original)
        r=self.client.post('/api/courses/import/confirm',json={'plan_id':skipped['plan_id']});self.assertEqual(r.status_code,409)
        self.assertEqual(len(self.state()['courses']),1)

    def test_import_ownership_deleted_source_and_expiry(self):
        preview=self.preview();plan=self.plan(preview)
        with TestClient(server.app) as other:
            self.register(other,'import_b')
            self.assertEqual(other.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,404)
            self.assertEqual(other.request('DELETE','/api/courses/import/'+plan['plan_id'],json={}).status_code,404)
        with patch.object(course_import.time,'time',return_value=time.time()+3600):
            self.assertEqual(self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,409)
        item=self.client.get('/api/files').json()['files'][0]
        self.client.request('DELETE','/api/files/'+item['id'],json={})
        self.assertEqual(self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,404)
        self.assertEqual(self.state()['courses'],[])

    def test_multi_semester_history_and_backend_date_conflict(self):
        old=self.term();self.commit(self.plan(self.preview(term=old)))
        state=self.state();event={'id':'free','name':'保留日程','date':'2026-12-10','start':'18:00','end':'19:00','type':'personal','done':False}
        state['events']=[event];self.client.put('/api/state',json=state)
        r=self.client.post('/api/semesters',json={'semester':{'name':'测试春学期','start':'2027-02-22','weeks':18},'revision':self.state()['revision']});self.assertEqual(r.status_code,200,r.text)
        new=r.json()['id']
        r=self.client.post('/api/semesters/'+new+'/select',json={'revision':self.state()['revision'],'confirm':True});self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.state()['courses'],[]);self.assertEqual(self.state()['events'],[event])
        terms=self.client.get('/api/semesters').json();self.assertEqual(len(terms['semesters']),2)
        self.assertEqual(len(next(t for t in terms['semesters'] if t['id']==old)['courses']),1)
        # Import another time into history without switching the default term.
        self.commit(self.plan(self.preview((HEADER+ROW.replace('08:00,09:00','10:00,11:00')).encode(),old)))
        self.assertEqual(self.client.get('/api/semesters').json()['current_id'],new)
        state=self.state();state['events'].append({**event,'id':'overlap','date':'2026-09-07','start':'08:30','end':'09:30'})
        self.assertEqual(self.client.put('/api/state',json=state).status_code,400)
        self.assertEqual(self.state()['events'],[event])
        self.assertEqual(self.client.request('DELETE','/api/semesters/'+new,json={'revision':self.state()['revision'],'confirm':True}).status_code,400)

    def test_import_with_existing_event_needs_separate_confirmation(self):
        term=self.term();state=self.state();state['events']=[{'id':'one','name':'原日程','date':'2026-09-07','start':'08:30','end':'09:30','type':'personal','done':False}]
        self.assertEqual(self.client.put('/api/state',json=state).status_code,200)
        plan=self.plan(self.preview(term=term));self.assertEqual(len(plan['event_conflicts']),1)
        self.assertEqual(self.client.post('/api/courses/import/confirm',json={'plan_id':plan['plan_id']}).status_code,400)
        self.commit(plan,confirm_event_conflicts=True);self.assertEqual(self.state()['events'],state['events'])

    def test_bundle_restores_matching_database_and_attachments(self):
        item=self.upload();self.term()
        out=self.root/'bundle';restored=self.root/'restored'
        backup_bundle.backup(storage.DB_PATH,attachments.root(),out)
        self.assertEqual(backup_bundle.restore(out,restored)['files'],1)
        self.assertEqual((restored/'attachments'/'objects'/item['id']).read_bytes(),(HEADER+ROW).encode())
        with patch.object(storage,'DB_PATH',restored/'data.sqlite3'):
            self.assertEqual(storage.read_state(self.auth['user']['id'])['semester']['name'],'测试秋学期')
        with self.assertRaises(ValueError):backup_bundle.restore(out,restored)
        (out/'objects'/item['id']).write_bytes(b'corrupt')
        with self.assertRaises(ValueError):backup_bundle.restore(out,self.root/'badrestore')
        self.assertFalse((self.root/'badrestore').exists())


if __name__=='__main__':unittest.main()
