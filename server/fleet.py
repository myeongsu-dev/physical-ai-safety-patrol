"""로봇 상태와 순찰 역할(A/B) 부여 (서버가 관리)

서버가 메카독마다 순찰 역할(A: 바깥 큰 고리, B: 안쪽 길 포함 고리)을 정해 주며 출발시킨다.
출발은 서버 자동: 빈 역할이 있으면 도크 줄 맨 앞 로봇을 내보낸다 (auto_assign(auto=True)).
도크는 15(출입구) 아래 사각형 선이고 로봇은 그 위에 줄지어 선다. 뒤 로봇은 앞 로봇을 지나갈 수 없으니
줄 맨 앞만 나갈 수 있다. 줄 순서는 Pi가 state에 실어 보내는 dock_phase로 센다: "in"(15에서 사각형으로 들어감)이면
줄 맨 뒤, "out"(줄에서 나감)이면 줄에서 뺀다. 서버를 켤 때 이미 서 있는 로봇의 순서는 .env DOCK_ORDER(맨 앞부터, 예 A,B,C,D),
없으면 이름 순.
순찰 시작 · 충전 뒤 모두 같다. 서버는 짐작하지 않고 Pi가 state에 실어 보내는 hold(정지 이유)를 본다.
hold가 있으면(관리자 stop, 선 놓침, 보드 끊김 ...) 사람이 patrol · resume을 직접 보내기 전까지 내보내지 않는다.
state에 hold 칸이 아예 없는 Pi(예전 버전)도 정지 이유를 알 수 없으니 내보내지 않는다.
로봇 이름(A~D, ROBOT_ID)과 역할은 별개다. 역할별 마커 순서는 server/map_config.py.
셀프 체크: python -m server.fleet

TODO: 상태(대기·순찰·막힘 정지·출동·대피 안내·복귀) 바꾸기, 지난 마커 수로 구역 계산
"""
import os
import time

from common import protocol  # 메시지 이름·형식은 여기서만 가져온다
from server import map_config, route

# 연결 끊김 (#39): 로봇은 서버 신호(ALIVE_TOPIC, 1초마다)가 ROBOT_LOST_S 안 오면 다음 마커까지 가서 멈춘다 (hold "server").
# 서버는 그보다 늦은 ONLINE_SEC에 끊김으로 본다. 서버가 막을 때 로봇은 이미 서 있게, 로봇이 항상 먼저.
# CALL_HUMAN_SEC 넘게 끊기면 스스로 복구가 안 되는 상황으로 보고 관리자 화면에 사람 호출 경보.
ALIVE_TOPIC = getattr(protocol, "ALIVE_TOPIC", protocol.ROOT + "/server/alive")
ROBOT_LOST_S = 5        # 로봇 쪽 (edge · 가짜 로봇). 서버는 쓰지 않고 맞춰 두기만 함
ONLINE_SEC = 7          # 이 시간 안에 state가 온 로봇만 연결된 것으로 봄 (ROBOT_LOST_S보다 길게)
CALL_HUMAN_SEC = 30     # 이만큼 넘게 끊기면 사람 호출, 다시 붙어도 자동으로 출발시키지 않음
STOPPED = ("wait", "server")   # 서버가 세운 것 (교통 정리 wait, 연결 끊김 server). 역할은 그대로
ON_DUTY = ("patrol",)   # 이 상태면 이미 역할을 맡아 순찰 중
START_GRACE_S = 15      # patrol을 보낸 뒤 이 시간 동안은 순찰 중으로 친다 (보드 응답 기다리는 동안 또 보내지 않게)


