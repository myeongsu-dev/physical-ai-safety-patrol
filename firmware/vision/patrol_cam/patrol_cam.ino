// 비전 모듈(ESP32-S3, GC2145) 펌웨어 · 박명수
// 하는 일
//   1. 검은 선 찾기 (항상): MechDog 보드가 I2C(주소 0x53)로 읽는 Hiwonder 레지스터 형식 그대로 답한다.
//      검정은 0xA8(화면 위 구역)·0xA9(가운데 구역, 못 찾으면 아래 구역), 7바이트. 0xB0은 세 구역 21바이트 [ID 5, 중심x, 중심y, 좌상x, 좌상y, 우하x, 우하y].
//      좌표는 160x120 기준(가운데 x=80). 다른 레지스터는 0.
//      매 줄 찾기 (rowscan.h): 줄마다 이어진 띠를 바닥 좌표로 바꿔 맞춘 선 방향 · 비켜남 · 곡률, 가지(옆으로 뻗은 선), 가로지르는 선을
//      0xB2 16바이트로 (형식은 rowscan.h pack). 왼쪽 · 오른쪽 가지를 따로 본 값은 0xB3 8바이트 (pack3).
//      영상에는 따라간 줄 가운데를 빨간 점으로 그림.
//   2. 영상 보내기 (켤 때만): USB 시리얼로 JPEG를 이어 보낸다. 찾은 선 상자와 구역 경계를 그려서 보냄.
//      Wi-Fi로도 http://<이름>.local/stream (MJPEG)으로 보낸다. 받는 쪽이 붙어 있는 동안만 만든다.
//      /stream?raw=1은 상자·구역 경계 없이 JPEG 품질을 높여 보낸다 (Pi에서 ArUco 읽기용).
//   3. ArUco(DICT_4X4_50) 찾기 (항상, aruco_lite.h): 0xB1 7바이트 [찾음 1/0, id, 가운데x, 가운데y(160x120), 한 변(160 기준), 0, 0].
//      id는 맵 번호(1~15)만, 놓친 장은 MK_HOLD_MS 동안 마지막 값을 그대로 둠.
//      장마다 결과를 메모리에 남겨 http://<이름>.local/marker 로 돌려줌 (주행 뒤 인식률 · 처음 잡은 자리 확인용).
//   4. Wi-Fi: 저장한 Wi-Fi(최대 4개)를 차례로 시도하고, 20초 동안 못 붙으면 모듈 이름으로 Wi-Fi를 직접 띄운다(192.168.4.1).
//   5. 기록: 실패 · Wi-Fi 상태 변화를 USB 시리얼에 "INFO|WARNING|ERROR t=켜진 뒤 초 내용" 한 줄로 (logLine). view.py가 시각을 붙여 찍음
// USB 시리얼 명령 (줄 단위): STREAM 1 / STREAM 0, RAW 1 / RAW 0 (영상에 상자·구역 경계 안 그림, 저장됨),
//   THR <1~254> (검정 기준 밝기, 저장됨), INFO,
//   SCAN (보이는 2.4GHz Wi-Fi 목록), WIFI <이름>\t<비밀번호> (목록 맨 앞에 저장, 최대 4개, 이름 없이 WIFI면 모두 지움),
//   NAME <모듈 이름> (호스트명 · mDNS · 직접 띄우는 Wi-Fi 이름, 저장됨, 다시 켜면 적용. 로봇마다 다르게: patrol-cam-a …),
//   APPASS <8자 이상> (직접 띄우는 Wi-Fi 비밀번호, 비우면 열린 Wi-Fi), AP 0 · AP 1 (못 붙을 때 직접 띄우기 끄기 · 켜기),
//   TXP <0.25dBm 단위, 8~84> (Wi-Fi 송신 세기, 저장됨. USB 없이 I2C 전원만이면 낮춰야 덜 끊김),
//   OTAKEY <열쇠, 32자까지> (저장됨. 있으면 Wi-Fi로 굽기 POST /update · Wi-Fi 더하기 POST /wifi 받음, 이름 없이 OTAKEY면 지움),
//   GEOM <각도°> <렌즈 높이 cm> <렌즈~회전 중심 cm> (매 줄 찾기의 바닥 좌표, 저장됨. 기본 20 4.2 10)
// 빌드·굽기는 firmware/vision/README.md
#include <Arduino.h>
#include <Wire.h>
#include <Preferences.h>
#include <WiFi.h>
#include <ESPmDNS.h>
#include <Update.h>
#include "esp_http_server.h"
#include "lwip/sockets.h"
#include "esp_camera.h"
#include "img_converters.h"
#include "aruco_lite.h"
#include "rowscan.h"
#include <stdarg.h>

// ---- 핀 (Hiwonder 비전 모듈 = ESP32-S3-EYE 배치) ----
#define XCLK_PIN 15
#define SIOD_PIN 4
#define SIOC_PIN 5
static const int DATA_PINS[8] = {11, 9, 8, 10, 12, 18, 17, 16};  // Y2..Y9
#define VSYNC_PIN 6
#define HREF_PIN 7
#define PCLK_PIN 13
#define I2C_SDA 47
#define I2C_SCL 48
#define I2C_ADDR 0x53

#define BAUD 460800  // 921600은 CH340에서 바이트가 빠져 그림이 깨짐
#define W 320  // 카메라 프레임 (QVGA). 찾기는 2칸씩 건너 160x120 좌표로
#define H 240
#define SW 160
#define SH 120
#define BAND (SH / 3)  // 화면을 위·가운데·아래 3구역으로 나눔 (아래 구역부터 이어서 찾음)
#define BLACK_ID 5
#define COL_MIN 3      // 한 열에서 검정 칸이 이만큼 있어야 선 후보
#define AREA_MIN 40    // 구역 안 검정 칸 합이 이보다 작으면 못 찾음
#define CONTRAST_MIN 50  // 구역 안 가장 밝은·어두운 밝기 차이가 이보다 작으면 바닥뿐 (검은 테이프 약 120 vs 흰 바닥 약 250)
// 구역에서 가장 어두운 값이 이보다 밝으면 테이프 없음. 집 바닥 2026-11-26: 테이프 6~22, 테이프 없는 그늘진 바닥 111~123
// (T10: 테이프가 화면 밖으로 나간 뒤 그늘을 선으로 잡아 반대로 꺾음). 미션맵 조명에서 다시 볼 것
#define DARK_MAX 90
// 고른 검정 띠가 구역(160x40 = 6400칸)을 거의 다 덮으면 테이프가 아님 (렌즈가 가려졌거나 바닥 전체가 어두움 → 선 놓침으로 멈춤).
// 각도 16~24°에서 곧은 테이프 약 870~2900칸, 가운데 구역을 가로지르는 직각 코너 약 2600~5000칸 (렌즈 실측 f 548 ·
// 높이 3.7~4.1 cm로 계산). 코너를 버리지 않도록 크게 둠
#define AREA_MAX 6000
// 고른 검정 띠의 평균 밝기가 구역에서 가장 밝은 값의 이 비율(%)보다 밝으면 그림자 (테이프 20~39%, 그림자 62%:
// T19 2026-11-26 그늘 속 바닥 이음매를 선으로 잡아 엉뚱한 쪽으로 감). 가장 어두운 값만 보면 이음매(81)가 DARK_MAX를 통과함
#define DARK_RATIO 50
// 아래 구역부터 이어서 찾기: 각 구역은 기준 띠(아래 구역은 바로 전 장의 아래 구역 x, 가운데는 아래 띠, 위는 가운데 띠)와
// 가로 범위가 가장 가까운 띠를 고르고, 떨어진 거리가 한도보다 멀면 못 찾음. 화면에 다른 트랙이 같이 보여도 넘어가지 않게
// (2026-11-26 36초 주행: 가장 굵은 띠를 고르다 돌던 중 옆 트랙을 잡음). 기준이 없으면 가장 굵은 띠.
// 바로 아래 구역 띠와는 가로 범위가 겹치거나 TOUCH_GAP 안이면 이어진 것: 가운데끼리 거리로 보면 U자에서 위 구역 테이프가
// 옆으로 누워 띠 가운데가 40칸 넘게 비켜나 버렸음(2026-11-27 주행 영상 89~90장). 한 구역 건너(아래 → 위)나 지난 장과는 JUMP_MAX
#define JUMP_MAX 40
#define TOUCH_GAP 6
#define NEAR_KEEP 4   // 아래 구역을 이만큼(장) 놓쳐도 마지막 위치를 기준으로 씀 (약 0.13초, rowscan KEEP_FRAMES와 같게. 리뷰 F8)
#define TRIO_REG 0xB0  // 이 레지스터를 읽으면 위 · 가운데 · 아래 구역 7바이트씩 21바이트 (가운데는 아래로 바꾸기 전 값)

