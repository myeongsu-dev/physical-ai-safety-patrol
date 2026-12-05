"""edge 설정. 저장소 맨 위 .env에서 읽고, 없으면 아래 기본값을 쓴다.

기준값(45℃, 5장 중 3장, 14·18cm)은 기능 정의서 값. 바꿀 때는 .env에 같은 이름으로 적는다.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # python-dotenv가 없어도 환경 변수로 돌게
    pass


def _get(name, default, cast=str):
    v = os.environ.get(name)
    if v is None:
        return default
    v = v.split("#")[0].strip()  # .env 줄 끝 주석
    if v == "":
        return default
    return cast(v)


def _int(v):
    return int(v, 0)  # 0x5A 같은 16진수도


# ---------- 로봇 · 장치 ----------
ROBOT_ID = _get("ROBOT_ID", "A")
# 포트 세 개는 비우거나 auto면 edge/ports.py가 USB를 보고 찾는다. 적으면 그 값을 씀
DOG_PORT = _get("DOG_PORT", "auto")             # MechDog 보드 USB 시리얼 (CH340)
DOG_BAUD = _get("DOG_BAUD", 115200, _int)       # 확인 필요: 보드 main.py와 맞출 것
VISION_PORT = _get("VISION_PORT", "auto")       # 바닥 비전 모듈 USB (CH340, firmware/vision 굽기 · 영상 보기)
CAM_PORT = _get("CAM_PORT", "auto")             # XIAO: 시리얼 경로면 JPEG 스트림, 숫자·/dev/video*면 UVC
CAM_BAUD = _get("CAM_BAUD", 2000000, _int)      # USB CDC라 실제 속도와는 무관
DOCK_MARKER = _get("DOCK_MARKER", 15, _int)     # 도크 출입구 마커 (server/map_config.DOCK_MARKER와 같게). dock이면 여기서 사각형으로 들어감
DOCK_TURN = _get("DOCK_TURN", "")               # 15에서 사각형 ↔ 줄기로 꺾는 쪽 left · right. 비우면 server/map_config.DOCK_TURN
DOCK_APPROACH_S = _get("DOCK_APPROACH_S", 1.0, float)  # 15에서 꺾기 전 더 걷는 시간 (TURN_APPROACH_S 대신. 15가 T자 바로 위라 3초면 지나침, 12/03 실기)
DOCK_WALK_S = _get("DOCK_WALK_S", 12.0, float)  # 15에서 꺾기를 마친 뒤 사각형을 따라 걷는 최대 시간. 그 전에 앞 로봇에 막히면(초음파) 그 뒤에서 섬
DOCK_IN_MAX_S = _get("DOCK_IN_MAX_S", 30.0, float)    # 들어갈 때 15 도착부터 줄에 설 때까지 걸은 시간 상한 (꺾기 포함, 막혀 서 있던 시간 제외). 넘으면 안전 정지 hold dock
DOCK_OUT_MAX_S = _get("DOCK_OUT_MAX_S", 40.0, float)  # 나갈 때 줄 출발부터 12를 읽을 때까지 걸은 시간 상한 (15에서 꺾기 포함). 넘으면 안전 정지 hold dock
START_MARKER = _get("START_MARKER", 0, _int)    # 0이 아니면 이 마커를 처음 인식하기 전까지 갈림길 꺾기 없이 선만 따라감
PATROL_LAPS = _get("PATROL_LAPS", 0, _int)      # 0이 아니면 지정한 바퀴 수 완료 시 도크(DOCK_MARKER)로 복귀

# ---------- 서버 ----------
MQTT_HOST = _get("MQTT_HOST", "localhost")
MQTT_PORT = _get("MQTT_PORT", 1883, _int)
SERVER_URL = _get("SERVER_URL", "http://localhost:8000").rstrip("/")
SPOOL_DIR = Path(_get("EDGE_SPOOL", str(Path.home() / "potent-spool")))  # 못 보낸 이벤트·사진 (저장소 밖)

# ---------- 보드 명령 ----------
STREAM_MS = _get("STREAM_MS", 200, _int)                 # T 측정값 주기
STREAM_CHANS = _get("STREAM_CHANS", "bat,sonar,line,yaw,br,bd,near,mid,far,color")  # line: 선 중심 x(0~159, 못 찾으면 -1). yaw: 갈림길 돌기 각도. br·bd: 갈림길 가지 방향·거리(cm). color는 이벤트 채널(바뀔 때만 옴)
HEARTBEAT_S = _get("HEARTBEAT_S", 0.8, float)            # 보드 2초 감시보다 짧게
HEARTBEAT_CMD = _get("HEARTBEAT_CMD", "V")               # 확인 필요: 전용 명령이 생기면 바꿈
BOARD_QUIET_S = _get("BOARD_QUIET_S", 2.0, float)        # 보드 감시 시간 (firmware/dog/main.py QUIET_MS). 넘게 못 보냈으면 보드가 멈췄다고 봄
MAIN_STALL_S = _get("MAIN_STALL_S", 1.5, float)          # agent 메인 반복이 이만큼 멈추면 heartbeat를 끊음 → 보드가 BOARD_QUIET_S 뒤 멈춤 (0이면 끔).
                                                         # 추론 · 사진 저장 중 가장 긴 반복(health.pi.loop_ms)보다 넉넉히. 실기에서 재고 정함
DOG_WRITE_TIMEOUT_S = _get("DOG_WRITE_TIMEOUT_S", 0.5, float)  # 보드 시리얼 쓰기 최대 대기. 넘으면 보내기 실패 → 포트를 닫고 다시 엶
PATROL_STRIDE = _get("PATROL_STRIDE", 50, _int)          # F 보폭(속도 %가 아님)
PATROL_ANGLE = _get("PATROL_ANGLE", 40, _int)            # F 최대 조향. 25는 반지름 약 45 cm, 40은 약 22 cm까지 걸으며 돎 (2026-11-27 실측)
MOVE_MS = _get("MOVE_MS", 10000, _int)                   # 보드 최대 15초 → 끝나기 전에 다시 보냄 (정지·안전 정지 뒤에는 안 보냄)
ACK_TIMEOUT_S = _get("ACK_TIMEOUT_S", 1.5, float)        # F를 보낸 뒤 보드 ok·!를 기다리는 시간. 없으면 멈춤
SENSOR_STALE_S = _get("SENSOR_STALE_S", 1.0, float)     # 걷는 중 측정값(D)이 이만큼 안 오면 Pi가 멈춤 (보드 끊김·재시작)
LINE_GUARD = _get("LINE_GUARD", 1, _int)                 # 선을 못 찾으면(line=-1) Pi가 멈춤 (보드 F는 선을 놓치면 직진함)
LINE_LOST_S = _get("LINE_LOST_S", 15.0, float)           # 선이 이만큼 계속 안 보이면 멈춤 (보드가 먼저 최대 12초 · 120° 돌며 찾은 뒤 E lost를 보냄, 이건 그 뒤 예비)
LINE_HIDDEN_CM = _get("LINE_HIDDEN_CM", 30.0, float)    # 앞이 이 안이면 선이 가려진 것: 선 안 보임 시간을 세지 않음 (보드 HIDDEN_CM과 같게, 앞 로봇이 비키길 기다림)
ALIVE_TIMEOUT_S = _get("ALIVE_TIMEOUT_S", 5.0, float)    # 서버 신호(potent/server/alive)가 이만큼 안 오면 단독 모드: 다음 마커에서 멈춤 (0이면 끔)
SERVER_STOP_MAX_S = _get("SERVER_STOP_MAX_S", 20.0, float)  # 단독 모드에서 다음 마커가 이만큼 안 나오면 그 자리에서 멈춤
BATTERY_STOP_PCT = _get("BATTERY_STOP_PCT", 15, _int)   # 배터리(BATTERY_AVG_S 평균)가 이 % 이하면 그 자리에서 멈춤 (map_config BATTERY_EMERGENCY)
BATTERY_AVG_S = _get("BATTERY_AVG_S", 3.0, float)        # state battery·15% 정지에 쓰는 평균 시간. 보드 값은 1초 사이에도 10% 넘게 흔들림
PI_GUARD = _get("PI_GUARD", 1, _int)                     # F(선 따라가기) 중 Pi도 초음파로 멈춤(보조)
SONAR_STOP_CM = _get("SONAR_STOP_CM", 14.0, float)
SONAR_RESUME_CM = _get("SONAR_RESUME_CM", 18.0, float)
# 갈림길 돌기 (server/route.turn_at이 left·right를 줄 때). 가지 거리(bd)로 돌고 못 잡으면 TURN_APPROACH_S 뒤 돌기
TURN_BRANCH_BD = _get("TURN_BRANCH_BD", 18.0, float)    # 도는 쪽 가지 거리(cm)가 이 안으로 들어오면 돌기 시작
TURN_APPROACH_MIN_S = _get("TURN_APPROACH_MIN_S", 0.5, float)  # 마커 직후 오인식 방지용 최소 대기
TURN_APPROACH_S = _get("TURN_APPROACH_S", 3.0, float)    # 가지를 못 잡았을 때 최대 대기 시간(fallback)
TURN_STRIDE = _get("TURN_STRIDE", 30, _int)              # 도는 동안 M 보폭 · 조향. 30 · 40은 초당 약 16° (firmware PIVOT, 2026-11-27 실측. 로봇 C는 2026-12-02 바닥에서 약 7~10°)
TURN_ANGLE = _get("TURN_ANGLE", 40, _int)
# 시험용: 마커별 돌 방향 "14:left,15:right" (경로 · 도크 규칙보다 먼저). 비우면 안 씀. 미션맵 없이 판 하나로 갈림길 돌기를 시험할 때
TEST_TURNS = dict(kv.split(":") for kv in _get("TEST_TURNS", "").replace(" ", "").split(",") if ":" in kv)
TURN_CORNER = _get("TURN_CORNER", 1, _int)               # 모서리(갈래 하나, route follow)에서도 경로가 좌우로 꺾이면 갈림길처럼 돌기 (0이면 보드 F에 맡김)
# 돌기 끝 (line을 받을 때): 그 방향으로만 돌다가 원래 선이 반대쪽 화면 끝으로 빠진 뒤 가운데에 머무는 선을 잡으면 F
TURN_EDGE = _get("TURN_EDGE", 20.0, float)               # 원래 선이 빠졌다고 보는 화면 끝 (오른쪽으로 돌면 x ≤ 이 값, 왼쪽이면 x ≥ 160 - 이 값, 또는 -1)
TURN_LINE_HALF = _get("TURN_LINE_HALF", 30.0, float)     # 새 선을 잡았다고 보는 범위: 가운데 80 ± 이 값
TURN_LINE_HOLD_S = _get("TURN_LINE_HOLD_S", 0.3, float)  # 새 선이 가운데에 이만큼 머물면 잡음
TURN_JUMP = _get("TURN_JUMP", 40, float)            # 돌기 중 선 x가 이만큼 한 번에 도는 쪽으로 뛰면 새 가지로 갈아탄 것 = 원래 선 빠짐 (0이면 끔). 12/03 실기: B 5에서 31 → 79 → 126으로 갈아타 빠짐을 못 봄
TURN_JUMP_DEG = _get("TURN_JUMP_DEG", 8, float)      # 이만큼 돈 뒤에만 TURN_JUMP를 봄 (yaw 없으면 바로)
TURN_MIN_DEG = _get("TURN_MIN_DEG", 0.0, float)   # 5회차: 45면 모서리 진짜 선(12~42도)을 버림, 기본 끔   # E4: 갈림길 돌기에서 이만큼 돌기 전에는 새 선을 안 받음 (0이면 끔)
TURN_MIN_SKIP = {int(m) for m in str(_get("TURN_MIN_SKIP", "6")).replace(" ", "").split(",") if m}   # E4: 새 선이 일찍 보이는 갈림길 (B 6은 10~36°)
TURN_FAR_HOLD_S = _get("TURN_FAR_HOLD_S", 1.0, float)   # E16: 위 구역에만 보인 선도 가운데에 이만큼 머물면 받음
MARKER_GONE_TURN = _get("MARKER_GONE_TURN", 1, int)   # E18: 마커가 화면에서 사라진 순간을 돌기 기준으로
MARKER_GONE_WAIT_S = _get("MARKER_GONE_WAIT_S", 0.0, float)   # E18: 사라진 뒤 더 걷는 시간 (모듈이 0.7초 들고 있다가 사라짐을 보냄)
MARKER_TURN_Y = _get("MARKER_TURN_Y", 48, int)   # E19: 마커 가운데 y(0~59)가 이 이상이면 가까이 온 것 → 돌기 시작 (0이면 끔)
MARKER_GONE_GAP_S = _get("MARKER_GONE_GAP_S", 0.9, float)   # E18b: 같은 마커가 이만큼 안 오면 지나간 것 (보드는 보이는 동안 0.7초마다 다시 보냄)
MARKER_GONE_MAX_S = _get("MARKER_GONE_MAX_S", 2.5, float)   # E18: 사라짐이 안 오면 처음 본 뒤 이 시간에 돌기
TURN_GONE_DEG = _get("TURN_GONE_DEG", 10.0, float)   # K4: 원래 선 빠짐은 2번 연속이거나 이만큼 돈 뒤에만
M_ACK_S = _get("M_ACK_S", 0.5, float)   # K3: M(돌기)에 보드 ok가 이 안에 없으면 다시 보냄
M_RETRY = _get("M_RETRY", 2, int)       # K3: 다시 보내는 최대 횟수, 넘으면 안전 정지
OFF_ROUTE_CONFIRM = _get("OFF_ROUTE_CONFIRM", 2, int)   # K5: 동선에 없는 마커는 이만큼 연속일 때만 멈춤
START_ON15_S = _get("START_ON15_S", 1.5, float)   # E28: 출발 뒤 이 안에 읽은 15는 이미 그 위에 서 있는 것 (꺾지 않음)
DOCK_STRAIGHT_MS = _get("DOCK_STRAIGHT_MS", 1200, int)   # E24: 15 넘김 뒤 정면으로 곧장 걷는 시간 (0이면 바로 F)
DOCK_OUT_YAW_MAX = _get("DOCK_OUT_YAW_MAX", 70.0, float)   # E21: 먼 줄기가 가운데에 안 와도 이만큼 돌면 넘김
DOCK_FAR_HALF = _get("DOCK_FAR_HALF", 25.0, float)   # E21: 먼 곳 줄기 선이 가운데 ± 이 안이면 정면
DOCK_OUT_YAW_DEG = _get("DOCK_OUT_YAW_DEG", 0.0, float)   # E7b: 15 도크 나감은 yaw로 이만큼 돌면 F (0이면 끔)
PATROL_FROM_DOCK = _get("PATROL_FROM_DOCK", 1, int)   # E5: 서버 patrol(새 출발)은 도크에서 나가는 것으로 봄 (0이면 예전대로)
DOCK_OUT_MIN_DEG = _get("DOCK_OUT_MIN_DEG", 60.0, float)  # 도크에서 나갈 때 15의 꺾기는 이만큼 돌기 전에는 새 선을 안 받음 (0이면 끔). 12/03 실기: 10~17°에서 도크 사각형 선을 잡음 3번, 제대로 나간 C는 93°
OFF_ROUTE_STOP = _get("OFF_ROUTE_STOP", 1, int)      # 순찰 중 동선에 없는 마커를 읽으면(갈림길에서 잘못 듦) 안전 정지 hold "route" (0이면 끔). 12/03 실기: 12에서 7로 잘못 듦
TURN_MAX_DEG = _get("TURN_MAX_DEG", 140.0, float)        # 이만큼 돌아도 못 잡으면 안전 정지 (hold line)
TURN_MAX_S = _get("TURN_MAX_S", 30.0, float)             # 이만큼 돌아도 못 잡으면 안전 정지 (yaw가 없을 때 대비)
TURN_DEG = _get("TURN_DEG", 80.0, float)                 # line을 안 받을 때만: yaw로 이만큼 돌면 F (남은 각도는 보드 F가 맞춤)
TURN_MS = _get("TURN_MS", 8000, _int)                    # M 한 번 길이. line을 받으면 끝나도 같은 방향 M을 다시, 안 받으면 보드 done → F
VOICE_VOLUME = _get("VOICE_VOLUME", 20, _int)
VOICE_OBSTACLE = _get("VOICE_OBSTACLE", 1, _int)         # MP3/0001.mp3 "통로의 물건을 치워 주세요"
VOICE_HELMET = _get("VOICE_HELMET", 2, _int)             # MP3/0002.mp3 "안전모를 착용해 주세요"
VOICE_EVAC = _get("VOICE_EVAC", 3, _int)                 # MP3/0003.mp3 "화재가 발생했습니다. 화살표 방향으로 대피해 주세요" (대피 안내 시작 때 한 번)

# ---------- 판단 ----------
VOTE_N = _get("VOTE_N", 5, _int)                         # 최근 5장 중
VOTE_K = _get("VOTE_K", 3, _int)                         # 3장이면 확정
HELMET_CONF = _get("HELMET_CONF", 0.5, float)
FLAME_CONF = _get("FLAME_CONF", 0.4, float)
EVENT_COOLDOWN_S = _get("EVENT_COOLDOWN_S", 30.0, float)  # 같은 종류 이벤트 반복 막기

# ---------- 로봇 상태 health (edge/health.py, state에 매초) ----------
BOARD_OK_S = _get("BOARD_OK_S", 1.0, float)            # 보드 측정값(D)이 이 안에 왔으면 board.ok
CAM_OK_S = _get("CAM_OK_S", 2.0, float)                # 머리 카메라 장이 이 안에 왔으면 cam.ok
FLOOR_WEB_PORT = _get("FLOOR_WEB_PORT", 8090, _int)    # 바닥 비전 모듈 화면(firmware/vision/view.py). 켜져 있을 때만 floor_web 링크
# 바닥 카메라 각도 맞추는 중 표시 파일: view.py가 0.5초마다 갱신, agent는 있으면 hold "calib"로 멈추고 없어지면 풂
FLOOR_CALIB_FLAG = _get("FLOOR_CALIB_FLAG", os.path.join("/dev/shm" if os.path.isdir("/dev/shm") else os.environ.get("TEMP", "/tmp"), "potent-floor-calib"))
FLOOR_CALIB_STALE_S = _get("FLOOR_CALIB_STALE_S", 3.0, float)   # 표시 파일이 이만큼 안 바뀌면 끝난 것으로 봄 (view.py가 죽어도 풀림)

# ---------- 기록 (edge/logs.py) ----------
LOG_FILE = _get("LOG_FILE", "")                          # 비우면 화면(stderr)만. SSH로 직접 켤 때 예: ~/edge-agent.log
LOG_MAX_MB = _get("LOG_MAX_MB", 5.0, float)              # 파일 하나 최대 크기
LOG_BACKUPS = _get("LOG_BACKUPS", 3, _int)               # 지난 파일 몇 개 남길지 (edge-agent.log.1 ...)

# ---------- 디버그 웹 화면 (edge/webview.py) ----------
WEB_PORT = _get("WEB_PORT", 8080, _int)                  # 0이면 안 띄움. 브라우저에서 http://<Pi IP>:8080
WEB_FPS = _get("WEB_FPS", 10, _int)                      # 웹으로 보내는 영상 최대 장/초 (Pi CPU 아끼기)

# ---------- 모델 ----------
MODELS_DIR = Path(_get("MODELS_DIR", str(ROOT / "models")))
DETECT_IMGSZ = _get("DETECT_IMGSZ", 320, _int)
