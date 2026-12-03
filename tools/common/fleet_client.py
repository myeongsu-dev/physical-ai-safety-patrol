"""서버 HTTP 명령과 대시보드와 같은 /ws 받기. 통합 테스트 · 주행 테스트 · watch.py가 같이 쓴다.

    from fleet_client import Client, pairs
    c = Client("http://localhost:8000")
    c.watch(on_change=print_line, record="ws.jsonl")
    c.post("/robots/B/patrol", role="B", force="true")

로봇 대수는 정해 두지 않는다. pairs(["C=A", "B=B"])로 로봇 · 코스 짝을 받고, 비면 서버에 붙은 로봇 전부 (online_robots).
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROLES = ("A", "B")
# 상태 줄에 찍고, 바뀌면 한 줄 더 찍는 칸
KEYS = ("online", "status", "hold", "marker", "dock_phase", "role", "battery")


def admin_password():
    """서버와 같은 .env의 ADMIN_PASSWORD. 환경 변수가 이미 있으면 그것이 먼저"""
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    return os.getenv("ADMIN_PASSWORD") or None


def pairs(items):
    """["C=A", "B=B"] → [("C", "A"), ("B", "B")]. 코스를 안 주면(["C"]) 코스 None (로봇이 맡은 코스 그대로)"""
    out = []
    for s in items or []:
        robot, _, role = s.partition("=")
        robot, role = robot.strip(), role.strip().upper() or None
        if not robot or (role is not None and role not in ROLES):
            raise ValueError("로봇=코스로 주세요 (코스는 %s): %s" % (" · ".join(ROLES), s))
        if robot in [r for r, _ in out]:
            raise ValueError("같은 로봇을 두 번 줌: " + robot)
        out.append((robot, role))
    return out


def line(state):
    """상태 한 줄: B patrol hold=- mk=12 dock=- role=B bat=45"""
    s = state
    return "%s %s hold=%s mk=%s dock=%s role=%s bat=%s%s" % (
        s.get("robot"), s.get("status"), s.get("hold") or "-", s.get("marker"), s.get("dock_phase") or "-",
        s.get("role") or "-", s.get("battery"), "" if s.get("online", True) else " 끊김")


class Client:
    def __init__(self, server, password=None):
        self.server = server.rstrip("/")
        self.password = password
        self.states, self.events, self.mode, self.halted = {}, {}, None, None
        self.ws = None
        self._stop = threading.Event()
        self._thread = None

    # ---------- HTTP ----------
    def http(self, method, path, body=None, **params):
        url = self.server + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if self.password:
            headers["X-Admin-Password"] = self.password
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as r:
            raw, ctype = r.read(), r.headers.get("Content-Type", "")
        return json.loads(raw) if "json" in ctype else raw.decode(errors="replace")

    def post(self, path, body=None, **params):
        return self.http("POST", path, body, **params)

    def try_post(self, path, body=None, **params):
        """(성공?, 응답 또는 거절 이유). 서버 거절(409 등)을 예외 대신 값으로"""
        try:
            return True, self.post(path, body, **params)
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")
            try:
                msg = json.loads(msg).get("detail", msg)
            except ValueError:
                pass
            return False, "HTTP %d %s" % (e.code, msg)

    def status(self):
        return self.http("GET", "/status")

    def online_robots(self):
        """서버에 붙은 로봇을 [(로봇, 지금 코스 또는 None)]로"""
        return [(r["robot"], r.get("role")) for r in self.status()["robots"] if r.get("online")]

    # ---------- /ws ----------
    def watch(self, on_change=None, on_event=None, record=None):
        """대시보드와 같은 /ws를 받아 states · events · mode에 모음. 끊기면 2초 뒤 다시 붙음.
        on_change(state, 바뀐 칸들): KEYS 중 하나라도 바뀌면. on_event(event): 새 경보. record: 받은 것 전부 jsonl"""
        from websockets.sync.client import connect

        first = threading.Event()
        out = open(record, "a", encoding="utf-8") if record else None

        def note(**m):
            if out:
                out.write(json.dumps({"rx": round(time.time(), 3), **m}, ensure_ascii=False) + "\n")
                out.flush()

        def take(m):
            kind = m.get("kind")
            if kind == "state":
                old = self.states.get(m["robot"], {})
                self.states[m["robot"]] = m
                changed = [k for k in KEYS if old.get(k) != m.get(k)]
                if changed and on_change:
                    on_change(m, changed)
            elif kind == "event":
                new = m["id"] not in self.events
                self.events[m["id"]] = m
                if new and on_event:
                    on_event(m)
            elif kind == "mode":
                self.mode = m["mode"]
            elif kind == "halt":
                self.halted = m["on"]

        def loop():
            url = "ws" + self.server[4:] + "/ws"
            while not self._stop.is_set():
                try:
                    with connect(url, open_timeout=5, max_size=None) as ws:
                        self.ws = ws
                        note(note="ws 연결")
                        first.set()
                        for raw in ws:
                            m = json.loads(raw)
                            note(msg=m)
                            take(m)
                except Exception as e:
                    if self._stop.is_set():
                        break
                    note(note="ws 끊김 %s" % e)
                    first.set()
                    self._stop.wait(2)
            if out:
                out.close()

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()
        first.wait(6)
        if self.ws is None:
            self.close()   # 다시 붙기를 계속하는 스레드와 기록 파일을 남기지 않음
            raise ConnectionError("서버 /ws에 붙지 못함: " + self.server)

    def close(self):
        """watch를 끝내고 기록 파일을 닫음 (실행이 켠 것은 실행이 끔)"""
        self._stop.set()
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        if self._thread:
            self._thread.join(5)

    def state(self, robot):
        return self.states.get(robot, {})

    def wait_for(self, fn, timeout):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if fn():
                    return True
            except Exception:
                pass
            time.sleep(0.2)
        return False
