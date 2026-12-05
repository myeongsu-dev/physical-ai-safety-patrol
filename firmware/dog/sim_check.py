"""셀프 체크: python firmware/dog/sim_check.py
가짜 Hiwonder 모듈로 main.py를 PC에서 불러 명령 처리·자동 정지·초음파 정지·2초 감시를 확인한다 (실제 로봇 없이)."""
import importlib.util
import subprocess  # noqa: F401  아래 가짜 select를 끼우기 전에 불러 둠 (Linux subprocess는 select.select를 씀, upload.py가 import)
import sys
import time
import types
from pathlib import Path

sent, moves, clock = [], [], [0]
sonar_cm = [60.0]
boom = [0]  # 0보다 크면 dog.move가 그 횟수만큼 예외 (라이브러리 오류 흉내)


def mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m


class Dog:
    def move(self, s, a):
        if boom[0]:
            boom[0] -= 1
            raise OSError("i2c")
        moves.append((s, a))
    def set_default_pose(self, *a): pass
    def set_gait_params(self, *a): moves.append(("gait",) + a)


class Sonar:
    def __init__(self, *a): pass
    def getDistance(self): return sonar_cm[0]


class Cam:
    YELLOW = 4
    BLACK = 5
    def __init__(self, *a): pass
    line = [bytes(7), bytes([5, 80, 60, 70, 50, 90, 70]), bytes(7)]  # 위 · 가운데 · 아래 구역 (patrol_cam 0xB0)
    marker = bytes([1, 7, 80, 60, 20, 0, 0])  # ArUco 7번 (patrol_cam 0xB1)
    rows = bytes(16)  # 매 줄 찾기 (patrol_cam 0xB2). 0이면 예전 펌웨어 (첫 바이트가 0xB2가 아님)
    rows3 = bytes(8)  # 왼쪽 · 오른쪽 가지 (patrol_cam 0xB3). 0이면 예전 펌웨어
    reads = []        # 읽은 레지스터 번호 (몇 번 읽는지 셈)
    class iic:  # 레지스터 번호를 쓰고 따로 읽음
        reg = None
        @staticmethod
        def writeto(addr, buf): Cam.iic.reg = (addr, bytes(buf))
        @staticmethod
        def readfrom(addr, n):
            Cam.reads.append(Cam.iic.reg[1][0])
            if Cam.iic.reg == (0x53, bytes([0xB3])) and n == 8:
                return Cam.rows3
            if Cam.iic.reg == (0x53, bytes([0xB1])) and n == 7:
                return Cam.marker
            if Cam.iic.reg == (0x53, bytes([0xB2])) and n == 16:
                return Cam.rows
            assert Cam.iic.reg == (0x53, bytes([0xB0])) and n == 21, Cam.iic.reg
            return Cam.line[0] + Cam.line[1] + Cam.line[2]


class Tube:
    px = set()                      # 켜진 칸 (x, y)
    def drawBitMap(self, cols):     # 실기: 16개 값, 왼쪽 세로줄부터, 비트 y = y번째 줄. 화면 전체를 바꿈
        assert len(cols) == 16 and all(0 <= c < 256 for c in cols), cols
        sent.append("tube bitmap")
        Tube.px = {(x, y) for x, c in enumerate(cols) for y in range(8) if c >> y & 1}
    def showNum(self, n): sent.append(f"tube {n}")
    def drawStr(self, x, y, s): sent.append(f"tube {s}")
    def clear(self): sent.append("tube clear"); Tube.px.clear()
    def setBrightness(self, n): pass


class MP3:
    def __init__(self, *a): pass
    def volume(self, v): sent.append(f"vol {v}")
    def play(self, n): sent.append(f"track {n}")


mod("Hiwonder", Battery_power=lambda: 8520, Digitaltube=Tube, startMain=lambda f: None)
mod("Hiwonder_IIC", IIC=lambda n: n, I2CSonar=Sonar, MP3=MP3, MPU=lambda: types.SimpleNamespace(read_accel_data=lambda: [0.0, 0.0, 9.8], read_gyro_data=lambda: [65.8, 6.2, 32.1]), ESP32S3Cam=Cam)
mod("HW_MechDog", MechDog=Dog)
mod("select", POLLIN=1, poll=lambda: types.SimpleNamespace(register=lambda *a: None, poll=lambda t: []))  # 받은 글자 없음
# MicroPython 시간 함수
time.ticks_ms = lambda: clock[0]
time.ticks_add = lambda a, b: a + b
time.ticks_diff = lambda a, b: a - b
time.sleep_ms = lambda ms: None
time.sleep = lambda s: None


class Halt(BaseException):
    """반복문을 한 바퀴 뒤 끝내려고 (Exception이 아니라서 main 안에서 안 잡힘)"""


def one_loop(fn):
    def halt(ms):
        raise Halt
    time.sleep_ms = halt
    try:
        fn()
    except Halt:
        pass
    time.sleep_ms = lambda ms: None


# main.py는 맨 끝에서 main()을 직접 돌리므로(REPL 막기) 불러올 때 한 바퀴 뒤 끊는다
spec = importlib.util.spec_from_file_location("dt", Path(__file__).with_name("main.py"))
dt = importlib.util.module_from_spec(spec)
one_loop(lambda: spec.loader.exec_module(dt))
assert moves[-1] == (0, 0)  # main이 끝나면 멈춤 (Ctrl-C로 끊을 때)
assert dt.line_color == Cam.BLACK  # 미션맵 선은 검은 테이프
dt.sys = types.SimpleNamespace(stdin=None, stdout=types.SimpleNamespace(write=lambda s: sent.append(s.rstrip("\n"))))


def cmd(*parts):
    """Pi가 보내는 것과 같은 줄을 넣고 보드의 마지막 답을 돌려줌"""
    sent.clear()
    dt.on_line("CMD|" + "|".join(str(p) for p in parts) + "|$\n")
    return sent[-1] if sent else ""


# 정보: 명령·숫자 채널·이벤트 채널
assert cmd("V") == "CMD|V|%s|M,F,R,U,G,S,P,L,A,C,T,V,6|bat,sonar,roll,pitch,yaw,line,far,mid,near,rows,phi,off,br,bd,brl,brr,mky,mks,steer,loop_ms|color|$" % dt.VERSION, sent
# upload.py: 올릴 때 VERSION 뒤에 +해시, 줄바꿈이 달라도 같은 해시
spec = importlib.util.spec_from_file_location("upload", Path(__file__).with_name("upload.py"))
upload = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upload)
src = Path(__file__).with_name("main.py").read_bytes()
h = upload.code_hash(src)
assert ('VERSION = "%s+%s"' % (dt.VERSION, h)).encode() in upload.stamp(src)
assert upload.code_hash(src.replace(b"\n", b"\r\n")) == h and upload.stamp(upload.stamp(src)).count(b"+") == upload.stamp(src).count(b"+")
assert cmd("6") == "CMD|6|8520|$"
# 이동: 시간 뒤 자동 정지 + done 이벤트
assert cmd("M", 50, 25, 1000) == "CMD|M|ok|$" and moves[-1] == (50, 25)
clock[0] = 999; dt.tick_motion(); assert moves[-1] == (50, 25)
clock[0] = 1000; dt.tick_motion(); assert moves[-1] == (0, 0) and "done" in sent[-1]
# 시간 없는 이동·최대 시간
assert cmd("M", 50, 0, 0).startswith("CMD|!|M|")
cmd("M", 50, 0, 99999); assert dt.st["until"] == clock[0] + dt.MAX_MS
cmd("S")
# 초음파 정지 걷기: 14cm 안 3번 연속이면 정지, 18cm 밖이면 재출발
clock[0] = 0
cmd("U", 50, 14, 18, 10000); assert moves[-1] == (50, 0)
sonar_cm[0] = 13.0
dt.tick_motion(); dt.tick_motion(); assert moves[-1] == (50, 0)  # 2번은 아직
dt.tick_motion(); assert moves[-1] == (0, 0) and "|stop|13.0|" in sent[-1]
sonar_cm[0] = 6553.5  # 못 잰 값: -1로 보내고 정지·재개 판단에 쓰지 않음
assert dt.read("sonar") == -1
dt.tick_motion(); assert moves[-1] == (0, 0)
sonar_cm[0] = 25.0
dt.tick_motion(); assert moves[-1] == (50, 0) and "|resume|25.0|" in sent[-1]
cmd("S")
# 마지막 안전장치: M · F로 앞으로 걷는 중 앞 10 cm 안이 3번(0.1초 간격) 연속이면 멈추고 E|stop
sonar_cm[0] = 8.0
clock[0] = 5000  # 위 시험이 시계를 되돌려 놓아서
cmd("M", 50, 10, 5000)
for _ in range(2):
    clock[0] += 100; dt.tick_motion()
