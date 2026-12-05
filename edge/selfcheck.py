"""edge 셀프 체크. 장치·브로커 없이 PC에서 판단 흐름을 확인. 실행: python -m edge.selfcheck → "edge ok" """
import json
import os
import tempfile
import time
from pathlib import Path

from common import protocol
from edge import config
from edge.agent import Agent
from edge.camera import SOI, EOI, Frame, split_jpegs
config.PATROL_FROM_DOCK = 0   # E5: 기존 시험은 현장에서 patrol을 받는 경우도 다루므로 예전 동작으로
config.START_ON15_S = 0.0   # E28: 기존 시험은 출발 직후 15를 읽는 경우가 많음
config.MARKER_GONE_TURN = 0   # E18: 기존 시험은 '처음 본 뒤 TURN_APPROACH_S' 기준
from edge.detect import (CLASS_CONF, CLASSES, Det, Voter, class_names, class_order_problems, filter_conf,
                         find_model, has_person, no_helmet)
from edge.dog_link import BoardState, FakeDog, battery_pct, line_side
from edge.reporter import Reporter, photo_name, photo_url_from
from server import route


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Cam:
    def __init__(self, clock):
        self.clock = clock

    def open(self):
        pass

    def close(self):
        pass

    def latest(self, max_age=1.0):
        return Frame(self.clock(), jpeg=SOI + b"photo" + EOI, image="그림")  # cv2 없이 (CI)


class Det1:
    """정해 둔 결과를 돌려주는 가짜 모델"""

    def __init__(self, dets):
        self.dets, self.ready, self.version = dets, True, "test"

    def __call__(self, image):
        return self.dets


def check_parts():
    a, b = SOI + b"1" + EOI, SOI + b"22" + EOI
    frames, rest = split_jpegs(b"junk" + a + b"xx" + b + SOI + b"3")
    assert frames == [a, b] and rest == SOI + b"3"
    assert battery_pct(8400) == 100 and battery_pct(6400) == 0 and battery_pct(55) == 55 and battery_pct(-1) is None

    st = BoardState("bat,sonar,color")
    st.update(["D", "100", "7400", "31.5"])
    assert st.values == {"bat": 7400.0, "sonar": 31.5} and st.battery == 50 and st.sonar_cm == 31.5
    assert st.update(["E", "120", "stop", "12.0"]) == ("stop", 12.0)
    assert st.update(["E", "130", "color", "3"]) == ("color", 3.0)

    v = Voter(5, 3)
    assert [v.push(x) for x in (1, 0, 1, 0, 1)] == [False, False, False, False, True]
    assert v.push(1) is False  # 확정되면 다시 셈
    assert no_helmet([Det("helmet", 0.9, ()), Det("head", 0.7, ())]) == (True, 0.7)

    with tempfile.TemporaryDirectory() as d:
        for ver in ("v1", "v2", "v10"):
            (Path(d) / "safety" / ver / "best_ncnn_model").mkdir(parents=True)
        assert find_model("safety", d).parent.name == "v10"
        assert find_model("helmet", d) is None

    # 통합 모델: 클래스별 기준 (head 는 HELMET_CONF, fire 는 FLAME_CONF), 모르는 클래스는 버림
    cc = {"person": 0.5, "head": 0.5, "helmet": 0.5, "fire": 0.4}
    kept = filter_conf([Det("head", 0.45, ()), Det("fire", 0.45, ()), Det("vest", 0.99, ())], cc)
    assert [d.cls for d in kept] == ["fire"], kept
    assert set(CLASS_CONF) == {"person", "head", "helmet", "fire"}

    # 클래스 번호: 0 fire · 1 head · 2 helmet · 3 person. 이름 없는 모델은 번호로 이름을 붙임
    assert CLASSES == ("fire", "head", "helmet", "person")
    assert class_names({0: "class0", 1: "class1", 2: "class2", 3: "class3"}) == dict(enumerate(CLASSES))
    assert class_names(None) == dict(enumerate(CLASSES))
    good = {0: "fire", 1: "head", 2: "helmet", 3: "person"}
    assert class_names(good) == good and class_order_problems(good) == []
    old = {0: "person", 1: "head", 2: "helmet", 3: "fire"}   # 예전 순서 → 0번·3번 어긋남 알림
    assert [i for i, _, _ in class_order_problems(class_names(old))] == [0, 3]
    assert has_person([Det("helmet", 0.9, ())]) and not has_person([Det("fire", 0.9, ())])

    assert photo_name("B", 0, ()).startswith("B_") and photo_name("B", 0, ()).endswith(".jpg")
    n = photo_name("B", 0, ())
    assert photo_name("B", 0, {n}) == n[:-4] + "_2.jpg"
    assert photo_url_from('{"url": "/photos/x.jpg"}', "x.jpg") == "/photos/x.jpg"
    assert photo_url_from("oops", "x.jpg") == "/photos/x.jpg"


def check_reporter(spool):
    """이벤트는 사진 없이 먼저, 사진은 뒤에 POST /photos (robot, ts_ms)로. 이벤트 · 사진 줄 모두 다시 켜도 남음"""
    import sys
    import threading
    import types

    from edge.reporter import PHOTO_RETRIES

    r = Reporter("B", spool_dir=spool)
    r.report_event("obstacle", jpeg=SOI + b"p" + EOI, marker=14, sonar_cm=12, person=False)
    assert Reporter("B", spool_dir=spool).outbox, "다시 켜도 쌓인 이벤트가 남아야 함"
    assert r.flush_one(publish=lambda t, p: False) is False and r.outbox and not r.photos   # 끊김 → 남음
    sent = []
    assert r.flush_one(publish=lambda t, p: sent.append((t, protocol.unpack(p))) or True) is True
    t, msg = sent[-1]
    assert t == "potent/B/event" and msg["type"] == "obstacle" and msg["photo"] is None, msg   # 사진 기다리지 않음
    assert isinstance(msg["ts_ms"], int) and not any(k.startswith("_") for k in msg)
    assert not r.outbox and r.photos == [{"file": r.photos[0]["file"], "ts_ms": msg["ts_ms"], "tries": 0}], r.photos
    name = r.photos[0]["file"]
    assert name.startswith("B_") and Reporter("B", spool_dir=spool).photos, "다시 켜도 올릴 사진이 남아야 함"

    # 사진: 실패하면 다시, 성공하면 robot + ts_ms로 올라가고 줄에서 빠짐
    assert r.upload_one(upload=lambda n, ts: None) is False and r.photos[0]["tries"] == 1
    assert Reporter("B", spool_dir=spool).photos[0]["tries"] == 1
    got = []
    assert r.upload_one(upload=lambda n, ts: got.append((n, ts)) or "/photos/" + n) is True
    assert got == [(name, msg["ts_ms"])] and not r.photos and not Reporter("B", spool_dir=spool).photos

    # PHOTO_RETRIES번 실패하면 포기 (이벤트는 이미 감)
    r.report_event("helmet", jpeg=SOI + b"h" + EOI, marker=3)
    r.flush_one(publish=lambda t, p: True)
    results = [r.upload_one(upload=lambda n, ts: None) for _ in range(PHOTO_RETRIES)]
    assert results == [False] * (PHOTO_RETRIES - 1) + [True] and not r.photos, results

    # 보내는 스레드: 사진이 밀려 있어도 이벤트가 먼저
    order = []
    r.photos = [{"file": "x.jpg", "ts_ms": 1, "tries": 0}]
    r.outbox = [{"type": "helmet"}]
    r.connected = True
    r.flush_one = lambda: (order.append("event"), r.outbox.clear(), True)[-1]
    r.upload_one = lambda: (order.append("photo"), r.photos.clear(), r._closing.set(), True)[-1]
    th = threading.Thread(target=r._flush_loop, daemon=True)
    th.start()
    th.join(2)
    assert order == ["event", "photo"], order

    # 실제 올리기: form에 robot · ts_ms, 응답 {"url", "event"}. 사진 파일이 없으면 다시 하지 않음
    calls = []

    class Resp:
        text = '{"url": "/photos/B_1.jpg", "event": 12}'

        def raise_for_status(self):
            pass

        def json(self):
            return {"url": "/photos/B_1.jpg", "event": 12}

    fake = types.SimpleNamespace(post=lambda url, files=None, data=None, timeout=None: calls.append((url, data)) or Resp())
    saved = sys.modules.get("requests")
    sys.modules["requests"] = fake
    try:
        r2 = Reporter("B", spool_dir=spool / "up")
        (r2.photo_dir / "B_1.jpg").write_bytes(SOI + EOI)
        assert r2._upload("B_1.jpg", 1763343312456) == "/photos/B_1.jpg"
        assert calls[-1] == (r2.server_url + "/photos", {"robot": "B", "ts_ms": "1763343312456"}), calls
        assert r2._upload("B_1.jpg") == "/photos/B_1.jpg" and calls[-1][1] == {"robot": "B"}   # 예전 spool
        assert r2._upload("없는파일.jpg", 1) == "missing" and len(calls) == 2
    finally:
        if saved is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved


def make(spool, model=None):
    clock = Clock()
    dog = FakeDog(auto_stream=False)   # 측정값은 run()이 한 걸음마다 한 줄씩 (시계를 직접 돌림)
    rep = Reporter("B", spool_dir=spool)
    events = []
    rep.report_event = lambda type, jpeg=None, **f: events.append((type, bool(jpeg), f))
    states = []
    rep.publish_state = states.append
    rep.start = lambda: None
    rep.stop = lambda: None
    ag = Agent(dog, Cam(clock), rep, model=model, clock=clock, version="test")
    ag.start()
    return ag, dog, clock, events, states


def run(ag, clock, secs, dt=0.1):
    for _ in range(int(round(secs / dt))):
        clock.t += dt
        ag.dog.pump()
        ag.step()


