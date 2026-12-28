"""Import the user's confirmed timetable without replacing existing personal data."""
from __future__ import annotations

import json
import argparse
from contextlib import closing
from pathlib import Path

import server

SOURCE = Path(__file__).resolve().parent / "data" / "course-import-draft.json"


def prepare_import(current: dict, source: dict) -> dict:
    if source.get("status") != "confirmed":
        raise ValueError("课程规则尚未确认，不能导入")
    semester = {key: source["semester"][key] for key in ("name", "start", "weeks")}
    candidate = {
        **current,
        "semester": semester,
        "courses": [{**course, "id": course["id"].replace("draft-", "timetable-", 1)}
                    for course in source["courses"]],
    }
    normalized = server.validate_state(candidate)
    expected = {course["id"]: course for course in normalized["courses"]}
    existing = {course["id"]: course for course in current["courses"]}
    if existing and existing != expected:
        raise ValueError("已有课程与导入内容不同；为保留手动修改，本次未导入，请在个人中心维护")
    if current["semester"].get("start") and current["semester"] != semester:
        raise ValueError("已有学期设置不同，本次未导入，请先核对")
    return {**normalized, "revision": current["revision"]}


def main() -> None:
    parser = argparse.ArgumentParser(description="为指定账号导入已确认课表")
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    server.initialize_database()
    with closing(server.storage.connect()) as db:
        user = db.execute("SELECT id FROM users WHERE username=?", (args.username.lower(),)).fetchone()
    if user is None:
        raise ValueError("账号不存在，请先注册")
    user_id = user["id"]
    current = server.read_state(user_id)
    candidate = prepare_import(current, source)
    if candidate == current:
        print("课表已经导入，保留现有数据，无需重复保存。")
        return
    saved = server.write_state(candidate, user_id)
    assert server.read_state(user_id) == saved
    print(f"已导入 {len(saved['courses'])} 门课程：{saved['semester']['name']}")
    print("第1—18周，每周上课；首周周一2026-09-07，学期结束2027-01-10。")
    print("已有个人资料、日程、学习偏好和对话均已保留。")
    print(f"数据库：{server.DB_PATH}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
