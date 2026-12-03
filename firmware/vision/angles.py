"""바닥 카메라 각도를 여러 대 한 화면에 실시간으로 띄움. 계산은 view.py "카메라 각도 맞추기"와 같음.

  python firmware/vision/angles.py A=192.168.0.13 B=192.168.0.16 C=192.168.0.15 D=192.168.0.14
  → 0.3초마다 로봇별 각도 · 판정 · 조정 안내. 목표는 view.py의 AIM_DEG. Ctrl+C로 끝

모듈의 Wi-Fi 영상(/stream)을 직접 받는다. 모듈 하나에 영상 연결이 하나뿐이라 view.py와 함께 켜지 않는다.
"""
import io
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parent)]
import view  # noqa: E402
from edge.camera import split_jpegs  # noqa: E402

try:
    import cv2

    def gray(jpg):
        return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_GRAYSCALE)
except ImportError:  # opencv가 없는 PC: Pillow로
    from PIL import Image

    def gray(jpg):
        return np.asarray(Image.open(io.BytesIO(jpg)).convert("L"))


def watch(s, ip):
    while True:
        try:
            with urllib.request.urlopen(f"http://{ip}/stream", timeout=5) as r:
                buf, last = b"", 0.0
                while chunk := r.read1(65536):
                    frames, buf = split_jpegs(buf + chunk)
                    if frames and time.time() - last > 0.2:  # 초당 5번만 계산
                        last = time.time()
                        p = view.pitch(view.tape_rows(gray(frames[-1])))
                        s["kind"], s["title"], s["text"] = view.aim(p)
                        s["deg"] = p[0] if s["kind"] in ("good", "up", "down") else None
                        s["at"] = last
        except Exception as e:  # 모듈 꺼짐 · Wi-Fi 끊김: 1초 뒤 다시
            s.update(kind="", title="연결 안 됨", text=type(e).__name__, deg=None)
        time.sleep(1)


def main():
    cams = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
    if not cams:
        sys.exit(__doc__)
    state = {r: {"kind": "", "title": "연결 중", "text": "", "deg": None, "at": 0.0} for r in cams}
    for r, ip in cams.items():
        threading.Thread(target=watch, args=(state[r], ip), daemon=True).start()
    os.system("")  # Windows 콘솔에서 색 코드 켜기
    color = {"good": "\033[92m", "up": "\033[93m", "down": "\033[93m"}
    while True:
        out = [f"바닥 카메라 각도  목표 {view.AIM_DEG[0]}~{view.AIM_DEG[1]}°   {time.strftime('%H:%M:%S')}   (Ctrl+C 끝)", ""]
        for r, ip in cams.items():
            s = state[r]
            deg = f"{s['deg']:5.1f}°" if s["deg"] is not None else "  -   "
            old = "  (멈춤)" if s["at"] and time.time() - s["at"] > 3 else ""
            out += [f"{color.get(s['kind'], chr(27) + '[91m')}{r} ({ip})  {deg}  {s['title']}{old}\033[0m", f"    {s['text']}"]
        sys.stdout.write("\033[H\033[J" + "\n".join(out) + "\n")
        sys.stdout.flush()
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