def check_agent(spool):
    # 순찰 시작 → F, 측정값 → state
    ag, dog, clock, events, states = make(spool)
    assert dog.sent[0][0] == "T" and ("V",) in dog.sent
    dog.bat, dog.sonar = 7400, 50.0
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 1.2)
    assert ag.status == "patrol" and ("F", config.PATROL_STRIDE, config.PATROL_ANGLE, config.MOVE_MS) in dog.sent
    assert states[-1]["battery"] == 50 and states[-1]["sonar_cm"] == 50.0 and states[-1]["version"] == "test"
    assert set(states[-1]) == {"marker", "status", "role", "battery", "sonar_cm", "version", "hold", "dock_phase",
                               "alive_ts_ms", "alive_hold_ms", "health"}

    # 마커: 새 마커를 읽으면 1초를 기다리지 않고 state를 바로 보냄. 같은 마커가 다시 와도 더 보내지 않음
    run(ag, clock, 0.5)
    n = len(states)
    dog.inject("E", 1, "color", 3)
    run(ag, clock, 0.1)
    assert ag.marker == 3.0 and len(states) == n + 1 and states[-1]["marker"] == 3.0
    dog.inject("E", 1, "color", 3)
    run(ag, clock, 0.1)
    assert len(states) == n + 1

    # 보드 막힘 정지 → obstacle + 사진 + 음성, 풀리면 다시 걸음
    dog.sent.clear()
    dog.sonar = 12.0   # 보드가 멈출 만큼 가까움
    dog.inject("E", 2, "stop", 12.0)
    run(ag, clock, 0.2)
    assert ag.status == "blocked"
    assert events[-1][0] == "obstacle" and events[-1][1] and events[-1][2]["person"] is False
    assert ("A", config.VOICE_OBSTACLE, config.VOICE_VOLUME) in dog.sent
    dog.sonar = 30.0
    dog.inject("E", 3, "resume", 30.0)
    run(ag, clock, 0.2)
    assert ag.status == "patrol" and dog.sent[-1][0] == "F"

    # Pi 보조 정지: 14cm 안 3번 연속
    n = len(events)
    dog.sonar = 10.0
    run(ag, clock, 0.4)
    assert ag.status == "blocked" and ("S",) in dog.sent and len(events) == n + 1
    dog.sonar = 25.0
    run(ag, clock, 0.2)
    assert ag.status == "patrol"

    # 서버 명령: guide → 정지 + LED 화살표, normal 모드 → 모듈 정상이면 로봇 이름으로 복귀
    ag.reporter.inbox.put(("cmd", protocol.command("guide", arrow="left")))
    run(ag, clock, 0.2)
    assert ag.status == "guide" and dog.sent[-1] == ("L", "arrow", "left")
    assert ("A", config.VOICE_EVAC, config.VOICE_VOLUME) in dog.sent, "대피 안내 음성"
    n = dog.sent.count(("A", config.VOICE_EVAC, config.VOICE_VOLUME))
    ag.reporter.inbox.put(("cmd", protocol.command("guide", arrow="right")))
    run(ag, clock, 0.2)
    assert dog.sent.count(("A", config.VOICE_EVAC, config.VOICE_VOLUME)) == n and dog.sent[-1] == ("L", "arrow", "right"), "안내 중 화살표만 바뀌면 음성은 다시 안 틂"
    ag.reporter.inbox.put(("mode", {"mode": "normal"}))
    run(ag, clock, 0.2)
    assert ag.status == "idle" and dog.sent[-1] == ("L", "char", config.ROBOT_ID)
    ag.reporter.inbox.put(("cmd", protocol.command("resume")))
    run(ag, clock, 0.2)
    assert ag.status == "patrol", "순찰 중 대피 → 해제 뒤 resume은 순찰"

    # 충전 복귀 · 출동 중 대피 → 해제 뒤 resume은 하던 일과 목표로 (12/03 검수 3번: 순찰로 돌아가지 않게)
    for cmd, kw, target in (("dock", {}, config.DOCK_MARKER), ("go", {"zone": 9}, 9)):
        ag.reporter.inbox.put(("cmd", protocol.command(cmd, **kw)))
        run(ag, clock, 0.2)
        assert ag.status == cmd and ag.target == target
        ag.reporter.inbox.put(("cmd", protocol.command("guide", arrow="up")))
        run(ag, clock, 0.2)
        assert ag.status == "guide" and ag.hold == "guide" and ag.resume_to == cmd
        ag.reporter.inbox.put(("mode", {"mode": "normal"}))
        ag.reporter.inbox.put(("cmd", protocol.command("resume")))
        run(ag, clock, 0.2)
        assert ag.status == cmd and ag.target == target and ag.hold is None, (cmd, ag.status, ag.target)
        assert dog.sent[-1][0] == "F" or ("F", config.PATROL_STRIDE, config.PATROL_ANGLE, config.MOVE_MS) in dog.sent[-3:]
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 0.2)
    assert ag.status == "patrol" and ag.target is None

    # go: 목표 마커에 닿으면 멈춤
    ag.reporter.inbox.put(("cmd", protocol.command("go", zone=7)))
    run(ag, clock, 0.2)
    assert ag.status == "go" and dog.sent[-1][0] == "F"
    dog.inject("E", 6, "color", 7)
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.target is None

    ag.on_command(protocol.command("go", zone=7))
    ag.on_board_event("color", 7)
    assert ag.status == "idle" and ag.target is None

    # dock: 서버는 zone 없이 보냄 → 도크 출입구(DOCK_MARKER 15)까지 감. 가는 길의 다른 마커에서는 안 멈춤
    ag.reporter.inbox.put(("cmd", protocol.command("dock")))
    run(ag, clock, 0.2)
    assert ag.status == "dock" and ag.target == config.DOCK_MARKER and dog.sent[-1][0] == "F"
    dog.inject("E", 7, "color", 12)
    run(ag, clock, 0.2)
    assert ag.status == "dock" and ag.dock_phase is None
    dog.inject("E", 7, "color", 17)                     # 지도에 없는 마커(잘못 읽음)는 무시
    run(ag, clock, 0.2)
    assert int(float(ag.marker)) == 12
    # 15(지난 마커 12): 사각형으로 꺾어 들어감 (in), 멈추지 않음
    dog.inject("E", 8, "color", config.DOCK_MARKER)
    run(ag, clock, 0.2)
    assert ag.status == "dock" and ag.target is None and ag.dock_phase == "in"
    assert ag.turn["name"] == route.map_config.DOCK_TURN and states[-1]["dock_phase"] == "in"
    # 앞이 비었으면 DOCK_WALK_S 걷고 줄에 섬 (돌기는 끝났다고 봄)
    ag.turn = None
    run(ag, clock, config.DOCK_WALK_S + 0.5)
    assert ag.status == "idle" and ag.dock_phase == "queue" and ag.hold is None and dog.sent[-1] == ("S",)
    assert states[-1]["marker"] == config.DOCK_MARKER and states[-1]["dock_phase"] == "queue"
    # 줄에서 출발: 15를 새로 읽어 지난 마커 없이 줄기로 꺾음 (out), 12를 지나면 도크 밖
    ag.reporter.inbox.put(("cmd", protocol.command("patrol", role="A")))
    run(ag, clock, 0.2)
    assert ag.status == "patrol" and ag.dock_phase == "out" and ag.marker is None
    dog.inject("E", 9, "color", config.DOCK_MARKER)
    run(ag, clock, 0.2)
    assert ag.turn["name"] == route.map_config.DOCK_TURN and ag.dock_phase == "out"
    # 도크에서 나가는 15의 꺾기: DOCK_OUT_MIN_DEG 전에 가운데 온 선(도크 사각형 선)은 안 받고 더 돎
    d = ag.turn["dir"]
    dog.line, dog.yaw = 80.0, 0.0
    run(ag, clock, config.DOCK_APPROACH_S + 0.3)
    dog.line = -1.0
    run(ag, clock, 0.3)
    dog.line, dog.yaw = 80.0, d * 15.0
    run(ag, clock, config.TURN_LINE_HOLD_S + 0.3)
    assert ag.turn is not None and ag.turn["gone"], ag.turn
    dog.yaw = d * (config.DOCK_OUT_MIN_DEG + 5)
    run(ag, clock, config.TURN_LINE_HOLD_S + 0.3)
    assert ag.turn is None and ag.status == "patrol"
    dog.line, dog.yaw = 80.0, 0.0
    ag.turn = None
    dog.inject("E", 10, "color", 12)
    run(ag, clock, 0.2)
    assert ag.dock_phase is None and ag.turn["name"] == "left"   # A: 12에서 11 쪽
    ag.turn = None
    # 다시 복귀: 15에서 들어가다 앞 로봇에 막히면 경보 없이 줄에 섬
    n = len(events)
    ag.reporter.inbox.put(("cmd", protocol.command("dock")))
    run(ag, clock, 0.2)
    dog.inject("E", 11, "color", 13)
    run(ag, clock, 0.2)
    dog.inject("E", 12, "color", 12)
    run(ag, clock, 0.2)
    dog.inject("E", 13, "color", config.DOCK_MARKER)
    run(ag, clock, 0.2)
    # 15에서 꺾기 전·꺾는 중 초음파는 앞 로봇이 아님 → 보통 막힘 (경보), 풀리면 같은 쪽으로 다시 꺾음
    want = ag.turn["name"]
    dog.sonar = 10.0
    dog.inject("E", 14, "stop", 10.0)
    run(ag, clock, 0.2)
    assert ag.status == "blocked" and ag.dock_phase == "in" and [e[0] for e in events[n:]] == ["obstacle"], events[n:]
    dog.sonar = 60.0                                    # 비킴 (18cm 밖)
    run(ag, clock, 0.2)
    assert ag.status == "dock" and ag.turn and ag.turn["name"] == want and ag.dock_until is None
    # 꺾기를 마치면 DOCK_WALK_S를 그때부터 잼. 사각형을 걷다 막히면 경보 없이 줄에 섬
    ag.turn = None
    run(ag, clock, 0.2)
    assert ag.dock_until is not None and ag.status == "dock"
    n = len(events)
    dog.inject("E", 15, "stop", 12.0)
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.dock_phase == "queue" and len(events) == n
    # zone을 주면 그 마커
    ag.on_command(protocol.command("dock", zone=15))
    assert ag.target == 15

    # 안전모: 맨머리 5장 중 3장 → helmet 보고 1번 (쿨다운)
    ag, dog, clock, events, _ = make(spool, model=Det1([Det("person", 0.9, ()), Det("head", 0.8, ())]))
    ag.dispatched = True   # E23: 감지 시험은 출발한 로봇으로
    run(ag, clock, 2.0)
    assert [e[0] for e in events] == ["helmet"] and events[0][2]["conf"] == 0.8
    assert ("A", config.VOICE_HELMET, config.VOICE_VOLUME) in dog.sent

    # 막혔는데 사람 → 기다림, 10초 넘게 서 있으면 obstacle(person=True)
    ag.on_command(protocol.command("patrol"))
    ag.last_event["helmet"] = clock()  # 안전모 보고는 빼고 봄
    events.clear()
    dog.sonar = 12.0
    dog.inject("E", 1, "stop", 12.0)
    run(ag, clock, 1.0)
    assert ag.status == "blocked" and [e[0] for e in events if e[0] == "obstacle"] == []
    run(ag, clock, 10.0)
    obs = [e for e in events if e[0] == "obstacle"]
    assert len(obs) == 1 and obs[0][2]["person"] is True

    # 불꽃: 5장 중 3장 fire → flame 보고 1번 (쿨다운), 같은 장으로 안전모 판정도 함
    ag, dog, clock, events, _ = make(spool, model=Det1([Det("fire", 0.77, ()), Det("head", 0.9, ())]))
    ag.dispatched = True
    ag.dock_phase = "queue"
    run(ag, clock, 2.0)
    assert not events
    ag.dock_phase = None
    run(ag, clock, 2.0)
    assert sorted(e[0] for e in events) == ["flame", "helmet"], events
    assert [e[2]["conf"] for e in events if e[0] == "flame"] == [0.77]
    # 대피 안내(guide) 중에는 추론하지 않음
    ag.last_event.clear(); ag.flame_vote.reset(); events.clear()
    ag.on_command(protocol.command("guide", arrow="left"))
    run(ag, clock, 2.0)
    assert events == []