static uint8_t regs[256][7];  // I2C 레지스터 (주소 → 7바이트)
// 매 줄 찾기 (0xB2)
static uint8_t gray160[SW * SH];
static rowscan::Geom geom;
static rowscan::Table rtab;
static rowscan::State rstate;
static rowscan::Result rres;
static uint8_t rowreg[rowscan::LEN];
static uint8_t rowreg3[rowscan::LEN3];  // 0xB3: 같은 장의 왼쪽 · 오른쪽 가지 (rowscan.h pack3)
static uint8_t trio[21];      // TRIO_REG
static portMUX_TYPE regLock = portMUX_INITIALIZER_UNLOCKED;
static volatile uint8_t reqReg = 0;

static Preferences prefs;
// shortcut: 임시값. 집 바닥·조명에서 잰 값(자동 노출이라 검은 테이프 약 120, 흰 바닥 약 250, 2026-11-24).
//           미션맵 바닥·테이프·조명에서 다시 재서 고쳐야 함 (view.py --thr로 맞춘 뒤 여기 반영하고 build.py)
#define THR_DEFAULT 160
static volatile uint8_t thr = THR_DEFAULT;
static volatile bool streaming = false;
static uint16_t *shot = NULL;  // 영상용 복사본 (PSRAM)
static SemaphoreHandle_t shotReady, shotFree;
static volatile uint32_t frames = 0;
#define HOST_DEFAULT "patrol-cam"
#define NET_MAX 4          // 저장하는 Wi-Fi 수 (집 · 핫스팟 · 시연장 …)
#define NET_TRY_MS 8000    // 저장한 Wi-Fi 하나를 이만큼 시도하고 다음으로
#define AP_AFTER_MS 20000  // 이만큼 아무 데도 못 붙으면 직접 Wi-Fi를 띄움
#define AP_RETRY_MS 30000  // 직접 띄운 동안 저장한 Wi-Fi 다시 시도 간격 (시도할 때 채널이 바뀌어 접속한 기기가 잠깐 끊김)
static char host[25] = HOST_DEFAULT;
static String netSsid[NET_MAX], netPass[NET_MAX];
static int netN = 0;
static bool apOn = false, apAllowed = true;  // 지금 직접 띄웠는지, 못 붙으면 띄울지(AP 명령, 저장됨)
// Wi-Fi 영상: streamTask가 만든 마지막 JPEG를 넘겨받아 /stream이 보냄
static SemaphoreHandle_t webLock;
static uint8_t *webJpg = NULL;
static size_t webLen = 0;
static volatile uint32_t webSeq = 0;
static volatile int webClients = 0;
static volatile bool webRaw = false;  // 지금 붙은 /stream이 raw=1인지 (상자가 마커 테두리에 겹쳐 ArUco를 못 읽음)
static volatile bool rawAll = false;  // RAW 1: USB 영상도 상자 없이 (Wi-Fi가 없을 때 USB로 마커 읽기)
#define JPG_Q 40      // 상자 그린 영상
// ArUco: detectTask가 회색 한 장을 넘기면 markerTask(코어 0)가 찾음. 못 끝냈으면 그 장은 건너뜀
#define MK_REG 0xB1
#define MK_Y0 20      // 이 줄(320x240) 위는 안 봄: 멀어서 세로가 납작해 못 읽음. 40일 때 모든 마커가 처음 잡히는 높이가 이 선에 걸려 내림 (12/03 /marker 기록)
#define MK_LOG 4096   // /marker 기록 장 수 (초당 약 15장이면 4분 남짓)
struct MkLog { uint32_t ms; int8_t id; uint8_t cy, side, line; };  // cy · side는 320x240 기준 /2, line은 아래 구역 선 x(없으면 0)
static uint8_t *mgray = NULL;
static aruco::Work mwork;
static SemaphoreHandle_t mkReady, mkFree;
static MkLog *mlog = NULL;
static volatile uint32_t mlogN = 0, mframes = 0;
static volatile int mkId = -1;
// 0xB1 유지: 마커를 한 장 놓쳐도(흔들림 · 각도) 마지막으로 찾은 값을 이만큼(ms) 그대로 둠. 다른 마커를 찾으면 바로 바꿈.
// 보드는 0xB1을 0.2초마다만 읽어, 찾은 장 다음 장에 0으로 덮어쓰면 짧게 보인 마커를 통째로 놓쳤음 (리뷰 F1)
#define MK_HOLD_MS 700
// 받는 마커 번호 (미션맵 1~15, server/map_config.py MARKERS). 밖의 번호는 잘못 읽은 것으로 보고 0xB1에 넣지 않음 (/marker 기록에는 남김)
#define MK_ID_MIN 1
#define MK_ID_MAX 15
static volatile uint8_t mkLine = 0;
#define JPG_Q_RAW 80  // raw 영상: 작은 마커 칸이 뭉개지지 않게
static httpd_handle_t httpd = NULL;

