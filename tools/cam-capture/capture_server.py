"""전면 XIAO 카메라 무선 촬영 · 자동 라벨 저장 서버 (Pi 5에서 단독 실행)

보드·MQTT 없이 머리(전면) 카메라와 통합 모델(models/safety/)만 띄워
PC·스마트폰 브라우저에서 실시간 화면과 인식 상자를 보며 학습용 사진을 찍는다.

  python tools/cam-capture/capture_server.py                  # 기본 포트 8081, 저장 ~/captures
  python tools/cam-capture/capture_server.py --no-model       # 모델 추론 없이 원본 촬영만
  python tools/cam-capture/capture_server.py --selfcheck      # 가짜 카메라로 자가 점검

저장 형식:
  <out>/<session>/<tag>_<HHMMSS>_<mmm>.jpg   원본 JPEG (인식 상자 없는 깨끗한 원본)
  <out>/<session>/<tag>_<HHMMSS>_<mmm>.json  X-AnyLabeling 초안 (autolabel 켠 경우)
"""
import argparse
import io
import json
import logging
import re
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge import config
from edge.camera import Camera, FakeCamera, decode
from edge.detect import CLASSES, Detector

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cam-capture")

PAGE = Path(__file__).with_name("capture.html")
BOUNDARY = "frame"
SAFE_RE = re.compile(r"[^0-9A-Za-z가-힣_-]+")


def safe_name(s, default="shot"):
    cleaned = SAFE_RE.sub("_", (s or "").strip()).strip("_")
    return cleaned[:32] or default


def make_xlabel_json(img_name, width, height, dets, model_ver, is_bg=False):
    shapes = [] if is_bg else [
        {
            "review_status": "pending",
            "label": d["cls"],
            "score": round(float(d["conf"]), 3),
            "points": [
                [d["box"][0], d["box"][1]],
                [d["box"][2], d["box"][1]],
                [d["box"][2], d["box"][3]],
                [d["box"][0], d["box"][3]],
            ],
            "group_id": None,
            "description": "",
            "difficult": False,
            "shape_type": "rectangle",
            "flags": {},
            "attributes": {},
            "kie_linking": [],
        }
        for d in dets
    ]
    return {
        "version": "4.3.3",
        "flags": {"auto": model_ver or "none", "bg": bool(is_bg)},
        "checked": False,
        "shapes": shapes,
        "imagePath": img_name,
        "imageData": None,
        "imageHeight": int(height),
        "imageWidth": int(width),
        "description": "",
    }


