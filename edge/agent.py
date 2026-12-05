"""Pi 5 실행 진입점: 판단 · MQTT 보고 · 서버 명령 처리. 실행: python -m edge.agent

  python -m edge.agent                # 실기 (보드·카메라·MQTT)
  python -m edge.agent --patrol       # 서버 명령 없이 바로 순찰 시작
  python -m edge.agent --fake         # 장치 없이 PC에서: 가짜 보드·카메라 + 막힘 장면
  python -m edge.agent --fake-dog     # 일부만 가짜로 (--fake-cam도 있음)
  python -m edge.agent --drive        # 통신·주행만: 실제 보드 + MQTT, 머리 카메라·AI 없이 (가상 장애물 장면 없음)
  python -m edge.agent --web 0        # 디버그 웹 화면 끄기 (기본: http://<Pi IP>:8080, edge/webview.py)

한 바퀴(step)마다: 보드 줄 처리 → 서버 명령 처리 → 보드 연결 감시 → 카메라 추론 → 이동 유지 → 1초마다 state

걷기 안전 (보드 F는 선을 놓치면 직진하고, 끊겼다 다시 붙으면 Pi가 F를 다시 보낼 수 있어서):
- 서버 stop·wait·guide 뒤, 또는 Pi가 안전 정지한 뒤에는 서버가 patrol·resume을 보내기 전까지 F를 보내지 않음 (hold)
- 안전 정지: 보드 포트 끊김·다시 붙음, 측정값(D) 끊김, 선 유실(line=-1이 LINE_LOST_S), F에 보드 오류·무응답
- F에 보드 ok가 오기 전에는 state에 patrol이 아니라 idle로 알림
- 서버 신호(potent/server/alive, 1초마다)가 ALIVE_TIMEOUT_S 안 오면 단독 모드: 다음 마커까지 가서 멈춤 (hold server).
  다시 붙어도 서버 resume·patrol을 기다림. 서버 신호를 한 번도 못 받았으면(예전 서버) 이 감시는 꺼져 있음
- 배터리(최근 BATTERY_AVG_S 3초 평균, state battery도 이 값)가 BATTERY_STOP_PCT(15%) 이하면 그 자리에서 멈춤 (hold battery)

갈림길: 새 마커를 읽으면 route.turn_at(역할, 지난 마커, 지금 마커, 하는 일)으로 방향을 정함. left·right면
TURN_APPROACH_S 더 선을 따라간 뒤 M으로 제자리 돌기. straight는 F 그대로. follow(갈래 하나인 모서리)도 경로가
좌우로 꺾이면 갈림길처럼 돎 (TURN_CORNER).
돌기 끝: 선(line)을 받으면 그 방향으로만 돌다가, 원래 선이 반대쪽 화면 끝으로 빠진 뒤 처음 가운데에 머무는 선을
잡으면 F (보드 M이 끝나도 같은 방향 M을 다시 보냄, TURN_MAX_DEG · TURN_MAX_S 넘으면 안전 정지).
선을 안 받으면 예전처럼 yaw가 TURN_DEG만큼 돌거나 TURN_MS 뒤 보드 done → F
"""
import argparse
import collections
import logging
import os
import queue
import signal
import subprocess
import threading
import time

from common import protocol
from edge import config
from edge.detect import SAFETY, Detector, Voter, fire, has_person, no_helmet
from edge.dog_link import BoardState
from edge.health import Health
from server import route   # 서버 다른 모듈을 안 가져와 Pi에서도 됨 (server/route.py 머리말)

log = logging.getLogger("edge.agent")

# 로봇 상태 (서버 fleet.py와 맞출 것): 대기·순찰·막힘 정지·출동·대피 안내·복귀
STATUSES = ("idle", "patrol", "blocked", "go", "guide", "dock")
MOVING = ("patrol", "go", "dock")
WATCHED = MOVING + ("blocked",)   # 보드가 끊기면 안전 정지할 상태 (멈춰 있어도 곧 다시 걸을 수 있음)
PERSON_WAIT_S = 10.0   # F-07: 사람이 이만큼 계속 길을 막고 서 있으면 장애물로 보고
STREAM_LOST_S = 3.0    # 측정값이 이만큼 안 오면 T를 다시 보냄 (보드가 다시 켜졌을 때)
LINE_CENTER, LINE_W = 80.0, 160.0   # 보드 line: 선 중심 x 0~159, 가운데 80


LOOP_WINDOW_S = 1.0   # health.pi.loop_ms: 최근 1초 동안 가장 오래 걸린 step (공통 약속)

def _same(a, b):
    """마커 비교: 보드는 "7"·7.0, 서버는 7로 줄 수 있음"""
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


def _marker_id(v):
    """보드 마커 값("7"·7.0) → 7. 마커가 아니면 None"""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _corner_way(role, prev, cur, going, zone):
    """모서리(갈래 하나): 서버는 follow(보드 선 따라가기로 꺾기)를 주지만, 경로가 좌우로 꺾이면 그 방향.
    지도에 없는 마커이거나 다음 마커를 모르면 None"""
    markers = route.map_config.MARKERS
    if prev not in markers or cur not in markers:
        return None
    nxt = route.next_marker(role, prev, cur, going, zone)
    if nxt is None or nxt == prev:
        return None
    way = route.relative(route.compass(prev, cur), route.compass(cur, nxt))
    return way if way in ("left", "right") else None


def git_version():
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=config.ROOT,
                           capture_output=True, text=True, timeout=2)
        return r.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