// ---------- 기록 ----------
// USB 시리얼에 "\n레벨 t=켜진 뒤 초 내용\n" 한 줄. 영상(JPEG)과 같은 통로라 줄바꿈으로 구분하고, 한 번에 써서 다른 태스크 줄과 섞이지 않게.
// 레벨: INFO 정상 흐름 · WARNING 이상하지만 계속 · ERROR 기능이 안 됨. 날짜 · 시각은 받는 쪽(view.py · 사람)이 붙임
static void logLine(const char *level, const char *fmt, ...) {
  char msg[160];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(msg, sizeof msg, fmt, ap);
  va_end(ap);
  Serial.printf("\n%s t=%lu %s\n", level, (unsigned long)(millis() / 1000), msg);
}

// ---------- I2C (MechDog 보드가 readfrom_mem(0x53, 레지스터, 7)로 읽음) ----------
static void onReceive(int n) {
  if (Wire.available()) reqReg = Wire.read();
  while (Wire.available()) Wire.read();
}

static void onRequest() {
  uint8_t out[21];
  int n = reqReg == TRIO_REG ? 21 : reqReg == rowscan::REG ? rowscan::LEN : reqReg == rowscan::REG3 ? rowscan::LEN3 : 7;
  portENTER_CRITICAL(&regLock);
  memcpy(out, reqReg == TRIO_REG ? trio : reqReg == rowscan::REG ? rowreg : reqReg == rowscan::REG3 ? rowreg3 : regs[reqReg], n);
  portEXIT_CRITICAL(&regLock);
  Wire.write(out, n);
}

// ---------- 검은 선 찾기 ----------
static inline uint16_t px(const uint8_t *buf, int x, int y) {  // RGB565, 큰 바이트 먼저
  const uint8_t *p = buf + (y * W + x) * 2;
  return (p[0] << 8) | p[1];
}

static inline uint8_t luma(uint16_t c) {
  uint8_t r = (c >> 11) << 3, g = ((c >> 5) & 0x3F) << 2, b = (c & 0x1F) << 3;
  return (r * 77 + g * 150 + b * 29) >> 8;
}

// 선 찾기용 밝기: 세 색 중 가장 밝은 값. 검정 테이프만 세 색이 다 어둡고, 색 있는 것은 한 색이라도 밝아 바닥 쪽으로 감.
// 초록(G가 R · B보다 GREEN_GAP 넘게 밝음)은 아예 바닥으로 봄 (12/03 실기: 바닥 비상구 초록 표시를 검정 선으로 잡음)
#define GREEN_GAP 24  // 비상구 초록은 G가 R · B보다 17~37 밝음. 10으로 낮추면 초록빛 도는 카메라에서 검정 테이프의 15%가 바닥으로 지워짐 (12/03 밤 주행)
static inline uint8_t lineVal(uint16_t c) {
  uint8_t r = (c >> 11) << 3, g = ((c >> 5) & 0x3F) << 2, b = (c & 0x1F) << 3;
  if (g > r + GREEN_GAP && g > b + GREEN_GAP) return 255;
  return max(r, max(g, b));
}

