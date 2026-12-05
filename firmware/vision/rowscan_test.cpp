// patrol_cam/rowscan.h 셀프 체크 (PC에서):
//   g++ -O2 -o rowscan_test firmware/vision/rowscan_test.cpp && ./rowscan_test [장들.gray160 ...]
// 인자 없으면 카메라 기하로 바닥 테이프를 그려(곧은 선 · 비스듬한 선 · 곡선 · 가지 · 가로지르는 선) 맞는 값이 나오는지 본다.
// 인자로 160x120 밝기 장을 이어 붙인 파일을 주면 장마다 결과를 CSV로 찍는다 (녹화 대조용).
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <vector>
#include "patrol_cam/rowscan.h"

using namespace rowscan;
static int fails = 0;

#define CHECK(c, ...) do { if (!(c)) { fails++; printf("실패 %s:%d ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

// 바닥 (d, y)가 테이프 위인지 정하는 함수로 160x120 화면을 그림 (한 칸을 4x4로 나눠 가장자리 흐림)
static std::vector<uint8_t> render(const Geom &g, std::function<bool(double, double)> onTape) {
  std::vector<uint8_t> img(SW * SH);
  const double rad = 3.14159265 / 180;
  for (int y = 0; y < SH; y++)
    for (int x = 0; x < SW; x++) {
      int dark = 0;
      for (int sy = 0; sy < 4; sy++)
        for (int sx = 0; sx < 4; sx++) {
          double v = 2 * y + (sy + 0.5) / 2, u = 2 * x + (sx + 0.5) / 2;
          double dep = g.pitch * rad + atan((v - 120) / g.f);
          if (dep < 1 * rad) continue;
          double D = g.camH / tan(dep), Z = D * cos(g.pitch * rad) + g.camH * sin(g.pitch * rad);
          if (onTape(D + g.back, (u - 160) * Z / g.f)) dark++;
        }
      img[y * SW + x] = (uint8_t)(220 - dark * 180 / 16);
    }
  return img;
}

static Result run(const Geom &g, const std::vector<uint8_t> &img, State *s = nullptr) {
  static Table tb;
  makeTable(g, tb);
  State local;
  Result r;
  scan(img.data(), tb, s ? *s : local, r);
  return r;
}

