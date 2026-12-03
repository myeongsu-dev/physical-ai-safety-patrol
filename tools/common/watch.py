"""서버 상태 보기 · 기록. 로봇 상태가 바뀔 때마다 한 줄, 새 경보도 한 줄. 명령은 보내지 않는다.

  python tools/common/watch.py [--server http://localhost:8000] [--robots B,C] [--record ws.jsonl] [--for 초]

--robots를 안 주면 서버에 붙은 로봇 전부. --record는 /ws로 받은 것 전부를 받은 시각과 jsonl로 (나중에 되짚기용).
Ctrl-C나 --for가 끝나면 기록도 닫고 끝난다.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fleet_client import Client, admin_password, line  # noqa: E402


def printer(robots, out=print):
    def on_change(s, changed):
        if not robots or s["robot"] in robots:
            out("%s %s  (%s)" % (time.strftime("%H:%M:%S"), line(s), ",".join(changed)), flush=True)

    def on_event(e):
        if not robots or e.get("robot") in robots:
            out("%s 경보 #%s %s %s mk=%s" % (time.strftime("%H:%M:%S"), e.get("id"), e.get("robot"), e.get("type"),
                                           e.get("marker")), flush=True)
    return on_change, on_event


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--robots", default="", help="볼 로봇 (쉼표로). 비우면 전부")
    ap.add_argument("--record", help="/ws로 받은 것 전부를 이 jsonl에 덧붙임")
    ap.add_argument("--for", dest="secs", type=float, help="이 시간(초) 뒤 끝 (안 주면 Ctrl-C까지)")
    a = ap.parse_args()
    robots = {r.strip() for r in a.robots.split(",") if r.strip()}
    c = Client(a.server, admin_password())
    on_change, on_event = printer(robots)
    c.watch(on_change, on_event, record=a.record)
    try:
        end = time.time() + a.secs if a.secs else None
        while end is None or time.time() < end:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