assert moves[-1] == (50, 10)
clock[0] += 100; sent.clear(); dt.tick_motion()
assert moves[-1] == (0, 0) and dt.st["mode"] is None and any("|stop|8.0|" in x for x in sent), sent
cmd("M", -50, 0, 5000)                                # 뒤로 걷기 · 제자리는 앞을 막아도 안 멈춤
for _ in range(4):
    clock[0] += 100; dt.tick_motion()
assert moves[-1] == (-50, 0)
cmd("S"); sonar_cm[0] = 100.0  # 앞이 빔 (HIDDEN_CM 안이면 선이 가려진 것으로 봄)
dt.st["msteer"] = None         # 위 M 시험의 조향이 아래 F 시험의 찾는 쪽에 들어가지 않게
# 선 따라가기: 선 x=80(가운데)이면 직진
Cam.line = [bytes(7), bytes([5, 80, 60, 0, 0, 0, 0]), bytes([5, 80, 100, 0, 0, 0, 0])]
cmd("F", 50, 25, 10000); dt.tick_motion(); assert moves[-1] == (50, 0)


def follow(far, mid, near=-2):
    """세 구역 선 x (-1은 없음). near를 안 주면 가운데와 같은 x"""
    near = mid if near == -2 else near
    Cam.line = [bytes([5, x, y, max(0, x - 12), y - 19, min(159, x + 12), y + 19]) if x >= 0 else bytes(7)
                for x, y in ((far, 20), (mid, 60), (near, 100))]
    clock[0] += 20
    dt.tick_motion()
    return moves[-1]
def fresh(amax=25):  # 새로 출발
    cmd("S"); cmd("F", 50, amax, 10000); dt.gyro["yaw"] = 0.0
def run(far, mid, near=-2, n=50):  # 한 걸음(0.7초)보다 길게
    for _ in range(n):
        m = follow(far, mid, near)
    return m
fresh(); assert run(80, 80) == (50, 0)                # 가운데 · 곧은 선: 직진
fresh(); assert run(100, 100)[1] < 0                  # 선이 오른쪽: 오른쪽으로
fresh(); assert run(60, 60)[1] > 0                    # 왼쪽: 왼쪽으로
fresh(); assert run(98, 90, 80)[1] < 0               # 곧은 선이 몸에 비스듬히 오른쪽으로 뻗음: 선 방향(오른쪽)으로 돎
# 곡선: 아래 칸이 선 위, 몸은 같은 중심 원 (위 x는 그 기하로 계산한 값). 반지름 100 cm 오른쪽 → 걸으며 조향 약 -16
fresh(); m = run(121, 98, 80); assert m[0] == 50 and -20 < m[1] < -10, m
# 반지름 30 cm 오른쪽 (위 칸은 화면 밖): 필요한 도는 속도 약 15°/s → 최대 조향 40이면 걸으며 약 -35, 급한 곡선이라 보폭은 SLOW_STRIDE
fresh(40); m = run(-1, 158, 80); assert m[0] == dt.SLOW_STRIDE and -40 <= m[1] <= -30, m
fresh(40); m = run(-1, 2, 80); assert m[0] == dt.SLOW_STRIDE and 30 <= m[1] <= 40, m   # 왼쪽도 같게
# 최대 조향 25(초당 약 9.5°)로는 못 도니 보폭 30 · 조향 40으로 돎, 곡선이 풀리면 다시 걸음
fresh(25); assert run(-1, 158, 80) == (30, -40)
assert run(80, 80)[0] == 50
def edge_band(x1, x2):  # 위 구역 띠를 가로 범위로 (U자에서 옆으로 누운 테이프)
    Cam.line[0] = bytes([5, (x1 + x2) // 2, 20, x1, 1, x2, 39]); clock[0] += 20; dt.tick_motion(); return moves[-1]
# 위 구역 띠가 화면 끝에 닿아도 제자리로 돌지 않고 걸으며 그쪽으로 꺾음 (1.18.0에서 제자리로 돌다 선을 밀어냄)
fresh(40); run(80, 80, 80, 20); m = edge_band(0, 93); assert m[0] == 50 and m[1] > 0, m
fresh()                                               # 한 걸음마다 좌우로 흔들리는 선(머리 흔들림)은 평균 0이라 크게 안 꺾음
for k in range(70):
    m = follow(80 + (20 if (k // 9) % 2 else -20), 80 + (15 if (k // 9) % 2 else -15))
assert abs(m[1]) <= 8, m
# 어느 선인지는 아래 칸이 정함
fresh(); run(80, 80, 80, 10); m = moves[-1]
assert follow(80, 84, -1)[0] == 50                    # 아래 칸이 잠깐 빠져도 가운데 칸이 이어지면 계속 걸음
for _ in range(50):                                   # 0.5초 넘게 아래 칸이 없으면 놓친 것 → 0.25초 뒤 제자리 찾기
    m = follow(80, 84, -1)
assert m == (dt.SEARCH_STRIDE, dt.st["side"] * dt.SEARCH_ANGLE), m
fresh(); run(80, 80, 80, 10)
follow(80, 150, -1); assert dt.st["search"] is not None  # 아래 칸 없이 가운데 칸이 멀리 튀면(옆 줄일 수 있음) 놓친 것
fresh(); m = moves[-1]; assert follow(80, -1, -1) == m  # 위 칸만 보이면 놓친 것: 잠깐(SEARCH_DELAY_MS)은 하던 대로
for _ in range(15):
    m = follow(30, -1, -1)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m                   # 위 칸 선 쪽으로 걷지 않고 제자리에서 찾음 (side 기본 왼쪽)
# 놓치면: 마지막으로 꺾던 쪽으로 제자리 돌기, 다시 잡는 선은 아래 · 가운데 칸에 찾는 쪽으로
fresh(); run(100, 100)
for _ in range(15):
    m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE), m                  # 오른쪽으로 꺾다 놓치면 오른쪽
fresh(); run(60, 60)
for _ in range(15):
    m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m                   # 왼쪽이면 왼쪽
assert follow(40, -1, -1) == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE)      # 위 칸에만 보이는 선은 옆 줄일 수 있어 계속 찾음
assert follow(-1, 150, 150) == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE)    # 찾는 쪽(왼쪽) 반대 끝에 보이는 선도 이미 지나친 줄
assert follow(70, 70)[0] == 50                        # 찾는 쪽에 다시 보이면 바로 걷기
fresh(); run(60, 60)
dt.gyro["yaw"] = 0.0
for _ in range(40):
    follow(-1, -1)
# 양쪽 찾기 (리뷰 F13): 찾는 쪽(왼쪽)으로 SEARCH_FIRST_DEG 돌아도 없으면 반대로 돌며 search를 다시 알리고,
# 출발 방향 오른쪽 SEARCH_BACK_DEG까지 봐도 없으면 멈추고 E lost
dt.gyro["yaw"] = 60.0; sent.clear(); m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE) and dt.st["mode"] == "follow" and not any("|lost|" in x for x in sent), (m, sent)
dt.gyro["yaw"] = dt.SEARCH_FIRST_DEG + 5.0; sent.clear(); m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE) and any("|search|-1|" in x for x in sent) and dt.st["mode"] == "follow", (m, sent)
dt.gyro["yaw"] = 0.0; assert follow(-1, -1) == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE)          # 출발 방향을 지나 오른쪽으로
dt.gyro["yaw"] = -40.0; follow(-1, 150, 150); assert dt.st["search"] is None    # 오른쪽에 보이는 선은 이제 받음
fresh(); run(60, 60)
for _ in range(15):
    follow(-1, -1)
