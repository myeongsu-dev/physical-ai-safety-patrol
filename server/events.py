"""이벤트 기록(SQLite)
셀프 체크: python -m server.events

화재 판단은 사람이 한다 (팀 결정, 교차 확인은 뺌). flame 이벤트는 저장해서 대시보드에 띄우기만 하고,
관리자가 대시보드의 "화재 확정"을 누르면 POST /mode {"mode": "evacuate", "fire": 마커}로 대피가 시작된다 (api.py).
"""
import json
import logging
import sqlite3
import threading
import time

from common import protocol

log = logging.getLogger("server.events")


class EventLog:
    """받은 이벤트에 번호(id)를 붙여 저장하고, 대시보드 체크로 해제한다."""

    def __init__(self, path=":memory:", clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()     # MQTT 스레드와 웹 서버가 같이 쓴다
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            robot TEXT NOT NULL, type TEXT NOT NULL, ts INTEGER NOT NULL,
            received REAL NOT NULL, body TEXT NOT NULL, checked REAL, false_alarm INTEGER)""")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(events)")}
        if "false_alarm" not in cols:                  # 예전 기록 파일이면 칸만 더함
            self.db.execute("ALTER TABLE events ADD COLUMN false_alarm INTEGER")
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.commit()

    def get_value(self, key):
        """서버를 다시 켜도 남길 값 (대피 · 전체 정지). 없으면 None"""
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_value(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
                            (key, json.dumps(value, ensure_ascii=False)))
            self.db.commit()

    def add(self, robot, msg):
        """potent/{robot}/event 하나 저장. 대시보드로 보낼 dict(kind·id·robot 포함)를 돌려준다."""
        if msg.get("type") not in protocol.EVENT_TYPES:
            raise ValueError("모르는 이벤트: " + str(msg.get("type")))
        now = self.clock()
        ts = int(msg.get("ts") or now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO events (robot, type, ts, received, body) VALUES (?, ?, ?, ?, ?)",
                (robot, msg["type"], ts, now, json.dumps(msg, ensure_ascii=False)))
            self.db.commit()
            return self._row(cur.lastrowid, robot, json.dumps(msg, ensure_ascii=False), now, None, None)

    def set_photo(self, robot, ts_ms, url):
        """robot + ts_ms(Pi가 이벤트에 실은 ms 시각) 이벤트에 사진을 붙인다. 바뀐 이벤트 dict, 못 찾으면 None.
        Pi는 이벤트를 사진 없이 먼저 보내고 사진은 올라가는 대로 POST /photos(ts_ms)로 붙인다 (업로드가 늦어도 경보는 바로)"""
        with self.lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM events WHERE robot = ? ORDER BY id DESC LIMIT 200",
                                   (robot,)).fetchall()
            for r in rows:
                body = json.loads(r[2])
                if body.get("ts_ms") == ts_ms:
                    body["photo"] = url
                    text = json.dumps(body, ensure_ascii=False)
                    self.db.execute("UPDATE events SET body = ? WHERE id = ?", (text, r[0]))
                    self.db.commit()
                    return self._row(r[0], r[1], text, *r[3:])
        return None

    def check(self, event_id, false_alarm=False):
        """관리자가 경보를 닫음. false_alarm=True면 오탐(로봇이 잘못 봄), 아니면 실제로 일어나 조치함.
        이미 닫힌 경보는 그대로 둔다. 없는 번호면 None"""
        with self.lock:
            self.db.execute("UPDATE events SET checked = ?, false_alarm = ? WHERE id = ? AND checked IS NULL",
                            (self.clock(), int(bool(false_alarm)), event_id))
            self.db.commit()
            row = self.db.execute(f"SELECT {self.COLS} FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._row(*row) if row else None

    def open_events(self, limit=100):
        """아직 해제 안 된 이벤트 (대시보드를 새로 열 때 채워 넣기용), 오래된 것부터"""
        with self.lock:
            rows = self.db.execute(
                f"SELECT {self.COLS} FROM events WHERE checked IS NULL ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        return [self._row(*r) for r in reversed(rows)]

    def history(self, limit=50, before=None, type=None):
        """지난 경보 목록 (닫힌 것 포함), 최근 것부터. before=id보다 앞의 것만 (다음 쪽 넘기기)"""
        sql, args = f"SELECT {self.COLS} FROM events WHERE 1=1", []
        if before is not None:
            sql, args = sql + " AND id < ?", args + [before]
        if type is not None:
            sql, args = sql + " AND type = ?", args + [type]
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit]).fetchall()
        return [self._row(*r) for r in rows]

    COLS = "id, robot, body, received, checked, false_alarm"

    @staticmethod
    def _row(event_id, robot, body, received, checked, false_alarm):
        """received_ms: 서버가 받은 시각(ms). Pi의 ts_ms와 빼면 이벤트 지연. checked: 닫혔는지, checked_at: 닫은 시각(초), false_alarm: 오탐이면 true (안 닫혔으면 null)"""
        # 로봇이 보낸 내용을 먼저 펼치고 서버 값을 뒤에 둠: 로봇이 kind · id · robot을 넣어 보내도 덮어쓰지 못함
        # (대시보드가 id를 그대로 쓰는 곳이 있어 XSS도 같이 막음)
        return {**json.loads(body), "kind": "event", "id": event_id, "robot": robot,
                "received_ms": int(received * 1000),
                "checked": checked is not None, "checked_at": checked,
                "false_alarm": None if checked is None else bool(false_alarm)}


if __name__ == "__main__":
    now = [1000.0]
    log = EventLog(clock=lambda: now[0])
    e = log.add("B", protocol.event("obstacle", marker=14, sonar_cm=12, photo=None, ts_ms=111))   # ts_ms를 정해 둠 (빨리 돌면 같은 ms)
    assert e["kind"] == "event" and e["id"] == 1 and e["robot"] == "B" and e["type"] == "obstacle" and not e["checked"]
    assert e["received_ms"] == 1_000_000 and log.open_events()[0]["received_ms"] == 1_000_000   # 받은 시각 (ms)
    log.add("C", protocol.event("helmet", marker=3, conf=0.8, ts_ms=222))
    assert [x["id"] for x in log.open_events()] == [1, 2]
    assert log.open_events()[0]["false_alarm"] is None
    c = log.check(1)
    assert c["checked"] is True and c["checked_at"] == 1000.0 and c["false_alarm"] is False
    assert [x["id"] for x in log.open_events()] == [2]
    assert log.check(99) is None
    assert log.check(2, false_alarm=True)["false_alarm"] is True     # 오탐으로 닫기
    assert log.check(2)["false_alarm"] is True                        # 이미 닫힌 건 그대로
    # 사진은 나중에 robot + ts_ms로 붙임 (닫힌 경보에도), 다른 로봇 · 없는 ts_ms면 None
    assert log.set_photo("C", 123, "/photos/x.jpg") is None
    ts_ms = log.history(limit=1, before=3)[0]["ts_ms"]
    assert log.set_photo("B", ts_ms, "/photos/x.jpg") is None                 # 2번은 C의 이벤트
    p = log.set_photo("C", ts_ms, "/photos/x.jpg")
    assert p["id"] == 2 and p["photo"] == "/photos/x.jpg" and p["checked"] is True and p["false_alarm"] is True
    assert log.history(limit=1, before=3)[0]["photo"] == "/photos/x.jpg"
    # 지난 경보: 닫힌 것까지 최근 것부터, before로 다음 쪽, type으로 거르기
    log.add("A", protocol.event("obstacle", marker=5, sonar_cm=9, photo=None))
    assert [x["id"] for x in log.history()] == [3, 2, 1]
    assert [x["id"] for x in log.history(limit=1, before=3)] == [2]
    assert [x["id"] for x in log.history(type="obstacle")] == [3, 1]
    try:
        log.add("A", {"type": "smoke"}); raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass
    # 예전 기록 파일(false_alarm 칸 없음)도 그대로 열림
    import os, tempfile
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "old.sqlite3")
        old = sqlite3.connect(p)
        old.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, robot TEXT NOT NULL, type TEXT NOT NULL, "
                    "ts INTEGER NOT NULL, received REAL NOT NULL, body TEXT NOT NULL, checked REAL)")
        old.execute("INSERT INTO events (robot, type, ts, received, body, checked) VALUES "
                    "('A', 'obstacle', 1, 1, '{\"type\": \"obstacle\"}', 5)")
        old.commit(); old.close()
        moved = EventLog(p)
        assert moved.history()[0]["checked"] is True and moved.history()[0]["false_alarm"] is False
        moved.db.close()
    print("events ok")
