"""주행 테스트: 서버 PC에서 로봇 여러 대를 원하는 순서 · 코스로 내보내고 상태를 본다. 대수는 정해 두지 않는다.

  python tools/drive-test/fleet_run.py C=A B=B                 # C를 A 코스로, C가 도크 길을 빠지면 B를 B 코스로
  python tools/drive-test/fleet_run.py C=A B=B --force         # 서버의 도크 줄 · 도크 길 · 예약 검사를 넘김
  python tools/drive-test/fleet_run.py D=A --forget --restart-pi   # 서버 · Pi의 마커 기억을 지우고 출발
  python tools/drive-test/fleet_run.py B=B --gap 0 C=A         # 옵션 위치는 상관없음. --gap 0이면 한꺼번에

순서: 기억 지우기(--forget, --restart-pi) → 전체 정지 풀기 → 도크 줄(--dock-order) → 앞에서부터 한 대씩 출발.
다음 로봇은 --gap dock(기본)이면 앞 로봇이 도크 길(12-15)을 빠진 뒤, 숫자면 그 초 뒤에 보낸다.
앞 로봇이 정지 이유(hold)와 함께 서면 다음 로봇을 보내지 않는다 (--keep-going이면 그래도 보냄).
서버가 거절하면 이유를 찍고 멈춘다 (--force면 강제 출발: 서버 POST /robots/…/patrol?force=true).
끝나면(Ctrl-C · --for) 이번에 내보낸 로봇에 stop을 보낸다 (--no-stop이면 안 보냄).
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
from fleet_client import Client, admin_password, line, pairs  # noqa: E402
from watch import printer  # noqa: E402

DOCK = 15
DOCK_WAY = (12, 15)   # 도크 길. 이 밖의 마커를 읽으면 도크 길을 빠진 것


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def left_dock(s):
    return s.get("marker") not in (None,) + DOCK_WAY and s.get("dock_phase") is None


def held(s):
    """정지 이유가 붙은 정지. 교통 정리의 wait과 꺾기 끝의 짧은 멈춤은 아님"""
    return s.get("hold") not in (None, "wait")


def restart_pi(robot, host_fmt):
    host = host_fmt.format(r=robot.lower(), R=robot)
    log(robot, "Pi 에이전트 다시 켬 (%s)" % host)
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host,
                        "sudo systemctl restart potent-edge"], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise RuntimeError("%s 다시 켜기 실패: %s" % (host, (r.stderr or r.stdout).strip()[:200]))


def start(c, robot, role, force):
    role = role or c.state(robot).get("role")
    if not role:
        return False, "코스가 없음: %s=A처럼 주세요" % robot
    params = {"role": role}
    if force:
        params["force"] = "true"
    return c.try_post("/robots/%s/patrol" % robot, **params)


def run(c, todo, a):
    names = [r for r, _ in todo]
    if not c.wait_for(lambda: all(c.state(r).get("online") for r in names), 10):
        missing = [r for r in names if not c.state(r).get("online")]
        raise RuntimeError("서버에 안 붙은 로봇: " + ", ".join(missing))
    if a.restart_pi:
        for r in names:
            restart_pi(r, a.pi_host)
        # 에이전트가 빨리 다시 켜지면 서버는 끊김(7초)을 못 봐서, 바로 보면 다시 켜지기 전 state로 붙어 있다고 봄.
        # 보드 · 카메라를 다시 잡을 때까지 기다린 뒤에 봄
        time.sleep(10)
        if not c.wait_for(lambda: all(c.state(r).get("online") for r in names), 30):
            raise RuntimeError("Pi를 다시 켠 뒤 30초 안에 안 붙음")
    if a.forget or a.restart_pi:
        log("서버 기억 지움", c.post("/fleet/forget", {"robots": names})["forgot"])
    if c.halted or c.status().get("halted"):
        c.post("/fleet/stop", {"on": False})
        log("전체 정지 풂")
    if a.dock_order:
        log("도크 줄", c.post("/fleet/dock_order", {"order": a.dock_order.split(",")})["dock_line"])
    sent = []
    for i, (robot, role) in enumerate(todo):
        if i:
            prev = todo[i - 1][0]
            t0 = time.time()
            while True:
                s = c.state(prev)
                if held(s) and not a.keep_going:
                    log("%s가 섬 (%s) → %s 안 보냄. 남은 것: %s" % (prev, s.get("hold"), robot,
                                                             " ".join("%s=%s" % p for p in todo[i:])))
                    return sent
                if a.gap == "dock" and left_dock(s) or a.gap != "dock" and time.time() - t0 >= float(a.gap):
                    break
                time.sleep(0.2)
        ok, why = start(c, robot, role, a.force)
        if not ok:
            log("%s 출발 거절: %s%s" % (robot, why, "" if a.force else " (--force로 넘김)"))
            return sent
        sent.append(robot)
        log("%s 출발 → %s 코스%s" % (robot, role or c.state(robot).get("role"), " (강제)" if a.force else ""))
    return sent


def selfcheck():
    """진짜 서버(브로커 없이)와 가짜 Pi 세 대(B, C, D, 도크 줄)로 출발 순서 · 서버 거절 · 강제 출발 · 끝 stop을 본다"""
    import argparse as _a
    import socket
    import threading

    import uvicorn

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    from common import protocol
    from server.api import Server, create_app

    srv = Server(mqtt=False, auto_start=False)
    pis = {r: {"status": "idle", "hold": None, "marker": DOCK, "phase": None, "path": [], "role": None}
           for r in ("B", "C", "D")}
    run_flag = {"on": True}

    def publish(topic, msg, qos=1, own=False):   # 가짜 Pi: 명령을 받으면 상태를 바꿈
        srv.sent.append((topic, msg))
        t = protocol.parse_topic(topic)
        if not t or t[0] not in pis or t[1] != "cmd":
            return
        p = pis[t[0]]
        if msg["cmd"] == "patrol":
            p.update(status="patrol", hold=None, role=msg.get("role"), phase="out", path=[DOCK, 12, 11, 10])
        elif msg["cmd"] in ("stop", "wait"):
            p.update(status="idle", hold=msg["cmd"])
        elif msg["cmd"] == "resume":
            p.update(status="patrol", hold=None)
    srv.publish = publish

    def fake_pis():
        while run_flag["on"]:
            for r, p in pis.items():
                if p["status"] == "patrol" and p["path"]:
                    p["marker"] = p["path"].pop(0)
                    if p["marker"] != DOCK:
                        p["phase"] = None
                srv.on_mqtt("potent/%s/state" % r, protocol.pack({
                    "marker": p["marker"], "status": p["status"], "hold": p["hold"], "battery": 90,
                    "role": p["role"], "dock_phase": p["phase"]}))
            time.sleep(0.25)

    th = threading.Thread(target=fake_pis, daemon=True)
    th.start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(create_app(srv), host="127.0.0.1", port=port, log_level="warning"))
    wt = threading.Thread(target=web.run, daemon=True)
    wt.start()
    while not web.started:
        time.sleep(0.05)
    url = "http://127.0.0.1:%d" % port
    opts = dict(force=False, gap="dock", keep_going=False, forget=False, restart_pi=False, dock_order="C,B,D")

    def go(todo, **kw):
        c = Client(url)
        c.watch()
        try:
            return run(c, todo, _a.Namespace(**{**opts, **kw}))
        finally:
            c.close()
    try:
        # 1) C를 A로, C가 도크 길을 빠지면 B를 B로 (대수는 주는 만큼)
        assert go([("C", "A"), ("B", "B")]) == ["C", "B"]
        assert ("potent/C/cmd", {"cmd": "patrol", "role": "A"}) in srv.sent
        # 2) 처음부터: D가 도크 길에 있는 동안 C를 보내면 서버가 거절 → 멈춤. --force면 나감
        for p in pis.values():
            p.update(status="idle", hold=None, marker=DOCK, phase=None, path=[], role=None)
        time.sleep(0.6)
        srv.forget()
        srv.fleet.roles.clear()
        assert go([("D", "B"), ("C", "A")], gap="0", dock_order="D,C,B") == ["D"]
        assert go([("C", "A")], force=True, dock_order=None) == ["C"]
        assert any(t == "potent/C/cmd" and m.get("role") == "A" for t, m in srv.sent)
        # 3) 다음 로봇을 보내는 판단: 정지 이유가 붙은 정지만 섬으로 봄, 도크 길(12-15) 밖 마커를 읽어야 빠진 것
        assert held({"hold": "line"}) and not held({"hold": "wait"}) and not held({"hold": None})
        assert not left_dock({"marker": 12, "dock_phase": None}) and not left_dock({"marker": 11, "dock_phase": "out"})
        assert left_dock({"marker": 11, "dock_phase": None})
        assert pairs(["C=a", "B"]) == [("C", "A"), ("B", None)]
        for bad in (["C=Z"], ["C=A", "C=B"]):
            try:
                pairs(bad)
                raise AssertionError(bad)
            except ValueError:
                pass
    finally:
        web.should_exit = True
        run_flag["on"] = False
        wt.join(10)
        th.join(2)
    print("drive-test fleet_run ok")
    return 0


def main():
    if sys.argv[1:] == ["--selfcheck"]:
        return selfcheck()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pairs", nargs="*", help="로봇=코스, 보낼 순서대로 (예: C=A B=B). 안 주면 서버에 붙은 로봇 전부를 지금 코스로")
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--force", action="store_true", help="서버의 도크 줄 · 도크 길 · 예약 검사를 넘겨 강제 출발")
    ap.add_argument("--gap", default="dock", help="다음 로봇을 보낼 때: dock(앞 로봇이 도크 길을 빠진 뒤) 또는 초")
    ap.add_argument("--keep-going", action="store_true", help="앞 로봇이 서도 다음 로봇을 보냄")
    ap.add_argument("--forget", action="store_true", help="출발 전에 서버의 마커 · 역할 · 예약 기억을 지움")
    ap.add_argument("--restart-pi", action="store_true", help="출발 전에 Pi 에이전트를 다시 켜 Pi의 마커 기억도 지움 (ssh)")
    ap.add_argument("--pi-host", default="robot-{r}", help="Pi ssh 호스트 이름 틀 ({r}: 소문자 로봇 이름, 기본 robot-{r})")
    ap.add_argument("--dock-order", help="도크 줄 순서를 맨 앞부터 다시 정함 (예: C,B,D). 실제로 선 순서와 같게")
    ap.add_argument("--record", help="/ws로 받은 것 전부를 이 jsonl에 덧붙임")
    ap.add_argument("--for", dest="secs", type=float, help="이 시간(초) 뒤 끝 (안 주면 Ctrl-C까지)")
    ap.add_argument("--no-stop", action="store_true", help="끝날 때 stop을 보내지 않음")
    a = ap.parse_intermixed_args()
    if a.gap != "dock":
        try:
            float(a.gap)
        except ValueError:
            ap.error("--gap은 dock 또는 초")
    try:
        todo = pairs(a.pairs)
    except ValueError as e:
        ap.error(str(e))

    c = Client(a.server, admin_password())
    on_change, on_event = printer(set())
    c.watch(on_change, on_event, record=a.record)
    if not todo:
        todo = [(r, role) for r, role in c.online_robots()]
        if not todo:
            c.close()
            ap.error("서버에 붙은 로봇이 없음")
    log("순서:", " → ".join("%s=%s" % (r, role or "지금 코스") for r, role in todo))
    sent = []
    try:
        sent = run(c, todo, a)
        end = time.time() + a.secs if a.secs else None
        while end is None or time.time() < end:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log("멈춤:", e)
    finally:
        if sent and not a.no_stop:
            for r in sent:
                ok, why = c.try_post("/robots/%s/cmd" % r, {"cmd": "stop"})
                log(r, "stop" if ok else "stop 실패: %s (직접 세우세요)" % why)
        for r, _ in todo:
            if c.state(r):
                log("끝", line(c.state(r)))
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