def F():
    return ("F", config.PATROL_STRIDE, config.PATROL_ANGLE, config.MOVE_MS)


def check_messages(spool):
    """MQTT로 받은 것: 내 cmd만, 보관(retained) 명령·깨진 JSON은 버림, mode는 받음"""
    from types import SimpleNamespace as M

    r = Reporter("B", spool_dir=spool)
    on = lambda t, p, retain=False: r._on_message(None, None, M(topic=t, payload=p, retain=retain))  # noqa: E731
    on("potent/B/cmd", b'{"cmd":"patrol","role":"A"}')
    on("potent/A/cmd", b'{"cmd":"patrol","role":"A"}')     # 다른 로봇
    on("potent/B/cmd", b'{"cmd":"patrol"', )                # 깨진 JSON
    on("potent/B/cmd", b'[1, 2]')                           # 객체가 아님
    on("potent/B/cmd", b'{"cmd":"patrol"}', retain=True)    # 브로커에 남은 옛 명령
    on("potent/mode", b'{"mode":"normal"}')
    on("potent/server/alive", b'{"ts":1,"mode":"normal"}')
    on("potent/server/alive", b'{"ts":0,"mode":"normal"}', retain=True)  # 보관된 신호는 살아 있다는 뜻이 아님
    got = []
    while not r.inbox.empty():
        got.append(r.inbox.get())
    rx = got[-1][1].pop("_rx", None)   # 받은 시각 (state alive_hold_ms)
    assert isinstance(rx, float), got
    assert got == [("cmd", {"cmd": "patrol", "role": "A"}), ("mode", {"mode": "normal"}),
                   ("alive", {"ts": 1, "mode": "normal"})], got

    assert line_side(80) == "straight" and line_side(59) == "left" and line_side(101) == "right"
    assert line_side(-1) == "lost" and line_side(None) == "lost" and line_side(60) == line_side(100) == "straight"
    st = BoardState("bat,sonar,line,color")
    st.update(["V", "dog-1", "M,F,S,T,V", "bat,sonar,line", "color"])
    assert st.commands == ["M", "F", "S", "T", "V"] and st.board_chans == ["bat", "sonar", "line"]
    st.update(["D", "1", "7400", "-1", "-1"])
    assert st.sonar_cm is None and st.line == -1.0


