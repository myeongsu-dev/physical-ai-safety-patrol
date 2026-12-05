# MechDog 보드 프로그램 (firmware/dog). Pi 5와 USB 시리얼(115200, REPL과 같은 UART)로 CMD|…|$를 주고받는다.
# 시험 도구 tools/mechdog-test/devices/dog/mechdog_test.py(BLE)에서 받는 곳만 바꾸고 A(음성)·L arrow·2초 감시를 더했다.
# 명령 형식: CMD|명령|값…|$  →  응답 CMD|명령|…|$ , 오류 CMD|!|명령|이유|$   (docs/protocol.md 1절)
# 정보: CMD|V|$ → CMD|V|버전|명령,…|숫자 채널,…|이벤트 채널,…|$
# 셀프 체크: python firmware/dog/sim_check.py
import Hiwonder
import math
import sys
import time
import Hiwonder_IIC
from HW_MechDog import MechDog

VERSION = "dog-1.35.7"  # 올리는 규칙은 README "버전". upload.py가 올릴 때 뒤에 +해시를 붙임
MAX_MS = 15000   # 이동 명령 한 번의 최대 시간
QUIET_MS = 2000  # Pi가 이만큼 조용하면 정지 + LED 오류
STREAM_MIN_MS = 20  # 측정값 읽기가 주기보다 길어도 이만큼은 쉼 (동작 스레드가 I2C를 잡을 틈)
# 걸음: 발 드는 시간 · 딛는 시간(ms) · 다리 드는 높이 (공식 예제 change_gait_parameter.py 값). 켤 때 넣고, G로 바꿀 수 있음.
# 2026-12-01 폼보드 맵(마찰 큼, 머리 3D 출력물 단 상태), 선 따라가기 보폭 60 · 5초: 150/500/40은 roll · pitch 흔들림(표준편차)
# 약 16°, 이 걸음은 약 7°로 절반 아래. 높이 15 · 딛기 250~400 ms는 반복 오차(±3°) 안이라 공식 예제 값을 씀
GAIT = (100, 300, 20)

dog = MechDog()
iic1 = Hiwonder_IIC.IIC(1)  # 포트 1: 초음파 (+ MP3를 여기 꽂은 로봇)
sonar = Hiwonder_IIC.I2CSonar(iic1)


def optional(make):
    """없는 부품(비전 모듈·LED 등)이 있어도 프로그램이 죽지 않게"""
    try:
        return make()
    except Exception:
        return None


imu = optional(Hiwonder_IIC.MPU)
cam = optional(lambda: Hiwonder_IIC.ESP32S3Cam(Hiwonder_IIC.IIC(2)))
tube = optional(Hiwonder.Digitaltube)
# MP3 모듈: Hiwonder_IIC.MP3(주소 0x7B). 함수는 play · volume · next · prev · pause · loop_on · loop_off (2026-12-02 보드에서 dir로 확인).
# 포트 2는 비전 모듈과 같이 씀. 없으면 A 명령이 "MP3 없음"으로 답한다
MP3_PORT = 2  # MP3 모듈을 꽂은 I2C 포트 (12/04: D는 1번 포트에 꽂음. 2번이면 비전 모듈과 같은 줄)
mp3 = optional(lambda: Hiwonder_IIC.MP3(iic1 if MP3_PORT == 1 else Hiwonder_IIC.IIC(2)))
# 미션맵 선은 검은 테이프. 비전 모듈에 firmware/vision/patrol_cam을 구워야 검정을 찾는다 (README)
line_color = getattr(cam, "BLACK", 0) if cam else 0

# 지금 하고 있는 일: until(이동 끝 시각), mode(None/move/follow/guard), 스트림 주기·채널, rx(Pi에게서 마지막으로 받은 시각)
st = {"until": None, "mode": None, "args": None, "period": 0, "chans": [], "events": [], "t0": 0, "last": {}, "guard": None,
      "rx": 0, "alarm": False, "led": None, "steer": 0,
      "win": [], "search": None, "side": 1, "pivot": False, "near_t": 0, "mid_x": -1, "bt": 0, "block": 0, "lt": 0, "loop": 0, "sonar": -1,
      "rs": None, "rs_t": None, "geo": False, "ia": 0.0, "it": None, "turn": None, "marker_t": None,
      "search2": False, "slow": False, "rs_ok": False, "rs_fail": 0,
      "corner": None, "cs": 0, "cn": 0, "cseq": -1,
      "last_t": {}, "mk": "-", "mk_t": None, "mk_y": -1, "mk_s": -1, "search_last": None, "sside": 1, "mk_poll": None, "mk_ev": None, "xs": None, "r3": None, "r3_t": None}
# win: 선 따라가기의 한 걸음 기록. search: 선을 찾는 중이면 (시작 시각, 시작 yaw). side: 마지막으로 꺾던 쪽(+ 왼쪽).
# pivot: 제자리 돌기 중. near_t · mid_x: 아래 구역을 마지막으로 본 시각 · 그때 가운데 구역 x (aim)
# lt · loop: 동작 반복을 마지막으로 시작한 시각 · 지난번 loop_ms를 읽은 뒤 가장 긴 한 바퀴(ms). sonar: 걷는 중 마지막 초음파(cm, 모르면 -1)
# rs · rs_t: 마지막으로 읽은 매 줄 찾기(0xB2)와 그 시각. geo: 이번 F에서 찾는 쪽을 선 방향으로 정한 적 있음.
# ia · it: 곧은 길에서 쌓은 비켜남(cm·s)과 마지막으로 쌓은 시각 (rows_integral). turn: 갈림길 돌기(R) 뒤 따라갈 (보폭, 최대 각도)
# last_t: 이벤트마다 마지막으로 보낸 시각. mk · mk_t · mk_poll: 마지막으로 본 마커 id · 본 시각 · 0xB1을 마지막으로 읽은 시각 (poll_marker)
# xs: 스트림 D 한 줄 안에서 0xB0을 한 번만 읽으려고 남긴 값 (xs_cached). r3 · r3_t: 마지막으로 읽은 0xB3과 그 시각
# search2: 찾기에서 첫 쪽을 다 보고 반대쪽을 보는 중. slow: 곡선이라 보폭을 줄인 중 (SLOW_IN · SLOW_OUT)
# rs_ok: 0xB2를 한 번이라도 제대로 읽음(새 비전 펌웨어). rs_fail: 그 뒤로 이어서 못 읽은 횟수 (ROWS_FAIL_SKIP)


def now():
    return time.ticks_ms()


try:  # ESP32는 긴 stdout 쓰기 중 GIL을 놓고 한 글자씩 보내서, 한 번에 써도 두 스레드의 줄이 섞임 (F ok가 깨져 no_ack, 12/04)
    import _thread
    tx = _thread.allocate_lock()
except Exception:
    tx = None


def send(*parts):
    s = "CMD|" + "|".join(str(p) for p in parts) + "|$\n"
    if tx:
        tx.acquire()
    try:
        sys.stdout.write(s)
    finally:
        if tx:
            tx.release()


# 읽기 오류 알림: 그냥 넘기던 센서 · 비전 모듈 읽기 실패를 CMD|!|read|자리 이유|$로 Pi에 알림 (Pi가 WARNING으로 기록).
# 스트림이 0.2초마다 같은 오류를 쏟지 않게 같은 자리는 ERR_GAP_MS에 한 번만
ERR_GAP_MS = 5000
err_at = {}


def report(where, e):
    t = now()
    if where in err_at and time.ticks_diff(t, err_at[where]) < ERR_GAP_MS:
        return
    err_at[where] = t
    send("!", "read", "%s %s" % (where, str(e) or type(e).__name__))


def r1(x):
    return round(x, 1) if isinstance(x, float) else x


# ---------- 측정 채널 ----------
SONAR_MAX_CM = 500  # 못 잰 값은 6553.5(0xFFFF mm)로 온다. 공장 앱도 5000mm 넘으면 자름


def ch_sonar():
    d = sonar.getDistance()
    return r1(d) if 0 <= d <= SONAR_MAX_CM else -1


def line_xs():
    """(위 · 가운데 · 아래 구역 선 x), 못 찾으면 -1. x는 0~159, 가운데 80.
    patrol_cam의 0xB0을 읽으면 세 구역 7바이트 [ID, 중심x, 중심y, 좌상x, 좌상y, 우하x, 우하y]씩 21바이트.
    레지스터 번호를 먼저 따로 써야 함(readfrom_mem처럼 이어서 읽으면 비전 모듈이 지난 레지스터 값을 줌, 2026-11-26 실기).
    비전 모듈이 응답을 늦게 채우면 읽기 주소 바이트(0x53<<1|1 = 0xA7)가 맨 앞에 와 한 칸 밀림(#40) → 첫 바이트가 ID가 아니면
    한 칸 뒤부터 씀(아래 구역 마지막 1바이트만 잘림). 자리가 안 맞으면(ID 자리가 0 · 5가 아니거나 중심 y가 그 구역 밖) 오류"""
    cam.iic.writeto(0x53, bytes([0xB0]))
    c = cam.iic.readfrom(0x53, 21)
    k = 0 if c[0] in LINE_IDS else 1
    for z, i in enumerate((0, 7, 14)):
        if c[k + i] not in LINE_IDS or (c[k + i] and not z * 40 <= c[k + i + 2] < z * 40 + 40):
            raise ValueError("I2C 자리 안 맞음: %s" % list(c[:4]))
    return tuple(c[k + i + 1] if c[k + i] else -1 for i in (0, 7, 14))


