"""동선 계산: 다음 마커와 갈림길 방향. 서버(교통 정리)와 Pi(갈림길에서 보드에 방향 명령)가 같이 쓴다.
셀프 체크: python -m server.route

map_config.py(MARKERS · ROUTES · DOCK_MARKER)만 보고 계산하므로 동선이 바뀌면 map_config만 고치면 된다.
서버 다른 모듈을 가져오지 않아 Pi에서도 그대로 import할 수 있다: from server import route

    route.turn_at("A", prev=13, cur=12)                  → "straight"  (순찰: 12를 지나 11로)
    route.turn_at("A", prev=13, cur=12, going="dock")    → "left"      (복귀: 12에서 도크 쪽)
    route.turn_at("B", prev=8, cur=7)                    → "straight"
    route.turn_at("B", prev=12, cur=7)                   → "left"      (출발: 줄기에서 올라와 6 쪽)

도크 (12/03): 15가 줄기와 도크 사각형이 만나는 출입구다. 사각형 위에는 마커가 없다.
    route.dock_phase(prev=None, cur=15)                  → "out"  (줄에서 출발해 15를 읽음: 줄기로 나감)
    route.dock_phase(prev=12, cur=15, going="dock")      → "in"   (줄기에서 내려와 15를 읽음: 사각형으로 들어감)
    route.turn_at(어느 역할이든, 지난 마커, 15)             → map_config.DOCK_TURN (나갈 때 · 들어올 때 꺾는 쪽이 같음)

turn_at이 돌려주는 것
- "left" · "right" · "straight": 갈림길(길이 셋 이상 만나는 마커)에서 고를 방향. 진행 방향(지난 마커 → 지금 마커) 기준
- "follow": 갈림길이 아님 (모서리 · 곧은 길). 보드가 선을 그냥 따라가면 됨
- None: 다음 마커를 모름 (지난 마커를 모르는데 갈 곳이 여럿, 동선에 없는 마커 등). 멈추지 말고 선 따라가기로 둘지는 Pi가 정함

going: "patrol"(역할 동선대로) · "dock"(충전 스테이션까지) · "go"(zone까지, 관리자가 보낸 출동). dock · go는 U턴 없는 최단 길
"""
import heapq
import math

from server import map_config

COMPASS = ("N", "E", "S", "W")
RELATIVE = {0: "straight", 1: "right", 3: "left"}   # 진행 방향에서 시계 방향으로 몇 칸 돌았나 (2 = 뒤로, 없음)


def compass(a, b):
    """마커 a에서 b로 가는 방향 (지도 위쪽이 N, 좌표 y는 아래로 커짐)"""
    (x1, y1), (x2, y2) = map_config.MARKERS[a]["xy"], map_config.MARKERS[b]["xy"]
    dx, dy = x2 - x1, y2 - y1
    if abs(dx) >= abs(dy):
        return "E" if dx > 0 else "W"
    return "S" if dy > 0 else "N"


def dist(a, b):
    (x1, y1), (x2, y2) = map_config.MARKERS[a]["xy"], map_config.MARKERS[b]["xy"]
    return math.hypot(x2 - x1, y2 - y1)


def edges():
    """마커 → 이웃 마커 집합. ROUTES의 entry · loop(한 바퀴) · back을 이은 것 (양방향)"""
    nb = {m: set() for m in map_config.MARKERS}

    def link(seq):
        for a, b in zip(seq, seq[1:]):
            if a != b:
                nb[a].add(b)
                nb[b].add(a)
    for role, r in map_config.ROUTES.items():
        loop = r["loop"]
        link(r["entry"] + loop[:1])                                   # 도크에서 나와 고리 첫 마커로
        link(loop + loop[:1])                                         # 고리 한 바퀴
        link([map_config.RETURN_POINT[role]["marker"]] + r["back"])   # 복귀 지점에서 도크로
    return nb


def junction(marker):
    """길이 셋 이상 만나는 마커 (방향을 골라야 하는 곳)"""
    return len(edges().get(marker, ())) >= 3


def transitions(role):
    """{(지난 마커, 지금 마커): 다음 마커}. B는 같은 마커를 두 번 지나서 지난 마커로 구분한다. 출발은 (None, 도크)"""
    r = map_config.ROUTES[role]
    loop = r["loop"]
    seq = [None] + r["entry"] + loop + loop[:2]
    t = {}
    for a, b, c in zip(seq, seq[1:], seq[2:]):
        t.setdefault((a, b), c)
    return t


