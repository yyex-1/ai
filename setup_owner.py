"""Create the explicitly designated owner; never assign old data on registration."""
import argparse
import json
import secrets
from contextlib import closing

import accounts
import storage


def main():
    parser=argparse.ArgumentParser(description="创建旧数据所属账号，并随机生成密码")
    parser.add_argument("--username",default="xuexu_owner")
    args=parser.parse_args()
    storage.initialize_database()
    with closing(storage.connect()) as db:
        if db.execute("SELECT 1 FROM migrations WHERE name='legacy-owner'").fetchone():
            raise SystemExit("旧数据已归属指定账号；不会重复创建或覆盖密码。")
        if db.execute("SELECT 1 FROM users WHERE username=?",(args.username,)).fetchone():
            raise SystemExit("此用户名已被使用，请选择另一个专属用户名。")
    password=secrets.token_urlsafe(20)
    user_id=accounts.create_user(args.username,password)
    legacy=storage.read_legacy_state()
    if legacy is None:
        import initialize_courses
        source=json.loads(initialize_courses.SOURCE.read_text(encoding="utf-8"))
        legacy=initialize_courses.prepare_import(storage.read_state(user_id),source)
    legacy["revision"]=0
    saved=storage.write_state(legacy,user_id)
    with closing(storage.connect()) as db, db:
        db.execute("INSERT INTO migrations VALUES ('legacy-owner',?)",(user_id,))
    print(f"Username: {args.username}\nPassword: {password}\nCourses: {len(saved['courses'])}\nEmail: not bound (bind your real email after mail setup)")


if __name__ == "__main__":
    main()
