"""Shared validation for account-owned study data."""
from __future__ import annotations
from datetime import date, time
import math
from typing import Any

def default_state() -> dict[str, Any]:
    return {
        "profile": {"nickname": "同学", "major": "", "grade": "", "school": "", "className": "", "studentId": ""},
        "semester": {"name": "", "start": "", "weeks": 20},
        "preferences": {"start": "18:00", "end": "22:00", "limit": 4, "session": 60, "rest": 10,
                        "reminders_enabled": False, "reminder_lead": 10,
                        "reminder_desktop": False, "reminder_sound": False},
        "courses": [], "events": [], "messages": [], "draft": None,
    }


def text_value(value: Any, field: str, *, required: bool = False, limit: int = 300) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是文本")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{field} 不能为空")
    if len(value) > limit:
        raise ValueError(f"{field} 不能超过 {limit} 个字符")
    return value


def integer(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{field} 必须是 {low}–{high} 之间的整数")
    return value


def half_hours(value: Any) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or
            not math.isfinite(value) or not 0.5 <= value <= 12 or value * 2 != int(value * 2)):
        raise ValueError('每日学习时长上限须为 0.5–12 小时，并以 0.5 小时递增')
    return value


def time_value(value: Any, field: str) -> str:
    value = text_value(value, field, required=True, limit=5)
    try:
        time.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} 必须使用 HH:MM 时间格式") from exc
    if len(value) != 5 or value[2] != ':':
        raise ValueError(f"{field} 必须使用 HH:MM 时间格式")
    return value