static void selftest() {
  Geom g;
  const double TAPE = 1.0;  // 테이프 폭 2 cm의 반
  // 곧은 선: 비켜남 · 방향을 그대로 읽음
  for (double off : {-1.5, 0.0, 0.8, 2.0})
    for (double deg : {-25.0, -8.0, 0.0, 5.0, 20.0}) {
      double t = tan(deg * 3.14159265 / 180);
      Result r = run(g, render(g, [&](double d, double y) { return fabs(y - (off + t * (d - D0))) * cos(deg * 3.14159265 / 180) < TAPE; }));
      CHECK(r.fit && fabs(r.a - off) < 0.25 && fabs(r.phi - deg) < 2.0 && !r.flat && r.branch == 0 && r.corner == 0,
            "곧은 선 off %.1f deg %.0f → fit %d a %.2f phi %.1f flat %d branch %d corner %d", off, deg, r.fit, r.a, r.phi, r.flat, r.branch, r.corner);
    }
  // 곡선 (반지름 30 cm, 왼쪽으로 휨): 곡률 부호 · 크기
  for (double R : {30.0, -30.0}) {
    Result r = run(g, render(g, [&](double d, double y) {
      double cx = -R, cy = D0;  // 원의 중심 (y = -R), 아래 칸 거리에서 선이 몸 가운데
      return fabs(hypot(y - cx, d - cy) - fabs(R)) < TAPE && (R > 0 ? y > cx : y < cx);
    }));
    CHECK(r.fit && r.kappa * (R > 0 ? -1 : 1) > 0.015 && fabs(r.a) < 0.4 && r.corner == 0,
          "곡선 R %.0f → fit %d kappa %.4f a %.2f phi %.1f", R, r.fit, r.kappa, r.a, r.phi);
  }
  // 아주 급한 곡선 (반지름 8 cm U자 꼭대기): 선이 가로로 누워도 맞춤이 끊기지 않고 휘는 쪽(왼쪽)으로 나옴
  {
    Result r = run(g, render(g, [&](double d, double y) {
      double R = 8, cx = -R + 0.5, cy = 26;                 // 중심이 왼쪽 앞, 몸 쪽 아래에서 올라온 선이 왼쪽으로 돌아 나감
      if (d < cy) return fabs(y - 0.5) < TAPE;
      return fabs(hypot(y - cx, d - cy) - R) < TAPE && d >= cy;
    }));
    double yt = r.a + tan(r.phi * 3.14159265 / 180) * (r.topD - D0);   // 보드가 찾는 쪽을 정하는 먼 끝 옆 위치
    CHECK(r.fit && yt < -0.3 && !r.flat, "급한 U자 → fit %d phi %.1f a %.2f top %.1f yt %.2f rows %d flat %d", r.fit, r.phi, r.a, r.topD, yt, r.rows, r.flat);
  }
  // 가지: 곧은 선 + 앞 28 cm에서 오른쪽(또는 왼쪽)으로 뻗은 선
  for (int side : {1, -1}) {
    Result r = run(g, render(g, [&](double d, double y) {
      return fabs(y) < TAPE || (fabs(d - 26) < TAPE && y * side > 0);
    }));
    CHECK(r.branch == side && r.branchD > 22 && r.branchD < 30 && r.fit && fabs(r.phi) < 3,
          "가지 %d → branch %d d %.1f rows %d phi %.1f", side, r.branch, r.branchD, r.branchRows, r.phi);
  }
  // 모서리: 곧은 선이 앞 D cm에서 왼쪽(오른쪽)으로 꺾임 (L자). 막대 위가 충분히 보이면 L자 확정
  for (int side : {1, -1})
    for (double D : {22.0, 26.0}) {
      Result r = run(g, render(g, [&](double d, double y) {
        return (fabs(y) < TAPE && d < D + TAPE) || (fabs(d - D) < TAPE && y * side > -TAPE);
      }));
      CHECK(r.corner == side && r.cornerL && fabs(r.cornerD - (D - TAPE)) < 2.0 && r.fit && fabs(r.phi) < 4,
            "L자 %d D %.0f → corner %d L %d cornerD %.1f rows %d phi %.1f", side, D, r.corner, r.cornerL, r.cornerD, r.rows, r.phi);
    }
  // 십자 · T자: 양쪽 (선이 이어지면 L자 아님)
  for (bool through : {true, false}) {
    Result r = run(g, render(g, [&](double d, double y) {
      return (fabs(y) < TAPE && (through || d < 24 + TAPE)) || fabs(d - 24) < TAPE;
    }));
    CHECK(r.corner == 2 && !r.cornerL, "%s → corner %d L %d", through ? "십자" : "T자", r.corner, r.cornerL);
  }
  // 막대 위로 선이 이어지는 한쪽 갈림(ㅏ자): L자 아님
  {
    Result r = run(g, render(g, [&](double d, double y) { return fabs(y) < TAPE || (fabs(d - 24) < TAPE && y < 0); }));
    CHECK(r.corner == -1 && !r.cornerL, "ㅓ자 → corner %d L %d", r.corner, r.cornerL);
  }
  // 곧은 선 · 곡선에는 모서리 없음
  {
    Result r = run(g, render(g, [&](double, double y) { return fabs(y) < TAPE; }));
    CHECK(r.corner == 0, "곧은 선 → corner %d", r.corner);
    CHECK(!r.brL && !r.brR, "곧은 선 → brL %d brR %d", r.brL, r.brR);
  }
  // 왼쪽 · 오른쪽 가지 따로 (0xB3): T자 · 십자 막대는 화면 양 끝에 다 닿아 branch에는 안 잡히지만 brL · brR에는 둘 다
  for (bool through : {true, false}) {
    Result r = run(g, render(g, [&](double d, double y) {
      return (fabs(y) < TAPE && (through || d < 24 + TAPE)) || fabs(d - 24) < TAPE;
    }));
    CHECK(r.brL && r.brR && fabs(r.brLD - (24 - TAPE)) < 2.0 && fabs(r.brRD - (24 - TAPE)) < 2.0,
          "%s 가지 → brL %d %.1f (%d줄) brR %d %.1f (%d줄) branch %d", through ? "십자" : "T자",
          r.brL, r.brLD, r.brLRows, r.brR, r.brRD, r.brRRows, r.branch);
    uint8_t b[LEN3];
    pack3(r, 7, b);
    CHECK(b[0] == MAGIC3 && b[1] == 3 && b[2] == clip8(r.brLD * 4) && b[3] == clip8(r.brRD * 4) && b[6] == 7,
          "0xB3 묶기 %d %d %d %d", b[0], b[1], b[2], b[3]);
  }
  // 한쪽 가지(ㅓ자 · ㅏ자 · 옆 가지)는 그쪽만, branch와 같은 쪽
  for (int side : {1, -1}) {
    Result r = run(g, render(g, [&](double d, double y) { return fabs(y) < TAPE || (fabs(d - 24) < TAPE && y * side > 0); }));
    CHECK((side < 0 ? r.brL && !r.brR : r.brR && !r.brL) && r.branch == side,
          "한쪽 가지 %d → brL %d brR %d branch %d", side, r.brL, r.brR, r.branch);
  }
  // 가로지르는 선만 보이면(아래로 따라온 선 없음) 가지 아님
  {
    Result r = run(g, render(g, [&](double d, double) { return fabs(d - 20) < TAPE; }));
    CHECK(!r.brL && !r.brR, "가로지르는 선만 → brL %d brR %d", r.brL, r.brR);
  }
  // 가로지르는 선만 (앞 20 cm): flat
  {
    Result r = run(g, render(g, [&](double d, double) { return fabs(d - 20) < TAPE; }));
    CHECK(r.seen && r.flat, "가로지르는 선 → seen %d flat %d rows %d", r.seen, r.flat, r.rows);
  }
  // 먼 곳에만 보이는 선: 가장 가까운 앞 거리가 큼 (보드가 따라가지 않게)
  {
    Result r = run(g, render(g, [&](double d, double y) { return d > 26 && fabs(y - 3 - (d - 26)) < TAPE; }));
    CHECK(r.botD > 24, "먼 선 → botD %.1f fit %d", r.botD, r.fit);
    Result q = run(g, render(g, [&](double, double y) { return fabs(y) < TAPE; }));
    CHECK(q.botD < 17.5, "가까운 선 → botD %.1f", q.botD);
  }
  // 빈 바닥: 아무것도 없음
  {
    Result r = run(g, render(g, [&](double, double) { return false; }));
    CHECK(!r.seen && !r.fit && r.branch == 0, "빈 바닥 → seen %d", r.seen);
  }
  // 지난 장 위치에서 먼 다른 선은 맨 아래에서 잡지 않음 (옆 줄로 넘어가지 않게)
  {
    State s;
    run(g, render(g, [&](double, double y) { return fabs(y) < TAPE; }), &s);
    Result r = run(g, render(g, [&](double, double y) { return fabs(y - 6) < TAPE; }), &s);
    CHECK(!r.seen, "옆 줄 → seen %d bottomX %d", r.seen, r.bottomX);
  }
  // 돌고 난 뒤 다시 잡기: 선을 KEEP_FRAMES장 넘게 놓치면 옛 자리 기억을 버리고 화면 다른 자리의 선을 바로 잡음 (예전 15장이면 0.5초 못 잡음)
  {
    State s;
    std::vector<uint8_t> empty = render(g, [&](double, double) { return false; });
    run(g, render(g, [&](double, double y) { return fabs(y) < TAPE; }), &s);
    for (int i = 0; i < 4; i++) run(g, empty, &s);   // 약 0.13초
    Result r = run(g, render(g, [&](double, double y) { return fabs(y - 1.5) < TAPE; }), &s);   // 맨 아래 줄에서 약 55칸 오른쪽 (JUMP_MAX 밖)
    CHECK(r.seen && r.bottomX > 115, "돈 뒤 다시 잡기 → seen %d bottomX %d", r.seen, r.bottomX);
    State s2;   // 한두 장 깜빡임은 옛 자리를 지킴
    run(g, render(g, [&](double, double y) { return fabs(y) < TAPE; }), &s2);
    run(g, empty, &s2);
    Result q = run(g, render(g, [&](double, double y) { return fabs(y - 1.5) < TAPE; }), &s2);
    CHECK(!q.seen, "한 장 깜빡임 뒤 옆 줄 → seen %d", q.seen);
  }
  // 묶기: 첫 바이트, 부호 있는 값
  {
    Result r; r.seen = r.fit = true; r.a = -1.23f; r.phi = -45.6f; r.kappa = 0.0321f; r.topD = 30.5f; r.botD = 16.75f; r.branch = 1;
    uint8_t b[LEN];
    pack(r, 513, b);
    int16_t a = (int16_t)(b[4] | b[5] << 8), p = (int16_t)(b[6] | b[7] << 8), k = (int16_t)(b[8] | b[9] << 8);
    CHECK(b[0] == MAGIC && b[1] == (1 | 2 | 16) && a == -123 && p == -456 && k == 321 && b[10] == 122 && b[13] == 67 && b[14] == 1 && b[15] == 0,
          "묶기 %d %d %d %d %d", b[1], a, p, k, b[10]);
  }
}

