"""교통 정리: A·B가 같은 마커나 도크 길에서 부딪히지 않게 서버가 wait로 세우고 풀어 준다.
셀프 체크: python -m server.traffic

규칙 (값은 server/map_config.py의 PRIORITY · TIE_WINDOW_S · TIE_BREAK · SINGLE_LANES · SERVER_DOCK)
1. 다음 마커 예약: 로봇이 마커를 찍으면 동선상 다음 마커를 그 로봇 몫으로 예약한다.
   다른 로봇이 그 마커에 있거나 이미 예약했으면 그 자리에서 wait. 비면 풀어 준다
   (순찰은 resume, 복귀 · 출동은 dock · go를 다시 보냄. Pi는 wait 뒤 resume을 받으면 순찰로 돌아가기 때문).
   도크 출입구(DOCK_MARKER 15)는 예약하지 않는다. 도크 사각형에 선 로봇이 모두 15를 마지막 마커로 갖고 있어서다.
   15를 지나는 것은 도크 길(12-15) 잠금으로 한 대씩 막는다.
2. 한 줄 길(SINGLE_LANES, 도크 길)은 한 번에 한 대만. 출발은 길이 비었을 때 한 대씩,
   복귀(SERVER_DOCK)는 배터리 확인 지점(A 13, B 8)에서 길이 비었을 때만 dock을 보낸다. 안 비었으면 한 바퀴 더 돈다.
3. 같은 마커를 TIE_WINDOW_S 안에 두 대가 원하면 TIE_BREAK 순서(PRIORITY → 배터리 낮은 쪽 → 이름)로 정한다.
   서버는 메시지를 하나씩 처리하므로 완전히 동시인 경우는 없다. 이 규칙은 거의 같이 온 것끼리의 순서다.
대피 중(evacuate)에는 쓰지 않는다. guide가 로봇을 세우고, normal로 돌아오면 처음부터 다시 잡는다.

연결 끊김 (#39): 끊긴 로봇은 다음 마커까지 가서 선다. 그래서 끊긴 로봇의 지금 마커와 다음 마커를 둘 다 막아 둔다.
끊긴 동안 보낸 명령은 로봇이 못 받으니 예약도 지우지 않는다. 다시 붙어 hold "server"로 서 있으면
위치만 다시 잡고, Server가 rejoin(로봇)으로 길이 빈 걸 확인한 뒤 한 대씩 다시 출발시킨다.

Server(api.py)가 부르는 것: on_state(로봇) · tick() · note_command(로봇, 명령) · can_depart() · departed(로봇) · rejoin(로봇) · reset()
모두 보낼 명령 목록 [(로봇, 명령 dict)]을 돌려준다 (can_depart는 True/False).
"""
import logging

from common import protocol
from server import map_config, route
from server.fleet import START_GRACE_S

log = logging.getLogger("server.traffic")

MOVES = ("patrol", "go", "dock")   # 서버가 걷게 하는 명령


shortest_path = route.shortest_path   # 예전 이름 (fake_robots 등)


def lane_of(a, b):
    """마커 a → b가 한 줄 길 안의 구간이면 그 길 번호, 아니면 None"""
    for i, lane in enumerate(map_config.SINGLE_LANES):
        if a in lane and b in lane:
            return i
    return None


DOCK_LANE = next(i for i, lane in enumerate(map_config.SINGLE_LANES) if map_config.DOCK_MARKER in lane)