dt.gyro["yaw"] = dt.SEARCH_FIRST_DEG + 5.0; follow(-1, -1)
dt.gyro["yaw"] = -dt.SEARCH_BACK_DEG + 5.0; sent.clear(); follow(-1, -1); assert dt.st["mode"] == "follow"
dt.gyro["yaw"] = -dt.SEARCH_BACK_DEG - 5.0; sent.clear(); follow(-1, -1)
assert dt.st["mode"] is None and moves[-1] == (0, 0) and any("|lost|" in x for x in sent), sent
fresh(); run(60, 60); dt.gyro["yaw"] = 0.0                                                    # 자이로가 있으면 시간으로는 안 바꿈
for _ in range(dt.SEARCH_FIRST_MS // 20 + 5):
    m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m
bias, dt.gyro["bias"] = dt.gyro["bias"], None                                                 # 자이로가 없으면 시간으로 반대쪽 · 끝
fresh(); run(60, 60)
for _ in range(dt.SEARCH_FIRST_MS // 20 + 5):
    m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE), m
for _ in range((dt.SEARCH_MS - dt.SEARCH_FIRST_MS) // 20):
    follow(-1, -1)
assert dt.st["mode"] is None and moves[-1] == (0, 0)
dt.gyro["bias"] = bias
# 앞 HIDDEN_CM 안에 무엇이 있어 선이 가려지면 돌며 찾지 않고 서서 기다림, 비키면 그때 찾음 (출발 때 앞 로봇)
old_sonar = sonar_cm[0]
fresh(); run(60, 60); sonar_cm[0] = 12.0
for _ in range(15):
    m = follow(-1, -1)
assert m == (0, 0) and dt.st["search"] is None and dt.st["mode"] == "follow", m
sonar_cm[0] = 100.0
for _ in range(25):
    m = follow(-1, -1)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m
sonar_cm[0] = old_sonar


# 매 줄 찾기 (0xB2, rowscan.h pack과 같은 형식)
SEQ = [0]
def rows(phi=0.0, a=0.0, n=60, fit=True, seen=True, flat=False, bx=80, top=30.0, branch=0, bd=0.0, bot=16.75, kappa=0.0,
         corner=0, cl=False, cd=0.0):
    SEQ[0] = (SEQ[0] + 1) & 0xFF
    def s16(v):
        v = int(round(v)) & 0xFFFF
        return [v & 0xFF, v >> 8]
    f = (1 if seen else 0) | (2 if fit else 0) | (4 if flat else 0) | (8 if branch < 0 else 0) | (16 if branch > 0 else 0)
    f |= (32 if corner in (-1, 2) else 0) | (64 if corner in (1, 2) else 0) | (128 if cl else 0)
    return bytes([0xB2, f, n, bx] + s16(a * 100) + s16(phi * 10) + s16(kappa * 10000) + [int(top * 4), int(bd * 4), 10, int(bot * 4), SEQ[0], int(cd * 4)])
def rfollow(**k):
    Cam.rows = rows(**k); clock[0] += 20; dt.tick_motion(); return moves[-1]
def rrun(n=50, **k):
    for _ in range(n):
        m = rfollow(**k)
    return m
Cam.rows = rows(phi=-45.6, a=-1.23, branch=1, bd=26.0)
r = dt.row_scan()
assert r["fit"] and r["phi"] == -45.6 and r["a"] == -1.23 and r["branch"] == 1 and r["bd"] == 26.0 and r["top"] == 30.0, r
real_rf = Cam.iic.readfrom
Cam.iic.readfrom = staticmethod(lambda addr, n: bytes([167]) + rows(phi=12.3)[:15])   # 한 칸 밀림 (#40)
assert dt.row_scan()["phi"] == 12.3
Cam.iic.readfrom = real_rf
Cam.rows = bytes(16); assert dt.row_scan() is None                                   # 예전 펌웨어
Cam.line = [bytes(7), bytes(7), bytes(7)]                                             # 세 구역은 안 봄
fresh(); assert rrun() == (50, 0)                                                     # 곧은 선 가운데: 직진
fresh(); assert rrun(phi=20)[1] < 0 and rrun(a=1.5)[1] < 0                            # 선이 오른쪽으로 감 · 오른쪽에 있음: 오른쪽
fresh(); assert rrun(phi=-20)[1] > 0
fresh(40); assert rrun(phi=45) == (30, -40)                                           # 너무 급함: 보폭 30 · 조향 40으로 오른쪽
# 제자리 돌기에서 나오는 것은 짧은 평균(PIVOT_WIN_MS)으로 (리뷰 F12): 급한 곡선(70°)이 끝나면 0.25초 안에 나오고,
# 나올 때 한 걸음 기록을 지워 지난 곡선 값으로 꺾지 않음 (예전 0.7초 평균이면 약 0.5초 더 돌았음)
fresh(40); assert rrun(phi=70) == (30, -40) and dt.st["pivot"]
k = 0
while rfollow() == (30, -40):
    k += 1
    assert k < 50
assert k * 20 <= 250, k * 20
assert not dt.st["pivot"] and moves[-1][1] == 0 and len(dt.st["win"]) == 1, (moves[-1], dt.st["win"])
assert rfollow() == (50, 0)                                                           # 곧으면 보폭도 그대로
fresh(40); rrun(phi=-15, n=20); k = 0                                                 # 들어가는 것도 짧은 평균: 0.2초 안
while rfollow(phi=-70) != (30, 40):
    k += 1
    assert k < 50
assert k * 20 <= 200, k * 20
# 보폭 줄이기에 히스테리시스 (리뷰 F15): 최대의 0.5를 넘으면 30, 0.35 밑으로 내려가야 50
fresh(40)
assert rrun(phi=-15)[0] == 50 and rrun(phi=-23)[0] == 50                              # 사이 값: 들어가지 않음
assert rrun(phi=-30)[0] == dt.SLOW_STRIDE and rrun(phi=-23)[0] == dt.SLOW_STRIDE       # 사이 값: 나오지 않음
assert rrun(phi=-15)[0] == 50
# 0xB2 읽기가 실패한 반복은 건너뜀 (리뷰 F18): 예전 방식(0xB0) 값을 섞지 않고 조향 · 한 걸음 기록 그대로,
# ROWS_FAIL_SKIP번 넘게 이어지면 선 놓침으로 찾기
fresh(40); m0 = rrun(phi=20, n=20); w0 = list(dt.st["win"]); n0 = len(moves)
real_rf = Cam.iic.readfrom
def fail_b2(addr, n):
    Cam.reads.append(Cam.iic.reg[1][0])
    if Cam.iic.reg[1][0] == 0xB2:
        raise OSError("i2c")
    return real_rf(addr, n)
Cam.iic.readfrom = staticmethod(fail_b2); Cam.reads.clear()
clock[0] += 20; dt.tick_motion()
assert len(moves) == n0 and dt.st["win"] == w0 and 0xB0 not in Cam.reads and dt.st["search"] is None, (moves[n0:], Cam.reads)
Cam.iic.readfrom = staticmethod(lambda addr, n: bytes(16) if Cam.iic.reg[1][0] == 0xB2 else real_rf(addr, n))   # 첫 바이트가 안 맞아도 실패
clock[0] += 20; dt.tick_motion(); assert len(moves) == n0 and dt.st["rs_fail"] == 2
Cam.iic.readfrom = staticmethod(fail_b2)
for _ in range(dt.ROWS_FAIL_SKIP - 2):
    clock[0] += 20; dt.tick_motion()
assert len(moves) == n0 and dt.st["search"] is None
clock[0] += 20; sent.clear(); dt.tick_motion()
assert dt.st["search"] is not None and any("|search|" in x for x in sent) and 0xB0 not in Cam.reads, sent
Cam.iic.readfrom = real_rf
assert rfollow()[0] in (50, dt.SLOW_STRIDE) and dt.st["search"] is None and dt.st["rs_fail"] == 0   # 다시 읽히면 그대로 따라감
# 놓치면 선이 가던 쪽으로 찾음: 오른쪽 곡선을 따라가다 놓치면 오른쪽 (전에는 평균 조향 부호 · 새 F 기본값 왼쪽)
fresh(40); rrun(phi=25, a=0.5, n=20)
for _ in range(25):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE), m
fresh(40); rrun(phi=-25, a=-0.5, n=20)
for _ in range(25):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m
# 새로 출발했는데 선이 오른쪽 끝에 몇 줄만 보임(못 맞춤): 기본값 왼쪽이 아니라 오른쪽으로 찾음 (12-02 T자 오른쪽 돌기 뒤)
fresh(40)
for _ in range(25):
    m = rfollow(fit=False, n=3, bx=150)
assert m == (dt.SEARCH_STRIDE, -dt.SEARCH_ANGLE), m
# 곧은 길에서 비켜남이 남아 있으면(선이 0.5 cm 오른쪽, 몸이 5° 틀어져 두 항이 상쇄) 시간이 갈수록 오른쪽으로 더 꺾음 (12-02 실측)
fresh(40); m0 = rfollow(phi=-5, a=0.5)
for _ in range(40):
    m1 = rfollow(phi=-5, a=0.5)                                                       # 0.8초
for _ in range(110):
    m2 = rfollow(phi=-5, a=0.5)                                                       # 3초
assert m2[1] < m1[1] < m0[1] + 1 and m2[1] <= -4, (m0, m1, m2)   # KI 1 · I_MAX 2 (리뷰 F16, 예전 3 · 6이면 -18)
assert abs(dt.st["ia"]) <= dt.ROWS_I_MAX / dt.ROWS_KI + 1e-9
for _ in range(10):
    rfollow(seen=False, fit=False, n=0, bx=255)                                       # 놓치면 지움
assert dt.st["ia"] == 0.0
fresh(40); rrun(phi=30, a=1.5, n=100); assert abs(dt.st["ia"]) < 0.05                 # 곡선에서는 쌓지 않음
fresh(); assert rrun() == (50, 0) and dt.st["ia"] == 0.0                              # 가운데 · 곧으면 그대로
# 곡률만큼 미리 돎: 왼쪽으로 휘기 시작한 선(방향 -12°, 오른쪽 0.7 cm)은 곡률 -0.045이면 더 왼쪽으로, 튀는 값은 0.1에서 자름 (12-02 r_R 12.9초)
fresh(40); m0 = rrun(phi=-12, a=0.7, n=60)
fresh(40); m1 = rrun(phi=-12, a=0.7, kappa=-0.045, n=60)
assert m1[1] > m0[1] + 8, (m0, m1)
fresh(40); m2 = rrun(kappa=0.5, n=60); fresh(40); m3 = rrun(kappa=0.1, n=60)
assert m2 == m3 and m3[1] < 0, (m2, m3)
# 왼쪽으로 꺾이던 선이 U자 꼭대기에서 맞춤이 끊겨도(맨 아래 띠는 가운데보다 조금 오른쪽) 왼쪽으로 찾음 (2026-12-02 실기)
fresh(40); rrun(phi=-50, a=0.5, n=20)
for _ in range(25):
    m = rfollow(fit=False, n=40, bx=82)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m
fresh(40)                                                                             # 다음 시험: 오른쪽으로 찾는 중에서 시작
for _ in range(25):
    rfollow(fit=False, n=3, bx=150)
# 찾는 중: 먼 곳에만 보이는 선(가까이 안 내려옴)이나 비켜남이 화면 밖인 값은 따라가지 않고 계속 같은 쪽으로 (U자 뒤 좌우로 번갈아 돌았음)
assert rfollow(phi=-40, a=1.0, n=12, bot=26.0)[1] == -dt.SEARCH_ANGLE and dt.st["search"] is not None
assert rfollow(phi=-40, a=25.0, n=12)[1] == -dt.SEARCH_ANGLE and dt.st["search"] is not None
# 찾는 중: 비스듬히 지나가는 선(가로지름)은 지나치고, 선 방향에 가까운 선은 반대쪽이어도 받음
assert rfollow(phi=70, a=-3, n=40)[1] == -dt.SEARCH_ANGLE and dt.st["search"] is not None
m = rfollow(phi=-20, a=-2, n=40); assert dt.st["search"] is None and m[0] in (50, dt.SLOW_STRIDE), m   # 다시 걸음 (급하면 보폭을 줄임)
# 마커 없는 L자 모서리 (1.33.0): 선이 보이는 동안에는 강제로 돌지 않고 방향만 기억했다가,
# 실제로 선이 끊겼을 때(search) 그쪽으로 돌며 찾음. 2장만 보이거나 L자 아니면 무시, 직선이 오래 이어지면 기억 만료
fresh(40); rrun(n=10)
for _ in range(2):
    rfollow(corner=-1, cl=True, cd=20.0)
assert dt.st["corner"] is None
rfollow(corner=-1, cl=False, cd=20.0); rfollow(corner=-1, cl=True, cd=20.0); rfollow(corner=-1, cl=True, cd=20.0)
assert dt.st["corner"] is None                                                         # 중간에 L자 아님이 끼면 다시 셈
fresh(40); rrun(n=10); sent.clear()
for _ in range(3):
    m = rfollow(corner=-1, cl=True, cd=20.0)
assert dt.st["corner"] is not None and dt.st["corner"][0] == 1 and m[0] in (50, dt.SLOW_STRIDE), m
assert any("|corner|1|" in x for x in sent), sent
# 직선이 계속 보이면 강제로 돌지 않고 그대로 직진, 반대쪽 작은 흔들림에도 기억한 방향 유지
for _ in range(20):
    m = rfollow(phi=3, a=0.3)
assert m[0] in (50, dt.SLOW_STRIDE) and dt.st["side"] == 1 and dt.st["search"] is None, m
# 실제로 선이 끊기면 기억해 둔 왼쪽(+1)으로 찾고 search 이벤트 기록
sent.clear()
for _ in range(25):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE) and any("|search|1|" in x for x in sent), (m, sent)
# 오탐 뒤 직선이 CORNER_MEM_MS 넘게 이어지면 기억을 지움
fresh(40); rrun(n=10)
for _ in range(3):
    rfollow(corner=-1, cl=True, cd=20.0)