def validate_state(data: Any) -> dict[str, Any]:
    required = ("profile", "semester", "preferences", "courses", "events", "messages")
    if not isinstance(data, dict):
        raise ValueError("请求内容必须是 JSON 对象")
    for key in required:
        if key not in data:
            raise ValueError(f"缺少字段：{key}")
    for key in ("profile", "semester", "preferences"):
        if not isinstance(data[key], dict):
            raise ValueError(f"{key} 必须是对象")
    if not all(isinstance(data[key], list) for key in ("courses", "events", "messages")):
        raise ValueError("courses、events 和 messages 必须是数组")

    p = data["profile"]
    profile = {
        "nickname": text_value(p.get("nickname", "同学"), "昵称", required=True, limit=40),
        "major": text_value(p.get("major", ""), "专业", limit=100),
        "grade": text_value(p.get("grade", ""), "年级", limit=40),
        "school": text_value(p.get("school", ""), "学校", limit=120),
        "className": text_value(p.get("className", ""), "班级", limit=100),
        "studentId": text_value(p.get("studentId", ""), "学号", limit=40),
    }
    s = data["semester"]
    start_date = text_value(s.get("start", ""), "学期起始日期", limit=10)
    if start_date:
        try:
            parsed = date.fromisoformat(start_date)
        except ValueError as exc:
            raise ValueError("学期起始日期必须是 YYYY-MM-DD") from exc
        if parsed.weekday() != 0:
            raise ValueError("第一教学周起始日期必须是周一")
    semester = {
        "name": text_value(s.get("name", ""), "学期名称", limit=100),
        "start": start_date,
        "weeks": integer(s.get("weeks", 20), "学期总周数", 1, 52),
    }
    prefs = data["preferences"]
    pref_start = time_value(prefs.get("start", "18:00"), "可学习开始时间")
    pref_end = time_value(prefs.get("end", "22:00"), "可学习结束时间")
    if pref_start >= pref_end:
        raise ValueError("可学习结束时间须晚于开始时间")
    preferences = {
        "start": pref_start, "end": pref_end,
        "limit": half_hours(prefs.get("limit", 4)),
        "session": integer(prefs.get("session", 60), "单次学习时长", 15, 240),
        "rest": integer(prefs.get("rest", 10), "休息时间", 0, 60),
        "reminders_enabled": prefs.get("reminders_enabled", False),
        "reminder_lead": integer(prefs.get("reminder_lead", 10), "提醒提前时间", 0, 1440),
        "reminder_desktop": prefs.get("reminder_desktop", False),
        "reminder_sound": prefs.get("reminder_sound", False),
    }
    if not isinstance(preferences["reminders_enabled"], bool):
        raise ValueError("提醒开关无效")
    if any(not isinstance(preferences[key],bool) for key in ('reminder_desktop','reminder_sound')):
        raise ValueError('浏览器通知和声音开关无效')

    courses, course_ids, occupied = [], set(), {}
    if data["courses"] and not start_date:
        raise ValueError("请先保存学期首周日期再录入课程")
    for raw in data["courses"]:
        if not isinstance(raw, dict):
            raise ValueError("课程条目必须是对象")
        c = {
            "id": text_value(raw.get("id"), "课程编号", required=True, limit=100),
            "name": text_value(raw.get("name"), "课程名称", required=True, limit=100),
            "teacher": text_value(raw.get("teacher", ""), "教师", limit=100),
            "room": text_value(raw.get("room", ""), "教室", limit=100),
            "day": integer(raw.get("day"), "星期", 0, 6),
            "start": time_value(raw.get("start"), "课程开始时间"),
            "end": time_value(raw.get("end"), "课程结束时间"),
            "from": integer(raw.get("from"), "开始周", 1, 52),
            "to": integer(raw.get("to"), "结束周", 1, 52),
            "parity": raw.get("parity"),
        }
        if c["start"] >= c["end"]:
            raise ValueError(f"课程「{c['name']}」结束时间须晚于开始时间")
        if c["from"] > c["to"] or c["to"] > semester["weeks"]:
            raise ValueError(f"课程「{c['name']}」教学周超出学期范围")
        if c["parity"] not in ("all", "odd", "even"):
            raise ValueError(f"课程「{c['name']}」单双周规则无效")
        if c["id"] in course_ids:
            raise ValueError("课程编号不能重复")
        course_ids.add(c["id"])
        for week in range(c["from"], c["to"] + 1):
            if c["parity"] != "all" and week % 2 != (c["parity"] == "odd"):
                continue
            same_day = occupied.setdefault((week, c["day"]), [])
            for other in same_day:
                if c["start"] < other["end"] and other["start"] < c["end"]:
                    raise ValueError(f"课程「{c['name']}」与「{other['name']}」在第 {week} 周重叠")
            same_day.append(c)
        courses.append(c)

    events, event_ids = [], set()
    for raw in data["events"]:
        if not isinstance(raw, dict):
            raise ValueError("日程条目必须是对象")
        event_date = text_value(raw.get("date"), "日程日期", required=True, limit=10)
        try:
            date.fromisoformat(event_date)
        except ValueError as exc:
            raise ValueError("日程日期必须是 YYYY-MM-DD") from exc
        e = {
            "id": text_value(raw.get("id"), "日程编号", required=True, limit=100),
            "name": text_value(raw.get("name"), "日程名称", required=True, limit=100),
            "date": event_date,
            "start": time_value(raw.get("start"), "日程开始时间"),
            "end": time_value(raw.get("end"), "日程结束时间"),
            "type": raw.get("type"),
            "done": raw.get("done", False),
        }
        if raw.get("reminder") is not None:
            e["reminder"] = integer(raw["reminder"], "日程提醒提前时间", 0, 10080)
        if raw.get('notes'):
            e['notes'] = text_value(raw['notes'], '日程备注', limit=1000)
        if e["start"] >= e["end"] or e["type"] not in ("study", "personal") or not isinstance(e["done"], bool):
            raise ValueError("日程时间、类型或完成状态无效")
        if e["id"] in event_ids:
            raise ValueError("日程编号不能重复")
        event_ids.add(e["id"])
        events.append(e)

    if len(data["messages"]) > 500:
        raise ValueError("对话记录最多保存 500 条")
    messages = []
    for raw in data["messages"]:
        if not isinstance(raw, dict) or raw.get("role") not in ("user", "assistant"):
            raise ValueError("对话消息格式无效")
        messages.append({"role": raw["role"], "text": text_value(raw.get("text"), "对话内容", limit=4000)})

    draft = data.get("draft")
    if draft is not None:
        if not isinstance(draft, dict):
            raise ValueError("待确认排程格式无效")
        draft_date = text_value(draft.get("date"), "排程日期", required=True, limit=10)
        try:
            date.fromisoformat(draft_date)
        except ValueError as exc:
            raise ValueError("排程日期必须是 YYYY-MM-DD") from exc
        draft = {
            "id": text_value(draft.get("id"), "排程编号", required=True, limit=100),
            "name": text_value(draft.get("name"), "排程名称", required=True, limit=100),
            "date": draft_date,
            "start": time_value(draft.get("start"), "排程开始时间"),
            "end": time_value(draft.get("end"), "排程结束时间"),
            "type": draft.get("type", "study"), "done": False,
        }
        if draft["start"] >= draft["end"] or draft["type"] != "study":
            raise ValueError("待确认排程的时间或类型无效")
    return {"profile": profile, "semester": semester, "preferences": preferences,
            "courses": courses, "events": events, "messages": messages, "draft": draft}


def validate_event_changes(state: dict, previous_events: list[dict], other_semesters=()) -> None:
    """Match existing calendar editing rules; leave old/course-created overlaps editable.

    Only creating an event or changing its scheduled date/time needs a free slot.
    Completion toggles and unrelated saves preserve the current product behavior.
    """
    previous = {event['id']: event for event in previous_events}
    for event in state['events']:
        old = previous.get(event['id'])
        if old and all(old[key] == event[key] for key in ('date', 'start', 'end')):
            continue
        for other in state['events']:
            if (other['id'] != event['id'] and not other['done'] and
                    other['date'] == event['date'] and event['start'] < other['end'] and
                    other['start'] < event['end']):
                raise ValueError(f'日程「{event["name"]}」与「{other["name"]}」重叠，请选择其他时段')
        event_date = date.fromisoformat(event['date'])
        day = (event_date.weekday() + 1) % 7  # Existing data uses Sunday=0.
        for term in [state,*other_semesters]:
            if not term['semester']['start']:
                continue
            week = (event_date - date.fromisoformat(term['semester']['start'])).days // 7 + 1
            for course in term['courses']:
                valid_week = course['from'] <= week <= course['to']
                parity = course['parity'] == 'all' or (week % 2 == (course['parity'] == 'odd'))
                if (valid_week and parity and course['day'] == day and
                        event['start'] < course['end'] and course['start'] < event['end']):
                    raise ValueError(f'日程「{event["name"]}」与课程「{course["name"]}」重叠，请选择其他时段')