LINE_IDS = (0, 5)  # 구역마다 첫 바이트: 0 못 찾음, 5 검정 띠 (patrol_cam BLACK_ID)


def xs_cached():
    """스트림 D 한 줄 안에서는 0xB0을 한 번만 읽고 line · far · mid · near가 같이 씀 (예전에는 채널마다 따로 네 번 읽음, 리뷰 F11).
    stream이 D를 모으는 동안 st xs를 0으로 두고, 읽은 값(또는 오류)을 남겼다가 끝나면 None으로 지움. D 밖에서는 그때 읽음"""
    c = st["xs"]
    if c is None:
        return line_xs()
    if c == 0:
        try:
            c = st["xs"] = (True, line_xs())
        except Exception as e:
            st["xs"] = (False, e)
            raise
    if not c[0]:
        raise c[1]
    return c[1]


def ch_line():
    """선 중심 x, 못 찾으면 -1. 발 바로 앞(아래) → 가운데 → 위 구역 순서"""
    far, mid, near = xs_cached()
    return near if near >= 0 else mid if mid >= 0 else far


# 매 줄 찾기 (patrol_cam 0xB2, firmware/vision/patrol_cam/rowscan.h pack). 첫 바이트가 0xB2가 아니면 예전 비전 펌웨어라 None
ROWS_REG = 0xB2


def row_scan():
    """0xB2 16바이트 → dict. seen · fit · flat(가로지르는 선) · branch(-1 왼쪽 · 1 오른쪽) · rows(이어진 줄 수) · bx(맨 아래 띠 x, -1 없음)
    · a(아래 구역 거리에서 비켜난 cm, +오른쪽) · phi(선 방향 °, +오른쪽) · kappa(1/cm) · top · bot(이어진 띠의 가장 먼 · 가까운 앞 거리 cm)
    · bd(가지 거리 cm).
    한 칸 밀리면(#40) 한 칸 뒤부터 (마지막 장 번호 바이트만 잘림)"""
    cam.iic.writeto(0x53, bytes([ROWS_REG]))
    c = cam.iic.readfrom(0x53, 16)
    k = 0 if c[0] == ROWS_REG else 1 if c[1] == ROWS_REG else -1
    if k < 0:
        return None
    c = bytes(c[k:]) + bytes(k)

    def s16(i):
        v = c[i] | c[i + 1] << 8
        return v - 65536 if v & 0x8000 else v
    f = c[1]
    return {"seen": bool(f & 1), "fit": bool(f & 2), "flat": bool(f & 4), "branch": -1 if f & 8 else 1 if f & 16 else 0,
            "rows": c[2], "bx": -1 if c[3] == 255 else c[3], "a": s16(4) / 100, "phi": s16(6) / 10, "kappa": s16(8) / 10000,
            "top": c[10] / 4, "bd": c[11] / 4, "bot": c[13] / 4, "seq": c[14],
            "corner": 2 if f & 96 == 96 else -1 if f & 32 else 1 if f & 64 else 0, "cl": bool(f & 128), "cd": c[15] / 4}


def rows_cached():
    """스트림 채널용: 50 ms 안에 읽은 것이 있으면 그것 (선 따라가기도 여기에 남김).
    read()가 이미 bus를 잡고 부르므로 여기서 다시 잡지 않음 (잡으면 스트림 스레드가 그대로 멈춤, 2026-12-02 실기)"""
    t = now()
    if st["rs_t"] is None or time.ticks_diff(t, st["rs_t"]) > 50:
        st["rs"], st["rs_t"] = row_scan(), t
    return st["rs"]


def ch_rows(key, none=999):
    rs = rows_cached()
    if rs is None:
        return -1 if key == "rows" else none
    if key in ("phi", "a") and not rs["fit"]:
        return none
    return r1(rs[key]) if isinstance(rs[key], float) else int(rs[key])


ROWS3_REG = 0xB3


def row_scan3():
    """0xB3 8바이트 (rowscan.h pack3) → {"l": 왼쪽 가지 거리 cm, "r": 오른쪽 (없으면 0), "seq": 장 번호}.
    첫 바이트가 0xB3이 아니면(한 칸 밀림은 한 칸 뒤부터) 예전 비전 펌웨어라 None"""
    cam.iic.writeto(0x53, bytes([ROWS3_REG]))
    c = cam.iic.readfrom(0x53, 8)
    k = 0 if c[0] == ROWS3_REG else 1 if c[1] == ROWS3_REG else -1
    if k < 0:
        return None
    c = bytes(c[k:]) + bytes(k)
    return {"l": c[2] / 4 if c[1] & 1 else 0.0, "r": c[3] / 4 if c[1] & 2 else 0.0, "seq": c[6]}


def ch_br3(key):
    """brl · brr 채널: 50 ms 안에 읽은 0xB3이 있으면 그것 (같은 D 줄에서 한 번만 읽음)"""
    t = now()
    if st["r3_t"] is None or time.ticks_diff(t, st["r3_t"]) > 50:
        st["r3"], st["r3_t"] = row_scan3(), t
    return -1 if st["r3"] is None else r1(st["r3"][key])


MK_IDS = (0, 1)  # 0xB1 첫 바이트: 0 못 찾음, 1 찾음 (patrol_cam markerTask)
# 미션맵에 붙인 마커 번호 (server/map_config.py MARKERS와 같게). 밖의 번호는 잘못 읽은 것으로 보고 못 찾음("-")으로 침
# (12/03 도크 근처에서 17 · 22를 읽음: 마커 통과 직진이 걸려 모서리를 지나칠 수 있음)
MARKER_IDS = range(1, 16)


def ev_color():
    """위치 표식 ArUco id(문자열), 못 찾으면 "-". 이벤트 이름 color는 Pi와의 약속(docs/protocol.md)이라 그대로 둠.
    patrol_cam 0xB1 7바이트 [찾음 1/0, id, 가운데x, 가운데y, 한 변, 0, 0]. 한 칸 밀림(#40)은 line_xs와 같이 처리"""
    cam.iic.writeto(0x53, bytes([0xB1]))
    c = cam.iic.readfrom(0x53, 7)
    k = 0 if c[0] in MK_IDS else 1
    if c[k] not in MK_IDS or c[k + 1] >= 50:  # DICT_4X4_50
        raise ValueError("I2C 자리 안 맞음: %s" % list(c[:3]))
    if c[k] and c[k + 1] in MARKER_IDS:
        st["marker_t"] = now()
        st["mk_y"], st["mk_s"] = c[k + 3], c[k + 4]  # 가운데 y(0~59) · 한 변 (2안: Pi가 가까워졌는지 봄)
        return str(c[k + 1])
    return "-"


CHANNELS = {
    "bat": lambda: Hiwonder.Battery_power(),
    "sonar": ch_sonar,
}
if imu:
    CHANNELS["roll"] = lambda: r1(tilt()[0])
    CHANNELS["pitch"] = lambda: r1(tilt()[1])
    CHANNELS["yaw"] = lambda: r1(gyro["yaw"])
if cam:
    CHANNELS["line"] = ch_line
    CHANNELS["far"] = lambda: xs_cached()[0]  # 위(먼) 구역 선 x (못 찾으면 -1)
    CHANNELS["mid"] = lambda: xs_cached()[1]  # 가운데 구역 선 x
    CHANNELS["near"] = lambda: xs_cached()[2]  # 아래 구역(발 바로 앞) 선 x
    # 매 줄 찾기 (0xB2, 새 비전 펌웨어): 이어진 줄 수(예전 펌웨어 -1), 선 방향 °, 비켜남 cm(못 맞추면 999), 가지 (-1 왼쪽 · 0 · 1 오른쪽)
    CHANNELS["rows"] = lambda: ch_rows("rows")
    CHANNELS["phi"] = lambda: ch_rows("phi")
    CHANNELS["off"] = lambda: ch_rows("a")
    CHANNELS["br"] = lambda: ch_rows("branch", 0)
    CHANNELS["bd"] = lambda: ch_rows("bd")
    # 왼쪽 · 오른쪽 가지 거리 cm (0xB3, T자 · 십자 막대도 셈). 없으면 0, 예전 비전 펌웨어면 -1. br · bd는 그대로
    CHANNELS["brl"] = lambda: ch_br3("l")
    CHANNELS["brr"] = lambda: ch_br3("r")
    CHANNELS["mky"] = lambda: ch_mk("mk_y")  # 2안: 마커가 화면 아래로 내려올수록 큼 (가까움)
    CHANNELS["mks"] = lambda: ch_mk("mk_s")
CHANNELS["steer"] = lambda: st["steer"]  # 마지막으로 dog.move에 보낸 조향 각도 (+ 왼쪽)