assert dt.st["corner"] is not None
for _ in range(185):                                                                   # 3.7초 > CORNER_MEM_MS
    m = rfollow()
assert dt.st["corner"] is None and m == (50, 0), (dt.st["corner"], m)
fresh(40); rrun(n=10)
for _ in range(3):
    rfollow(corner=1, cl=True, cd=35.0)
assert dt.st["corner"] is None                                                         # 아직 멀면(CORNER_D 밖) 안 셈
dt.st["marker_t"] = dt.now()
for _ in range(3):
    rfollow(corner=1, cl=True, cd=18.0)
assert dt.st["corner"] is None                                                         # 마커 바로 뒤: Pi가 정함
dt.st["marker_t"] = None
# 직각 모서리: 곧은 길에서 먼 끝이 살짝 오른쪽이어도, 왼쪽에 붙은 가지가 보였으면 왼쪽으로 찾음 (12/04 실기)
fresh(40); rrun(phi=3, a=0.5, n=20); assert dt.st["side"] == -1
for _ in range(5):
    rfollow(flat=True, n=30, branch=-1)
for _ in range(25):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m == (dt.SEARCH_STRIDE, dt.SEARCH_ANGLE), m
fresh(40)
for _ in range(25):
    rfollow(seen=False, fit=False, n=0, bx=255)
