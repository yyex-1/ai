"""Create a consistent SQLite snapshot without exposing it over HTTP."""
import argparse
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import storage


def main():
    parser=argparse.ArgumentParser(description="备份账号与学习数据")
    parser.add_argument("--output",type=Path,default=None)
    args=parser.parse_args()
    output=args.output or storage.DB_PATH.with_name("backup-"+datetime.now().strftime("%Y%m%d-%H%M%S")+".sqlite3")
    if output.exists():
        raise SystemExit("目标已存在，不覆盖已有备份。")
    if not storage.DB_PATH.exists():
        raise SystemExit("尚未创建数据库。")
    output.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(storage.DB_PATH.resolve().as_uri()+"?mode=ro",uri=True)) as source:
        with closing(sqlite3.connect(output)) as target:
            source.backup(target)
    print(f"Backup: {output.resolve()}")


if __name__=="__main__":
    main()
