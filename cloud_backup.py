"""Paired synthetic PostgreSQL/private-object backup, restore into a NEW schema.

No browser route. Run by the owner offline with server-side configuration.
Never restores into a populated or public schema; never overwrites objects.
"""
import argparse
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import object_store
import pg_backend
import storage

TABLES = ('users','app_settings','courses','events','chat_messages','sessions','account_tokens',
          'model_configs','rate_limits','migrations','attachments','user_semesters','current_semesters',
          'course_import_batches','course_import_sources','agent_requests')


def encoded(value):
    return {'bytes_b64':base64.b64encode(bytes(value)).decode()} if isinstance(value,(bytes,memoryview)) else value


def decoded(value):
    return base64.b64decode(value['bytes_b64'],validate=True) if isinstance(value,dict) and set(value)=={'bytes_b64'} else value


def backup(destination):
    if os.getenv('STORAGE_BACKEND') != 'postgres' or not object_store.enabled():
        raise ValueError('本入口仅用于独立合成PostgreSQL和私有对象存储')
    destination = Path(destination).absolute()
    if destination.exists():
        raise ValueError('备份目标必须为不存在的新目录')
    destination.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='cloud-backup-',dir=destination.parent))
    try:
        (stage/'objects').mkdir()
        with closing(storage.connect()) as db,db:
            # Same schema-wide write lock used by app writes and object deletes.
            rows={table:[{key:encoded(value) for key,value in dict(row).items()} for row in db.execute('SELECT * FROM '+table)] for table in TABLES}
            rows['sessions']=[]
            rows['account_tokens']=[]
            rows['rate_limits']=[]
            rows['attachments']=[row for row in rows['attachments'] if row['status']=='ready']
            rows['course_import_batches']=[row for row in rows['course_import_batches'] if row['status']=='committed']
            files=[]
            for row in rows['attachments']:
                body=object_store.get(row['id'],row['size'],row['sha256'])
                (stage/'objects'/row['id']).write_bytes(body)
                files.append({key:row[key] for key in ('id','size','sha256')})
            data=json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode()
            (stage/'data.json').write_bytes(data)
            manifest={'format':'xuexu-synthetic-pg-1','source_schema':pg_backend.schema_name(),
                      'data_sha256':hashlib.sha256(data).hexdigest(),'files':files,
                      'session_tokens_excluded':True,'api_keys_encrypted_requires_original_encryption_key':True}
            (stage/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf8')
        stage.rename(destination)
        return {'ok':True,'files':len(files),'tables':len(TABLES)}
    finally:
        if stage.exists():shutil.rmtree(stage)


def restore(bundle):
    bundle=Path(bundle)
    if bundle.is_symlink() or (bundle/'objects').is_symlink() or (bundle/'data.json').is_symlink() or (bundle/'manifest.json').is_symlink():
        raise ValueError('备份不能包含符号链接')
    bundle=bundle.resolve()
    manifest=json.loads((bundle/'manifest.json').read_text(encoding='utf8'))
    data=(bundle/'data.json').read_bytes()
    if manifest.get('format')!='xuexu-synthetic-pg-1' or hashlib.sha256(data).hexdigest()!=manifest['data_sha256']:
        raise ValueError('备份校验失败')
    rows=json.loads(data)
    if set(rows)!=set(TABLES):
        raise ValueError('备份表清单不符')
    expected=[{key:row[key] for key in ('id','size','sha256')} for row in rows['attachments']]
    if expected!=manifest['files'] or len({item['id'] for item in expected})!=len(expected):
        raise ValueError('附件清单与数据库记录不一致')
    # Target config MUST point to a new isolated schema and a new object prefix.
    conn=pg_backend.raw_connection()
    try:
        if conn.execute('SELECT 1 FROM information_schema.schemata WHERE schema_name=%s',(pg_backend.schema_name(),)).fetchone():
            raise ValueError('拒绝恢复到已存在schema；不会覆盖任何数据')
    finally:conn.close()
    prefix=object_store.settings()[3]
    _,bucket,_,_=object_store.settings()
    listed=json.loads(object_store.request('POST','object/list/'+bucket,json.dumps({'prefix':prefix+'/','limit':1}).encode(),'application/json'))
    if listed:raise ValueError('恢复目标对象前缀必须为空')
    for item in manifest['files']:
        if not re.fullmatch('[a-f0-9]{32}',item['id']):raise ValueError('非法文件标识')
        object_path=bundle/'objects'/item['id']
        if object_path.is_symlink():raise ValueError('附件不能使用符号链接')
        body=object_path.read_bytes()
        if len(body)!=item['size'] or hashlib.sha256(body).hexdigest()!=item['sha256']:raise ValueError('附件校验失败')
    storage.initialize_database()
    import attachments,semesters,course_import,calendar_agent
    attachments.initialize();semesters.initialize();course_import.initialize();calendar_agent.initialize()
    uploaded=[]
    try:
        with closing(storage.connect()) as db,db:
            for table in TABLES:
                for row in rows[table]:
                    keys=list(row)
                    if any(not re.fullmatch('[a-z_][a-z0-9_]*',key) for key in keys):raise ValueError('非法字段')
                    db.execute('INSERT INTO '+table+'('+','.join(keys)+') VALUES ('+','.join('?' for _ in keys)+')',
                               tuple(decoded(row[key]) for key in keys))
            for row in rows['attachments']:
                # Track before PUT: even timeouts may have stored the object.
                uploaded.append(row['id'])
                object_store.put(row['id'],(bundle/'objects'/row['id']).read_bytes(),row['mime'])
                object_store.get(row['id'],row['size'],row['sha256'])
            db.raw.execute("SELECT setval(pg_get_serial_sequence('users','id'),COALESCE((SELECT MAX(id) FROM users),1),EXISTS(SELECT 1 FROM users))")
        pg_backend.lock_down()
        return {'ok':True,'files':len(uploaded),'sessions_restored':False,'isolated_target_only':True}
    except BaseException:
        # Only the exact IDs uploaded by this invocation, never unknown objects.
        incomplete=False
        for identifier in uploaded:
            try:object_store.delete(identifier)
            except object_store.StoreUnavailable:incomplete=True
        if incomplete:
            raise ValueError('恢复失败且部分合成附件清理尚未确认；保留该恢复前缀，维护者需核对，不能视为回滚完成') from None
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('backup','restore'))
    parser.add_argument('directory')
    args=parser.parse_args()
    try:
        print(json.dumps(backup(args.directory) if args.command=='backup' else restore(args.directory)))
    except Exception as exc:
        print(json.dumps({'ok':False,'error_type':type(exc).__name__,'details_suppressed':True}))
        raise SystemExit(1)