class CaptureApp:
    def __init__(self, cam, det, out_dir, default_session=None, max_fps=12):
        self.cam = cam
        self.det = det
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.default_session = safe_name(default_session or datetime.now().strftime("%Y-%m-%d_front"), "session")
        self.max_fps = max(1, int(max_fps))

        self._stop = threading.Event()
        self._det_lock = threading.Lock()
        self._last_dets = {"ts": None, "dets": [], "size": None, "ms": None}
        self._fps_state = (0.0, 0, None)
        self._det_thread = None

    def start(self):
        self.cam.open()
        if self.det is not None and self.det.ready:
            self._det_thread = threading.Thread(target=self._det_loop, name="det", daemon=True)
            self._det_thread.start()

    def stop(self):
        self._stop.set()
        self.cam.close()

    def _det_loop(self):
        last_ts = None
        while not self._stop.is_set():
            f = self.cam.latest(max_age=2.0)
            if f is None or f.ts == last_ts:
                time.sleep(0.03)
                continue
            last_ts = f.ts
            img = f.image
            if img is None:
                continue
            h, w = img.shape[:2]
            try:
                dets = self.det(img)
                ser = [{"cls": d.cls, "conf": round(d.conf, 3), "box": [round(v, 1) for v in d.box]} for d in dets]
                with self._det_lock:
                    self._last_dets = {"ts": time.monotonic(), "dets": ser, "size": [w, h], "ms": round(self.det.ms or 0.0, 1)}
            except Exception:
                log.exception("추론 오류")
                time.sleep(0.5)

    def cam_fps(self):
        now = time.monotonic()
        n = getattr(self.cam, "frames", 0) or 0
        t0, n0, fps = self._fps_state
        if now - t0 >= 1.0:
            fps = round((n - n0) / (now - t0), 1) if t0 else None
            self._fps_state = (now, n, fps)
        return fps

    def session_dir(self, session=None):
        name = safe_name(session or self.default_session, self.default_session)
        return name, self.out_dir / name

    def list_sessions(self):
        out = []
        if self.out_dir.is_dir():
            for d in sorted(self.out_dir.iterdir(), reverse=True):
                if d.is_dir():
                    cnt = sum(1 for p in d.iterdir() if p.suffix.lower() == ".jpg")
                    out.append({"name": d.name, "count": cnt})
        if not any(x["name"] == self.default_session for x in out):
            out.insert(0, {"name": self.default_session, "count": 0})
        return out

    def recent_shots(self, session=None, limit=16):
        sname, sdir = self.session_dir(session)
        if not sdir.is_dir():
            return []
        jpgs = sorted((p for p in sdir.iterdir() if p.suffix.lower() == ".jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        out = []
        for p in jpgs[:limit]:
            jp = p.with_suffix(".json")
            n_boxes = None
            if jp.exists():
                try:
                    n_boxes = len(json.loads(jp.read_text(encoding="utf-8")).get("shapes", []))
                except Exception:
                    n_boxes = None
            out.append({"session": sname, "name": p.name, "has_json": jp.exists(), "boxes": n_boxes})
        return out

    def status(self, session=None):
        f = self.cam.latest(max_age=1e9)
        now = time.monotonic()
        with self._det_lock:
            ld = dict(self._last_dets)
        sname, sdir = self.session_dir(session)
        total = sum(1 for p in sdir.iterdir() if p.suffix.lower() == ".jpg") if sdir.is_dir() else 0
        size = ld["size"]
        if size is None and f is not None and f.image is not None:
            h, w = f.image.shape[:2]
            size = [w, h]
        return {
            "camera": {
                "port": getattr(self.cam, "port", "fake"),
                "frames": getattr(self.cam, "frames", 0),
                "fps": self.cam_fps(),
                "frame_age_s": round(now - f.ts, 2) if f else None,
                "size": size,
            },
            "model": {
                "ready": bool(self.det is not None and self.det.ready),
                "version": getattr(self.det, "version", None) if self.det else None,
                "imgsz": getattr(self.det, "imgsz", None) if self.det else None,
                "ms": ld["ms"],
                "dets": ld["dets"],
                "dets_age_s": round(now - ld["ts"], 2) if ld["ts"] is not None else None,
            },
            "session": sname,
            "count": total,
            "sessions": self.list_sessions(),
            "recent": self.recent_shots(sname),
        }

    def capture(self, tag="fire", autolabel=True, session=None):
        f = self.cam.latest(max_age=3.0)
        if f is None or not f.jpeg:
            return None, "카메라 영상 없음"
        jpeg = f.jpeg
        img = decode(jpeg)
        if img is None:
            return None, "JPEG 디코드 실패"
        h, w = img.shape[:2]
        sname, sdir = self.session_dir(session)
        sdir.mkdir(parents=True, exist_ok=True)

        tag_clean = safe_name(tag, "shot")
        ts_str = datetime.now().strftime("%H%M%S_%f")[:-3]
        img_name = f"{tag_clean}_{ts_str}.jpg"
        img_path = sdir / img_name
        img_path.write_bytes(jpeg)

        dets_out = []
        json_saved = False
        if autolabel:
            is_bg = tag_clean == "bg" or tag_clean.startswith("bg_")
            if not is_bg and self.det is not None and self.det.ready:
                dets = self.det(img)
                dets_out = [{"cls": d.cls, "conf": round(d.conf, 3), "box": [round(v, 1) for v in d.box]} for d in dets]
            doc = make_xlabel_json(img_name, w, h, dets_out, getattr(self.det, "version", None) if self.det else None, is_bg=is_bg)
            (sdir / (img_path.stem + ".json")).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
            json_saved = True

        total = sum(1 for p in sdir.iterdir() if p.suffix.lower() == ".jpg")
        return {
            "session": sname,
            "name": img_name,
            "width": w,
            "height": h,
            "bytes": len(jpeg),
            "json": json_saved,
            "boxes": len(dets_out),
            "dets": dets_out,
            "count": total,
        }, None

    def delete_shot(self, session, name):
        sname, sdir = self.session_dir(session)
        safe_f = Path(name).name
        if not safe_f.endswith(".jpg"):
            return False
        p = sdir / safe_f
        ok = False
        if p.exists():
            p.unlink()
            ok = True
        jp = p.with_suffix(".json")
        if jp.exists():
            jp.unlink()
        return ok

    def build_zip(self, session=None):
        sname, sdir = self.session_dir(session)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr(f"{sname}/classes.txt", "\n".join(CLASSES) + "\n")
            if sdir.is_dir():
                for p in sorted(sdir.iterdir()):
                    if p.suffix.lower() in (".jpg", ".json"):
                        zf.write(p, arcname=f"{sname}/{p.name}")
        return sname, buf.getvalue()


class _Handler(BaseHTTPRequestHandler):
    app = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype, extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        session = (qs.get("session") or [None])[0]
        try:
            if u.path in ("/", "/index.html"):
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/status":
                self._send_json(200, self.app.status(session))
            elif u.path == "/snapshot.jpg":
                f = self.app.cam.latest(max_age=5.0)
                if f and f.jpeg:
                    self._send(200, f.jpeg, "image/jpeg")
                else:
                    self._send(503, "카메라 영상 없음".encode("utf-8"), "text/plain; charset=utf-8")
            elif u.path == "/stream.mjpg":
                self._stream()
            elif u.path == "/api/download":
                sname, data = self.app.build_zip(session)
                self._send(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{sname}.zip"'})
            elif u.path.startswith("/thumb/"):
                parts = [unquote(x) for x in u.path[len("/thumb/"):].split("/") if x]
                if len(parts) == 2:
                    _, sdir = self.app.session_dir(parts[0])
                    fp = sdir / Path(parts[1]).name
                    if fp.is_file() and fp.suffix.lower() == ".jpg":
                        self._send(200, fp.read_bytes(), "image/jpeg")
                        return
                self._send(404, b"not found", "text/plain")
            else:
                self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        u = urlparse(self.path)
        try:
            if u.path == "/api/capture":
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n > 0 else b"{}"
                req = json.loads(raw.decode("utf-8") or "{}")
                res, err = self.app.capture(
                    tag=req.get("tag", "fire"),
                    autolabel=bool(req.get("autolabel", True)),
                    session=req.get("session"),
                )
                if err:
                    self._send_json(503, {"error": err})
                else:
                    self._send_json(200, res)
            else:
                self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_DELETE(self):
        u = urlparse(self.path)
        try:
            if u.path.startswith("/api/capture/"):
                parts = [unquote(x) for x in u.path[len("/api/capture/"):].split("/") if x]
                if len(parts) == 2 and self.app.delete_shot(parts[0], parts[1]):
                    self._send_json(200, {"ok": True})
                else:
                    self._send_json(404, {"error": "파일 없음"})
            else:
                self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        period, last_ts = 1.0 / self.app.max_fps, None
        while True:
            t = time.monotonic()
            f = self.app.cam.latest(max_age=2.0)
            if f is not None and f.ts != last_ts and f.jpeg:
                last_ts = f.ts
                jpeg = f.jpeg
                self.wfile.write(
                    b"--" + BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
                )
                self.wfile.flush()
            time.sleep(max(0.02, period - (time.monotonic() - t)))


def selfcheck():
    import urllib.request

    with tempfile.TemporaryDirectory() as tmp:
        app = CaptureApp(FakeCamera(), None, out_dir=tmp, default_session="test_sess")
        app.start()

        class H(_Handler):
            pass

        H.app = app
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"
            st = json.loads(urllib.request.urlopen(f"{base}/api/status", timeout=5).read())
            assert st["session"] == "test_sess" and st["count"] == 0, st

            req = urllib.request.Request(
                f"{base}/api/capture",
                data=json.dumps({"tag": "fire", "autolabel": True, "session": "test_sess"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            cap = json.loads(urllib.request.urlopen(req, timeout=5).read())
            assert cap["name"].startswith("fire_") and cap["json"] is True and cap["count"] == 1, cap

            zbytes = urllib.request.urlopen(f"{base}/api/download?session=test_sess", timeout=5).read()
            with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
                names = set(zf.namelist())
                assert f"test_sess/{cap['name']}" in names, names
                assert f"test_sess/{Path(cap['name']).stem}.json" in names, names
                assert "test_sess/classes.txt" in names, names

            dreq = urllib.request.Request(f"{base}/api/capture/test_sess/{cap['name']}", method="DELETE")
            dres = json.loads(urllib.request.urlopen(dreq, timeout=5).read())
            assert dres["ok"] is True
            st2 = json.loads(urllib.request.urlopen(f"{base}/api/status?session=test_sess", timeout=5).read())
            assert st2["count"] == 0, st2
            print("cam-capture selfcheck ok")
        finally:
            srv.shutdown()
            srv.server_close()
            app.stop()


def main():
    ap = argparse.ArgumentParser(description="전면 XIAO 카메라 무선 촬영 · 자동 라벨 저장 서버")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--cam", default=config.CAM_PORT, help="카메라 포트 (기본 .env CAM_PORT / auto)")
    ap.add_argument("--out", default=str(Path.home() / "captures"), help="사진 저장 폴더 (기본 ~/captures)")
    ap.add_argument("--session", default=None, help="기본 세션 폴더 이름 (기본 YYYY-MM-DD_front)")
    ap.add_argument("--imgsz", type=int, default=config.DETECT_IMGSZ, help="모델 입력 크기 (기본 .env DETECT_IMGSZ)")
    ap.add_argument("--fps", type=int, default=12, help="웹 스트림 최대 FPS")
    ap.add_argument("--no-model", action="store_true", help="모델 추론 끄고 원본 촬영만")
    ap.add_argument("--fake", action="store_true", help="가짜 카메라로 시험")
    ap.add_argument("--selfcheck", action="store_true", help="자가 점검 후 종료")
    a = ap.parse_args()

    if a.selfcheck:
        selfcheck()
        return

    cam = FakeCamera() if a.fake else Camera(a.cam)
    det = None if a.no_model else Detector(imgsz=a.imgsz)
    app = CaptureApp(cam, det, out_dir=a.out, default_session=a.session, max_fps=a.fps)
    app.start()

    class H(_Handler):
        pass

    H.app = app
    srv = ThreadingHTTPServer((a.host, a.port), H)
    srv.daemon_threads = True
    log.info("전면 카메라 촬영 서버 시작: http://0.0.0.0:%d (저장: %s, 모델: %s)",
             a.port, app.out_dir, (det.version if det and det.ready else "없음"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
        app.stop()


if __name__ == "__main__":
    main()