// 구역 하나에서 가장 굵은 검정 띠를 찾아 out[7]에 채움 (못 찾으면 0)
// 검정 기준은 구역의 가장 어두운·밝은 밝기의 중간 (thr는 상한). 조명이 바뀌면 고정값으로는 바닥까지 검정이 됨
// (2026-11-26 해 질 녘: 테이프 없는 바닥을 폭 전체로 잡아 x=79로 직진). 차이가 CONTRAST_MIN보다 작으면 바닥뿐 → 못 찾음
static void findLine(const uint8_t *buf, int band, int rx1, int rx2, int gapMax, uint8_t out[7]) {
  uint8_t cnt[SW], top[SW], bot[SW];
  uint16_t sv[SW];  // 열마다 검정 칸 밝기 합 (최대 40 x 255)
  int y0 = band * BAND, y1 = y0 + BAND;
  uint8_t lo = 255, hi = 0;
  for (int x = 0; x < SW; x++)
    for (int y = y0; y < y1; y++) {
      uint8_t v = lineVal(px(buf, x * 2, y * 2));
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  memset(out, 0, 7);
  if (hi - lo < CONTRAST_MIN || lo > DARK_MAX) return;
  // 어두운 쪽 40%: 가운데(50%)는 테이프 가장자리 흐림 · 그림자(84~149, 테이프 약 50 · 바닥 약 220)까지 잡아 띠 가운데가 쏠렸음
  uint8_t t = min((int)thr, lo + (hi - lo) * 2 / 5);
  for (int x = 0; x < SW; x++) {
    cnt[x] = 0; top[x] = 255; bot[x] = 0; sv[x] = 0;
    for (int y = y0; y < y1; y++) {
      uint8_t v = lineVal(px(buf, x * 2, y * 2));
      if (v < t) {
        cnt[x]++;
        sv[x] += v;
        if (y < top[x]) top[x] = y;
        bot[x] = y;
      }
    }
  }
  // 후보 열이 이어진 구간(한 칸 끊김은 이어 봄) 중: 기준 띠가 있으면 가로로 가장 가까운 것(같으면 가운데가 가까운 것),
  // 없으면 검정 칸 합이 가장 큰 것
  int best = 0, bx1 = 0, bx2 = 0, bd = 9999, bg = 9999, x = 0;
  while (x < SW) {
    if (cnt[x] < COL_MIN) { x++; continue; }
    int s = x, sum = 0, gap = 0, e = x;
    for (; x < SW; x++) {
      if (cnt[x] >= COL_MIN) { sum += cnt[x]; e = x; gap = 0; }
      else if (++gap > 1) break;
    }
    if (sum < AREA_MIN || sum > AREA_MAX) continue;
    int g = rx1 < 0 ? 0 : max(0, max(s - rx2, rx1 - e));
    int d = rx1 < 0 ? -sum : g * SW + abs((s + e) / 2 - (rx1 + rx2) / 2);
    if (d < bd) { bd = d; bg = g; best = sum; bx1 = s; bx2 = e; }
  }
  if (!best || (rx1 >= 0 && bg > gapMax)) return;
  uint8_t ty = 255, by = 0;
  uint32_t dsum = 0, dn = 0;
  for (int i = bx1; i <= bx2; i++) {
    if (cnt[i] < COL_MIN) continue;
    if (top[i] < ty) ty = top[i];
    if (bot[i] > by) by = bot[i];
    dsum += sv[i]; dn += cnt[i];
  }
  if (dsum * 100 > (uint32_t)hi * DARK_RATIO * dn) return;  // 평균이 밝은 바닥의 절반보다 밝음 → 그림자
  out[0] = BLACK_ID;
  out[1] = (bx1 + bx2) / 2;
  out[2] = (ty + by) / 2;
  out[3] = bx1; out[4] = ty; out[5] = bx2; out[6] = by;
}

// 영상용 그림: 160x120 좌표의 상자를 320x240 복사본에 그림
static void rect(uint16_t *img, int x1, int y1, int x2, int y2, uint16_t c) {
  x1 *= 2; y1 *= 2; x2 = x2 * 2 + 1; y2 = y2 * 2 + 1;
  for (int x = x1; x <= x2; x++) { img[y1 * W + x] = c; img[y2 * W + x] = c; }
  for (int y = y1; y <= y2; y++) { img[y * W + x1] = c; img[y * W + x2] = c; }
}

// 위아래 줄을 맞바꿈. 이 카메라는 set_vflip이 듣지 않아 직접 뒤집음 (2026-11-26 실기: 로봇 앞이 화면 아래에 나왔음)
static void flipRows(uint8_t *buf) {
  uint8_t tmp[W * 2];
  for (int y = 0; y < H / 2; y++) {
    uint8_t *a = buf + y * W * 2, *b = buf + (H - 1 - y) * W * 2;
    memcpy(tmp, a, W * 2); memcpy(a, b, W * 2); memcpy(b, tmp, W * 2);
  }
}

static void detectTask(void *) {
  const uint16_t GREEN = 0xE007, GRAY = 0x1084, RED = 0x00F8;  // 큰 바이트 먼저 순서로 적은 RGB565
  uint8_t a8[7], a9[7], aa[7];
  int nearX = -1, nearMiss = 255;  // 바로 전까지 아래 구역 선 x, 놓친 장 수
  for (;;) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) { delay(10); continue; }
    flipRows(fb->buf);  // 이제 화면 위 = 로봇에서 먼 쪽 (0xA8 = 먼 구역)
    for (int y = 0; y < SH; y++)
      for (int x = 0; x < SW; x++) gray160[y * SW + x] = lineVal(px(fb->buf, x * 2, y * 2));
    rowscan::scan(gray160, rtab, rstate, rres);
    uint8_t rr[rowscan::LEN], r3[rowscan::LEN3];
    rowscan::pack(rres, rstate.seq, rr);
    rowscan::pack3(rres, rstate.seq, r3);
    // 아래(발 바로 앞) → 가운데 → 위 순서로, 바로 아래 구역 위치에서 이어지는 띠만 (JUMP_MAX)
    int k = nearMiss < NEAR_KEEP ? nearX : -1;
    findLine(fb->buf, 2, k, k, JUMP_MAX, aa);
    if (aa[0]) { nearX = aa[1]; nearMiss = 0; } else if (nearMiss < 255) nearMiss++;
    if (aa[0]) findLine(fb->buf, 1, aa[3], aa[5], TOUCH_GAP, a9); else findLine(fb->buf, 1, -1, -1, 0, a9);
    if (a9[0]) findLine(fb->buf, 0, a9[3], a9[5], TOUCH_GAP, a8);
    else if (aa[0]) findLine(fb->buf, 0, aa[3], aa[5], JUMP_MAX, a8);
    else findLine(fb->buf, 0, -1, -1, 0, a8);
    portENTER_CRITICAL(&regLock);
    memcpy(trio, a8, 7); memcpy(trio + 7, a9, 7); memcpy(trio + 14, aa, 7);
    memcpy(rowreg, rr, rowscan::LEN);
    memcpy(rowreg3, r3, rowscan::LEN3);
    if (!a9[0]) memcpy(a9, aa, 7);  // Hiwonder 형식(0xA9): 가운데에서 놓치면 아래 구역. 중심 y(80~119)로 구분
    memcpy(regs[0xA8], a8, 7);
    memcpy(regs[0xA9], a9, 7);
    portEXIT_CRITICAL(&regLock);
    frames++;
    if (mgray && xSemaphoreTake(mkFree, 0) == pdTRUE) {
      for (int i = 0; i < W * H; i++) mgray[i] = luma((fb->buf[2 * i] << 8) | fb->buf[2 * i + 1]);
      mkLine = aa[0] ? aa[1] : 0;
      xSemaphoreGive(mkReady);
    }
    if ((streaming || webClients) && xSemaphoreTake(shotFree, 0) == pdTRUE) {
      memcpy(shot, fb->buf, W * H * 2);
      if (!webRaw && !rawAll) {
        for (int x = 0; x < W; x++) { shot[BAND * 2 * W + x] = GRAY; shot[BAND * 4 * W + x] = GRAY; }
        if (a8[0]) rect(shot, a8[3], a8[4], a8[5], a8[6], GREEN);
        if (a9[0]) rect(shot, a9[3], a9[4], a9[5], a9[6], GREEN);
        if (aa[0]) rect(shot, aa[3], aa[4], aa[5], aa[6], GREEN);
        for (int y = 0; y < SH; y++)  // 매 줄 찾기로 따라간 띠 가운데 (모서리 막대 줄은 빼고 아래에서 옆으로 꺾어 그림)
          if (rres.ra[y] != 255 && (rres.cy0 == 255 || y > rres.cy0 || y < rres.cy1)) {
            int x = rres.ra[y] + rres.rb[y]; shot[y * 2 * W + x] = RED; shot[y * 2 * W + x + 1] = RED;
          }
        if (rres.cy0 != 255) {
          int yy = (rres.cy0 + rres.cy1);  // 막대 가운데 줄 (320 기준)
          for (int y = rres.cy0 * 2; y >= yy; y--) { shot[y * W + rres.cx * 2] = RED; shot[y * W + rres.cx * 2 + 1] = RED; }
          if (rres.cxl != 255) for (int x = rres.cxl * 2; x <= rres.cx * 2; x++) { shot[yy * W + x] = RED; shot[(yy + 1) * W + x] = RED; }
          if (rres.cxr != 255) for (int x = rres.cx * 2; x <= rres.cxr * 2 + 1; x++) { shot[yy * W + x] = RED; shot[(yy + 1) * W + x] = RED; }
        }
      }
      xSemaphoreGive(shotReady);
    }
    esp_camera_fb_return(fb);
  }
}

// ---------- 영상 보내기 ----------
static void streamTask(void *) {
  for (;;) {
    if (xSemaphoreTake(shotReady, portMAX_DELAY) != pdTRUE) continue;
    uint8_t *jpg = NULL;
    size_t len = 0;
    if (fmt2jpg((uint8_t *)shot, W * H * 2, W, H, PIXFORMAT_RGB565, webRaw ? JPG_Q_RAW : JPG_Q, &jpg, &len)) {
      if (streaming) Serial.write(jpg, len);
      if (webClients) {  // 마지막 장만 남김 (보내는 쪽이 늦으면 건너뜀)
        xSemaphoreTake(webLock, portMAX_DELAY);
        free(webJpg);
        webJpg = jpg; webLen = len; webSeq++;
        jpg = NULL;
        xSemaphoreGive(webLock);
      }
    }
    free(jpg);
    xSemaphoreGive(shotFree);
  }
}

// shortcut: httpd 태스크 하나가 이 함수에 머무르므로 한 번에 한 곳(Pi의 view.py)만 받음. 여러 곳이 볼 때는 Pi가 다시 나눠 줌
// 한 장(머리 + JPEG + 줄바꿈)을 한 번에 보냄. 조각으로 나눠 보내면 약한 신호에서 앞 조각 확인을 기다리느라
// 수백 ms씩 멈춤 (2026-11-26 -71 dBm에서 초당 0.5~7.5장으로 흔들림)
static bool sendAll(httpd_req_t *req, const char *p, size_t n) {
  while (n) {
    int k = httpd_send(req, p, n);
    if (k <= 0) return false;
    p += k; n -= k;
  }
  return true;
}

