"""지휘: 대피 안내 (충전 교대 · 출동 · 합류점 우선권은 아직)

대피 화살표: 불난 마커(여러 개 가능)를 빼고, 마커마다 가장 안전한 출구(EXITS)까지 경로를 구한다.
불 위치는 고정이 아니라 그때그때 받는다. 불 주변(FIRE_DANGER_HOPS 칸)은 위험 구역이라 지날 때마다
FIRE_DANGER_PENALTY만큼 먼 길로 치고, 위험 구역 안의 출구는 FIRE_EXIT_PENALTY를 더해 반대편 출구로 보낸다.
경로의 첫 걸음 방향(N·E·S·W)이 그 마커의 화살표다. 길이 끊긴 마커와 불난 마커는 x.
  - 대시보드: plan()을 그대로 받아 지도에 그린다 ({"marker", "dir", "exit", "path"})
  - 로봇: 지금 마커의 방향을 로봇이 보는 방향 기준으로 바꿔 guide(arrow=left·right·up·down·x)로 보낸다
길(연결) · 방향 · 거리는 route.py (map_config.ROUTES의 마커 순서와 MARKERS 좌표)에서 계산한다.
셀프 체크: python -m server.dispatch

TODO: 충전 교대(배터리 BATTERY_RETURN 이하면 대기 로봇에 구간 인계), 출동 로봇을 경로 거리로 고르기,
      우선순위 대피 안내 > 순찰, 합류점 우선권(map_config 보류 항목)
"""
import heapq
import math

from common import protocol  # noqa: F401  (메시지 이름·형식은 여기서만 가져온다)
from server import map_config, route

COMPASS = ("N", "E", "S", "W")
# 로봇 기준 화살표: 로봇이 보는 방향과 같으면 up, 시계 방향 90도면 right ...
RELATIVE = {0: "up", 1: "right", 2: "down", 3: "left"}
ROBOT_ARROWS = ("left", "right", "up", "down", "x")   # 펌웨어(firmware/dog/main.py ARROWS)가 아는 것. down = 뒤로 (dog-1.19.0부터)
# 꺾는 화살표 "먼저 간 쪽_다음 갈림길에서 꺾는 쪽" (로봇 기준, 예: up_right = 앞으로 가서 오른쪽). 펌웨어 dog-1.23.0부터
TURN_ARROWS = tuple(a + "_" + b for a in ("up", "down") for b in ("left", "right")) +     tuple(a + "_" + b for a in ("left", "right") for b in ("up", "down"))
USE_TURN_ARROWS = True   # 꺾는 화살표를 아직 모르는 펌웨어(dog-1.23.0 전)면 False: 먼저 갈 쪽만 보냄
EXIT_DIR = {5: "W", 9: "E"}   # 12/04: 출구 마커에 서 있으면 비상구 쪽(맵 바깥) 화살표. 5 = 왼쪽 끝 비상구 1, 9 = 오른쪽 끝 비상구 2


# 길 · 방향 · 거리는 route.py와 같은 것을 쓴다 (서버 · Pi가 같은 계산)
edges, compass, _dist = route.edges, route.compass, route.dist


def fire_item(f):
    """불 하나: 마커(int)면 그대로, 두 마커 사이 길이면 작은 번호부터 (a, b). 잘못되면 ValueError"""
    nb = edges()
    if type(f) is int and f in map_config.MARKERS:
        return f
    if isinstance(f, (list, tuple)) and len(f) == 2 and all(type(x) is int for x in f) and f[1] in nb.get(f[0], ()):
        return tuple(sorted(f))
    raise ValueError("지도에 없는 마커나 길: " + repr(f))


def fire_parts(fire):
    """불: None · 마커 하나 · 목록(마커 또는 [a, b] 길) → (불난 마커 set, 막힌 길 set{frozenset})"""
    if fire is None:
        return set(), set()
    items = [fire] if isinstance(fire, int) or (isinstance(fire, tuple) and len(fire) == 2) else list(fire)
    markers, cut = set(), set()
    for f in items:
        f = fire_item(f)
        if isinstance(f, int):
            markers.add(f)
        else:
            cut.add(frozenset(f))
    return markers, cut


