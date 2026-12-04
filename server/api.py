"""관제 서버 실행 진입점 (FastAPI). 실행: python -m server.api  → http://localhost:8000
셀프 체크(브로커 없이): python -m server.api --selfcheck

MQTT(potent/+/state · event)를 받아 fleet·events에 반영하고 대시보드 WebSocket /ws로 밀어 준다.
화재 판단은 사람이 한다: flame 이벤트는 저장해서 화면에 띄우기만 하고 로봇을 세우거나 보내지 않는다.
관리자가 화면의 "화재 확정"을 누르면 POST /mode {"mode": "evacuate", "fire": 마커}로 대피 시작.
불 위치는 고정이 아니다: fire를 안 주면 최근 FIRE_EVENT_S초 안의 닫히지 않은 불꽃(flame) 경보 마커를 불로 보고,
대피 중에 다른 마커에서 불꽃 경보가 오면 불이 번진 것으로 보고 그 마커를 더해 대피 길을 다시 구해 보낸다.

| 경로 | 하는 일 |
|---|---|
| WebSocket /ws | 붙자마자 지금 상태(state 전부·mode·해제 안 된 event) → 이후 새 메시지 |
| POST /photos | Pi 사진 받기 (form: file, robot, ts_ms 선택) → {"url": "/photos/이름", "event": 붙인 이벤트 번호 또는 null} |
| GET /photos/{이름} | 사진 |
| POST /events/{id}/check | 관리자가 경보를 닫음. body {"false_alarm": true}면 오탐으로 저장 (body 없으면 정탐) |
| GET /events?limit=50&before=id&type=flame | 지난 경보 목록 (닫힌 것 포함), 최근 것부터 |
| GET /admin/check | 관리자 비밀번호 맞는지 (맞으면 200, 틀리면 401) |
| POST /fleet/start | 비어 있는 역할(A·B)을 대기 로봇에게 나눠 주며 출발 (수동. 평소엔 서버가 자동으로 함) |
| POST /fleet/auto | {"on": true · false} 자동 출발 켜기 · 끄기 (도크 줄 맨 앞부터 한 대씩). 처음 값은 .env AUTO_START (기본 1) |
| POST /robots/{로봇}/patrol?role=A | 역할을 직접 정해 출발 |
| POST /robots/{로봇}/patrol?role=A&force=true | 주행 테스트: 도크 줄 · 도크 길 · 예약 검사를 넘겨 강제 출발. 교통 정리가 이 로봇을 세우지 않음 (다른 명령을 보내면 풀림) |
| POST /fleet/forget | 주행 테스트: {"robots": [...]} 또는 전부, 서버의 마커 · 역할 · 예약 기억을 지움 (Pi 기억은 그대로) |
| POST /fleet/dock_order | 주행 테스트: {"order": ["C", "B"]} 도크 줄 순서를 맨 앞부터 다시 정함 |
| POST /robots/{로봇}/cmd | 명령 직접 보내기 (body: {"cmd": "stop"} 등) |
| POST /mode | {"mode": "normal" · "evacuate"}, evacuate에는 "fire": 불난 마커 하나 또는 목록 (관리자 화재 확정, 지도에 없는 마커면 400). 대피 중에 다시 주면 더함, fire 없이 다시 evacuate면 그대로, normal로 돌리면 지움 |
| GET /status | 지금 상태 (확인용) |

관리자 잠금: .env에 ADMIN_PASSWORD를 적으면 경보 닫기 · 출발 · 명령 · 모드 변경은
헤더 X-Admin-Password가 맞을 때만 받는다 (틀리면 401). 비워 두면 잠그지 않는다 (개발용).

대피 안내: evacuate가 되면 dispatch.plan으로 마커마다 출구 방향을 구해 대시보드에
{"kind": "evac", "fire": 처음 불난 마커 또는 null, "fires": 불난 마커 전부, "danger": 불 주변 위험 구역 마커, "exits": [5, 9],
 "arrows": [{"marker", "dir", "exit", "path"}, ...]}를 보내고 (불이 번지면 다시 보냄),
마커와 보는 방향을 아는 로봇에는 guide(arrow)를 보낸다 (도크에서 쉬는 로봇은 뺌).
normal로 돌아가면 대피 안내도 끝 (mode 메시지로 앎). 서버가 guide를 보낸 로봇에는 resume을 보내 하던 순찰로 돌려보낸다.
그사이 관리자 stop이나 안전 정지로 hold가 guide가 아니게 된 로봇은 풀지 않는다 (사람이 확인하고 POST /robots/…/cmd resume).

출발은 서버 자동 (normal 모드일 때 1초마다): 빈 역할이 있으면 도크에서 쉬는 로봇 중 배터리가 가장 많은 로봇에 patrol.
Pi가 state에 hold(정지 이유: stop · line · board · no_ack ...)를 보내면 자동 출발에서 뺀다.
hold는 Pi가 patrol · resume을 받아야 풀리니, 사람이 POST /robots/…로 직접 보내야 다시 나간다.

state 메시지의 online이 false면 연결 끊김 (ONLINE_SEC초 넘게 state 없음). 끊길 때 한 번, 다시 붙을 때 다시 보낸다.

연결 끊김 (#39, 값은 fleet.py):
- 서버는 1초마다 ALIVE_TOPIC(potent/server/alive)에 {"ts", "mode"}를 보낸다 (retain 안 함: 서버가 죽으면 끊겨야 함).
  로봇은 이게 ROBOT_LOST_S(5초) 안 오면 다음 마커까지 가서 멈추고 hold "server"를 보낸다.
- 서버는 ONLINE_SEC(7초) 넘게 state가 없으면 끊김으로 보고, 그 로봇의 지금 · 다음 마커를 막고 역할을 비우지 않는다.
- CALL_HUMAN_SEC(30초) 안에 다시 붙으면: 위치를 확인하고 길이 비면 한 대씩(RESUME_GAP_S 간격) resume.
- 30초 넘게 끊기면 사람 호출: 대시보드에 {"kind": "link_alert", "robot", "marker", "stop_marker", "online", "active": true}.
  이 로봇은 다시 붙어도 자동으로 출발시키지 않는다 (Pi가 재부팅돼 hold null로 붙어도). 관리자가 가서 보고
  POST /robots/…/cmd(resume 등)나 /patrol을 보내면 {"active": false}로 경보를 내린다. state 메시지에도 "call_human": true/false.
| / | dashboard/ 폴더 (index.html이 생기면) |
"""
import argparse
import asyncio
import hmac
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from common import protocol
from server import dispatch, map_config
from server import traffic as traffic_mod
from server.events import EventLog
from server.fleet import ALIVE_TOPIC, CALL_HUMAN_SEC, ON_DUTY, ONLINE_SEC, START_GRACE_S, Fleet
from server.traffic import Traffic

log = logging.getLogger("server")

ROOT = Path(__file__).resolve().parent.parent
PHOTO_DIR = Path(__file__).resolve().parent / "photos"
DB_PATH = Path(__file__).resolve().parent / "events.sqlite3"
DASHBOARD_DIR = ROOT / "dashboard"
RESUME_GAP_S = 3        # 다시 붙은 로봇을 출발시킬 때 한 대씩, 이 간격으로
RESTORE_WAIT_S = 3      # 서버를 다시 켰을 때 대피 중이었으면, 로봇 state를 이만큼 받은 뒤 화살표를 다시 보냄
RESUME_RETRY_S = 10     # resume을 보냈는데도 hold server로 서 있으면 이만큼 뒤에 다시 시도
PHOTO_WAIT_S = 60       # 사진이 이벤트보다 먼저 오면 이만큼 기억해 뒀다가 이벤트가 오면 붙임
PHOTO_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.(jpg|jpeg|png)$")
ROBOT_NAME = re.compile(r"^[A-Za-z0-9]{1,16}$")   # 사진을 올린 로봇 이름 (ROBOT_ID). 파일 이름에 들어가 폴더 밖으로 못 나가게
PHOTO_MAX_BYTES = 5 * 1024 * 1024                  # 사진 한 장 최대 크기 (Pi 사진은 수십~수백 KB)


class Hub:
    """MQTT 스레드에서 온 메시지를 웹 서버 쪽 WebSocket들로 나눠 보낸다."""

    def __init__(self):
        self.clients = set()
        self.loop = None
        self.queue = None

    def start(self, loop):
        self.loop, self.queue = loop, asyncio.Queue()

    def push(self, msg):
        """어느 스레드에서든 부를 수 있다."""
        if self.loop:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, msg)

    async def pump(self):
        while True:
            msg = await self.queue.get()
            for ws in list(self.clients):
                try:
                    await ws.send_json(msg)
                except Exception as e:
                    log.info("대시보드 연결 끊김, 보내기 목록에서 뺌: %r", e)
                    self.clients.discard(ws)