assert rfollow(flat=True, n=20)[1] == dt.SEARCH_ANGLE                                # 가로지르는 선만: 계속 찾음
# 앞이 막혀 선이 가려지면(매 줄도) 서서 기다림
fresh(); rrun(n=10); sonar_cm[0] = 12.0
for _ in range(15):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m == (0, 0) and dt.st["search"] is None, m
fresh(); rrun(n=10); sonar_cm[0] = 20.0                                              # 15 cm 밖(예전 30 cm 안)이면 돌며 찾음 (리뷰 F17)
for _ in range(30):
    m = rfollow(seen=False, fit=False, n=0, bx=255)
assert m[0] == dt.SEARCH_STRIDE and dt.st["search"] is not None, m
sonar_cm[0] = old_sonar
# 갈림길 돌기 R: 40° 전에는 선이 보여도 계속 돌고, 넘은 뒤 선 방향이 20° 안이거나 선이 옆으로 2.5 cm 넘게 밀리면 바로 따라가기
# (2026-12-02 T자 오른쪽: 방향만 기다리면 선을 지나쳐 놓침)
def turn_to(yaw, **k):
    dt.gyro["yaw"] = yaw
    return rfollow(**k)
assert cmd("R", 30, -40, 50, 40, 15000) == "CMD|R|ok|$" and moves[-1] == (30, -40) and dt.gyro["yaw"] == 0.0
assert cmd("R", 30, 0, 50, 40, 1000).startswith("CMD|!|R|")                          # 조향 없으면 거부
cmd("R", 30, -40, 50, 40, 15000)
assert turn_to(-20, phi=5) == (30, -40) and dt.st["mode"] == "turn"                   # 40° 전
assert turn_to(-50, phi=40, a=1.0) == (30, -40) and dt.st["mode"] == "turn"           # 아직 비스듬하고 선이 가운데
assert turn_to(-60, phi=10, bot=26.0) == (30, -40) and dt.st["mode"] == "turn"         # 먼 곳에만 보이는 선
assert turn_to(-55, phi=3, a=4.9) == (30, -40) and dt.st["mode"] == "turn"            # 나란하지만 도는 쪽(오른쪽) 앞 5 cm: 더 돎
sent.clear(); turn_to(-60, phi=26, a=-2.8)                                            # 선이 반대쪽으로 밀림 → 따라가기
assert dt.st["mode"] == "follow" and any("|turn|" in x for x in sent) and dt.st["side"] == -1, sent
assert rfollow(phi=10)[0] == 50 and dt.st["until"] > clock[0]                          # 남은 시간만큼 F 보폭으로
cmd("R", 30, 40, 50, 40, 15000)
assert turn_to(-50, phi=0) == (30, 40) and dt.st["mode"] == "turn"                    # 반대로 돈 것은 안 침
turn_to(45, phi=15); assert dt.st["mode"] == "follow" and dt.st["side"] == 1         # 왼쪽: 방향이 20° 안
cmd("R", 30, -40, 50, 40, 15000); Cam.rows = bytes(16)                                # 예전 비전 펌웨어: 넘기지 않고
dt.gyro["yaw"] = -100; clock[0] += 20; dt.tick_motion(); assert dt.st["mode"] == "turn"
sent.clear(); dt.gyro["yaw"] = -125; clock[0] += 20; dt.tick_motion()                  # 120° 넘으면 멈추고 lost
assert dt.st["mode"] is None and moves[-1] == (0, 0) and "lost" in sent[-1], sent
# 기록 채널: 줄 수 · 방향 · 비켜남 · 가지 (못 맞추면 999, 예전 펌웨어면 rows -1)
Cam.rows = rows(phi=-12.34, a=0.56, branch=-1); dt.st["rs_t"] = None
assert dt.CHANNELS["rows"]() == 60 and dt.CHANNELS["phi"]() == -12.3 and dt.CHANNELS["off"]() == 0.6 and dt.CHANNELS["br"]() == -1
Cam.rows = rows(fit=False); clock[0] += 100
assert dt.CHANNELS["phi"]() == 999 and dt.CHANNELS["off"]() == 999
Cam.rows = bytes(16); clock[0] += 100
assert dt.CHANNELS["rows"]() == -1
# 스트림이 부르는 길(read: bus를 잡은 채 채널 함수)로도 멈추지 않음 (채널 안에서 bus를 다시 잡으면 스레드가 멈췄음)
import threading
got = []
th = threading.Thread(target=lambda: got.append([dt.read(c) for c in ("rows", "phi", "off", "br")]), daemon=True)
Cam.rows = rows(phi=7.0, a=-0.5); clock[0] += 100
th.start(); th.join(2)
assert got == [[60, 7.0, -0.5, 0]], got
cmd("S")
# 조향 표 거꾸로: 도는 속도 → 조향
assert dt.steer_for(0) == 0 and dt.steer_for(6.2) == 20 and dt.steer_for(-12.7) == -30 and dt.steer_for(99) == 40
assert dt.interp(dt.SPEED_TABLE, 50) == (4.2 + 6.5) / 2
Cam.line = [bytes(7), bytes([5, 80, 60, 70, 50, 90, 70]), bytes(7)]
cmd("S")
# 선 위치: 가운데 구역 먼저, 없으면 위 구역, 둘 다 없으면 -1
assert dt.ch_line() == 80
Cam.line = [bytes([5, 30, 20, 20, 10, 40, 30]), bytes(7), bytes(7)]; assert dt.ch_line() == 30
Cam.line = [bytes(7), bytes([5, 80, 60, 0, 0, 0, 0]), bytes([5, 40, 100, 0, 0, 0, 0])]; assert dt.ch_line() == 40  # 아래 먼저
Cam.line = [bytes(7), bytes(7), bytes(7)]; assert dt.ch_line() == -1
# 비전 모듈이 응답을 늦게 채우면 읽기 주소 바이트 0xA7(167)이 맨 앞에 와 한 칸 밀림 (#40, 로봇 A 실측 바이트 그대로)
real = Cam.iic.readfrom
def raw(b):
    Cam.iic.readfrom = staticmethod(lambda addr, n: bytes(b))
shifted = [167, 5, 15, 19, 0, 0, 31, 39, 5, 10, 59, 0, 40, 20, 79, 5, 5, 99, 0, 80, 10]
raw(shifted); assert dt.line_xs() == (15, 10, 5)
raw(shifted[1:] + [119]); assert dt.line_xs() == (15, 10, 5)       # 밀리지 않은 같은 값
raw([167] + [0] * 20); assert dt.line_xs() == (-1, -1, -1)         # 밀렸는데 선 없음
raw([167, 9] + [0] * 19)                                           # 자리가 안 맞으면 버림 (선 위치로 쓰지 않음)
try:
    dt.line_xs(); raise AssertionError("ValueError가 나야 함")
except ValueError:
    pass
assert dt.read("line") == -1                                       # 채널은 -1 (선 따라가기는 놓친 것으로 봄)
raw([5, 80, 99, 0, 0, 0, 0] + [0] * 14)                            # 위 구역인데 중심 y가 아래 구역이면 버림
try:
    dt.line_xs(); raise AssertionError("ValueError가 나야 함")
except ValueError:
    pass