def ch_loop():
    """동작 반복 한 바퀴 간격의 최대(ms), 지난번 읽은 뒤로. 20 ms 쉼 + 명령 처리 + 센서 · I2C 잠금 기다림이 다 들어감"""
    v, st["loop"] = st["loop"], 0
    return v


CHANNELS["loop_ms"] = ch_loop

# 마커는 동작 반복(20 ms)에서 MARKER_POLL_MS마다 읽어 본 것을 남기고, 스트림은 지난 주기 안에 한 번이라도 본 마커를 보냄.
# 스트림(0.2초)에서만 읽으면 그 사이에 잠깐 보인 마커를 건너뜀 (리뷰 F1). 비전 모듈이 마커를 찾는 주기(초당 약 10~15장)보다 자주 읽어 봐야
# 같은 값이라 40 ms로 둠. 보이는 동안은 MARKER_RESEND_MS마다 같은 값을 다시 보냄 (한 번 빠진 이벤트를 Pi가 다시 받게, Pi는 같은 값을 무시. 리뷰 F4)
MARKER_POLL_MS = 40
MARKER_RESEND_MS = 700
MARKER_SEEN_MS = 150  # 마지막으로 본 뒤 이 안이면 보임 (읽기 · 이벤트 주기가 어긋나도 깜빡이지 않게)
EVENT_RESEND_MS = {"color": MARKER_RESEND_MS}  # "-"(안 보임)는 바뀔 때만


def poll_marker():
    """0xB1을 한 번 읽어 본 마커를 남김 (bus를 잡은 채 부름). 읽기 오류는 그대로 올림"""
    v = ev_color()
    t = now()
    st["mk_poll"] = t
    if v != "-":
        st["mk"], st["mk_t"] = v, t
    return v


def tick_marker():
    """동작 반복에서 마커 읽기: Pi가 color 이벤트를 받는 동안만"""
    if not cam or not st["period"] or "color" not in st["events"]:
        return
    t = now()
    if st["mk_poll"] is not None and time.ticks_diff(t, st["mk_poll"]) < MARKER_POLL_MS:
        return
    try:
        locked(poll_marker)
    except Exception as e:
        st["mk_poll"] = t  # 오류여도 다음 읽기는 MARKER_POLL_MS 뒤
        report("color", e)


def ev_marker():
    """이벤트 color: 지난번 부른 뒤로(지난 스트림 주기 안에) 본 마커 id, 없으면 "-".
    동작 반복이 최근에 안 읽었으면(시험 · 동작 반복이 늦음) 여기서 읽음"""
    t = now()
    if st["mk_poll"] is None or time.ticks_diff(t, st["mk_poll"]) > 2 * MARKER_POLL_MS:
        poll_marker()
    prev, st["mk_ev"] = st["mk_ev"], t
    seen = st["mk_t"]
    if seen is not None and time.ticks_diff(t, seen) <= MARKER_SEEN_MS:
        return st["mk"]
    return "-"


def ch_mk(key):
    """mky · mks 채널: 지금 보이는 마커의 가운데 y · 한 변, 안 보이면 -1"""
    seen = st["mk_t"]
    return st[key] if seen is not None and time.ticks_diff(now(), seen) <= MARKER_SEEN_MS else -1


EVENTS = {"color": ev_marker}  # 비전 모듈이 없으면 읽기 오류 → stream이 건너뜀


try:  # 동작 스레드와 스트림 스레드가 I2C 센서를 동시에 읽지 않게
    import _thread
    bus = _thread.allocate_lock()
except Exception:
    bus = None


def locked(fn):
    if bus:
        bus.acquire()
    try:
        return fn()
    finally:
        if bus:
            bus.release()


def read(name):
    """채널 값. 이 보드에 없는 채널은 -1(자리만 지킴), 읽기 실패도 -1이지만 Pi에 알림"""
    if name not in CHANNELS:
        return -1
    try:
        return locked(CHANNELS[name])
    except Exception as e:
        report(name, e)
        return -1


# ---------- 동작 ----------
# ---------- IMU (QMI8658) ----------
# 라이브러리 read_angle()은 자이로 기준값을 빼지 않고 쌓아서 가만히 있어도 초당 약 30°씩 돌아감
# (2026-11-26 실기: 가만히 자이로 (65.8, 6.2, 32.1)°/s, 가속도 (0.23, 0.98, 9.35) m/s²). 그래서 직접 계산:
# 기울기는 가속도로(공식 Arduino imu.cpp와 같은 식), 방향(yaw)은 기준값을 뺀 z축 자이로를 쌓음
gyro = {"bias": None, "yaw": 0.0, "t": 0}