class Server:
    """MQTT와 화면 사이에서 상태를 들고 있는 것. mqtt=False면 브로커 없이(시험용)."""

    def __init__(self, db_path=":memory:", photo_dir=PHOTO_DIR, mqtt=True, host="localhost", port=1883,
                 clock=time.time, admin_password=None, auto_start=True):
        self.clock = clock
        self.auto_start = auto_start
        self.evac = None    # 대피 중이면 대시보드로 보낸 대피 안내
        self.fire = None    # 처음 불난 마커 (대시보드 예전 칸). normal로 돌리면 지움
        self.fires = []     # 불 전부 (마커 또는 두 마커 사이 길 (a, b)), 생긴 순서 (관리자 확정 · 대피 중 새 불꽃 경보)
        self.flame_where = {}   # 불꽃 경보 번호 → 불 자리 (로봇이 가던 방향을 알면 길)
        self.guided = set() # 이번 대피에서 guide를 보낸 로봇 (대피가 끝나면 resume으로 풂)
        # 대피 자리 잡기 (12/04 실험): 도크에서 대기하던 로봇을 화살표 자리로 보냄
        self.evac_queue = []    # 아직 도크에서 안 나간 (로봇, 자리) 차례대로 (도크 길은 한 대씩)
        self.evac_go = {}       # 자리로 걸어가는 중인 로봇 → 자리 마커 (교통 정리는 이 로봇만 켬)
        self.evac_posted = set()  # 대피 때 도크에서 나간 로봇 (대피가 끝나면 도크로 돌려보냄)
        self.pending = []   # 대피 해제 뒤 다시 출발할 로봇 (예약이 될 때 한 대씩, tick)
        self.halted = False # 전체 정지 (POST /fleet/stop). 풀 때까지 어떤 출발도 안 함
        self.admin_password = admin_password or None   # 없으면 잠그지 않음
        self.fleet = Fleet(clock=clock)
        self.linked = {}    # 로봇 → 지난번에 본 연결 상태 (끊김·다시 붙음을 화면에 알리려고)
        self.alerts = {}    # 로봇 → 사람 호출 경보 (CALL_HUMAN_SEC 넘게 끊김)
        self.need_human = set()   # 오래 끊겼다 다시 붙은 로봇: 사람이 resume할 때까지 자동 출발 안 함
        self.early_photos = {}    # (로봇, ts_ms) → (사진 주소, 받은 시각): 이벤트보다 먼저 올라온 사진
        self.photo_lock = threading.Lock()   # 사진 붙이기와 이벤트 저장이 엇갈려 사진을 놓치지 않게
        self.rejoined = {}  # 로봇 → 다시 붙어 resume을 보낸 시각
        self.last_rejoin = -1e9
        self.alive = None   # 마지막으로 보낸 살아 있다는 신호
        self.events = EventLog(str(db_path), clock=clock)   # 받은 시각도 서버 시계 하나로
        self.traffic = Traffic(self.fleet)   # 교통 정리 (같은 마커 · 도크 길에서 부딪히지 않게)
        self.lock = threading.RLock()  # MQTT 스레드 · 1초 tick · HTTP가 traffic을 같이 건드림
        self.hub = Hub()
        self.mode = "normal"
        self.photo_dir = Path(photo_dir)
        self.host, self.port = host, port
        self.client = None
        self.sent = []      # mqtt=False일 때 보낸 것 (시험용)
        self.use_mqtt = mqtt
        self.restore_evac_at = None   # 서버를 다시 켜 대피를 이어 갈 때, 화살표를 다시 보낼 시각
        self.restore_state()

    # ---------- MQTT ----------
    def connect(self):
        if not self.use_mqtt:
            return
        import paho.mqtt.client as mqtt

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="potent-server")
        c.on_connect = lambda cl, u, f, rc, p=None: (
            log.info("브로커 연결 %s:%s (%s)", self.host, self.port, rc),
            cl.subscribe(f"{protocol.ROOT}/+/state", qos=0),
            cl.subscribe(f"{protocol.ROOT}/+/event", qos=1))
        c.on_message = lambda cl, u, m: self.on_mqtt(m.topic, m.payload)
        c.connect_async(self.host, self.port)
        c.loop_start()
        self.client = c

    def close(self):
        if self.client:
            self.client.loop_stop()
            self.client.disconnect()

    def publish(self, topic, msg, qos=1, own=False):
        """own: 교통 정리가 보낸 명령. 다른 곳(관리자, 출발)이 보낸 명령은 교통 정리에 알려 다시 판단하게 한다"""
        if self.client:
            self.client.publish(topic, protocol.pack(msg), qos=qos)
        else:
            self.sent.append((topic, msg))
        t = protocol.parse_topic(topic)
        if t and t[1] == "cmd":
            with self.lock:
                self.send_traffic(self.traffic.note_command(t[0], msg, own=own))

    def send_traffic(self, cmds):
        for robot, cmd in cmds:
            self.publish(protocol.topic(robot, "cmd"), cmd, own=True)

    def on_mqtt(self, topic, payload):
        """MQTT 수신 스레드가 부름. 이상한 메시지 하나로 스레드가 죽으면 상태를 못 받는데 alive는 계속 나가므로
        (12/03 검수: 130초 동안 alive 127번, state 0번) 처리 전체를 감싸고 그 메시지만 버린다"""
        try:
            self._on_mqtt(topic, payload)
        except Exception:
            log.exception("MQTT 메시지 처리 오류, 버림: %s", topic)

    def _on_mqtt(self, topic, payload):
        t = protocol.parse_topic(topic)
        if not t:
            return
        robot, kind = t
        try:
            msg = protocol.unpack(payload)
        except ValueError as e:
            log.warning("깨진 메시지 버림 %s: %s", topic, e)
            return
        if not isinstance(msg, dict):
            log.warning("JSON 객체가 아닌 메시지 버림 %s: %s", topic, type(msg).__name__)
            return
        if kind == "state":
            with self.lock:
                old = self.fleet.robots.get(robot)
                if old and self.clock() - old["seen"] > CALL_HUMAN_SEC and self.fleet.in_field(robot):
                    self.need_human.add(robot)
                self.fleet.update_state(robot, msg)
                self.fleet.robots[robot]["rtt_ms"] = self.rtt_ms(msg)
                if msg.get("dock_phase") == "queue":   # 줄에 섬: 새 마커를 안 읽으니 남은 예약을 풂 (D님 리뷰: 12가 계속 막힘)
                    self.traffic._drop(robot)
                # 전체 정지 중엔 위치만 기억 (stop보다 먼저 떠난 state로 wait · dock을 보내고 tick이 resume으로 풀어 로봇이 걸었음)
                walking = self.mode == "evacuate" and robot in self.evac_go   # 대피 자리로 가는 로봇만 교통 정리
                self.send_traffic(self.traffic.on_state(robot, active=(self.mode == "normal" or walking) and not self.halted))
                if walking:
                    self.evac_arrived(robot)
            if self.linked.get(robot) is False:
                log.info("%s 다시 연결됨", robot)
            self.linked[robot] = True
            self.hub.push(self.state_msg(robot))
        elif kind == "event":
            try:
                with self.photo_lock:
                    early = self.early_photos.pop((robot, msg.get("ts_ms")), None)
                    if early and not msg.get("photo") and self.clock() - early[1] <= PHOTO_WAIT_S:
                        msg["photo"] = early[0]
                    e = self.events.add(robot, msg)
            except ValueError as err:
                log.warning("%s 이벤트 버림: %s", robot, err)
                return
            log.info("이벤트 #%s %s %s", e["id"], robot, e["type"])
            self.hub.push(e)
            m = msg.get("marker")
            if msg["type"] == "flame" and m in map_config.MARKERS:
                where = self.flame_at(robot, m)
                self.flame_where[e["id"]] = where       # 마커 없이 화재 확정할 때 씀
                with self.lock:                         # 관리자의 대피 해제(set_mode)와 엇갈리지 않게
                    if self.mode == "evacuate" and self.add_fire(where):
                        log.warning("대피 중 %s에서 새 불꽃 (%s) → 대피 길 다시 계산", where, robot)
                        self.start_evac(self.fires)     # 불이 번짐: 그 자리도 피해서 다시 안내

    def tick(self):
        """1초마다: 살아 있다는 신호, 연결 끊긴 로봇 알리기 · 다시 출발, 교통 정리"""
        self.send_alive()
        for robot in list(self.fleet.robots):
            if self.linked.get(robot) and not self.fleet.online(robot):
                self.linked[robot] = False
                log.warning("%s 연결 끊김 (%d초 넘게 state 없음)", robot, ONLINE_SEC)
                self.hub.push(self.state_msg(robot))
            self.update_alert(robot)
        with self.lock:
            if self.restore_evac_at is not None and self.clock() >= self.restore_evac_at and self.mode == "evacuate":
                self.restore_evac_at = None
                log.warning("서버 다시 켬: 대피 안내를 다시 보냄 (불 %s)", self.fires)
                self.start_evac(self.fires)
            if self.mode == "normal" and not self.halted:
                self.rejoin()
                self.resume_pending()
            if self.mode == "evacuate" and not self.halted:   # 대피 자리 잡기: 도크 길이 비면 다음 로봇, 기다리던 로봇 풀기
                self.depart_evac_next()
                self.retry_evac_go()
                self.send_traffic([(r, m) for r, m in self.traffic.tick() if r in self.evac_go])
            if self.mode == "normal" and not self.halted:     # 전체 정지 중엔 기다리던 로봇도 풀지 않음
                self.send_traffic(self.traffic.tick())
            # 대피 해제 뒤 다시 출발할 로봇(pending)이 있는 동안은 자동 출발 안 함: 그 로봇은 아직 guide 상태라
            # 역할이 빈 것처럼 보여 도크 로봇에게 같은 역할을 줌 (12/03 시뮬레이션: A · C가 같은 A 코스)
            if self.auto_start and self.mode == "normal" and not self.halted and not self.pending                     and self.traffic.can_depart():
                # 도크 길은 한 대씩: 길이 비었을 때 한 대만 내보내고, 그 로봇이 고리로 나가면 다음 로봇
                # 도크 · 출동 지점으로 가는 중인 로봇은 빼고
                for topic, msg in self.fleet.auto_assign(auto=True, exclude=self.traffic.busy(), limit=1):
                    robot = topic.split("/")[1]
                    self.publish(topic, msg, own=True)
                    log.info("자동 출발 %s 역할 %s", robot, msg["role"])
                    self.send_traffic(self.traffic.departed(robot))

    def safe_tick(self):
        """1초 타이머가 부름. tick이 한 번 터져도 타이머가 멈추지 않게 (멈추면 alive가 끊겨 로봇이 다 섬)"""
        try:
            self.tick()
        except Exception:
            log.exception("tick 오류 (다음 초에 다시)")

    def attach_photo(self, robot, ts_ms, url):
        """올라온 사진을 robot + ts_ms 이벤트에 붙이고 바뀐 이벤트를 화면에 다시 보냄 (같은 id). 붙인 이벤트 번호.
        이벤트가 아직 안 왔으면 PHOTO_WAIT_S 동안 기억해 뒀다가 이벤트가 오면 붙이고 None"""
        with self.photo_lock:
            now = self.clock()
            self.early_photos = {k: v for k, v in self.early_photos.items() if now - v[1] <= PHOTO_WAIT_S}
            e = self.events.set_photo(robot, ts_ms, url)
            if e is None:
                self.early_photos[(robot, ts_ms)] = (url, now)
                return None
        log.info("이벤트 #%s에 사진 %s", e["id"], url)
        self.hub.push(e)
        return e["id"]

    def send_alive(self):
        """살아 있다는 신호. retain 안 함 (서버가 죽으면 로봇이 바로 알아야 함). 시험용(mqtt=False)은 sent에 안 쌓고 따로"""
        self.alive = {"ts": round(self.clock(), 1), "ts_ms": int(self.clock() * 1000), "mode": self.mode}
        if self.client:
            self.client.publish(ALIVE_TOPIC, protocol.pack(self.alive), qos=0, retain=False)

    def rtt_ms(self, msg):
        """왕복 시간(ms) = 지금 - Pi가 돌려준 alive.ts_ms - Pi가 alive를 받고 state를 보내기까지 들고 있던 시간.
        서버 시계끼리 빼므로 Pi 시계가 틀려도 맞음. 값이 없거나 이상하면 None"""
        sent, hold = msg.get("alive_ts_ms"), msg.get("alive_hold_ms", 0)
        if type(sent) is not int or type(hold) not in (int, float):
            return None
        rtt = int(self.clock() * 1000) - sent - int(hold)
        return rtt if 0 <= rtt < 60_000 else None

    def update_alert(self, robot):
        """CALL_HUMAN_SEC 넘게 끊긴 로봇은 사람 호출. 다시 붙어 사람이 resume해 hold가 풀리면 내림"""
        s = self.fleet.robots[robot]
        long_lost = self.fleet.lost(robot) and self.clock() - s["seen"] > CALL_HUMAN_SEC
        need = long_lost or robot in self.need_human   # 재부팅으로 hold가 풀려 붙어도 사람이 볼 때까지
        if need and robot not in self.alerts:
            nxt = self.traffic.next_marker(robot)
            self.alerts[robot] = {"kind": "link_alert", "robot": robot, "marker": s.get("marker"),
                                  "stop_marker": nxt if nxt is not None else s.get("marker"),
                                  "online": self.fleet.online(robot), "active": True}
            log.warning("%s %d초 넘게 끊김 → 사람 호출 (마커 %s 근처)", robot, CALL_HUMAN_SEC,
                        self.alerts[robot]["stop_marker"])
            self.hub.push(self.alerts[robot])
        elif not need and robot in self.alerts and self.fleet.online(robot):
            self.need_human.discard(robot)
            log.info("%s 사람 호출 해제", robot)
            self.hub.push({**self.alerts.pop(robot), "online": True, "active": False})

    def rejoin(self):
        """연결이 끊겨 섰다가(hold server) 다시 붙은 로봇을 한 대씩 다시 출발. 오래 끊겼던 로봇은 사람이 직접.
        서버를 다시 켜 기록이 없는데 wait으로 서 있는 로봇(교통 정리가 세운 것)도 같이:
        wait은 서버가 풀어 줘야만 움직이니 그대로 두면 영원히 섬.
        normal인데 guide로 서 있는 로봇(대피 해제 대기 중 서버를 다시 켬 · 대기 중 끊겼다 붙음)도 같음"""
        now = self.clock()
        if now - self.last_rejoin < RESUME_GAP_S:
            return
        for robot in sorted(self.fleet.robots):
            s = self.fleet.robots[robot]
            orphan = ((s.get("hold") == "wait" and robot not in self.traffic.waiting)
                      or (s.get("hold") == "guide" and robot not in self.pending)) \
                and now - self.traffic.sent_at.get(robot, -1e9) >= START_GRACE_S   # 방금 resume을 보낸 로봇은 아직 wait · guide일 수 있음
            if not self.fleet.online(robot) or not (s.get("hold") == "server" or orphan) or not self.fleet.in_field(robot) \
                    or robot in self.need_human \
                    or now - self.rejoined.get(robot, -1e9) < RESUME_RETRY_S:
                continue
            cmds = self.traffic.rejoin(robot)
            if cmds:
                self.rejoined[robot] = self.last_rejoin = now
                self.send_traffic(cmds)
                return

    # ---------- 출발 (모든 출발이 여기를 거침) ----------
    def depart(self, robot, role=None):
        """사람이 출발시킬 때(/fleet/start · /robots/…/patrol · /cmd resume)와 대피 해제 뒤.
        자동 출발과 같은 규칙: 도크의 로봇은 줄 맨 앞이고 도크 길이 비었을 때만, 현장 로봇은 다음 마커를 예약할 수
        있을 때만 보낸다. 안 되면 아무것도 안 보내고 ValueError(이유). 보낸 [(토픽, 메시지)]를 돌려준다"""
        explicit_role = role is not None   # E5: 사람이 역할을 정해 출발시킴 (대피 해제 · resume은 아님)
        if self.halted:
            raise ValueError("전체 정지 중 (POST /fleet/stop {\"on\": false}로 풀어야 출발)")
        if self.mode != "normal":
            raise ValueError("대피 중에는 출발 안 함")
        if not self.fleet.online(robot):
            raise ValueError(f"{robot} 로봇이 연결돼 있지 않음")
        role = role or self.fleet.role_of(robot) or self.fleet.robots[robot].get("role")
        from_dock = explicit_role and os.getenv("DEPART_FROM_DOCK", "1") != "0"   # E5: 사람 출발은 늘 도크에서 (예전 마커 기억 무시)
        if from_dock or not self.fleet.in_field(robot):        # 도크에서 나감
            line = self.fleet.dock_line()
            if line and line[0] != robot and (robot in line or not from_dock):
                raise ValueError(f"도크 줄 맨 앞({line[0]})만 나갈 수 있음")
            lane = self.traffic.lanes.get(traffic_mod.DOCK_LANE)
            in_way = [r for r in self.fleet.robots if r != robot and self.traffic.in_dock_way(r)]
            if lane not in (None, robot) or in_way:           # 자기가 잡은 길(출발 직후 멈춘 로봇의 재개)은 괜찮음
                raise ValueError("도크 길(12-15)을 다른 로봇이 쓰는 중")
            if role is None:
                raise ValueError("역할이 없음: /robots/…/patrol?role=A로 역할을 정해 출발")
            pairs = self.fleet.assign(robot, role)
            for topic, msg in pairs:
                self.publish(topic, msg)                       # 예전 /patrol처럼 교통 정리에도 알림 (note_command)
            self.send_traffic(self.traffic.departed(robot))
            log.info("%s 도크에서 출발 (역할 %s)", robot, role)
            return [{"topic": t, "msg": m} for t, m in pairs]
        if self.fleet.robots[robot].get("dock_phase") == "in":  # 도크 사각형으로 들어가다 섬: 줄까지 마커 없이 걸으니
            msg = protocol.command("resume")                    # 예약 없이 resume (예약하면 12가 안 풀림, D님 리뷰)
            self.publish(protocol.topic(robot, "cmd"), msg)
            log.info("%s 도크 사각형에서 다시 출발 (예약 없음)", robot)
            return [{"topic": protocol.topic(robot, "cmd"), "msg": msg}]
        old = self.fleet.role_of(robot)                        # 현장: 다음 마커를 먼저 예약
        new_role = role is not None and role != old
        if new_role:
            self.fleet.assign(robot, role)
        cmds = self.traffic.rejoin(robot)
        if not cmds:
            if new_role:                                       # 출발 못 하면 역할도 되돌림
                del self.fleet.roles[role]
                if old:
                    self.fleet.roles[old] = robot
            raise ValueError("다음 마커가 비지 않았거나 위치를 모름 (잠시 뒤 다시)")
        if new_role:                                           # 새 역할로 걸어야 하니 resume 대신 patrol
            cmds = [(robot, protocol.command("patrol", role=role))]
        self.send_traffic(cmds)
        return [{"topic": protocol.topic(r, "cmd"), "msg": m} for r, m in cmds]

    # ---------- 주행 테스트 (서버 규칙을 넘는 명령) ----------
    def force_depart(self, robot, role):
        """강제 출발: 도크 줄 · 도크 길 · 다음 마커 예약 검사를 넘기고 patrol을 보냄. 그 역할을 다른 로봇이 맡고 있어도 가져옴.
        교통 정리는 이 로봇에 wait을 보내지 않고, 다른 로봇이 이 로봇을 피함 (Traffic.free).
        전체 정지 · 대피 중 · 끊김은 넘기지 않음 (전체 정지는 POST /fleet/stop {"on": false}로 먼저 풂)"""
        if self.halted:
            raise ValueError("전체 정지 중 (POST /fleet/stop {\"on\": false}로 풀어야 출발)")
        if self.mode != "normal":
            raise ValueError("대피 중에는 출발 안 함")
        if robot not in self.fleet.robots or not self.fleet.online(robot):
            raise ValueError(f"{robot} 로봇이 연결돼 있지 않음")
        role = role or self.fleet.role_of(robot) or self.fleet.robots[robot].get("role")
        if role is None:
            raise ValueError("역할이 없음: role=A처럼 역할을 정해 출발")
        at_dock = not self.fleet.in_field(robot)
        self.need_human.discard(robot)
        self.pending = [r for r in self.pending if r != robot]
        pairs = self.fleet.assign(robot, role, force=True)
        for topic, msg in pairs:
            self.publish(topic, msg, own=True)               # own: note_command가 강제 표시를 풀지 않게
        self.send_traffic(self.traffic.force(robot, at_dock))
        log.warning("%s 강제 출발 (역할 %s, %s)", robot, role, "도크에서" if at_dock else "현장에서")
        return [{"topic": t, "msg": m} for t, m in pairs]

    def forget(self, robots=None):
        """서버의 마커 · 역할 · 예약 · 기다림 · 도크 길 기억을 지움 (서버를 다시 켜는 것과 같은 효과, 대피 · 전체 정지는 그대로).
        robots가 없으면 전부. 로봇(Pi)의 마커 기억은 지우지 않음"""
        names = sorted(self.fleet.robots) if not robots else list(robots)
        for robot in names:
            self.fleet.forget(robot)
            self.traffic.forget(robot)
            self.rejoined.pop(robot, None)
            self.need_human.discard(robot)
        self.pending = [r for r in self.pending if r not in names]
        log.warning("서버 기억 지움: %s", ", ".join(names) or "없음")
        return names

    def resume_pending(self):
        """대피 해제 뒤 기다리는 로봇을 다음 마커가 빌 때 한 대씩 출발 (RESUME_GAP_S 간격)"""
        now = self.clock()
        if not self.pending or now - self.last_rejoin < RESUME_GAP_S:
            return
        for robot in list(self.pending):
            if not self.fleet.online(robot):                   # 끊김: 빼고 다시 붙으면 rejoin이 맡음 (목록이 안 비면 자동 출발이 멈춤)
                self.pending.remove(robot)
                continue
            hold = self.fleet.robots.get(robot, {}).get("hold")
            if hold not in ("guide", None):                    # 그사이 다른 이유로 섬 (관리자 stop 등): 사람이 봄
                self.pending.remove(robot)
                continue
            try:
                self.depart(robot)
            except ValueError:
                continue
            self.pending.remove(robot)
            self.last_rejoin = now
            log.info("대피 끝, %s 다시 출발 (예약)", robot)
            return

    def halt_all(self, on):
        """전체 정지. 켜면 모든 로봇에 stop, 대피 해제 대기 목록을 비우고, 풀 때까지 자동 출발 · 재연결 출발 ·
        대피 해제 출발 · 사람 출발을 모두 막음. 풀어도 스스로 출발시키지 않음 (사람이 출발 요청 → depart)"""
        self.halted = bool(on)
        if self.halted:
            self.pending.clear()
            for robot in sorted(self.fleet.robots):
                if robot in self.guided:      # 대피 화살표를 띄우고 이미 서 있음: stop을 보내면 엣지가 화살표를 끔 (팀장님 리뷰)
                    continue
                self.publish(protocol.topic(robot, "cmd"), protocol.command("stop"))
        self.save_state()
        log.warning("전체 정지 %s", "켬" if self.halted else "풂")
        self.hub.push({"kind": "halt", "on": self.halted})

    # ---------- 화면으로 보낼 것 ----------
    def state_msg(self, robot):
        s = {k: v for k, v in self.fleet.robots[robot].items() if k != "seen"}
        line = self.fleet.dock_line()
        return {"kind": "state", "robot": robot, **s,
                "dock_pos": line.index(robot) + 1 if robot in line else None,   # 도크 줄 순서 (1 = 맨 앞, 다음에 나감)
                "role": self.fleet.role_of(robot) or s.get("role"),
                "online": self.fleet.online(robot), "call_human": robot in self.alerts,
                "seen_ago": round(self.clock() - self.fleet.robots[robot]["seen"], 1)}

    def snapshot(self):
        return ([self.state_msg(r) for r in sorted(self.fleet.robots)]
                + [{"kind": "mode", "mode": self.mode}, {"kind": "halt", "on": self.halted}]
                + ([self.evac] if self.evac else [])
                + list(self.alerts.values())
                + self.events.open_events())

    def send_all(self, pairs):
        for topic, msg in pairs:
            self.publish(topic, msg)
        return [{"topic": t, "msg": m} for t, m in pairs]

    def set_mode(self, mode, fire=None):
        """fire: 관리자가 화재 확정한 마커 (evacuate일 때만). 잘못되면 아무것도 바꾸지 않고 ValueError"""
        if mode not in protocol.MODES:
            raise ValueError("모르는 모드: " + str(mode))
        if fire is not None:
            if mode != "evacuate":
                raise ValueError("fire는 evacuate일 때만 받음")
            fire = fire if isinstance(fire, list) else [fire]       # 목록 안의 [a, b]는 두 마커 사이 길
            if not fire:
                raise ValueError("fire가 비었음")
            fire = [dispatch.fire_item(f) for f in fire]            # bool · "7" · 없는 번호 · 안 이어진 길은 ValueError
        forced = os.getenv("FIRE_FORCE", "").strip()   # 시연용: 화재 자리 고정 "1-5"(두 마커 사이 길) 또는 "3" (확정 때 무엇이 오든 이것으로)
        if mode == "evacuate" and forced:
            fire = [dispatch.fire_item([int(x) for x in forced.split("-")] if "-" in forced else int(forced))]
        with self.lock:   # MQTT 스레드(대피 중 새 불꽃) · 1초 tick(대피 해제 대기 출발)과 대피 상태를 같이 건드림 (검수 16번)
            was = self.mode
            self.mode = mode
            self.restore_evac_at = None
            if mode != was:
                self.traffic.reset()
            if mode == "normal":
                self.evac, self.fire, self.fires = None, None, []
            self.publish(protocol.MODE_TOPIC, {"mode": mode})
            self.hub.push({"kind": "mode", "mode": mode})
            if mode == "evacuate":
                for f in fire or []:                # 관리자가 확정한 마커. 대피 중 다시 주면 더함 (normal이면 지움)
                    self.add_fire(f)
                if not self.fires:
                    for f in self.recent_flames():  # 마커 없이 확정: 최근 불꽃 경보 자리를 불로
                        self.add_fire(f)
                self.start_evac(self.fires)
            elif was == "evacuate":
                self.end_evac()
            self.save_state()

    def add_fire(self, where):
        """불 더하기 (마커 또는 두 마커 사이 길 (a, b)). 새로 더했으면 True"""
        where = dispatch.fire_item(where)
        if where in self.fires:
            return False
        self.fires.append(where)
        if self.fire is None:
            self.fire = where if isinstance(where, int) else where[0]
        log.warning("불 위치 %s (지금 불: %s)", where, self.fires)
        self.save_state()
        return True

    def flame_at(self, robot, marker):
        """불꽃 경보 자리: 카메라는 앞을 보니, 로봇이 가던 방향을 알면 지난 마커와 다음 마커 사이 길, 모르면 지난 마커"""
        forced = os.getenv("FIRE_FORCE", "").strip()   # 시연용 고정 자리
        if forced:
            return dispatch.fire_item([int(x) for x in forced.split("-")] if "-" in forced else int(forced))
        heading = self.fleet.heading.get(robot)
        ahead = [n for n in dispatch.edges()[marker] if dispatch.compass(marker, n) == heading]
        return (marker, ahead[0]) if ahead else marker

    def recent_flames(self):
        """최근 FIRE_EVENT_S초 안에 온, 아직 닫히지 않은 불꽃 경보의 마커 (오래된 것부터)"""
        since = (self.clock() - map_config.FIRE_EVENT_S) * 1000
        out = []
        for e in self.events.open_events():
            m = e.get("marker")
            if e.get("type") == "flame" and e["received_ms"] >= since and m in map_config.MARKERS:
                w = self.flame_where.get(e["id"], m)     # 서버를 다시 켜면 길은 잊고 마커로
                if w not in out:
                    out.append(w)
        return out

    def start_evac(self, fire=None):
        """마커마다 출구 방향을 구해 대시보드로 보내고, 로봇마다 화살표(guide)를 보낸다. fire: 피할 마커 (하나 또는 목록)"""
        fires = list(fire or [])
        arrows = dispatch.plan(fire=fires)
        self.evac = {"kind": "evac", "fire": self.fire,
                     "fires": [f if isinstance(f, int) else list(f) for f in fires],
                     "danger": sorted(dispatch.danger_zone(fires)),
                     "exits": list(map_config.EXITS), "arrows": arrows}
        self.hub.push(self.evac)
        cmds = [(r, c) for r, c in dispatch.guide_commands(self.fleet, arrows) if r not in self.evac_go]   # 자리로 가는 중이면 도착해서
        for robot, cmd in cmds:
            log.info("대피 안내 %s 화살표 %s", robot, cmd["arrow"])
            self.publish(protocol.topic(robot, "cmd"), cmd)
            self.guided.add(robot)
        given = {r for r, _ in cmds}
        for robot in sorted(self.fleet.robots):   # 위치 · 방향을 몰라 화살표를 못 받은 현장 로봇이 순찰을 계속하지 않게
            if robot not in given and self.fleet.in_field(robot) and robot not in self.evac_go:
                log.warning("대피 안내를 못 보냄 (위치 · 방향 모름) %s → stop", robot)
                self.publish(protocol.topic(robot, "cmd"), protocol.command("stop"))
        self.plan_evac_posts(arrows, fires)

    def plan_evac_posts(self, arrows, fires):
        """대피 자리 잡기 (12/04 실험): 도크에서 대기하던 로봇을 EVAC_POSTS대까지 화살표 자리로 보냄.
        자리는 dispatch.evac_posts (불 · 위험 구역 · 다른 로봇 자리 · 가는 길에 로봇이 있는 곳은 뺌). 이미 보냈으면 다시 안 고름"""
        count = int(os.getenv("EVAC_POSTS", "2"))
        if count <= 0 or self.evac_queue or self.evac_go or self.evac_posted:
            return
        waiting = [r for r in self.fleet.dock_line() if self.fleet.online(r)]
        occupied = {self.fleet.robots[r].get("marker") for r in self.fleet.robots
                    if self.fleet.online(r) and self.fleet.in_field(r)} - {None}
        posts = dispatch.evac_posts(arrows, fires, occupied=occupied, count=min(count, len(waiting)))
        self.evac_queue = list(zip(waiting, posts))
        fixed = os.getenv("EVAC_ASSIGN", "").strip()   # 시연용 고정 배정 "C:11,D:7" (적힌 순서대로 출발). 불 · 위험 구역 · 다른 로봇 자리면 뺌
        if fixed:
            bad = set(dispatch.fire_parts(fires)[0]) | dispatch.danger_zone(fires) | occupied
            pairs = [(r.strip(), int(m)) for r, m in (x.split(":") for x in fixed.split(",") if ":" in x)]
            self.evac_queue = [(r, m) for r, m in pairs if r in waiting and m not in bad]
        if self.evac_queue:
            log.warning("대피 자리 잡기: %s", ", ".join("%s → %s" % p for p in self.evac_queue))
        elif waiting:
            log.warning("대피 자리 잡기: 보낼 자리가 없음 (불 %s, 다른 로봇 %s)", fires, sorted(occupied))
        self.depart_evac_next()

    def depart_evac_next(self):
        """도크 길이 비었으면 다음 로봇을 자리로 (go zone=자리). 한 대씩"""
        if not self.evac_queue or not self.traffic.can_depart():
            return
        robot, post = self.evac_queue.pop(0)
        if not self.fleet.online(robot):
            log.warning("대피 자리 잡기: %s 연결 끊김 → 건너뜀", robot)
            return
        self.evac_go[robot] = post
        self.publish(protocol.topic(robot, "cmd"), protocol.command("go", zone=post))
        self.send_traffic(self.traffic.departed(robot))
        log.warning("대피 자리 잡기: %s 도크에서 출발 → %s", robot, post)

    def retry_evac_go(self):
        """자리로 가던 로봇이 안전 정지(보드 연결 · 선 놓침 등)로 섰으면 EVAC_RETRY_S마다 그 자리로 다시 보냄 (12/04 이벤트 7회차 D)"""
        now = self.clock()
        if not hasattr(self, "evac_retry_at"):
            self.evac_retry_at = {}
        for robot, post in list(self.evac_go.items()):
            s = self.fleet.robots.get(robot, {})
            if s.get("status") != "idle" or s.get("hold") in (None, "wait", "guide", "stop") or not self.fleet.online(robot):
                continue
            if now - self.evac_retry_at.get(robot, -1e9) < float(os.getenv("EVAC_RETRY_S", "5")):
                continue
            self.evac_retry_at[robot] = now
            log.warning("대피 자리 잡기: %s가 %s로 섬 → %s로 다시 보냄", robot, s.get("hold"), post)
            self.publish(protocol.topic(robot, "cmd"), protocol.command("go", zone=post))

    def evac_arrived(self, robot):
        """자리로 가던 로봇이 자리 마커에 닿아 섰으면 그 자리 화살표(guide)"""
        post = self.evac_go.get(robot)
        s = self.fleet.robots.get(robot, {})
        if post is None or s.get("marker") != post or s.get("status") != "idle" or not self.evac:
            return
        a = next((x for x in self.evac["arrows"] if x["marker"] == post), None)
        if a is None:
            return
        p = a["path"]
        then = dispatch.compass(p[1], p[2]) if len(p) >= 3 else None
        d = dispatch.EXIT_DIR.get(post, a["dir"]) if a["dir"] == "here" else a["dir"]
        arrow = dispatch.robot_arrow(d, self.fleet.heading.get(robot), then) or "x"
        del self.evac_go[robot]
        self.evac_posted.add(robot)
        self.guided.add(robot)
        self.traffic._drop(robot)
        log.warning("대피 자리 잡기: %s가 %s에 도착 → 화살표 %s", robot, post, arrow)
        self.publish(protocol.topic(robot, "cmd"), protocol.command("guide", arrow=arrow))

    def end_evac(self):
        """대피 해제: 서버가 guide로 세운 로봇을 resume으로 풀어 하던 순찰로. 다른 이유로 멈춘 로봇은 그대로"""
        for robot in sorted(self.guided):
            hold = self.fleet.robots.get(robot, {}).get("hold", "guide")   # hold 칸이 없는 Pi면 guide로 봄
            if hold not in ("guide", None):
                log.info("대피 끝, %s는 %s로 멈춰 있어 풀지 않음", robot, hold)
                continue
            if self.halted:                   # 전체 정지 중: guide로 두지 않고 stop (정지를 풀어도 사람이 출발시킬 때까지 섬)
                self.publish(protocol.topic(robot, "cmd"), protocol.command("stop"))
                continue
            log.info("대피 끝, %s 다시 출발 대기 (다음 마커 예약되면 출발)", robot)
            if robot not in self.pending:
                self.pending.append(robot)
        self.guided.clear()
        for robot in sorted(self.evac_posted | set(self.evac_go)):   # 대피 자리로 나갔던 로봇은 순찰이 아니라 도크로
            if robot in self.pending:
                self.pending.remove(robot)
            log.info("대피 끝, %s 도크로 복귀", robot)
            self.publish(protocol.topic(robot, "cmd"), protocol.command("dock"))
        self.evac_queue, self.evac_go, self.evac_posted = [], {}, set()

    def save_state(self):
        """대피 · 불 위치 · 전체 정지를 기록 파일에 남김 (서버를 다시 켜도 이어 가게, 검수 15번)"""
        self.events.set_value("server", {"mode": self.mode, "halted": self.halted,
                                         "fires": [f if isinstance(f, int) else list(f) for f in self.fires],
                                         "heading": dict(self.fleet.heading)})   # 대피 화살표는 방향이 있어야 줌

    def restore_state(self):
        """서버를 다시 켤 때: 전체 정지는 그대로, 대피 중이었으면 대피 모드로 이어 가고 RESTORE_WAIT_S 뒤 화살표를 다시 보냄
        (그사이 로봇 위치를 받음). 기록이 없거나(:memory:) 깨졌으면 normal로 시작"""
        s = self.events.get_value("server")
        if not isinstance(s, dict):
            return
        self.halted = bool(s.get("halted"))
        if s.get("mode") == "evacuate":
            self.mode = "evacuate"
            # 다시 켠 서버는 로봇이 마커를 바꿀 때만 방향을 앎. 대피 중엔 로봇이 서 있으니 저장한 방향으로
            # (없으면 화살표 대신 stop을 받아 화살표가 꺼짐: 12/03 재시작 시뮬레이션)
            heading = s.get("heading")
            if isinstance(heading, dict):
                self.fleet.heading.update({r: h for r, h in heading.items() if isinstance(r, str) and isinstance(h, str)})
            for f in s.get("fires") or []:
                try:
                    self.add_fire(f)
                except (ValueError, TypeError):
                    log.warning("저장된 불 위치 버림: %r", f)
            self.restore_evac_at = self.clock() + RESTORE_WAIT_S
        log.warning("서버 다시 켬: 모드 %s, 불 %s, 전체 정지 %s", self.mode, self.fires, self.halted)

    def is_admin(self, password):
        if not self.admin_password:
            return True
        return hmac.compare_digest((password or "").encode(), self.admin_password.encode())


