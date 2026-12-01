"""edge 기록(로그) 설정. 진입점(agent.py main)에서 setup을 한 번 부른다.

- 루트는 WARNING, edge.* 는 INFO (-v면 DEBUG). 다른 라이브러리(ultralytics · paho 등)의 INFO는 안 나옴
- 형식: 날짜 · 밀리초 · 레벨 · 로거 이름 · 파일:줄 (로거 이름 edge.cam ↔ 파일 camera.py처럼 다를 수 있어서)
- 화면(stderr)에는 늘 찍는다. systemd(potent-edge.service)로 켜면 journald가 받아 자동 로테이션
- log_file을 주면(--log-file 또는 .env LOG_FILE) 크기로 돌려 쓰는 파일에도 남김. SSH로 직접 켤 때 쓴다
"""
import logging
import logging.handlers
from pathlib import Path

FORMAT = "%(asctime)s.%(msecs)03d %(levelname)s %(name)s %(filename)s:%(lineno)d %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"


def formatter():
    return logging.Formatter(FORMAT, DATEFMT)


def setup(verbose=False, log_file=None, max_mb=5, backups=3):
    """돌려주는 값: 파일 핸들러 (없으면 None)"""
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    logging.getLogger("edge").setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = formatter()
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    fh = None
    if log_file:
        path = Path(log_file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=int(max_mb * 1024 * 1024), backupCount=backups,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    return fh