def check_patrol(spool):
    """오늘 목표: 서버 patrol·stop·resume → F·S·F, 보드 답 확인, 정지 뒤 다시 걷지 않음, 안전 정지"""
    ag, dog, clock, events, states = make(spool)
    run(ag, clock, 0.5)
    status = lambda: ag.state()["status"]  # noqa: E731  서버에 보낼 상태 (states[-1]은 1초마다 실제로 보낸 것)
    hold = lambda: ag.state()["hold"]  # noqa: E731  서버가 자동 출발을 판단하는 정지 이유
    assert "hold" in ag.state() and hold() is None and states[-1]["hold"] is None

    # patrol(role A) → F → 보드 ok → state patrol, role A (ROBOT_ID B와 별개)
    dog.sent.clear()
    ag.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "A"}))
    run(ag, clock, 1.1)
    assert dog.sent.count(F()) == 1 and ag.acked and status() == "patrol" and states[-1]["role"] == "A"

    # 잘못된 명령: 모르는 역할·모르는 명령·cmd 없음 → 아무것도 안 바뀜
    dog.sent.clear()
    for bad in ({"cmd": "patrol", "role": "C"}, {"cmd": "fly"}, {"role": "A"}, {"cmd": 3}):
        ag.on_command(bad)
    run(ag, clock, 0.3)
    assert dog.sent == [] and ag.status == "patrol" and ag.role == "A"

    # 이동 유지: MOVE_MS - 2초마다 F를 다시 보냄
    run(ag, clock, config.MOVE_MS / 1000)
    assert dog.sent.count(F()) == 1 and status() == "patrol"

    # stop → S → idle. 그 뒤로는 MOVE_MS가 몇 번 지나도, 보드 done·늦은 ok가 와도 F 없음
    dog.sent.clear()
    ag.reporter.inbox.put(("cmd", {"cmd": "stop"}))
    run(ag, clock, 1.1)
    assert dog.sent[0] == ("S",) and status() == "idle" and not dog.moving and ag.hold == "stop"
    assert hold() == "stop" and states[-1]["hold"] == "stop"
    dog.inject("E", 9, "done", 1)
    dog.inject("F", "ok")
    run(ag, clock, config.MOVE_MS / 1000 * 3)
    assert F() not in dog.sent and status() == "idle" and not ag.acked

    # 정지 중 보드가 끊겼다 다시 붙어도 그대로 멈춰 있음
    dog.disconnect()
    run(ag, clock, 1.0)
    dog.reconnect()
    run(ag, clock, config.MOVE_MS / 1000)
    assert F() not in dog.sent and ag.status == "idle"

    # resume → 같은 역할로 다시 F
    ag.reporter.inbox.put(("cmd", {"cmd": "resume"}))
    run(ag, clock, 1.1)
    assert dog.sent.count(F()) == 1 and status() == "patrol" and states[-1]["role"] == "A"
    assert hold() is None and states[-1]["hold"] is None

    # 역할 없이 온 patrol은 지난 역할을 이어 감
    ag.on_command({"cmd": "patrol"})
    run(ag, clock, 0.3)
    assert ag.role == "A" and ag.status == "patrol"

    # 순찰 중 보드 연결이 끊김 → 안전 정지(idle). 다시 붙어도 저절로 걷지 않음 → resume으로만
    dog.sent.clear()
    dog.disconnect()
    run(ag, clock, 0.3)
    assert ag.status == "idle" and ag.hold == "link" and status() == "idle"
    dog.reconnect()
    run(ag, clock, config.MOVE_MS / 1000 * 2)
    assert F() not in dog.sent and ag.status == "idle"
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and dog.sent[-1] == F()

    # 다시 붙은 것만 알아도(포트를 다시 엶, 보드에 2초 넘게 못 보냄) 안전 정지
    for poke in (lambda: setattr(dog, "opens", dog.opens + 1), lambda: setattr(dog, "quiet_breaks", dog.quiet_breaks + 1)):
        poke()
        run(ag, clock, 0.2)
        assert ag.status == "idle" and ag.hold == "link"
        ag.on_command({"cmd": "resume"})
        run(ag, clock, 0.3)
        assert ag.status == "patrol"

    # 측정값(D)이 끊김(보드 재시작 등) → SENSOR_STALE_S 뒤 안전 정지
    dog.mute = True
    run(ag, clock, config.SENSOR_STALE_S + 0.3)
    assert ag.status == "idle" and ag.hold == "stream"
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "idle", "측정값이 없으면 resume도 안 함"
    dog.mute = False
    run(ag, clock, 0.2)
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol"

    # 선 유실: 잠깐(-1 한두 번)은 괜찮고, LINE_LOST_S 넘게 안 보이면 안전 정지. 선이 없으면 resume 안 됨
    dog.line = -1
    run(ag, clock, 0.3)
    dog.line = 75.0
    run(ag, clock, 0.3)
    assert ag.status == "patrol"
    dog.sent.clear()
    dog.line = -1
    run(ag, clock, config.LINE_LOST_S + 0.3)  # 그사이 F를 다시 보낼 수 있음(MOVE_MS) → 마지막이 S
    assert ag.status == "idle" and ag.hold == "line" and dog.sent[-1] == ("S",), dog.sent
    dog.sent.clear()
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "idle" and F() not in dog.sent
    dog.line = 82.0
    run(ag, clock, 0.2)
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and dog.sent[-1] == F()
    # 보드가 놓친 선을 제자리 돌며 찾다가 못 찾음(E lost) → Pi도 바로 멈춤
    dog.inject("E", 9, "lost", 91.0)
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.hold == "line", ag.status
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol"

    # 막혀 서 있는 중에 보드가 다시 붙음 → 물건이 치워져도 저절로 출발하지 않음
    dog.sonar = 10.0
    run(ag, clock, 0.4)
    assert ag.status == "blocked"
    dog.opens += 1
    dog.sonar = 40.0
    run(ag, clock, 3.0)
    assert ag.status == "idle" and ag.hold == "link"
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol"

    # 보드가 F를 거부(CMD|!|F|…|$) → patrol로 알리지 않고 멈춤
    ag, dog, clock, events, states = make(spool)
    run(ag, clock, 0.5)
    dog.fail["F"] = "비전 모듈 없음"
    ag.on_command({"cmd": "patrol", "role": "B"})
    run(ag, clock, 2.0)
    assert ag.status == "idle" and ag.hold == "board" and all(s["status"] == "idle" for s in states)
    assert states[-1]["role"] == "B"

    # 보드가 F에 답이 없음 → ACK_TIMEOUT_S 뒤 S, idle
    del dog.fail["F"]
    dog.silent.add("F")
    dog.sent.clear()
    ag.on_command({"cmd": "patrol"})
    run(ag, clock, config.ACK_TIMEOUT_S + 0.5)
    assert ag.status == "idle" and ag.hold == "no_ack" and ("S",) in dog.sent
    assert ag.state()["hold"] == "no_ack" and states[-1]["hold"] == "no_ack"
    assert all(s["status"] == "idle" for s in states)
    dog.silent.clear()

    # 보드 동작 반복 오류(CMD|!|loop|…) → 보드가 멈췄으니 Pi도 idle
    ag.on_command({"cmd": "patrol"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol"
    dog.inject("!", "loop", "I2C 오류")
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.hold == "board"

    # 보드가 없으면 patrol 안 함 (F를 보내지도, patrol로 알리지도 않음)
    dog.disconnect()
    dog.sent.clear()
    ag.on_command({"cmd": "patrol"})
    run(ag, clock, 1.1)
    assert dog.sent == [] and ag.status == "idle" and states[-1]["status"] == "idle"
    dog.reconnect()

    # 선 위에 없으면 patrol 안 함
    dog.line = -1
    run(ag, clock, 0.3)
    ag.on_command({"cmd": "patrol"})
    run(ag, clock, 0.3)
    assert ag.status == "idle" and F() not in dog.sent

    # 막힘 중 stop → 물건이 치워져도 다시 걷지 않음
    dog.line = 80.0
    run(ag, clock, 0.2)
    ag.on_command({"cmd": "patrol"})
    dog.sonar = 10.0
    run(ag, clock, 0.5)
    assert ag.status == "blocked"
    ag.on_command({"cmd": "stop"})
    dog.sonar = 40.0
    dog.sent.clear()
    run(ag, clock, config.MOVE_MS / 1000)
    assert ag.status == "idle" and F() not in dog.sent

    # 프로그램 끝 → 보드 S, 서버에 idle
    ag.on_command({"cmd": "resume"})
    run(ag, clock, 0.3)
    assert ag.status == "patrol"
    dog.sent.clear()
    ag.stop()
    assert dog.sent[0] == ("S",) and states[-1]["status"] == "idle"


def alive(ag, clock, secs, mode="normal"):
    """서버가 1초마다 potent/server/alive를 보내는 동안"""
    for _ in range(int(round(secs))):
        ag.reporter.inbox.put(("alive", {"ts": int(clock.t), "mode": mode}))
        run(ag, clock, 1.0)


def check_server(spool):
    """서버 신호가 끊기면 다음 마커까지 가서 멈춤(hold server), 다시 붙어도 resume을 기다림. 배터리 15% 정지"""
    ag, dog, clock, events, states = make(spool)
    run(ag, clock, 0.5)

    # 서버 신호를 한 번도 못 받았으면(예전 서버) 감시 안 함: 계속 걸음
    ag.on_command(protocol.command("patrol", role="A"))
    run(ag, clock, config.ALIVE_TIMEOUT_S * 3)
    assert ag.status == "patrol" and ag.hold is None

    # 신호가 오다가 끊김 → 단독 모드. 다음 마커 전까지는 계속 걷고(F 다시 보냄), 마커를 읽으면 멈춤
    dog.inject("E", 1, "color", 2)
    alive(ag, clock, 3)
    assert ag.status == "patrol" and not ag.server_lost
    dog.sent.clear()
    run(ag, clock, config.ALIVE_TIMEOUT_S + config.MOVE_MS / 1000)
    assert ag.server_lost and ag.solo and ag.status == "patrol" and ag.hold is None and F() in dog.sent
    dog.inject("E", 2, "color", 2)   # 같은 마커가 다시 보임 → 아직
    run(ag, clock, 0.2)
    assert ag.status == "patrol"
    dog.inject("E", 3, "color", 3)   # 다음 마커
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.hold == "server" and dog.sent[-1] == ("S",)
    assert ag.state()["hold"] == "server" and states[-1]["hold"] == "server" and states[-1]["marker"] == 3
    assert ag.marker_idle and ag.turn is None   # 방향을 안 정하고 섬: 다시 출발할 때 정함

    # 다시 붙어도 스스로 안 걸음 → resume으로만
    dog.sent.clear()
    alive(ag, clock, 3 + config.MOVE_MS / 1000)
    assert not ag.server_lost and ag.status == "idle" and ag.hold == "server" and F() not in dog.sent
    alive(ag, clock, 1)
    ag.on_command(protocol.command("resume"))
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and ag.hold is None and dog.sent[-1] == F()
    assert not ag.marker_idle and ag.prev_marker == 2   # 2 → 3에서 방향을 정함 (3은 직진이라 돌기 예약 없음)

    # 끊긴 뒤 다음 마커가 SERVER_STOP_MAX_S 안 나오면 그 자리에서 멈춤
    alive(ag, clock, 2)
    run(ag, clock, config.ALIVE_TIMEOUT_S + config.SERVER_STOP_MAX_S - 1)
    assert ag.status == "patrol" and ag.solo
    run(ag, clock, 1.5)
    assert ag.status == "idle" and ag.hold == "server" and ag.solo is None

    # 끊긴 동안 막혔으면 물건이 치워져도 안 걸음
    alive(ag, clock, 1)
    ag.on_command(protocol.command("patrol"))
    run(ag, clock, 0.3)
    alive(ag, clock, 1)
    run(ag, clock, config.ALIVE_TIMEOUT_S + 0.5)
    dog.sonar = 10.0
    run(ag, clock, 0.4)
    assert ag.status == "blocked" and ag.hold == "server"
    dog.sonar = 60.0
    run(ag, clock, 0.5)
    assert ag.status == "idle" and ag.hold == "server"

    # 신호의 mode로 끊긴 동안 놓친 대피 모드를 맞춤
    alive(ag, clock, 1, mode="evacuate")
    assert ag.mode == "evacuate"
    alive(ag, clock, 1)
    assert ag.mode == "normal"

    # state battery는 최근 BATTERY_AVG_S 평균: 50%·70%가 번갈아 와도 60% 근처
    ag, dog, clock, events, states = make(spool)
    for i in range(int(config.BATTERY_AVG_S * 10) + 5):
        dog.bat = 7400 if i % 2 else 7800
        run(ag, clock, 0.1)
    assert 58 <= ag.state()["battery"] <= 62, ag.state()["battery"]
    assert 58 <= states[-1]["battery"] <= 62   # 실제로 보낸 state도 평균

    # 보드가 배터리를 0으로 잘못 읽은 값은 평균에서 뺌 (20%대에서 0이 섞여도 15% 정지 안 함)
    ok20 = 6400 + 22 / 100 * 2000   # 22%
    for i in range(int(config.BATTERY_AVG_S * 10) + 15):   # 평균 시간 + 실제로 보낸 state가 새 값만 담을 1초 더
        dog.bat = 0 if i % 3 == 0 else ok20
        run(ag, clock, 0.1)
    assert ag.battery == 22 and states[-1]["battery"] == 22 and not ag._battery_low()

    # 출발 판단도 평균: 켜자마자 표본 몇 개가 낮아도 patrol을 막지 않음 (평균 시간을 채운 뒤 낮으면 그때 멈춤)
    ag2, dog2, clock2, _, _ = make(spool)
    dog2.bat = 6400 + 10 / 100 * 2000   # 10%
    run(ag2, clock2, 0.3)
    ag2.on_command(protocol.command("patrol"))
    run(ag2, clock2, 0.3)
    assert ag2.status == "patrol" and ag2.hold is None
    run(ag2, clock2, config.BATTERY_AVG_S)
    assert ag2.status == "idle" and ag2.hold == "battery"

    # 배터리 평균이 15% 이하면 그 자리에서 멈춤. 잠깐 떨어진 것은 평균에 묻혀 무시
    dog.bat = 7800
    run(ag, clock, config.BATTERY_AVG_S + 0.5)
    ag.on_command(protocol.command("patrol"))
    run(ag, clock, 0.5)
    low = 6400 + (config.BATTERY_STOP_PCT - 1) / 100 * 2000   # mV
    dog.bat = low
    run(ag, clock, 1.0)
    dog.bat = 7800
    run(ag, clock, 0.5)
    assert ag.status == "patrol"
    dog.bat = low
    run(ag, clock, config.BATTERY_AVG_S + 0.5)
    assert ag.status == "idle" and ag.hold == "battery" and ag.state()["battery"] <= config.BATTERY_STOP_PCT
    ag.on_command(protocol.command("patrol"))   # 배터리가 그대로면 patrol도 안 됨
    run(ag, clock, 0.3)
    assert ag.status == "idle" and ag.hold == "battery"
    dog.bat = 7800
    run(ag, clock, config.BATTERY_AVG_S + 0.5)
    ag.on_command(protocol.command("patrol"))
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and ag.hold is None


def check_health(spool):
    """state의 health (#54): 매초 같이 감, ok는 Pi가 판단, 주소는 http://로 시작하는 전체 주소, JSON으로 보낼 수 있음"""
    ag, dog, clock, events, states = make(spool)
    run(ag, clock, 1.5)
    h = states[-1]["health"]
    assert set(h) == {"board", "cam", "model", "pi", "web", "floor_web"}, h
    assert h["board"]["ok"] is True and h["board"]["version"] and h["board"]["age_s"] <= config.BOARD_OK_S
    assert h["cam"]["ok"] is True and h["model"]["ready"] is False
    assert set(h["pi"]) == {"cpu_temp_c", "cpu_pct", "mem_pct", "undervolt", "throttled", "loop_ms"}
    assert h["web"] is None or h["web"].startswith("http://"), h["web"]
    assert protocol.unpack(protocol.pack(states[-1]))["health"] == h   # MQTT로 그대로 감
    assert all("health" in s for s in states), "매초 state마다 health"

    # 보드가 끊기면 board.ok False (측정값이 BOARD_OK_S 넘게 안 와도)
    dog.disconnect()
    run(ag, clock, 1.2)
    assert states[-1]["health"]["board"]["ok"] is False
    dog.reconnect()
    run(ag, clock, 1.2)
    assert states[-1]["health"]["board"]["ok"] is True
    dog.mute = True
    run(ag, clock, config.BOARD_OK_S + 1.2)
    assert states[-1]["health"]["board"]["ok"] is False
    dog.mute = False

    # 카메라 장이 CAM_OK_S 넘게 안 오면 cam.ok False
    old = ag.cam.latest
    ag.cam.latest = lambda max_age=1.0: Frame(clock() - config.CAM_OK_S - 1, jpeg=SOI + EOI)
    run(ag, clock, 1.2)
    h = states[-1]["health"]
    assert h["cam"]["ok"] is False and h["cam"]["age_s"] > config.CAM_OK_S
    ag.cam.latest = old

    # 주소: 디버그 화면은 WEB_PORT, 바닥 비전 모듈 화면은 8090이 켜져 있을 때만
    from edge.health import Health
    hl = Health(ag, web_port=8080, floor_port=0)
    hl._addr = (1e18, "192.168.0.141", False)   # 주소 확인을 건너뜀
    s = hl.snapshot()
    assert s["web"] == "http://192.168.0.141:8080" and s["floor_web"] is None
    hl._addr = (1e18, "192.168.0.141", True)
    hl.floor_port = 8090
    assert hl.snapshot()["floor_web"] == "http://192.168.0.141:8090"
    hl._addr = (1e18, None, False)
    assert hl.snapshot()["web"] is None   # 주소를 모르면 링크 없음


def check_web(spool):
    """디버그 웹 화면: 상태 JSON·기록·사진이 나오고 마지막 인식 결과가 담기는지 (빈 포트로 실제로 띄움)"""
    import json
    import logging
    import urllib.request

    from edge.webview import WebView, collect, SysStats

    ag, dog, clock, events, states = make(spool, model=Det1([Det("head", 0.8, (1, 2, 30, 40))]))
    ag.dispatched = True   # E23
    run(ag, clock, 0.3)
    assert ag.last_dets["dets"] == [{"cls": "head", "conf": 0.8, "box": [1, 2, 30, 40]}]
    s = collect(ag, SysStats(), None)
    json.dumps(s, default=str)
    assert s["model"]["ready"] and s["model"]["dets"][0]["cls"] == "head" and s["agent"]["status"] == "idle"

    web = WebView(ag, port=0, host="127.0.0.1")
    assert web.start()
    try:
        base = "http://127.0.0.1:%d" % web.port
        get = lambda path: urllib.request.urlopen(base + path, timeout=3).read()
        assert json.loads(get("/api/status"))["robot"] == config.ROBOT_ID
        assert get("/snapshot.jpg").startswith(SOI)
        assert b"<title>" in get("/")
        logging.disable(logging.NOTSET)   # 이 한 줄은 기록이 나와야 함 (웹 기록 통으로만 감)
        try:
            logging.getLogger("edge.test").warning("웹 기록 시험")
        finally:
            logging.disable(logging.WARNING)
        assert any("웹 기록 시험" in l["msg"] for l in json.loads(get("/api/log?after=0")))
    finally:
        web.stop()


def check_turn(spool):
    """갈림길: 역할 · 지난 마커 · 지금 마커로 방향을 정하고, left · right면 조금 더 걷고 M으로 돈 뒤
    원래 선이 빠지고 새 선이 가운데에 머물면 F (line을 받을 때). 모서리 · 같은 방향 M 다시 · 최대 각도 · 서서 읽은 마커"""
    config.TURN_MIN_DEG = 0.0   # E4: 아래 시험은 yaw를 돌리지 않으므로 최소 각도를 끔
    ag, dog, clock, events, states = make(spool)
    run(ag, clock, 0.5)
    ag.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
    run(ag, clock, 0.5)
    M = lambda d: ("M", config.TURN_STRIDE, d * config.TURN_ANGLE, config.TURN_MS)  # noqa: E731
    turns = lambda: [s for s in dog.sent if s[0] == "M"]  # noqa: E731

    # B: 15 → 12는 줄기 따라 straight → 돌지 않음
    for m in (15, 12):
        dog.inject("E", 1, "color", m)
        run(ag, clock, 0.3)
    run(ag, clock, config.TURN_APPROACH_S + 0.5)
    assert ag.turn is None and turns() == [] and ag.prev_marker == 15

    # 12 → 7은 left: 바로 돌지 않고 TURN_APPROACH_S 뒤 M(+), 도는 중에는 F를 다시 안 보냄
    dog.inject("E", 1, "color", 7)
    run(ag, clock, 0.3)
    assert ag.turn["name"] == "left" and turns() == []
    run(ag, clock, config.TURN_APPROACH_S)
    assert turns() == [M(1)] and ag.status == "patrol"
    dog.sent.clear()
    run(ag, clock, config.MOVE_MS / 1000)
    assert F() not in dog.sent and ag.turn is not None
    # 원래 선(x=80)이 가운데 있어도 아직 안 빠졌으니 잡지 않음. yaw가 TURN_DEG를 넘어도 line을 받으면 각도로 끝내지 않음
    dog.yaw = config.TURN_DEG + 1
    run(ag, clock, 1.0)
    assert ag.turn is not None and F() not in dog.sent
    # 왼쪽으로 돌면 원래 선은 오른쪽 끝으로 빠짐 → 새 선이 가운데에 TURN_LINE_HOLD_S 머물면 F
    dog.line = 150.0
    run(ag, clock, 0.3)
    assert ag.turn["gone"] and F() not in dog.sent
    dog.line = 85.0
    run(ag, clock, 0.1)
    assert ag.turn is not None, "가운데에 들어오자마자는 아직"
    run(ag, clock, config.TURN_LINE_HOLD_S + 0.2)
    assert dog.sent.count(F()) == 1 and ag.turn is None and ag.acked
    dog.yaw, dog.line = 0.0, 80.0

    # 6 → 5는 right → M(-). 기다리는 사이 stop이 오면 돌지 않음
    for m in (6, 5):
        dog.inject("E", 1, "color", m)
        run(ag, clock, 0.3)
    assert ag.turn["name"] == "right"
    ag.reporter.inbox.put(("cmd", {"cmd": "stop"}))
    run(ag, clock, config.TURN_APPROACH_S + 0.5)
    assert ag.turn is None and turns() == [] and ag.status == "idle"

    # 다시 patrol, 5에서 right. 선을 못 잡았는데 보드 done(TURN_MS 끝) → 반대쪽을 찾지 않고 같은 방향 M 다시.
    # 도는 동안은 선이 LINE_LOST_S 넘게 안 보여도 Pi가 멈추지 않음
    ag.reporter.inbox.put(("cmd", {"cmd": "patrol"}))
    run(ag, clock, 0.3)
    ag.marker = None   # 사람이 6 앞으로 옮김 (5에서 6으로 거꾸로 가면 동선에 없는 길이라 멈춤)
    dog.inject("E", 1, "color", 6)
    run(ag, clock, 0.3)
    dog.inject("E", 1, "color", 5)
    run(ag, clock, config.TURN_APPROACH_S + 0.5)
    assert turns() == [M(-1)]
    dog.sent.clear()
    dog.line = -1
    run(ag, clock, config.LINE_LOST_S + 0.5)
    assert ag.status == "patrol" and ag.turn["gone"], ag.status
    dog.inject("E", 9, "done", 1)
    run(ag, clock, 0.3)
    assert turns() == [M(-1)] and F() not in dog.sent and ag.turn is not None
    dog.line = 70.0
    run(ag, clock, config.TURN_LINE_HOLD_S + 0.3)
    assert dog.sent.count(F()) == 1 and ag.turn is None

    # 모서리: B 5 → 1은 갈래 하나라 서버는 follow지만, 1 → 2로 꺾이니 right로 돎 (TURN_CORNER)
    assert route.turn_at("B", 5, 1) == "follow"
    dog.inject("E", 1, "color", 1)
    run(ag, clock, 0.3)
    assert ag.turn["name"] == "right"
    # 최대 각도: TURN_MAX_DEG 넘게 돌아도 새 선을 못 잡으면 안전 정지 (hold line)
    run(ag, clock, config.TURN_APPROACH_S + 0.3)
    dog.line, dog.yaw = -1, -(config.TURN_MAX_DEG + 5)
    run(ag, clock, 0.5)
    assert ag.status == "idle" and ag.hold == "line" and ag.turn is None, (ag.status, ag.hold)
    dog.line, dog.yaw = 80.0, 0.0

    # 서 있을 때 읽은 마커(사람이 마커 위에 놓음): 출발하면 그 마커에서 방향을 정함. 3 → 4는 모서리라 right
    dog.inject("E", 1, "color", 3)
    run(ag, clock, 0.3)
    dog.inject("E", 1, "color", 4)
    run(ag, clock, 0.3)
    assert ag.status == "idle" and ag.turn is None and ag.marker_idle
    ag.reporter.inbox.put(("cmd", {"cmd": "patrol"}))
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and ag.turn["name"] == "right" and not ag.marker_idle
    # 돌기 전에 서버 wait: 방향을 버리지 않고 다시 출발할 때 정함
    ag.reporter.inbox.put(("cmd", {"cmd": "wait"}))
    run(ag, clock, 0.3)
    assert ag.status == "idle" and ag.hold == "wait" and ag.turn is None and ag.marker_idle
    ag.reporter.inbox.put(("cmd", {"cmd": "resume"}))
    run(ag, clock, 0.3)
    assert ag.status == "patrol" and ag.turn["name"] == "right" and not ag.marker_idle

    # line을 안 받으면 예전처럼: yaw가 TURN_DEG만큼 돌면 F
    ag.board.chans = [c for c in ag.board.chans if c != "line"]   # 보드 D 순서도 같이 (비전 모듈 없는 보드)
    dog.chans = [c for c in dog.chans if c != "line"]
    run(ag, clock, config.TURN_APPROACH_S + 0.3)
    dog.sent.clear()
    dog.yaw = -(config.TURN_DEG + 1)
    run(ag, clock, 0.3)
    assert dog.sent.count(F()) == 1 and ag.turn is None
    dog.yaw = 0.0

    # 복귀(dock): A가 13 → 12에서 도크 쪽 left, 순찰이면 straight
    assert route.turn_at("A", 13, 12, going="dock") == "left" and route.turn_at("A", 13, 12) == "straight"
    ag.role = "A"
    ag.reporter.inbox.put(("cmd", {"cmd": "dock"}))
    run(ag, clock, 0.3)
    dog.sent.clear()
    for m in (13, 12):
        dog.inject("E", 1, "color", m)
        run(ag, clock, 0.3)
    assert ag.turn["name"] == "left" and ag.status == "dock"

    # 시작 마커(15) 대기 후 B코스 1바퀴 순찰 뒤 도크(15) 자동 복귀
    ag2, dog2, clock2, _, _ = make(spool / "lap")
    ag2.start_marker = 15
    ag2.patrol_laps = 1
    run(ag2, clock2, 0.5)
    ag2.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
    run(ag2, clock2, 0.3)
    assert ag2.wait_start and ag2.status == "patrol"
    # 15번 마커 인식 전에는 다른 마커를 봐도 갈림길 회전 없이 선만 따라감
    dog2.inject("E", 1, "color", 12)
    run(ag2, clock2, 0.3)
    assert ag2.wait_start and ag2.turn is None
    # 15번 마커 인식 → B코스 순찰 시작, 한 바퀴(8 → 7)까지 patrol 유지
    for m in (15, 12, 7, 6, 5, 1, 2, 6, 7, 8, 3, 4, 9, 8):
        dog2.inject("E", 1, "color", m)
        run(ag2, clock2, 0.3)
        assert ag2.status == "patrol" and not ag2.wait_start
    # 8 → 7에서 1바퀴 완료 → dock 전환 + 도크 방향 left 회전
    dog2.inject("E", 1, "color", 7)
    run(ag2, clock2, 0.3)
    assert ag2.status == "dock" and ag2.target == 15 and ag2.turn["name"] == "left"
    # 12 → 15에서 도크 사각형으로 들어가 줄에 섬
    for m in (12, 15):
        dog2.inject("E", 1, "color", m)
        run(ag2, clock2, 0.3)
        assert ag2.status == "dock"
    assert ag2.dock_phase == "in"
    ag2.turn = None                     # 15에서 꺾기 끝 → 사각형 걷기
    run(ag2, clock2, 0.3)
    dog2.inject("E", 1, "stop", 10.0)
    run(ag2, clock2, 0.3)
    assert ag2.status == "idle" and ag2.target is None and ag2.hold == "lap_done" and ag2.dock_phase == "queue"

    # 앞 장애물(LINE_HIDDEN_CM 안)에 선이 가려진 동안은 선 유실 정지 안 함
    ag3, dog3, clock3, _, _ = make(spool / "hidden")
    run(ag3, clock3, 0.5)
    ag3.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
    run(ag3, clock3, 0.3)
    dog3.line, dog3.sonar = -1, config.LINE_HIDDEN_CM - 5.0
    run(ag3, clock3, config.LINE_LOST_S + 1.0)
    assert ag3.status == "patrol" and ag3.line_lost_since is None
    dog3.sonar = 60.0
    run(ag3, clock3, config.LINE_LOST_S + 0.5)
    assert ag3.status == "idle" and ag3.hold == "line"

    # 12/03 실기 고침: 원래 선이 끝으로 빠지기 전에 모듈이 새 가지로 갈아타면(x가 도는 쪽으로 TURN_JUMP 넘게 뜀) 빠짐으로 봄
    ag4, dog4, clock4, _, _ = make(spool / "jump")
    run(ag4, clock4, 0.5)
    ag4.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
    run(ag4, clock4, 0.3)
    for m in (7, 6, 5):
        dog4.inject("E", 1, "color", m)
        run(ag4, clock4, 0.3)
    assert ag4.turn["name"] == "right"
    run(ag4, clock4, config.TURN_APPROACH_S + 0.3)
    dog4.line, dog4.yaw = 31.0, 0.0
    run(ag4, clock4, 0.3)
    dog4.line = 79.0                     # 돌기 첫머리 흔들림(0°): 갈아탐으로 안 봄
    run(ag4, clock4, 0.3)
    assert not ag4.turn["gone"]
    dog4.line, dog4.yaw = 31.0, -(config.TURN_JUMP_DEG + 2)
    run(ag4, clock4, 0.3)
    assert not ag4.turn["gone"]
    dog4.line = 126.0                    # 오른쪽에 새 가지: 끝(x ≤ TURN_EDGE)에 닿지 않았어도 빠짐
    run(ag4, clock4, 0.3)
    assert ag4.turn["gone"]
    dog4.line, dog4.near, dog4.far = 85.0, -1.0, 85.0   # 위 구역에만 보임(먼 그림자 · 물건): 새 선으로 안 받음
    run(ag4, clock4, config.TURN_LINE_HOLD_S + 0.3)
    assert ag4.turn is not None and ag4.turn["gone"]
    dog4.mid = 85.0                      # 가운데에도 같은 x(세로로 곧은 새 선): 받음
    run(ag4, clock4, config.TURN_LINE_HOLD_S + 0.3)
    assert ag4.turn is None and ag4.status == "patrol"
    dog4.near, dog4.mid, dog4.far = None, -1.0, -1.0
    run(ag4, clock4, config.TURN_LINE_HOLD_S + 0.3)
    assert ag4.turn is None and ag4.status == "patrol"
    dog4.yaw = 0.0
    # 꺾은 바로 뒤 마커(1)를 놓치고 2를 읽음: 1을 지나온 것으로 보고 2에서 right (B 1 → 2 → 6)
    dog4.inject("E", 1, "color", 2)
    run(ag4, clock4, 0.3)
    assert ag4.status == "patrol" and ag4.turn["name"] == "right", ag4.turn
    ag4.turn = None
    # B 동선에 없는 마커(10, 5에서 못 꺾고 내려감 등): 안전 정지 hold route
    # K5: 한 번은 방향 모름으로 두고 계속, 다음 마커도 동선에 안 맞으면 멈춤
    dog4.inject("E", 1, "color", 10)
    run(ag4, clock4, 0.3)
    assert ag4.status == "patrol" and ag4.hold is None and float(ag4.marker) == 2, ag4.marker   # E15: 되돌림
    dog4.inject("E", 1, "color", 10)   # 다시 10 → 2번 연속이라 멈춤
    run(ag4, clock4, 0.3)
    assert ag4.status == "idle" and ag4.hold == "route" and ag4.turn is None, (ag4.status, ag4.hold)



def check_k(spool):
    """실험 K (12/04): K1 도는 중 마커 · K2 돌기 중 wait · K3 M 답 없음 · K4 빠짐 2번 연속 · K6 보드가 먼저 돎 · E7b 15 yaw"""
    saved = (config.TURN_MIN_DEG, config.DOCK_OUT_YAW_DEG, config.PATROL_FROM_DOCK)
    config.TURN_MIN_DEG, config.PATROL_FROM_DOCK = 0.0, 1
    try:
        M = lambda d: ("M", config.TURN_STRIDE, d * config.TURN_ANGLE, config.TURN_MS)  # noqa: E731
        Ms = lambda dog: [x for x in dog.sent if x[0] == "M"]  # noqa: E731
        ag, dog, clock, _, _ = make(spool / "k1")
        run(ag, clock, 0.5)
        ag.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag, clock, 0.5)
        for m in (15, 12, 7):
            dog.inject("E", 1, "color", m)
            run(ag, clock, 0.3)
        run(ag, clock, config.TURN_APPROACH_S + 0.3)
        assert Ms(dog) == [M(1)] and ag.turn["yaw0"] is not None
        # K1: 도는 중 마커 6 → 기록만, 돌기 유지
        dog.inject("E", 1, "color", 6)
        run(ag, clock, 0.3)
        assert ag.turn is not None and ag.turn["name"] == "left" and float(ag.marker) == 6
        # K3: M에 ok가 없으면 다시 보냄, M_RETRY 넘으면 안전 정지
        n0 = len(Ms(dog))
        ag.m_wait = {"at": clock.t - 1, "n": 0}
        run(ag, clock, 0.1)
        assert len(Ms(dog)) == n0 + 1 and ag.m_wait["n"] == 1
        run(ag, clock, 0.2)
        ag.m_wait = {"at": clock.t - 1, "n": config.M_RETRY}
        ag._m_ack_tick(clock.t)
        assert ag.hold == "no_ack" and ag.status == "idle"
        # K2: 돌던 중 wait → resume하면 같은 쪽으로 바로 다시 돎
        ag2, dog2, clock2, _, _ = make(spool / "k2")
        run(ag2, clock2, 0.5)
        ag2.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag2, clock2, 0.5)
        for m in (15, 12, 7):
            dog2.inject("E", 1, "color", m)
            run(ag2, clock2, 0.3)
        run(ag2, clock2, config.TURN_APPROACH_S + 0.3)
        assert ag2.turn["yaw0"] is not None
        ag2.reporter.inbox.put(("cmd", {"cmd": "wait"}))
        run(ag2, clock2, 0.3)
        assert ag2.turn is None and ag2.saved_turn["name"] == "left"
        dog2.sent.clear()
        ag2.reporter.inbox.put(("cmd", {"cmd": "resume"}))
        run(ag2, clock2, 0.3)
        assert Ms(dog2) == [M(1)] and ag2.saved_turn is None, dog2.sent
        # K4: 한 장만 -1이면 빠짐 아님, 2장 연속이면 빠짐
        t = ag2.turn
        t["gone"], t["gc"] = False, 0
        dog2.line = -1.0
        run(ag2, clock2, 0.1)
        dog2.line = 80.0
        run(ag2, clock2, 0.1)
        assert not ag2.turn["gone"]
        dog2.line = -1.0
        run(ag2, clock2, 0.3)
        assert ag2.turn["gone"]
        # K6: 아직 시작 안 한 돌기는 보드 corner 이벤트로 취소
        ag3, dog3, clock3, _, _ = make(spool / "k6")
        run(ag3, clock3, 0.5)
        ag3.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag3, clock3, 0.5)
        for m in (15, 12, 7):
            dog3.inject("E", 1, "color", m)
            run(ag3, clock3, 0.1)
        assert ag3.turn is not None and ag3.turn["yaw0"] is None
        dog3.inject("E", 1, "corner", 1)
        run(ag3, clock3, 0.1)
        assert ag3.turn is None
        # dog 1.34 brl: T자 막대도 세는 왼쪽 가지 거리가 가까우면 시간 대기 없이 바로 돎
        ag5, dog5, clock5, _, _ = make(spool / "brl")
        run(ag5, clock5, 0.5)
        ag5.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag5, clock5, 0.5)
        for m in (15, 12, 7):
            dog5.inject("E", 1, "color", m)
            run(ag5, clock5, 0.1)
        ag5.board.values["brl"] = 10.0
        run(ag5, clock5, config.TURN_APPROACH_MIN_S + 0.2)
        assert ag5.turn is not None and ag5.turn["yaw0"] is not None and Ms(dog5) == [M(1)]
        # E18: 마커가 사라지면(color -) 그때 돌기 시작, 안 사라지면 MARKER_GONE_MAX_S 뒤
        marker_turn_y = config.MARKER_TURN_Y
        config.MARKER_GONE_TURN, config.MARKER_TURN_Y = 1, 0
        try:
            ag9, dog9, clock9, _, _ = make(spool / "e18")
            run(ag9, clock9, 0.5)
            ag9.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
            run(ag9, clock9, 0.5)
            for m in (15, 12, 7):
                dog9.inject("E", 1, "color", m)
                run(ag9, clock9, 0.1)
            run(ag9, clock9, 0.3)
            assert ag9.turn is not None and ag9.turn["yaw0"] is None, "사라지기 전에는 안 돎"
            ag9.board.values["mky"] = 48.0   # E19 옵션을 끄면 가까운 마커에도 바로 돌지 않음
            run(ag9, clock9, 0.1)
            assert ag9.turn["yaw0"] is None
            dog9.inject("E", 1, "color", "-")   # 한 장 놓침: 이것만으로는 안 돎
            run(ag9, clock9, 0.1)
            assert ag9.turn["yaw0"] is None
            ag9.turn["seen"] = clock9.t   # 보드가 같은 마커를 다시 보냄(아직 보임)
            run(ag9, clock9, config.MARKER_GONE_GAP_S * 0.5)
            assert ag9.turn["yaw0"] is None
            run(ag9, clock9, config.MARKER_GONE_GAP_S + config.MARKER_GONE_WAIT_S + 0.3)
            assert ag9.turn["yaw0"] is not None and ag9.turn.get("gone_at")
            # E19: mky가 MARKER_TURN_Y 이상이면 바로 돎
            config.MARKER_TURN_Y = 48
            ag10, dog10, clock10, _, _ = make(spool / "e19")
            run(ag10, clock10, 0.5)
            ag10.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
            run(ag10, clock10, 0.5)
            for m in (15, 12, 7):
                dog10.inject("E", 1, "color", m)
                run(ag10, clock10, 0.1)
            assert ag10.turn["yaw0"] is None
            ag10.board.values["mky"] = float(config.MARKER_TURN_Y)
            run(ag10, clock10, config.MARKER_GONE_WAIT_S + 0.3)
            assert ag10.turn["yaw0"] is not None and ag10.turn.get("ymax") == config.MARKER_TURN_Y
        finally:
            config.MARKER_GONE_TURN, config.MARKER_TURN_Y = 0, marker_turn_y
        # E16: 위 구역에만 보인 선이 가운데에 TURN_FAR_HOLD_S 넘게 있으면 받음 (짧으면 안 받음)
        ag8, dog8, clock8, _, _ = make(spool / "e16")
        run(ag8, clock8, 0.5)
        ag8.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag8, clock8, 0.5)
        for m in (15, 12, 7):
            dog8.inject("E", 1, "color", m)
            run(ag8, clock8, 0.1)
        run(ag8, clock8, config.TURN_APPROACH_S + 0.3)
        assert ag8.turn is not None and ag8.turn["yaw0"] is not None
        dog8.line, dog8.near, dog8.mid, dog8.far = -1.0, -1.0, -1.0, -1.0
        run(ag8, clock8, 0.5)
        dog8.line, dog8.far = 79.0, 79.0
        run(ag8, clock8, config.TURN_FAR_HOLD_S * 0.5)
        assert ag8.turn is not None
        run(ag8, clock8, config.TURN_FAR_HOLD_S + config.TURN_LINE_HOLD_S + 0.2)
        assert ag8.turn is None
        # E13: 켜진 뒤 출발 명령을 안 받은 로봇은 보이는 마커를 위치로 안 받음
        ag7, dog7, clock7, _, _ = make(spool / "e13")
        run(ag7, clock7, 0.5)
        dog7.inject("E", 1, "color", 10)
        run(ag7, clock7, 0.2)
        assert ag7.marker is None, ag7.marker
        # E10: 8 다음에 15가 오면 잘못 읽음 → 무시, 마커 기억은 8 그대로
        ag6, dog6, clock6, _, _ = make(spool / "e10")
        run(ag6, clock6, 0.5)
        ag6.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "B"}))
        run(ag6, clock6, 0.5)
        for m in (15, 12, 7, 6):
            dog6.inject("E", 1, "color", m)
            run(ag6, clock6, 0.1)
        ag6.turn = None
        dog6.inject("E", 1, "color", 15)
        run(ag6, clock6, 0.1)
        assert float(ag6.marker) == 6 and ag6.turn is None and ag6.status == "patrol", (ag6.marker, ag6.turn)
        ag6.on_command({"cmd": "dock"})
        ag6.on_board_event("color", 15)
        assert ag6.status == "dock" and ag6.target == 15 and ag6.dock_phase != "in"
        ag6.on_board_event("color", 12)
        ag6.on_board_event("color", 15)
        assert ag6.target is None and ag6.dock_phase == "in"
        # E7b: 15 도크 나감은 DOCK_OUT_YAW_DEG만큼 돌면 F
        config.DOCK_OUT_YAW_DEG = 40.0
        ag4, dog4, clock4, _, _ = make(spool / "e7")
        run(ag4, clock4, 0.5)
        ag4.reporter.inbox.put(("cmd", {"cmd": "patrol", "role": "A"}))
        run(ag4, clock4, 0.5)
        dog4.inject("E", 1, "color", 15)
        run(ag4, clock4, config.DOCK_APPROACH_S + 0.5)
        assert ag4.dock_phase == "out" and ag4.turn is not None and ag4.turn["yaw0"] is not None, ag4.turn
        y0 = dog4.yaw or 0.0
        dog4.line, dog4.far = 100.0, 120.0   # E21: 먼 줄기가 아직 오른쪽 → 41°에서도 안 넘김
        dog4.yaw = y0 + ag4.turn["dir"] * 41
        run(ag4, clock4, 0.3)
        assert ag4.turn is not None
        dog4.far = 82.0                      # 먼 줄기가 정면 → 넘김: E24 정면으로 곧장 걷고(M 0) 보드 done 뒤 F
        dog4.sent.clear()
        run(ag4, clock4, 0.3)
        assert ag4.turn is None and ("M", config.PATROL_STRIDE, -1, config.DOCK_STRAIGHT_MS) in dog4.sent, dog4.sent
        assert not any(x[0] == "F" for x in dog4.sent)
        dog4.inject("E", 9, "done", 1)
        run(ag4, clock4, 0.3)
        assert any(x[0] == "F" for x in dog4.sent)
    finally:
        config.TURN_MIN_DEG, config.DOCK_OUT_YAW_DEG, config.PATROL_FROM_DOCK = saved