def danger_zone(fire):
    """위험 구역: 불난 마커에서 FIRE_DANGER_HOPS 칸 안, 불난 길은 양 끝 마커부터 (반 칸 거리라 1칸으로 셈).
    불난 마커는 뺌"""
    markers, cut = fire_parts(fire)
    nb = edges()
    hops = {m: 0 for m in markers}
    for c in cut:
        for m in c:
            hops.setdefault(m, 1)
    frontier = sorted(hops, key=hops.get)
    while frontier:
        m = frontier.pop(0)
        if hops[m] >= map_config.FIRE_DANGER_HOPS:
            continue
        for n in nb[m]:
            if n not in hops:
                hops[n] = hops[m] + 1
                frontier.append(n)
    return {m for m, h in hops.items() if h >= 1}


def plan(fire=None, exits=None):
    """마커마다 대피 방향. fire: 불난 마커 하나, 또는 마커 · [a, b](두 마커 사이 길) 목록 (모르면 None), exits: 출구 마커들 (기본 map_config.EXITS)
    돌려주는 것: [{"marker": 1, "dir": "S", "exit": 5, "path": [1, 5]}, ...] 마커 번호 순
    출구에 있으면 dir "here", 갈 수 없거나 불난 마커면 dir "x" · exit None · path []"""
    fires, cut = fire_parts(fire)
    danger = danger_zone(fire)
    exits = [e for e in (exits or map_config.EXITS) if e not in fires]
    nb = edges()

    def enter(m):   # 마커 m에 들어갈 때 더하는 값 (위험 구역)
        return map_config.FIRE_DANGER_PENALTY if m in danger else 0

    # 출구마다 거꾸로 최단 거리 (다익스트라). 사람은 n → m으로 걸으니 m에 들어가는 값을 더함
    # 출구 하나씩 따로 구해서, 위험 구역 출구의 값(FIRE_EXIT_PENALTY)이 다른 출구로 가는 길에 섞이지 않게 함
    best = {}                                   # 마커 → (값, 출구, 다음 마커 표)
    for e in exits:
        dist, nxt = {e: enter(e)}, {e: None}
        q = [(dist[e], e)]
        while q:
            d, m = heapq.heappop(q)
            if d > dist[m]:
                continue
            for n in nb[m]:
                if n in fires or frozenset((m, n)) in cut:    # 불난 마커 · 불난 길은 못 지나감
                    continue
                nd = d + _dist(m, n) + (enter(m) if m != e else 0)   # 출구에 들어가는 값은 시작값에 있음
                if nd < dist.get(n, math.inf):
                    dist[n], nxt[n] = nd, m
                    heapq.heappush(q, (nd, n))
        extra = map_config.FIRE_EXIT_PENALTY if e in danger else 0
        for m, d in dist.items():
            if m not in best or d + extra < best[m][0]:
                best[m] = (d + extra, e, nxt)
    out = []
    for m in sorted(map_config.MARKERS):
        if m in exits:                          # 출구에 서 있으면 거기서 나감
            out.append({"marker": m, "dir": "here", "exit": m, "path": [m]})
            continue
        if m in fires or m not in best:
            out.append({"marker": m, "dir": "x", "exit": None, "path": []})
            continue
        _, e, nxt = best[m]
        path = [m]
        while nxt[path[-1]] is not None:
            path.append(nxt[path[-1]])
        out.append({"marker": m, "dir": compass(m, path[1]), "exit": e, "path": path})
    return out