Cam.iic.readfrom = real
Cam.line = [bytes(7), bytes([5, 80, 60, 70, 50, 90, 70]), bytes(7)]
# 마커: 0xB1의 ArUco id, 없으면 "-", 한 칸 밀려도 읽고 자리가 안 맞으면 버림
assert dt.ev_color() == "7"
Cam.marker = bytes(7); assert dt.ev_color() == "-"
Cam.marker = bytes([167, 1, 12, 80, 60, 20, 0]); assert dt.ev_color() == "12"
# 맵에 없는 번호(17)는 잘못 읽은 것: "-"이고 마커 통과 직진도 안 걸림
dt.st["marker_t"] = None; Cam.marker = bytes([1, 17, 80, 60, 20, 0, 0]); assert dt.ev_color() == "-" and dt.st["marker_t"] is None
for bad in ([167, 9, 0, 0, 0, 0, 0], [1, 77, 0, 0, 0, 0, 0]):
    Cam.marker = bytes(bad)
    try:
        dt.ev_color(); raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass
Cam.marker = bytes([1, 7, 80, 60, 20, 0, 0])
# LED: 숫자·글자는 됨, 모르는 모드는 오류로 답함
assert cmd("L", "num", 88) == "CMD|L|ok|$" and "tube 88" in sent
assert cmd("L", "text", "Hi") == "CMD|L|ok|$" and sent[:2] == ["tube clear", "tube Hi"]
assert cmd("L", "blink", 1).startswith("CMD|!|L|")
# LED 화살표: Pi의 guide 명령 (L|arrow|left), 모르는 방향은 오류
def art(name):
    return {(x, y) for y, row in enumerate(dt.ARROW_ART[name]) for x, c in enumerate(row) if c == "#"}
assert all(len(r) == 16 for a in dt.ARROW_ART.values() for r in a) and all(len(a) == 8 for a in dt.ARROW_ART.values())
assert set(dt.ARROW_ART) == set(dt.ARROWS)
assert cmd("L", "arrow", "left") == "CMD|L|ok|$" and Tube.px == art("left") and (0, 3) in Tube.px   # 왼쪽 끝이 화살촉
assert cmd("L", "arrow", "down") == "CMD|L|ok|$" and Tube.px == art("down") and (7, 7) in Tube.px   # 아랫줄(로봇 뒤)이 화살촉
assert cmd("L", "arrow", "up") == "CMD|L|ok|$" and Tube.px == art("up") and (7, 0) in Tube.px and (7, 7) in Tube.px
dt.ARROW_FLIP_X = True                                   # 실물에서 좌우가 반대면 뒤집어 그림
cmd("L", "arrow", "right"); assert Tube.px == art("left"); dt.ARROW_FLIP_X = False
cmd("L", "arrow", "right"); assert Tube.px == art("right")
# 꺾는 화살표 8개: 먼저 간 쪽_꺾는 쪽. up_right는 아래에서 올라와(세로 줄) 오른쪽 끝이 화살촉, down_right는 위아래 뒤집은 것
turns = [a + "_" + b for a in ("up", "down") for b in ("left", "right")] + [a + "_" + b for a in ("left", "right") for b in ("up", "down")]
assert all(t in dt.ARROWS and t in dt.ARROW_ART for t in turns) and len(dt.ARROW_ART) == 17
# 순찰 코스 글자 A · B: 그림으로 (drawStr 글자는 이 LED에서 뒤집혀 보임). A는 위가 뾰족, B는 왼쪽 세로줄이 끝까지
for c in "AB":
    assert cmd("L", "arrow", c) == "CMD|L|ok|$" and Tube.px == art(c), c
assert (4, 7) in art("A") and (4, 0) not in art("A") and (4, 0) in art("B") and (4, 7) in art("B")
for t in turns:
    assert cmd("L", "arrow", t) == "CMD|L|ok|$" and Tube.px == art(t), t
flip_y = lambda px: {(x, 7 - y) for x, y in px}
flip_x = lambda px: {(15 - x, y) for x, y in px}
assert art("down_right") == flip_y(art("up_right")) and art("up_left") == flip_x(art("up_right"))
assert art("left_down") == flip_x(flip_y(art("right_up")))
assert cmd("L", "arrow", "uturn") == "CMD|L|ok|$" and Tube.px == art("uturn") and cmd("L", "arrow", "both") == "CMD|L|ok|$"
assert (15, 2) in art("up_right") and (3, 7) in art("up_right") and (8, 0) in art("right_up") and (0, 7) in art("right_up")
assert cmd("L", "arrow", "back").startswith("CMD|!|L|")
assert cmd("L", "clear") == "CMD|L|ok|$"
# 음성: A|번호|볼륨, 볼륨은 0~30으로 자름
assert cmd("A", 1, 99) == "CMD|A|ok|$" and "vol 30" in sent and "track 1" in sent
# 없는 명령·형식이 아닌 줄(잡음)은 답 없이 버림
assert cmd("Z").startswith("CMD|!|Z|")
sent.clear(); dt.on_line("garbage\n"); dt.on_line("CMD||$"); assert sent == []
# 2초 감시: 걷는 중 Pi가 2초 넘게 조용하면 정지 + LED 오류, 다시 받으면 오류 끔
clock[0] = 10000
cmd("M", 50, 0, 10000)
clock[0] = 12000; dt.tick_watch(); assert moves[-1] == (50, 0) and not dt.st["alarm"]
clock[0] = 12001; dt.tick_watch(); assert moves[-1] == (0, 0) and dt.st["alarm"] and "tube E" in sent
moves.clear(); dt.tick_watch(); assert moves == []  # 한 번만
cmd("V"); assert not dt.st["alarm"] and "tube clear" in sent
# 대피 화살표는 2초 감시 뒤 Pi가 돌아오면 다시 뜸 (Pi는 guide를 한 번만 보냄)
cmd("L", "arrow", "left")
clock[0] = 14002; dt.tick_watch(); assert "tube E" in sent
cmd("V"); assert sent[:1] == ["tube bitmap"] and Tube.px == art("left")  # 오류 E를 지우고 화살표를 통째로 다시 그림
cmd("L", "clear")
# 측정값: 없는 채널(nope)도 자리를 지켜 -1, color는 이벤트로 따로
sonar_cm[0] = 30.0
cmd("T", 100, "bat,nope,sonar,color"); sent.clear()
one_loop(dt.stream); assert sent == ["CMD|D|0|8520|-1|30.0|$", "CMD|E|0|color|7|$"], sent
cmd("T", 0)
# 읽기 오류: 그냥 -1로 넘기지 않고 CMD|!|read|자리 이유|$로 알림, 같은 자리는 ERR_GAP_MS에 한 번. 없는 채널(nope)은 알리지 않음
dt.CHANNELS["boom"] = lambda: 1 / 0
Cam.marker = bytes([1, 77, 0, 0, 0, 0, 0])  # id 77: DICT_4X4_50 밖 → I2C 자리 안 맞음
cmd("T", 100, "nope,boom,color"); sent.clear()
one_loop(dt.stream)
errs = [x for x in sent if x.startswith("CMD|!|read|")]
assert "CMD|D|0|-1|-1|$" in sent and len(errs) == 2, sent
assert errs[0].startswith("CMD|!|read|boom ") and errs[1].startswith("CMD|!|read|color I2C"), errs
sent.clear(); one_loop(dt.stream); assert not any(x.startswith("CMD|!|") for x in sent), sent
clock[0] += dt.ERR_GAP_MS; sent.clear(); one_loop(dt.stream)
assert len([x for x in sent if x.startswith("CMD|!|read|")]) == 2, sent
cmd("T", 0)
del dt.CHANNELS["boom"]
Cam.marker = bytes([1, 7, 80, 60, 20, 0, 0])
# 마커 (리뷰 F1): 동작 반복이 40 ms마다 0xB1을 읽어 두어, 스트림(0.2초) 사이에 한 번만 보인 마커도 보냄
def marker_ticks(n, step=20):
    for _ in range(n):
        clock[0] += step; dt.tick_marker()