class Agent:
    def __init__(self, dog, cam, reporter, model=None, clock=time.monotonic, version=None):
        self.dog, self.cam, self.reporter = dog, cam, reporter
        self.model = model        # 통합 모델 (0 fire · 1 head · 2 helmet · 3 person), 한 장에 한 번 추론
        self.clock = clock
        self.version = version or git_version()
        self.board = BoardState()

        self.status = "idle"
        self.mode = "normal"
        self.role = None          # 서버가 patrol로 정해 준 순찰 역할 A·B (ROBOT_ID와 별개)
        self.hold = None          # 다시 걷지 않는 이유: stop·wait·guide·link·stream·line·board·no_ack·send·server·battery·not_ready·dock·route (patrol·resume으로만 풀림), calib (각도 맞추기가 끝나면 Pi가 풂)
        self.calib_prev = None    # 각도 맞추기 전 hold (끝나면 되돌림)
        self.acked = False        # 지금 이동(F)을 보드가 ok 했는지
        self.await_ack = None     # 보드 답을 기다리는 F를 보낸 시각
        self.line_lost_since = None
        self.link_mark = None     # (포트 연 횟수, 감시 끊김 횟수): 바뀌면 보드가 멈췄을 수 있음
        self.marker = None
        self.prev_marker = None   # 지금 마커 바로 전 마커 (진행 방향 계산용)
        self.marker_idle = False  # 지금 마커를 서 있을 때 읽었는지 (그러면 출발할 때 그 마커에서 방향을 정함)
        self.dispatched = False   # E13: 켜진 뒤 출발 명령(patrol · go · dock · resume)을 받았나
        self.saved_turn = None    # K2: wait로 끊긴 돌기 (다시 출발할 때 이어서)
        self.m_wait = None        # K3: 보드 ok를 기다리는 M {"at", "n"}
        self.off_route = 0        # K5: 동선에 없는 마커를 연속으로 읽은 횟수
        self.pp_marker = None     # K5: 직전 마커의 직전
        self.turn = None          # 갈림길에서 돌기: {"name", "dir": +1 왼쪽·-1 오른쪽, "at": 돌기 시작 시각, "yaw0": 돌기 시작 yaw,
                                  #  "ts": M 보낸 시각, "gone": 원래 선이 빠졌는지, "cs": 선이 가운데 들어온 시각}
        self.target = None        # go·dock 목표 구역(마커)
        self.dock_phase = None    # 도크 출입구(15) 기준: "out" 줄에서 나가는 중 · "in" 사각형으로 들어가는 중 · "queue" 줄에 섬
        self.dock_until = None    # "in"일 때 사각형을 따라 걷다 멈출 시각. 15에서 꺾기를 마치면 정함 (그 전에 앞 로봇에 막히면 거기서 멈춤)
        self.dock_moved = 0.0     # 지금 dock_phase(in·out)에서 걸은 시간 (막혀 서 있던 시간 제외). DOCK_IN_MAX_S · DOCK_OUT_MAX_S와 비교
        self.dock_seen = (None, None)  # (지난 반복의 dock_phase, 그 시각): 걸은 시간 세기용
        self.start_marker = config.START_MARKER or None  # 코스 시작 전 대기 마커 (None이면 바로 코스 주행)
        self.patrol_laps = config.PATROL_LAPS            # 순찰 바퀴 수 (0이면 무한)
        self.wait_start = bool(self.start_marker)        # True면 start_marker 인식 전까지 선만 따라감
        self.laps_done = 0
        self.resume_to = None     # 막힘·정지가 끝나면 돌아갈 상태
        self.alive_at = None      # 서버 신호를 마지막으로 받은 시각 (None: 아직 한 번도 못 받음 → 감시 안 함)
        self.alive_ts_ms = None   # 마지막 서버 신호의 서버 시각(ms). state에 그대로 돌려줌
        self.alive_rx = None      # 그 신호를 MQTT에서 받은 time.monotonic() (state alive_hold_ms 계산)
        self.ack_ms = None        # 마지막 F를 보내고 보드 ok가 처리되기까지 (ms)
        self.loop_ms = collections.deque()  # (time.monotonic(), step 걸린 ms) 최근 LOOP_WINDOW_S
        self.server_lost = False
        self.solo = None          # 단독 모드에서 멈추러 가는 중: {"from": 끊길 때 마커, "by": 늦어도 멈출 시각}
        self.bat_samples = collections.deque()  # (시각, %) 최근 BATTERY_AVG_S 동안의 보드 배터리

        self.blocked = None       # {"since", "person", "reported"}
        self.near = 0             # Pi 보조 정지: 연속으로 가까웠던 횟수
        self.last_dets = None     # 마지막 추론 {"ts", "size": (w, h), "dets": [...]} (웹 화면용)

        self.helmet_vote = Voter()
        self.flame_vote = Voter()
        self.last_event = {}      # 종류 → 마지막 보고 시각
        self.last_frame_ts = None
        self.last_move = -1e9
        self.last_d = -1e9
        self.last_t_cmd = -1e9
        self.next_state = 0.0
        self.led_shown = None
        self.health = Health(self)

    # ---------- 시작 · 끝 ----------
    def start(self):
        for dev in (self.dog, self.cam):
            dev.open()
        self.link_mark = self._link_now()
        self._start_stream()
        self.reporter.start()
        log.info("로봇 %s 시작 (버전 %s, 통합 모델 %s)", config.ROBOT_ID, self.version, self._model_ver(self.model))

    @staticmethod
    def _model_ver(det):
        return det.version if det is not None and det.ready else "없음"

    def stop(self):
        """프로그램 끝: 보드 정지(S) → 서버에 idle 한 번 알리고 닫음"""
        self.dog.send("S")
        self.status, self.hold, self.acked = "idle", "exit", False
        try:
            self.reporter.publish_state(self.state())
        except Exception:
            log.exception("마지막 state 보내기 실패")
        for dev in (self.dog, self.cam):
            dev.close()
        self.reporter.stop()

    def _start_stream(self):
        self.dog.send("T", config.STREAM_MS, config.STREAM_CHANS)
        self.dog.send("V")
        self.last_t_cmd = self.clock()
        self.led_shown = None

    def run(self, hz=20, until=None):
        """until(threading.Event)가 켜질 때까지 (없으면 계속)"""
        period = 1.0 / hz
        while until is None or not until.is_set():
            t = time.perf_counter()
            self.step()
            time.sleep(max(0.0, period - (time.perf_counter() - t)))

    def step(self):
        t0 = time.perf_counter()
        beat = getattr(self.dog, "beat", None)
        if beat:
            beat()   # 메인 반복이 살아 있음 → 보드 heartbeat 계속 (멈추면 보드가 2초 감시로 멈춤)
        try:
            self._step()
        finally:
            done = time.monotonic()
            self.loop_ms.append((done, (time.perf_counter() - t0) * 1000))
            while self.loop_ms and done - self.loop_ms[0][0] > LOOP_WINDOW_S:
                self.loop_ms.popleft()

    def loop_ms_max(self):
        """최근 LOOP_WINDOW_S 동안 가장 오래 걸린 step (ms). 추론 · 사진 저장이 반복을 얼마나 막는지"""
        return round(max(ms for _, ms in self.loop_ms), 1) if self.loop_ms else None

    def _step(self):
        now = self.clock()
        self._drain(self.dog.inbox, self.on_board)
        self._drain(self.reporter.inbox, self.on_server)
        self._watch_link(now)
        self._watch_server(now)
        self._watch_battery(now)
        self._watch_calib()
        self._vision(now)
        self._keepalive(now)
        self._sync_led(now)
        self._watch_dock(now)
        if now >= self.next_state:
            self.next_state = now + 1.0
            self.reporter.publish_state(self.state())

    @staticmethod
    def _drain(q, fn):
        while True:
            try:
                item = q.get_nowait()
            except queue.Empty:
                return
            try:
                fn(item)
            except Exception:
                log.exception("처리 중 오류: %r", item)

    def state(self):
        """potent/{로봇}/state 내용 (docs/protocol.md 2절). 걷는 상태는 보드가 F에 ok 한 뒤에만 알림"""
        status = self.status if self.status not in MOVING or self.acked else "idle"
        return {"marker": self.marker, "status": status, "role": self.role, "battery": self.battery,
                "sonar_cm": self.board.sonar_cm, "version": self.version,
                "dock_phase": self.dock_phase,   # 도크 출입구(15) 기준 out · in · queue (없으면 None)
                "hold": self.hold,   # 다시 걷지 않는 이유 (없으면 None → null). 서버는 이것이 None일 때만 자동 출발
                # 서버 신호 왕복: 서버가 (state 받은 시각 - alive_ts_ms - alive_hold_ms)로 Pi 시계 없이 지연을 잼
                "alive_ts_ms": self.alive_ts_ms,
                "alive_hold_ms": None if self.alive_rx is None else round((time.monotonic() - self.alive_rx) * 1000),
                "health": self.health.snapshot()}   # Pi · 보드 · 카메라 · 센서 상태 (#54, edge/health.py)

    # ---------- 움직임 ----------
    def _move(self, force=False):
        """순찰·출동·복귀 중이면 선 따라가기를 보냄. 보드는 한 번에 최대 15초라 끝나기 전에 다시 보냄.
        hold(정지 명령·안전 정지) 중에는 절대 보내지 않음"""
        if self.status not in MOVING or self.hold:
            return
        if not force and self.turn and self.turn["yaw0"] is not None:  # 도는 중(M)에는 F로 끊지 않음
            return
        now = self.clock()
        if force or now - self.last_move > config.MOVE_MS / 1000 - 2:
            if force:
                self.acked = False
            if not self.dog.send("F", config.PATROL_STRIDE, config.PATROL_ANGLE, config.MOVE_MS):
                self._safe_halt("send")
                return
            self.last_move = now
            self.await_ack = now

    def _check_lap_done(self, prev_id, cur_id):
        """RETURN_POINT를 정방향으로 지나면 1바퀴 완료로 치고, 목표 바퀴 수에 도달하면 dock으로 전환"""
        role = self.role or config.ROBOT_ID
        rp = route.map_config.RETURN_POINT.get(role)
        if not rp or prev_id not in route.map_config.MARKERS or cur_id != rp["marker"]:
            return
        if route.compass(prev_id, cur_id) != rp["heading"]:
            return
        self.laps_done += 1
        log.info("%s코스 %d/%d바퀴 완료 (마커 %s)", role, self.laps_done, self.patrol_laps, cur_id)
        if self.laps_done >= self.patrol_laps:
            self.status = "dock"
            self.target = config.DOCK_MARKER
            log.info("순찰 완료 → 충전 스테이션(%s) 복귀 시작", self.target)

    def _decide_turn(self, prev, cur):
        """새 마커에서 갈림길 방향을 정함. left·right면 TURN_APPROACH_S 뒤에 돌도록 예약, 아니면 선 따라가기 그대로"""
        if prev is None and cur == route.map_config.DOCK_LANE[0] and self.status in ("go", "patrol"):   # E27
            prev = route.map_config.DOCK_MARKER
            self.prev_marker = str(prev)
        if self.turn is not None and self.turn["yaw0"] is not None:   # K1: 도는 중(M)에 읽은 마커는 기록만
            log.info("마커 %s (전 %s): 도는 중이라 기록만, %s 돌기 유지", cur, prev, self.turn["name"])
            return
        self.turn = None
        way = config.TEST_TURNS.get(str(cur))
        if way is not None:
            log.info("마커 %s → %s (TEST_TURNS)", cur, way)
            if way in ("left", "right"):
                now = self.clock()
                self.turn = {"name": way, "dir": 1 if way == "left" else -1, "want_br": -1 if way == "left" else 1,
                             "t0": now, "at": now + config.TURN_APPROACH_S, "yaw0": None}
            return
        role = self.role or config.ROBOT_ID   # --patrol처럼 서버 역할 없이 걸으면 로봇 이름을 역할로
        zone = None
        if (cur is not None and cur == route.map_config.DOCK_MARKER and prev in route.map_config.MARKERS
                and prev != route.map_config.DOCK_LANE[0]):   # E10: 12가 아닌 곳에서 15 → 잘못 읽음
            log.warning("마커 15 (전 %s): 12가 아닌 곳에서 읽음 → 잘못 읽은 것으로 보고 무시", prev)
            self.marker, self.prev_marker = self.prev_marker, self.pp_marker
            return
        if (cur == route.map_config.DOCK_MARKER and prev is None and config.START_ON15_S > 0
                and self.clock() - getattr(self, "started_at", -1e9) <= config.START_ON15_S):   # E28
            log.info("마커 15: 출발 직후라 이미 15 위에 서 있는 것으로 봄 → 꺾지 않고 줄기로")
            self.dock_phase = None
            return
        if cur is not None and cur == route.map_config.DOCK_MARKER:
            # 도크 출입구: 역할과 상관없이 사각형 ↔ 줄기로 꺾음 (.env DOCK_TURN이 있으면 그 값)
            way = config.DOCK_TURN if config.DOCK_TURN in ("left", "right") else route.turn_at(role, prev, cur)
            phase = route.dock_phase(prev, cur, self.status)
            if self.dock_phase != "in":
                self.dock_phase = phase
        elif (role not in protocol.ROLES and self.status not in ("go", "dock")) or cur is None:   # E22
            return
        elif self.status == "go" and _marker_id(self.target) is None:
            return
        else:
            zone = _marker_id(self.target) if self.status == "go" else None
            if (self.status == "patrol" and prev in route.map_config.MARKERS
                    and route.next_marker(role, prev, cur) is None):
                skip = self._skipped_prev(role, prev, cur)   # K5: 사이 마커 1~2개를 놓친 것이면 그 앞 마커로 계산
                if skip is not None:
                    log.warning("마커 %s (전 %s): 사이 마커를 놓친 것으로 봄 → 전 %s로 계산", cur, prev, skip)
                    prev, self.prev_marker, self.off_route = skip, str(skip), 0
                elif config.OFF_ROUTE_STOP:
                    self.off_route += 1
                    if self.off_route < config.OFF_ROUTE_CONFIRM:
                        # 5회차: 되돌리면(무시) 위치가 한 마커 늦어짐 → 마커는 받아들이고 진행 방향만 모름으로.
                        # 다음 마커도 동선에 안 맞으면(거꾸로 도는 중 등) 그때 멈춤
                        log.warning("마커 %s (전 %s, 역할 %s): 동선에 없음 → 잘못 읽은 것으로 보고 무시 (%d/%d)",
                                    cur, prev, role, self.off_route, config.OFF_ROUTE_CONFIRM)
                        self.marker, self.prev_marker = self.prev_marker, self.pp_marker   # E15: 잘못 읽음으로 보고 되돌림
                        return
                    log.warning("마커 %s (전 %s, 역할 %s): 동선에 없는 길 → 멈춤", cur, prev, role)
                    self._safe_halt("route")
                    return
            else:
                self.off_route = 0
            way = route.turn_at(role, prev, cur, going=self.status, zone=zone)
        if way == "follow" and config.TURN_CORNER:
            way = _corner_way(role, prev, cur, self.status, zone) or way
        log.info("마커 %s (전 %s, 역할 %s, %s) → %s", cur, prev, role, self.status, way)
        if way in ("left", "right"):
            now = self.clock()
            gm = bool(config.MARKER_GONE_TURN) and cur != route.map_config.DOCK_MARKER   # E18
            wait = (config.DOCK_APPROACH_S if cur == route.map_config.DOCK_MARKER
                    else config.MARKER_GONE_MAX_S if gm else config.TURN_APPROACH_S)
            self.turn = {"name": way, "dir": 1 if way == "left" else -1,
                         "want_br": -1 if way == "left" else 1,
                         "t0": now, "at": now + wait, "yaw0": None, "gm": gm}

    def _line_turn(self):
        """돌기 끝을 선(line)으로 정할 수 있는지: line 채널을 받고 있을 때"""
        return "line" in self.board.chans and self.board.line is not None

    def _turn_tick(self, now):
        """예약한 돌기: 때가 되면 M(제자리 돌기). 선을 받으면 _turn_by_line, 아니면 yaw가 TURN_DEG만큼 돌면 F.
        yaw도 안 오면 TURN_MS 뒤 보드 done → F"""
        t = self.turn
        if t is None:
            return
        if self.status not in MOVING or self.hold:
            self.turn = None
            return
        yaw = self.board.values.get("yaw")
        if t["yaw0"] is None and t.get("gm") and not t.get("gone_at") and config.MARKER_TURN_Y > 0:   # E19 (2안)
            y = self.board.values.get("mky")
            if isinstance(y, (int, float)) and y >= 0:
                t["ymax"] = max(t.get("ymax", -1), y)
                if y >= config.MARKER_TURN_Y:
                    t["gone_at"], t["at"] = now, min(t["at"], now + config.MARKER_GONE_WAIT_S)
                    log.info("마커 가까움 (y=%.0f, 처음 본 뒤 %.1f초) → %.1f초 뒤 %s 돌기", y, now - t["t0"],
                             config.MARKER_GONE_WAIT_S, t["name"])
        if t["yaw0"] is None and t.get("gm") and not t.get("gone_at"):   # E18b
            if now - t.get("seen", t["t0"]) >= config.MARKER_GONE_GAP_S:
                t["gone_at"], t["at"] = now, min(t["at"], now + config.MARKER_GONE_WAIT_S)
                log.info("마커 지나감 (처음 본 뒤 %.1f초, 마지막으로 본 뒤 %.1f초, 가장 가까운 y %s) → %.1f초 뒤 %s 돌기",
                         now - t["t0"], now - t.get("seen", t["t0"]), t.get("ymax", -1), config.MARKER_GONE_WAIT_S, t["name"])
        if t["yaw0"] is None:
            br = self.board.values.get("br")
            bd = self.board.values.get("bd")
            side = self.board.values.get("brl" if t["dir"] > 0 else "brr")   # dog 1.34: T자 막대도 세는 쪽별 가지 거리
            by_side = isinstance(side, (int, float)) and 0 < side <= config.TURN_BRANCH_BD
            by_branch = (now - t["t0"] >= config.TURN_APPROACH_MIN_S
                         and (by_side or (br == t["want_br"]
                                          and isinstance(bd, (int, float))
                                          and 0 < bd <= config.TURN_BRANCH_BD)))
            if by_side:
                bd = side
            if not by_branch and now < t["at"]:
                return
            if not self.dog.send("M", config.TURN_STRIDE, t["dir"] * config.TURN_ANGLE, config.TURN_MS):
                self._safe_halt("send")
                return
            self.m_wait = {"at": now, "n": 0}   # K3
            t["yaw0"] = yaw if isinstance(yaw, float) else 0.0
            t.update(ts=now, gone=False, cs=None, tl=now)
            reason = f"가지 bd={bd:.1f}cm" if by_branch else f"시간 {config.TURN_APPROACH_S}s"
            log.info("갈림길 %s 돌기 시작 (%s)", t["name"], reason)
        elif self._line_turn():
            self._turn_by_line(t, yaw, now)
        elif isinstance(yaw, float) and t["dir"] * (yaw - t["yaw0"]) >= config.TURN_DEG:
            log.info("갈림길 %s 돌기 끝 (%.0f°) → 선 따라가기", t["name"], abs(yaw - t["yaw0"]))
            self.turn = None
            self._move(force=True)

    def _m_ack_tick(self, now):
        """K3: 돌기 M에 보드 ok가 없으면 다시 보냄. 줄이 깨져 M이 사라지면 보드는 직진하는데 Pi는 도는 줄 앎"""
        mw, t = self.m_wait, self.turn
        if mw is None:
            return
        if t is None or t["yaw0"] is None or self.status not in MOVING or self.hold:
            self.m_wait = None
            return
        if now - mw["at"] <= config.M_ACK_S:
            return
        if mw["n"] >= config.M_RETRY:
            log.warning("보드가 M(돌기)에 답이 없음 (%d번 다시 보냄) → 안전 정지", mw["n"])
            self.m_wait = None
            self._safe_halt("no_ack")
            return
        mw["n"], mw["at"] = mw["n"] + 1, now
        log.warning("보드가 M(돌기)에 %.1f초 답이 없음 → 다시 보냄 (%d)", config.M_ACK_S, mw["n"])
        if not self.dog.send("M", config.TURN_STRIDE, t["dir"] * config.TURN_ANGLE, config.TURN_MS):
            self._safe_halt("send")

    def _skipped_prev(self, role, prev, cur):
        """K5: prev 다음 마커를 1~3개 놓치고 cur를 읽었으면 cur 바로 앞 마커, 아니면 None"""
        a, b = _marker_id(self.pp_marker), prev
        for _ in range(3):
            n = route.next_marker(role, a, b)
            if n is None:
                return None
            if route.next_marker(role, b, n) == cur:
                return n
            a, b = b, n
        return None

    def _turn_by_line(self, t, yaw, now):
        """한쪽으로만 돌며 새 선 잡기. 원래 선이 도는 반대쪽 화면 끝으로 빠지면(왼쪽으로 돌면 오른쪽 끝, 안 보여도) '빠짐',
        그 뒤 처음 가운데(LINE_CENTER ± TURN_LINE_HALF)에 TURN_LINE_HOLD_S 머무는 선을 잡으면 F.
        새 선이 보이는 각도는 갈림길마다 달라서(로봇 C 실측: B 마커 6은 10~36°, 마커 5·1·2는 73~93°) 각도로 정하지 않음"""
        x = self.board.line
        turned = t["dir"] * (yaw - t["yaw0"]) if isinstance(yaw, float) else None
        deg = "%.0f" % turned if turned is not None else "?"
        near, mid, far = (self.board.values.get(k) for k in ("near", "mid", "far"))
        # line은 아래 → 가운데 → 위 구역 순서로 고른 값. 위 구역에만 보인 것은 먼 그림자 · 물건일 수 있어 새 선으로 안 받음
        # (12/03 영상: B 2 · C 4에서 화면 맨 위 어두운 것을 38° · 74°에 잡고 놓침)
        # 가운데 구역도 비었는지 봐야 함: 세로로 곧은 새 선은 가운데 · 위 x가 같아 x == far만으로는 버려짐. mid 없는 보드(1.30 전)는 -1이라 예전 판정
        far_only = (isinstance(near, float) and near < 0 and x >= 0 and x == far
                    and not (isinstance(mid, float) and mid >= 0))
        if far_only and abs(x - LINE_CENTER) <= config.TURN_LINE_HALF:   # E16: 먼 선이 오래 가운데면 진짜 선
            t["fs"] = t.get("fs") or now
            if now - t["fs"] >= config.TURN_FAR_HOLD_S:
                far_only = False
        else:
            t["fs"] = None
        if now - t["tl"] >= 0.2:
            t["tl"] = now
            log.debug("  돌기 %s %.1fs: %s°, 선 x=%s (아래 %s, 위 %s), 빠짐=%s", t["name"], now - t["ts"], deg, x, near, far, t["gone"])
        if (config.DOCK_OUT_YAW_DEG > 0 and self.dock_phase in ("out", "in") and turned is not None
                and turned >= config.DOCK_OUT_YAW_DEG and x is not None and x >= 0   # E9: 선이 보일 때만 넘김
                and (turned >= config.DOCK_OUT_YAW_MAX   # E21: 먼 줄기가 정면에 왔을 때 (안 오면 최대 각에서)
                     or (isinstance(far, float) and far >= 0 and abs(far - LINE_CENTER) <= config.DOCK_FAR_HALF))):   # E7b: 15 도크 나감은 각도로 끝내고 보드 선 따라가기에 맡김
            self.turn = None
            if config.DOCK_STRAIGHT_MS > 0 and self.dog.send("M", config.PATROL_STRIDE, t["dir"], config.DOCK_STRAIGHT_MS):   # E24
                self.last_move = now   # 곧장 걷는 동안 F로 끊지 않게 (보드 done → F)
                log.info("갈림길 %s 돌기 끝: 도크 %s° → 정면으로 %d ms 걷고 선 따라가기", t["name"], deg, config.DOCK_STRAIGHT_MS)
            else:
                log.info("갈림길 %s 돌기 끝: 도크 %s° → 선 따라가기", t["name"], deg)
                self._move(force=True)
            return
        edge = x >= LINE_W - config.TURN_EDGE if t["dir"] > 0 else x <= config.TURN_EDGE
        # 원래 선이 끝으로 빠지기 전에 모듈이 도는 쪽에 나타난 새 가지로 갈아타면 x가 도는 쪽으로 뜀 (왼쪽으로 돌면 작아짐)
        lx = t.get("lx")
        # 돌기 첫머리(TURN_JUMP_DEG 전)는 몸이 흔들려 원래 선이 가운데로 돌아오기도 해서 안 봄 (12/03 B 5: 0°에서 34 → 79)
        jump = (config.TURN_JUMP > 0 and lx is not None and x >= 0 and -t["dir"] * (x - lx) >= config.TURN_JUMP
                and (turned is None or turned >= config.TURN_JUMP_DEG))
        if x >= 0:
            t["lx"] = x
        cand = x < 0 or edge or jump
        t["gc"] = t.get("gc", 0) + 1 if cand else 0   # K4: 한 장만 -1이면 아직 빠짐으로 안 봄
        if not t["gone"] and cand and (t["gc"] >= 2 or (turned is not None and turned >= config.TURN_GONE_DEG)):
            t["gone"] = True
            log.info("갈림길 %s 돌기: 원래 선 빠짐 (x=%.0f%s, %s°)", t["name"], x, " 갈아탐" if jump else "", deg)
        # 도크에서 나가는 15의 꺾기: 덜 돈 채 가운데 온 선은 도크 사각형 선이라 안 받음 (yaw 없으면 안 봄)
        min_deg = (config.DOCK_OUT_MIN_DEG if self.dock_phase in ("out", "in")
                   else 0.0 if _marker_id(self.marker) in config.TURN_MIN_SKIP else config.TURN_MIN_DEG)   # E4
        early = turned is not None and turned < min_deg
        if t["gone"] and x >= 0 and abs(x - LINE_CENTER) <= config.TURN_LINE_HALF and not early and not far_only:
            if t["cs"] is None:
                t["cs"] = now
            elif now - t["cs"] >= config.TURN_LINE_HOLD_S:
                log.info("갈림길 %s 돌기 끝: 선 잡음 (x=%.0f, 아래 %s, %s°, %.1fs) → 선 따라가기", t["name"], x, near, deg, now - t["ts"])
                self.turn = None
                self._move(force=True)
                return
        else:
            t["cs"] = None
        if (turned is not None and turned > config.TURN_MAX_DEG) or now - t["ts"] > config.TURN_MAX_S:
            log.warning("갈림길 %s 돌기: %s° · %.0fs 돌아도 선을 못 잡음", t["name"], deg, now - t["ts"])
            self._safe_halt("line")

    def _halt(self, status):
        self.dog.send("S")
        self.turn = None
        self.status = status
        self.acked = False
        self.await_ack = None
        self.next_state = 0.0   # 멈춤을 서버에 바로 알림

    def _safe_halt(self, reason):
        """Pi가 판단한 안전 정지: S → idle. 서버가 resume·patrol을 보내기 전에는 다시 걷지 않음 (하던 일은 resume_to에)"""
        if self.status in MOVING:
            self.resume_to = self.status
        log.warning("안전 정지 (%s) → 서버 resume·patrol을 기다림", reason)
        self.hold = reason
        self.solo = None
        self.near, self.line_lost_since = 0, None
        if self.status in MOVING or self.status == "blocked":
            self.blocked = None
            self._halt("idle")
        else:  # 이미 서 있음
            self.dog.send("S")
            self.acked, self.await_ack = False, None

    def _link_now(self):
        return getattr(self.dog, "opens", 0), getattr(self.dog, "quiet_breaks", 0)

    def _watch_link(self, now):
        """보드 연결 감시. 서버 연결과 달리 보드가 끊기면 멈추고, 다시 붙어도 저절로 걷지 않음"""
        mark = self._link_now()
        changed, self.link_mark = mark != self.link_mark, mark
        if changed:
            self.led_shown = None
        if self.status not in WATCHED or self.hold:
            return
        if not self.dog.connected or changed:  # 끊김, 또는 다시 붙음·감시 끊김 (그사이 보드가 멈췄을 수 있음)
            self._safe_halt("link")
        elif now - self.last_d > config.SENSOR_STALE_S:
            self._safe_halt("stream")

    def _cant_move(self):
        """걷기 시작해도 되는지. 안 되면 이유 (patrol·resume·go·dock 전에 봄)"""
        if not self.dog.connected:
            return "보드 연결 없음"
        if self.clock() - self.last_d > config.SENSOR_STALE_S:
            return "보드 측정값(D)이 안 옴"
        if self._battery_low():
            return "배터리 %s%% (%d%% 이하)" % (self.battery, config.BATTERY_STOP_PCT)
        if self._calib_on():
            return "바닥 카메라 각도 맞추는 중"
        if self.board.commands is not None and "F" not in self.board.commands:
            return "보드가 F를 지원하지 않음 (main.py 확인)"
        if config.LINE_GUARD and "line" in self.board.chans:
            x = self.board.line
            if x is None or x < 0:
                return "바닥 비전 모듈이 선을 못 찾음 (line=%s)" % x
        return None

    def _keepalive(self, now):
        if self.await_ack is not None and now - self.await_ack > config.ACK_TIMEOUT_S:
            log.warning("보드가 F에 %.1f초 동안 답이 없음", config.ACK_TIMEOUT_S)
            self.await_ack = None
            if self.status in MOVING:
                self._safe_halt("no_ack")
        self._m_ack_tick(now)
        self._turn_tick(now)
        self._move()
        if self.dog.connected and now - self.last_d > STREAM_LOST_S and now - self.last_t_cmd > STREAM_LOST_S:
            self._start_stream()
        if self.blocked and not self.blocked["reported"] and now - self.blocked["since"] > PERSON_WAIT_S:
            self._report_obstacle(self.board.sonar_cm, person=True)  # 가만히 서 있는 사람

    # ---------- 보드에서 온 것 ----------
    def on_board(self, parts):
        if parts[0] == "D":
            self.last_d = self.clock()
        ev = self.board.update(parts)
        if parts[0] == "D":
            self._note_battery(self.last_d)
            self._pi_guard()
            self._line_guard()
        elif len(parts) >= 2 and parts[1] == "ok":
            self.on_ack(parts[0], None)
        elif parts[0] == "!" and len(parts) >= 2:
            self.on_ack(parts[1], parts[2] if len(parts) > 2 else "")
        if ev:
            self.on_board_event(*ev)

    def on_ack(self, name, error):
        """보드 답: CMD|F|ok|$ (error=None) · CMD|!|F|이유|$. 보낸 것(쓰기 성공)과 보드가 받아들인 것을 나눔"""
        if name == "F":
            if self.await_ack is not None and error is None:
                self.ack_ms = round((self.clock() - self.await_ack) * 1000)
            self.await_ack = None
            if error is None:
                if self.status in MOVING and not self.hold and not self.acked:  # 정지 뒤 늦게 온 ok는 무시
                    self.acked = True
                    self.next_state = 0.0   # 걷기 시작을 서버에 바로 알림
            else:
                log.warning("보드가 F를 거부: %s", error)
                if self.status in MOVING:
                    self._safe_halt("board")
        elif name == "M" and error is None:   # K3
            self.m_wait = None
        elif name == "M" and error is not None and self.turn:  # 갈림길 돌기를 보드가 거부 → 그 자리에 서 있게 됨
            log.warning("보드가 M(갈림길 돌기)을 거부: %s", error)
            self._safe_halt("board")
        elif name == "loop" and error is not None:  # 보드 동작 반복에서 오류 → 보드가 스스로 멈춤
            log.warning("보드 동작 오류(보드가 멈춤): %s", error)
            if self.status in WATCHED and not self.hold:
                self._safe_halt("board")
        elif name == "S" and error is not None:
            log.critical("보드가 정지(S)를 못 함, 로봇을 세울 수 없음: %s", error)

    def _line_guard(self):
        """보드가 선을 못 찾고 E lost를 못 보낸 경우의 예비: LINE_LOST_S 넘게 선이 안 보이면 Pi가 멈춤 (line 채널을 받을 때만).
        갈림길에서 도는 중(M)에는 선이 안 보이는 게 정상이라 쉼 (돌기는 TURN_MAX_S · TURN_MS로 끝남)"""
        turning = self.turn is not None and self.turn["yaw0"] is not None
        if not config.LINE_GUARD or "line" not in self.board.chans or self.status not in MOVING or turning:
            self.line_lost_since = None
            return
        x, now, d = self.board.line, self.clock(), self.board.sonar_cm
        if (x is not None and x >= 0) or (d is not None and 0 <= d < config.LINE_HIDDEN_CM):  # 보이거나 앞에 가려짐
            self.line_lost_since = None
        elif self.line_lost_since is None:
            self.line_lost_since = now
        elif now - self.line_lost_since >= config.LINE_LOST_S:
            log.warning("선이 %.1f초 넘게 안 보임", now - self.line_lost_since)
            self._safe_halt("line")

    def on_board_event(self, ch, val):
        if ch == "stop":
            self.on_blocked(val)
        elif ch == "resume":
            self.on_clear()
        elif ch == "color":
            if val in ("-", ""):
                t = self.turn
                if t is not None and t.get("gm") and t["yaw0"] is None:   # E18b: 기록만 (한 장 놓쳐도 옴)
                    t["dash"] = t.get("dash", 0) + 1
                return
            if _marker_id(val) not in route.map_config.MARKERS:
                log.debug("지도에 없는 마커 %s 무시 (잘못 읽음)", val)
                return
            if not self.dispatched and self.status not in MOVING:   # E13: 출발 전 서 있는 로봇은 위치를 안 받음
                return
            new = not _same(val, self.marker)
            if not new and self.turn is not None and self.turn.get("gm"):   # E18b: 아직 보임
                self.turn["seen"] = self.clock()
            if new:
                self.next_state = 0.0   # 새 마커는 서버에 바로 알림 (교통 정리 예약·wait가 늦지 않게)
                self.pp_marker = self.prev_marker
                self.prev_marker = self.marker
                self.marker_idle = self.status not in MOVING
            self.marker = val
            if new and _marker_id(val) != route.map_config.DOCK_MARKER and self.dock_phase == "out":
                self.dock_phase = None                     # 줄기로 나감 (12)
            if new and self.status == "dock" and self.target is not None and _same(val, self.target)                     and _marker_id(val) == route.map_config.DOCK_MARKER:
                self._dock_enter()
            elif new and self.status in ("go", "dock") and self.target is not None and _same(val, self.target):   # dog 1.34: 같은 마커가 0.7초마다 다시 옴
                log.info("목표 %s 도착", self.target)
                self.target = None
                self._halt("idle")
                if self.patrol_laps > 0 and self.laps_done >= self.patrol_laps:
                    self.hold = "lap_done"
            elif self.solo and self.status in MOVING and not _same(val, self.solo["from"]):
                self._solo_stop("다음 마커 %s" % val)
                self.marker_idle = new   # 방향을 안 정하고 섬: 다시 출발할 때 이 마커에서 정함 (12/03 실기: 12에서 서고 직진)
            elif new and self.status in MOVING and not self.hold:
                cur_id = _marker_id(val)
                if self.status == "patrol" and self.wait_start:
                    if cur_id == self.start_marker:
                        self.wait_start = False
                        self.prev_marker = None
                        log.info("시작 마커 %s 인식 → %s코스 순찰 시작", cur_id, self.role or config.ROBOT_ID)
                        self._decide_turn(None, cur_id)
                else:
                    if self.status == "patrol" and self.patrol_laps > 0:
                        self._check_lap_done(_marker_id(self.prev_marker), cur_id)
                    self._decide_turn(_marker_id(self.prev_marker), cur_id)
        elif ch == "done":
            t = self.turn
            if t and t["yaw0"] is not None and self._line_turn() and self.status in MOVING and not self.hold:
                # 선을 아직 못 잡았는데 M이 끝남 → 반대쪽을 찾지 않고 같은 방향으로 계속
                if not self.dog.send("M", config.TURN_STRIDE, t["dir"] * config.TURN_ANGLE, config.TURN_MS):
                    self._safe_halt("send")
                    return
                self.m_wait = {"at": self.clock(), "n": 0}   # K3
                log.info("갈림길 %s 돌기: 아직 선을 못 잡음 → 같은 방향 M 다시", t["name"])
                return
            if self.turn and self.turn["yaw0"] is not None:  # yaw 없이 TURN_MS만큼 돌고 끝남
                log.info("갈림길 %s 돌기 시간 끝 → 선 따라가기", self.turn["name"])
                self.turn = None
            self._move(force=True)
        elif ch == "lost":  # 보드가 놓친 선을 제자리 돌며 찾다가 못 찾고 멈춤 (val = 돈 각도)
            log.warning("보드가 선을 못 찾음 (%s° 돌아 봄)", val)
            if self.status in MOVING:
                self._safe_halt("line")
        elif ch in ("corner", "search", "turn"):
            if ch in ("corner", "turn") and self.turn is not None and self.turn["yaw0"] is None:   # K6
                log.info("보드가 먼저 돎(%s) → 예약한 %s 돌기 취소", ch, self.turn["name"])
                self.turn = None
            log.info("보드 이벤트 %s=%s (yaw=%s, line=%s)", ch, val, self.board.values.get("yaw"), self.board.line)

    def _pi_guard(self):
        """F(선 따라가기)는 보드가 초음파로 멈추지 않을 수 있어 Pi도 봄: 14cm 안 3번 연속 → 정지, 18cm 밖 → 재개"""
        d = self.board.sonar_cm
        if not config.PI_GUARD or d is None:
            return
        if self.status in MOVING:
            self.near = self.near + 1 if d < config.SONAR_STOP_CM else 0
            if self.near >= 3:
                self.dog.send("S")
                self.on_blocked(d)
        elif self.status == "blocked" and d > config.SONAR_RESUME_CM:
            self.on_clear()

    def on_blocked(self, sonar):
        """F-03: 막힘 정지. 사진을 보고 사람이면 기다리고, 아니면 obstacle 보고 + 음성.
        도크 사각형으로 들어가는 중이면 앞 로봇 뒤에 닿은 것: 경보 없이 줄에 섬"""
        if self.status == "blocked":
            return
        frame = self.cam.latest()
        dets = self.model(frame.image) if (frame and self.model is not None and self.model.ready) else []
        self._keep_dets(frame, dets)
        person = has_person(dets)
        walking_in = self.dock_phase == "in" and self.status == "dock" and self.turn is None and self.dock_until is not None
        if walking_in and not person:
            # 15에서 꺾기를 마치고 사각형을 따라 걷는 중 → 앞 로봇 뒤에 닿은 것으로 봄 (15 근처 · 꺾는 중 · 사람이면 보통 막힘)
            self._dock_queued("앞 로봇 %s cm" % sonar)
            return
        self.resume_to = self.status if self.status in MOVING else self.resume_to
        pending = self.turn if self.status in MOVING else None   # 꺾기 예약·도는 중에 막힘 → 풀리면 다시 꺾음
        self.status = "blocked"
        self.near = 0
        self.blocked = {"since": self.clock(), "person": person, "reported": False, "turn": pending}
        if self.blocked["person"]:
            log.info("막힘: 사람 → 비킬 때까지 기다림")
            return
        self._report_obstacle(sonar, person=False, frame=frame)

    def _report_obstacle(self, sonar, person, frame=None):
        frame = frame or self.cam.latest()
        self.reporter.report_event("obstacle", jpeg=frame.jpeg if frame else None,
                                   marker=self.marker, sonar_cm=sonar, person=person)
        self.dog.send("A", config.VOICE_OBSTACLE, config.VOICE_VOLUME)
        self.blocked["reported"] = True

    def on_clear(self):
        if self.status != "blocked":
            return
        log.info("막힘 풀림")
        pending = self.blocked.get("turn") if self.blocked else None
        self.blocked = None
        self._auto_resume(self.resume_to or "patrol")
        if pending and self.status in MOVING and self.turn is None:
            # 꺾기 전·꺾는 중에 막혔던 것: 그 자리에서 같은 쪽으로 다시 꺾음 (도는 중이었으면 처음부터 다시 M)
            now = self.clock()
            started = pending["yaw0"] is not None
            self.turn = dict(pending, yaw0=None, t0=now - config.TURN_APPROACH_MIN_S if started else pending["t0"],
                             at=now if started else max(now, pending["at"]))
            log.info("막힘 풀림 → 갈림길 %s 다시 꺾기", pending["name"])

    def _auto_resume(self, target):
        """막힘이 끝나 하던 일로. hold(정지 명령·안전 정지) 중이면 걷지 않고 idle로 기다림"""
        if self.hold and target in MOVING:
            self.status, self.resume_to = "idle", target
            return
        self.status, self.resume_to = target, None
        self._move(force=True)

    # ---------- 서버에서 온 것 ----------
    def on_command(self, msg):
        cmd = msg.get("cmd") if isinstance(msg, dict) else None
        if not isinstance(cmd, str) or cmd not in protocol.COMMANDS:
            log.warning("모르는 명령 버림: %s", msg)
            return
        role = msg.get("role")
        if cmd == "patrol" and role is not None and role not in protocol.ROLES:
            log.warning("모르는 순찰 역할 버림: %s", msg)
            return
        log.info("서버 명령 %s", msg)
        self.blocked = None if cmd != "resume" else self.blocked
        if cmd in ("patrol", "go", "dock", "resume"):
            self.dispatched = True   # E13
        if cmd in ("patrol", "go", "dock"):
            self.saved_turn = None   # K2: 새 일이면 끊긴 돌기는 버림
        if cmd == "patrol":
            if role is not None:  # 역할 없이 온 patrol은 지난 역할을 이어 감
                self.role = role
            self.laps_done = 0
            self.wait_start = bool(self.start_marker)
            if config.PATROL_FROM_DOCK:   # E5: 새 출발은 늘 도크에서. 예전 마커 · 할 일 기억을 버림
                self.dock_phase, self.dock_until, self.resume_to, self.target = "queue", None, None, None
                log.info("새 출발: 도크에서 나감 (지난 마커 %s 잊음)", self.marker)
            self._start("patrol", target=None)
        elif cmd == "stop":
            if self.status in MOVING:
                self.resume_to = self.status
            self._halt("idle")
            self.hold = "stop"
        elif cmd == "resume":
            self._start(self.resume_to or "patrol", target=self.target)
        elif cmd == "go":
            self._start(cmd, target=msg.get("zone"))
        elif cmd == "dock":  # 서버는 zone 없이 보냄 → 충전 스테이션 마커에서 멈춤
            zone = msg.get("zone")
            self._start(cmd, target=config.DOCK_MARKER if zone is None else zone)
        elif cmd == "wait":
            # 마커를 읽고 돌기 전(다가가는 중)에 서면 그 마커의 방향을 다시 출발할 때 정함 (12/03 실기: C가 12에서 wait, 풀리면 직진할 뻔)
            t = self.turn
            pending = t is not None and t["yaw0"] is None and self.clock() < t["at"]
            if t is not None and not pending:   # K2: 이미 돌던 돌기는 기억했다가 다시 출발할 때 바로 같은 쪽으로
                self.saved_turn = {"name": t["name"], "dir": t["dir"], "want_br": t["want_br"]}
            self._halt("idle")
            self.hold = "wait"
            self.marker_idle = self.marker_idle or pending
            self.dog.send("P")
        elif cmd == "guide":
            first = self.status != "guide"
            if self.status in MOVING:
                # 하던 일(patrol · go · dock)과 목표(target)를 남겨 대피 해제 뒤 resume이 그 일로 돌아가게
                # (12/03 검수 3번: 충전 복귀 중 대피 → 해제 뒤 순찰로 돌아가 배터리 15% 비상 정지까지 걸음)
                self.resume_to = self.status
            self._halt("guide")
            self.hold = "guide"
            arrow = msg.get("arrow", "x")
            if first:  # 대피 안내를 처음 받을 때 한 번만 (서버가 화살표만 바꿔 다시 보내도 되풀이하지 않음)
                self.dog.send("A", config.VOICE_EVAC, config.VOICE_VOLUME)
            if self.dog.send("L", "arrow", arrow):
                self.led_shown = ("arrow", arrow)

    # ---------- 도크 사각형 ----------
    def _dock_enter(self):
        """복귀 중 도크 출입구(15)에 닿음: DOCK_TURN으로 사각형에 들어가 선을 따라 걷다가 앞 로봇 뒤 · DOCK_WALK_S에서 멈춤"""
        cur, prev = _marker_id(self.marker), _marker_id(self.prev_marker)
        self.target = None
        self.dock_phase = "in"
        self.dock_until = None   # 꺾기를 마치면 _watch_dock이 정함
        log.info("도크 출입구 %s 도착 (전 %s) → 사각형으로 들어감, 꺾은 뒤 최대 %ss", cur, prev, config.DOCK_WALK_S)
        self._decide_turn(prev, cur)

    def _watch_dock(self, now):
        """도크 출입: 꺾기를 마치면 DOCK_WALK_S를 재기 시작, 걸은 시간이 DOCK_IN_MAX_S · DOCK_OUT_MAX_S를 넘으면 안전 정지"""
        phase, (seen, last) = self.dock_phase, self.dock_seen
        if phase != seen:
            self.dock_moved = 0.0
        elif phase in ("in", "out") and self.status in MOVING and not self.hold and last is not None:
            self.dock_moved += now - last
        self.dock_seen = (phase, now)
        if phase not in ("in", "out") or self.status not in MOVING or self.hold:
            return
        limit = config.DOCK_IN_MAX_S if phase == "in" else config.DOCK_OUT_MAX_S
        if limit > 0 and self.dock_moved > limit:
            log.warning("도크 %s: %.0f초 걸어도 끝나지 않음 (꺾기 · 마커 확인)", "들어가기" if phase == "in" else "나가기", self.dock_moved)
            self._safe_halt("dock")
            return
        if phase != "in" or self.status != "dock" or self.turn is not None:
            return
        if self.dock_until is None:      # 15에서 꺾기를 마침 (또는 꺾지 않음) → 이제부터 사각형을 따라 걸음
            self.dock_until = now + config.DOCK_WALK_S
            log.info("도크 사각형 걷기 시작, 최대 %ss", config.DOCK_WALK_S)
        elif now >= self.dock_until:
            self._dock_queued("%ss 걸음" % config.DOCK_WALK_S)

    def _dock_queued(self, why):
        """도크 사각형에서 멈춰 줄에 섬. 다음 출발은 서버가 patrol로 (줄 맨 앞부터)"""
        log.info("도크 줄에 섬 (%s)", why)
        self.blocked, self.dock_until = None, None
        self.resume_to = None
        self._halt("idle")
        self.dock_phase = "queue"
        if self.patrol_laps > 0 and self.laps_done >= self.patrol_laps:
            self.hold = "lap_done"

    def _start(self, status, target):
        """서버가 걷게 할 때 (patrol·resume·go·dock): 보드·측정값·선을 확인하고 F. 안 되면 멈춘 채 idle"""
        why = self._cant_move()
        if why:
            log.warning("%s 못 함: %s → idle로 멈춰 있음", status, why)
            if self.status in MOVING or self.status == "blocked":
                self.resume_to = status
                self._halt("idle")
            self.blocked, self.near = None, 0   # 남겨 두면 10초 뒤 가짜 '사람 장애물' 보고 · 음성이 나감
            self.hold = "battery" if self._battery_low() else (self.hold or "not_ready")
            return
        if self.dock_phase == "queue" and status in ("patrol", "go"):
            # 줄에서 출발: 마커 없는 사각형을 따라 15까지 감. 15를 새 마커로 읽어 지난 마커 없이 방향(DOCK_TURN)을 정하게
            log.info("도크 줄에서 출발 → 출입구 %s로", route.map_config.DOCK_MARKER)
            self.dock_phase = "out"
            self.marker, self.prev_marker, self.marker_idle = None, None, False
        elif self.dock_phase == "in" and status != "dock":
            self.dock_phase, self.dock_until = None, None
        self.solo, self.turn = None, None
        self.dock_moved = 0.0   # 도크 출입 시간 상한은 출발(다시 출발)할 때마다 새로
        self.status, self.target, self.resume_to = status, target, None
        self.started_at = self.clock()   # E28
        self.blocked, self.hold, self.near, self.line_lost_since = None, None, 0, None
        saved, self.saved_turn = self.saved_turn, None
        self._move(force=True)
        if saved is not None:   # K2
            now = self.clock()
            self.turn = dict(saved, t0=now, at=now, yaw0=None)
            self.marker_idle = False
            log.info("wait 전에 돌던 %s 돌기를 이어서 함", saved["name"])
        elif self.marker_idle:   # 마커 위에 서 있다가 출발: 걸으며 읽은 게 아니라서 그 마커의 방향을 아직 안 정함
            self.marker_idle = False
            self._decide_turn(_marker_id(self.prev_marker), _marker_id(self.marker))

    def on_server(self, item):
        kind, msg = item
        if kind == "cmd":
            self.on_command(msg)
        elif kind == "mode":
            self.on_mode(msg)
        elif kind == "alive":
            self.on_alive(msg)

    def on_alive(self, msg):
        """서버가 1초마다 보내는 살아 있다는 신호. 다시 와도 스스로 걷지 않음 (서버가 위치를 보고 resume)"""
        self.alive_at = self.clock()
        if isinstance(msg, dict):
            ts_ms, ts = msg.get("ts_ms"), msg.get("ts")
            num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
            self.alive_ts_ms = int(ts_ms) if num(ts_ms) else (round(ts * 1000) if num(ts) else None)
            self.alive_rx = msg.get("_rx") if num(msg.get("_rx")) else time.monotonic()
        if self.server_lost:
            log.info("서버 신호 다시 옴 → 멈춘 채 서버 resume·patrol을 기다림")
            self.server_lost = False
        mode = msg.get("mode") if isinstance(msg, dict) else None
        if mode in protocol.MODES and mode != self.mode:  # 끊긴 동안 놓친 mode 바꿈을 맞춤
            self.on_mode({"mode": mode})

    def _watch_server(self, now):
        """서버 신호가 ALIVE_TIMEOUT_S 안 오면 단독 모드: 걷는 중이면 다음 마커까지 가서 멈춤, 막힘 정지 중이면 풀려도 안 걸음"""
        if self.solo and now >= self.solo["by"] and self.status in MOVING:
            self._solo_stop("%.0f초 안에 다음 마커가 안 나옴" % config.SERVER_STOP_MAX_S)
        if self.solo and self.status not in MOVING:  # 그사이 막힘·안전 정지·서버 명령으로 이미 멈춤
            self.solo = None
            if self.status == "blocked":
                self.hold = self.hold or "server"
        if config.ALIVE_TIMEOUT_S <= 0 or self.alive_at is None or self.server_lost:
            return
        if now - self.alive_at <= config.ALIVE_TIMEOUT_S:
            return
        self.server_lost = True
        log.warning("서버 신호가 %.0f초 넘게 안 옴 → 단독 모드", now - self.alive_at)
        if self.hold:
            return
        if self.status in MOVING:
            self.solo = {"from": self.marker, "by": now + config.SERVER_STOP_MAX_S}
            log.warning("단독 모드: 다음 마커까지 가서 멈춤 (지금 마커 %s)", self.marker)
        elif self.status == "blocked":
            self.hold = "server"

    def _solo_stop(self, why):
        log.warning("단독 모드 정지 (%s) → 서버 resume·patrol을 기다림", why)
        self.solo = None
        self.resume_to = self.status
        self._halt("idle")
        self.hold = "server"

    def _note_battery(self, now):
        """D 한 줄의 배터리를 평균에 넣음. 보드가 0으로 잘못 읽은 값은 뺌 (넣으면 20%대에서도 평균이 15% 아래로 떨어짐)"""
        try:
            raw = float(self.board.values.get("bat"))
        except (TypeError, ValueError):
            return
        b = self.board.battery
        if b is None or raw == 0:
            return
        q = self.bat_samples
        q.append((now, b))
        while now - q[0][0] > config.BATTERY_AVG_S:
            q.popleft()

    @property
    def battery(self):
        """보드 배터리 %의 최근 BATTERY_AVG_S 평균 (state battery). 걸을 때 전압이 잠깐 떨어지는 것을 거름"""
        q = self.bat_samples
        return int(round(sum(b for _, b in q) / len(q))) if q else None

    def _battery_low(self):
        """평균이 BATTERY_STOP_PCT 이하인지. 평균 시간을 거의 다 채운 뒤에만 판단 (표본 몇 개로 멈추거나 출발을 막지 않게).
        걷는 중 정지와 출발 판단(patrol · resume · go · dock)이 같은 기준을 씀"""
        b, q = self.battery, self.bat_samples
        if b is None or b > config.BATTERY_STOP_PCT:
            return False
        return q[-1][0] - q[0][0] >= config.BATTERY_AVG_S * 0.8

    def _watch_battery(self, now):
        """배터리 평균이 BATTERY_STOP_PCT 이하면 그 자리에서 멈춤"""
        if self._battery_low() and self.status in WATCHED and self.hold != "battery":
            log.warning("배터리 %s%% (최근 %.0f초 평균) → 멈춤", self.battery, config.BATTERY_AVG_S)
            self._safe_halt("battery")

    @staticmethod
    def _calib_on():
        """view.py가 바닥 카메라 각도를 맞추는 중인지 (표시 파일이 FLOOR_CALIB_STALE_S 안에 갱신됨)"""
        try:
            return time.time() - os.stat(config.FLOOR_CALIB_FLAG).st_mtime < config.FLOOR_CALIB_STALE_S
        except OSError:
            return False

    def _watch_calib(self):
        """각도 맞추는 동안 hold "calib"로 세워 두고(서버도 안 내보냄), 끝나면 전 hold로 되돌려 다시 일을 받게 함.
        그사이 stop 같은 다른 hold가 들어왔으면 그대로 둠 (사람이 풂)"""
        on = self._calib_on()
        if on and self.hold != "calib" and self.calib_prev is None and self.status != "guide":
            self.calib_prev = (self.hold,)
            self._safe_halt("calib")
            self.next_state = 0.0
        elif not on and self.calib_prev is not None:
            if self.hold == "calib":
                log.info("바닥 카메라 각도 맞추기 끝 → hold %s로 되돌림", self.calib_prev[0])
                self.hold = self.calib_prev[0]
                self.next_state = 0.0
            self.calib_prev = None

    def on_mode(self, msg):
        mode = msg.get("mode")
        if mode not in protocol.MODES:
            log.warning("모르는 모드 버림: %s", msg)
            return
        log.info("모드 %s", mode)
        self.mode = mode
        if mode == "normal" and self.status == "guide":
            self.status = "idle"
            self._sync_led(self.clock())

    def _modules_ready(self, now):
        """보드·바닥 비전·머리 카메라·AI 모델이 모두 정상인지 (LED 로봇 이름 표시 기준)"""
        if not self.dog.connected or now - self.last_d > config.BOARD_OK_S:
            return False
        if "line" not in self.board.chans:
            return False
        frame = self.cam.latest(max_age=1e9) if hasattr(self.cam, "latest") else None
        if frame is None or now - frame.ts > config.CAM_OK_S:
            return False
        return self.model is None or self.model.ready

    def _sync_led(self, now):
        """대피 안내 중이 아닐 때 모듈이 모두 정상이면 순찰 코스 글자(A · B, 보드 그림), 코스가 없으면 로봇 이름(ROBOT_ID), 아니면 끔"""
        if not self.dog.connected or self.status == "guide":
            return
        name = ("arrow", self.role) if self.role in protocol.ROLES else ("char", config.ROBOT_ID)
        want = name if self._modules_ready(now) else ("clear",)
        if want == ("clear",) and self.led_shown is None:
            return
        if want != self.led_shown and self.dog.send("L", *want):
            self.led_shown = want

    # ---------- 카메라 (F-06 안전모, F-05 불꽃) ----------
    def _vision(self, now):
        frame = self.cam.latest()
        if frame is None or frame.ts == self.last_frame_ts:
            return
        self.last_frame_ts = frame.ts
        if self.model is None or not self.model.ready:
            return
        if self.status == "guide" or getattr(self, "mode", None) == "evacuate":   # E26
            return
        if not getattr(self, "dispatched", True) and self.status not in MOVING:   # E23: 도크 대기 중엔 감지 안 함
            return
        dets = self.model(frame.image)   # 통합 모델: 한 장에 한 번 추론하고 결과를 나눠 씀
        self._keep_dets(frame, dets)
        hit, c = fire(dets)
        if self.flame_vote.push(hit) and self._cooled("flame", now):
            self.reporter.report_event("flame", jpeg=frame.jpeg, marker=self.marker, conf=round(c, 2))
        hit, c = no_helmet(dets)
        if self.helmet_vote.push(hit) and self._cooled("helmet", now):
            self.reporter.report_event("helmet", jpeg=frame.jpeg, marker=self.marker, conf=round(c, 2))
            self.dog.send("A", config.VOICE_HELMET, config.VOICE_VOLUME)

    def _keep_dets(self, frame, dets):
        """웹 화면에 상자를 그리게 마지막 결과를 남김 (새 dict로 바꿔 끼워 다른 스레드가 읽어도 안전)"""
        shape = getattr(frame.image, "shape", None) if frame else None
        self.last_dets = {"ts": self.clock(), "size": (shape[1], shape[0]) if shape else None,
                          "dets": [{"cls": d.cls, "conf": round(d.conf, 3), "box": [round(v, 1) for v in d.box]}
                                   for d in dets]}

    def _cooled(self, kind, now):
        if now - self.last_event.get(kind, -1e9) < config.EVENT_COOLDOWN_S:
            return False
        self.last_event[kind] = now
        return True