class Traffic:
    def __init__(self, fleet, clock=None):
        self.fleet = fleet
        self.clock = clock or fleet.clock
        self.cur = {}       # 로봇 → 지금(마지막으로 찍은) 마커
        self.prev = {}      # 로봇 → 그 전 마커
        self.intent = {}    # 로봇 → 서버가 마지막으로 보낸 걷기 명령 (patrol · go · dock)
        self.reserved = {}  # 마커 → {"robot", "at"(예약 시각), "from"(예약할 때 있던 마커)}
        self.waiting = {}   # 로봇 → 기다리는 마커 (교통 정리로 wait을 보낸 로봇)
        self.lanes = {}     # 한 줄 길 번호 → 쓰는 로봇
        self.sent_at = {}   # 로봇 → 걷기 명령을 마지막으로 보낸 시각 (Pi는 보드가 F에 ok 하기 전까지 idle로 보냄)
        self.free = set()   # 강제 출발한 로봇 (주행 테스트): wait을 받지 않고 마커 · 길을 그냥 잡음. 다른 로봇은 이 로봇을 피함.
                            # 사람이 다른 명령(stop · resume · patrol)을 보내면 풀림

    # ---------- 상태 ----------
    def kind(self, robot):
        return self.intent.get(robot, {}).get("cmd", "patrol")

    def rank(self, robot):
        """작을수록 먼저 (TIE_BREAK 순서)"""
        s = self.fleet.robots.get(robot, {})
        keys = {"priority": map_config.PRIORITY.index(self.kind(robot)) if self.kind(robot) in map_config.PRIORITY
                else len(map_config.PRIORITY),
                "battery": self.fleet.battery(robot) if self.fleet.battery(robot) is not None else 100, "name": robot}
        return tuple(keys[k] for k in map_config.TIE_BREAK)

    def next_marker(self, robot):
        """동선상 다음 마커 (모르면 None). 계산은 route.next_marker (Pi가 갈림길 방향을 정할 때와 같은 것)"""
        role = self.fleet.role_of(robot) or self.fleet.robots.get(robot, {}).get("role")
        return route.next_marker(role, self.prev.get(robot), self.cur.get(robot), self.kind(robot),
                                 self.intent.get(robot, {}).get("zone"))

    def _at_check(self, robot):
        """복귀(dock) 중인데 아직 배터리 확인 지점(A 13 · B 8)에 있음: 여기서 나가려면 도크 길을 잡아야 함"""
        role = self.fleet.role_of(robot) or self.fleet.robots.get(robot, {}).get("role")
        rp = map_config.BATTERY_CHECK.get(role)
        return self.kind(robot) == "dock" and rp is not None and self.cur.get(robot) == rp["marker"]

    def blocked_by(self, robot, marker):
        """robot이 marker로 가면 안 되는 이유가 되는 로봇 (없으면 None)"""
        owner = self.lanes.get(DOCK_LANE)
        if self._at_check(robot) and owner not in (None, robot):
            return owner                           # 확인 지점에서 도크 길이 빌 때까지 (7 · 12까지 가서 서면 나가는 로봇과 엇갈려 막힘)
        if marker != map_config.DOCK_MARKER:
            for other, m in self.cur.items():
                if other != robot and m == marker:
                    return other
            for other in self.cur:                 # 현장에서 끊긴 로봇은 다음 마커까지 가서 서니 그 마커도 막음 (도크에서 끈 로봇은 아님)
                if other != robot and self.fleet.lost(other) and self.next_marker(other) == marker:
                    return other
            r = self.reserved.get(marker)
            if r and r["robot"] != robot:
                return r["robot"]
        lane = lane_of(self.cur.get(robot), marker)
        owner = self.lanes.get(lane) if lane is not None else None
        if owner not in (None, robot):
            return owner
        return None

    def _take(self, robot, marker):
        if self._at_check(robot):
            self.lanes[DOCK_LANE] = robot          # 확인 지점에서 기다리다 길이 빔: 도크 길을 잡고 출발
        self.reserved[marker] = {"robot": robot, "at": self.clock(), "from": self.cur.get(robot)}
        lane = lane_of(self.cur.get(robot), marker)
        if lane is not None:
            self.lanes[lane] = robot

    def _drop(self, robot):
        for m in [m for m, r in self.reserved.items() if r["robot"] == robot]:
            del self.reserved[m]

    def _release_cmd(self, robot):
        k = self.kind(robot)
        if k == "patrol":
            return protocol.command("resume")
        return protocol.command(k, **{f: v for f, v in self.intent[robot].items() if f != "cmd"})

    # ---------- 다음 마커 잡기 ----------
    def _plan(self, robot):
        nxt = self.next_marker(robot)
        if nxt is None:
            return []
        if robot in self.free:                    # 강제 출발: 막혀도 기다리지 않음
            self._take(robot, nxt)
            return []
        who = self.blocked_by(robot, nxt)
        r = self.reserved.get(nxt)
        if who is not None and who not in self.free and r and r["robot"] == who and self.cur.get(who) == r["from"] \
                and who != self.lanes.get(DOCK_LANE) \
                and self.clock() - r["at"] <= map_config.TIE_WINDOW_S and self.rank(robot) < self.rank(who) \
                and lane_of(self.cur.get(robot), nxt) is None:
            # 거의 같이 원했는데 내가 먼저인 경우: 상대는 아직 출발 전이니 상대를 세우고 내가 감
            log.info("%s · %s 거의 같이 마커 %s → %s 먼저 (%s)", robot, who, nxt, robot, map_config.TIE_BREAK)
            del self.reserved[nxt]
            self.waiting[who] = nxt
            self._take(robot, nxt)
            return [(who, protocol.command("wait"))]
        if who is not None:
            log.info("%s: 마커 %s를 %s가 쓰는 중 → 기다림", robot, nxt, who)
            self.waiting[robot] = nxt
            return [(robot, protocol.command("wait"))]
        self._take(robot, nxt)
        return []

    def _maybe_dock(self, robot, marker):
        """배터리 확인 지점(BATTERY_CHECK)에서 배터리가 낮으면 dock (도크 길이 비었을 때만). 로봇은 다음 마커에서 도크 쪽으로 꺾음"""
        if not map_config.SERVER_DOCK or self.kind(robot) != "patrol":
            return []
        role = self.fleet.role_of(robot)
        rp = map_config.BATTERY_CHECK.get(role)   # 확인은 꺾는 곳 한 마커 앞 (A 13, B 8)
        s = self.fleet.robots.get(robot, {})
        if not rp or marker != rp["marker"] or self.fleet.heading.get(robot) != rp["heading"] \
                or self.fleet.battery(robot) is None or self.fleet.battery(robot) > map_config.BATTERY_RETURN:   # 배터리를 모르면 복귀 판단 안 함
            return []
        if self.lanes.get(DOCK_LANE) not in (None, robot):
            # 한 바퀴 더 돌면 배터리가 BATTERY_STOP_PCT 아래로 떨어져 현장에서 섬 (12/03 시뮬레이션: 18%에서 한 바퀴 더 → 1%).
            # 복귀로 바꾸고 _plan이 wait을 보냄. 길이 비면 tick이 dock을 보냄 (복귀가 출발보다 먼저: PRIORITY)
            log.info("%s 복귀할 때인데 도크 길을 %s가 쓰는 중 → 확인 지점에서 기다림", robot, self.lanes[DOCK_LANE])
            self.intent[robot] = protocol.command("dock")
            return []
        log.info("%s 배터리 %s%% → 도크로", robot, s.get("battery"))
        self.lanes[DOCK_LANE] = robot
        self.intent[robot] = protocol.command("dock")
        self.sent_at[robot] = self.clock()
        return [(robot, protocol.command("dock"))]

    # ---------- Server가 부르는 것 ----------
    def on_state(self, robot, active=True):
        """state를 받을 때마다. 예약은 마커가 바뀌었을 때만 판단한다. active=False(대피 중)면 위치만 기억."""
        s = self.fleet.robots.get(robot, {})
        marker, status, hold = s.get("marker"), s.get("status"), s.get("hold")
        if hold == "server":
            # 연결이 끊겨 스스로 선 로봇: 선 자리만 기억. 다시 출발은 Server가 rejoin으로 (다른 분기보다 먼저:
            # 아래 "충전 스테이션에서 hold와 함께 멈춤"에 걸리면 이 로봇의 도크 길이 풀림)
            # 다음 마커에 도착해 섰으면(마커가 바뀜) 예약을 지움. 마커가 그대로면 마커 사이에서 섰을 수 있으니
            # (Pi: 끊긴 뒤 20초 안에 다음 마커가 안 나오면 그 자리 정지) 다음 마커 예약을 그대로 둠
            if marker in map_config.MARKERS and marker != self.cur.get(robot):
                self.prev[robot], self.cur[robot] = self.cur.get(robot), marker
                self._drop(robot)
            self.waiting.pop(robot, None)
            return []
        moved = marker in map_config.MARKERS and marker != self.cur.get(robot)
        if moved:
            self.prev[robot], self.cur[robot] = self.cur.get(robot), marker
        if not active:
            return []
        if moved:
            self._drop(robot)
            for lane, owner in list(self.lanes.items()):
                if owner == robot and marker not in map_config.SINGLE_LANES[lane] and self.kind(robot) != "dock":
                    del self.lanes[lane]          # 한 줄 길을 빠져나감 (나가는 로봇만. 들어오는 로봇은 확인 지점에서
                                                  # 미리 잡아 두었다가 충전 스테이션에 닿으면 풂)
        k = self.kind(robot)
        target = map_config.DOCK_MARKER if k == "dock" else self.intent.get(robot, {}).get("zone")
        acked = self.clock() - self.sent_at.get(robot, -1e9) >= START_GRACE_S
        queued = k == "dock" and status == "idle" and hold is None and s.get("dock_phase") == "queue"
        if k in ("dock", "go") and (moved and marker == target and k == "go" or queued
                                    or status == "idle" and hold is None and acked):
            # 도착했거나, Pi가 정지 이유 없이 idle(도착 · 다시 켜짐)을 보냄 → 더는 가는 중이 아님
            # dock은 15에 닿아도 아직 사각형으로 들어가는 중(dock_phase in)이라, 줄에 서서 idle을 보낼 때 도착
            # (교통 정리로 세운 로봇은 hold=wait이라 여기 안 옴. 명령을 보내고 START_GRACE_S 안의 idle은
            #  보드가 F에 ok 하기 전이라 도착이 아님)
            self.intent.pop(robot, None)
            self.waiting.pop(robot, None)
            if marker in (map_config.DOCK_MARKER, None):
                self.lanes = {l: o for l, o in self.lanes.items() if o != robot}
            return []
        if self.lanes.get(DOCK_LANE) == robot and marker in (map_config.DOCK_MARKER, None) \
                and status in ("idle", "dock") and hold not in (None, "wait") and not self.in_dock_way(robot):
            # 출발하려던 로봇이 도크에서 정지 이유와 함께 멈춤 (선 못 찾음 등): 도크 길을 풀어 복귀 로봇이 들어오게
            log.warning("%s 도크에서 멈춤 (%s) → 도크 길 풂", robot, hold)
            del self.lanes[DOCK_LANE]
            self._drop(robot)
            return []
        if not moved:
            return []
        if marker == map_config.DOCK_MARKER:
            return []                             # 도크 출입구: 들어가는 중이거나 줄에 섬. 다음 출발은 서버가 departed로
        if robot in self.waiting:                 # 기다리라고 했는데 마커가 바뀜 (wait이 늦게 닿음): 다시 판단
            del self.waiting[robot]
        return self._maybe_dock(robot, marker) + self._plan(robot)

    def tick(self, exclude=()):
        """1초마다: 기다리는 로봇 중 길이 빈 로봇을 풀어 준다 (먼저인 로봇부터). exclude: 풀지 않을 로봇"""
        out = []
        for robot in sorted(self.waiting, key=self.rank):
            if robot in exclude or not self.fleet.online(robot):
                continue
            nxt = self.waiting[robot]
            if self.blocked_by(robot, nxt) is None:
                del self.waiting[robot]
                self._take(robot, nxt)
                log.info("%s: 마커 %s 비었음 → 다시 출발", robot, nxt)
                out.append((robot, self._release_cmd(robot)))
        return out

    def note_command(self, robot, msg, own=False):
        """서버가 로봇에 명령을 보낼 때마다 (own: 교통 정리가 보낸 것).
        다른 곳(관리자)이 보낸 명령이면 그쪽이 로봇을 맡은 것이니 기다림을 지우고 다시 판단한다."""
        if robot in self.fleet.robots and not self.fleet.online(robot):
            return []                         # 끊긴 로봇은 명령을 못 받음 (clean session): 예약 · 기다림을 그대로 둠
        cmd = msg.get("cmd")
        if cmd in MOVES:
            self.intent[robot] = dict(msg)
        if cmd in MOVES + ("resume",):
            self.sent_at[robot] = self.clock()
        if own:
            return []
        self.free.discard(robot)
        self.waiting.pop(robot, None)
        self._drop(robot)
        if cmd in MOVES and robot in self.cur:
            return self._plan(robot)
        return []

    def busy(self):
        """서버가 도크 · 출동 지점으로 보내 아직 도착 안 한 로봇 (자동 출발 대상에서 뺌)"""
        return {r for r, m in self.intent.items() if m.get("cmd") in ("dock", "go")}

    def in_dock_way(self, robot):
        """도크 사각형 · 줄기를 걷다가(dock_phase out · in) 선 로봇: 출입구(15)를 막고 있을 수 있음"""
        return self.fleet.robots.get(robot, {}).get("dock_phase") in ("out", "in")

    def can_depart(self):
        """도크 길이 비어 출발시켜도 되나. 출입구 근처에서 나가거나 들어오다 선 로봇이 있으면 안 됨 (12/03 실기: A가 15에서
        선을 놓쳐 섰는데 길이 풀려 B가 나가 A에 부딪힘)"""
        return self.lanes.get(DOCK_LANE) is None and not any(self.in_dock_way(r) for r in self.fleet.robots)

    def departed(self, robot):
        """서버가 도크의 로봇을 출발시킴: 도크 길을 잡고 첫 마커를 예약"""
        self.lanes[DOCK_LANE] = robot
        self.cur[robot], self.prev[robot] = map_config.DOCK_MARKER, None
        return self._plan(robot)

    def force(self, robot, at_dock):
        """강제 출발 (주행 테스트): 이 로봇은 wait을 받지 않음. 도크에서 나가면 도크 길을 잡음 (다른 로봇이 들어오지 않게).
        명령은 own으로 보낸 뒤 부름 (own이 아니면 note_command가 free를 풀고 wait을 낼 수 있음). 첫 마커를 잡음"""
        self.free.add(robot)
        self.waiting.pop(robot, None)
        if at_dock:
            self.lanes[DOCK_LANE] = robot
            self.cur[robot], self.prev[robot] = map_config.DOCK_MARKER, None
        return self._plan(robot)

    def forget(self, robot):
        """이 로봇의 위치 · 예약 · 기다림 · 길 · 하던 일 기억을 지움 (다음 state부터 새로 잡음)"""
        for d in (self.cur, self.prev, self.intent, self.waiting, self.sent_at):
            d.pop(robot, None)
        self._drop(robot)
        self.lanes = {l: o for l, o in self.lanes.items() if o != robot}
        self.free.discard(robot)

    def rejoin(self, robot):
        """연결이 끊겨 섰다가 다시 붙은 로봇을 출발시켜도 되면 [(로봇, 명령)], 아니면 [].
        배터리 확인 지점이면 복귀(dock)부터 판단한다. 다음 마커를 알면 그 마커가 비었을 때 예약하고 출발.
        모르면(서버를 다시 켜 지난 마커를 모름) 이웃 마커가 모두 비었을 때 이웃을 모두 예약하고 출발
        (다른 로봇이 그쪽으로 rejoin하지 못하게. 다음 마커를 찍으면 on_state가 풂)."""
        cur = self.cur.get(robot)
        if cur is None:
            return []
        self._maybe_dock(robot, cur)                 # 확인 지점이고 배터리가 낮으면 intent를 dock으로 (도크 길도 잡음)
        nxt = self.next_marker(robot)
        if nxt is None:
            near = route.edges()[cur]
            if any(self.blocked_by(robot, n) is not None for n in near):
                return []
            for n in near:
                self.reserved[n] = {"robot": robot, "at": self.clock(), "from": cur}
        elif self.blocked_by(robot, nxt) is not None:
            return []
        else:
            self._take(robot, nxt)
        log.info("%s 다시 연결, 마커 %s에서 다음 %s 비었음 → 다시 출발 (%s)", robot, cur, nxt, self.kind(robot))
        return [(robot, self._release_cmd(robot))]

    def reset(self):
        """대피 시작 · 끝: 예약 · 기다림 · 한 줄 길을 모두 비움 (지금 마커는 기억).
        하던 일(충전 복귀 dock · 출동 go와 목표)은 남김: 대피가 끝나 다시 출발할 때 같은 일로 보냄.
        Pi도 guide 때 하던 일을 남겨 resume으로 돌아감 (#122). go를 지우면 Pi는 출동, 서버는 순찰 동선으로
        예약해 어긋남 (12/03 검수 ④)"""
        self.reserved, self.waiting, self.lanes = {}, {}, {}
        self.free = set()
        self.intent = {r: m for r, m in self.intent.items() if m.get("cmd") in ("dock", "go")}