cmd("T", 200, "color"); clock[0] += 1000; one_loop(dt.stream)                   # 처음: 지금 보이는 7
Cam.marker = bytes(7); clock[0] += 200; one_loop(dt.stream)                    # 안 보임: "-"
sent.clear(); Cam.reads.clear()
marker_ticks(3)                                                                  # 60 ms: 40 ms마다 읽음
assert Cam.reads.count(0xB1) == 1, Cam.reads                                    # (스트림 직후라 첫 읽기는 40 ms 뒤)
Cam.marker = bytes([1, 9, 80, 60, 20, 0, 0]); marker_ticks(2)                   # 9가 잠깐(한 번 읽을 동안) 보였다가
Cam.marker = bytes(7); marker_ticks(4)                                           # 사라진 뒤 스트림 차례
assert dt.st["marker_t"] is not None
sent.clear(); one_loop(dt.stream); assert sent == ["CMD|E|%d|color|9|$" % dt.time.ticks_diff(clock[0], dt.st["t0"])], sent
clock[0] += 200; sent.clear(); one_loop(dt.stream); assert sent and sent[-1].endswith("|color|-|$"), sent   # 다음 주기에는 "-"
# 스트림을 안 받으면(T 0 · color 없음) 동작 반복은 0xB1을 안 읽음
cmd("T", 0); Cam.reads.clear(); marker_ticks(5); assert 0xB1 not in Cam.reads
cmd("T", 200, "bat"); Cam.reads.clear(); marker_ticks(5); assert 0xB1 not in Cam.reads
# 같은 마커가 계속 보이면 MARKER_RESEND_MS마다 다시 보냄 (리뷰 F4), "-"는 바뀔 때만
cmd("T", 200, "color"); Cam.marker = bytes([1, 7, 80, 60, 20, 0, 0])
got = []
for _ in range(10):                                                              # 2초
    sent.clear(); one_loop(dt.stream); got += [x for x in sent if "|color|" in x]; clock[0] += 200
assert len(got) == 3 and all(x.endswith("|color|7|$") for x in got), got        # 0 · 0.8 · 1.6초
Cam.marker = bytes(7); got = []
for _ in range(10):
    sent.clear(); one_loop(dt.stream); got += [x for x in sent if "|color|" in x]; clock[0] += 200
assert len(got) == 1 and got[0].endswith("|color|-|$"), got
# 깜빡임 없음 (12/04 11회차): 보이는 동안 스트림 주기(50 ms)와 읽기 주기(40 ms)가 어긋나도 "-"가 끼지 않음
cmd("T", 50, "color"); Cam.marker = bytes([1, 7, 80, 60, 20, 0, 0]); clock[0] += 1000
got = []
for _ in range(20):                                                              # 1초
    marker_ticks(2, step=25); sent.clear(); one_loop(dt.stream); got += [x for x in sent if "|color|" in x]
assert got and not any(x.endswith("|color|-|$") for x in got), got
cmd("T", 0)
# 2안 채널 mky · mks: 보이는 마커의 가운데 y · 한 변, 안 보인 지 MARKER_SEEN_MS 넘으면 -1
Cam.marker = bytes([1, 7, 80, 47, 22, 0, 0]); dt.poll_marker()
assert dt.CHANNELS["mky"]() == 47 and dt.CHANNELS["mks"]() == 22
clock[0] += dt.MARKER_SEEN_MS + 10; assert dt.CHANNELS["mky"]() == -1 and dt.CHANNELS["mks"]() == -1
cmd("T", 0)
Cam.marker = bytes([1, 7, 80, 60, 20, 0, 0])
# M(마커에서 돌기) 뒤 첫 F에서도 마커 본 시각을 지우지 않음 (리뷰 F10): 마커 통과 직진 · 모서리 무시가 이어짐
cmd("S"); dt.ev_color(); mt = dt.st["marker_t"]; assert mt is not None
cmd("M", 30, 40, 1000); clock[0] += 100; cmd("F", 50, 25, 5000)
assert dt.st["marker_t"] == mt and dt.st["mode"] == "follow"
cmd("S")
# 스트림 D 한 줄에서 0xB0은 한 번만 읽음 (line · far · mid · near, 리뷰 F11)
Cam.line = [bytes([5, 30, 20, 20, 10, 40, 30]), bytes([5, 80, 60, 70, 50, 90, 70]), bytes([5, 81, 100, 71, 90, 91, 110])]
cmd("T", 200, "line,far,mid,near"); Cam.reads.clear(); sent.clear(); one_loop(dt.stream)
assert Cam.reads.count(0xB0) == 1 and sent == ["CMD|D|0|81|30|80|81|$"], (Cam.reads, sent)
real = Cam.iic.readfrom                                                          # 0xB0 읽기 오류: 네 채널 모두 -1, 읽기는 한 번
Cam.iic.readfrom = staticmethod(lambda addr, n: Cam.reads.append(Cam.iic.reg[1][0]) or bytes([167, 9] + [0] * 19))
Cam.reads.clear(); sent.clear(); one_loop(dt.stream)
assert Cam.reads.count(0xB0) == 1 and "CMD|D|0|-1|-1|-1|-1|$" in sent, (Cam.reads, sent)
Cam.iic.readfrom = real
assert dt.ch_line() == 81 and dt.st["xs"] is None                                # D 밖에서는 그때 읽음
Cam.line[2] = bytes(7); assert dt.ch_line() == 80
cmd("T", 0)
# 왼쪽 · 오른쪽 가지 brl · brr (0xB3, T자 · 십자도): 거리 cm, 없으면 0, 예전 비전 펌웨어면 -1. br · bd는 그대로
Cam.rows3 = bytes([0xB3, 3, 92, 94, 11, 10, 5, 0]); dt.st["r3_t"] = None
assert dt.read("brl") == 23.0 and dt.read("brr") == 23.5
Cam.rows3 = bytes([0xB3, 2, 0, 94, 0, 10, 6, 0]); clock[0] += 100
assert dt.read("brl") == 0 and dt.read("brr") == 23.5
Cam.iic.readfrom = staticmethod(lambda addr, n: bytes([167, 0xB3, 1, 80, 0, 9, 0, 7]))   # 한 칸 밀림 (#40)
clock[0] += 100; assert dt.read("brl") == 20.0 and dt.read("brr") == 0
Cam.iic.readfrom = real
Cam.rows3 = bytes(8); clock[0] += 100; assert dt.read("brl") == -1 and dt.read("brr") == -1
clock[0] += 100; Cam.reads.clear(); cmd("T", 200, "brl,brr"); sent.clear(); one_loop(dt.stream)
assert Cam.reads.count(0xB3) == 1 and sent == ["CMD|D|0|-1|-1|$"], (Cam.reads, sent)
cmd("T", 0)
Cam.line = [bytes(7), bytes([5, 80, 60, 70, 50, 90, 70]), bytes(7)]
# loop_ms: 지난번 읽은 뒤 동작 반복 한 바퀴 간격의 최대, 읽으면 0부터 다시
dt.st["lt"], dt.st["loop"] = clock[0], 0
for gap in (20, 65, 20):
    clock[0] += gap; dt.tick_loop()
assert dt.read("loop_ms") == 65 and dt.read("loop_ms") == 0
# stream 주기: 읽는 데 걸린 시간을 빼고 쉼, 주기보다 길면 STREAM_MIN_MS만
naps = []
def nap(ms):
    naps.append(ms); raise Halt
for read_ms, want in ((50, 150), (400, dt.STREAM_MIN_MS)):
    dt.CHANNELS["slow"] = lambda ms=read_ms: clock.__setitem__(0, clock[0] + ms) or 1
    cmd("T", 200, "slow"); time.sleep_ms = nap
    try:
        dt.stream()
    except Halt:
        pass
    time.sleep_ms = lambda ms: None
    assert naps[-1] == want, (naps, want)
cmd("T", 0)
del dt.CHANNELS["slow"]
# upload.py가 main.py를 다시 실행하면(st가 새로 생김) 이전 스트림 스레드는 끝남
old = dt.st
def reload(ms):
    dt.st = dict(old)