class Fleet:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.robots = {}    # 로봇 이름 → 마지막 state + seen(받은 시각)
        self.roles = {}     # 역할 → 로봇 이름 (서버가 정한 것)
        self.started = {}   # 로봇 → patrol을 보낸 시각
        self.heading = {}   # 로봇 → 보는 방향(N·E·S·W). 마커가 바뀔 때 지난 마커 → 새 마커 방향으로 추정
        self.saw_marker = set()   # 마커를 한 번이라도 보고한 로봇
        self.dock_queue = []      # 도크 사각형에 들어온 순서 (맨 앞부터). 처음 서 있던 로봇은 DOCK_ORDER로
        self.dock_order0 = [n.strip() for n in os.getenv("DOCK_ORDER", "").split(",") if n.strip()]

    # ---------- 상태 받기 ----------
    def update_state(self, robot, msg):
        """potent/{robot}/state 를 받을 때마다 호출."""
        prev = self.robots.get(robot, {}).get("marker")
        new = msg.get("marker")
        if prev in map_config.MARKERS and new in map_config.MARKERS and prev != new:
            self.heading[robot] = route.compass(prev, new)
        if new in map_config.MARKERS:
            if new == map_config.DOCK_MARKER:
                self.saw_marker.discard(robot)        # 마지막이 도크 출입구면 Pi를 다시 켜 None이어도 도크로 봄
            else:
                self.saw_marker.add(robot)
        phase, old_phase = msg.get("dock_phase"), self.robots.get(robot, {}).get("dock_phase")
        if phase in ("in", "out") and phase != old_phase and robot in self.dock_queue:
            self.dock_queue.remove(robot)
        if phase == "in" and old_phase != "in":
            self.dock_queue.append(robot)                  # 사각형에 들어옴: 줄 맨 뒤
        self.robots[robot] = {**msg, "seen": self.clock()}
        role = msg.get("role")        # 서버를 다시 켰을 때: 순찰 중인 로봇이 알려 주는 역할로 복구
        # 끊겨서 선 로봇, 현장에 서 있는 로봇(대피 안내 · 정지 등)도 역할을 맡은 채. 충전 복귀(dock) 중이면 아님 (on_duty와 같은 기준)
        # (서버를 다시 켰을 때 stop으로 선 로봇의 역할을 비었다고 봐 도크 로봇이 같은 코스로 나감: 12/03 재시작 시뮬레이션)
        out = msg.get("status") in ON_DUTY or msg.get("hold") in STOPPED \
            or (self.in_field(robot) and msg.get("status") != "dock")
        if role in protocol.ROLES and out and role not in self.roles:
            self.roles[role] = robot

    def online(self, robot):
        r = self.robots.get(robot)
        return bool(r) and self.clock() - r["seen"] <= ONLINE_SEC

    def on_duty(self, robot):
        """순찰 중이거나 방금 출발시킨 로봇"""
        if not self.online(robot):
            return False
        status = self.robots[robot].get("status")
        waiting = status == "idle" and self.clock() - self.started.get(robot, -1e9) < START_GRACE_S
        held = status == "idle" and self.robots[robot].get("hold") in STOPPED   # 서버가 세운 것 · 연결이 끊겨 선 것
        # 현장에 나가 있는 로봇(대피 안내 · 막힘 · 정지 · 기다림 · 출동)은 역할을 계속 가짐. 충전 복귀(dock) 중이면 놓음
        # (12/03 검수 ③: 일시 정지한 로봇의 역할을 비었다고 봐 도크 로봇이 같은 코스로 나감)
        field = self.in_field(robot) and status != "dock"
        return status in ON_DUTY or waiting or held or field   # Pi는 보드가 F에 답하기 전까지 idle로 보낸다

    def at_dock(self, robot):
        """도크에 있다고 볼 수 있나. 켜고 아직 마커를 못 읽었으면(None, 한 번도 본 적 없음) 도크로 본다
        (서버와 Pi를 같이 켤 때는 로봇을 도크에 둔다). 순찰 중 Pi만 다시 켜져 None이면 도크가 아님."""
        s = self.robots[robot]
        phase, marker = s.get("dock_phase"), s.get("marker")
        if phase == "queue":
            return True
        if phase in ("in", "out"):
            return False                                   # 도크 사각형을 걷는 중
        if marker not in map_config.MARKERS:       # 아직 못 읽음 · 지도에 없는 마커(잘못 읽음)
            return robot not in self.saw_marker
        return marker == map_config.DOCK_MARKER

    def dock_line(self):
        """도크에 선 로봇을 줄 맨 앞부터. 들어온 순서, 그다음 처음부터 서 있던 로봇(DOCK_ORDER, 이름 순).
        연결이 끊긴 로봇도 마지막으로 도크에 서 있었으면 자리를 지킴: 몸은 그 자리에 있으니 뒤 로봇이 나갈 수 없음
        (12/03 검수 ⑭: 끊긴 맨 앞 로봇을 빼고 세어 뒤 로봇이 나가 부딪힐 수 있었음). 출발은 auto_assign · depart가 연결된
        로봇만 하므로, 끊긴 로봇이 맨 앞이면 아무도 안 나감 (다시 붙거나 사람이 옮길 때까지)"""
        here = [n for n in self.robots if self.robots[n].get("status") in ("idle", "dock") and self.at_dock(n)]

        def key(n):
            if n in self.dock_queue:
                return (1, self.dock_queue.index(n), n)
            return (0, self.dock_order0.index(n) if n in self.dock_order0 else len(self.dock_order0), n)
        return sorted(here, key=key)

    def in_field(self, robot):
        """현장에 나가 있나 (도크에서 쉬는 중이 아님)"""
        s = self.robots.get(robot)
        return bool(s) and not (s.get("status") in ("idle", "dock") and self.at_dock(robot))

    def lost(self, robot):
        """현장에 나가 있다가 연결이 끊긴 로봇. 역할을 비우지 않고 위치를 막아 둔다"""
        return robot in self.robots and not self.online(robot) and self.in_field(robot)

    def role_of(self, robot):
        return next((role for role, name in self.roles.items() if name == robot), None)

    # ---------- 역할 부여 ----------
    def assign(self, robot, role, force=False):
        """역할을 정해 출발시킨다. 보낼 (토픽, 메시지) 목록을 돌려준다.
        force: 그 역할을 다른 로봇이 순찰 중이어도 가져옴 (주행 테스트의 강제 출발)"""
        if role not in protocol.ROLES:
            raise ValueError("모르는 역할: " + str(role))
        if not self.online(robot):
            raise ValueError(f"{robot} 로봇이 연결돼 있지 않음")
        holder = self.roles.get(role)
        if not force and holder and holder != robot and self.online(holder) \
                and self.robots[holder].get("status") in ON_DUTY:
            raise ValueError(f"역할 {role}은 {holder}가 순찰 중")
        old = self.role_of(robot)
        if old and old != role:
            del self.roles[old]
        self.roles[role] = robot
        self.started[robot] = self.clock()
        return [(protocol.topic(robot, "cmd"), protocol.command("patrol", role=role))]

    def set_dock_order(self, order):
        """도크 줄 순서를 맨 앞부터 다시 정함 (서버를 다시 켜지 않고). 줄에 없는 로봇은 무시, 목록에 없는 로봇은 뒤로"""
        self.dock_order0 = list(order)
        self.dock_queue = []

    def forget(self, robot):
        """서버가 이 로봇에 대해 기억하는 역할 · 출발 시각 · 방향 · 마커 본 적을 지움 (마지막 state는 남김)"""
        old = self.role_of(robot)
        if old:
            del self.roles[old]
        self.started.pop(robot, None)
        self.heading.pop(robot, None)
        self.saw_marker.discard(robot)

    def battery(self, robot):
        """로봇이 보낸 배터리(%). 숫자가 아니면(None · 문자열 · bool) None (출발 · 비교 대상에서 뺌)"""
        b = self.robots.get(robot, {}).get("battery")
        return b if type(b) in (int, float) else None

    def auto_assign(self, auto=False, exclude=(), limit=None):
        """비어 있는 역할을 쉬는 로봇에게 나눠 주고 출발시킨다. 배터리가 많은 로봇부터 A, B 순서로.
        둘 다 hold(정지 이유)가 없는 로봇만. hold는 patrol · resume을 직접 보내야 풀린다 (POST /robots/…)
        auto=False (POST /fleet/start): 연결된 로봇 중 배터리가 BATTERY_RETURN 초과면 내보냄
        auto=True (서버가 1초마다): 도크 줄 맨 앞 로봇만, 쉬고(idle · dock) 배터리 BATTERY_START 이상일 때.
            맨 앞이 안 되면(배터리 · hold) 아무도 안 내보냄 (뒤 로봇은 앞을 지나갈 수 없음)
        exclude: 내보내면 안 되는 로봇 (도크 · 출동 지점으로 가는 중), limit: 한 번에 내보낼 최대 대수 (도크 길은 한 대씩이라 1)"""
        busy = {name for name in self.roles.values() if self.on_duty(name) or self.lost(name)}   # 끊긴 로봇 역할도 안 비움
        free_roles = [r for r in protocol.ROLES if self.roles.get(r) not in busy]
        if not free_roles:
            return []

        def ready(n):
            s = self.robots[n]
            if not self.online(n) or n in busy or n in exclude:
                return False
            if "hold" not in s or s["hold"] is not None:   # 정지 이유가 있거나 알 수 없음
                return False
            b = self.battery(n)
            if b is None:          # 배터리를 모르는 로봇은 내보내지 않음 (12/03 검수: None 하나로 /fleet/start 500)
                return False
            if auto:
                return (s.get("status") in ("idle", "dock") and self.at_dock(n)
                        and b >= map_config.BATTERY_START)
            return b > map_config.BATTERY_RETURN
        if auto:
            line = self.dock_line()
            ready = line[:1] if line and ready(line[0]) else []
        else:
            ready = sorted(filter(ready, self.robots), key=lambda n: (-self.battery(n), n))
        out = []
        for role, robot in list(zip(free_roles, ready))[:limit]:
            out += self.assign(robot, role)
        return out