def check_logs(d):
    """기록 설정: 루트 WARNING · edge INFO, 남의 INFO는 안 남음, 파일에 날짜 · 밀리초 · 파일:줄, 크기 차면 돌려 씀"""
    import logging
    import re

    from edge import logs

    root = logging.getLogger()
    saved = (root.level, list(root.handlers), logging.getLogger("edge").level)
    logging.disable(logging.NOTSET)
    fh = None
    try:
        fh = logs.setup(False, Path(d) / "sub" / "edge-agent.log", max_mb=0.001, backups=2)   # 약 1KB마다 돌림
        root.handlers = [fh]                       # 화면에는 안 찍게
        assert root.level == logging.WARNING and logging.getLogger("edge").getEffectiveLevel() == logging.INFO
        logging.getLogger("edge.test").info("기록 시험 edge")
        logging.getLogger("ultralytics").info("남의 INFO")
        logging.getLogger("edge.test").debug("DEBUG는 -v일 때만")
        fh.flush()
        text = Path(fh.baseFilename).read_text(encoding="utf-8")
        assert "기록 시험 edge" in text and "남의 INFO" not in text and "DEBUG는" not in text, text
        assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} INFO edge\.test selfcheck\.py:\d+ ", text), text
        for i in range(60):
            logging.getLogger("edge.test").warning("돌려 쓰기 %d", i)
        fh.flush()
        names = sorted(f.name for f in (Path(d) / "sub").iterdir())
        assert names == ["edge-agent.log", "edge-agent.log.1", "edge-agent.log.2"], names
    finally:
        if fh:
            fh.close()
        root.setLevel(saved[0])
        root.handlers = saved[1]
        logging.getLogger("edge").setLevel(saved[2])
        logging.disable(logging.WARNING)