static esp_err_t streamHandler(httpd_req_t *req) {
  int one = 1;
  setsockopt(httpd_req_to_sockfd(req), IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);  // 작은 끝 조각도 바로 보냄
  static const char HEAD[] = "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=f\r\nCache-Control: no-cache\r\n\r\n";
  if (!sendAll(req, HEAD, sizeof HEAD - 1)) return ESP_FAIL;
  // view.py는 USB가 없을 때만 Wi-Fi로 붙음. USB를 뽑아도 모듈은 모르고 UART로 계속 보내 Wi-Fi가 막힘
  // (2026-11-26: USB와 같이 보내면 초당 5.2장 · 핑 279 ms, Wi-Fi만이면 8.5장 · 36 ms)
  streaming = false;
  char q[16] = "", v[4] = "";
  webRaw = httpd_req_get_url_query_str(req, q, sizeof q) == ESP_OK &&
           httpd_query_key_value(q, "raw", v, sizeof v) == ESP_OK && v[0] == '1';
  webClients++;
  uint32_t seen = webSeq;
  uint8_t *buf = NULL;
  size_t cap = 0;
  uint32_t t0 = millis();
  for (;;) {
    if (webSeq == seen) {
      if (millis() - t0 > 3000) break;  // 카메라가 멈췄으면 끊고 받는 쪽이 다시 붙게
      delay(5);
      continue;
    }
    const size_t HMAX = 80;
    xSemaphoreTake(webLock, portMAX_DELAY);
    size_t len = webLen;
    seen = webSeq;
    if (HMAX + len + 2 > cap) { free(buf); cap = HMAX + len + 2; buf = (uint8_t *)malloc(cap); if (!buf) cap = 0; }
    int n = 0;
    if (buf) {
      n = snprintf((char *)buf, HMAX, "--f\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n", (unsigned)len);
      memcpy(buf + n, webJpg, len);
    }
    xSemaphoreGive(webLock);
    if (!buf) break;
    memcpy(buf + n + len, "\r\n", 2);
    if (!sendAll(req, (const char *)buf, n + len + 2)) break;
    t0 = millis();
  }
  free(buf);
  webClients--;
  webRaw = false;
  return ESP_FAIL;  // 끊김 (연결을 닫음)
}

// Wi-Fi로 굽기: POST /update (헤더 X-Key, 본문 = 앱 bin). 다른 칸에 받아 검증 뒤에만 바꾸니 중간에 끊겨도 원래대로 켜짐.
// 열쇠(OTAKEY 명령, 저장됨)가 없으면 받지 않음. 웹 서버가 한 번에 요청 하나라 영상(/stream)을 닫아야 시작됨
static char otaKey[33] = "";

static esp_err_t updateHandler(httpd_req_t *req) {
  char hdr[33] = "";
  if (!otaKey[0] || httpd_req_get_hdr_value_str(req, "X-Key", hdr, sizeof(hdr)) != ESP_OK || strcmp(hdr, otaKey)) {
    httpd_resp_send_err(req, HTTPD_403_FORBIDDEN, "key");
    logLine("WARNING", "ota 거부: 키가 없거나 안 맞음");
    return ESP_FAIL;
  }
  if (!Update.begin(req->content_len)) {
    logLine("ERROR", "ota 시작 실패 (%d B): %s", (int)req->content_len, Update.errorString());
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, Update.errorString());
    return ESP_FAIL;
  }
  static uint8_t buf[4096];
  int left = req->content_len, waits = 0;
  while (left > 0) {
    int r = httpd_req_recv(req, (char *)buf, min(left, (int)sizeof(buf)));
    if (r == HTTPD_SOCK_ERR_TIMEOUT && ++waits < 6) continue;  // 약한 Wi-Fi에서 잠깐 멈추는 건 기다림 (5초 × 6)
    if (r <= 0 || Update.write(buf, r) != (size_t)r) {
      Update.abort();
      logLine("ERROR", "ota 받기 · 쓰기 실패 (받기 %d, 남은 %d B)", r, left);
      httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "write");
      return ESP_FAIL;
    }
    left -= r; waits = 0;
  }
  if (!Update.end(true)) {
    logLine("ERROR", "ota 마무리 실패: %s", Update.errorString());
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, Update.errorString());
    return ESP_FAIL;
  }
  logLine("INFO", "ota 끝 (%d B) → 다시 켬", (int)req->content_len);
  httpd_resp_sendstr(req, "ok");
  delay(300);
  ESP.restart();
  return ESP_OK;
}

// 키가 맞는지 (POST /update · /wifi)
static bool keyOk(httpd_req_t *req, const char *what) {
  char hdr[33] = "";
  if (otaKey[0] && httpd_req_get_hdr_value_str(req, "X-Key", hdr, sizeof(hdr)) == ESP_OK && !strcmp(hdr, otaKey)) return true;
  httpd_resp_send_err(req, HTTPD_403_FORBIDDEN, "key");
  logLine("WARNING", "%s 거부: 키가 없거나 안 맞음", what);
  return false;
}

static char netList[NET_MAX * 33 + 1] = "";  // 저장한 Wi-Fi 이름 줄마다 (GET /wifi, 웹 서버 작업이 String을 건드리지 않게)
static char pendNet[100];                    // POST /wifi가 맡긴 "이름\t비밀번호" (loop()가 저장)
static volatile bool netPending = false;

// 저장한 Wi-Fi 목록 읽기 (예전 펌웨어의 ssid · pass 하나는 0번으로 옮김)
static void loadNets() {
  if (!prefs.isKey("ssid0") && prefs.getString("ssid", "").length()) {
    prefs.putString("ssid0", prefs.getString("ssid", ""));
    prefs.putString("pass0", prefs.getString("pass", ""));
    prefs.remove("ssid"); prefs.remove("pass");
  }
  netN = 0;
  String names;
  for (int i = 0; i < NET_MAX; i++) {
    String sd = prefs.getString(("ssid" + String(i)).c_str(), "");
    if (!sd.length()) continue;
    netSsid[netN] = sd;
    netPass[netN++] = prefs.getString(("pass" + String(i)).c_str(), "");
    names += sd + "\n";
  }
  strlcpy(netList, names.c_str(), sizeof(netList));
}

// 새 Wi-Fi를 맨 앞에 (같은 이름은 지우고), 빈 이름이면 모두 지움
static void saveNet(const String &ssid, const String &pass) {
  String sd[NET_MAX], ps[NET_MAX];
  int n = 0;
  if (ssid.length()) { sd[n] = ssid; ps[n++] = pass; }
  for (int i = 0; i < netN && n < NET_MAX; i++)
    if (ssid.length() && netSsid[i] != ssid) { sd[n] = netSsid[i]; ps[n++] = netPass[i]; }
  for (int i = 0; i < NET_MAX; i++) {
    prefs.putString(("ssid" + String(i)).c_str(), i < n ? sd[i] : "");
    prefs.putString(("pass" + String(i)).c_str(), i < n ? ps[i] : "");
  }
  loadNets();
}

