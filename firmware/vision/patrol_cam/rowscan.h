// 매 줄 선 찾기 (patrol_cam.ino에서 장마다 부름, PC 셀프 체크는 firmware/vision/rowscan_test.cpp)
//
// 세 구역(0xA8 · 0xA9 · 0xB0)은 구역마다 띠 가운데 x 하나만 남겨, 곡선에서 위 구역이 먼저 빠지면 선 방향을 못 재고
// 갈림길 · 가로지르는 선을 구분하지 못함 (2026-12-02 집 바닥 녹화 분석: tmp/mechdog_home_20261202/analysis).
// 여기서는 화면 줄(160x120 기준 120줄)마다 검정 구간을 찾고, 맨 아래 줄부터 위로 이어지는 띠만 따라간 뒤
// 바닥 좌표로 바꿔 선 방향 · 비켜남 · 휘어짐을 맞춘다. 따라가는 띠와 따로 화면 옆 끝까지 뻗은 띠는 가지로 본다.
//
// 바닥 좌표: d = 몸 회전 중심에서 앞으로 cm, y = 옆 cm (+오른쪽). 선 방향 phi는 앞(d) 방향에서 오른쪽으로 꺾인 각.
// 카메라 기하(각도 · 렌즈 높이 · 초점 · 렌즈~회전 중심)는 Geom. 보드(firmware/dog/main.py CAM_*)와 같은 값.
#pragma once
#include <stdint.h>
#include <string.h>
#include <math.h>

