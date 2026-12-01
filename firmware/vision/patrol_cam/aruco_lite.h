// ArUco DICT_4X4_50 찾기 (OpenCV 없이, 비전 모듈용). 회색 영상에서
//   1. 주변(33x33) 평균보다 어두운 칸을 검정으로 → 2. 이어진 검정 덩어리마다 네 모서리(가장 바깥 점)
//   3. 네 모서리로 원근을 풀어 6x6 칸(테두리 1칸 + 안쪽 4x4)의 밝기를 읽음 → 4. 테두리가 검고 안쪽 16비트가 사전과 1비트 안으로 맞으면 마커
// 바닥을 비스듬히 봐서 마커가 세로로 납작함: 세로 한 칸 4px 안팎까지 읽음 (2026-11-30 Pi OpenCV 시험과 같은 조건)
// 셀프 체크는 firmware/vision/aruco_lite_test.cpp (PC에서 g++로, 합성 마커 50개 x 회전 4개)
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

namespace aruco {

// OpenCV DICT_4X4_50 bytesList를 4x4 비트(흰 칸 = 1, 위 줄부터, 왼쪽이 큰 비트)로 푼 값
static const uint16_t DICT[50] = {
  0xB532, 0x0F9A, 0x332D, 0x9946, 0x549E, 0x79CD, 0x9E2E, 0xC4F2, 0xFEDA, 0xCF56,
  0xF991, 0x11A7, 0x0EB7, 0x2A0F, 0x24B1, 0x263E, 0x4665, 0x6600, 0x6C5E, 0x76AF,
  0x868B, 0xB02B, 0xCCD5, 0xDD82, 0xFE47, 0x9471, 0xACE4, 0xA554, 0x2123, 0x346F,
  0x4415, 0x57B2, 0x9ECF, 0xF0CB, 0x08AE, 0x0929, 0x1875, 0x04FF, 0x0DF6, 0x1C5A,
  0x1718, 0x2A28, 0x328C, 0x38B2, 0x24E8, 0x2EEB, 0x2D3F, 0x4B64, 0x502E, 0x5013};

const int WIN = 16;        // 평균 창 반지름 (33x33). 마커 검은 칸(최대 약 30px)보다 커야 칸 가운데가 안 빔
const int DARK_C = 10;     // 평균보다 이만큼 어두워야 검정
const int MIN_PIX = 40;    // 덩어리 최소 칸 수
const int MIN_W = 12, MIN_H = 6;
const int CELL_CONTRAST = 30;  // 36칸 밝기의 최대 - 최소가 이보다 작으면 마커 아님
const int BORDER_ERR = 4;      // 테두리 20칸 중 밝게 읽혀도 봐주는 수 (납작해서 가장자리 칸이 흐림)
const int MAX_CAND = 40;       // 한 장에서 읽어 볼 덩어리 수 상한

struct Marker {
  int id;
  float cx, cy, side;  // 가운데, 네 변 평균 길이 (px)
  float c[4][2];       // 화면 모서리 (덩어리 기준 왼쪽 위부터 시계 방향)
};

struct Work {  // 호출하는 쪽이 한 번 잡아 둠 (ESP32는 PSRAM)
  int w, h;
  uint32_t *integ;  // (w+1)*(h+1)
  uint8_t *bin;     // w*h: 0 밝음, 1 검정, 2 이미 본 검정
  int32_t *stack;   // w*h
};

static inline size_t workBytes(int w, int h) {
  return (size_t)(w + 1) * (h + 1) * 4 + (size_t)w * h + (size_t)w * h * 4;
}

static inline int popcount16(uint16_t v) {
  int n = 0;
  while (v) { v &= v - 1; n++; }
  return n;
}

static inline uint16_t rot90(uint16_t v) {  // 시계 방향 90°: 새[r][c] = 옛[3-c][r]
  uint16_t o = 0;
  for (int r = 0; r < 4; r++)
    for (int c = 0; c < 4; c++) {
      int src = (3 - c) * 4 + r;
      if (v & (1 << (15 - src))) o |= 1 << (15 - (r * 4 + c));
    }
  return o;
}

// 단위 정사각형 (0,0)(1,0)(1,1)(0,1) → 네 모서리 p[0..3] 원근 변환 계수
struct Homo { float a, b, c, d, e, f, g, h; };
static inline Homo squareToQuad(const float p[4][2]) {
  float x0 = p[0][0], y0 = p[0][1], x1 = p[1][0], y1 = p[1][1], x2 = p[2][0], y2 = p[2][1], x3 = p[3][0], y3 = p[3][1];
  float sx = x0 - x1 + x2 - x3, sy = y0 - y1 + y2 - y3;
  Homo H;
  if (fabsf(sx) < 1e-6f && fabsf(sy) < 1e-6f) {
    H = {x1 - x0, x3 - x0, x0, y1 - y0, y3 - y0, y0, 0, 0};
  } else {
    float dx1 = x1 - x2, dx2 = x3 - x2, dy1 = y1 - y2, dy2 = y3 - y2;
    float den = dx1 * dy2 - dx2 * dy1;
    if (fabsf(den) < 1e-6f) den = 1e-6f;
    float g = (sx * dy2 - dx2 * sy) / den, h = (dx1 * sy - sx * dy1) / den;
    H = {x1 - x0 + g * x1, x3 - x0 + h * x3, x0, y1 - y0 + g * y1, y3 - y0 + h * y3, y0, g, h};
  }
  return H;
}

static inline int sampleCell(const uint8_t *gray, int w, int h, const Homo &H, int row, int col) {
  int sum = 0, n = 0;
  for (int i = -1; i <= 1; i++)
    for (int j = -1; j <= 1; j++) {
      float u = (col + 0.5f + j * 0.25f) / 6.0f, v = (row + 0.5f + i * 0.25f) / 6.0f;
      float z = H.g * u + H.h * v + 1;
      int x = (int)lroundf((H.a * u + H.b * v + H.c) / z), y = (int)lroundf((H.d * u + H.e * v + H.f) / z);
      if (x < 0 || y < 0 || x >= w || y >= h) return -1;
      sum += gray[y * w + x]; n++;
    }
  return sum / n;
}

// 네 모서리 안을 읽어 id(없으면 -1)
static inline int decode(const uint8_t *gray, int w, int h, const float q[4][2]) {
  Homo H = squareToQuad(q);
  int cell[36], lo = 255, hi = 0;
  for (int r = 0; r < 6; r++)
    for (int c = 0; c < 6; c++) {
      int v = sampleCell(gray, w, h, H, r, c);
      if (v < 0) return -1;
      cell[r * 6 + c] = v;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
  if (hi - lo < CELL_CONTRAST) return -1;
  int t = (lo + hi) / 2, bad = 0;
  for (int r = 0; r < 6; r++)
    for (int c = 0; c < 6; c++)
      if ((r == 0 || r == 5 || c == 0 || c == 5) && cell[r * 6 + c] > t) bad++;
  if (bad > BORDER_ERR) return -1;
  uint16_t v = 0;
  for (int r = 1; r <= 4; r++)
    for (int c = 1; c <= 4; c++) v = (v << 1) | (cell[r * 6 + c] > t ? 1 : 0);
  for (int k = 0; k < 4; k++, v = rot90(v))
    for (int i = 0; i < 50; i++)
      if (popcount16(v ^ DICT[i]) <= 1) return i;
  return -1;
}

static inline float area(const float q[4][2]) {
  float s = 0;
  for (int i = 0; i < 4; i++) s += q[i][0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * q[i][1];
  return fabsf(s) / 2;
}

// 회색 영상(w x h)에서 마커를 찾아 out에 최대 maxOut개. y0 위쪽 줄은 안 봄(멀어서 못 읽는 곳). 찾은 수를 돌려줌
static int detect(const uint8_t *gray, Work &wk, int y0, Marker *out, int maxOut) {
  const int w = wk.w, h = wk.h, W1 = w + 1;
  uint32_t *I = wk.integ;
  memset(I, 0, sizeof(uint32_t) * W1);
  for (int y = 0; y < h; y++) {
    uint32_t row = 0;
    I[(y + 1) * W1] = 0;
    for (int x = 0; x < w; x++) {
      row += gray[y * w + x];
      I[(y + 1) * W1 + x + 1] = I[y * W1 + x + 1] + row;
    }
  }
  uint8_t *B = wk.bin;
  memset(B, 0, (size_t)w * h);
  for (int y = y0; y < h; y++) {
    int ya = y - WIN < 0 ? 0 : y - WIN, yb = y + WIN + 1 > h ? h : y + WIN + 1;
    for (int x = 0; x < w; x++) {
      int xa = x - WIN < 0 ? 0 : x - WIN, xb = x + WIN + 1 > w ? w : x + WIN + 1;
      uint32_t s = I[yb * W1 + xb] - I[ya * W1 + xb] - I[yb * W1 + xa] + I[ya * W1 + xa];
      int n = (yb - ya) * (xb - xa);
      if ((int)gray[y * w + x] * n + DARK_C * n < (int)s) B[y * w + x] = 1;
    }
  }
  int found = 0, cand = 0;
  for (int start = y0 * w; start < w * h && cand < MAX_CAND && found < maxOut; start++) {
    if (B[start] != 1) continue;
    // 덩어리 하나를 칠하며 가장 바깥 점들을 모음: x+y, x-y 최소·최대(사다리꼴), x, y 최소·최대(45° 돌아간 것)
    int sp = 0, npix = 0;
    bool edge = false;
    int ext[8][2], key[8];
    for (int k = 0; k < 8; k++) key[k] = (k % 2 == 0) ? 1 << 30 : -(1 << 30);
    wk.stack[sp++] = start;
    B[start] = 2;
    while (sp) {
      int p = wk.stack[--sp], x = p % w, y = p / w;
      npix++;
      if (x == 0 || y == y0 || x == w - 1 || y == h - 1) edge = true;
      int kv[4] = {x + y, x - y, x, y};
      for (int k = 0; k < 4; k++) {
        if (kv[k] < key[2 * k]) { key[2 * k] = kv[k]; ext[2 * k][0] = x; ext[2 * k][1] = y; }
        if (kv[k] > key[2 * k + 1]) { key[2 * k + 1] = kv[k]; ext[2 * k + 1][0] = x; ext[2 * k + 1][1] = y; }
      }
      const int nb[4] = {p - 1, p + 1, p - w, p + w};
      const bool ok[4] = {x > 0, x < w - 1, y > y0, y < h - 1};
      for (int k = 0; k < 4; k++)
        if (ok[k] && B[nb[k]] == 1) { B[nb[k]] = 2; wk.stack[sp++] = nb[k]; }
    }
    int bw = key[5] - key[4] + 1, bh = key[7] - key[6] + 1;
    if (edge || npix < MIN_PIX || bw < MIN_W || bh < MIN_H) continue;
    cand++;
    // 후보 두 가지 중 넓은 쪽: (x+y 최소, x-y 최대, x+y 최대, x-y 최소) / (y 최소, x 최대, y 최대, x 최소)
    float qa[4][2] = {{(float)ext[0][0], (float)ext[0][1]}, {(float)ext[3][0], (float)ext[3][1]},
                      {(float)ext[1][0], (float)ext[1][1]}, {(float)ext[2][0], (float)ext[2][1]}};
    float qb[4][2] = {{(float)ext[6][0], (float)ext[6][1]}, {(float)ext[5][0], (float)ext[5][1]},
                      {(float)ext[7][0], (float)ext[7][1]}, {(float)ext[4][0], (float)ext[4][1]}};
    float (*q)[2] = area(qa) >= area(qb) ? qa : qb;
    // 픽셀 가운데 → 바깥 가장자리로 반 칸씩 벌림
    float mx = (q[0][0] + q[1][0] + q[2][0] + q[3][0]) / 4, my = (q[0][1] + q[1][1] + q[2][1] + q[3][1]) / 4;
    for (int i = 0; i < 4; i++) {
      q[i][0] += q[i][0] > mx ? 0.5f : -0.5f;
      q[i][1] += q[i][1] > my ? 0.5f : -0.5f;
    }
    int id = decode(gray, w, h, q);
    if (id < 0) continue;
    Marker &m = out[found++];
    m.id = id;
    m.cx = mx; m.cy = my;
    float s = 0;
    for (int i = 0; i < 4; i++) {
      m.c[i][0] = q[i][0]; m.c[i][1] = q[i][1];
      float dx = q[(i + 1) % 4][0] - q[i][0], dy = q[(i + 1) % 4][1] - q[i][1];
      s += sqrtf(dx * dx + dy * dy);
    }
    m.side = s / 4;
  }
  return found;
}

}  // namespace aruco