// Wi-Fi로 Wi-Fi 더하기: POST /wifi (헤더 X-Key, 본문 "이름\t비밀번호"). 목록 맨 앞에 저장만 하고 지금 연결은 그대로
// (못 붙는 이름이어도 끊기지 않게, 다음에 다시 붙을 때부터 씀). 저장은 loop()가 함(wifiTick이 목록을 읽는 중에 바꾸지 않게).
// 다 지우기는 USB WIFI로만. GET /wifi는 저장한 이름 목록
static esp_err_t wifiHandler(httpd_req_t *req) {
  if (!keyOk(req, "wifi")) return ESP_FAIL;
  char body[sizeof(pendNet)] = "";
  int len = req->content_len, n = len > 0 && len < (int)sizeof(body) ? httpd_req_recv(req, body, len) : -1;
  char *tab = n == len ? (char *)memchr(body, '\t', n) : NULL;
  if (!tab || tab == body || tab - body > 32 || n - (tab - body) - 1 > 64) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "body: ssid<TAB>password (32/64 bytes)");
    return ESP_FAIL;
  }
  if (netPending) {
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "busy");
    return ESP_FAIL;
  }
  memcpy(pendNet, body, n + 1);
  netPending = true;
  return httpd_resp_sendstr(req, "ok");
}

static esp_err_t wifiListHandler(httpd_req_t *req) {
  if (!keyOk(req, "wifi")) return ESP_FAIL;
  httpd_resp_set_type(req, "text/plain; charset=utf-8");
  return httpd_resp_sendstr(req, netList);
}

// ---------- ArUco ----------
static void markerTask(void *) {
  aruco::Marker m[4];
  for (;;) {
    if (xSemaphoreTake(mkReady, portMAX_DELAY) != pdTRUE) continue;
    uint32_t t = millis();
    int n = aruco::detect(mgray, mwork, MK_Y0, m, 4), b = -1, g = -1;
    for (int k = 0; k < n; k++) {  // 여럿이면 가장 크게(가깝게) 보이는 것. b는 기록용(모든 번호), g는 0xB1용(맵 번호만)
      if (b < 0 || m[k].side > m[b].side) b = k;
      if (m[k].id >= MK_ID_MIN && m[k].id <= MK_ID_MAX && (g < 0 || m[k].side > m[g].side)) g = k;
    }
    static uint8_t held[7] = {0};  // 마지막으로 0xB1에 넣은 찾은 값
    static uint32_t heldMs = 0;
    uint8_t r[7] = {0};
    if (g >= 0) {
      r[0] = 1; r[1] = m[g].id; r[2] = m[g].cx / 2; r[3] = m[g].cy / 2; r[4] = min(255, (int)(m[g].side / 2));
      memcpy(held, r, 7); heldMs = t;
    } else if (held[0] && t - heldMs < MK_HOLD_MS) {
      memcpy(r, held, 7);  // 이번 장만 놓침: 지난 값을 그대로
    } else held[0] = 0;
    portENTER_CRITICAL(&regLock);
    memcpy(regs[MK_REG], r, 7);
    portEXIT_CRITICAL(&regLock);
    uint8_t lsize = b >= 0 ? (uint8_t)min(255, (int)(m[b].side / 2)) : 0;
    mlog[mlogN % MK_LOG] = {t, (int8_t)(b >= 0 ? m[b].id : -1), (uint8_t)(b >= 0 ? m[b].cy / 2 : 0), lsize, mkLine};
    mlogN++; mframes++;
    mkId = b >= 0 ? m[b].id : -1;
    xSemaphoreGive(mkFree);
  }
}

// GET /marker?last=N: 최근 N장(기본 600) "ms id cy side line" 한 줄씩. 첫 줄은 지금 시각과 지금까지 장 수
static esp_err_t markerHandler(httpd_req_t *req) {
  char q[24] = "", v[8] = "";
  int last = 600;
  if (httpd_req_get_url_query_str(req, q, sizeof q) == ESP_OK && httpd_query_key_value(q, "last", v, sizeof v) == ESP_OK) last = atoi(v);
  uint32_t n = mlogN;
  if (last < 1) last = 1;
  if ((uint32_t)last > n) last = n;
  if (last > MK_LOG) last = MK_LOG;
  httpd_resp_set_type(req, "text/plain");
  char line[48];
  snprintf(line, sizeof line, "now %lu n %lu\n", (unsigned long)millis(), (unsigned long)n);
  httpd_resp_sendstr_chunk(req, line);
  for (uint32_t i = n - last; i < n; i++) {
    MkLog e = mlog[i % MK_LOG];
    snprintf(line, sizeof line, "%lu %d %u %u %u\n", (unsigned long)e.ms, e.id, e.cy, e.side, e.line);
    if (httpd_resp_sendstr_chunk(req, line) != ESP_OK) return ESP_FAIL;
  }
  return httpd_resp_sendstr_chunk(req, NULL);
}

// 저장값 · 선 찾기 상태 보기: GET /info (읽기만, 열쇠 없음). USB INFO의 설정 부분과 같은 이름
static esp_err_t infoHandler(httpd_req_t *req) {
  char b[240];
  snprintf(b, sizeof b, "thr=%d txp=%d name=%s nets=%d rssi=%d geom=%.1f,%.1f,%.1f rows=%d phi=%.1f a=%.2f br=%d brl=%.1f brr=%.1f\n",
           thr, (int)WiFi.getTxPower(), host, netN, (int)WiFi.RSSI(), geom.pitch, geom.camH, geom.back,
           rres.rows, rres.phi, rres.a, rres.branch, rres.brL ? rres.brLD : 0.0f, rres.brR ? rres.brRD : 0.0f);
  httpd_resp_set_type(req, "text/plain");
  return httpd_resp_sendstr(req, b);
}

// 영상 · 굽기 웹 서버 (Wi-Fi가 붙든 직접 띄우든 같은 서버)
static void startHttpd() {
  if (httpd) return;
  httpd_config_t c = HTTPD_DEFAULT_CONFIG();
  c.core_id = 0;  // 선 찾기(코어 1)와 떨어뜨림
  httpd_uri_t u = {};
  u.uri = "/stream"; u.method = HTTP_GET; u.handler = streamHandler;
  httpd_uri_t up = {};
  up.uri = "/update"; up.method = HTTP_POST; up.handler = updateHandler;
  httpd_uri_t mk = {};
  mk.uri = "/marker"; mk.method = HTTP_GET; mk.handler = markerHandler;
  httpd_uri_t inf = {};
  inf.uri = "/info"; inf.method = HTTP_GET; inf.handler = infoHandler;
  httpd_uri_t wf = {}, wl = {};
  wf.uri = "/wifi"; wf.method = HTTP_POST; wf.handler = wifiHandler;
  wl.uri = "/wifi"; wl.method = HTTP_GET; wl.handler = wifiListHandler;
  if (httpd_start(&httpd, &c) == ESP_OK) {
    httpd_register_uri_handler(httpd, &u);
    httpd_register_uri_handler(httpd, &up);
    httpd_register_uri_handler(httpd, &mk);
    httpd_register_uri_handler(httpd, &inf);
    httpd_register_uri_handler(httpd, &wf);
    httpd_register_uri_handler(httpd, &wl);
  }
}