def gyro_zero(n=80):
    """가만히 서 있을 때 자이로 기준값(°/s)을 재고 방향을 0으로 (한 번 읽기 약 3.5 ms → 약 0.3초).
    축마다 가운데 값: 평균은 깨진 값 하나에 흔들려 가만히 있어도 초당 약 133°씩 돈 적 있음(2026-11-27 D2, 소프트 리셋 뒤)"""
    s = [locked(imu.read_gyro_data) for _ in range(n)]
    gyro["bias"] = [sorted(v[i] for v in s)[n // 2] for i in range(3)]
    gyro["yaw"], gyro["t"] = 0.0, now()


def tick_yaw():
    """main 반복마다 z축 자이로를 시간만큼 쌓아 방향(°)을 갱신. 읽기 실패는 건너뜀 (로봇을 세우지 않게)"""
    if not imu or gyro["bias"] is None:
        return
    try:
        gz = locked(imu.read_gyro_data)[2] - gyro["bias"][2]
    except Exception as e:
        report("gyro", e)  # 빠진 시간만큼 yaw가 틀어짐 (갈림길 돌기 각도에 영향)
        return
    t = now()
    gyro["yaw"] += gz * time.ticks_diff(t, gyro["t"]) / 1000
    gyro["t"] = t


def tilt():
    """(좌우, 앞뒤) 기울기 °. 가속도로 계산"""
    ax, ay, az = imu.read_accel_data()
    return math.degrees(math.atan2(ay, az)), math.degrees(math.atan2(ax, az))


def stop():
    dog.move(0, 0)
    st["until"] = st["mode"] = st["guard"] = None
    st["steer"] = 0
    st["marker_t"] = None


def run_for(ms, mode, args):
    ms = int(ms)
    if ms <= 0:
        raise ValueError("시간 필요")
    st["until"] = time.ticks_add(now(), min(ms, MAX_MS))
    st["mode"], st["args"] = mode, args


def c_move(stride, angle, ms):
    if int(angle):
        st["msteer"] = (1 if int(angle) > 0 else -1, now())  # 마지막으로 돈 쪽 · 시각 (M이 끝난 뒤 온 F도 이어 찾게)
    dog.move(int(stride), int(angle))
    run_for(ms, "move", (int(stride), int(angle)))


def c_follow(stride, angle, ms):
    """선 따라가기. angle은 최대 꺾는 각도 (+가 왼쪽). 꺾는 법은 tick_follow"""
    if not cam:
        raise ValueError("비전 모듈 없음")
    if st["mode"] != "follow":  # 걷는 중에 다시 오면(Pi가 시간을 늘림) 쌓인 보정 · 방향 기준을 그대로 둠
        # Pi의 갈림길 돌기(M, 조향 있음) 바로 뒤면 그 방향으로 이어 찾음: 덜 돈 채 넘겨받아 선이 비스듬하면 찾기에 들어가는데,
        # 기본값(왼쪽)으로 찾으면 오른쪽 모서리에서 반대로 돌아 놓쳤음 (12/04 13회차 C 10, 이벤트 2회차 C 15)
        mst = st.get("msteer")  # Pi 돌기(M)가 MSTEER_MS 안이면 (M이 아직 도는 중이든 이미 끝났든) 그 쪽부터
        side0 = mst[0] if mst and time.ticks_diff(now(), mst[1]) <= MSTEER_MS else 1
        gyro["yaw"] = 0.0  # 출발 방향 = 0
        # marker_t는 그대로: M(마커에서 돌기) 뒤 첫 F에서 지우면 마커 통과 직진 · 모서리 무시가 풀렸음 (리뷰 F10). 시각이라 저절로 지남
        st.update(win=[], search=None, side=side0, pivot=False, near_t=now(), mid_x=-1, geo=False, ia=0.0, it=None,
                  corner=None, cs=0, cn=0, cseq=-1, search2=False, slow=False, rs_fail=0, search_last=None)
    run_for(ms, "follow", (int(stride), int(angle)))


def c_turn(stride, angle, fstride, famax, ms):
    """갈림길 돌기: 보폭 · 조향(+ 왼쪽)으로 돌다가 선이 잡히면 그 자리에서 선 따라가기(보폭 fstride, 최대 각도 famax)로. 언제 넘기는지는 tick_turn.
    ms는 돌기와 따라가기를 합친 시간 (Pi가 F를 다시 보내 늘림)"""
    if not cam:
        raise ValueError("비전 모듈 없음")
    if not int(angle):
        raise ValueError("조향 필요")
    gyro["yaw"] = 0.0
    st["turn"] = (int(fstride), int(famax))
    st["steer"] = int(angle)
    dog.move(int(stride), int(angle))
    run_for(ms, "turn", (int(stride), int(angle)))


def c_guard(stride, stop_cm, resume_cm, ms):
    """초음파 정지 걷기 (F-03·F-09): stop_cm 안 3번 연속 → 정지·알림, resume_cm 밖이면 다시 걸음"""
    st["guard"] = {"stride": int(stride), "stop": float(stop_cm), "resume": float(resume_cm), "near": 0, "stopped": False}
    dog.move(int(stride), 0)
    run_for(ms, "guard", None)


def c_gait(lift, touch, height):
    dog.set_gait_params(int(lift), int(touch), int(height))


ARROWS = {"left": "<", "right": ">", "up": "^", "down": "v", "x": "X"}  # 그림을 못 그릴 때 쓰는 글자. down: 뒤로 돌아가라
# 꺾는 화살표: "먼저 간 쪽_다음 갈림길에서 꺾는 쪽" (모두 로봇 기준). 예: up_right = 앞으로 가서 오른쪽. 글자는 먼저 간 쪽
for _a in ("up", "down", "left", "right"):
    for _b in (("left", "right") if _a in ("up", "down") else ("up", "down")):
        ARROWS[_a + "_" + _b] = ARROWS[_a]
ARROWS["both"] = "-"   # 양쪽 (좌우 어느 쪽이든)
ARROWS["uturn"] = "U"  # 뒤로 돌아 (down과 같은 뜻, 그림만 다름)
for _c in "AB":       # 순찰 코스(A·B) 글자. drawStr 글자는 이 LED에서 거울처럼 뒤집혀 그림으로 그림
    ARROWS[_c] = _c
# LED 16×8 화살표 그림 (#이 켜는 칸). 데크 위에 하늘을 보게 눕혀 달려 첫 줄이 로봇 앞 (CAD 기준, 실물 확인 전)
# 위 = 로봇 앞, 아래 = 로봇 뒤, 좌우 = 로봇 기준. 꺾는 화살표 8개는 굵기 2칸 줄 + 작은 화살촉. 실물에서 좌우나 앞뒤가 반대면 ARROW_FLIP_X · ARROW_FLIP_Y를 True로
ARROW_ART = {
    "right": ("........##......", "........####....", "........######..", "################",
              "################", "........######..", "........####....", "........##......"),
    "left": ("......##........", "....####........", "..######........", "################",
             "################", "..######........", "....####........", "......##........"),
    "up": (".......##.......", "......####......", ".....######.....", "....########....",
           ".......##.......", ".......##.......", ".......##.......", ".......##......."),
    "down": (".......##.......", ".......##.......", ".......##.......", ".......##.......",
             "....########....", ".....######.....", "......####......", ".......##......."),
    "x": ("...##......##...", "....##....##....", ".....##..##.....", "......####......",
          "......####......", ".....##..##.....", "....##....##....", "...##......##..."),
    "both": ("...#........#...", "..##........##..", ".###........###.", "################",
             "################", ".###........###.", "..##........##..", "...#........#..."),
    "uturn": ("....########....", "...##......##...", "...##......##...", "...##......##...",
              "########...##...", ".######....##...", "..####.....##...", "...##......##..."),
    "up_right": ("..........##....", "..........####..", "..##############", "..##############",
                 "..##......####..", "..##......##....", "..##............", "..##............"),
    "up_left": ("....##..........", "..####..........", "##############..", "##############..",
                "..####......##..", "....##......##..", "............##..", "............##.."),
    "down_right": ("..##............", "..##............", "..##......##....", "..##......####..",
                   "..##############", "..##############", "..........####..", "..........##...."),
    "down_left": ("............##..", "............##..", "....##......##..", "..####......##..",
                  "##############..", "##############..", "..####..........", "....##.........."),
    "right_up": ("........##......", ".......####.....", "......######....", "........##......",
                 "........##......", "........##......", "##########......", "##########......"),
    "left_up": ("......##........", ".....####.......", "....######......", "......##........",
                "......##........", "......##........", "......##########", "......##########"),
    "right_down": ("##########......", "##########......", "........##......", "........##......",
                   "........##......", "......######....", ".......####.....", "........##......"),
    "left_down": ("......##########", "......##########", "......##........", "......##........",
                  "......##........", "....######......", ".....####.......", "......##........"),
    "A": ("......####......", ".....##..##.....", "....##....##....", "....##....##....",
          "....########....", "....##....##....", "....##....##....", "....##....##...."),
    "B": ("....#######.....", "....##....##....", "....##....##....", "....#######.....",
          "....##....##....", "....##....##....", "....##....##....", "....#######....."),
}
ARROW_FLIP_X = False
ARROW_FLIP_Y = False


def arrow_columns(name):
    """그림을 drawBitMap에 넣을 16개 값으로: 왼쪽 세로줄부터, 값의 비트 y가 y번째 줄 (비트 0 = 첫 줄 = 로봇 앞)"""
    rows = ARROW_ART[name]
    cols = [sum(1 << y for y in range(8) if rows[y][x] == "#") for x in range(16)]
    if ARROW_FLIP_Y:
        cols = [sum(1 << (7 - y) for y in range(8) if c >> y & 1) for c in cols]
    return cols[::-1] if ARROW_FLIP_X else cols


def draw_arrow(name):
    """그림 전체를 drawBitMap으로 한 번에 (약 13 ms, 2026-12-01 실기).
    setLedOnOff는 점 하나를 켤 때 앞의 점이 지워져 그림에 못 씀 (같은 날 실기). drawBitMap이 없는 보드면 글자로"""
    if not hasattr(tube, "drawBitMap"):
        tube.clear()
        tube.drawStr(0, 0, ARROWS[name])
        return
    tube.drawBitMap(arrow_columns(name))


def c_led(mode, value=""):
    if not tube:
        raise ValueError("LED 없음")
    if mode == "arrow":  # 16×8 그림 (ARROW_ART)
        if value not in ARROWS:
            raise ValueError("모르는 화살표 " + value)
        draw_arrow(value)
    elif mode == "num":
        tube.showNum(int(value))
    elif mode == "bright":
        tube.setBrightness(int(value))
    elif mode == "clear":
        tube.clear()
    elif mode in ("text", "char"):
        tube.clear()
        tube.drawStr(0, 0, value)
    else:
        raise ValueError("지원 안 함 " + mode)


def c_color(name):
    global line_color
    line_color = getattr(cam, name.upper())


def c_stream(period, chans=""):
    names = [c for c in chans.split(",") if c]
    st["chans"] = [c for c in names if c not in EVENTS]  # 없는 채널도 자리를 지켜 -1로 (Pi가 순서로 이름을 붙임)
    st["events"] = [c for c in names if c in EVENTS]
    st["last"], st["last_t"], st["t0"], st["period"] = {}, {}, now(), int(period)
    st["mk_poll"] = st["mk_ev"] = None  # 새 스트림: 첫 이벤트는 바로 읽음


def c_voice(track, volume=20):
    """음성 재생: MP3 모듈의 track번 파일, 볼륨 0~30"""
    if not mp3:
        raise ValueError("MP3 없음")
    v, n = max(0, min(30, int(volume))), int(track)
    locked(lambda: (mp3.volume(v), time.sleep_ms(150), mp3.play(n)))  # 볼륨과 재생 사이 쉬기 (붙여 보내면 재생을 놓침, 12/04)  # MP3는 비전 모듈과 같은 I2C 포트 2라 stream 스레드와 겹치지 않게


def c_info():
    send("V", VERSION, ",".join(COMMANDS), ",".join(CHANNELS), ",".join(EVENTS))


COMMANDS = {
    "M": c_move, "F": c_follow, "R": c_turn, "U": c_guard, "G": c_gait,
    "S": lambda: stop(), "P": lambda: dog.set_default_pose(),
    "L": c_led, "A": c_voice, "C": c_color, "T": c_stream, "V": c_info,
    "6": lambda: send("6", Hiwonder.Battery_power()),  # 기본 앱과 같은 배터리 조회
}
QUIET = ("V", "6")  # 스스로 답을 보내는 명령


def handle(parts):
    name, args = parts[0], parts[1:]
    st["rx"] = now()
    if st["alarm"]:  # Pi가 돌아옴 → 오류 표시를 지우고 Pi가 마지막으로 띄운 LED(대피 화살표 등)로 되돌림
        st["alarm"] = False
        try:
            c_led(*(st["led"] or ("clear",)))
        except Exception:
            pass  # LED가 없거나 못 그려도 명령 처리는 이어 감 (LED는 보조 표시)
    try:
        COMMANDS[name](*args)
        if name == "L":
            st["led"] = args
        if name not in QUIET:
            send(name, "ok")
    except Exception as e:
        send("!", name, str(e) or "오류")


# ---------- 반복 작업 ----------
def tick_watch():
    """안전: Pi가 QUIET_MS 넘게 아무것도 안 보내면 한 번 멈추고 LED에 오류 (스트림은 그대로 둠)"""
    if not st["alarm"] and time.ticks_diff(now(), st["rx"]) > QUIET_MS:
        st["alarm"] = True
        stop()
        try:
            c_led("char", "E")
        except Exception:
            pass  # 멈춤은 이미 함. LED 없음은 V의 채널 목록으로 알 수 있음


def on_line(line):
    """받은 한 줄 'CMD|F|50|25|1000|$' → handle. 형식이 아니면 버림 (시리얼 잡음)"""
    line = line.strip()
    line = line[max(0, line.rfind("CMD|")):]  # 앞에 끊긴 줄 조각이 붙어 와도 마지막 명령은 읽음 ('F|50CMD|S|$' → S)
    if line.startswith("CMD|") and line.endswith("|$") and len(line) > 6:
        handle(line[4:-2].split("|"))


FOLLOW_CENTER = 80   # 로봇이 선 한가운데일 때의 x (카메라가 몸 가운데에서 비켜 달리면 고침)
# 바닥 카메라 기하: 각도 20° · 렌즈 높이 4.2 cm · 초점 548 px(320x240)에서 잰 값 (firmware/vision/view.py 각도 맞추기).
# 구역 가운데 줄이 보는 바닥 1칸(160 기준): 위 구역(렌즈 앞 약 20 cm) 0.075 cm, 가운데(약 11.5 cm) 0.045 cm, 아래(약 7.4 cm) 0.032 cm
CAM_CM_FAR, CAM_CM_MID, CAM_CM_NEAR = 0.075, 0.045, 0.032
CAM_D_FAR, CAM_D_MID, CAM_D_NEAR = 20.0, 11.5, 7.4  # 같은 줄이 보는 바닥의 렌즈 앞 거리 cm
# 렌즈에서 몸 회전 중심까지 cm. 제자리 돌 때 아래 구역 선이 옮겨 간 양으로 짐작(2026-11-27 30초 주행 12.2~12.5초: 3.2° 돌 때 약 1 cm).
# shortcut: 짐작값, 자로 재서 고침
CAM_BACK_CM = 10.0
# 실측 (2026-11-27, 08_memo/실험_MechDog_곡선주행.md): 보폭 → 앞으로 cm/s (초음파), 조향 → 도는 속도 °/s (보폭 60, 자이로 좌우 평균).
# 보폭 30도 조향 40에서 초당 약 16°로 보폭 60과 비슷해 조향 → 도는 속도는 보폭과 상관없이 씀
SPEED_TABLE = ((0, 0.0), (40, 4.2), (60, 6.5), (80, 7.9))
TURN_TABLE = ((0, 0.0), (10, 1.9), (20, 6.2), (30, 12.7), (40, 17.3))
# 걸으며 못 도는 곡선(필요한 도는 속도가 최대 조향의 속도를 넘음)은 보폭 30 · 조향 40으로 돎 (보폭 0 · 40은 초당 11°로 더 느림).
# 들어갈 때는 최대의 100%, 나올 때는 70% 밑 (경계에서 왔다 갔다 하지 않게)
PIVOT = (30, 40)
PIVOT_OUT = 0.7
# 제자리 돌기에 들어가고 나오는 것은 짧은 평균(PIVOT_WIN_MS)으로 정함: 한 걸음 평균(FOLLOW_WIN_MS 0.7초)으로 보면 곡선이 끝나고도
# 0.5초 넘게 돌기를 이어 선을 지나쳤음 (리뷰 F12). 들어가고 나올 때 한 걸음 기록을 지워 지난 곡선 값이 조향에 남지 않게
PIVOT_WIN_MS = 200
# 필요한 도는 속도가 최대 조향의 SLOW_IN을 넘으면(곡선) 보폭을 SLOW_STRIDE로 줄이고, SLOW_OUT 밑으로 내려가야 되돌림
# (12/03 실기: 보폭 50 그대로 모서리를 지나쳐 선을 놓침. 한 값이면 경계에서 50 · 30을 오갔음, 리뷰 F15)
SLOW_IN = 0.5
SLOW_OUT = 0.35
SLOW_STRIDE = 30
# 위 구역 띠가 화면 옆 끝에 닿을 때 제자리로 돌던 것(1.18.0)은 뺌: 아래 칸이 회전 중심보다 약 17 cm 앞이라 제자리 10°에 시야가
# 옆으로 약 3 cm 쓸려(아래 칸 시야 ±2.5 cm) 오히려 선을 밀어내 첫 U자에서 놓침(2026-11-27 D2). 1.17 동작으로 되돌림
# 걸을 때 머리(카메라)가 걸음마다 좌우로 흔들림(T15: 약 0.7초 주기, 선 x 가운데 ±15칸 · 먼 ±20칸) → 한 걸음 동안의 평균으로 꺾음
FOLLOW_WIN_MS = 700
# 어느 선을 따라가는지는 아래 구역이 정함. 아래 구역이 머리 흔들림 등으로 잠깐(NEAR_KEEP_MS) 빠지면 가운데 구역 선이 바로 전
# 가운데 위치에서 MID_KEEP_PX 안으로 이어질 때만 씀. 비전 모듈은 아래에서 이어 볼 기준이 없으면 가운데 · 위 구역에서 가장 굵은 띠를
# 고르니 옆 줄일 수 있음(2026-11-27 위 구역만 보고 따라가다 옆 줄로 넘어감)
NEAR_KEEP_MS = 500
MID_KEEP_PX = 20
# 선을 놓치면 SEARCH_DELAY_MS만 하던 대로 두고(한두 장 놓친 것) 바로 돌며 찾음. 찾는 중에는 가운데 · 아래 구역에, 찾는 쪽 반대로
# REACQ_PX 넘게 비켜나지 않은 선만 다시 잡음(반대쪽은 이미 지나친 줄). 찾는 쪽으로 SEARCH_FIRST_DEG 돌아도 없으면 반대로 돌아
# 출발 방향 반대쪽 SEARCH_BACK_DEG까지 보고(한쪽만 120° 보면 반대쪽 선을 못 찾음, 리뷰 F13), 그래도 없거나 SEARCH_MS 지나면 멈추고 E lost.
# 방향을 바꿀 때 E search를 새 쪽으로 다시 보냄. 자이로가 없으면 SEARCH_FIRST_MS 뒤 반대로.
# Pi의 LINE_LOST_S(15초)가 이보다 짧으면 Pi가 먼저 멈춤 (edge/config.py에서 함께 늘려야 함)
# 2026-12-01 미션맵(걸음 GAIT 100/300/20): 보폭 0으로 제자리에서 찾으면 뒤로 밀리고(출발 직후 A), 회전 반경이 작아 길을 못 잡음
# → 보폭을 조금 줘 앞으로 나가며 크게 돌고, 찾는 범위를 90°에서 120°로. 시간은 초당 약 10°(보폭 30 · 조향 40 실측) 기준
SEARCH_DELAY_MS = 250
REACQ_PX = 30
SEARCH_STRIDE = 20
SEARCH_ANGLE = 40
SEARCH_FIRST_DEG = 65.0
SEARCH_BACK_DEG = 65.0
SEARCH_FIRST_MS = 8000
MSTEER_MS = 3000  # Pi 돌기(M) 뒤 이 안에 온 F는 그 조향 쪽부터 찾음 (M이 끝나 멈춘 뒤라도, 12/04 14회차)
SEARCH_RESUME_MS = 1500  # 찾다가 잠깐 잡은 선을 이 안에 다시 놓치면 이전 찾기를 이어감 (12/04 11회차: 한쪽으로만 계속 돎)
SEARCH_MS = 24000  # 65° + 130° 약 195°, 초당 약 10°
# 선이 안 보일 때 앞 HIDDEN_CM 안에 무엇이 있으면 가려진 것으로 보고 돌지 않고 서서 기다림 (2026-12-01 출발 때 바로 앞 로봇에 가려
# 선을 찾느라 헤맴). 비키면 그 자리에서 다시 따라감. 30 cm면 벽 · 물건 앞 모서리에서 선을 놓쳤을 때 찾지 않고 서 버려 15 cm로 (리뷰 F17)
HIDDEN_CM = 15.0
# 마커가 선 위에 붙어 있어 마커를 읽은 직후 선이 가려질 때는 회전 탐색(search) 대신 직진으로 마커를 통과함
MARKER_PASS_MS = 2000
# 매 줄 찾기(0xB2)가 있으면: 맞춘 선 방향 phi · 비켜남 a로 도는 속도를 구하고(need_rate와 같은 식, 기울기 = tan phi),
# 찾는 쪽은 보이는 선의 가장 먼 끝이 몸 가운데에서 어느 쪽인지로 정함 (평균 조향의 부호는 곧은 길 쏠림 · 새 F 기본값 왼쪽에 끌려
# 오른쪽 모서리에서 반대로 찾았음, 2026-12-01 미션맵 · 12-02 T자). 찾는 중에는 반대쪽 선도 받되, ROWS_REACQ_DEG보다 비스듬히
# 지나가는 선은 길을 가로지르는 것이라 더 돎 (12-02 U자). 몇 줄만 보이면(못 맞춤) 맨 아래 띠가 있는 쪽을 찾는 쪽으로
ROWS_D0 = 17.4          # 모듈이 비켜남 a를 재는 앞 거리 (rowscan D0 = CAM_D_NEAR + CAM_BACK_CM)
ROWS_MIN = 6            # 이어진 줄이 이보다 적으면 따라가지 않음
ROWS_REACQ_DEG = 50
ROWS_SIDE_CM = 0.3      # 먼 끝이 이보다 가운데에 가까우면 찾는 쪽을 그대로 둠
# 따라갈 선은 몸 가까이까지 내려와 있어야 함: 먼 곳에만 보이는 몇 줄로 맞추면 비켜남이 몸 앞까지 늘린 값이라 25 cm처럼 터무니없이
# 나와, 받았다 버렸다 하며 좌우로 번갈아 돌았음 (2026-12-02 실기 U자 뒤). 화면 맨 아래 줄이 약 16.7 cm, 가운데 구역이 약 21.5 cm
ROWS_NEAR_D = 20.0
ROWS_A_MAX = 5.0
# 곧은 길에서 남는 비켜남을 쌓아서 바로잡음: 비켜남 항과 기울기 항이 서로 상쇄되고 작은 조향(초당 1~2°)은 걸음 옆 미끄러짐과
# 맞아떨어져, 테이프 한쪽을 0.3~0.8 cm 밟고 5° 틀어진 채 굳었음 (2026-12-02 집 바닥 완주 기록). 선 방향이 ROWS_I_DEG 안일 때만
# 비켜남 × 시간을 쌓아 ROWS_KI(°/s · cm·s)만큼 더 돌고, 곡선에서는 ROWS_I_DECAY씩 줄임. 더하는 양은 ROWS_I_MAX(°/s)까지.
# 새 F · 선 놓침 · 제자리 돌기에서 지움
# 3 · 6(°/s)은 곡선 들머리에서 쌓인 값이 반대로 꺾게 할 만큼 커서 1 · 2로 줄임 (리뷰 F16)
ROWS_KI = 1.0
ROWS_I_DEG = 15.0
ROWS_I_DECAY = 0.9
ROWS_I_MAX = 2.0
# 곡선은 미리 돎: 모듈이 2차로 맞춘 곡률 kappa(1/cm, 아래 구역 거리에서 접선 기준)만큼 걷는 속도 × kappa를 더 돎. 선 방향은 곡선에
# 들어선 뒤에야 커져 늦었음: 집 바닥 왼쪽 급곡선(반지름 약 14 cm)에서 곡률은 선 방향보다 약 2초 먼저 커졌는데(11.6초 -0.018 → 13.2초
# -0.06) 보드는 선 방향만 보고 조향 12~26에 머물다 놓침 (2026-12-02 r_R 녹화). 곧은 길에서는 95%가 0.015 안. 튀는 값은 ROWS_KAPPA_MAX로 자름
ROWS_KAPPA_MAX = 0.1
# 새 비전 펌웨어(0xB2를 한 번이라도 읽음)에서 0xB2 읽기가 실패하면 그 반복은 건너뛰고 하던 대로 둠: 예전 방식(세 구역) 값을 한 걸음
# 평균에 섞으면 다른 기준의 도는 속도가 들어갔음 (리뷰 F18). ROWS_FAIL_SKIP번(약 0.2초) 넘게 이어지면 선 놓침으로 봄
ROWS_FAIL_SKIP = 10
# 갈림길 돌기(R): TURN_MIN_DEG 넘게 돌았고 매 줄로 따라갈 선이 잡히면, 선 방향이 TURN_PHI_OK 안이면서 옆으로 TURN_OFF_OUT 안이거나,
# 선이 도는 반대쪽으로 TURN_OFF_OUT 넘게 밀렸을 때 바로 선 따라가기로 넘김. 도는 쪽 앞에 멀리 있는 선은 더 돌아야 함 (같은 날 R 첫 시험:
# 오른쪽으로 55° 돌았을 때 선이 몸과 나란하지만 오른쪽 6 cm라 그대로 넘겼다가 옆으로 메우며 놓침). 보폭 30 · 조향 40 돌기는 앞으로도 걸어 선을 지나치므로 방향이 다 맞기를 기다리면 선이 화면 밖으로
# 빠짐 (2026-12-02 집 바닥 T자 오른쪽: 20° 안만 기다리니 121°까지 돌고 놓침 → 둘 중 하나면 68°에서 넘겨 따라가며 모두 약 88°).
# TURN_MAX_DEG 넘게 돌아도 못 잡으면 멈추고 E|lost
TURN_MIN_DEG = 40.0
TURN_MAX_DEG = 120.0
TURN_PHI_OK = 20.0
TURN_OFF_OUT = 2.5

# 마커 없는 L자 모서리 (비전 모듈 0xB2 모서리, rowscan.h CORNER_*): 선이 보일 때 강제로 돌지 않고 방향만 기억해 둠
# (1.32.0 선제 강제 회전은 판 끝 테이프 벌어짐을 L자로 오판해 직선 중 121° 돌았음, 12/04 실기).
# 한쪽으로만 꺾이고 막대 위로 선이 안 이어지는 모서리가 앞 CORNER_D cm 안에 새 장 CORNER_FRAMES장 연속 같은 쪽으로 보이면
# 그 방향을 CORNER_MEM_MS 동안 기억해 두고, 실제로 선이 끊겼을 때(search) 그쪽으로 돌며 찾음. 마커 직후(CORNER_MARKER_MS)는 안 함
CORNER_D = 32.0       # 화면 위쪽(약 28~30 cm)에서 보인 모서리 방향도 기억 (선제 회전 없이 방향만 기억하므로 넉넉히)
CORNER_FRAMES = 3
CORNER_MARKER_MS = 4000
CORNER_MEM_MS = 3500


def interp(table, x):
    """표에서 선형 보간 (끝 밖은 끝 값)"""
    if x <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return table[-1][1]


def steer_for(rate):
    """도는 속도 °/s(+ 왼쪽) → 조향 (TURN_TABLE을 거꾸로)"""
    a = interp([(r, s) for s, r in TURN_TABLE], abs(rate))
    return a if rate >= 0 else -a


def track(xs):
    """따라가는 선의 점들 [(몸 회전 중심에서 앞 cm, 옆 cm +는 오른쪽)], 가까운 것부터.
    아래 구역이 없으면 가운데 구역이 이어질 때만(NEAR_KEEP_*). 따라갈 선이 없으면 None"""
    far, mid, near = xs
    t = now()
    if near >= 0:
        st["near_t"] = t
    elif mid < 0 or st["mid_x"] < 0 or abs(mid - st["mid_x"]) > MID_KEEP_PX \
            or time.ticks_diff(t, st["near_t"]) > NEAR_KEEP_MS:
        return None
    st["mid_x"] = mid
    return [(d + CAM_BACK_CM, (x - FOLLOW_CENTER) * k)
            for x, k, d in ((near, CAM_CM_NEAR, CAM_D_NEAR), (mid, CAM_CM_MID, CAM_D_MID), (far, CAM_CM_FAR, CAM_D_FAR)) if x >= 0]


def need_rate(pts, v):
    """필요한 도는 속도 °/s (+ 왼쪽). 카메라 앞 가까운 점을 선 위에 두고 몸은 곡선 안쪽의 같은 중심 원으로 걷는다:
    가까운 점(앞 d, 옆 y)에서 선 방향이 몸과 φ만큼 틀어져 있으면 그 원을 도는 속도는 v·tanφ/d (곡선 반지름 R에서 d · R로 정해짐).
    tanφ는 가까운 점과 가장 먼 점을 잇는 기울기라 위 구역이 보이면 곡선을 미리 반영. 여기에 y를 줄이는 v·2y/d²를 더함.
    먼 점을 하나 겨냥하는 방식(2y/d²만)은 반지름 30 cm 곡선에서 겨냥점이 옆으로 6 cm 넘게 떨어져 화면(아래 ±2.5 · 가운데 ±3.6 cm)
    밖이라 못 씀"""
    d, y = pts[0]
    slope = (pts[-1][1] - y) / (pts[-1][0] - d) if len(pts) > 1 else 0.0
    return -math.degrees(v * (slope / d + 2 * y / (d * d)))


def found_again(xs, side):
    """찾는 중(side: + 왼쪽)에 다시 잡을 선인가: 가운데 · 아래 구역에 보이고, 찾는 쪽 반대로 REACQ_PX 넘게 비켜나지 않음
    (x +는 오른쪽이라 왼쪽을 찾을 때 (x-가운데)·side가 크면 반대쪽)"""
    close = [x for x in xs[1:] if x >= 0]
    return bool(close) and all((x - FOLLOW_CENTER) * side <= REACQ_PX for x in close)


def rows_rate(rs, v):
    """매 줄 값으로 도는 속도 °/s (+ 왼쪽), 따라갈 선이 아니면 None. 따라가는 동안 찾는 쪽(side)을 선이 가는 쪽으로 맞춤"""
    searching = st["search"] is not None
    # 모서리: 따라가는 선에 화면 옆 끝까지 붙은 가지가 보이면 그쪽으로 찾음. 곧은 길의 먼 끝 위치(yt)는 0.3 cm 근처에서 부호가
    # 흔들려 직각 모서리에서 반대로 120° 돌고 멈췄음 (12/04 실기: 왼쪽 직각에서 오른쪽으로 찾음)
    mst = st.get("msteer")
    pi_turn = mst is not None and time.ticks_diff(now(), mst[1]) <= MSTEER_MS
    if not searching and rs["branch"] and not pi_turn:  # Pi가 방금 돌기를 시킨 뒤면 그 쪽 유지 (T자는 양쪽 가지라 오른쪽으로 덮어썼음, 15회차 D 7)
        st["side"], st["geo"] = -rs["branch"], True
    if not rows_ok(rs):
        # 맞춤이 끊겨도 선 방향으로 정한 쪽은 그대로 (U자 꼭대기에서 맨 아래 띠가 가운데보다 2칸 오른쪽이라 오른쪽으로 덮어써
        # 반대로 120° 돌았음, 2026-12-02 실기). 새로 출발해 아직 방향을 모를 때만 맨 아래 띠가 있는 쪽으로
        if not searching and not st["geo"] and not pi_turn and rs["seen"] and not rs["flat"] and rs["bx"] >= 0:
            st["side"] = 1 if rs["bx"] < FOLLOW_CENTER else -1  # Pi 돌기 직후엔 안 바꿈 (15 위 고리 선 조각이 왼쪽 아래라 왼쪽으로 덮어썼음, 이벤트 6회차 C)
        return None
    if searching and abs(rs["phi"]) > ROWS_REACQ_DEG:
        return None
    tn = math.tan(math.radians(rs["phi"]))
    k = clamp(rs["kappa"], ROWS_KAPPA_MAX)
    L = max(0.0, rs["top"] - ROWS_D0)
    yt = rs["a"] + tn * L + k / 2 * L * L  # 보이는 선 먼 끝의 옆 위치 (곡률 포함)
    if abs(yt) > ROWS_SIDE_CM and not rs["branch"] and st["corner"] is None and not (pi_turn and not searching):
        st["side"] = 1 if yt < 0 else -1
        st["geo"] = True
    return -math.degrees(v * (tn / ROWS_D0 + 2 * rs["a"] / (ROWS_D0 * ROWS_D0) + k))


def rows_integral(rs, dt):
    """곧은 길에서 남는 비켜남을 쌓은 만큼 더 도는 속도 °/s (+ 왼쪽). 곡선이면 쌓인 값을 줄여 감"""
    if abs(rs["phi"]) <= ROWS_I_DEG:
        st["ia"] += rs["a"] * dt
    else:
        st["ia"] *= ROWS_I_DECAY
    lim = ROWS_I_MAX / ROWS_KI
    st["ia"] = max(-lim, min(lim, st["ia"]))
    return -ROWS_KI * st["ia"]


def corner_watch(rs, t):
    """새 장마다 L자 모서리를 세어, 같은 쪽이 CORNER_FRAMES장 이어지면 찾는 방향(side)만 기억 (st corner: (side, 시각)).
    선이 보이는 동안에는 강제로 돌지 않고, CORNER_MEM_MS 동안 선이 이어지면 기억을 지움"""
    if st["corner"] is not None and time.ticks_diff(t, st["corner"][1]) > CORNER_MEM_MS:
        st["corner"] = None
    if st["search"] is not None or rs is None or rs["seq"] == st["cseq"]:
        return
    st["cseq"] = rs["seq"]
    side = -rs["corner"] if rs["cl"] and rs["corner"] in (-1, 1) and 0 < rs["cd"] <= CORNER_D else 0
    st["cn"] = st["cn"] + 1 if side and side == st["cs"] else (1 if side else 0)
    st["cs"] = side
    if st["cn"] < CORNER_FRAMES:
        return
    if st["marker_t"] is not None and time.ticks_diff(t, st["marker_t"]) < CORNER_MARKER_MS:
        return
    prev = st["corner"][0] if st["corner"] is not None else 0
    st["corner"] = (side, t)
    st["side"], st["geo"] = side, True
    if prev != side:
        send("E", time.ticks_diff(t, st["t0"]), "corner", side)


def tick_follow(stride, amax):
    """필요한 도는 속도의 한 걸음 평균을 조향 표(TURN_TABLE)로 바꿈. 조향 +와 yaw +는 왼쪽, 옆 +는 오른쪽.
    매 줄 찾기(0xB2)가 있으면 rows_rate, 예전 비전 펌웨어면 세 구역(need_rate).
    최대 각도(amax)로도 못 도는 곡선이면 PIVOT으로 돎. 선을 놓치면 찾는 쪽(side)으로 돌며 찾기(SEARCH_*)"""
    t = now()
    v = interp(SPEED_TABLE, stride)
    try:
        rs = locked(row_scan)
        failed = rs is None and st["rs_ok"]  # 새 펌웨어인데 첫 바이트가 안 맞음 = 읽기 실패
    except Exception as e:
        report("rows", e)
        rs, failed = None, True
    if rs is not None:
        st["rs"], st["rs_t"], st["rs_ok"], st["rs_fail"] = rs, t, True, 0
    elif failed and st["rs_ok"]:
        st["rs_fail"] += 1
        if st["rs_fail"] <= ROWS_FAIL_SKIP:
            return  # 이번 반복은 건너뜀 (조향 · 한 걸음 기록 그대로)
    corner_watch(rs, t)
    if rs is not None:
        r = rows_rate(rs, v)
        if st["corner"] is not None:
            st["side"] = st["corner"][0]
    elif st["rs_ok"]:
        r = None  # 0xB2를 오래 못 읽음: 선 놓침으로
    else:
        try:
            xs = locked(line_xs)
        except Exception as e:
            report("follow", e)
            xs = (-1, -1, -1)
        p = track(xs)
        if p is not None and st["search"] is not None and not found_again(xs, st["side"]):
            p = None  # 옆 줄일 수 있어 계속 찾음
        r = None if p is None else need_rate(p, v)
    if r is None:
        st["ia"] = 0.0
        if 0 <= st["sonar"] < HIDDEN_CM:
            st["search"], st["steer"] = None, 0
            dog.move(0, 0)
            return
        if st["marker_t"] is not None and time.ticks_diff(t, st["marker_t"]) < MARKER_PASS_MS:
            st["search"], st["steer"] = None, 0
            dog.move(stride, 0)
            return
        last = st["search_last"]
        if st["search"] is None and last is not None and time.ticks_diff(t, last[0]) <= SEARCH_RESUME_MS:
            st["search"], st["search2"] = (t, last[1][1]), last[2]  # 이어서 찾기 (시작 각 · 첫 쪽/반대쪽 그대로, 시간은 다시 잼)
            if st["corner"] is None or st["search2"]:
                st["side"] = last[3]
            st["sside"] = st["side"]
            st["search_last"] = None
            send("E", time.ticks_diff(t, st["t0"]), "search", st["side"])
        if st["search"] is None:
            st["search"] = (t, gyro["yaw"])
            st["search2"] = False
            st["sside"] = st["side"]  # 찾는 쪽 (선을 잠깐 잡을 때 side가 바뀌어도 이어 찾을 쪽은 이것)
            st["win"] = []
            st["mid_x"] = -1
            st["corner"] = None
            send("E", time.ticks_diff(t, st["t0"]), "search", st["side"])
        t0, y0 = st["search"]
        turned, lost_ms = gyro["yaw"] - y0, time.ticks_diff(t, t0)
        no_yaw = gyro["bias"] is None  # 자이로 없음: 시간으로
        if not st["search2"] and (turned * st["side"] > SEARCH_FIRST_DEG or (no_yaw and lost_ms > SEARCH_FIRST_MS)):
            st["search2"] = True  # 첫 쪽에 없음: 반대쪽으로 (찾는 쪽 · 다시 잡는 선 기준도 반대로)
            st["side"] = -st["side"]
            st["sside"] = st["side"]
            send("E", time.ticks_diff(t, st["t0"]), "search", st["side"])
        if (st["search2"] and turned * st["side"] > SEARCH_BACK_DEG) or lost_ms > SEARCH_MS:
            stop()
            send("E", time.ticks_diff(t, st["t0"]), "lost", r1(turned))
            return
        if lost_ms >= SEARCH_DELAY_MS:  # 잠깐은 하던 대로, 그 뒤로는 제자리에서 돌며 찾음
            st["steer"] = st["side"] * SEARCH_ANGLE
            dog.move(SEARCH_STRIDE, st["steer"])
        return
    if st["search"] is not None:  # 찾던 중 선을 잡음: 곧 다시 놓치면 이어 찾게 남겨 둠
        st["search_last"] = (t, st["search"], st["search2"], st["sside"])  # side는 이 장에서 선 위치로 바뀌었을 수 있음
    st["search"] = None
    w = st["win"]
    w.append((t, r))
    while time.ticks_diff(t, w[0][0]) > FOLLOW_WIN_MS:
        w.pop(0)
    rate = sum(x[1] for x in w) / len(w)  # 한 걸음 평균
    near = [x[1] for x in w if time.ticks_diff(t, x[0]) <= PIVOT_WIN_MS]
    fast = sum(near) / len(near)  # 제자리 돌기 판단용 짧은 평균
    extra = 0.0
    if rs is not None:  # 매 줄: 곧은 길에서 남는 비켜남을 쌓아서 더 돎 (한 걸음 평균 뒤에 더해 늦지 않게)
        dt = time.ticks_diff(t, st["it"]) / 1000 if st["it"] is not None else 0.0
        extra = rows_integral(rs, min(dt, 0.2))
    rate += extra
    fast += extra
    st["it"] = t
    if rate and rs is None:  # 예전 펌웨어: 마지막으로 꺾던 쪽 (매 줄이면 rows_rate가 정함)
        st["side"] = 1 if rate > 0 else -1
    top = interp(TURN_TABLE, amax)
    pivot = st["pivot"]
    if abs(fast) > top:
        pivot = True
    elif abs(fast) < PIVOT_OUT * top:
        pivot = False
    if pivot != st["pivot"]:  # 들어가고 나올 때 한 걸음 기록을 지움
        st["pivot"] = pivot
        st["win"] = [(t, r)]
        rate = r + extra
    if pivot:
        st["ia"] = 0.0
        st["slow"] = True  # 돌기에서 나오면 줄인 보폭부터
        st["steer"] = a = (1 if fast > 0 else -1) * PIVOT[1]  # 필요한 도는 쪽 (예전 펌웨어는 side와 같음)
        dog.move(PIVOT[0], a)
        return
    if abs(rate) > SLOW_IN * top:
        st["slow"] = True
    elif abs(rate) < SLOW_OUT * top:
        st["slow"] = False
    st["steer"] = a = int(round(clamp(steer_for(rate), amax)))
    dog.move(min(stride, SLOW_STRIDE) if st["slow"] else stride, a)


def rows_ok(rs):
    """따라갈 선인가: 맞춤이 되고, 가로지르는 선이 아니고, 몸 가까이까지 내려온 선"""
    return rs["fit"] and not rs["flat"] and rs["rows"] >= ROWS_MIN and rs["bot"] <= ROWS_NEAR_D and abs(rs["a"]) <= ROWS_A_MAX


def tick_turn(stride, angle):
    """갈림길 돌기(R): 선이 잡히면 선 따라가기로 (TURN_*). yaw +는 왼쪽"""
    t = now()
    turned = gyro["yaw"] if angle > 0 else -gyro["yaw"]
    if turned > TURN_MAX_DEG:
        stop()
        send("E", time.ticks_diff(t, st["t0"]), "lost", r1(gyro["yaw"]))
        return
    if turned < TURN_MIN_DEG:
        return
    try:
        rs = locked(row_scan)
    except Exception as e:
        report("turn", e)
        return
    st["rs"], st["rs_t"] = rs, t
    if rs is None or not rows_ok(rs):
        return
    slid = rs["a"] * (1 if angle > 0 else -1) > TURN_OFF_OUT  # 왼쪽으로 돌 때 선이 오른쪽(+)으로 밀려 빠지는 중
    if not slid and (abs(rs["phi"]) > TURN_PHI_OK or abs(rs["a"]) >= TURN_OFF_OUT):
        return
    send("E", time.ticks_diff(t, st["t0"]), "turn", r1(gyro["yaw"]))
    ms = time.ticks_diff(st["until"], t)
    c_follow(st["turn"][0], st["turn"][1], max(ms, 1))
    st["side"] = 1 if angle > 0 else -1  # 바로 놓치면 돌던 쪽으로 찾음


def clamp(v, lim):
    return max(-lim, min(lim, v))


# 마지막 안전장치: M · F · R로 앞으로 걷는 중 앞이 BLOCK_CM 안이면 0.1초 간격 3번 연속으로 멈추고 E|stop (Pi가 장애물 정지로 받음).
# Pi 정지(edge SONAR_STOP_CM 14)가 먼저고, Pi 없이 시험 도구로 움직이거나 Pi가 늦을 때 벽에 박지 않게 (2026-11-27 벽에 부딪혀도 계속 걸음).
# 초음파는 앞만 보므로 옆 · 뒤 충돌은 못 막음
BLOCK_CM = 10.0


def tick_block():
    if st["mode"] not in ("move", "follow", "turn") or st["args"][0] <= 0:
        return
    t = now()
    if time.ticks_diff(t, st["bt"]) < 100:
        return
    st["bt"] = t
    d = st["sonar"] = read("sonar")
    if d < 0:
        return
    st["block"] = st["block"] + 1 if d < BLOCK_CM else 0
    if st["block"] >= 3:
        st["block"] = 0
        stop()
        send("E", time.ticks_diff(t, st["t0"]), "stop", d)


def tick_motion():
    if st["until"] is not None and time.ticks_diff(now(), st["until"]) >= 0:
        stop()
        send("E", time.ticks_diff(now(), st["t0"]), "done", 1)
        return
    tick_block()
    if st["mode"] == "follow":
        tick_follow(*st["args"])
    elif st["mode"] == "turn":
        tick_turn(*st["args"])
    elif st["mode"] == "guard":
        g, d = st["guard"], read("sonar")
        if d < 0:
            return
        if not g["stopped"]:
            g["near"] = g["near"] + 1 if d < g["stop"] else 0
            if g["near"] >= 3:
                dog.move(0, 0)
                g["stopped"] = True
                send("E", time.ticks_diff(now(), st["t0"]), "stop", d)
        elif d > g["resume"]:
            g["stopped"], g["near"] = False, 0
            dog.move(g["stride"], 0)
            send("E", time.ticks_diff(now(), st["t0"]), "resume", d)


def tick_loop():
    t = now()
    st["loop"] = max(st["loop"], time.ticks_diff(t, st["lt"]))
    st["lt"] = t


def main():
    import select
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    buf = ""
    st["rx"] = st["lt"] = now()
    while True:
        try:
            tick_loop()
            while poll.poll(0):  # 와 있는 글자만 읽어 이동 반복이 막히지 않게
                ch = sys.stdin.read(1)
                if ch == "\n":
                    line, buf = buf, ""
                    on_line(line)
                else:
                    buf = (buf + ch)[-200:]  # 줄바꿈 없는 잡음이 길게 쌓여도 그 뒤에 온 명령은 남김
            tick_watch()
            tick_yaw()
            tick_marker()
            tick_motion()
        except Exception as e:  # 여기서 죽으면 15초 제한·2초 감시가 같이 꺼진 채 다리는 계속 걷는다
            try:
                stop()  # 이것마저 실패하면 남은 명령 시간이 끝날 때 tick_motion이 다시 멈춤
            except Exception:
                pass
            try:
                send("!", "loop", str(e) or "오류")
            except Exception:
                pass
        time.sleep_ms(20)


def stream():
    me = st  # upload.py가 재시작 없이 main.py를 다시 실행하면 st가 새로 생긴다 → 이전 스레드는 끝남
    while st is me:
        if st["period"]:
            t0 = now()
            t = time.ticks_diff(t0, st["t0"])
            if st["chans"]:
                st["xs"] = 0  # 이 D 줄에서는 0xB0을 한 번만 (xs_cached)
                try:
                    vals = [read(c) for c in st["chans"]]
                finally:
                    st["xs"] = None
                send("D", t, *vals)
            for name in st["events"]:
                try:
                    v = locked(EVENTS[name])
                except Exception as e:
                    report(name, e)
                    continue
                gap = EVENT_RESEND_MS.get(name)
                again = gap is not None and v != "-" and time.ticks_diff(t0, st["last_t"].get(name, t0)) >= gap
                if st["last"].get(name) != v or again:
                    st["last"][name] = v
                    st["last_t"][name] = t0
                    send("E", t, name, v)
            time.sleep_ms(max(STREAM_MIN_MS, st["period"] - time.ticks_diff(now(), t0)))  # 읽은 시간을 빼서 D 간격을 주기에 맞춤
        else:
            time.sleep_ms(50)


dog.set_default_pose()
dog.set_gait_params(*GAIT)
time.sleep(1)
if imu:
    try:
        gyro_zero()  # 선 자세로 가만히 있을 때. 걷기 시작 때는 방향만 0으로 (c_follow)
    except Exception:
        imu = None  # IMU를 못 읽으면 yaw를 쌓지 않음. roll · pitch는 읽을 때마다 read 오류로 Pi에 알려짐
Hiwonder.startMain(stream)
# main은 스레드로 돌리지 않는다. 이 파일이 끝나면 REPL이 켜져 같은 시리얼에서 Pi 명령을 가로챈다.
# Ctrl-C(upload.py)로 끊으면 멈추고 REPL로 돌아간다. 스트림도 꺼서 파일 올리는 대화에 섞이지 않게 한다.
try:
    main()
finally:
    stop()
    st["period"] = 0
