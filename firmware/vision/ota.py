"""비전 모듈 펌웨어 굽기 · Wi-Fi 더하기를 Wi-Fi로 한다 (USB · 빌드 도구 없이, PC · Pi 같음).

  python firmware/vision/ota.py --setup [포트]   처음 한 번 (USB): 열쇠를 만들어 모듈과 .env VISION_OTA_KEY에 넣고,
                                                 모듈에 Wi-Fi가 없으면 Wi-Fi 이름 · 비밀번호를 물어 넣음
  python firmware/vision/ota.py                  저장소의 patrol_cam.bin을 Wi-Fi로 구움
  python firmware/vision/ota.py --host 192.168.0.57 --bin 파일.bin
  python firmware/vision/ota.py --wifi "이름" 비밀번호   모듈에 Wi-Fi 더하기 (최대 4개, 지금 연결은 그대로)
  python firmware/vision/ota.py --wifi           저장한 Wi-Fi 이름 보기

patrol_cam.bin은 0x0부터 굽는 통 파일이다. 파티션 표(0x8000)에서 앱 칸을 찾아 앱 이미지만 잘라 POST /update로 보낸다.
모듈은 빈 칸에 받아 검증한 뒤에만 바꿔 켜므로 중간에 끊겨도 원래 펌웨어로 켜진다. 기준 밝기 · Wi-Fi · 열쇠는 그대로.
주소를 안 주면 .env의 VISION_URL 호스트, 없으면 patrol-cam.local. 열쇠는 .env의 VISION_OTA_KEY.
"""
import argparse
import hashlib
import os
import re
import secrets
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PART_TABLE = 0x8000  # ESP32 파티션 표 위치 (arduino-cli merged.bin 기준)


def app_offset(merged):
    """파티션 표에서 첫 앱 칸(type 0)의 시작 주소"""
    for i in range(PART_TABLE, PART_TABLE + 0xC00, 32):
        magic, ptype, _sub, off, _size = struct.unpack_from("<HBBII", merged, i)
        if magic != 0x50AA:
            break
        if ptype == 0:
            return off
    raise ValueError("파티션 표에 앱 칸이 없음 (0x0부터 굽는 통 파일인지 확인)")


def image_len(data):
    """ESP 앱 이미지 길이. 세그먼트 · 체크섬 · 뒤에 붙은 SHA-256까지 확인하고, 틀리면 ValueError"""
    if len(data) < 24 or data[0] != 0xE9:
        raise ValueError("앱 이미지 머리(0xE9)가 아님")
    pos, check = 24, 0xEF
    for _ in range(data[1]):
        _addr, n = struct.unpack_from("<II", data, pos)
        seg = data[pos + 8:pos + 8 + n]
        if len(seg) != n:
            raise ValueError("세그먼트가 파일보다 김")
        for b in seg:
            check ^= b
        pos += 8 + n
    pos += 15 - pos % 16  # 16바이트 경계 바로 앞까지 0으로 채운 뒤 체크섬 1바이트
    if data[pos] != check:
        raise ValueError("체크섬이 안 맞음")
    pos += 1
    if data[23]:  # 뒤에 SHA-256이 붙음
        if hashlib.sha256(data[:pos]).digest() != data[pos:pos + 32]:
            raise ValueError("SHA-256이 안 맞음")
        pos += 32
    return pos


def app_image(data):
    """통 파일(0x8000에 파티션 표)이면 앱 칸만 잘라 줌, 앱 파일(build/patrol_cam.ino.bin)이면 그대로"""
    off = app_offset(data) if data[PART_TABLE:PART_TABLE + 2] == b"\xaa\x50" else 0
    return data[off:off + image_len(data[off:])]


def host_from_env():
    from edge import config
    url = config._get("VISION_URL", "") or "http://patrol-cam.local/stream"
    return urllib.parse.urlparse(url).hostname