namespace rowscan {

static const int SW = 160, SH = 120;   // 찾기 좌표 (카메라 320x240을 2칸씩)
static const float D0 = 17.4f;         // 비켜남 a를 재는 앞 거리 (아래 구역 가운데 줄, 보드 CAM_D_NEAR + CAM_BACK_CM)
static const int DARK_PCT = 55;        // 줄의 밝은 쪽보다 이 %보다 어두우면 검정
static const int SHADOW_PCT = 50;      // 구간 평균이 밝은 쪽의 이 %보다 밝으면 그림자 (patrol_cam DARK_RATIO와 같음)
static const int CONTRAST_MIN = 50;    // 줄 안 밝기 차이가 이보다 작으면 바닥뿐
static const int MIN_RUN = 2;          // 이보다 좁은 검정은 버림 (칸)
static const int GAP_ROWS = 2;         // 이어 찾을 때 건너뛸 수 있는 줄 수
static const int JUMP_MAX = 40;        // 맨 아래 줄을 지난 장 위치에서 이만큼(칸) 안에서만 고름
// 지난 장 위치를 이만큼(장) 기억 (약 0.13초). 15장(0.5초)이면 돌고 난 뒤 선이 화면 다른 자리로 왔을 때 0.5초 동안 옛 자리
// 40칸 안만 보며 새 선을 안 잡았음 (리뷰 F8). 한두 장 깜빡임만 넘기면 됨
static const int KEEP_FRAMES = 4;
static const int FIT_MIN_ROWS = 6;     // 선 방향을 맞추는 최소 줄 수
static const float FIT_MIN_SPAN = 3.0f;    // 맞추는 줄이 앞뒤로 이만큼(cm) 퍼져야 함
static const float FLAT_CM = 7.0f;     // 한 줄 폭이 이보다 넓으면(테이프 약 2 cm) 가로지르는 선의 줄
static const int BRANCH_MIN_W = 10;    // 가지로 볼 띠의 최소 폭 (칸)
static const int BRANCH_MIN_ROWS = 4;  // 가지로 볼 최소 줄 수
// 모서리: 따라 올라온 선이 테이프 폭보다 넓은 줄(가로 막대)에 닿으면, 막대가 선 가운데에서 멀리 뻗은 쪽으로
// 꺾이는 것 (CORNER_*). 막대 위로 선이 안 이어지고 화면에 막대 위가 CORNER_TOP_ROWS줄 넘게 보이면 L자로 확정 (이어지는 선이 화면 밖일 수 있어서)
static const float CORNER_W = 1.6f;    // 막대 줄: 폭이 테이프 폭(tw)의 이 배 넘음 (화면 폭이 아래에서 약 4.4 cm라 막대는 몇 cm만 보임)
static const float CORNER_EXT = 1.3f;  // 막대가 선 가운데에서 tw의 이 배 넘게 뻗은 쪽 (보통 선은 0.5배)
static const float CORNER_CLIP = 0.85f; // 화면 옆 끝에 닿아 잘린 막대: 선 가운데에서 끝까지 이 배 넘으면 그쪽으로 뻗은 것
static const int CORNER_ROWS = 2;     // 막대로 볼 최소 줄 수
static const int CORNER_TOP_ROWS = 6;

struct Geom {
  float pitch = 20.0f;   // 수평에서 아래로 꺾인 각 (°), view.py 각도 맞추기 기준
  float camH = 4.2f;     // 렌즈 높이 cm
  float f = 548.0f;      // 초점 (320x240 화소)
  float back = 10.0f;    // 렌즈 → 몸 회전 중심 cm (짐작값)
};

struct Table {           // 줄마다 바닥 앞 거리 d(cm)와 한 칸 폭 k(cm). d가 0이면 지평선 위
  float d[SH], k[SH];
};

static inline void makeTable(const Geom &g, Table &t) {
  const float rad = 3.14159265f / 180.0f;
  for (int y = 0; y < SH; y++) {
    float v = 2 * y + 0.5f;                                  // 320x240 줄 (두 줄 가운데)
    float dep = g.pitch * rad + atanf((v - 120.0f) / g.f);  // 수평에서 아래로
    if (dep < 1.0f * rad) { t.d[y] = 0; t.k[y] = 0; continue; }
    float D = g.camH / tanf(dep);                            // 렌즈 앞 바닥 거리
    float Z = D * cosf(g.pitch * rad) + g.camH * sinf(g.pitch * rad);
    t.d[y] = D + g.back;
    t.k[y] = 2.0f * Z / g.f;                                 // 160 기준 한 칸 = 320 기준 두 칸
  }
}

struct Run { uint8_t a, b; };

struct State {           // 장 사이에 남기는 것
  int prevX = -1, miss = 255;
  uint16_t seq = 0;
};

struct Result {
  bool seen = false;     // 이어진 띠가 한 줄이라도
  bool fit = false;      // 선 방향을 맞춤
  bool flat = false;     // 이어진 띠 절반 넘는 줄이 아주 넓음 = 가로지르는 선
  int8_t branch = 0;     // -1 왼쪽, +1 오른쪽, 0 없음
  uint8_t rows = 0;      // 이어진 줄 수
  uint8_t bottomX = 255; // 맨 아래 줄 띠 가운데 (160 기준)
  float a = 0, phi = 0, kappa = 0, rms = 0;  // 비켜남 cm(D0에서), 선 방향 °, 곡률 1/cm, 맞춤 오차 cm
  float topD = 0;        // 이어진 띠의 가장 먼 앞 거리 cm
  float botD = 0;        // 이어진 띠의 가장 가까운 앞 거리 cm (먼 곳에만 보이는 선은 크게 나옴)
  float branchD = 0;     // 가지가 보이는 가장 가까운 앞 거리 cm
  uint8_t branchRows = 0;
  // 왼쪽 · 오른쪽 가지를 따로 (0xB3). branch는 많은 쪽 하나만이고 화면 양 끝에 다 닿는 줄(T자 · 십자 막대)은 세지 않아
  // T자 · 십자에서 가지가 0으로 나왔음 (리뷰 F7). 여기서는 따라온 선(보통 폭 줄 3줄 이상) 위의 양 끝 줄을 양쪽에 다 셈
  bool brL = false, brR = false;
  uint8_t brLRows = 0, brRRows = 0;
  float brLD = 0, brRD = 0;
  int8_t corner = 0;      // 모서리 막대가 뻗은 쪽: -1 왼쪽, +1 오른쪽, 2 양쪽(T · 십자), 0 없음
  bool cornerL = false;   // 한쪽으로만 꺾이고 막대 위로 선이 안 이어지는 L자 (보드가 스스로 돎)
  float cornerD = 0;      // 막대의 가장 가까운 앞 거리 cm
  uint8_t cy0 = 255, cy1 = 255, cx = 0, cxl = 255, cxr = 255;  // 그리기용: 막대 줄 범위(아래 · 위), 선 가운데 x, 왼쪽 · 오른쪽 끝 x
  uint8_t ra[SH], rb[SH];  // 줄마다 따라간 구간 (없으면 ra = 255), 영상에 그리기용
};

// 줄의 밝은 쪽: 3칸 평균의 최대 (잡음 한 칸에 끌리지 않게)
static inline int rowHi(const uint8_t *row) {
  int hi = 0;
  for (int x = 1; x < SW - 1; x++) {
    int m = (row[x - 1] + row[x] + row[x + 1]) / 3;
    if (m > hi) hi = m;
  }
  return hi;
}

// 한 줄의 검정 구간. hi는 밝은 쪽 기준 (줄이 통째로 테이프면 화면 기준을 받음)
static inline int rowRuns(const uint8_t *row, int hi, Run *out, int maxN) {
  int lo = 255;
  for (int x = 0; x < SW; x++) if (row[x] < lo) lo = row[x];
  if (hi - lo < CONTRAST_MIN) return 0;
  int t = hi * DARK_PCT / 100, n = 0, x = 0;
  while (x < SW && n < maxN) {
    if (row[x] >= t) { x++; continue; }
    int s = x, sum = 0;
    for (; x < SW && row[x] < t; x++) sum += row[x];
    int w = x - s;
    if (w < MIN_RUN || sum * 100 > hi * SHADOW_PCT * w) continue;
    out[n].a = s; out[n].b = x - 1; n++;
  }
  return n;
}

// 최소제곱 (n x m, m <= 3): A^T A c = A^T y 를 가우스 소거로
static inline bool solve(int m, double M[3][4]) {
  for (int i = 0; i < m; i++) {
    int p = i;
    for (int r = i + 1; r < m; r++) if (fabs(M[r][i]) > fabs(M[p][i])) p = r;
    if (fabs(M[p][i]) < 1e-9) return false;
    for (int c = 0; c <= m; c++) { double tmp = M[i][c]; M[i][c] = M[p][c]; M[p][c] = tmp; }
    for (int r = 0; r < m; r++) {
      if (r == i) continue;
      double f = M[r][i] / M[i][i];
      for (int c = i; c <= m; c++) M[r][c] -= f * M[i][c];
    }
  }
  for (int i = 0; i < m; i++) M[i][m] /= M[i][i];
  return true;
}

// gray: 160x120 밝기, 위 = 로봇에서 먼 쪽
static inline void scan(const uint8_t *gray, const Table &tb, State &st, Result &r) {
  static Run runs[SH][8];   // 장마다 detectTask 하나만 부름 (스택 대신)
  static uint8_t nr[SH];
  // 화면 밝은 쪽 기준: 줄마다 밝은 쪽의 중간값. 줄이 이보다 한참 어두우면(가로지르는 테이프가 줄을 꽉 채움) 화면 기준을 씀
  int his[SH], sorted[SH];
  for (int y = 0; y < SH; y++) sorted[y] = his[y] = rowHi(gray + y * SW);
  for (int i = 1; i < SH; i++) { int v = sorted[i], j = i; while (j && sorted[j - 1] > v) { sorted[j] = sorted[j - 1]; j--; } sorted[j] = v; }
  int frameHi = sorted[SH / 2];
  for (int y = 0; y < SH; y++) {
    int hi = his[y] * 10 < frameHi * 7 ? frameHi : his[y];
    nr[y] = rowRuns(gray + y * SW, hi, runs[y], 8);
  }
  r = Result();
  memset(r.ra, 255, sizeof r.ra);
  st.seq++;
  // 맨 아래 줄부터: 시작 띠는 지난 장 위치(없으면 화면 가운데)에 가장 가까운 것
  int ref = (st.prevX >= 0 && st.miss < KEEP_FRAMES) ? st.prevX : -1;
  int pa = -1, pb = -1, miss = 0;
  for (int y = SH - 1; y >= 0; y--) {
    if (pa < 0) {
      if (!nr[y]) continue;
      int best = -1, bd = 9999;
      for (int i = 0; i < nr[y]; i++) {
        int c = (runs[y][i].a + runs[y][i].b) / 2, dd = abs(c - (ref >= 0 ? ref : SW / 2));
        if (ref >= 0 && dd > JUMP_MAX) continue;
        if (dd < bd) { bd = dd; best = i; }
      }
      if (best < 0) {          // 지난 장 선 근처에 없음: 아래쪽 30줄 안에서만 더 찾고, 엉뚱한 선은 잡지 않음
        if (ref >= 0 && y < SH - 30) break;
        continue;
      }
      pa = runs[y][best].a; pb = runs[y][best].b;
      r.ra[y] = pa; r.rb[y] = pb; r.rows++;
      continue;
    }
    int best = -1, bo = -9999;
    for (int i = 0; i < nr[y]; i++) {
      const Run &q = runs[y][i];
      if (q.b + 2 < pa || q.a > pb + 2) continue;
      int ov = (q.b < pb ? q.b : pb) - (q.a > pa ? q.a : pa);
      if (ov > bo) { bo = ov; best = i; }
    }
    if (best < 0) { if (++miss > GAP_ROWS) break; continue; }
    miss = 0;
    pa = runs[y][best].a; pb = runs[y][best].b;
    r.ra[y] = pa; r.rb[y] = pb; r.rows++;
  }
  // 맨 아래 띠 위치를 다음 장 기준으로
  int bottom = -1;
  for (int y = SH - 1; y >= 0; y--) if (r.ra[y] != 255) { bottom = y; break; }
  if (bottom >= 0) {
    r.seen = true;
    r.bottomX = (r.ra[bottom] + r.rb[bottom]) / 2;
    st.prevX = r.bottomX; st.miss = 0;
  } else if (st.miss < 255) st.miss++;
  // 테이프 폭(cm): 따라간 줄 폭의 중간값. 이보다 훨씬 넓고 화면 옆 끝에 닿는 줄은 가지가 붙은 줄,
  // 옆 끝에 닿은 줄은 잘려서 가운데가 안쪽으로 쏠림 → 둘 다 맞추기에서 뺌
  float wcm[SH];
  int nw = 0;
  for (int y = 0; y < SH; y++)
    if (r.ra[y] != 255 && tb.d[y] > 0 && r.ra[y] > 1 && r.rb[y] < SW - 2) wcm[nw++] = (r.rb[y] - r.ra[y] + 1) * tb.k[y];
  for (int i = 1; i < nw; i++) { float v = wcm[i]; int j = i; while (j && wcm[j - 1] > v) { wcm[j] = wcm[j - 1]; j--; } wcm[j] = v; }
  float tw = nw ? wcm[nw / 2] : 2.0f;
  if (tw < 1.0f) tw = 1.0f;
  if (tw > 4.0f) tw = 4.0f;
  // 줄마다 허용 폭 (cm): 비스듬한 선은 가로 폭이 tw·√(1+s²)로 넓어짐 (s = 그 자리 선 기울기, 위아래 3줄 가운데로).
  // 가로로 누운 곡선(U자 꼭대기)을 가로지르는 선으로 보고 빼지 않게 (2026-12-02 실기 첫 U자). 가로지르는 선은 가운데가 그대로라 s ≈ 0
  float wmax[SH];
  for (int y = 0; y < SH; y++) {
    wmax[y] = 2.5f * tw;
    if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
    int y1 = y, y2 = y;
    for (int k = 1; k <= 3; k++) {
      if (y - k >= 0 && r.ra[y - k] != 255 && tb.d[y - k] > 0) y1 = y - k;
      if (y + k < SH && r.ra[y + k] != 255) y2 = y + k;
    }
    if (y1 == y2) continue;
    float x1 = ((r.ra[y1] + r.rb[y1]) * 0.5f - 79.75f) * tb.k[y1], x2 = ((r.ra[y2] + r.rb[y2]) * 0.5f - 79.75f) * tb.k[y2];
    float dd = tb.d[y1] - tb.d[y2];
    if (dd > 0.05f) { float sl = (x1 - x2) / dd; wmax[y] = 2.5f * tw * sqrtf(1 + sl * sl); }
  }
  int left = 0, right = 0, flat = 0, n = 0, all = 0, both = 0;
  float nearL = 0, nearR = 0, nearB = 0, dmin = 1e9f, dmax = 0;
  double S1[3][4] = {{0}}, S2[3][4] = {{0}};
  for (int y = 0; y < SH; y++) {
    if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
    all++;
    float w = (r.rb[y] - r.ra[y] + 1) * tb.k[y];
    bool eL = r.ra[y] <= 1, eR = r.rb[y] >= SW - 2;
    if (w > FLAT_CM || (eL && eR)) flat++;
    if (w > 1.6f * tw && (eL != eR)) {   // 한쪽 끝까지 넓어진 줄: 선에 붙은 가지 (2.6 cm 테이프에서 화면 절반 폭이 좁아 2.5배는 못 넘음, 12/04 실기)
      if (eL) { left++; if (!nearL || tb.d[y] < nearL) nearL = tb.d[y]; }
      else { right++; if (!nearR || tb.d[y] < nearR) nearR = tb.d[y]; }
    }
    if ((eL && eR) || (!eL && !eR && w > wmax[y])) continue;   // 화면을 가로지름 · 덩어리
    // 한쪽 끝에 닿은 줄(잘렸거나 가지가 붙음)은 반대쪽 가장자리에서 테이프 폭 절반 안쪽을 가운데로
    double cx = eL ? r.rb[y] + 0.5 - tw / tb.k[y] * 0.5 : eR ? r.ra[y] - 0.5 + tw / tb.k[y] * 0.5 : (r.ra[y] + r.rb[y]) * 0.5;
    double d = tb.d[y] - D0, yy = (cx - 79.75) * tb.k[y];
    double p[3] = {1, d, d * d};
    for (int i = 0; i < 3; i++) {
      for (int j = 0; j < 3; j++) S2[i][j] += p[i] * p[j];
      S2[i][3] += p[i] * yy;
    }
    for (int i = 0; i < 2; i++) {
      for (int j = 0; j < 2; j++) S1[i][j] += p[i] * p[j];
      S1[i][3] += p[i] * yy;
    }
    if (tb.d[y] < dmin) dmin = tb.d[y];
    if (tb.d[y] > dmax) dmax = tb.d[y];
    n++;
  }
  r.flat = all > 0 && flat * 2 >= all;
  // T자 · 십자 막대 줄: 화면 양 끝에 다 닿고, 그 아래로 보통 폭 줄이 3줄 넘게 따라온 것 (가로지르는 선만 보일 때는 세지 않음)
  for (int y = SH - 1, normal = 0; y >= 0; y--) {
    if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
    bool eL = r.ra[y] <= 1, eR = r.rb[y] >= SW - 2;
    if (eL && eR) {
      if (normal >= 3) { both++; if (!nearB || tb.d[y] < nearB) nearB = tb.d[y]; }
    } else if (!eL && !eR && (r.rb[y] - r.ra[y] + 1) * tb.k[y] <= 1.6f * tw) normal++;
  }
  for (int y = 0; y < SH; y++) {
    if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
    if (tb.d[y] > r.topD) r.topD = tb.d[y];
    if (!r.botD || tb.d[y] < r.botD) r.botD = tb.d[y];
  }
  if (n >= FIT_MIN_ROWS && dmax - dmin >= FIT_MIN_SPAN) {
    double L[3][4], Q[3][4];
    for (int i = 0; i < 2; i++) { L[i][0] = S1[i][0]; L[i][1] = S1[i][1]; L[i][2] = S1[i][3]; }
    memcpy(Q, S2, sizeof Q);
    if (solve(2, L)) {
      r.fit = true;
      r.a = (float)L[0][2];
      r.phi = (float)(atan(L[1][2]) * 180.0 / 3.14159265);   // 보이는 선 전체의 방향
      if (dmax - dmin >= 6.0f && solve(3, Q)) {               // 곡선: 비켜남은 곡선 맞춤으로 (직선이면 같음)
        double b = Q[1][3], c = Q[2][3], dm = (dmin + dmax) * 0.5 - D0, s = b + 2 * c * dm;
        r.kappa = (float)(2 * c / pow(1 + s * s, 1.5));
        r.a = (float)Q[0][3];
      }
      double e = 0;  // 직선 맞춤 오차 (곡선 · 갈림길이면 커짐)
      for (int y = 0; y < SH; y++) {
        if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
        bool eL = r.ra[y] <= 1, eR = r.rb[y] >= SW - 2;
        if ((eL && eR) || (!eL && !eR && (r.rb[y] - r.ra[y] + 1) * tb.k[y] > wmax[y])) continue;
        double cx = eL ? r.rb[y] + 0.5 - tw / tb.k[y] * 0.5 : eR ? r.ra[y] - 0.5 + tw / tb.k[y] * 0.5 : (r.ra[y] + r.rb[y]) * 0.5;
        double d = tb.d[y] - D0, yy = (cx - 79.75) * tb.k[y], q = yy - (L[0][2] + L[1][2] * d);
        e += q * q;
      }
      r.rms = (float)sqrt(e / n);
    }
  }
  // 모서리: 아래에서 올라오며 보통 폭 줄로 선 가운데 · 기울기(칸/줄)를 이어 가다가 막대 줄에서 양옆으로 뻗은 길이를 잼
  {
    int lastY = -1, nNorm = 0, b0 = -1, b1 = -1, above = 0, contN = 0;
    float lastC = 0, slope = 0, L = 0, R = 0, lcBar = 0;
    bool hitL = false, hitR = false;
    for (int y = SH - 1; y >= 0; y--) {
      if (r.ra[y] == 255 || tb.d[y] <= 0) continue;
      float w = (r.rb[y] - r.ra[y] + 1) * tb.k[y], c = (r.ra[y] + r.rb[y]) * 0.5f;
      bool eL = r.ra[y] <= 1, eR = r.rb[y] >= SW - 2;
      if (w < 0.5f * tw) continue;   // 테이프보다 한참 좁은 조각(얼룩 · 잡음)은 선 가운데를 끌지 않게
      float lc = lastY >= 0 ? lastC + slope * (lastY - y) : c;
      float l = (lc - r.ra[y]) * tb.k[y], rr = (r.rb[y] - lc) * tb.k[y];
      bool clipL = nNorm >= 3 && eL && l > CORNER_CLIP * tw;
      bool clipR = nNorm >= 3 && eR && rr > CORNER_CLIP * tw;
      if (w <= CORNER_W * tw && !clipL && !clipR) {
        if (b0 >= 0) {   // 막대 위 보통 줄: 비스듬한 L자 윗변(2~3줄)은 넘기고, 4줄 이상 선 가운데로 이어져야 십자·ㅏ자
          if (fabsf(c - lc) * tb.k[y] < 0.7f * tw) contN++;
          if (++above >= 6) break;
          continue;
        }
        if (!eL && !eR) {
          if (lastY >= 0 && lastY - y <= 4) slope = 0.7f * slope + 0.3f * (c - lastC) / (lastY - y);
          lastC = c; lastY = y; nNorm++;
        }
        continue;
      }
      if (nNorm < 3) break;   // 막대 아래로 따라온 선이 없음 (막대 위에 서 있거나 가로지르는 선만)
      if (b0 < 0) { b0 = y; lcBar = lc; }
      b1 = y; above = contN = 0;
      if (l > L) { L = l; r.cxl = r.ra[y]; }
      if (rr > R) { R = rr; r.cxr = r.rb[y]; }
      if (clipL) hitL = true;
      if (clipR) hitR = true;
    }
    bool lf = L > CORNER_EXT * tw || hitL, rt = R > CORNER_EXT * tw || hitR;
    if (b0 >= 0 && b0 - b1 + 1 >= CORNER_ROWS && (lf || rt)) {
      r.corner = lf && rt ? 2 : lf ? -1 : 1;
      r.cornerL = r.corner != 2 && contN < 4 && b1 >= CORNER_TOP_ROWS;
      r.cornerD = tb.d[b0];
      r.cy0 = b0; r.cy1 = b1; r.cx = (uint8_t)(lcBar < 0 ? 0 : lcBar > SW - 1 ? SW - 1 : lcBar);
      if (!lf) r.cxl = 255;
      if (!rt) r.cxr = 255;
    } else r.cxl = r.cxr = 255;
  }
  // 가지 (따로 떨어진 띠): 따라가는 띠와 겹치지 않고 화면 옆 끝에 닿는 넓은 띠 (마커 종이가 사이를 가를 때)
  for (int y = 0; y < SH; y++) {
    if (tb.d[y] <= 0) continue;
    for (int i = 0; i < nr[y]; i++) {
      const Run &q = runs[y][i];
      if (r.ra[y] != 255 && q.b + 1 >= r.ra[y] && q.a <= r.rb[y] + 1) continue;
      if (q.b - q.a + 1 < BRANCH_MIN_W) continue;
      if (q.a <= 1) { left++; if (!nearL || tb.d[y] < nearL) nearL = tb.d[y]; }
      else if (q.b >= SW - 2) { right++; if (!nearR || tb.d[y] < nearR) nearR = tb.d[y]; }
    }
  }
  int m = left > right ? left : right;
  if (m >= BRANCH_MIN_ROWS) {
    r.branch = left > right ? -1 : 1;
    r.branchD = left > right ? nearL : nearR;
    r.branchRows = m > 255 ? 255 : m;
  }
  // 왼쪽 · 오른쪽 따로: 한쪽 끝 줄 + 양 끝 줄
  int nl = left + both, nrr = right + both;
  float dl = nearL && (!nearB || nearL < nearB) ? nearL : nearB, dr = nearR && (!nearB || nearR < nearB) ? nearR : nearB;
  r.brLRows = nl > 255 ? 255 : nl; r.brRRows = nrr > 255 ? 255 : nrr;
  if (nl >= BRANCH_MIN_ROWS) { r.brL = true; r.brLD = dl; }
  if (nrr >= BRANCH_MIN_ROWS) { r.brR = true; r.brRD = dr; }
}

// I2C 레지스터 0xB2 16바이트 (작은 바이트 먼저). 첫 바이트는 0xB2: 보드가 한 칸 밀림(#40)을 알아챔
//  0 0xB2 | 1 flags(1 seen · 2 fit · 4 flat · 8 가지 왼쪽 · 16 가지 오른쪽) | 2 줄 수 | 3 맨 아래 x(255 없음)
//  4-5 a 0.01 cm | 6-7 phi 0.1° | 8-9 kappa 0.0001/cm | 10 topD 0.25 cm | 11 branchD 0.25 cm | 12 가지 줄 수
//  13 botD 0.25 cm (따라간 띠의 가장 가까운 앞 거리. 먼 곳에만 보이면 비켜남 a는 멀리서 늘린 값이라 믿지 않음) | 14 장 번호(아래 바이트)
//  15 모서리 cornerD 0.25 cm. flags 32 모서리 왼쪽 · 64 모서리 오른쪽(둘 다면 T · 십자) · 128 L자 확정
static const uint8_t REG = 0xB2, MAGIC = 0xB2, LEN = 16;

static inline int16_t clip16(float v) { return v > 32767 ? 32767 : v < -32768 ? -32768 : (int16_t)lroundf(v); }
static inline uint8_t clip8(float v) { return v > 255 ? 255 : v < 0 ? 0 : (uint8_t)lroundf(v); }

// I2C 레지스터 0xB3 8바이트: 0xB2와 같은 장의 왼쪽 · 오른쪽 가지 (Result brL · brR)
//  0 0xB3 | 1 flags(1 왼쪽 가지 · 2 오른쪽 가지) | 2 왼쪽 가지 거리 0.25 cm | 3 오른쪽 가지 거리 0.25 cm
//  4 왼쪽 가지 줄 수 | 5 오른쪽 가지 줄 수 | 6 장 번호(아래 바이트, 0xB2 14와 같음) | 7 0
static const uint8_t REG3 = 0xB3, MAGIC3 = 0xB3, LEN3 = 8;

static inline void pack3(const Result &r, uint16_t seq, uint8_t out[LEN3]) {
  out[0] = MAGIC3;
  out[1] = (r.brL ? 1 : 0) | (r.brR ? 2 : 0);
  out[2] = r.brL ? clip8(r.brLD * 4) : 0;
  out[3] = r.brR ? clip8(r.brRD * 4) : 0;
  out[4] = r.brLRows; out[5] = r.brRRows;
  out[6] = seq & 0xFF; out[7] = 0;
}

static inline void pack(const Result &r, uint16_t seq, uint8_t out[LEN]) {
  int16_t a = clip16(r.a * 100), p = clip16(r.phi * 10), k = clip16(r.kappa * 10000);
  out[0] = MAGIC;
  out[1] = (r.seen ? 1 : 0) | (r.fit ? 2 : 0) | (r.flat ? 4 : 0) | (r.branch < 0 ? 8 : 0) | (r.branch > 0 ? 16 : 0)
           | (r.corner == -1 || r.corner == 2 ? 32 : 0) | (r.corner == 1 || r.corner == 2 ? 64 : 0) | (r.cornerL ? 128 : 0);
  out[2] = r.rows;
  out[3] = r.bottomX;
  out[4] = a & 0xFF; out[5] = (a >> 8) & 0xFF;
  out[6] = p & 0xFF; out[7] = (p >> 8) & 0xFF;
  out[8] = k & 0xFF; out[9] = (k >> 8) & 0xFF;
  out[10] = clip8(r.topD * 4);
  out[11] = clip8(r.branchD * 4);
  out[12] = r.branchRows;
  out[13] = clip8(r.botD * 4);
  out[14] = seq & 0xFF; out[15] = clip8(r.cornerD * 4);
}

}  // namespace rowscan