def shortest_path(start, goal, avoid=()):
    """마커 start → goal 최단 경로 [start, ..., goal]. 길이 없으면 []"""
    if start not in map_config.MARKERS or goal not in map_config.MARKERS:
        return []
    nb = edges()
    best, prev, heap = {start: 0.0}, {}, [(0.0, start)]
    while heap:
        d, m = heapq.heappop(heap)
        if m == goal:
            break
        if d > best.get(m, 1e18):
            continue
        for n in sorted(nb[m]):
            if n in avoid:
                continue
            nd = d + dist(m, n)
            if nd < best.get(n, 1e18):
                best[n], prev[n] = nd, m
                heapq.heappush(heap, (nd, n))
    if goal not in best:
        return []
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    return path[::-1]


def forward_path(prev, cur, goal):
    """U턴 없이(온 길로 되돌아가지 않고) cur → goal 최단 경로 [cur, ..., goal]. 선 따라가는 로봇은 뒤로 못 돈다.
    prev를 모르면 shortest_path와 같음. 길이 없으면 []"""
    if prev not in map_config.MARKERS:
        return shortest_path(cur, goal)
    if cur == goal:
        return [cur]
    nb = edges()
    start = (prev, cur)
    best, back, heap = {start: 0.0}, {}, [(0.0, start)]
    end = None
    while heap:
        d, (a, b) = heapq.heappop(heap)
        if b == goal:
            end = (a, b)
            break
        if d > best.get((a, b), 1e18):
            continue
        for c in sorted(nb[b]):
            if c == a:
                continue
            nd = d + dist(b, c)
            if nd < best.get((b, c), 1e18):
                best[(b, c)], back[(b, c)] = nd, (a, b)
                heapq.heappush(heap, (nd, (b, c)))
    if end is None:
        return []
    path, node = [], end
    while node != start:
        path.append(node[1])
        node = back[node]
    return [cur] + path[::-1]


def dock_phase(prev, cur, going="patrol"):
    """도크 출입구(15)에서 나가는 중이면 "out", 들어오는 중이면 "in", 15가 아니면 None.
    지난 마커가 있으면(줄기 12에서 내려옴) 또는 복귀(dock) 중이면 들어옴, 지난 마커 없이 읽으면 줄에서 나옴"""
    if cur != map_config.DOCK_MARKER:
        return None
    return "in" if going == "dock" or prev == map_config.DOCK_LANE[0] else "out"   # E4: 줄기(12)에서 내려올 때만


def next_marker(role, prev, cur, going="patrol", zone=None):
    """동선상 다음 마커 (모르면 None). 도크 출입구에서 순찰 · 출동이면 진행 방향을 잊고 나가는 길로,
    복귀(dock)면 도착이라 None (그 뒤는 마커 없는 도크 사각형)"""
    if cur not in map_config.MARKERS:
        return None
    if cur == map_config.DOCK_MARKER:
        if going == "dock":
            return None
        prev = None
    if going in ("dock", "go"):
        goal = map_config.DOCK_MARKER if going == "dock" else zone
        path = forward_path(prev, cur, goal)
        return path[1] if len(path) > 1 else None
    if role not in map_config.ROUTES:
        return None
    prev = skipped(role, prev, cur)
    t = transitions(role)
    nxt = t.get((prev, cur))
    if nxt is None:   # 지난 마커를 모를 때: 이 마커에서 갈 수 있는 곳이 하나뿐이면 그것
        options = {c for (a, b), c in t.items() if b == cur}
        nxt = options.pop() if len(options) == 1 else None
    return nxt


def skipped(role, prev, cur):
    """순찰 중 마커 하나를 못 읽고 지나쳤으면(prev → 놓친 마커 → cur가 동선 순서) 놓친 마커를 지난 마커로. 아니면 prev 그대로.
    12/03 실기: 꺾은 바로 뒤 마커를 놓침 (B 6 → 8로 7, 1 → 3으로 2). 지난 마커로 진행 방향을 알아야 cur에서 꺾음"""
    if role not in map_config.ROUTES or prev not in map_config.MARKERS:
        return prev
    t = transitions(role)
    if (prev, cur) in t:
        return prev
    hit = {s for (a, s), c in t.items() if a == prev and c == cur}
    return hit.pop() if len(hit) == 1 else prev