def robot_arrow(direction, heading, then=None):
    """지도 방향(N·E·S·W)을 로봇 화면 화살표로. 로봇이 보는 방향(heading)을 모르면 None (보내지 않음)
    then: 다음 마커에서 꺾어 갈 지도 방향. 먼저 간 쪽과 직각이면 꺾는 화살표(예: up_right)"""
    if direction in ("x", "here"):
        return "x"
    if heading not in COMPASS or direction not in COMPASS:
        return None
    rel = RELATIVE[(COMPASS.index(direction) - COMPASS.index(heading)) % 4]
    if rel not in ROBOT_ARROWS:
        return "x"   # 펌웨어가 모르는 화살표면 x (그 자리 대기)
    if USE_TURN_ARROWS and then in COMPASS and (COMPASS.index(then) - COMPASS.index(direction)) % 2:
        turn = rel + "_" + RELATIVE[(COMPASS.index(then) - COMPASS.index(heading)) % 4]
        if turn in TURN_ARROWS:
            return turn
    return rel


def evac_posts(arrows, fire, occupied=(), count=2, start=None):
    """대피 때 도크에서 걸어 나가 화살표를 띄울 자리 (12/04 실험). 마커 번호 목록 (가까운 것부터, count개까지).
    - 화살표가 있는 마커(dir이 N·E·S·W)만, 불난 마커 · 위험 구역 · 다른 로봇이 있거나 가기로 한 마커(occupied)는 뺌
    - 도크 길(12-15)은 뺌: 서 있으면 다음 로봇이 못 나감
    - 도크(15)에서 가는 최단 길(로봇이 실제로 걷는 길)에 불난 마커 · occupied가 없어야 함 (부딪히지 않게).
      위험 구역은 지나가도 됨 (로봇이라, 그리고 도크 길 12가 위험 구역이면 아무도 못 나감)
    - 갈림길을 먼저 (사람이 여러 방향에서 오는 곳), 그다음 가까운 순"""
    start = map_config.DOCK_MARKER if start is None else start
    fires, _ = fire_parts(fire) if fire else (set(), set())
    danger = danger_zone(fire) if fire else set()
    occupied = set(occupied)
    blocked = set(fires) | danger | occupied
    lane = set(map_config.DOCK_LANE)
    out = []
    for a in arrows:
        m = a["marker"]
        if a["dir"] not in COMPASS or m in blocked or m in lane:
            continue
        path = route.shortest_path(start, m)
        if not path or any(n in fires or n in occupied for n in path[1:]):
            continue
        out.append((0 if route.junction(m) else 1, len(path), m))
    picked = []
    for _, _, m in sorted(out):
        if len(picked) >= count:
            break
        # 두 번째 자리는 첫 자리로 가는 길 위가 아니어야 함 (먼저 간 로봇이 길을 막지 않게, 나중 로봇이 먼저 간 로봇을 지나지 않게)
        if any(m in route.shortest_path(start, p) or p in route.shortest_path(start, m) for p in picked):
            continue
        picked.append(m)
    return picked

def course_heading(role, marker):
    """보는 방향을 모를 때(맵 위에서 바로 출발해 마커를 하나만 읽음) 코스 순서로 짐작: 코스에서 그 마커 바로 앞 마커 → 그 마커 방향.
    B처럼 한 바퀴에 두 번 지나는 마커는 처음 것 (12/04 이벤트 10회차: A가 5만 읽고 화재 → 방향 몰라 화살표 못 받음)"""
    r = map_config.ROUTES.get(role)
    if not r or marker not in r["loop"]:
        return None
    loop = r["loop"]
    i = loop.index(marker)
    return compass(loop[i - 1], marker)