if __name__ == "__main__":
    now = [1000.0]
    f = Fleet(clock=lambda: now[0])
    f.update_state("A", {"status": "idle", "battery": 60, "marker": 15, "hold": None})
    f.update_state("B", {"status": "idle", "battery": 90, "marker": 15, "hold": None})
    f.update_state("C", {"status": "idle", "battery": 20, "marker": 15})   # 배터리 부족 → 제외
    sent = f.auto_assign()
    assert sent == [("potent/B/cmd", {"cmd": "patrol", "role": "A"}),
                    ("potent/A/cmd", {"cmd": "patrol", "role": "B"})], sent
    assert f.roles == {"A": "B", "B": "A"}
    # 둘 다 순찰 중이면 다시 불러도 아무것도 안 보냄
    f.update_state("B", {"status": "patrol", "battery": 88, "role": "A"})
    f.update_state("A", {"status": "patrol", "battery": 58, "role": "B"})
    assert f.auto_assign() == []
    # 순찰 중인 역할은 다른 로봇에게 직접 줄 수 없음
    f.update_state("C", {"status": "idle", "battery": 95, "hold": None})
    try:
        f.assign("C", "A"); raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass
    # A 역할 로봇(B)이 충전하러 들어가면(=순찰 아님) 대기 중인 C가 A를 이어받음
    f.update_state("B", {"status": "dock", "battery": 24, "role": "A"})
    assert f.auto_assign() == [("potent/C/cmd", {"cmd": "patrol", "role": "A"})]
    # 연결이 끊긴(5초 넘게 조용한) 로봇은 출발 대상 아님
    now[0] += 10
    f.update_state("D", {"status": "idle", "battery": 99, "hold": None})
    try:
        f.assign("A", "B"); raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass
    # 서버를 다시 켜도 순찰 중인 로봇의 state로 역할을 복구
    g = Fleet(clock=lambda: now[0])
    g.update_state("D", {"status": "patrol", "battery": 70, "role": "B"})
    assert g.roles == {"B": "D"}
    # 서버 자동 출발: 도크 줄 맨 앞 한 대만 (줄 순서: 처음 서 있던 로봇은 이름 순)
    h = Fleet(clock=lambda: now[0])
    h.update_state("A", {"status": "idle", "battery": 70, "marker": 15, "hold": None})
    h.update_state("B", {"status": "idle", "battery": 95, "marker": 15, "hold": None})
    h.update_state("C", {"status": "idle", "battery": 99, "marker": 6, "hold": None})    # 길 중간에서 멈춤 → 제외
    h.update_state("D", {"status": "idle", "battery": 40, "marker": 15, "hold": None})   # 충전 덜 됨 → 제외
    assert h.dock_line() == ["A", "B", "D"]
    # 맨 앞 A가 연결이 끊겨도 자리를 지킴 → 뒤 B를 내보내지 않음. 다시 붙으면 A부터
    t0 = now[0]; now[0] += ONLINE_SEC + 1
    for n in ("B", "D"):
        h.update_state(n, {"status": "idle", "battery": h.robots[n]["battery"], "marker": 15, "hold": None})
    assert not h.online("A") and h.dock_line() == ["A", "B", "D"] and h.auto_assign(auto=True) == []
    now[0] = t0
    assert h.auto_assign(auto=True) == [("potent/A/cmd", {"cmd": "patrol", "role": "A"})]
    # 보드 응답을 기다리는 동안(아직 idle) 1초 뒤 다시 불러도 또 보내지 않음
    now[0] += 1
    assert h.auto_assign(auto=True) == []
    # START_GRACE_S가 지나도 순찰로 안 바뀌면 그 역할은 비었다고 보고 다시 고름
    now[0] += START_GRACE_S
    for n, b in (("A", 70), ("B", 95), ("C", 99), ("D", 40)):
        h.update_state(n, {"status": "idle", "battery": b, "marker": 15 if n != "C" else 6, "hold": None})
    assert len(h.auto_assign(auto=True)) == 1
    # 내보내면 안 되는 로봇은 빼고
    now[0] += START_GRACE_S
    h.update_state("A", {"status": "idle", "battery": 70, "marker": 15, "hold": None})
    h.update_state("B", {"status": "patrol", "battery": 95, "marker": 3, "role": "A"})
    h.update_state("D", {"status": "idle", "battery": 80, "marker": 15, "hold": None})
    assert h.auto_assign(auto=True, exclude={"A"}) == []      # 맨 앞이 못 나가면 뒤(D)도 못 나감
    assert [t for t, _ in h.auto_assign(auto=True, exclude={"D"})] == ["potent/A/cmd"]
    # 정지 이유(hold)가 있거나 hold 칸이 없는 로봇(예전 Pi)은 안 내보냄
    k = Fleet(clock=lambda: now[0])
    k.update_state("A", {"status": "idle", "battery": 99, "marker": 15, "hold": "line"})   # 도크 나가자마자 선 놓침
    k.update_state("B", {"status": "idle", "battery": 98, "marker": 15})                  # hold 칸 없음
    k.update_state("C", {"status": "idle", "battery": 97, "marker": 15, "hold": "no_ack"}) # 보드가 답 안 함
    assert k.auto_assign(auto=True) == [] and k.auto_assign() == []   # 맨 앞 A가 hold라 뒤도 안 나감
    k.update_state("A", {"status": "idle", "battery": 99, "marker": 15, "hold": None})    # 사람이 확인하고 풂
    assert k.auto_assign(auto=True)[0] == ("potent/A/cmd", {"cmd": "patrol", "role": "A"})
    # 줄 순서: 들어온(dock_phase in) 순서대로 맨 뒤에 붙음. 처음부터 서 있던 로봇(B, C)이 앞
    assert k.dock_line()[0] == "A"                       # 방금 내보낸 A는 걸음을 떼기 전까지 줄 맨 앞
    k.update_state("A", {"status": "patrol", "battery": 99, "marker": None, "hold": None, "dock_phase": "out", "role": "A"})
    k.update_state("B", {"status": "idle", "battery": 98, "marker": 15, "hold": None})
    k.update_state("C", {"status": "idle", "battery": 97, "marker": 15, "hold": None})
    k.update_state("D", {"status": "dock", "battery": 30, "marker": 15, "hold": None, "dock_phase": "in"})
    assert not k.at_dock("D") and k.dock_line() == ["B", "C"]
    k.update_state("D", {"status": "idle", "battery": 30, "marker": 15, "hold": None, "dock_phase": "queue"})
    assert k.dock_line() == ["B", "C", "D"]
    assert k.auto_assign(auto=True) == [("potent/B/cmd", {"cmd": "patrol", "role": "B"})]
    k.update_state("B", {"status": "patrol", "battery": 98, "marker": None, "hold": None, "dock_phase": "out", "role": "B"})
    assert k.dock_line() == ["C", "D"]
    # 처음 켜서 마커를 아직 못 읽음(None) → 도크로 봄. 마커를 본 적 있는 로봇이 None이면(Pi만 재부팅) 아님
    j = Fleet(clock=lambda: now[0])
    j.update_state("A", {"status": "idle", "battery": 90, "marker": None, "hold": None})
    assert j.at_dock("A") and len(j.auto_assign(auto=True)) == 1
    j.update_state("B", {"status": "patrol", "battery": 90, "marker": 6, "hold": None})
    j.update_state("B", {"status": "idle", "battery": 90, "marker": None, "hold": None})
    assert not j.at_dock("B") and j.auto_assign(auto=True) == []
    j.update_state("C", {"status": "idle", "battery": 90, "marker": 17, "hold": None})   # 지도에 없는 마커 = 못 읽음
    assert j.at_dock("C")
    j.update_state("D", {"status": "idle", "battery": 90, "marker": 15, "hold": None})   # 15를 본 뒤 Pi 재시작 → 도크
    j.update_state("D", {"status": "idle", "battery": 90, "marker": None, "hold": None})
    assert j.at_dock("D")
    # 연결 끊김 (#39): 현장에서 끊긴 로봇의 역할은 비우지 않음. 도크에서 쉬다 끊긴 로봇은 상관없음
    m = Fleet(clock=lambda: now[0])
    m.update_state("A", {"status": "idle", "battery": 90, "marker": 15, "hold": None})
    assert m.auto_assign(auto=True, limit=1) == [("potent/A/cmd", {"cmd": "patrol", "role": "A"})]
    m.update_state("A", {"status": "patrol", "battery": 88, "marker": 11, "hold": None, "role": "A"})
    now[0] += ONLINE_SEC + 1
    m.update_state("C", {"status": "idle", "battery": 95, "marker": 15, "hold": None})
    assert m.lost("A") and not m.lost("C")
    assert m.auto_assign(auto=True) == [("potent/C/cmd", {"cmd": "patrol", "role": "B"})]   # A 역할은 그대로
    # 다시 붙어 hold server로 서 있어도 역할을 맡은 채 (서버가 resume할 때까지)
    m.update_state("A", {"status": "idle", "battery": 88, "marker": 10, "hold": "server", "role": "A"})
    assert m.on_duty("A") and m.role_of("A") == "A"
    # 서버를 다시 켰을 때 hold server로 선 로봇도 역할 복구
    n = Fleet(clock=lambda: now[0])
    n.update_state("B", {"status": "idle", "battery": 70, "marker": 7, "hold": "server", "role": "B"})
    assert n.roles == {"B": "B"}
    # 주행 테스트: 순찰 중인 역할도 force면 가져옴, 줄 순서를 다시 정함, 기억 지우기
    p = Fleet(clock=lambda: now[0])
    p.update_state("A", {"status": "patrol", "battery": 80, "marker": 3, "hold": None, "role": "A"})
    p.update_state("B", {"status": "idle", "battery": 80, "marker": 15, "hold": None})
    p.update_state("C", {"status": "idle", "battery": 80, "marker": 15, "hold": None})
    assert p.assign("B", "A", force=True) == [("potent/B/cmd", {"cmd": "patrol", "role": "A"})] and p.roles == {"A": "B"}
    p.set_dock_order(["C", "B"])
    assert p.dock_line() == ["C", "B"]
    p.forget("B")
    assert p.roles == {} and "B" not in p.started
    print("fleet ok: 역할", f.roles)