// loop마다: 붙어 있으면 직접 띄운 Wi-Fi를 끄고, 아니면 저장한 Wi-Fi를 하나씩 차례로 시도(목록 전체 검색으로 멈추지 않게).
// AP_AFTER_MS 동안 못 붙으면 모듈 이름으로 직접 띄움(AP 켜짐일 때). 저장한 것도 없고 AP도 꺼져 있으면 Wi-Fi 끔
static void wifiTick() {
  static uint32_t tryAt = 0, lostAt = millis();
  static int next = 0;
  static bool mdns = false, started = false;
  uint32_t now = millis();
  if (!started) {
    started = true;
    if (!netN && !apAllowed) { WiFi.mode(WIFI_OFF); return; }
    WiFi.mode(WIFI_STA);
    WiFi.setHostname(host);
    WiFi.setSleep(false);  // 절전 켜면 영상이 100 ms 넘게 밀림
    WiFi.setTxPower((wifi_power_t)prefs.getChar("txp", WIFI_POWER_19_5dBm));
    startHttpd();
    tryAt = now - NET_TRY_MS;
  }
  if (WiFi.getMode() == WIFI_OFF) return;
  static bool txpSet = false, linked = false, apFailed = false;
  if (WiFi.status() == WL_CONNECTED) {
    lostAt = now;
    if (!linked) {
      linked = true;
      logLine("INFO", "wifi 붙음 ssid=%s ip=%s rssi=%d", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI());
    }
    if (!txpSet) { WiFi.setTxPower((wifi_power_t)prefs.getChar("txp", WIFI_POWER_19_5dBm)); txpSet = true; }  // 붙을 때 기본값(80)으로 돌아감 (2026-11-30 INFO)
    if (apOn) { WiFi.softAPdisconnect(true); WiFi.mode(WIFI_STA); apOn = false; logLine("INFO", "wifi 직접 띄운 것 끔"); }
  } else {
    txpSet = false;
    if (linked) {
      linked = false;
      logLine("WARNING", "wifi 끊김 → 저장한 %d개를 차례로 다시 시도", netN);
    }
    if (netN && now - tryAt >= (uint32_t)(apOn ? AP_RETRY_MS : NET_TRY_MS)) {
      tryAt = now;
      next %= netN;
      WiFi.begin(netSsid[next].c_str(), netPass[next].c_str());
      next++;
    }
    if (!apOn && apAllowed && now - lostAt >= AP_AFTER_MS) {
      String pw = prefs.getString("appass", "");
      WiFi.mode(WIFI_AP_STA);
      apOn = WiFi.softAP(host, pw.length() >= 8 ? pw.c_str() : NULL);
      if (apOn) logLine("INFO", "wifi %d초 못 붙음 → 직접 띄움 name=%s ip=%s", AP_AFTER_MS / 1000, host, WiFi.softAPIP().toString().c_str());
      else if (!apFailed) logLine("ERROR", "wifi 직접 띄우기 실패 name=%s", host);  // 실패하면 loop마다 다시 하므로 처음 한 번만
      apFailed = !apOn;
      WiFi.setTxPower((wifi_power_t)prefs.getChar("txp", WIFI_POWER_19_5dBm));
    }
  }
  if (!mdns && (WiFi.status() == WL_CONNECTED || apOn) && MDNS.begin(host)) {  // 붙거나 띄운 뒤에 이름을 알림
    MDNS.addService("http", "tcp", 80);
    mdns = true;
  }
}

static bool startCamera() {
  camera_config_t c = {};
  c.pin_pwdn = -1; c.pin_reset = -1;
  c.pin_xclk = XCLK_PIN; c.pin_sccb_sda = SIOD_PIN; c.pin_sccb_scl = SIOC_PIN;
  c.pin_d0 = DATA_PINS[0]; c.pin_d1 = DATA_PINS[1]; c.pin_d2 = DATA_PINS[2]; c.pin_d3 = DATA_PINS[3];
  c.pin_d4 = DATA_PINS[4]; c.pin_d5 = DATA_PINS[5]; c.pin_d6 = DATA_PINS[6]; c.pin_d7 = DATA_PINS[7];
  c.pin_vsync = VSYNC_PIN; c.pin_href = HREF_PIN; c.pin_pclk = PCLK_PIN;
  c.xclk_freq_hz = 15000000;  // Hiwonder 예제 값
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pixel_format = PIXFORMAT_RGB565;
  c.frame_size = FRAMESIZE_QVGA;
  c.fb_count = 2;
  c.fb_location = CAMERA_FB_IN_PSRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;
  if (esp_camera_init(&c) != ESP_OK) return false;
  // 좌우 뒤집기 (2026-11-26 실기로 좌우 맞음 확인). 상하는 detectTask의 flipRows가 맡음
  sensor_t *s = esp_camera_sensor_get();
  s->set_hmirror(s, 1);
  return true;
}

void setup() {
  Serial.setTxBufferSize(16384);
  Serial.begin(BAUD);
  prefs.begin("patrolcam", false);
  thr = prefs.getUChar("thr", THR_DEFAULT);
  prefs.getString("otakey", otaKey, sizeof(otaKey));
  prefs.getString("host", host, sizeof(host));
  if (!host[0]) strcpy(host, HOST_DEFAULT);
  loadNets();
  apAllowed = prefs.getBool("ap", true);
  rawAll = prefs.getBool("raw", false);
  geom.pitch = prefs.getFloat("pitch", geom.pitch);
  geom.camH = prefs.getFloat("camh", geom.camH);
  geom.back = prefs.getFloat("back", geom.back);
  rowscan::makeTable(geom, rtab);
  bool cam = startCamera();
  shot = (uint16_t *)ps_malloc(W * H * 2);
  shotReady = xSemaphoreCreateBinary();
  shotFree = xSemaphoreCreateBinary();
  xSemaphoreGive(shotFree);
  webLock = xSemaphoreCreateMutex();
  Wire.onReceive(onReceive);
  Wire.onRequest(onRequest);
  Wire.begin((uint8_t)I2C_ADDR, I2C_SDA, I2C_SCL, 100000);
  Serial.printf("\nINFO patrol_cam camera=%s psram=%d thr=%d\n", cam ? "ok" : "FAIL", ESP.getPsramSize(), thr);
  if (!cam) logLine("ERROR", "카메라 초기화 실패 → 선 · 마커 못 찾음 (레지스터 0, 보드는 선 없음으로 읽음)");
  if (!shot) logLine("ERROR", "PSRAM 부족: 영상 버퍼 %d B 못 잡음", W * H * 2);
  if (!cam || !shot) return;  // 카메라가 없으면 레지스터는 0으로 둠 (MechDog은 선 못 찾음으로 읽음)
  // 세마포 · ArUco 버퍼를 태스크보다 먼저: detectTask가 mgray를 보고 mkFree를 잡는데, 예전에는 detectTask를 띄운 뒤에 만들어
  // 그 사이에 만들지 않은 세마포를 잡을 수 있었음 (리뷰 F19)
  mkReady = xSemaphoreCreateBinary();
  mkFree = xSemaphoreCreateBinary();
  xSemaphoreGive(mkFree);
  uint8_t *mg = (uint8_t *)ps_malloc(W * H);
  uint8_t *wb = (uint8_t *)ps_malloc(aruco::workBytes(W, H));
  mlog = (MkLog *)ps_malloc(sizeof(MkLog) * MK_LOG);
  bool mkOn = mg && wb && mlog;
  if (mkOn) {
    mwork = {W, H, (uint32_t *)wb, wb + (W + 1) * (H + 1) * 4, (int32_t *)(wb + (W + 1) * (H + 1) * 4 + W * H)};
    mgray = mg;
  } else logLine("ERROR", "PSRAM 부족: ArUco 찾기 끔 (0xB1은 못 찾음으로)");
  xTaskCreatePinnedToCore(detectTask, "detect", 8192, NULL, 5, NULL, 1);
  xTaskCreatePinnedToCore(streamTask, "stream", 8192, NULL, 3, NULL, 0);
  // 마커 찾기는 영상 보내기(3)보다 높게: 같은 코어 0에서 영상을 보내는 동안 마커 찾기가 밀려 장을 건너뛰었음 (리뷰 F3)
  if (mkOn) xTaskCreatePinnedToCore(markerTask, "marker", 8192, NULL, 4, NULL, 0);
}