def relative(heading_in, heading_out):
    """진행 방향 기준 left · right · straight (뒤로는 None)"""
    if heading_in not in COMPASS or heading_out not in COMPASS:
        return None
    return RELATIVE.get((COMPASS.index(heading_out) - COMPASS.index(heading_in)) % 4)


def turn_at(role, prev, cur, going="patrol", zone=None):
    """마커 cur에서 고를 방향: "left" · "right" · "straight" · "follow"(갈림길 아님) · None(모름)"""
    if cur == map_config.DOCK_MARKER and cur in map_config.MARKERS:
        return map_config.DOCK_TURN       # 나갈 때(사각형 → 줄기) · 들어올 때(줄기 → 사각형) 같은 쪽
    nxt = next_marker(role, prev, cur, going, zone)
    if nxt is None:
        return None
    if going == "patrol":
        prev = skipped(role, prev, cur)
    if not junction(cur):
        return "follow"
    if prev not in map_config.MARKERS:
        return None   # 진행 방향을 모름
    return relative(compass(prev, cur), compass(cur, nxt))


def drive(prev, cur, turn):
    """보드가 선을 따라가며 실제로 닿는 다음 마커 (가짜 로봇 · 시험용).
    갈림길에서는 turn 방향의 길, 아니면 온 길을 뺀 하나뿐인 길. 갈림길인데 방향이 없으면 직진(없으면 None)"""
    nb = sorted(edges().get(cur, ()))
    if len(nb) == 1:
        return nb[0]                     # 막다른 곳(충전 스테이션): 돌아서 나감
    ahead = [n for n in nb if n != prev] if prev is not None else nb
    if prev not in map_config.MARKERS:
        return ahead[0] if len(ahead) == 1 else None
    heading = compass(prev, cur)
    if turn in ("left", "right", "straight"):
        hit = [n for n in ahead if relative(heading, compass(cur, n)) == turn]
        return hit[0] if hit else None
    if len(ahead) == 1:
        return ahead[0]
    hit = [n for n in ahead if relative(heading, compass(cur, n)) == "straight"]
    return hit[0] if hit else None