def check_latency(spool):
    """지연 측정 값: F → ok (ack_ms), D 간격 (d_gap_ms), 추론 (model.ms), 반복 (loop_ms), 서버 신호 왕복, event ts_ms, 이벤트 바로 보내기"""
    import threading
    import time

    from edge.dog_link import DGap

    ag, dog, clock, events, states = make(spool, model=Det1([]))
    ag.dispatched = True   # E23
    ag.model.ms = 41.27
    st = ag.state()
    assert st["alive_ts_ms"] is None and st["alive_hold_ms"] is None and st["health"]["board"]["ack_ms"] is None
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 1.2)
    h = states[-1]["health"]
    assert h["board"]["ack_ms"] == 100, h["board"]          # 보낸 다음 걸음(0.1초)에 ok 처리
    assert h["model"]["ms"] == 41.3 and isinstance(h["pi"]["loop_ms"], float), h
    assert isinstance(h["board"]["d_gap_ms"], int), h["board"]

    # 서버 신호: ts(초)만 오면 × 1000, ts_ms가 오면 그대로. hold는 MQTT에서 받은 뒤 state까지
    ag.reporter.inbox.put(("alive", {"ts": 1763343312.4, "mode": "normal", "_rx": time.monotonic() - 0.25}))
    run(ag, clock, 1.1)
    assert states[-1]["alive_ts_ms"] == 1763343312400 and 250 <= states[-1]["alive_hold_ms"] < 2000, states[-1]
    ag.reporter.inbox.put(("alive", {"ts": 1, "ts_ms": 1763343312456, "mode": "normal"}))
    run(ag, clock, 1.1)
    assert states[-1]["alive_ts_ms"] == 1763343312456

    # D 간격: 받는 시각 기준, 최근 window초 중 가장 긴 것
    g = DGap(window=5.0, clock=lambda: 0.0)
    for t in (0.0, 0.05, 0.1, 0.4, 0.45):
        g.note(t)
    assert g.max_ms(0.5) == 300 and g.max_ms(5.42) == 50 and g.max_ms(100) is None

    # 반복: 오래 걸린 step이 loop_ms에 잡힘
    slow = ag._vision
    ag._vision = lambda now: (time.sleep(0.03), slow(now))
    run(ag, clock, 0.1)
    ag._vision = slow
    assert ag.loop_ms_max() >= 30, ag.loop_ms_max()

    # event ts_ms
    e = protocol.event("helmet", marker=3)
    assert e["ts"] == e["ts_ms"] // 1000 and isinstance(e["ts_ms"], int)

    # 보낼 이벤트가 생기면 보내는 스레드가 바로 깸 (0.3초씩 자지 않음)
    r = Reporter("B", spool_dir=spool / "wake")
    r.connected = True
    sent = threading.Event()
    r.flush_one = lambda: (r.outbox.clear(), sent.set(), True)[-1]
    th_ = threading.Thread(target=r._flush_loop, daemon=True)
    th_.start()
    time.sleep(0.05)                 # 스레드가 빈 통을 보고 기다리는 중
    t0 = time.perf_counter()
    r.report_event("helmet", marker=3)
    assert sent.wait(0.5), "이벤트를 안 보냄"
    assert time.perf_counter() - t0 < 0.2, time.perf_counter() - t0
    r.stop()
    th_.join(1)
    assert not th_.is_alive()