def guide_commands(fleet, arrows):
    """대피 시작 때 연결된 로봇마다 보낼 guide 명령 [(로봇, 명령 dict)]. 마커나 방향을 모르는 로봇은 뺀다.
    도크에서 쉬는 로봇도 뺀다 (현장에 없고, 대피가 끝나 resume을 받으면 쉬던 로봇이 걸어 나가므로)."""
    by_marker = {a["marker"]: a for a in arrows}
    out = []
    for robot in sorted(fleet.robots):
        s = fleet.robots[robot]
        a = by_marker.get(s.get("marker"))
        if not fleet.online(robot) or a is None:
            continue
        if s.get("status") in ("idle", "dock") and fleet.at_dock(robot):
            continue
        p = a["path"]
        then = compass(p[1], p[2]) if len(p) >= 3 else None     # 다음 마커에서 꺾는 방향
        heading = fleet.heading.get(robot) or course_heading(fleet.role_of(robot), a["marker"])
        d = EXIT_DIR.get(a["marker"], a["dir"]) if a["dir"] == "here" else a["dir"]   # 출구면 비상구 쪽
        if d == "x" and heading in COMPASS:
            # 불난 마커에 서 있음: 불은 카메라가 본 앞쪽 → 불 반대(로봇 뒤쪽)를 가리킴. 로봇은 움직이지 않고 화살표만
            d = COMPASS[(COMPASS.index(heading) + 2) % 4]
        arrow = robot_arrow(d, heading, then)
        if arrow:
            out.append((robot, protocol.command("guide", arrow=arrow)))
    return out


