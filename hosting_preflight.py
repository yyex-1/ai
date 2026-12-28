"""Run in the hosting account before uploading the app. No credentials needed.

Only creates synthetic data inside the supplied, dedicated probe directory.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import platform
import sqlite3
import time

NETWORK_FS = {'nfs', 'nfs4', 'cifs', 'smbfs', '9p', 'fuse.sshfs', 'glusterfs', 'ceph'}
LOCAL_DISK_FS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'jfs', 'reiserfs'}


def wal_version_safe(version=None):
    value=tuple(map(int,(version or sqlite3.sqlite_version).split('.')))
    return value>=(3,51,3) or value[:2]==(3,50) and value>=(3,50,7) or value[:2]==(3,44) and value>=(3,44,6)


def filesystem_type(path):
    source = Path('/proc/self/mountinfo')
    if not source.exists():
        return {'type':'unknown','source':'not available'}
    matches = []
    for line in source.read_text().splitlines():
        fields = line.split()
        separator = fields.index('-')
        mount = fields[4].replace('\\040',' ')
        if str(path) == mount or str(path).startswith(mount.rstrip('/') + '/'):
            matches.append((len(mount), fields[separator+1]))
    return {'type':max(matches)[1] if matches else 'unknown','source':'/proc/self/mountinfo'}


def write_probe(args):
    path, number = args
    start = time.perf_counter()
    with closing(sqlite3.connect(path,timeout=15)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO checks(id,value) VALUES (?,?)', (number, 'synthetic-probe'))
    return round((time.perf_counter()-start)*1000,2)


def main():
    parser=argparse.ArgumentParser(description='Inspect a dedicated SQLite hosting test directory')
    parser.add_argument('--directory', required=True, type=Path)
    args=parser.parse_args()
    root=args.directory.expanduser().resolve()
    root.mkdir(parents=True,exist_ok=True)
    result={'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,
            'filesystem':filesystem_type(root),'personal_data_used':False}
    fs=result['filesystem']['type']
    # WAL depends on shared-memory locking; do not treat a successful PRAGMA as
    # proof of safety on a network filesystem or run unsupported WAL writes there.
    if not wal_version_safe():
        result.update(status='blocked',reason='SQLite runtime needs the official WAL-reset fix: 3.51.3+ or fixed backports 3.50.7/3.44.6. Upgrade the hosting Python/SQLite runtime before using account data.')
    elif fs in NETWORK_FS:
        result.update(status='blocked',reason='Network filesystem: current SQLite WAL design is not supported. Do not deploy account data here.')
    elif fs in {'tmpfs','ramfs'}:
        result.update(status='blocked',reason='Volatile memory filesystem is not suitable for persistent account data.')
    elif fs not in LOCAL_DISK_FS:
        result.update(status='unverified',reason='Backing storage is not established as a supported local disk filesystem. Container overlay or an unknown filesystem does not prove SQLite WAL reliability or persistence; confirm with the provider first.')
    else:
        db_path=root/'synthetic-preflight.sqlite3'
        with closing(sqlite3.connect(db_path)) as db, db:
            mode=db.execute('PRAGMA journal_mode=WAL').fetchone()[0]
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY,value TEXT NOT NULL)')
            old_count=db.execute('SELECT COUNT(*) FROM checks').fetchone()[0]
            next_id=db.execute('SELECT COALESCE(MAX(id),0)+1 FROM checks').fetchone()[0]
        with ProcessPoolExecutor(max_workers=10) as pool:
            elapsed=list(pool.map(write_probe,[(str(db_path),i) for i in range(next_id,next_id+10)]))
        with closing(sqlite3.connect(db_path)) as db:
            count=db.execute('SELECT COUNT(*) FROM checks').fetchone()[0]
            integrity=db.execute('PRAGMA integrity_check').fetchone()[0]
        result.update(status='local_probe_passed' if mode=='wal' and count==old_count+10 and integrity=='ok' else 'failed',
                      journal_mode=mode,rows_before=old_count,rows_after=count,
                      ten_process_write_ms=elapsed,integrity_check=integrity,
                      previous_run_preserved=old_count>0,
                      limitation='This process-level test does not verify app redeployment or long-term storage persistence. Run again after restart/redeployment.')
    (root/'preflight-result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