if __name__ == "__main__":
    nb = edges()
    grid = {(1, 2), (2, 3), (3, 4), (1, 5), (2, 6), (3, 8), (4, 9), (5, 6), (6, 7), (7, 8), (8, 9),
            (5, 10), (7, 12), (9, 14), (10, 11), (11, 12), (12, 13), (13, 14), (12, 15)}
    assert {(a, b) for a in nb for b in nb[a] if a < b} == grid, "동선으로 이은 길이 지도 격자와 다름"
    assert {m for m in map_config.MARKERS if junction(m)} == {2, 3, 5, 6, 7, 8, 9, 12}
    assert shortest_path(7, 15) == [7, 12, 15] and shortest_path(15, 15) == [15]
    # 꺾은 바로 뒤 마커를 놓침 (12/03 실기): 놓친 마커를 지난 마커로 보고 이어 감. 동선에 없는 길은 None
    assert skipped("B", 6, 8) == 7 and next_marker("B", 6, 8) == 3 and turn_at("B", 6, 8) == "left"
    assert skipped("B", 5, 2) == 1 and turn_at("B", 5, 2) == "right"
    assert skipped("A", 5, 2) == 1 and next_marker("A", 5, 2) == 3
    assert next_marker("B", 15, 7) == 6 and turn_at("B", 15, 7) == "left"      # 15에서 나와 12를 놓침
    assert next_marker("A", 15, 7) is None and turn_at("A", 15, 7) is None     # A가 12에서 7로 잘못 듦
    assert next_marker("A", 12, 7) is None and skipped("A", 13, 12) == 13

    # 1) 손으로 쓴 갈림길 표(map_config.TURNS)와 계산이 같은지: 표에 있는 (마커, 진행 방향)마다
    #    그 방향으로 이 마커에 들어오는 지난 마커를 동선에서 찾아 비교
    for role, table in map_config.TURNS.items():
        t = transitions(role)
        for (marker, heading), want in table.items():
            prevs = [a for (a, b) in t if b == marker and a in map_config.MARKERS and compass(a, b) == heading]
            assert prevs, (role, marker, heading, "이 방향으로 들어오는 동선 없음")
            for p in prevs:
                got = turn_at(role, p, marker)
                assert got == want, (role, p, marker, heading, got, want)

    # 2) 동선 한 바퀴: 모든 갈림길에서 left · right · straight 중 하나, 모서리는 follow, 계산한 다음 마커가 실제 이웃
    for role in map_config.ROUTES:
        r = map_config.ROUTES[role]
        seq = r["entry"] + r["loop"] * 2
        prev = None
        for i, cur in enumerate(seq[:-1]):
            got = turn_at(role, prev, cur)
            nxt = next_marker(role, prev, cur)
            assert nxt == seq[i + 1] and nxt in nb[cur], (role, prev, cur, nxt)
            if cur == map_config.DOCK_MARKER:
                assert got == map_config.DOCK_TURN, (role, prev, cur, got)
            elif junction(cur) and prev is not None:
                assert got in ("left", "right", "straight"), (role, prev, cur, got)
            elif not junction(cur):
                assert got == "follow", (role, prev, cur, got)
            prev = cur

    # 2-1) 동선 목록 없이 갈림길 방향만으로 달려도(Pi + 보드가 할 일) 정해진 동선과 똑같이 도는지: 도크에서 출발해 세 바퀴
    for role in map_config.ROUTES:
        r = map_config.ROUTES[role]
        want = r["entry"] + r["loop"] * 3
        prev, cur, seen = None, want[0], [want[0]]
        while len(seen) < len(want):
            prev, cur = cur, drive(prev, cur, turn_at(role, prev, cur))
            seen.append(cur)
        assert seen == want, (role, seen)
    # 2-2) 고리 어디서든 복귀(dock)를 받으면 방향만으로 충전 스테이션까지 감
    for role in map_config.ROUTES:
        loop = map_config.ROUTES[role]["loop"]
        for i, cur in enumerate(loop):
            prev, steps = loop[i - 1], 0
            while cur != map_config.DOCK_MARKER and steps < 20:
                prev, cur, steps = cur, drive(prev, cur, turn_at(role, prev, cur, going="dock")), steps + 1
            assert cur == map_config.DOCK_MARKER, (role, loop[i - 1], loop[i])

    assert forward_path(12, 11, 15)[:3] == [11, 10, 5]                # 도크 반대로 가던 로봇은 돌아서 감 (U턴 없음)
    assert forward_path(None, 11, 15) == [11, 12, 15]

    # 3) 복귀(dock): 복귀 지점에서 도크 쪽으로, 그 뒤 도크까지
    assert turn_at("A", 13, 12) == "straight" and turn_at("A", 13, 12, going="dock") == "left"
    assert turn_at("B", 8, 7) == "straight" and turn_at("B", 8, 7, going="dock") == "left"
    assert turn_at("B", 7, 12, going="dock") == "straight"            # 줄기 따라 내려가 15로
    assert turn_at("B", 12, 15, going="dock") == map_config.DOCK_TURN and next_marker("B", 12, 15, going="dock") is None
    assert dock_phase(12, 15, "dock") == "in" and dock_phase(None, 15) == "out" and dock_phase(13, 12) is None
    # 4) 출발: 도크 사각형 → 15(DOCK_TURN으로 줄기) → 12에서 A는 왼쪽(11), B는 직진(7), B는 7에서 왼쪽(6)
    assert turn_at("A", None, 15) == map_config.DOCK_TURN and turn_at("B", None, 15) == map_config.DOCK_TURN
    assert turn_at("A", 15, 12) == "left" and turn_at("B", 15, 12) == "straight" and turn_at("B", 12, 7) == "left"
    assert next_marker("A", None, 15) == 12 and next_marker("B", 12, 15) == 12   # 줄에서 출발: 지난 마커가 12여도 나감
    assert drive(None, 15, turn_at("A", None, 15)) == 12
    # 5) 출동(go): 최단 길로. 9에서 출발해 3으로: 9 → 4 → 3 (위로 = 왼쪽, 서쪽에서 온 로봇 기준)
    assert next_marker("A", 14, 9, going="go", zone=3) in (4, 8)
    # 6) 모르는 경우
    assert turn_at("A", None, 12) is None and turn_at("Z", 1, 2) is None and turn_at("A", 1, 99) is None
    print("route ok: 갈림길", sorted(m for m in map_config.MARKERS if junction(m)),
          "· A 출발 12:", turn_at("A", 15, 12), "· B 출발 7:", turn_at("B", 12, 7))