if __name__ == "__main__":
    from server.fleet import Fleet

    nb = edges()
    assert all(nb[m] for m in map_config.MARKERS), "어디와도 안 이어진 마커"
    grid = {(1, 2), (2, 3), (3, 4), (1, 5), (2, 6), (3, 8), (4, 9), (5, 6), (6, 7), (7, 8), (8, 9),
            (5, 10), (7, 12), (9, 14), (10, 11), (11, 12), (12, 13), (13, 14), (12, 15)}
    assert {(x, y) for x in nb for y in nb[x] if x < y} == grid, "ROUTES로 이은 길이 지도 격자와 다름"
    assert compass(1, 2) == "E" and compass(10, 5) == "N" and compass(12, 15) == "S"
    # 불 없음, 출구 15(도크): 모두 15로. 12는 바로 아래(S), 15는 here
    p = {a["marker"]: a for a in plan(exits=[15])}
    assert p[15]["dir"] == "here" and p[12] == {"marker": 12, "dir": "S", "exit": 15, "path": [12, 15]}
    assert all(a["path"][-1] == 15 for a in p.values())
    # 7에서 불: 7을 지나던 경로는 돌아감, 7은 x
    p = {a["marker"]: a for a in plan(fire=7, exits=[15])}
    assert p[7]["dir"] == "x" and all(7 not in a["path"] for a in p.values())
    assert p[6]["path"][-1] == 15
    # 도크로 가는 유일한 길(12)에서 불: 모두 갈 수 없음(x)
    p = {a["marker"]: a for a in plan(fire=12, exits=[15])}
    assert all(a["dir"] == "x" for m, a in p.items() if m != 15)
    # 출구가 둘이면 가까운 쪽으로
    p = {a["marker"]: a for a in plan(exits=[15, 1])}
    assert p[2]["exit"] == 1 and p[2]["dir"] == "W" and p[13]["exit"] == 15
    # 팀이 정한 출구(5, 9): 모두 둘 중 가까운 쪽으로, 5에서 불나면 9로
    p = {a["marker"]: a for a in plan()}
    assert map_config.EXITS == [5, 9] and p[5]["dir"] == p[9]["dir"] == "here"
    assert p[1]["exit"] == 5 and p[4]["exit"] == 9 and p[15]["path"][0] == 15 and p[15]["exit"] in (5, 9)
    p = {a["marker"]: a for a in plan(fire=5)}
    assert all(a["exit"] == 9 for m, a in p.items() if m != 5)
    # 불 위치는 그때그때: 불 주변(위험 구역)을 피해 반대편 출구로. 6에서 불 → 위험 2·5·7
    assert danger_zone(6) == {2, 5, 7} and danger_zone([6, 7]) == {2, 5, 8, 12}
    p = {a["marker"]: a for a in plan(fire=6)}
    assert p[7]["path"] == [7, 8, 9] and p[2]["path"] == [2, 3, 4, 9]     # 불 옆에서 반대편(9)으로
    assert p[10]["exit"] == 9 and p[1]["path"] == [1, 5]                  # 10은 불 옆 출구 5 대신 9, 1은 바로 옆 5
    assert p[5]["dir"] == "here"                                          # 출구에 서 있으면 거기서 나감
    p = {a["marker"]: a for a in plan(fire=7)}
    assert p[6]["path"] == [6, 5] and p[8]["path"] == [8, 9] and p[12]["path"] == [12, 13, 14, 9]
    p = {a["marker"]: a for a in plan(fire=[(6, 7)])}                     # 6-7 사이 길에서 불: 양쪽이 서로 반대로
    assert danger_zone([(6, 7)]) == {6, 7} and p[6]["path"] == [6, 5] and p[7]["path"] == [7, 8, 9]
    assert p[2]["path"] == [2, 1, 5] and p[12]["path"] == [12, 13, 14, 9]
    assert all(not ({6, 7} <= set(a["path"])) for a in p.values())        # 불난 길은 아무도 안 지남
    for bad in (99, True, "7", (6, 8), [6, 7, 8]):
        try:
            fire_item(bad); raise AssertionError(bad)
        except ValueError:
            pass
    p = {a["marker"]: a for a in plan(fire=[6, 7])}                       # 불이 번짐: 둘 다 피함
    assert p[6]["dir"] == p[7]["dir"] == "x" and all(not {6, 7} & set(a["path"]) for a in p.values())
    # 로봇 화살표: 북쪽을 보는 로봇에게 동쪽이면 right, 서쪽이면 left, 남쪽(뒤)은 down
    assert robot_arrow("E", "N") == "right" and robot_arrow("W", "N") == "left" and robot_arrow("N", "N") == "up"
    assert robot_arrow("S", "N") == "down" and robot_arrow("E", None) is None and robot_arrow("here", None) == "x"
    assert robot_arrow("N", "E") == "left"
    # 꺾는 화살표: 북쪽을 보는 로봇에게 북쪽으로 가서 동쪽이면 up_right, 남쪽으로 가서 서쪽이면 down_left
    assert robot_arrow("N", "N", "E") == "up_right" and robot_arrow("S", "N", "W") == "down_left"
    assert robot_arrow("E", "N", "N") == "right_up" and robot_arrow("N", "N", "N") == "up"   # 곧장이면 그냥 up
    assert robot_arrow("E", "S", "N") == "left_down"                                         # 남쪽을 보면 동쪽이 왼쪽
    assert robot_arrow("x", "N", "E") == "x" and robot_arrow("N", None, "E") is None
    # 로봇별 guide: 마커가 바뀌는 걸 보고 방향을 알아낸 로봇에만
    now = [1000.0]
    f = Fleet(clock=lambda: now[0])
    f.update_state("A", {"marker": 10, "status": "patrol", "battery": 80})
    f.update_state("A", {"marker": 5, "status": "patrol", "battery": 80})    # 10 → 5: 북쪽으로 가는 중
    f.update_state("B", {"marker": 3, "status": "patrol", "battery": 80})    # 방향 모름
    assert f.heading == {"A": "N"}
    cmds = guide_commands(f, plan(exits=[10]))
    assert cmds == [("A", {"cmd": "guide", "arrow": "down"})], cmds       # 5에서 10으로는 남쪽(뒤)
    p = {a["marker"]: a for a in plan(exits=[1])}
    assert p[5]["dir"] == "N" and guide_commands(f, plan(exits=[1])) == [("A", {"cmd": "guide", "arrow": "up"})]
    # 도크에서 쉬는 로봇에는 guide 안 보냄
    f.update_state("C", {"marker": 12, "status": "dock", "battery": 80})
    f.update_state("C", {"marker": 15, "status": "idle", "battery": 80, "dock_phase": "queue"})   # 12 → 15: 도크 줄에 섬
    assert "C" not in {r for r, _ in guide_commands(f, plan())}
    print("dispatch ok: 불 없음 →", {a["marker"]: a["dir"] for a in plan()})
