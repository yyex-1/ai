"""Run persistence checks against a separate temporary database and real HTTP server."""
import copy
import json
from http.cookiejar import CookieJar
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen, build_opener, HTTPCookieProcessor
from unittest.mock import patch

import server
import initialize_courses


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = {**os.environ, "STUDY_DB_PATH": str(Path(self.temp.name) / "test.sqlite3"), "PYTHONIOENCODING": "utf-8",
                    "STUDY_ENV_FILE":"", "EMAIL_AUTH_ENABLED":"false", "APP_ENV":"development",
                    "ALLOWED_HOSTS":"127.0.0.1,localhost", "REGISTRATION_OPEN":"true", "TRUSTED_PROXY_IPS":""}
        self.env.pop('PUBLIC_BASE_URL',None)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.process = None
        self.csrf = ""
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.addCleanup(self.stop)
        self.start()
        auth = self.request("/api/auth/register", {"username":"persistence_user", "password":"test persistence password"}, method="POST")
        self.csrf = auth["csrf_token"]

    def start(self):
        self.process = subprocess.Popen([sys.executable, str(server.ROOT / "server.py"), str(self.port)],
                                        env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                self.request("/api/health")
                return
            except OSError:
                time.sleep(0.05)
        self.fail("Server did not start")

    def stop(self):
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=5)
            self.process = None

    def request(self, path, data=None, method=None):
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        request = Request(self.base + path, data=body, method=method or ("PUT" if data is not None else "GET"),
                          headers={"Content-Type": "application/json", "X-Xuexu-Request":"1", "X-CSRF-Token":self.csrf})
        with self.opener.open(request, timeout=10) as response:
            raw = response.read()
            return json.loads(raw) if path.startswith("/api/") else raw

    def configured(self):
        state = self.request("/api/state")
        state["profile"]["nickname"] = "持久化测试用户"
        state["semester"] = {"name": "测试学期", "start": "2026-09-07", "weeks": 20}
        state["courses"] = [{"id": "test-course", "name": "人工智能", "teacher": "", "room": "A101",
                             "day": 0, "start": "09:00", "end": "10:30", "from": 1, "to": 18, "parity": "odd"}]
        return state

    def test_save_read_and_restart(self):
        initial = self.request("/api/state")
        self.assertEqual(initial["courses"], [])
        saved = self.request("/api/state", self.configured())["state"]
        self.assertEqual(self.request("/api/state"), saved)
        self.stop()
        self.start()
        self.assertEqual(self.request("/api/state"), saved)
        saved["courses"][0]["room"] = "B202"
        saved = self.request("/api/state", saved)["state"]
        self.assertEqual(self.request("/api/state")["courses"][0]["room"], "B202")
        saved["courses"] = []
        self.request("/api/state", saved)
        self.assertEqual(self.request("/api/state")["courses"], [])

    def test_reminder_settings_and_event_choice_survive_restart(self):
        state=self.configured()
        state["preferences"].update(reminders_enabled=True,reminder_lead=15)
        state["events"]=[{"id":"remind-me","name":"复习","date":"2026-12-10","start":"19:00","end":"20:00","type":"study","done":False,"reminder":5}]
        saved=self.request("/api/state",state)["state"]
        self.assertEqual(saved["preferences"]["reminder_lead"],15)
        self.assertEqual(saved["events"][0]["reminder"],5)
        self.stop();self.start()
        restored=self.request("/api/state")
        self.assertEqual(restored["preferences"]["reminders_enabled"],True)
        self.assertEqual(restored["events"][0]["reminder"],5)

    def test_validation_is_atomic(self):
        saved = self.request("/api/state", self.configured())["state"]
        broken = copy.deepcopy(saved)
        broken["profile"]["nickname"] = "不应保存"
        broken["courses"][0]["to"] = 30
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/state", broken)
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(self.request("/api/state"), saved)

    def test_stale_update_rejected(self):
        stale = self.configured()
        self.request("/api/state", stale)
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/state", stale)
        self.assertEqual(caught.exception.code, 409)

    def test_course_conflicts_and_parity(self):
        state = self.configured()
        other = {**state["courses"][0], "id": "second", "parity": "even"}
        state["courses"].append(other)
        saved = self.request("/api/state", state)["state"]
        saved["courses"][1]["parity"] = "odd"
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/state", saved)
        self.assertEqual(caught.exception.code, 400)

    def test_only_public_assets_served(self):
        for path in ("/server.py", "/instance/study_sequence.sqlite3", "/.gitignore", "/api/unknown"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as caught:
                self.request(path)
            self.assertEqual(caught.exception.code, 404)
        self.assertIn(b"storage-status", self.request("/"))

    def test_confirmed_timetable_import(self):
        source = json.loads(initialize_courses.SOURCE.read_text(encoding="utf-8"))
        current = self.request("/api/state")
        current["profile"]["nickname"] = "保留的昵称"
        current["preferences"]["rest"] = 15
        current["messages"] = [{"role": "user", "text": "保留的对话"}]
        current["events"] = [{"id": "keep-event", "name": "保留的日程", "date": "2026-12-08",
                              "start": "19:00", "end": "20:00", "type": "personal", "done": False}]
        imported = initialize_courses.prepare_import(current, source)
        saved = self.request("/api/state", imported)["state"]
        self.assertEqual(len(saved["courses"]), 11)
        self.assertEqual(saved["semester"]["start"], "2026-09-07")
        self.assertEqual(saved["semester"]["weeks"], 18)
        for key in ("profile", "preferences", "messages", "events"):
            self.assertEqual(saved[key], current[key])
        for course in saved["courses"]:
            self.assertEqual((course["from"], course["to"], course["parity"]), (1, 18, "all"))
        self.assertEqual(initialize_courses.prepare_import(saved, source), saved)
        self.stop()
        self.start()
        self.assertEqual(self.request("/api/state"), saved)
        modified = copy.deepcopy(saved)
        modified["courses"][0]["room"] = "手动修改的教室"
        with self.assertRaisesRegex(ValueError, "保留手动修改"):
            initialize_courses.prepare_import(modified, source)
        unconfirmed = {**source, "status": "awaiting_confirmation"}
        with self.assertRaises(ValueError):
            initialize_courses.prepare_import(saved, unconfirmed)


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.occupied = socket.socket()
        self.addCleanup(self.occupied.close)
        self.occupied.bind(("127.0.0.1", 0))
        self.occupied.listen()
        self.port = self.occupied.getsockname()[1]

    def test_default_port_collision_chooses_free_port(self):
        with patch.object(server, "DEFAULT_PORT", self.port):
            sock = server.bind_socket()
        self.addCleanup(sock.close)
        self.assertNotEqual(sock.getsockname()[1], self.port)
        self.assertEqual(sock.getsockname()[0], "127.0.0.1")
        self.assertEqual(self.occupied.getsockname()[1], self.port)

    def test_explicit_occupied_port_reports_error(self):
        with self.assertRaises(OSError):
            server.bind_socket(self.port)


if __name__ == "__main__":
    unittest.main(verbosity=2)