def create_app(server):
    @asynccontextmanager
    async def lifespan(app):
        server.hub.start(asyncio.get_running_loop())
        pump = asyncio.create_task(server.hub.pump())

        async def ticker():
            while True:
                await asyncio.sleep(1)
                server.safe_tick()
        tick = asyncio.create_task(ticker())
        server.connect()
        yield
        pump.cancel()
        tick.cancel()
        server.close()

    app = FastAPI(title="potent 관제 서버", lifespan=lifespan)

    def admin(x_admin_password: str = Header(None)):
        if not server.is_admin(x_admin_password):
            raise HTTPException(401, "관리자 비밀번호가 틀림")
    lock = [Depends(admin)]

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        for msg in server.snapshot():
            await sock.send_json(msg)
        server.hub.clients.add(sock)
        try:
            while True:
                await sock.receive_text()      # 화면 → 서버는 HTTP로. 여기선 끊김만 본다
        except WebSocketDisconnect:
            pass
        finally:
            server.hub.clients.discard(sock)

    @app.post("/photos")
    async def upload_photo(file: UploadFile = File(...), robot: str = Form(""), ts_ms: str = Form("")):
        """ts_ms를 같이 보내면 그 로봇의 그 이벤트에 사진을 붙인다 (이벤트는 사진 없이 먼저 보냄)"""
        try:
            key = int(ts_ms) if ts_ms else None
        except ValueError:
            raise HTTPException(400, "ts_ms는 정수(ms)")
        if key is not None and not robot:
            raise HTTPException(400, "ts_ms를 보낼 때는 robot도")
        if robot and not ROBOT_NAME.match(robot):          # 12/03 검수: robot이 파일 이름에 들어가 폴더 밖 저장 가능
            raise HTTPException(400, "robot은 영문 · 숫자 1~16자")
        body = await file.read(PHOTO_MAX_BYTES + 1)
        if len(body) > PHOTO_MAX_BYTES:
            raise HTTPException(413, f"사진은 {PHOTO_MAX_BYTES // (1024 * 1024)}MB까지")
        name = Path(file.filename or "").name
        if not PHOTO_NAME.match(name):
            name = f"{robot or 'X'}_{time.strftime('%m%d_%H%M%S')}.jpg"
        server.photo_dir.mkdir(parents=True, exist_ok=True)
        dst, i = server.photo_dir / name, 2
        while dst.exists():
            dst, i = server.photo_dir / f"{Path(name).stem}_{i}{Path(name).suffix}", i + 1
        if dst.resolve().parent != server.photo_dir.resolve():   # 혹시 모를 폴더 밖 저장을 한 번 더 막음
            raise HTTPException(400, "사진 이름이 잘못됨")
        dst.write_bytes(body)
        url = "/photos/" + dst.name
        return {"url": url, "event": server.attach_photo(robot, key, url) if key is not None else None}

    @app.get("/photos/{name}")
    def get_photo(name: str):
        p = server.photo_dir / name
        if not PHOTO_NAME.match(name) or not p.is_file():
            raise HTTPException(404, "사진 없음")
        return FileResponse(p)

    @app.post("/events/{event_id}/check", dependencies=lock)
    def check_event(event_id: int, body: dict = None):
        e = server.events.check(event_id, false_alarm=bool((body or {}).get("false_alarm")))
        if not e:
            raise HTTPException(404, "이벤트 없음")
        server.hub.push(e)
        return e

    @app.get("/events")
    def list_events(limit: int = 50, before: int = None, type: str = None):
        return server.events.history(limit=max(1, min(limit, 500)), before=before, type=type)

    @app.get("/admin/check", dependencies=lock)
    def admin_check():
        return {"ok": True}

    @app.post("/fleet/start", dependencies=lock)
    def fleet_start():
        """빈 역할을 도크 줄 맨 앞 로봇에게 줘서 한 대 출발 (자동 출발과 같은 규칙, 배터리 기준만 BATTERY_RETURN 초과)"""
        with server.lock:
            busy = {n for n in server.fleet.roles.values() if server.fleet.on_duty(n) or server.fleet.lost(n)}
            free = [r for r in protocol.ROLES if server.fleet.roles.get(r) not in busy]   # auto_assign과 같은 기준 (팀장님 리뷰)
            line = server.fleet.dock_line()
            if not free or not line:
                return {"sent": []}
            if server.fleet.role_of(line[0]):                  # 맨 앞 로봇이 방금 역할을 받아 아직 나가는 중
                raise HTTPException(409, f"도크 줄 맨 앞 {line[0]}이 나가는 중 (나간 뒤 다음 로봇)")
            b = server.fleet.battery(line[0])
            if b is None or b <= map_config.BATTERY_RETURN:
                raise HTTPException(409, f"도크 줄 맨 앞 {line[0]} 배터리 {b} (출발 안 함)")
            try:
                return {"sent": server.depart(line[0], free[0])}
            except ValueError as e:
                log.warning("출발 거부: %s", e)
                raise HTTPException(409, str(e))

    @app.post("/fleet/stop", dependencies=lock)
    def fleet_stop(body: dict):
        """{"on": true} 전체 정지, {"on": false} 풀기 (풀어도 스스로 출발 안 함)"""
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "on은 true · false")
        with server.lock:
            server.halt_all(on)
        return {"halted": server.halted}

    @app.post("/fleet/auto", dependencies=lock)
    def fleet_auto(body: dict):
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "on은 true · false")
        with server.lock:
            server.auto_start = on
        log.info("자동 출발 %s (줄 %s)", "켬" if on else "끔", server.fleet.dock_line())
        return {"auto_start": on, "dock_line": server.fleet.dock_line()}

    @app.post("/fleet/forget", dependencies=lock)
    def fleet_forget(body: dict = None):
        """{"robots": ["B", "C"]} 그 로봇들, 없으면 전부: 서버의 마커 · 역할 · 예약 기억을 지움 (서버를 다시 켜지 않고)"""
        robots = (body or {}).get("robots")
        if robots is not None and (not isinstance(robots, list) or not all(isinstance(r, str) for r in robots)):
            raise HTTPException(400, "robots는 로봇 이름 목록")
        with server.lock:
            return {"forgot": server.forget(robots)}

    @app.post("/fleet/dock_order", dependencies=lock)
    def fleet_dock_order(body: dict):
        """{"order": ["C", "B", "D"]} 도크 줄 순서를 맨 앞부터 다시 정함 (서버를 다시 켜지 않고)"""
        order = body.get("order")
        if not isinstance(order, list) or not order or not all(isinstance(r, str) for r in order):
            raise HTTPException(400, "order는 맨 앞부터 로봇 이름 목록")
        with server.lock:
            server.fleet.set_dock_order(order)
            line = server.fleet.dock_line()
        log.warning("도크 줄 순서 다시 정함 %s → 지금 줄 %s", order, line)
        return {"dock_line": line}

    @app.post("/robots/{robot}/patrol", dependencies=lock)
    def robot_patrol(robot: str, role: str, force: bool = False):
        """force=true: 주행 테스트의 강제 출발 (Server.force_depart)"""
        if role not in protocol.ROLES:
            raise HTTPException(400, "모르는 역할: " + str(role))
        try:
            with server.lock:
                if force:
                    return {"sent": server.force_depart(robot, role), "forced": True}
                holder = server.fleet.roles.get(role)
                if holder and holder != robot and server.fleet.online(holder) \
                        and server.fleet.robots[holder].get("status") in ON_DUTY:
                    raise ValueError(f"역할 {role}은 {holder}가 순찰 중")
                sent = server.depart(robot, role)
        except ValueError as e:
            log.warning("%s 역할 %s 출발 거부: %s", robot, role, e)
            raise HTTPException(409, str(e))
        server.need_human.discard(robot)     # 출발이 된 뒤에만 사람 호출 해제 (409면 그대로)
        return {"sent": sent}

    @app.post("/robots/{robot}/cmd", dependencies=lock)
    def robot_cmd(robot: str, body: dict):
        try:
            msg = protocol.command(body.pop("cmd", ""), **body)
        except (ValueError, TypeError) as e:
            log.warning("%s 명령 거부: %s", robot, e)
            raise HTTPException(400, str(e))
        if msg["cmd"] == "resume" and robot in server.evac_go:   # 대피 자리로 가던 로봇: 그 자리로 다시 (대피 중 depart는 거부되므로)
            sent = server.send_all([(protocol.topic(robot, "cmd"), protocol.command("go", zone=server.evac_go[robot]))])
        elif msg["cmd"] == "resume":            # 다시 출발도 예약 · 도크 줄을 거침 (12/03 검수: 예약 없는 resume으로 12번 충돌)
            try:
                with server.lock:
                    sent = server.depart(robot)
            except ValueError as e:
                log.warning("%s 다시 출발 거부: %s", robot, e)
                raise HTTPException(409, str(e))
        else:
            sent = server.send_all([(protocol.topic(robot, "cmd"), msg)])
        server.need_human.discard(robot)     # 사람이 보고 직접 명령 → 사람 호출 해제
        return {"sent": sent}

    @app.post("/mode", dependencies=lock)
    def set_mode(body: dict):
        try:
            server.set_mode(body.get("mode"), fire=body.get("fire"))
        except ValueError as e:
            log.warning("모드 변경 거부: %s", e)
            raise HTTPException(400, str(e))
        return {"mode": server.mode}

    @app.get("/status")
    def status():
        return {"mode": server.mode, "halted": server.halted, "roles": server.fleet.roles,
                "dock_line": server.fleet.dock_line(), "forced": sorted(server.traffic.free),
                "robots": [server.state_msg(r) for r in sorted(server.fleet.robots)],
                "open_events": server.events.open_events()}

    if (DASHBOARD_DIR / "index.html").is_file():
        app.mount("/", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")
    return app


def selfcheck():
    import tempfile

    from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory() as tmp:
        now = [time.time()]
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        with TestClient(create_app(srv)) as c:
            # 로봇 두 대가 state를 보내면 대시보드 WebSocket에 붙자마자 보인다
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
            srv.on_mqtt("potent/B/state", protocol.pack({"marker": 15, "status": "idle", "battery": 70, "hold": None}))
            srv.on_mqtt("potent/B/state", b"not json")                  # 깨진 건 버림
            with c.websocket_connect("/ws") as ws:
                first = [ws.receive_json() for _ in range(3)]
                assert [m["kind"] for m in first] == ["state", "state", "mode"], first
                # 출발: 배터리 많은 A가 A 역할, B가 B 역할
                # 도크 길은 한 대씩: 줄 맨 앞(A)만 나가고, 길이 비기 전에 다시 누르면 409
                r = c.post("/fleet/start").json()["sent"]
                assert [(s["topic"], s["msg"]["role"]) for s in r] == [("potent/A/cmd", "A")], r
                assert c.post("/fleet/start").status_code == 409
                # 사진 올리고 이벤트가 오면 화면에 번호와 함께 뜬다
                url = c.post("/photos", files={"file": ("B_1117_103512.jpg", b"jpgdata", "image/jpeg")},
                             data={"robot": "B"}).json()["url"]
                assert url == "/photos/B_1117_103512.jpg" and c.get(url).content == b"jpgdata"
                assert c.get("/photos/..%2Fapi.py").status_code == 404
                srv.on_mqtt("potent/B/event", protocol.pack(protocol.event("obstacle", marker=14, sonar_cm=12, photo=url)))
                e = ws.receive_json()
                while e["kind"] != "event":        # 출발 뒤 나간 다른 메시지는 건너뜀
                    e = ws.receive_json()
                assert e["kind"] == "event" and e["robot"] == "B" and e["photo"] == url and not e["checked"], e
                # 체크로 해제 (body 없으면 정탐), 오탐으로 닫기
                r = c.post(f"/events/{e['id']}/check").json()
                assert r["checked"] is True and r["false_alarm"] is False
                assert ws.receive_json()["checked"] is True
                assert c.post("/events/999/check").status_code == 404
                srv.on_mqtt("potent/A/event", protocol.pack(protocol.event("helmet", marker=3, conf=0.6)))
                e2 = ws.receive_json()
                assert c.post(f"/events/{e2['id']}/check", json={"false_alarm": True}).json()["false_alarm"] is True
                ws.receive_json()
                # 지난 경보 목록: 닫힌 것까지 최근 것부터
                h = c.get("/events").json()
                assert [x["id"] for x in h] == [e2["id"], e["id"]] and h[0]["false_alarm"] is True
                assert [x["id"] for x in c.get(f"/events?before={e2['id']}").json()] == [e["id"]]
                assert [x["type"] for x in c.get("/events?type=helmet").json()] == ["helmet"]
                # 이벤트를 사진 없이 먼저 보내고, 사진은 ts_ms로 나중에 붙임 → 같은 id로 다시 옴
                ev = protocol.event("helmet", marker=3, conf=0.7, ts_ms=1_000_001)   # ts_ms를 정해 둠 (빨리 돌면 두 이벤트가 같은 ms가 됨)
                srv.on_mqtt("potent/A/event", protocol.pack(ev))
                e1 = ws.receive_json()
                assert e1["robot"] == "A" and "photo" not in e1
                r = c.post("/photos", files={"file": ("A_1.jpg", b"a1", "image/jpeg")},
                           data={"robot": "A", "ts_ms": str(ev["ts_ms"])}).json()
                assert r == {"url": "/photos/A_1.jpg", "event": e1["id"]}
                e1b = ws.receive_json()
                assert e1b["id"] == e1["id"] and e1b["photo"] == "/photos/A_1.jpg" and not e1b["checked"]
                assert [x for x in srv.snapshot() if x.get("id") == e1["id"]][0]["photo"] == "/photos/A_1.jpg"
                # 사진이 이벤트보다 먼저 오면 기억해 뒀다가 이벤트가 오면 붙여서 한 번에
                ev2 = protocol.event("helmet", marker=4, conf=0.7, ts_ms=1_000_002)
                r = c.post("/photos", files={"file": ("A_2.jpg", b"a2", "image/jpeg")},
                           data={"robot": "A", "ts_ms": str(ev2["ts_ms"])}).json()
                assert r == {"url": "/photos/A_2.jpg", "event": None}
                srv.on_mqtt("potent/A/event", protocol.pack(ev2))
                e2 = ws.receive_json()
                assert e2["photo"] == "/photos/A_2.jpg" and not srv.early_photos
                assert c.post("/photos", files={"file": ("A_3.jpg", b"a3", "image/jpeg")},
                              data={"robot": "A", "ts_ms": "abc"}).status_code == 400
                assert c.post("/photos", files={"file": ("A_3.jpg", b"a3", "image/jpeg")},
                              data={"ts_ms": "1"}).status_code == 400
                # robot 값 검사 · 크기 제한 (12/03 검수): 이상한 robot은 400, 큰 파일은 413, 사진 폴더 밖에 안 생김
                for bad in ("../x", "A/B", "..", "A B", "가"):
                    assert c.post("/photos", files={"file": ("bad name!.jpg", b"x", "image/jpeg")},
                                  data={"robot": bad}).status_code == 400, bad
                assert c.post("/photos", files={"file": ("big.jpg", b"0" * (PHOTO_MAX_BYTES + 1), "image/jpeg")},
                              data={"robot": "A"}).status_code == 413
                assert all(p.parent == srv.photo_dir for p in Path(tmp).rglob("*.jpg"))
                # 대피 모드
                assert c.post("/mode", json={"mode": "evacuate"}).json() == {"mode": "evacuate"}
                assert ws.receive_json() == {"kind": "mode", "mode": "evacuate"}
                ev = ws.receive_json()
                assert ev["kind"] == "evac" and ev["fire"] is None and ev["exits"] == map_config.EXITS
                assert {a["marker"] for a in ev["arrows"]} == set(map_config.MARKERS)
                assert c.post("/mode", json={"mode": "panic"}).status_code == 400
                # 관리자 화재 확정: fire 마커를 evac에 싣고 대피 길에서 뺌. 잘못된 fire는 400, 아무것도 안 바뀜
                for bad in ({"mode": "evacuate", "fire": 999}, {"mode": "evacuate", "fire": "7"},
                            {"mode": "evacuate", "fire": True}, {"mode": "normal", "fire": 7}):
                    assert c.post("/mode", json=bad).status_code == 400, bad
                assert srv.mode == "evacuate" and srv.evac["fire"] is None
                assert c.post("/mode", json={"mode": "evacuate", "fire": 7}).json() == {"mode": "evacuate"}
                assert ws.receive_json() == {"kind": "mode", "mode": "evacuate"}
                ev = ws.receive_json()
                fa = {a["marker"]: a for a in ev["arrows"]}
                assert ev["fire"] == 7 and fa[7]["dir"] == "x" and all(7 not in a["path"] for a in fa.values())
                assert c.post("/mode", json={"mode": "evacuate"}).status_code == 200    # fire 없이 다시: 7 유지
                assert ws.receive_json()["mode"] == "evacuate" and ws.receive_json()["fire"] == 7
                c.post("/mode", json={"mode": "normal"})
                assert ws.receive_json() == {"kind": "mode", "mode": "normal"} and srv.fire is None
                c.post("/mode", json={"mode": "evacuate"})                            # normal 뒤에는 처음부터
                assert ws.receive_json()["mode"] == "evacuate" and ws.receive_json()["fire"] is None
                # 명령 직접 보내기
                assert c.post("/robots/A/cmd", json={"cmd": "guide", "arrow": "left"}).status_code == 200
                assert c.post("/robots/A/cmd", json={"cmd": "fly"}).status_code == 400
            assert srv.sent[-1] == ("potent/A/cmd", {"cmd": "guide", "arrow": "left"})
            # 불꽃 보고: 서버는 저장해서 띄우기만 (로봇을 세우거나 보내지 않음, 대피도 스스로 안 함)
            c.post("/mode", json={"mode": "normal"})
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": 7, "status": "patrol", "battery": 88}))
            srv.on_mqtt("potent/B/state", protocol.pack({"marker": 3, "status": "patrol", "battery": 70}))
            srv.on_mqtt("potent/B/state", protocol.pack({"marker": 4, "status": "patrol", "battery": 70}))  # 3 → 4: 동쪽
            srv.sent.clear()
            n = len(srv.events.open_events())
            srv.on_mqtt("potent/A/event", protocol.pack(protocol.event("flame", marker=7, conf=0.9)))
            srv.on_mqtt("potent/B/event", protocol.pack({"type": "heat", "ts": 1, "marker": 7}))   # 모르는 종류는 버림
            srv.tick()
            assert not [m for t, m in srv.sent if t.endswith("/cmd")] and srv.mode == "normal", srv.sent
            assert [e["type"] for e in srv.events.open_events()][n:] == ["flame"]
            # 화재 확정: 관리자가 마커를 골라 대피 (잘못된 마커 · normal에 fire는 400)
            assert c.post("/mode", json={"mode": "evacuate", "fire": 99}).status_code == 400
            assert c.post("/mode", json={"mode": "normal", "fire": 7}).status_code == 400
            assert c.post("/mode", json={"mode": "evacuate", "fire": True}).status_code == 400
            assert c.post("/mode", json={"mode": "evacuate", "fire": 7}).json() == {"mode": "evacuate"}
            b_guide = [m for t, m in srv.sent if t == "potent/B/cmd" and m["cmd"] == "guide"]
            assert b_guide and b_guide[-1]["arrow"] in ("left", "right", "up", "down", "x"), b_guide
            assert srv.mode == "evacuate" and ("potent/mode", {"mode": "evacuate"}) in srv.sent
            # 대피 안내: 불난 7번은 x, 다른 마커는 7을 피해 출구로. 방향을 아는 로봇에 guide
            arrows = {a["marker"]: a for a in srv.evac["arrows"]}
            assert srv.evac["fire"] == 7 and arrows[7]["dir"] == "x" and all(7 not in a["path"] for a in arrows.values())
            assert any(m.get("kind") == "evac" for m in srv.snapshot())     # 새로 연 대시보드도 받음
            assert srv.guided == {"A", "B"}, srv.guided              # 둘 다 현장(7·4번)에 있음
            # 연결 끊김: A만 계속 보내고 B는 조용 → ONLINE_SEC 넘으면 화면에 B online false 한 번
            with c.websocket_connect("/ws") as ws:
                n = len(srv.snapshot())
                for _ in range(n):
                    ws.receive_json()
                now[0] += ONLINE_SEC + 1
                srv.on_mqtt("potent/A/state", protocol.pack({"marker": 7, "status": "idle", "battery": 88}))
                assert ws.receive_json()["robot"] == "A"
                srv.tick()
                m = ws.receive_json()
                assert m["robot"] == "B" and m["online"] is False and m["seen_ago"] > ONLINE_SEC, m
                srv.tick()                                   # 한 번만 알림
                srv.on_mqtt("potent/B/state", protocol.pack({"marker": 3, "status": "patrol", "battery": 69}))
                m = ws.receive_json()
                assert m["robot"] == "B" and m["online"] is True
            assert ("potent/mode", {"mode": "evacuate"}) in srv.sent
            assert c.get("/status").json()["roles"] == {"A": "A"}   # /fleet/start는 한 대씩 (도크 길)
        # 불 위치는 그때그때: 마커 없이 화재 확정하면 최근 불꽃 경보 자리, 대피 중 새 불꽃이면 더해서 다시 안내
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        with TestClient(create_app(srv)) as c:
            srv.on_mqtt("potent/A/event", protocol.pack(protocol.event("flame", marker=2, conf=0.9)))  # 오래된 불꽃
            now[0] += map_config.FIRE_EVENT_S + 1
            srv.on_mqtt("potent/A/event", protocol.pack(protocol.event("flame", marker=6, conf=0.9)))
            assert srv.mode == "normal" and srv.fires == []                  # 평소엔 경보만 (화재 판단은 사람)
            assert c.post("/mode", json={"mode": "evacuate"}).status_code == 200
            ev = srv.evac
            assert ev["fire"] == 6 and ev["fires"] == [6] and ev["danger"] == [2, 5, 7], ev
            a = {x["marker"]: x for x in ev["arrows"]}
            assert a[7]["exit"] == 9 and a[2]["exit"] == 9 and a[10]["exit"] == 9    # 불(6) 반대편 출구로
            srv.on_mqtt("potent/B/event", protocol.pack(protocol.event("flame", marker=7, conf=0.8)))   # 번짐
            ev = srv.evac
            assert ev["fire"] == 6 and ev["fires"] == [6, 7] and 12 in ev["danger"], ev
            a = {x["marker"]: x for x in ev["arrows"]}
            assert a[7]["dir"] == "x" and all(7 not in x["path"] and 6 not in x["path"] for x in a.values())
            srv.on_mqtt("potent/B/event", protocol.pack(protocol.event("flame", marker=7, conf=0.8)))   # 같은 자리 다시
            assert srv.evac is ev                                             # 다시 안 구함
            assert c.post("/mode", json={"mode": "evacuate", "fire": [3]}).status_code == 200            # 관리자가 더함
            assert srv.evac["fires"] == [6, 7, 3]                              # 생긴 순서
            assert c.post("/mode", json={"mode": "evacuate", "fire": [3, "x"]}).status_code == 400
            assert c.post("/mode", json={"mode": "evacuate", "fire": []}).status_code == 400
            c.post("/mode", json={"mode": "normal"})
            assert srv.fires == [] and srv.fire is None and srv.evac is None
        # 대피 해제: 서버가 guide로 세운 로봇만 resume. 그사이 관리자 stop · 안전 정지된 로봇, 도크 로봇은 그대로
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        with TestClient(create_app(srv)) as c:
            for n, (m1, m2) in (("A", (10, 5)), ("B", (3, 4)), ("C", (11, 12))):
                srv.on_mqtt(f"potent/{n}/state", protocol.pack({"marker": m1, "status": "patrol", "battery": 80, "hold": None}))
                srv.on_mqtt(f"potent/{n}/state", protocol.pack({"marker": m2, "status": "patrol", "battery": 80, "hold": None}))
            srv.on_mqtt("potent/D/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
            c.post("/mode", json={"mode": "evacuate"})
            assert srv.guided == {"A", "B", "C"}                       # D는 도크에서 쉬는 중이라 guide 안 받음
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": 5, "status": "guide", "battery": 80, "hold": "guide"}))
            srv.on_mqtt("potent/B/state", protocol.pack({"marker": 4, "status": "idle", "battery": 80, "hold": "stop"}))
            srv.on_mqtt("potent/C/state", protocol.pack({"marker": 12, "status": "guide", "battery": 80}))   # hold 칸 없는 Pi
            srv.sent.clear()
            c.post("/mode", json={"mode": "normal"})
            # 바로 resume하지 않고 대기 목록에 넣었다가 다음 마커를 예약할 수 있을 때 한 대씩 (B(관리자 stop)는 그대로)
            assert srv.pending == ["A", "C"] and not [m for _, m in srv.sent if m.get("cmd") == "resume"], srv.sent
            assert srv.guided == set()
            for robot in ("A", "C"):
                srv.on_mqtt(f"potent/{robot}/state", protocol.pack({"marker": {"A": 5, "C": 12}[robot], "status": "guide",
                                                                     "battery": 80, "hold": "guide"}))
            srv.on_mqtt("potent/D/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
            srv.fleet.roles.update({"A": "A", "B": "C"})                # 대피 전 순찰하던 역할
            srv.auto_start = True                                       # 기다리는 동안 도크 로봇(D)에 역할을 주면 안 됨
            srv.tick(); now[0] += RESUME_GAP_S + 0.1; srv.tick()
            resumed = sorted(t.split("/")[1] for t, m in srv.sent if m.get("cmd") == "resume")
            assert resumed == ["A", "C"] and srv.pending == [], srv.sent
            assert not [t for t, m in srv.sent if m.get("cmd") == "patrol"], srv.sent
            srv.sent.clear()
            c.post("/mode", json={"mode": "normal"})                    # normal → normal은 아무것도 안 함
            assert not [m for _, m in srv.sent if m.get("cmd") == "resume"]
        # 자동 출발: 도크 줄 맨 앞부터 한 대씩 (처음 서 있던 로봇은 이름 순), 관리자가 세운 로봇과 대피 중엔 안 함
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0])
        with TestClient(create_app(srv)) as c:
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": 15, "status": "idle", "battery": 70, "hold": None}))
            srv.on_mqtt("potent/B/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
            srv.on_mqtt("potent/C/state", protocol.pack({"marker": 15, "status": "idle", "battery": 99, "hold": "stop"}))
            srv.sent.clear()
            srv.tick()
            assert srv.sent == [("potent/A/cmd", {"cmd": "patrol", "role": "A"})], srv.sent   # 도크 길은 한 대씩
            srv.tick()
            assert len(srv.sent) == 1                       # A가 도크 길을 빠져나가기 전엔 다음 로봇 안 보냄
            for m in (15, 12, 11):                          # A가 12를 지나 A 고리로 나감 → 도크 길이 빔
                srv.on_mqtt("potent/A/state", protocol.pack({"marker": m, "status": "patrol", "battery": 70, "hold": None}))
            srv.tick()
            assert srv.sent[-1] == ("potent/B/cmd", {"cmd": "patrol", "role": "B"}), srv.sent
            srv.tick()
            assert len(srv.sent) == 2                       # 보드 응답 기다리는 동안 또 안 보냄
            srv.sent.clear()
            c.post("/mode", json={"mode": "evacuate"})
            now[0] += 60
            for n, b, h in (("A", 70, None), ("B", 90, None), ("C", 99, "stop")):
                srv.on_mqtt(f"potent/{n}/state", protocol.pack({"marker": 15, "status": "idle", "battery": b, "hold": h}))
            srv.tick()
            assert not [m for _, m in srv.sent if m.get("cmd") == "patrol"]   # 대피 중엔 출발 안 함
            c.post("/mode", json={"mode": "normal"})
            # 관리자가 resume을 보내 Pi가 hold를 풀면 다시 대상 (여기선 Pi 대신 state로)
            srv.on_mqtt("potent/C/state", protocol.pack({"marker": 15, "status": "idle", "battery": 99, "hold": None}))
            srv.sent.clear()
            srv.tick()
            assert srv.sent[0] == ("potent/A/cmd", {"cmd": "patrol", "role": "A"}), srv.sent   # 줄 맨 앞 A
        # 자동 출발 켜기 · 끄기 (POST /fleet/auto)
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        with TestClient(create_app(srv)) as c:
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": None, "status": "idle", "battery": 90, "hold": None}))
            srv.tick(); assert not [m for _, m in srv.sent if m.get("cmd") == "patrol"]
            assert c.post("/fleet/auto", json={"on": "yes"}).status_code == 400
            assert c.post("/fleet/auto", json={"on": True}).json()["dock_line"] == ["A"]
            srv.tick(); assert srv.sent[-1] == ("potent/A/cmd", {"cmd": "patrol", "role": "A"})
        # 교통 정리: 같은 마커(12)를 두 대가 원하면 늦은 쪽 wait, 앞 로봇이 지나가면 resume
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        srv.fleet.roles.update({"A": "A", "B": "B"})
        for robot, m in (("A", 14), ("A", 13)):
            srv.on_mqtt(f"potent/{robot}/state", protocol.pack({"marker": m, "status": "patrol", "battery": 80, "hold": None, "role": robot}))
        srv.on_mqtt("potent/B/state", protocol.pack({"marker": 15, "status": "idle", "battery": 80, "hold": None}))
        srv.send_traffic(srv.traffic.departed("B"))      # 도크 줄에서 출발: 다음 12는 A가 예약
        assert srv.sent == [("potent/B/cmd", {"cmd": "wait"})], srv.sent
        for m in (12, 11):
            srv.on_mqtt("potent/A/state", protocol.pack({"marker": m, "status": "patrol", "battery": 80, "hold": None, "role": "A"}))
        srv.tick()
        assert srv.sent[-1] == ("potent/B/cmd", {"cmd": "resume"}), srv.sent
        # 도크로 보낸 로봇은 도착할 때까지 자동 출발에서 뺌 (마커를 아직 못 읽어 도크로 보이는 로봇도)
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0])
        srv.on_mqtt("potent/A/state", protocol.pack({"marker": None, "status": "patrol", "battery": 70, "hold": None}))
        srv.publish(protocol.topic("A", "cmd"), protocol.command("dock"))
        srv.on_mqtt("potent/A/state", protocol.pack({"marker": None, "status": "dock", "battery": 70, "hold": None}))
        srv.sent.clear()
        srv.tick()
        assert not [m for _, m in srv.sent if m.get("cmd") == "patrol"], srv.sent
        # ack 지연(2초)이 있는 로봇이 복귀해도 도크 길이 풀림 (#49: ack 대기 idle로 가는 중 기록이 지워지면 영구히 막힘)
        from server.fake_robots import FakeRobot
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0])
        bot = FakeRobot("A", battery=100, rng=__import__("random").Random(5), clock=lambda: now[0], ack_s=2)
        seen, docked = 0, False
        for _ in range(400):
            now[0] += 1
            bot.tick(chance=0)
            srv.on_mqtt("potent/A/state", protocol.pack(bot.state()))
            srv.tick()
            for t_, m_ in srv.sent[seen:]:
                if t_ == "potent/A/cmd":
                    bot.on_cmd(m_)
            seen = len(srv.sent)
            if bot.marker == 11 and srv.auto_start:              # 나간 뒤 배터리를 낮추고 자동 출발은 끔
                srv.auto_start, bot.battery = False, 20
            if not srv.auto_start and bot.marker == map_config.DOCK_MARKER and bot.status == "idle":
                docked = True
                break
        assert docked and srv.traffic.can_depart() and "A" not in srv.traffic.intent, (bot.marker, srv.traffic.lanes)
        # 연결 끊김 (#39): 1초마다 살아 있다는 신호, 끊긴 로봇 마커 막기, 30초 안에 다시 붙으면 한 대씩 resume
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)

        def st(robot, marker, status="patrol", hold=None, role=None):
            srv.on_mqtt(f"potent/{robot}/state", protocol.pack(
                {"marker": marker, "status": status, "battery": 80, "hold": hold, "role": role or robot}))
        srv.fleet.roles.update({"A": "A", "B": "B"})
        srv.tick()
        assert srv.alive == {"ts": round(now[0], 1), "ts_ms": int(now[0] * 1000), "mode": "normal"}
        # 왕복 시간: Pi가 alive.ts_ms를 돌려주면 지금 - ts_ms - 들고 있던 시간. 없거나 이상하면 None
        sent = srv.alive["ts_ms"]
        now[0] += 0.5
        srv.on_mqtt("potent/C/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None,
                                                     "alive_ts_ms": sent, "alive_hold_ms": 380}))
        assert srv.state_msg("C")["rtt_ms"] == 120 and "seen_ago" in srv.state_msg("C"), srv.state_msg("C")
        srv.on_mqtt("potent/C/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
        assert srv.state_msg("C")["rtt_ms"] is None
        srv.on_mqtt("potent/C/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None,
                                                     "alive_ts_ms": sent + 10_000}))       # 미래 값 → 버림
        assert srv.state_msg("C")["rtt_ms"] is None
        del srv.fleet.robots["C"]
        st("A", 14); st("A", 13)                               # A: 13, 다음 12
        st("B", 8); st("B", 7)                                 # B: 7, 다음 6
        now[0] += ONLINE_SEC + 1                               # 둘 다 조용 → 끊김
        srv.tick()
        assert not srv.fleet.online("A") and srv.fleet.lost("A") and not srv.alerts
        # 둘 다 서서(hold server) 다시 붙음: 한 대씩 resume
        st("A", 12, "idle", "server"); st("B", 6, "idle", "server")
        srv.sent.clear(); srv.tick()
        assert [t for t, m in srv.sent if m.get("cmd") == "resume"] == ["potent/A/cmd"], srv.sent
        now[0] += 1; srv.sent.clear(); srv.tick()
        assert not [m for _, m in srv.sent if m.get("cmd") == "resume"]   # 간격 RESUME_GAP_S
        now[0] += RESUME_GAP_S; st("A", 12, "patrol"); st("B", 6, "idle", "server")
        srv.sent.clear(); srv.tick()
        assert [t for t, m in srv.sent if m.get("cmd") == "resume"] == ["potent/B/cmd"], srv.sent
        # 30초 넘게 끊김: 사람 호출 경보 (화면 · 처음 붙는 화면 · state), 다시 붙어도 자동 출발 안 함
        st("B", 5)
        now[0] += CALL_HUMAN_SEC + 1
        st("A", 11)
        srv.tick()
        al = srv.alerts["B"]
        assert al["kind"] == "link_alert" and al["active"] and al["marker"] == 5 and al["stop_marker"] == 1, al
        assert al in srv.snapshot() and srv.state_msg("B")["call_human"] is True
        st("B", 1, "idle", "server")
        now[0] += RESUME_RETRY_S + RESUME_GAP_S; st("A", 11); st("B", 1, "idle", "server")
        srv.sent.clear(); srv.tick()
        assert not [m for _, m in srv.sent if m.get("cmd") == "resume"] and "B" in srv.alerts
        # Pi가 재부팅돼 hold null로 붙어도 경보 유지 (#50)
        st("B", None, "idle", None); srv.tick()
        assert "B" in srv.alerts
        # 관리자가 가서 보고 화면에서 resume → 경보 내림
        assert TestClient(create_app(srv)).post("/robots/B/cmd", json={"cmd": "resume"}).status_code == 200
        st("B", 1, "patrol"); srv.tick()
        assert "B" not in srv.alerts and "B" not in srv.need_human
        # 끊긴 로봇에 보낸 명령은 예약을 지우지 않음
        now[0] += ONLINE_SEC + 1; st("B", 2)
        srv.tick()
        r = dict(srv.traffic.reserved)
        srv.publish("potent/A/cmd", protocol.command("stop"))
        assert {m: v for m, v in srv.traffic.reserved.items() if v["robot"] == "A"} == \
               {m: v for m, v in r.items() if v["robot"] == "A"}
        # 서버를 다시 켬: 교통 정리 wait으로 서 있던 로봇(기록 없음)도 rejoin으로 출발 (#48 검수)
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        srv.fleet.roles.update({"A": "A", "B": "B"})
        st("A", 12, "idle", "wait")
        srv.sent.clear(); srv.tick()
        assert [t for t, m in srv.sent if m.get("cmd") == "resume"] == ["potent/A/cmd"], srv.sent
        # 교통 정리가 지금 세워 둔 로봇(기록 있음)은 rejoin이 건드리지 않음
        now[0] += 100
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, clock=lambda: now[0], auto_start=False)
        srv.fleet.roles.update({"A": "A", "B": "B"})
        st("A", 14); st("A", 13)                               # A: 13, 다음 12
        st("B", 15, "idle"); srv.send_traffic(srv.traffic.departed("B"))   # B: 다음 12 → wait
        assert srv.traffic.waiting == {"B": 12}
        st("B", 15, "idle", "wait")
        now[0] += START_GRACE_S; st("A", 13)
        srv.sent.clear(); srv.tick()
        assert not [m for _, m in srv.sent if m.get("cmd") == "resume"], srv.sent
        # tick이 터져도 1초 타이머는 계속, 다음 초에 alive를 다시 보냄 (#48 검수)
        srv.traffic.tick = lambda exclude=(): 1 / 0
        now[0] += 1; srv.safe_tick()
        assert srv.alive["ts"] == round(now[0], 1)
        # 로봇 상태(health, #54): state에 실린 그대로 화면으로 (서버는 고치지 않고 넘김)
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, auto_start=False)
        health = {"board": {"ok": False, "version": "dog-1.18.2", "age_s": 3.2, "line": -1, "sonar_cm": 60.0, "error": "x"},
                  "cam": {"ok": True, "fps": 14, "age_s": 0.04}, "model": {"ready": False, "version": None},
                  "pi": {"cpu_temp_c": 47.0, "cpu_pct": 23, "mem_pct": 41,
                                                 "undervolt": False, "throttled": False},
                  "web": "http://192.168.0.141:8080"}
        srv.on_mqtt("potent/A/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None,
                                                     "health": health}))
        assert srv.state_msg("A")["health"] == health and srv.snapshot()[0]["health"] == health
        # 관리자 잠금: 비밀번호를 정하면 경보 닫기·출발·명령·모드는 맞는 헤더가 있어야 함
        srv = Server(photo_dir=Path(tmp) / "photos", mqtt=False, admin_password="pw1234", auto_start=False)
        with TestClient(create_app(srv)) as c:
            ok = {"X-Admin-Password": "pw1234"}
            assert c.get("/admin/check").status_code == 401
            assert c.get("/admin/check", headers={"X-Admin-Password": "nope"}).status_code == 401
            assert c.get("/admin/check", headers=ok).status_code == 200
            assert c.post("/mode", json={"mode": "evacuate"}).status_code == 401 and srv.mode == "normal"
            assert c.post("/mode", json={"mode": "evacuate"}, headers=ok).status_code == 200
            assert c.post("/robots/A/cmd", json={"cmd": "stop"}).status_code == 401
            assert c.post("/fleet/start").status_code == 401
            srv.on_mqtt("potent/A/event", protocol.pack(protocol.event("helmet", marker=3, conf=0.6)))
            assert c.post("/events/1/check").status_code == 401
            assert c.post("/events/1/check", headers=ok).status_code == 200
            assert c.get("/events").status_code == 200 and c.get("/status").status_code == 200   # 보기는 잠그지 않음
    # 12/03 검수 시연 전 필수: 이벤트 서버 값 · 이상한 MQTT · 배터리 None · 출발 규칙 · 전체 정지 · 대피 안내 못 받은 로봇
    now = [9000.0]
    srv = Server(photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    c = TestClient(create_app(srv))
    srv.on_mqtt("potent/A/event", protocol.pack({"type": "obstacle", "id": 999, "robot": "Z", "kind": "evil", "marker": 3}))
    e = srv.events.open_events()[-1]
    assert e["id"] != 999 and e["robot"] == "A" and e["kind"] == "event", e          # 로봇이 서버 값을 못 덮어씀
    for bad in (b"[1,2]", b'"str"', b"42", b'{"marker": [1], "status": {}, "battery": "x", "hold": null}'):
        srv.on_mqtt("potent/A/state", bad)                                          # 스레드가 죽지 않음 (예외 안 남)
    srv.on_mqtt("potent/A/event", b'{"type": 5}')
    srv.fleet.robots.clear(); srv.fleet.roles.clear()
    srv.on_mqtt("potent/A/state", protocol.pack({"marker": 15, "status": "idle", "battery": None, "hold": None}))
    srv.on_mqtt("potent/B/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
    assert srv.fleet.battery("A") is None and srv.fleet.auto_assign(auto=True) == []    # 줄 맨 앞(A) 배터리 모름: 안 나감
    assert c.post("/fleet/start").status_code == 409                                     # 500이 아니라 409
    srv.fleet.robots.clear(); srv.fleet.roles.clear()
    srv.on_mqtt("potent/A/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
    srv.on_mqtt("potent/B/state", protocol.pack({"marker": 15, "status": "idle", "battery": 90, "hold": None}))
    srv.need_human.add("B")
    assert c.post("/robots/B/patrol?role=B").status_code == 409 and "B" in srv.need_human   # 줄 맨 앞이 아님 · 호출 유지
    assert c.post("/robots/A/patrol?role=A").status_code == 200                          # 줄 맨 앞 · 길 비었음
    assert c.post("/robots/B/patrol?role=B").status_code == 409                          # 도크 길 사용 중
    # 전체 정지: 모두 stop, 풀 때까지 출발 · resume 거부, 풀어도 스스로 안 나감
    srv.sent.clear()
    assert c.post("/fleet/stop", json={"on": True}).json() == {"halted": True}
    assert sorted(t for t, m in srv.sent if m.get("cmd") == "stop") == ["potent/A/cmd", "potent/B/cmd"]
    assert c.post("/robots/A/cmd", json={"cmd": "resume"}).status_code == 409
    srv.auto_start = True; srv.sent.clear(); srv.tick()
    assert not [m for _, m in srv.sent if m.get("cmd") in ("patrol", "resume")]
    assert c.post("/fleet/stop", json={"on": False}).json() == {"halted": False}
    assert c.get("/status").json()["halted"] is False
    # 대피: 방향을 몰라 화살표를 못 받은 현장 로봇은 stop
    srv.auto_start = False
    srv.on_mqtt("potent/C/state", protocol.pack({"marker": 3, "status": "patrol", "battery": 80, "hold": None}))   # 방향 모름
    srv.sent.clear()
    srv.set_mode("evacuate")
    assert ("potent/C/cmd", {"cmd": "stop"}) in srv.sent, srv.sent
    srv.set_mode("normal")
    # PR #121 리뷰 재현
    now = [20000.0]
    srv = Server(photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    c = TestClient(create_app(srv))
    def st(robot, m, status="patrol", hold=None, role=None, phase=None):
        srv.on_mqtt(f"potent/{robot}/state", protocol.pack({"marker": m, "status": status, "battery": 80, "hold": hold,
                                                             "role": role, "dock_phase": phase}))
    # 1) 끊긴 현장 로봇(A, 역할 A)의 코스를 /fleet/start가 도크 로봇(D)에게 주지 않음
    st("A", 4, role="A"); st("A", 9, role="A"); st("B", 7, role="B"); st("D", 15, "idle")
    srv.fleet.roles.update({"A": "A", "B": "B"})
    now[0] += ONLINE_SEC + 1; st("B", 7, role="B"); st("D", 15, "idle")
    assert srv.fleet.lost("A") and c.post("/fleet/start").json()["sent"] == [] and srv.fleet.roles["A"] == "A"
    # 2) 대피 중 전체 정지: guide 받은 로봇에는 stop 안 보냄 (화살표 유지)
    st("A", 9, role="A")
    srv.set_mode("evacuate"); guided = set(srv.guided); srv.sent.clear()
    srv.halt_all(True)
    stopped = {t.split("/")[1] for t, m in srv.sent if m.get("cmd") == "stop"}
    assert guided and not guided & stopped, (guided, stopped)
    srv.halt_all(False); srv.set_mode("normal")
    # 3) 대기 목록의 로봇이 끊기면 빠짐 (자동 출발이 계속 멈추지 않게)
    srv.pending = ["B"]; now[0] += ONLINE_SEC + 1; st("D", 15, "idle"); now[0] += RESUME_GAP_S + 1
    srv.resume_pending()
    assert srv.pending == [], srv.pending
    # 4) 사각형으로 들어가다 선 로봇(dock_phase in)은 예약 없이 resume, 줄에 서면(queue) 남은 예약을 풂
    st("C", 15, "idle", hold="line", phase="in")
    srv.traffic.cur["C"] = 15; srv.sent.clear()
    assert c.post("/robots/C/cmd", json={"cmd": "resume"}).status_code == 200
    assert ("potent/C/cmd", {"cmd": "resume"}) in srv.sent and 12 not in srv.traffic.reserved, srv.traffic.reserved
    srv.traffic.reserved[12] = {"robot": "C", "at": now[0], "from": 15}
    st("C", 15, "idle", phase="queue")
    assert 12 not in srv.traffic.reserved, srv.traffic.reserved
    # 주행 테스트 (12/03 저녁: C가 도크 길에 있는데 B를 강제로 출발, 서버를 다시 켜지 않고 기억 지우기 · 줄 순서)
    srv = Server(photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    c = TestClient(create_app(srv))
    st("C", 15, "idle"); st("B", 15, "idle"); st("D", 15, "idle")
    assert c.post("/fleet/dock_order", json={"order": ["C", "B", "D"]}).json()["dock_line"] == ["C", "B", "D"]
    assert c.post("/robots/C/patrol?role=A").status_code == 200
    st("C", 15, phase="out", role="A")
    assert c.post("/robots/B/patrol?role=B").status_code == 409                # 평소 규칙: 도크 길을 C가 씀
    srv.sent.clear()
    r = c.post("/robots/B/patrol?role=B&force=true")
    assert r.status_code == 200 and r.json()["forced"] and ("potent/B/cmd", {"cmd": "patrol", "role": "B"}) in srv.sent
    assert c.get("/status").json()["forced"] == ["B"]
    st("C", 12, role="A"); st("B", 15, phase="out", role="B"); st("B", 12, role="B")
    assert not any(t == "potent/B/cmd" and m.get("cmd") == "wait" for t, m in srv.sent), srv.sent   # B는 안 세움
    assert c.post("/robots/C/patrol?role=B&force=true").json()["forced"] and srv.fleet.roles["B"] == "C"   # 순찰 중인 역할도 가져옴
    c.post("/fleet/stop", json={"on": True})
    assert c.post("/robots/B/patrol?role=B&force=true").status_code == 409       # 전체 정지는 넘기지 않음
    c.post("/fleet/stop", json={"on": False})
    assert c.post("/fleet/forget", json={"robots": ["B"]}).json()["forgot"] == ["B"]
    assert "B" not in srv.traffic.cur and srv.fleet.role_of("B") is None and "C" in srv.traffic.cur
    assert c.post("/fleet/forget").json()["forgot"] == ["B", "C", "D"] and not srv.fleet.roles and not srv.traffic.reserved
    assert c.post("/fleet/dock_order", json={"order": "C"}).status_code == 400
    # 검수 15번: 서버를 다시 켜도 대피 · 불 위치 · 전체 정지를 이어 감
    db = Path(tempfile.mkdtemp()) / "ev.sqlite3"
    srv = Server(db_path=db, photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    st("A", 4, role="A"); st("A", 9, role="A"); st("B", 8, role="B"); st("B", 7, role="B")
    srv.set_mode("evacuate", fire=6); srv.halt_all(True)
    assert {"A", "B"} <= srv.guided, srv.guided
    assert "A" in srv.guided, srv.guided
    srv.events.db.close()
    srv = Server(db_path=db, photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    assert srv.mode == "evacuate" and srv.fires == [6] and srv.halted and srv.evac is None
    st("A", 4, "guide", hold="guide", role="A"); st("A", 9, "guide", hold="guide", role="A")
    st("B", 7, "guide", hold="guide", role="B")              # 다시 켠 뒤 마커가 안 바뀜: 방향은 저장한 것으로
    assert srv.fleet.roles.get("B") == "B"                    # 현장에 서 있는 로봇도 역할 복구
    srv.tick()
    assert not srv.guided                                     # 아직 RESTORE_WAIT_S 안 됨: 로봇 위치를 더 받음
    now[0] += RESTORE_WAIT_S; st("A", 9, "guide", hold="guide", role="A"); srv.tick()
    assert srv.evac and srv.evac["fires"] == [6] and {"A", "B"} <= srv.guided, (srv.evac, srv.guided)
    assert not any(m.get("cmd") == "stop" for _, m in srv.sent), srv.sent
    assert any(t == "potent/A/cmd" and m.get("cmd") == "guide" for t, m in srv.sent)
    assert not any(m.get("cmd") == "resume" for _, m in srv.sent)
    # 정지 중 대피 해제: 화살표 로봇은 stop (정지를 풀어도 저절로 안 나감)
    srv.sent.clear(); srv.set_mode("normal")
    assert ("potent/A/cmd", {"cmd": "stop"}) in srv.sent and srv.pending == [], (srv.sent, srv.pending)
    srv.halt_all(False)
    srv.events.db.close()
    srv = Server(db_path=db, photo_dir=Path(tempfile.mkdtemp()), mqtt=False, clock=lambda: now[0], auto_start=False)
    assert srv.mode == "normal" and not srv.halted and srv.fires == []
    # 대피 해제 대기 중 서버를 다시 켬: normal인데 guide로 선 로봇은 rejoin이 다시 출발시킴
    st("A", 4, "idle", hold="guide", role="A"); st("A", 9, "idle", hold="guide", role="A")
    srv.fleet.roles["A"] = "A"; now[0] += RESUME_GAP_S + 1; srv.tick()
    assert ("potent/A/cmd", {"cmd": "resume"}) in srv.sent, srv.sent
    # 전체 정지 직후 늦게 온 state(마커 바뀜)로 교통 정리가 wait · resume · dock을 보내지 않음 (재시작 시뮬레이션에서 찾음)
    srv.halt_all(False); srv.sent.clear(); srv.fleet.roles["A"] = "A"
    st("A", 4, role="A"); st("A", 9, role="A"); srv.traffic.reserved[14] = {"robot": "Z", "at": now[0], "from": 13}
    srv.halt_all(True); srv.sent.clear()
    st("A", 14, role="A", hold=None); srv.traffic.waiting["A"] = 13; now[0] += 1; srv.tick()
    assert not [m for _, m in srv.sent if m.get("cmd") in ("wait", "resume", "dock", "patrol")], srv.sent
    srv.halt_all(False); srv.traffic.reserved.clear(); srv.traffic.waiting.clear()
    # 검수 16번: 대피 상태는 lock 안에서만 바뀜 (다른 스레드가 lock을 쥔 동안 set_mode는 기다림)
    held, done = threading.Event(), threading.Event()
    def holder():
        with srv.lock:
            held.set()
            time.sleep(0.3)
    th = threading.Thread(target=holder); th.start(); held.wait()
    tm = threading.Thread(target=lambda: (srv.set_mode("evacuate"), done.set())); tm.start()
    assert not done.wait(0.15) and srv.mode == "normal", "set_mode가 lock 없이 바꿈"
    th.join(); tm.join(); assert done.is_set() and srv.mode == "evacuate"
    srv.set_mode("normal")
    print("api ok")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="관제 서버")
    p.add_argument("--selfcheck", action="store_true")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--verbose", action="store_true", help="server 로그를 DEBUG까지")
    a = p.parse_args()
    if a.selfcheck:
        selfcheck()
    else:
        import uvicorn
        try:
            from dotenv import load_dotenv
            load_dotenv(ROOT / ".env")
        except ImportError:
            pass
        from server import logsetup
        logsetup.setup("server", a.verbose)
        srv = Server(db_path=DB_PATH, host=os.getenv("MQTT_HOST", "localhost"),
                     port=int(os.getenv("MQTT_PORT", "1883")), admin_password=os.getenv("ADMIN_PASSWORD"),
                     auto_start=os.getenv("AUTO_START", "1") != "0")
        if not srv.admin_password:
            log.warning("ADMIN_PASSWORD가 없어 관리자 요청을 잠그지 않음 (개발용)")
        log.info("관제 서버 시작: http://0.0.0.0:%s (기록 %s)", a.port, logsetup.LOG_DIR)
        uvicorn.run(create_app(srv), host="0.0.0.0", port=a.port, log_config=None)  # uvicorn 로그도 같은 형식 · 파일로
