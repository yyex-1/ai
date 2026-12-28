"""Consistent SQLite + private attachment directory bundles; restore only to a new directory."""
from __future__ import annotations
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile


def digest(path):
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            value.update(block)
    return value.hexdigest()


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=30)


def entries(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='attachments'").fetchone():
        return []
    return [{'id':row[0],'size':row[1],'sha256':row[2]} for row in db.execute(
        "SELECT id,size,sha256 FROM attachments WHERE status='ready' ORDER BY id")]


def checked_file(directory,item):
    identifier=item.get('id')
    if not isinstance(identifier,str) or not re.fullmatch('[0-9a-f]{32}',identifier):
        raise ValueError('Invalid attachment identifier')
    path=directory/identifier
    if path.is_symlink() or not path.is_file() or path.stat().st_size!=item.get('size') or digest(path)!=item.get('sha256'):
        raise ValueError('Attachment missing or checksum mismatch')
    return path


def validate_bundle(directory):
    if directory.is_symlink() or (directory/'objects').is_symlink():
        raise ValueError('Bundle must not use symlinks')
    manifest=json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format')!=1:
        raise ValueError('Unsupported bundle format')
    database=directory/'data.sqlite3'
    if database.is_symlink() or digest(database)!=manifest['database_sha256']:
        raise ValueError('Database checksum mismatch')
    with closing(readonly(database)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Database integrity check failed')
        actual=entries(db)
    if actual!=manifest['files']:
        raise ValueError('Manifest and database disagree')
    for item in actual:
        checked_file(directory/'objects',item)
    return manifest


def backup(database,attachments,destination):
    database=Path(database).resolve();attachments=Path(attachments).resolve();destination=Path(destination).absolute()
    if not database.is_file() or destination.exists():
        raise ValueError('Source must exist and destination must be new')
    destination.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.xuexu-backup-',dir=destination.parent))
    try:
        (stage/'objects').mkdir()
        # The lock prevents app file commits/deletes while the committed snapshot and blobs are copied.
        with closing(sqlite3.connect(database,timeout=30)) as guard:
            guard.execute('BEGIN IMMEDIATE')
            with closing(readonly(database)) as reader,closing(sqlite3.connect(stage/'data.sqlite3')) as target:
                reader.backup(target)
                tables={row[0] for row in target.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                with target:
                    if 'attachments' in tables:target.execute("DELETE FROM attachments WHERE status<>'ready'")
                    if 'course_import_batches' in tables:target.execute("DELETE FROM course_import_batches WHERE status<>'committed'")
                    # These are secrets/ephemeral authorization, not business data.
                    # Only change the snapshot, never the source database.
                    for table in ('model_configs','sessions','account_tokens','rate_limits'):
                        if table in tables:target.execute('DELETE FROM '+table)
                files=entries(target)
                for item in files:
                    shutil.copyfile(checked_file(attachments/'objects',item),stage/'objects'/item['id'])
                target.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                target.execute('PRAGMA journal_mode=DELETE')
                # DELETE alone leaves old ciphertext/session tokens in freelist pages.
                target.execute('VACUUM')
            guard.rollback()
        manifest={'format':1,'database_sha256':digest(stage/'data.sqlite3'),'files':files,
                  'excluded':['model_configs','sessions','account_tokens','rate_limits','external model configuration']}
        (stage/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
        validate_bundle(stage)
        stage.rename(destination)
    finally:
        if stage.exists():shutil.rmtree(stage)
    return {'ok':True,'files':len(files),'directory':str(destination)}


def restore(bundle,destination):
    bundle=Path(bundle).resolve();destination=Path(destination).absolute()
    manifest=validate_bundle(bundle)
    if destination.exists():
        raise ValueError('Restore destination must be new; existing data is never overwritten')
    destination.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.xuexu-restore-',dir=destination.parent))
    try:
        shutil.copyfile(bundle/'data.sqlite3',stage/'data.sqlite3')
        (stage/'attachments'/'objects').mkdir(parents=True)
        (stage/'attachments'/'pending').mkdir()
        for item in manifest['files']:
            shutil.copyfile(checked_file(bundle/'objects',item),stage/'attachments'/'objects'/item['id'])
            checked_file(stage/'attachments'/'objects',item)
        if digest(stage/'data.sqlite3')!=manifest['database_sha256']:
            raise ValueError('Restored database checksum mismatch')
        stage.rename(destination)
    finally:
        if stage.exists():shutil.rmtree(stage)
    return {'ok':True,'files':len(manifest['files']),'directory':str(destination)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    create=sub.add_parser('backup');create.add_argument('--database',required=True);create.add_argument('--attachments',required=True);create.add_argument('--output',required=True)
    recover=sub.add_parser('restore');recover.add_argument('--bundle',required=True);recover.add_argument('--output',required=True)
    args=parser.parse_args()
    try:
        result=backup(args.database,args.attachments,args.output) if args.command=='backup' else restore(args.bundle,args.output)
    except (ValueError,OSError,sqlite3.Error,KeyError,TypeError) as exc:
        parser.exit(1,f'Backup/restore failed ({type(exc).__name__}); source data was not overwritten.\n')
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':main()