def request(host, path, key, data=None, timeout=120):
    """모듈 웹 서버에 열쇠를 붙여 보냄 (data가 있으면 POST). 답 본문을 돌려줌"""
    req = urllib.request.Request("http://%s%s" % (host, path), data=data, method="POST" if data is not None else "GET",
                                 headers={"X-Key": key, "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode(errors="replace").strip()
    except urllib.error.HTTPError as e:
        if e.code == 403:
            sys.exit("열쇠가 안 맞음. .env의 VISION_OTA_KEY를 확인하거나 USB로 ota.py --setup")
        if e.code == 404:
            sys.exit("모듈 펌웨어가 %s를 모름. 먼저 ota.py로 최신 펌웨어를 구우세요" % path)
        sys.exit("모듈이 거부함 (%d): %s" % (e.code, e.read().decode(errors="replace")))
    except (urllib.error.URLError, OSError) as e:
        sys.exit("모듈에 못 붙음 (%s): %s\n- 모듈이 같은 Wi-Fi에 있는지 (USB로 ota.py --setup)\n"
                 "- view.py가 Wi-Fi 영상을 받는 중이면 끄기 (모듈 웹 서버는 한 번에 요청 하나)\n"
                 "- patrol-cam.local이 안 풀리면 --host <모듈 IP>" % (host, getattr(e, "reason", e)))


def set_env(name, value, path=None):
    """.env의 name 줄을 value로 바꾸거나 맨 끝에 더함 (다른 줄 · 주석은 그대로)"""
    path = Path(path or ROOT / ".env")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    line = "%s=%s" % (name, value)
    new, n = re.subn(r"(?m)^%s=[^#\n]*?(\s*#.*)?$" % re.escape(name), lambda m: line + (m.group(1) or ""), text)
    if not n:
        new = text + ("" if text.endswith("\n") or not text else "\n") + line + "\n"
    path.write_text(new, encoding="utf-8")


def info(s, wait=3):
    s.write(b"STREAM 0\nINFO\n")
    end, buf = time.time() + wait, b""
    while time.time() < end:
        buf += s.read(4096)
        m = re.search(rb"INFO stream=[^\n]*", buf)
        if m:
            return m.group().decode(errors="replace")
    return ""


def setup(port):
    sys.path.insert(0, str(HERE))
    import view  # 모듈 포트 열기 · Wi-Fi 넣기는 view.py와 같게
    from edge import config

    if not port:
        sys.exit("비전 모듈 포트를 못 찾음. 모듈 USB를 꽂거나 포트를 주세요 (찾기: python -m edge.hwcheck ports)")
    from edge import ports

    dog = ports.resolve(config.DOG_PORT, "dog")
    if dog and os.path.realpath(port) == os.path.realpath(dog):
        sys.exit("%s는 MechDog 보드 포트입니다. 비전 모듈 포트를 확인하세요" % port)
    key = config._get("VISION_OTA_KEY", "") or secrets.token_hex(16)  # 32자, 이미 있으면 그대로
    s = view.open_port(port)
    try:
        s.write(("OTAKEY %s\n" % key).encode())
        time.sleep(0.5)
        line = info(s)
    finally:
        s.close()
    if not line:
        sys.exit("모듈이 INFO에 답하지 않음 (patrol_cam 펌웨어인지, 포트가 맞는지 확인)")
    set_env("VISION_OTA_KEY", key)
    print("열쇠를 모듈과 %s에 넣음 (다른 PC에서 구우려면 그 .env에도 같은 값)" % (ROOT / ".env"))
    print(line)
    if " nets=0" in line or "wifi=off" in line:
        if not sys.stdin.isatty():
            sys.exit("모듈에 저장된 Wi-Fi가 없습니다. 터미널에서 python firmware/vision/view.py --wifi")
        print("모듈에 저장된 Wi-Fi가 없습니다. 이 기기와 같은 Wi-Fi를 넣습니다.")
        view.set_wifi(port)


def selftest():
    data = (HERE / "patrol_cam.bin").read_bytes()
    app = app_image(data)
    assert app[0] == 0xE9 and 0 < len(app) < len(data), len(app)
    assert app_image(app) == app  # 앱 파일을 주면 그대로
    bad = bytearray(app)
    bad[100] ^= 1
    try:
        image_len(bytes(bad))
        raise AssertionError("깨진 이미지를 못 거름")
    except ValueError:
        pass
    p = Path(tempfile.mkdtemp()) / ".env"
    p.write_text("A=1\nVISION_OTA_KEY=   # 열쇠\nB=2", encoding="utf-8")
    set_env("VISION_OTA_KEY", "k1", p)
    set_env("NEW", "v", p)
    assert p.read_text(encoding="utf-8") == "A=1\nVISION_OTA_KEY=k1   # 열쇠\nB=2\nNEW=v\n", p.read_text(encoding="utf-8")
    p.unlink()
    print("ota selftest ok (앱 %d바이트)" % len(app))


def main(args):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", nargs="?", help="--setup 때 모듈 USB 포트 (없으면 .env VISION_PORT)")
    ap.add_argument("--setup", action="store_true", help="처음 한 번 USB로: 열쇠 · Wi-Fi 넣기")
    ap.add_argument("--host", help="모듈 주소 (없으면 VISION_URL 호스트, 그것도 없으면 patrol-cam.local)")
    ap.add_argument("--bin", default=str(HERE / "patrol_cam.bin"))
    ap.add_argument("--wifi", nargs="*", metavar=("이름", "비밀번호"), help="Wi-Fi 더하기 (값 없이 주면 저장한 이름 보기)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(args)
    if a.selftest:
        return selftest()
    sys.path.insert(0, str(ROOT))
    from edge import config  # .env를 읽음

    if a.setup:
        from edge import ports

        return setup(a.port or ports.resolve(config.VISION_PORT, "vision"))
    key = config._get("VISION_OTA_KEY", "")
    if not key:
        sys.exit(".env에 VISION_OTA_KEY가 없습니다. 모듈 USB를 꽂고 python firmware/vision/ota.py --setup")
    host = a.host or host_from_env()
    if a.wifi is not None:
        if len(a.wifi) == 2:
            print("Wi-Fi 더하기 %s → %s: %s" % (a.wifi[0], host, request(host, "/wifi", key, ("%s\t%s" % tuple(a.wifi)).encode(), 15)))
            time.sleep(1)  # 모듈 loop()가 저장한 뒤 목록을 봄
        elif a.wifi:
            sys.exit("--wifi \"이름\" 비밀번호 (열린 Wi-Fi면 비밀번호 자리에 \"\")")
        print("저장한 Wi-Fi (앞부터 시도):\n" + request(host, "/wifi", key, timeout=15))
        return
    app = app_image(Path(a.bin).read_bytes())
    print("Wi-Fi로 굽기: %s (앱 %d KB) → %s" % (Path(a.bin).name, len(app) // 1024, host))
    t = time.time()
    # 보내기 전체에 걸리는 시간 제한이라 넉넉히 (신호 -70 dBm에서 1 MB에 2분 넘게 걸림, 2026-12-01 로봇 D)
    print("모듈 답:", request(host, "/update", key, app, timeout=600), "(%.0f초). 모듈이 다시 켜집니다" % (time.time() - t))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
