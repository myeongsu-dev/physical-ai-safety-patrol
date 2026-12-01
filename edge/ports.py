"""USB 장치 포트를 알아서 찾기. .env에 DOG_PORT · VISION_PORT · CAM_PORT를 안 적거나 auto로 두면 여기서 찾는다.

- 머리 카메라(XIAO ESP32-S3)는 칩 내장 USB라 제조사 번호(0x303A)로 바로 안다.
- MechDog 보드와 바닥 비전 모듈은 같은 CH340(0x1A86:0x7523)이라 번호로는 못 가른다. 보드가 다시 켜지지 않게 연 뒤
  CMD|V|$를 보내 답하는 쪽이 보드, 남은 CH340이 비전 모듈. 비전 모듈은 이때 한 번 다시 켜질 수 있다(선 찾기는 켜지면 바로 돎).
- 다른 프로그램이 이미 연 CH340은 열지 않고 보드로 본다 (edge.agent가 돌고 있을 때 view.py · flash.py를 켜도 안 섞이게).
- 같은 장치 목록이면 다시 열어 보지 않는다 (보드를 못 찾아 다시 시도할 때마다 비전 모듈이 다시 켜지지 않게).
"""
import subprocess
import sys
import time

CH340 = (0x1A86, 0x7523)
ESPRESSIF = 0x303A
AUTO = ("", "auto")
RETRY_S = 30
_cache = {}  # CH340 목록 → (찾은 시각, {"dog", "vision"})