int main(int argc, char **argv) {
  if (argc < 2) {
    selftest();
    printf(fails ? "rowscan selftest 실패 %d\n" : "rowscan selftest ok\n", fails);
    return fails ? 1 : 0;
  }
  Geom g;
  Table tb;
  makeTable(g, tb);
  printf("file,frame,seen,fit,rows,bottomX,a,phi,kappa,rms,topD,botD,flat,branch,branchD,branchRows,corner,cornerL,cornerD\n");
  for (int i = 1; i < argc; i++) {
    FILE *f = fopen(argv[i], "rb");
    if (!f) { printf("못 엶 %s\n", argv[i]); return 1; }
    std::vector<uint8_t> img(SW * SH);
    State s;
    int n = 0;
    while (fread(img.data(), 1, img.size(), f) == img.size()) {
      Result r;
      scan(img.data(), tb, s, r);
      printf("%s,%d,%d,%d,%d,%d,%.2f,%.1f,%.4f,%.2f,%.1f,%.1f,%d,%d,%.1f,%d,%d,%d,%.1f\n", argv[i], n++, r.seen, r.fit, r.rows, r.bottomX,
             r.a, r.phi, r.kappa, r.rms, r.topD, r.botD, r.flat, r.branch, r.branchD, r.branchRows, r.corner, r.cornerL, r.cornerD);
    }
    fclose(f);
  }
  return 0;
}