if __name__ == "__main__":
    from server.fleet import Fleet

    now = [1000.0]
    f = Fleet(clock=lambda: now[0])

    def state(t, robot, marker, battery=80, status="patrol", role=None):
        f.update_state(robot, {"marker": marker, "status": status, "battery": battery, "hold": None, "role": role})
        return t.on_state(robot)

    def fresh():
        f.robots.clear(); f.roles.clear(); f.heading.clear()
        return Traffic(f)

    assert shortest_path(7, 15) == [7, 12, 15] and shortest_path(15, 15) == [15]
    assert lane_of(12, 15) == DOCK_LANE and lane_of(13, 12) is None

    # 다음 마커: A는 13 → 12, B는 8 → 7 → 6 (같은 7이라도 지난 마커로 구분), 출발은 15 → 12
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "B", 8, role="B"); state(t, "B", 7, role="B")
    assert t.next_marker("B") == 6
    t.prev["B"] = 6
    assert t.next_marker("B") == 8

    # 1) 같은 마커(12)를 두 대가 원함: 먼저 찍은 A가 가고 B는 wait, A가 12를 지나가면 B를 resume
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); assert state(t, "A", 13, role="A") == [] and t.reserved[12]["robot"] == "A"
    now[0] += 5
    state(t, "B", 15, role="B", status="idle")                         # 도크 줄
    assert t.departed("B") == [("B", {"cmd": "wait"})] and t.waiting == {"B": 12}
    assert state(t, "A", 12, role="A") == [] and t.tick() == []          # A가 12에 있음 → 아직
    state(t, "A", 11, role="A")
    assert t.tick() == [("B", {"cmd": "resume"})] and t.reserved[12]["robot"] == "B"

    # 2) 거의 같이(0.5초 안) 원함: 복귀(dock) 중인 B가 순찰 A보다 먼저. 늦게 처리됐어도 A를 세움
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); state(t, "A", 13, role="A")
    t.note_command("B", protocol.command("dock"), own=True)
    t.lanes[DOCK_LANE] = "B"
    state(t, "B", 8, role="B")
    now[0] += 0.3
    assert state(t, "B", 7, role="B") == [("A", {"cmd": "wait"})] and t.reserved[12]["robot"] == "B"
    # 0.5초가 지나서 원하면 먼저 찍은 쪽이 그대로
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); state(t, "A", 13, role="A")
    t.note_command("B", protocol.command("dock"), own=True); t.lanes[DOCK_LANE] = "B"
    state(t, "B", 8, role="B")
    now[0] += 2
    assert state(t, "B", 7, role="B") == [("B", {"cmd": "wait"})]
    # 기다리던 복귀 로봇은 resume이 아니라 dock을 다시 받음 (Pi는 wait 뒤 resume이면 순찰로 돌아감)
    state(t, "A", 12, role="A"); state(t, "A", 11, role="A")
    assert t.tick() == [("B", {"cmd": "dock"})]

    # 3) 복귀: 확인 지점(A 13, 서쪽)에서 배터리 BATTERY_RETURN 이하면 dock + 도크 길 잡음, 그동안 출발 안 함
    #    다음 마커 12를 예약하고, 12에서 도크 쪽(15)으로
    t = fresh(); f.roles.update({"A": "A"})
    state(t, "A", 14, role="A", battery=map_config.BATTERY_RETURN)
    out = state(t, "A", 13, role="A", battery=map_config.BATTERY_RETURN)
    assert out == [("A", {"cmd": "dock"})] and t.lanes[DOCK_LANE] == "A" and not t.can_depart()
    assert t.reserved[12]["robot"] == "A"
    state(t, "A", 12, role="A", status="dock"); assert t.reserved[15]["robot"] == "A" and not t.can_depart()
    state(t, "A", 15, role="A", status="dock"); assert not t.can_depart()   # 15: 사각형으로 들어가는 중
    now[0] += START_GRACE_S
    state(t, "A", 15, role="A", status="idle"); assert t.can_depart() and "A" not in t.intent   # 줄에 섬
    # 12에 와서야 배터리가 낮아도 거기선 정하지 않음 (확인은 13에서만): 한 바퀴 더
    t = fresh(); f.roles.update({"A": "A"})
    state(t, "A", 14, role="A", battery=80); state(t, "A", 13, role="A", battery=80)
    assert state(t, "A", 12, role="A", battery=10) == [] and t.kind("A") == "patrol"
    # 확인 지점(도크 길 밖)에서 잡은 도크 길은 7 · 12를 지나도 안 풀림 → 그사이 출발 안 함
    t = fresh(); f.roles.update({"B": "B"})
    state(t, "B", 9, role="B", battery=10); state(t, "B", 8, role="B", battery=10)
    state(t, "B", 7, role="B", status="dock"); assert not t.can_depart()
    state(t, "B", 12, role="B", status="dock"); state(t, "B", 15, role="B", status="dock"); assert not t.can_depart()
    now[0] += START_GRACE_S
    state(t, "B", 15, role="B", status="idle"); assert t.can_depart()
    # B는 8을 서쪽(9 → 8)으로 올 때만 확인. 동쪽(7 → 8)은 아님
    t = fresh(); f.roles.update({"B": "B"})
    state(t, "B", 7, role="B", battery=10)
    assert state(t, "B", 8, role="B", battery=10) == []
    state(t, "B", 9, role="B", battery=10)
    assert state(t, "B", 8, role="B", battery=10) == [("B", {"cmd": "dock"})] and t.next_marker("B") == 7
    # 도크 길을 다른 로봇이 쓰는 중이면 한 바퀴 더 돌지 않고 확인 지점에서 wait, 길이 비면 dock (12/03 시뮬레이션)
    t = fresh(); f.roles.update({"A": "A", "B": "C"})
    t.lanes[DOCK_LANE] = "C"
    state(t, "A", 14, role="A", battery=10)
    assert state(t, "A", 13, role="A", battery=10) == [("A", {"cmd": "wait"})] and t.kind("A") == "dock"
    assert t.waiting == {"A": 12} and 12 not in t.reserved and t.lanes[DOCK_LANE] == "C"
    assert t.tick() == []                                           # 길이 아직 C
    t.reserved[12] = {"robot": "C", "at": now[0], "from": 15}       # 나가는 C가 12를 예약해도 A가 끼어들지 않음
    assert t._plan("A") == [("A", {"cmd": "wait"})] and t.reserved[12]["robot"] == "C"
    del t.lanes[DOCK_LANE]; del t.reserved[12]
    assert t.tick() == [("A", {"cmd": "dock"})] and t.lanes[DOCK_LANE] == "A" and t.reserved[12]["robot"] == "A"
    assert not t.can_depart()
    # B도 같음: 8에서 기다림 (7까지 가서 서면 15에서 나가는 B 코스 로봇과 7 · 12에서 엇갈림)
    t = fresh(); f.roles.update({"B": "B"})
    t.lanes[DOCK_LANE] = "C"
    state(t, "B", 9, role="B", battery=10)
    assert state(t, "B", 8, role="B", battery=10) == [("B", {"cmd": "wait"})] and t.waiting == {"B": 7}
    del t.lanes[DOCK_LANE]
    assert t.tick() == [("B", {"cmd": "dock"})] and t.lanes[DOCK_LANE] == "B"

    # 4) 출발: 도크 길을 잡고 12를 예약. 출발한 로봇이 12를 지나 고리로 나가면 길이 풀림
    t = fresh(); f.roles.update({"A": "A"})
    assert t.departed("A") == [] and not t.can_depart() and t.reserved[12]["robot"] == "A"
    t.note_command("A", protocol.command("patrol", role="A"), own=True)
    state(t, "A", 15, role="A"); state(t, "A", 12, role="A"); assert not t.can_depart()
    state(t, "A", 11, role="A"); assert t.can_depart()

    # 5) 다른 곳(관리자)이 명령을 보내면 기다림을 지움
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); state(t, "A", 13, role="A")
    state(t, "B", 15, role="B", status="idle"); t.departed("B")
    assert "B" in t.waiting
    t.note_command("B", protocol.command("stop"))
    assert "B" not in t.waiting and t.tick() == []

    # 6) 도크로 가다 Pi가 idle(정지 이유 없음)을 보내면 = 도착 · 다시 켜짐 → 가는 중 기록을 지움. hold=wait이면 그대로
    #    단 명령을 보내고 START_GRACE_S 안의 idle은 보드가 F에 ok 하기 전이라 지우지 않음 (#49)
    t = fresh(); f.roles.update({"A": "A"})
    t.note_command("A", protocol.command("dock"))
    f.update_state("A", {"marker": None, "status": "idle", "hold": None, "battery": 70}); t.on_state("A")
    assert t.busy() == {"A"}                                   # ack 기다리는 중
    now[0] += START_GRACE_S
    f.update_state("A", {"marker": None, "status": "idle", "hold": "wait", "battery": 70}); t.on_state("A")
    assert t.busy() == {"A"}
    f.update_state("A", {"marker": None, "status": "idle", "hold": None, "battery": 70}); t.on_state("A")
    assert t.busy() == set()
    # 13에서 dock 직후 ack 기다리는 idle이 와도 12에서 15를 예약하고, 사각형 줄에 서면 도크 길이 풀림
    t = fresh(); f.roles.update({"A": "A"})
    state(t, "A", 14, role="A", battery=10)
    assert state(t, "A", 13, role="A", battery=10) == [("A", {"cmd": "dock"})]
    now[0] += 1
    state(t, "A", 13, role="A", battery=10, status="idle")
    assert t.kind("A") == "dock"
    state(t, "A", 12, role="A", battery=10, status="dock"); assert t.reserved[15]["robot"] == "A"
    state(t, "A", 15, role="A", battery=10, status="dock"); assert not t.can_depart()
    now[0] += START_GRACE_S
    state(t, "A", 15, role="A", battery=10, status="idle"); assert t.can_depart() and "A" not in t.intent

    # 7) 출발하려던 로봇이 도크에서 멈추면(hold) 도크 길을 풂
    t = fresh(); f.roles.update({"A": "A"})
    f.update_state("A", {"marker": 15, "status": "idle", "hold": None, "battery": 90}); t.on_state("A")
    t.departed("A"); assert not t.can_depart()
    f.update_state("A", {"marker": 15, "status": "idle", "hold": "line", "battery": 90}); t.on_state("A")
    assert t.can_depart()

    # 7-1) 줄에서 나가다 출입구(15)에서 선을 놓쳐 섬(dock_phase out): 길을 풀지 않고, 다음 로봇도 안 내보냄
    t = fresh(); f.roles.update({"A": "A"})
    f.update_state("A", {"marker": None, "status": "idle", "hold": None, "battery": 90}); t.on_state("A")
    t.departed("A")
    f.update_state("A", {"marker": 15, "status": "idle", "hold": "line", "battery": 90, "dock_phase": "out"}); t.on_state("A")
    assert not t.can_depart() and t.lanes[DOCK_LANE] == "A"
    t.lanes.clear(); assert not t.can_depart()                 # 길 기록이 없어도 출입구에 선 로봇이 있으면 안 됨

    # 8) 연결 끊김 (#39): 끊긴 로봇의 지금 마커 · 다음 마커는 막힘, 끊긴 동안 보낸 명령으로 예약을 지우지 않음
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); state(t, "A", 13, role="A")             # A: 13, 다음 12 예약
    now[0] += 20                                                         # A 끊김 (state 없음)
    state(t, "B", 15, role="B", status="idle")
    assert t.departed("B") == [("B", {"cmd": "wait"})]                   # 12는 A가 가서 설 곳
    t.note_command("A", protocol.command("stop"))
    assert t.reserved[12]["robot"] == "A" and t.tick() == []
    # A가 12에서 서서(hold server) 다시 붙음 → 위치만 잡고 출발은 rejoin. 11이 비었으니 예약하고 resume
    f.update_state("A", {"marker": 12, "status": "idle", "battery": 80, "hold": "server", "role": "A"})
    assert t.on_state("A") == [] and t.cur["A"] == 12 and 12 not in t.reserved
    assert t.rejoin("A") == [("A", {"cmd": "resume"})] and t.reserved[11]["robot"] == "A"
    # 마커 사이에서 섬(Pi 20초 안전장치, 마커 그대로 13): 다음 마커 12 예약을 지우지 않아 다른 로봇이 못 들어감
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "A", 14, role="A"); state(t, "A", 13, role="A")
    f.update_state("A", {"marker": 13, "status": "idle", "battery": 80, "hold": "server", "role": "A"})
    assert t.on_state("A") == [] and t.reserved[12]["robot"] == "A"
    state(t, "B", 15, role="B", status="idle"); assert t.departed("B") == [("B", {"cmd": "wait"})]
    assert t.rejoin("A") == [("A", {"cmd": "resume"})] and t.reserved[12]["robot"] == "A"
    # 다음 마커에 다른 로봇이 있으면 안 보냄
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    state(t, "B", 12, role="B"); state(t, "B", 11, role="B")
    f.update_state("A", {"marker": 12, "status": "idle", "battery": 80, "hold": "server", "role": "A"})
    t.on_state("A"); t.prev["A"] = 13
    assert t.rejoin("A") == []
    # 서버를 다시 켜 지난 마커를 모름: 이웃이 모두 비었을 때만 (B 6은 길이 여럿)
    t = fresh(); f.roles.update({"B": "B"})
    f.update_state("B", {"marker": 6, "status": "idle", "battery": 80, "hold": "server", "role": "B"})
    t.on_state("B")
    assert t.next_marker("B") is None and t.rejoin("B") == [("B", {"cmd": "resume"})]
    f.update_state("C", {"marker": 7, "status": "patrol", "battery": 80, "hold": None}); t.on_state("C")
    t = fresh(); f.roles.update({"B": "B"})
    f.update_state("C", {"marker": 7, "status": "patrol", "battery": 80, "hold": None}); t.on_state("C")
    f.update_state("B", {"marker": 6, "status": "idle", "battery": 80, "hold": "server", "role": "B"}); t.on_state("B")
    assert t.rejoin("B") == []

    # 도크에서 전원을 끈 로봇(15 줄, 끊김)은 15를 막지 않음 (#50)
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    f.update_state("B", {"marker": 15, "status": "idle", "battery": 90, "hold": None}); t.on_state("B")
    now[0] += 20
    state(t, "A", 14, role="A", battery=10)
    assert state(t, "A", 13, role="A", battery=10) == [("A", {"cmd": "dock"})]
    assert state(t, "A", 12, role="A", battery=10, status="dock") == [] and t.reserved[15]["robot"] == "A"
    # 서버 재시작 뒤 두 대 rejoin: 지난 마커를 모르는 B(6)가 이웃 2 · 5 · 7을 예약 → 2로 가려던 A(1)는 기다림 (#50)
    t = fresh(); f.roles.update({"A": "A", "B": "B"})
    f.update_state("B", {"marker": 6, "status": "idle", "battery": 80, "hold": "server", "role": "B"}); t.on_state("B")
    f.update_state("A", {"marker": 1, "status": "idle", "battery": 80, "hold": "server", "role": "A"}); t.on_state("A")
    assert t.next_marker("B") is None and t.next_marker("A") == 2
    assert t.rejoin("B") == [("B", {"cmd": "resume"})] and {2, 5, 7} <= set(t.reserved)
    assert t.rejoin("A") == []
    state(t, "B", 7, role="B")                                           # B가 7을 찍으면 2 · 5 예약이 풀림
    assert t.rejoin("A") == [("A", {"cmd": "resume"})]
    # 확인 지점(A 13, 서쪽)에서 hold server로 섰다가 붙으면 배터리를 보고 dock (#50)
    t = fresh(); f.roles.update({"A": "A"})
    state(t, "A", 14, role="A", battery=80); state(t, "A", 13, role="A", battery=80)
    f.update_state("A", {"marker": 13, "status": "idle", "battery": 10, "hold": "server", "role": "A"}); t.on_state("A")
    assert t.rejoin("A") == [("A", {"cmd": "dock"})] and t.lanes[DOCK_LANE] == "A"

    # 9) 설정을 바꾸면 그대로 따름: 배터리 먼저로 바꾸면 순찰 중이어도 배터리 낮은 쪽이 먼저
    saved = map_config.TIE_BREAK
    map_config.TIE_BREAK = ("battery", "name")
    t = fresh()
    f.update_state("A", {"battery": 30}); f.update_state("B", {"battery": 90})
    assert t.rank("A") < t.rank("B")
    map_config.TIE_BREAK = saved
    # 대피 시작 · 끝(reset): 충전 복귀(dock)와 출동(go) 목적은 남고, 다시 출발할 때 같은 명령(go는 목표 포함)으로 보냄
    t = fresh(); f.roles.update({"A": "A", "B": "B", "C": "A"})
    state(t, "A", 14, role="A", status="go"); state(t, "A", 13, role="A", status="go")
    t.note_command("A", protocol.command("go", zone=5), own=False)
    state(t, "B", 9, role="B", status="dock"); state(t, "B", 8, role="B", status="dock")
    t.note_command("B", protocol.command("dock"), own=False)
    state(t, "C", 2, role="A"); state(t, "C", 3, role="A")
    t.reset()
    assert t.kind("A") == "go" and t.kind("B") == "dock" and t.kind("C") == "patrol", t.intent
    assert t._release_cmd("A") == {"cmd": "go", "zone": 5} and t._release_cmd("B") == {"cmd": "dock"}
    assert t._release_cmd("C") == {"cmd": "resume"}
    assert t.busy() == {"A", "B"}                       # 자동 출발 대상에서도 계속 빠짐
    # 10) 강제 출발 (주행 테스트): C가 15 → 12 길에 있어도 B는 wait 없이 나감. 다른 로봇은 B를 피함.
    #     사람이 다른 명령을 보내면 다시 교통 정리를 받음. forget은 그 로봇 기억을 다 지움
    t = fresh(); f.roles.update({"A": "C", "B": "B"})
    state(t, "C", 15, role="A", status="idle"); t.departed("C")
    assert t.lanes[DOCK_LANE] == "C" and t.reserved[12]["robot"] == "C"
    f.update_state("B", {"marker": 15, "status": "idle", "battery": 80, "hold": None})
    t.note_command("B", protocol.command("patrol", role="B"), own=True)
    assert t.force("B", at_dock=True) == [] and t.lanes[DOCK_LANE] == "B" and t.reserved[12]["robot"] == "B"
    assert state(t, "B", 12, role="B") == [] and "B" not in t.waiting
    state(t, "A", 13, role="A")                                          # 12로 가려는 A는 B를 피함
    t.prev["A"] = 14
    assert t._plan("A") == [("A", {"cmd": "wait"})]
    t.note_command("B", protocol.command("stop"))
    assert "B" not in t.free
    t.forget("B")
    assert "B" not in t.cur and DOCK_LANE not in t.lanes and all(r["robot"] != "B" for r in t.reserved.values())
    print("traffic ok: 우선순위", map_config.PRIORITY, "· 동시", map_config.TIE_WINDOW_S, "초 · 한 줄 길", map_config.SINGLE_LANES)