void loop() {
  static String line;
  static uint32_t t0 = millis(), f0 = 0, mf0 = 0;
  wifiTick();
  if (netPending) {  // POST /wifi가 맡긴 것
    char *tab = strchr(pendNet, '\t');
    *tab = 0;
    saveNet(pendNet, tab + 1);
    netPending = false;
    logLine("INFO", "wifi 저장 (Wi-Fi로): %s, 모두 %d개", netSsid[0].c_str(), netN);
  }
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch != '\n') { if (line.length() < 120) line += ch; continue; }
    line.trim();
    if (line == "STREAM 1") streaming = true;
    else if (line == "STREAM 0") streaming = false;
    else if (line == "RAW 1" || line == "RAW 0") { rawAll = line == "RAW 1"; prefs.putBool("raw", rawAll); }
    else if (line.startsWith("THR ")) {
      int v = line.substring(4).toInt();
      if (v >= 1 && v <= 254) { thr = v; prefs.putUChar("thr", v); }
    } else if (line == "SCAN") {
      bool off = WiFi.getMode() == WIFI_OFF;
      if (off) WiFi.mode(WIFI_STA);
      int n = WiFi.scanNetworks();
      for (int i = 0; i < n; i++) Serial.printf("\nSCAN %d %s\n", WiFi.RSSI(i), WiFi.SSID(i).c_str());
      if (off) WiFi.mode(WIFI_OFF);
    } else if (line.startsWith("WIFI")) {
      String v = line.substring(5);
      int tab = v.indexOf('\t');
      saveNet(tab < 0 ? v : v.substring(0, tab), tab < 0 ? "" : v.substring(tab + 1));
      if (netN && WiFi.getMode() != WIFI_OFF) { WiFi.disconnect(); WiFi.begin(netSsid[0].c_str(), netPass[0].c_str()); }  // 새로 넣은 것부터
    } else if (line.startsWith("TXP ")) {
      int v = line.substring(4).toInt();
      if (v >= 8 && v <= 84) { prefs.putChar("txp", v); WiFi.setTxPower((wifi_power_t)v); }
    } else if (line.startsWith("NAME ")) {  // 영문 소문자 · 숫자 · -만, 다시 켜면 적용
      String v = line.substring(5);
      v.toLowerCase();
      bool ok = v.length() >= 1 && v.length() < sizeof(host);
      for (size_t i = 0; i < v.length(); i++) ok &= isalnum(v[i]) || v[i] == '-';
      if (ok) prefs.putString("host", v);
    } else if (line.startsWith("APPASS")) {  // 8자 이상, 비우면 열린 Wi-Fi
      String v = line.length() > 7 ? line.substring(7) : "";
      if (!v.length() || (v.length() >= 8 && v.length() <= 63)) prefs.putString("appass", v);
    } else if (line == "AP 0" || line == "AP 1") {
      apAllowed = line == "AP 1";
      prefs.putBool("ap", apAllowed);
    } else if (line.startsWith("GEOM ")) {  // 매 줄 찾기 카메라 기하: 각도 · 렌즈 높이 · 렌즈~회전 중심
      float p, h, b;
      if (sscanf(line.c_str() + 5, "%f %f %f", &p, &h, &b) == 3 && p >= 5 && p <= 45 && h >= 2 && h <= 10 && b >= 0 && b <= 30) {
        geom.pitch = p; geom.camH = h; geom.back = b;
        prefs.putFloat("pitch", p); prefs.putFloat("camh", h); prefs.putFloat("back", b);
        static rowscan::Table t;
        rowscan::makeTable(geom, t);
        memcpy(&rtab, &t, sizeof t);
      }
    } else if (line.startsWith("OTAKEY")) {  // 이름 없이 OTAKEY면 지움 (Wi-Fi 굽기 끔)
      String v = line.length() > 7 ? line.substring(7) : "";
      if (v.length() < sizeof(otaKey)) { prefs.putString("otakey", v); strcpy(otaKey, v.c_str()); }
    }
    if (line.length()) {  // 영상 중에도 JPEG 사이에 끼어 나감 (받는 쪽은 FFD8~FFD9만 잘라 씀)
      uint8_t a9[7];
      portENTER_CRITICAL(&regLock);
      memcpy(a9, regs[0xA9], 7);
      portEXIT_CRITICAL(&regLock);
      float fps = (frames - f0) * 1000.0 / max(1UL, millis() - t0);
      float mfps = (mframes - mf0) * 1000.0 / max(1UL, millis() - t0);
      String wifi = WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString()
                    : apOn ? "ap:" + WiFi.softAPIP().toString() : WiFi.getMode() == WIFI_OFF ? "off" : "connecting";
      Serial.printf("\nINFO stream=%d raw=%d thr=%d fps=%.1f mk=%d mfps=%.1f a9=%d,%d,%d wifi=%s web=%d rssi=%d txp=%d name=%s nets=%d"
                    " rows=%d phi=%.1f a=%.2f br=%d geom=%.1f,%.1f,%.1f\n", streaming, rawAll, thr, fps, mkId, mfps,
                    a9[0], a9[1], a9[2], wifi.c_str(), webClients, (int)WiFi.RSSI(), (int)WiFi.getTxPower(), host, netN,
                    rres.rows, rres.phi, rres.a, rres.branch, geom.pitch, geom.camH, geom.back);
      t0 = millis(); f0 = frames; mf0 = mframes;
    }
    line = "";
  }
  delay(5);
}