# ---------- 실행 ----------
def _fake_scene(dog):
    """--fake: 10초부터 4초간 앞에 물건 (막힘 → 풀림)"""
    time.sleep(10)
    log.info("[가짜] 앞에 물건")
    dog.sonar = 10.0
    time.sleep(4)
    log.info("[가짜] 물건 치움")
    dog.sonar = 60.0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pi 5 edge agent")
    ap.add_argument("--fake", action="store_true", help="보드·카메라 모두 가짜 + 막힘 장면")
    ap.add_argument("--fake-dog", action="store_true")
    ap.add_argument("--fake-cam", action="store_true")
    ap.add_argument("--drive", action="store_true",
                    help="통신·주행만: 머리 카메라·AI 없이 (가짜 카메라, 장면 없음). 보드는 --fake-dog가 없으면 실제")
    ap.add_argument("--patrol", action="store_true", help="서버 명령 없이 바로 순찰")
    ap.add_argument("--role", choices=protocol.ROLES, help="--patrol 때 순찰 역할")
    ap.add_argument("--start-marker", type=int, default=config.START_MARKER,
                    help="이 마커를 인식하기 전까지 선만 따라감 (0이면 바로 코스 주행)")
    ap.add_argument("--laps", type=int, default=config.PATROL_LAPS,
                    help="순찰 바퀴 수 후 충전 스테이션 복귀 (0이면 무한)")
    ap.add_argument("--web", type=int, default=config.WEB_PORT, metavar="PORT",
                    help="디버그 웹 화면 포트 (0이면 끔, 기본 %(default)s)")
    ap.add_argument("-v", "--verbose", action="store_true", help="edge 기록을 DEBUG까지")
    ap.add_argument("--log-file", default=config.LOG_FILE or None, metavar="PATH",
                    help="기록 파일 (LOG_MAX_MB씩 LOG_BACKUPS개 돌려 씀). systemd로 켜면 안 줘도 journald가 받음")
    a = ap.parse_args(argv)
    from edge import logs
    fh = logs.setup(a.verbose, a.log_file, config.LOG_MAX_MB, config.LOG_BACKUPS)
    if fh:
        log.info("기록 파일 %s", fh.baseFilename)
    if a.drive:
        a.fake_cam = True

    from edge.reporter import Reporter

    if a.fake or a.fake_dog:
        from edge.dog_link import FakeDog
        dog = FakeDog()
    else:
        from edge.dog_link import DogLink
        dog = DogLink()
    if a.fake or a.fake_cam:
        from edge.camera import FakeCamera
        cam = FakeCamera()
    else:
        from edge.camera import Camera
        cam = Camera()
    agent = Agent(dog, cam, Reporter(), model=None if a.drive else Detector(SAFETY))
    agent.start_marker = a.start_marker or None
    agent.patrol_laps = a.laps
    agent.wait_start = bool(agent.start_marker)

    def _on_term(*_):  # systemctl stop·kill도 Ctrl-C처럼 → finally에서 보드 정지
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_term)
    web = None
    try:
        if a.web:  # 장치보다 먼저: 포트 열기 실패 같은 시작 기록도 웹에 남게
            from edge.webview import WebView
            web = WebView(agent, port=a.web)
            web.start()
        agent.start()
        if a.fake:
            threading.Thread(target=_fake_scene, args=(dog,), daemon=True).start()
        if a.patrol or a.fake:
            _wait_ready(agent)
            agent.on_command(protocol.command("patrol", **({"role": a.role} if a.role else {})))
        agent.run()
    except KeyboardInterrupt:
        log.info("끝냄")
    finally:
        agent.stop()   # 보드 S. 강제 종료(kill -9·전원)면 보드가 2초 감시로 멈춤
        if web:
            web.stop()


def _wait_ready(agent, secs=3.0):
    """--patrol: 보드 V·측정값이 올 때까지 잠깐 돌림 (안 오면 patrol이 이유를 기록하고 멈춰 있음)"""
    end = time.monotonic() + secs
    while time.monotonic() < end and agent._cant_move():
        agent.step()
        time.sleep(0.05)


if __name__ == "__main__":
    main()
