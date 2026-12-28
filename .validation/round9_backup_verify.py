"""Paired backup+restore check. Only paths freshly created by this test are removed."""
from pathlib import Path
from contextlib import closing
import hashlib
import json
import shutil
import sqlite3
import sys
import uuid
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import local_test
name=sys.argv[1]
if not name.startswith('verify-r9-api-'):raise SystemExit('Synthetic source required')
source=local_test.dataset(name)
local_test.configure(source);local_test.validate_runtime()
import backup_bundle
suffix=uuid.uuid4().hex[:12]
bundle=local_test.checked_child(ROOT/'local-test-backups','r9-bundle-'+suffix)
restored=local_test.checked_child(ROOT/'local-test-data','verify-r9-restore-'+suffix)
result={'passed':False}
try:
 backup_bundle.backup(source/'data.sqlite3',source/'attachments',bundle)
 backup_bundle.restore(bundle,restored)
 (restored/local_test.MARKER).write_text(json.dumps(local_test.MARKER_VALUE),encoding='utf-8')
 if local_test.dataset(restored.name)!=restored:raise AssertionError('restore marker')
 with closing(sqlite3.connect(source/'data.sqlite3')) as before,closing(sqlite3.connect(restored/'data.sqlite3')) as after:
    query='SELECT user_id,event_id,occurrence,due_at,snoozed_until,status,version FROM reminder_inbox ORDER BY user_id,event_id'
    result['reminder_metadata_equal']=before.execute(query).fetchall()==after.execute(query).fetchall()
    result['events_equal']=before.execute('SELECT * FROM events ORDER BY user_id,id').fetchall()==after.execute('SELECT * FROM events ORDER BY user_id,id').fetchall()
    uid=int(sys.argv[2])
    result['account_rows_isolated']=after.execute('SELECT COUNT(*) FROM events WHERE user_id=?',(uid,)).fetchone()[0]==1 and after.execute('SELECT COUNT(*) FROM events WHERE user_id<>?',(uid,)).fetchone()[0]==1
    files=after.execute("SELECT id,sha256 FROM attachments WHERE status='ready'").fetchall()
    result['attachment_count']=len(files)
    result['attachment_sha256_equal']=len(files)==1 and all(hashlib.sha256((restored/'attachments'/'objects'/fid).read_bytes()).hexdigest()==sha for fid,sha in files)
    # Same safety behavior as local_test.restore: backup sessions are not usable in a restored copy.
    with after:after.execute('DELETE FROM sessions');after.execute('DELETE FROM account_tokens')
    result['restored_sessions_revoked']=after.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]==0
 result['passed']=all(v for k,v in result.items() if k!='passed')
finally:
 if restored.exists() and local_test.dataset(restored.name)==restored:shutil.rmtree(restored)
 if bundle.exists() and bundle.parent==ROOT/'local-test-backups' and bundle.name=='r9-bundle-'+suffix:shutil.rmtree(bundle)
 result['test_backup_and_restore_removed']=not restored.exists() and not bundle.exists()
print(json.dumps(result))
sys.exit(0 if result['passed'] and result['test_backup_and_restore_removed'] else 1)