def check_led_id(spool):
    # 모듈이 모두 붙으면 LED에 로봇 이름(ROBOT_ID)을 한 번만 띄움
    ag, dog, clock, _, _ = make(spool)
    run(ag, clock, 0.5)
    leds = [c for c in dog.sent if c[0] == "L"]
    assert leds == [("L", "char", config.ROBOT_ID)], leds

    # 모듈(머리 카메라)이 빠지면 끄고, 돌아오면 다시 띄움
    dog.sent.clear()
    cam_latest = ag.cam.latest
    ag.cam.latest = lambda max_age=1.0: None
    run(ag, clock, 0.3)
    assert [c for c in dog.sent if c[0] == "L"] == [("L", "clear")], dog.sent

    # 모듈 미준비 상태에서 guide → normal이면 끔
    dog.sent.clear()
    ag.reporter.inbox.put(("cmd", protocol.command("guide", arrow="right")))
    run(ag, clock, 0.2)
    assert dog.sent[-1] == ("L", "arrow", "right")
    ag.reporter.inbox.put(("mode", {"mode": "normal"}))
    run(ag, clock, 0.2)
    assert dog.sent[-1] == ("L", "clear")

    # 카메라 복구 → 다시 로봇 이름
    dog.sent.clear()
    ag.cam.latest = cam_latest
    run(ag, clock, 0.3)
    assert [c for c in dog.sent if c[0] == "L"] == [("L", "char", config.ROBOT_ID)], dog.sent

    # 보드 재연결 시 LED를 다시 보냄
    dog.sent.clear()
    dog.opens += 1
    run(ag, clock, 0.2)
    assert [c for c in dog.sent if c[0] == "L"] == [("L", "char", config.ROBOT_ID)], dog.sent

    # 순찰 코스를 받으면 코스 글자(보드 그림 A · B)
    dog.sent.clear()
    ag.reporter.inbox.put(("cmd", protocol.command("patrol", role="B")))
    run(ag, clock, 0.2)
    assert [c for c in dog.sent if c[0] == "L"] == [("L", "arrow", "B")], dog.sent