time.sleep_ms = reload
dt.stream()  # 끝나지 않으면 여기서 멈춤
time.sleep_ms = lambda ms: None
dt.st = old
# 반복문에서 라이브러리 오류가 나도 반복문은 살아 있고 로봇은 멈춤
Cam.line = [bytes(7), bytes([5, 80, 60, 0, 0, 0, 0]), bytes([5, 80, 100, 0, 0, 0, 0])]
cmd("F", 50, 25, 5000)
sent.clear(); boom[0] = 1
one_loop(dt.main); assert dt.st["mode"] is None and moves[-1] == (0, 0) and sent[-1].startswith("CMD|!|loop|"), sent
# 멈추는 중에 또 오류가 나도(stop의 dog.move) main은 살아 있고, 남은 명령 시간이 끝나면 멈춤
cmd("F", 50, 25, 500)
sent.clear(); boom[0] = 2
one_loop(dt.main); assert sent[-1].startswith("CMD|!|loop|") and dt.st["mode"] == "follow", sent
clock[0] += 600; one_loop(dt.main); assert dt.st["mode"] is None and moves[-1] == (0, 0)


def serial_in(text, fail=False):
    """main이 시리얼에서 text를 읽게 한 바퀴 돌림. fail: 읽기에서 예외"""
    chars = list(text)

    def read(n):
        if fail:
            raise OSError("uart")
        return chars.pop(0)
    sel = sys.modules["select"]
    sys.modules["select"] = types.SimpleNamespace(POLLIN=1, poll=lambda: types.SimpleNamespace(
        register=lambda *a: None, poll=lambda t: chars if not fail else [1]))
    dt.sys.stdin = types.SimpleNamespace(read=read)
    try:
        one_loop(dt.main)
    finally:
        sys.modules["select"], dt.sys.stdin = sel, None


# S 앞에 끊긴 줄 조각이 붙어도, 줄바꿈 없는 잡음이 200자 넘게 쌓인 뒤에 와도 멈춤
for junk in ("F|50|25", "CMD|F|50|25", "x" * 500):
    cmd("F", 50, 25, 5000); assert dt.st["mode"] == "follow"
    serial_in(junk + "CMD|S|$\n"); assert dt.st["mode"] is None and moves[-1] == (0, 0), junk
# 시리얼 읽기에서 오류가 나도 main은 살아 있고 로봇은 멈춤
cmd("F", 50, 25, 5000)
sent.clear(); serial_in("", fail=True)
assert dt.st["mode"] is None and sent[-1].startswith("CMD|!|loop|uart"), sent
# IMU: 가만히 있을 때의 자이로 기준값을 빼면 방향이 돌지 않고, 기울기는 가속도로 0
assert all(abs(a - b) < 1e-9 for a, b in zip(dt.gyro["bias"], [65.8, 6.2, 32.1])), dt.gyro
assert dt.read("roll") == 0 and dt.read("pitch") == 0
for _ in range(50):
    clock[0] += 20
    dt.tick_yaw()
assert abs(dt.gyro["yaw"]) < 1e-6, dt.gyro
# 걷는 중에 F가 다시 오면(Pi가 시간을 늘림) 한 걸음 기록 · 꺾던 쪽을 지우지 않음
fresh(); run(100, 100); w0 = list(dt.st["win"]); cmd("F", 50, 25, 10000); assert dt.st["win"] == w0 != [] and dt.st["side"] == -1
cmd("S")
# 좌우 찾기 이어 하기 (12/04 11회차): 찾다가 선이 잠깐 보였다 다시 놓치면 처음부터가 아니라 이어서 → 첫 쪽 65° 뒤 반대쪽으로
fresh(40); rrun(n=10); sent.clear()
for _ in range(25):
    rfollow(seen=False, fit=False, n=0, bx=255)
s1 = dt.st["search"]; side1 = dt.st["side"]
assert s1 is not None and any("|search|" in x for x in sent), sent
dt.gyro["yaw"] = s1[1] + side1 * 40.0                                            # 첫 쪽으로 40° 돎
rfollow(); rfollow()                                                             # 선이 잠깐 보임
assert dt.st["search"] is None and dt.st["search_last"] is not None
for _ in range(3):
    rfollow(seen=False, fit=False, n=0, bx=255)                                  # 바로 다시 놓침
assert dt.st["search"][1] == s1[1] and not dt.st["search2"], (dt.st["search"], s1)   # 처음부터가 아니라 이어서 (시작 각 그대로)
dt.gyro["yaw"] = s1[1] + side1 * (dt.SEARCH_FIRST_DEG + 1)
rfollow(seen=False, fit=False, n=0, bx=255)
assert dt.st["search2"] and dt.st["side"] == -side1                              # 첫 쪽 다 봄 → 반대쪽
# 반대쪽을 찾다가 선이 잠깐 보이면(그 장에서 side가 선 위치로 바뀌어도) 다시 놓쳤을 때 반대쪽으로 이어 찾고 바로 lost가 아님 (12회차 B 2)
dt.gyro["yaw"] = s1[1] + side1 * (dt.SEARCH_FIRST_DEG + 2)
rfollow(); dt.st["side"] = side1                                                 # 선 잡은 장에서 side가 첫 쪽으로 바뀐 경우
sent.clear()
for _ in range(3):
    rfollow(seen=False, fit=False, n=0, bx=255)
assert dt.st["search2"] and dt.st["side"] == -side1 and not any("|lost|" in x for x in sent), (dt.st["side"], sent)
cmd("S")
# Pi 돌기(M, 오른쪽 조향) 바로 뒤 F: 찾는 쪽은 오른쪽(-1)부터 (기본값 왼쪽이면 오른쪽 모서리에서 반대로 돎, 13회차)
cmd("S"); cmd("M", 15, -40, 3000); clock[0] += 100; cmd("F", 50, 25, 5000)
assert dt.st["side"] == -1, dt.st["side"]
cmd("S"); cmd("M", 15, 40, 3000); clock[0] += 100; cmd("F", 50, 25, 5000)
assert dt.st["side"] == 1
# M이 다 끝나 멈춘(done) 뒤에 F가 와도 3초 안이면 그 쪽부터 (14회차: 15 정면 걷기 M이 끝난 뒤 F → 왼쪽부터 찾음)
cmd("S"); cmd("M", 50, -1, 1200); clock[0] += 1300; dt.tick_motion()
assert dt.st["mode"] != "move", dt.st["mode"]
clock[0] += 300; cmd("F", 50, 25, 5000); assert dt.st["side"] == -1, dt.st["side"]
cmd("S"); clock[0] += dt.MSTEER_MS + 100
cmd("F", 50, 25, 5000); assert dt.st["side"] == 1                                # 오래 전 돌기는 안 씀: 서 있다가 F는 예전대로
cmd("S")
# Pi가 왼쪽으로 돌린 직후 F에서 오른쪽 가지(branch -1 → side 오른쪽)가 보여도 찾는 쪽은 왼쪽 유지 (15회차 D 7: T자에서 오른쪽으로 돎)
cmd("S"); cmd("M", 15, 40, 3000); clock[0] += 100; cmd("F", 50, 25, 5000)
rfollow(branch=1, bd=20.0); rfollow(branch=1, bd=20.0)
assert dt.st["side"] == 1, dt.st["side"]
cmd("S"); dt.st["msteer"] = None
# Pi가 오른쪽으로 돌린 직후 F에서 선 맞춤이 안 되고 맨 아래 띠가 왼쪽이어도(15 위 고리 선 조각) 찾는 쪽은 오른쪽 유지 (이벤트 6회차 C)
cmd("S"); cmd("M", 50, -1, 1200); clock[0] += 1300; dt.tick_motion(); clock[0] += 100; cmd("F", 50, 25, 5000)
assert dt.st["side"] == -1
rfollow(fit=False, bx=20); rfollow(fit=False, bx=20)
assert dt.st["side"] == -1, dt.st["side"]
cmd("S"); dt.st["msteer"] = None
print("sim_check ok")