def _busy(dev):
    """Linux: 다른 프로그램이 연 포트인지 (Windows는 열 때 실패로 앎)"""
    if sys.platform == "win32":
        return False
    try:
        return subprocess.run(["fuser", dev], capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


def _answers_v(dev, baud=115200, wait=1.5):
    """보드처럼 CMD|V|$에 답하는지. 보드가 다시 켜지지 않게 연다 (edge/dog_link.py와 같게)"""
    import serial

    s = serial.Serial()
    s.port, s.baudrate, s.timeout = dev, baud, 0.2
    if sys.platform == "win32":
        s.dtr = s.rts = False
    try:
        s.open()
    except Exception:
        return None  # Windows에서 다른 프로그램이 연 포트
    try:
        s.reset_input_buffer()
        s.write(b"CMD|V|$\n")
        end, buf = time.time() + wait, b""
        while time.time() < end and b"CMD|V|" not in buf:
            buf += s.read(256)
        return b"CMD|V|" in buf
    finally:
        s.close()


def assign(ch340, busy, answers):
    """CH340 목록에서 보드 · 비전 모듈 고르기. answers(dev)는 True(보드) · False(아님) · None(못 엶)
    - 답한 포트는 언제나 보드. 쓰는 중 · 못 연 포트는 모름 (답한 보드가 없고 모름이 하나면 그것이 보드: edge.agent가 연 것)
    - 보드를 모르면 비전 모듈도 정하지 않음 (답이 늦은 보드를 비전 모듈로 잡아 굽기 · 열기로 재시작시키지 않게)"""
    dog, unknown, rest = None, [], []
    for dev in ch340:
        ok = None if dev in busy else answers(dev)
        if ok:
            dog = dog or dev
        elif ok is None:
            unknown.append(dev)
        else:
            rest.append(dev)
    if not dog and len(unknown) == 1:
        dog = unknown[0]
    return {"dog": dog, "vision": rest[0] if dog and len(rest) == 1 else None}


def find(comports=None):
    """{"dog", "vision", "cam"} 포트 (못 찾으면 None)"""
    if comports is None:
        from serial.tools import list_ports
        comports = list_ports.comports()
    ch340 = sorted(p.device for p in comports if (p.vid, p.pid) == CH340)
    key, now = tuple(ch340), time.monotonic()
    t, got = _cache.get(key, (None, None))
    # 보드를 못 찾았으면 RETRY_S 뒤 다시 (CH340은 USB 전원이라 보드 배터리를 나중에 켜도 목록이 안 바뀜)
    if got is None or (not got["dog"] and now - t > RETRY_S):
        got = assign(ch340, {d for d in ch340 if _busy(d)}, _answers_v)
        _cache.clear()
        _cache[key] = (now, got)
    return {**got, "cam": cam_port(comports)}


def cam_port(comports=None):
    """머리 카메라(Espressif USB). CH340은 열지 않음 (비전 모듈이 재시작되지 않게)"""
    if comports is None:
        from serial.tools import list_ports
        comports = list_ports.comports()
    cam = sorted(p.device for p in comports if p.vid == ESPRESSIF)
    return cam[0] if cam else None


def resolve(value, kind):
    """.env 값이 있으면 그대로, 비었거나 auto면 찾은 포트 (kind: dog · vision · cam)"""
    if value not in AUTO:
        return value
    return cam_port() if kind == "cam" else find()[kind]


def selftest():
    import types

    p = lambda dev, vid, pid: types.SimpleNamespace(device=dev, vid=vid, pid=pid)
    yes = {"/dev/ttyUSB1"}
    ans = lambda d: d in yes
    assert assign(["/dev/ttyUSB0", "/dev/ttyUSB1"], set(), ans) == {"dog": "/dev/ttyUSB1", "vision": "/dev/ttyUSB0"}
    # edge.agent가 보드를 연 채: 쓰는 중인 하나가 보드
    assert assign(["/dev/ttyUSB0", "/dev/ttyUSB1"], {"/dev/ttyUSB1"}, ans) == {"dog": "/dev/ttyUSB1", "vision": "/dev/ttyUSB0"}
    # view.py가 비전 모듈을 연 채: 답한 보드는 그대로 보드, 쓰는 중인 비전 포트는 모름
    assert assign(["/dev/ttyUSB0", "/dev/ttyUSB1"], {"/dev/ttyUSB0"}, ans) == {"dog": "/dev/ttyUSB1", "vision": None}
    # 보드가 답하지 않음(꺼짐 · 켜지는 중): 남은 CH340을 비전 모듈로 잡지 않음
    assert assign(["/dev/ttyUSB0"], set(), ans) == {"dog": None, "vision": None}
    assert assign(["/dev/ttyUSB0", "/dev/ttyUSB2"], set(), ans) == {"dog": None, "vision": None}
    assert assign(["COM3", "COM4"], set(), lambda d: None if d == "COM4" else False) == {"dog": "COM4", "vision": "COM3"}
    assert assign(["COM3", "COM4"], set(), lambda d: None if d == "COM3" else d == "COM4") == {"dog": "COM4", "vision": None}
    assert assign(["a", "b", "c"], {"b"}, lambda d: False)["vision"] is None  # 여럿이면 못 고름
    calls = []
    _cache.clear()
    global _answers_v, _busy
    real, _answers_v = _answers_v, lambda d: calls.append(d) or d == "/dev/ttyUSB1"
    real_busy, _busy = _busy, lambda d: False
    try:
        ports = [p("/dev/ttyUSB0", 0x1A86, 0x7523), p("/dev/ttyUSB1", 0x1A86, 0x7523), p("/dev/ttyACM0", 0x303A, 0x1001)]
        assert find(ports) == {"dog": "/dev/ttyUSB1", "vision": "/dev/ttyUSB0", "cam": "/dev/ttyACM0"}
        find(ports)
        assert len(calls) == 2, calls  # 같은 목록이면 다시 열어 보지 않음
        one, k = ports[:1], ("/dev/ttyUSB0",)  # 보드 배터리가 꺼져 있음
        calls.clear(); find(one); find(one)
        assert len(calls) == 1, calls  # 못 찾아도 RETRY_S 안에는 다시 열지 않음
        _cache[k] = (_cache[k][0] - RETRY_S - 1, _cache[k][1])
        find(one)
        assert len(calls) == 2, calls  # RETRY_S가 지나면 다시
        assert resolve("/dev/x", "dog") == "/dev/x"
    finally:
        _answers_v, _busy = real, real_busy
        _cache.clear()
    print("ports selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        for k, v in find().items():
            print("%-6s %s" % (k, v or "못 찾음"))