def check_stability(spool):
    """heartbeat는 메인 반복이 살아 있을 때만, 포트 찾기·쓰기 실패에 안 죽음, 도크 출입 시간 상한,
    명령 실패 뒤 blocked 정리, 디스크 실패·깨진 outbox, hwcheck client id, 카메라 포트 다시 찾기"""
    import sys
    import threading
    import types

    from edge import camera, dog_link, ports
    from edge.dog_link import DogLink

    class Ser:
        def __init__(self, fail=None):
            self.lines, self.fail = [], fail

        def write(self, b):
            if self.fail:
                raise self.fail
            self.lines.append(b)

        def close(self):
            pass

    # heartbeat: 메인 반복이 돌기 전(None)·도는 중이면 보냄, MAIN_STALL_S 넘게 멈추면 끊음, 다시 돌면 다시 보냄
    link = DogLink(port="COMX")
    link.ser = Ser()
    t = 1000.0
    assert link._hb_once(False, now=t) is False and len(link.ser.lines) == 1          # 아직 안 돎 → 보냄
    link.main_beat = t
    link._last_tx = 0.0
    assert link._hb_once(False, now=t + 0.5) is False and len(link.ser.lines) == 2
    link._last_tx = 0.0
    assert link._hb_once(False, now=t + config.MAIN_STALL_S + 0.1) is True and len(link.ser.lines) == 2
    assert link.hb_paused == 1 and link._hb_once(True, now=t + config.MAIN_STALL_S + 0.3) is True and link.hb_paused == 1
    link.main_beat = t + 5
    link._last_tx = 0.0
    assert link._hb_once(True, now=t + 5.1) is False and len(link.ser.lines) == 3
    # 쓰기 시간 초과 → 보내기 실패, 포트 닫음 (dog-rx가 다시 엶)
    link.ser = Ser(fail=TimeoutError("Write timeout"))   # pyserial SerialTimeoutException 자리 (send는 모든 예외를 받음)
    assert link.send("S") is False and link.ser is None
    # agent 메인 반복이 돌 때마다 beat
    ag, dog, clock, events, _ = make(spool / "beat")
    b = dog.beats
    run(ag, clock, 0.5)
    assert dog.beats - b == 5

    # 포트 찾기 예외에도 _try_open이 예외를 내지 않음 · 열 때 write_timeout
    # CI에는 pyserial이 없음 (selfcheck는 표준 라이브러리만): _try_open의 import serial에 가짜 모듈을 줌
    saved_find, saved_serial = ports.find, sys.modules.get("serial")

    def boom():
        raise OSError("USB 목록 읽기 실패")

    opened = []

    class FakeSerial:
        def __init__(self):
            self.port = self.baudrate = self.timeout = self.write_timeout = None
            self.dtr = self.rts = True

        def open(self):
            opened.append(self.write_timeout)

    try:
        ports.find = boom
        auto = DogLink(port="auto")
        auto._try_open()
        assert auto.ser is None
        sys.modules["serial"] = types.SimpleNamespace(Serial=FakeSerial)
        fixed = DogLink(port="COMX")
        fixed._try_open()
        assert fixed.ser is not None and opened == [config.DOG_WRITE_TIMEOUT_S]
    finally:
        ports.find = saved_find
        if saved_serial is None:
            sys.modules.pop("serial", None)
        else:
            sys.modules["serial"] = saved_serial
    assert dog_link.ports is ports

    # 도크 들어가기: 15에서 꺾기가 끝나지 않고 DOCK_IN_MAX_S를 넘으면 안전 정지 hold dock
    saved = config.DOCK_IN_MAX_S, config.DOCK_OUT_MAX_S
    config.DOCK_IN_MAX_S, config.DOCK_OUT_MAX_S = 3.0, 4.0
    try:
        ag, dog, clock, events, _ = make(spool / "dock")
        ag.reporter.inbox.put(("cmd", protocol.command("dock")))
        run(ag, clock, 0.2)
        for m in (12, config.DOCK_MARKER):
            dog.inject("E", 1, "color", m)
            run(ag, clock, 0.2)
        assert ag.dock_phase == "in" and ag.turn
        run(ag, clock, 2.5)
        assert ag.status == "dock" and ag.hold is None          # 아직 상한 안
        run(ag, clock, 1.0)
        assert ag.status == "idle" and ag.hold == "dock" and ag.resume_to == "dock" and dog.sent[-1] == ("S",)
        # 막혀 서 있던 시간은 세지 않음: 다시 출발하면 새로, 막힌 동안은 안 셈
        ag.reporter.inbox.put(("cmd", protocol.command("resume")))
        run(ag, clock, 0.2)
        assert ag.status == "dock" and ag.hold is None and ag.dock_moved < 0.5
        # (꺾기는 안전 정지로 지워짐 → 사각형 걷기로 봄) 앞 로봇에 닿아 줄에 섬
        dog.sonar = 10.0
        run(ag, clock, 0.4)
        assert ag.status == "idle" and ag.dock_phase == "queue"
        # 줄에서 나가기: 막혀 서 있던 시간은 세지 않음
        dog.sonar = 60.0
        ag.reporter.inbox.put(("cmd", protocol.command("patrol", role="A")))
        run(ag, clock, 2.0)
        assert ag.dock_phase == "out" and ag.status == "patrol"
        dog.sonar = 10.0
        run(ag, clock, 0.4)
        assert ag.status == "blocked"
        moved = ag.dock_moved
        run(ag, clock, 5.0)
        assert ag.status == "blocked" and ag.dock_moved == moved
        dog.sonar = 60.0
        run(ag, clock, 0.2)
        assert ag.status == "patrol" and ag.hold is None
        # 12를 못 읽고 걸은 시간이 DOCK_OUT_MAX_S를 넘으면 안전 정지
        run(ag, clock, 1.0)
        assert ag.hold is None
        run(ag, clock, 1.0)
        assert ag.status == "idle" and ag.hold == "dock" and ag.dock_phase == "out", (ag.status, ag.hold, ag.dock_moved)
    finally:
        config.DOCK_IN_MAX_S, config.DOCK_OUT_MAX_S = saved

    # 막힘 중 resume이 실패하면 blocked를 지움 → 10초 뒤 가짜 '사람 장애물' 보고가 안 나감
    ag, dog, clock, events, _ = make(spool / "cant")
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 0.3)
    ag.status = "blocked"
    ag.blocked = {"since": clock.t, "person": True, "reported": False, "turn": None}
    ag.board.commands = ["V"]                               # 보드가 F를 지원하지 않음 → 걸을 수 없음
    ag.on_command(protocol.command("resume"))
    assert ag.status == "idle" and ag.blocked is None and ag.hold == "not_ready"
    run(ag, clock, 12.0)
    assert not [e for e in events if e[0] == "obstacle"], events

    # 보낼 통: 디스크에 못 써도 예외 없이 이벤트는 메모리에서 계속, 사진은 빼고
    r = Reporter("B", spool_dir=spool / "disk")
    r.outbox_file = spool / "disk" / "없는폴더" / "outbox.jsonl"
    r.photo_dir = spool / "disk" / "photos.jsonl"           # 폴더가 아니라 파일 → 사진 저장 실패
    r.photo_dir.write_text("", encoding="utf-8")
    assert r.report_event("flame", jpeg=SOI + b"f" + EOI, marker=3) is None
    assert r.save_failed and r.outbox[-1]["type"] == "flame" and "_photo_file" not in r.outbox[-1]
    assert r.flush_one(publish=lambda t, p: True) and not r.outbox and not r.photos
    # 보내는 스레드는 예외에도 안 죽음
    r2 = Reporter("B", spool_dir=spool / "thread")
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("일부러")
        r2.outbox.clear()
        r2._closing.set()
        return True

    r2.outbox, r2.connected, r2.flush_one = [{"type": "helmet"}], True, flaky
    th = threading.Thread(target=r2._flush_loop, daemon=True)
    th.start()
    th.join(5)
    assert not th.is_alive() and len(calls) == 2
    # 깨진 outbox: 읽을 수 있는 줄만 남기고 원래 파일은 .bad-시각으로
    d = spool / "bad"
    d.mkdir(parents=True)
    good = protocol.event("helmet", marker=3)
    (d / "outbox.jsonl").write_bytes((json.dumps(good) + "\n{깨짐\n3\n").encode("utf-8") + b"\xff\xfe\n")
    r3 = Reporter("B", spool_dir=d)
    assert r3.outbox == [good] and len(list(d.glob("outbox.jsonl.bad-*"))) == 1
    assert Reporter("B", spool_dir=d).outbox == [good]
    # MQTT client id: 운영은 potent-edge-로봇, hwcheck는 따로
    assert r3.client_id == "potent-edge-B" and Reporter("B", spool_dir=d, client_id="x").client_id == "x"

    # 카메라: auto면 다시 찾고, 적은 포트는 그대로
    saved_cam = ports.cam_port
    found = iter(["/dev/ttyACM0", "/dev/ttyACM1"])
    try:
        ports.cam_port = lambda: next(found)
        c = camera.Camera("auto")
        assert c.port == "/dev/ttyACM0"
        c._refind()
        assert c.port == "/dev/ttyACM1"
        fixed = camera.Camera("/dev/ttyACM5")
        fixed._refind()
        assert fixed.port == "/dev/ttyACM5"
    finally:
        ports.cam_port = saved_cam


def check_calib(spool):
    """바닥 카메라 각도 맞추는 동안 hold calib로 멈추고 출발을 막음, 끝나면 전 hold로 되돌림"""
    flag = Path(config.FLOOR_CALIB_FLAG)
    ag, dog, clock, events, states = make(spool)
    dog.bat, dog.sonar = 7400, 50.0
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 1.2)
    assert ag.status == "patrol"

    flag.touch()   # 걷는 중 각도 맞추기 시작 → 섬
    run(ag, clock, 0.2)
    assert ag.status == "idle" and ag.hold == "calib" and states[-1]["hold"] == "calib"
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))   # 서버 · 관리자가 출발시켜도 안 걸음
    run(ag, clock, 0.5)
    assert ag.status == "idle" and ag.hold == "calib"

    flag.unlink()   # 끝 → 풀림 (전 hold None), 서버가 다시 내보낼 수 있음
    run(ag, clock, 0.2)
    assert ag.hold is None and states[-1]["hold"] is None
    ag.reporter.inbox.put(("cmd", protocol.command("patrol")))
    run(ag, clock, 1.2)
    assert ag.status == "patrol"

    # view.py가 죽어 표시 파일이 안 바뀌면 FLOOR_CALIB_STALE_S 뒤 풀림
    flag.touch()
    run(ag, clock, 0.2)
    assert ag.hold == "calib"
    old = time.time() - config.FLOOR_CALIB_STALE_S - 1
    os.utime(flag, (old, old))
    run(ag, clock, 0.2)
    assert ag.hold is None
    flag.unlink()

    # 각도 맞추는 중 관리자 stop → 끝나도 stop은 남음 (사람이 풂)
    flag.touch()
    run(ag, clock, 0.2)
    ag.reporter.inbox.put(("cmd", protocol.command("stop")))
    run(ag, clock, 0.2)
    flag.unlink()
    run(ag, clock, 0.2)
    assert ag.hold == "stop"


if __name__ == "__main__":
    import logging

    logging.disable(logging.WARNING)  # 일부러 낸 오류 기록은 숨김 (결과만 "edge ok")
    with tempfile.TemporaryDirectory() as d:
        config.FLOOR_CALIB_FLAG = str(Path(d) / "floor-calib")   # 이 기기에서 view.py가 각도를 맞추는 중이어도 시험에 안 섞이게
        check_parts()
        check_reporter(Path(d) / "r")
        check_messages(Path(d) / "m")
        check_agent(Path(d) / "a")
        check_led_id(Path(d) / "led")
        check_patrol(Path(d) / "p")
        check_turn(Path(d) / "t")
        check_k(Path(d) / "k")
        check_server(Path(d) / "s")
        check_health(Path(d) / "h")
        check_web(Path(d) / "w")
        check_logs(Path(d) / "l")
        check_latency(Path(d) / "lat")
        check_calib(Path(d) / "cal")
        logging.disable(logging.ERROR)  # 디스크 실패 · 보내기 스레드 예외 시험은 일부러 ERROR를 냄
        check_stability(Path(d) / "stab")
    print("edge ok")
