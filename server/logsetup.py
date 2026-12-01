"""로그 설정 · 채웅

진입점(api.py, fake_robots.py)의 __main__에서 한 번만 부른다 (R3).
형식: 날짜 시각 · 레벨 · 로거 이름 · 파일:줄 · 문구 (R4)
화면과 server/logs/<이름>.log 에 같이 남기고, 파일은 1MB씩 5개까지 돌려 쓴다 (R6).
루트는 WARNING이라 paho · uvicorn 같은 외부 로그는 경고 이상만 나오고, server 계층은 INFO (R9).
--verbose 나 LOG_LEVEL=DEBUG 일 때만 server 계층을 DEBUG로 연다 (R10).
"""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-8s %(name)s %(filename)s:%(lineno)d %(message)s"
LOG_DIR = Path(os.getenv("LOG_DIR", Path(__file__).resolve().parent / "logs"))


def setup(name, verbose=False):
    """name: 파일 이름 (server → logs/server.log)"""
    level = "DEBUG" if verbose else os.getenv("LOG_LEVEL", "INFO").upper()
    fmt = logging.Formatter(FORMAT)
    handlers = [logging.StreamHandler()]
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(LOG_DIR / f"{name}.log", maxBytes=1_000_000,
                                            backupCount=5, encoding="utf-8"))
    except OSError:
        logging.getLogger("server").exception("로그 파일을 열 수 없어 화면에만 남김: %s", LOG_DIR)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in handlers:
        h.setFormatter(fmt)
        root.addHandler(h)
    root.setLevel(logging.WARNING)
    logging.getLogger("server").setLevel(level)
    return handlers


if __name__ == "__main__":
    import tempfile
    LOG_DIR = Path(tempfile.mkdtemp())
    hs = setup("check")
    log = logging.getLogger("server.check")
    log.info("한글 %s", "확인")
    log.debug("안 보여야 함")
    logging.getLogger("paho").info("안 보여야 함")
    logging.getLogger("paho").warning("외부 경고")
    for h in hs:
        h.flush()
    text = (LOG_DIR / "check.log").read_text(encoding="utf-8")
    assert "INFO     server.check logsetup.py:" in text and "한글 확인" in text, text
    assert "안 보여야 함" not in text and "WARNING  paho" in text, text
    for h in hs:
        h.close()
    print("logsetup ok")
