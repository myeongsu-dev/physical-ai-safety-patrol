// patrol_cam/aruco_lite.h 셀프 체크 (PC에서):
//   g++ -O2 -o aruco_lite_test firmware/vision/aruco_lite_test.cpp && ./aruco_lite_test [회색파일.gray ...]
// 인자 없으면 합성 마커 50개 x 회전 4개 x 크기·자리 2가지를 바닥 카메라처럼 납작하게 그려 모두 맞는 id로 읽히는지 본다.
// 인자로 320x240 회색 원본(.gray)을 주면 장마다 찾은 마커를 찍는다 (실제 화면 대조용).
#include <cstdio>
#include <cstdlib>
#include <vector>
#include "patrol_cam/aruco_lite.h"

static const int W = 320, H = 240;

// 단위 정사각형 → 사각형 변환의 역으로 화면 칸마다 마커 좌표를 구해 그림 (4x4 부분 샘플로 가장자리 흐림)
static void render(std::vector<uint8_t> &img, const float q[4][2], uint16_t bits, int rot) {
  for (int k = 0; k < rot; k++) bits = aruco::rot90(bits);
  aruco::Homo Hm = aruco::squareToQuad(q);
  // 역행렬 (3x3: [a b c; d e f; g h 1])
  double m[9] = {Hm.a, Hm.b, Hm.c, Hm.d, Hm.e, Hm.f, Hm.g, Hm.h, 1};
  double inv[9];
  double det = m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]);
  inv[0] = (m[4] * m[8] - m[5] * m[7]) / det; inv[1] = (m[2] * m[7] - m[1] * m[8]) / det; inv[2] = (m[1] * m[5] - m[2] * m[4]) / det;
  inv[3] = (m[5] * m[6] - m[3] * m[8]) / det; inv[4] = (m[0] * m[8] - m[2] * m[6]) / det; inv[5] = (m[2] * m[3] - m[0] * m[5]) / det;
  inv[6] = (m[3] * m[7] - m[4] * m[6]) / det; inv[7] = (m[1] * m[6] - m[0] * m[7]) / det; inv[8] = (m[0] * m[4] - m[1] * m[3]) / det;
  for (int y = 0; y < H; y++)
    for (int x = 0; x < W; x++) {
      int dark = 0, in = 0;
      for (int sy = 0; sy < 4; sy++)
        for (int sx = 0; sx < 4; sx++) {
          double px = x + (sx + 0.5) / 4, py = y + (sy + 0.5) / 4;
          double z = inv[6] * px + inv[7] * py + inv[8];
          double u = (inv[0] * px + inv[1] * py + inv[2]) / z, v = (inv[3] * px + inv[4] * py + inv[5]) / z;
          // 마커 바깥에 흰 여백 0.3 (인쇄한 마커와 같음)
          if (u < -0.3 || v < -0.3 || u >= 1.3 || v >= 1.3) continue;
          in++;
          int c = (int)(u * 6), r = (int)(v * 6);
          bool black = true;
          if (u >= 0 && v >= 0 && u < 1 && v < 1) {
            if (r >= 1 && r <= 4 && c >= 1 && c <= 4) black = !(bits & (1 << (15 - ((r - 1) * 4 + (c - 1)))));
          } else black = false;
          dark += black;
        }
      if (in) img[y * W + x] = (uint8_t)((dark * 40 + (16 - dark) * 225) / 16 * in / 16 + img[y * W + x] * (16 - in) / 16);
    }
}

static int check(const std::vector<uint8_t> &img, int want) {
  static std::vector<uint8_t> buf(aruco::workBytes(W, H));
  aruco::Work wk{W, H, (uint32_t *)buf.data(), buf.data() + (W + 1) * (H + 1) * 4, nullptr};
  static std::vector<int32_t> st(W * H);
  wk.stack = st.data();
  aruco::Marker m[4];
  int n = aruco::detect(img.data(), wk, 40, m, 4);
  if (want < 0) return n == 0;
  return n == 1 && m[0].id == want;
}

int main(int argc, char **argv) {
  if (argc > 1) {
    std::vector<uint8_t> img(W * H);
    for (int i = 1; i < argc; i++) {
      FILE *f = fopen(argv[i], "rb");
      if (!f || fread(img.data(), 1, W * H, f) != (size_t)(W * H)) { printf("%s: 못 읽음\n", argv[i]); if (f) fclose(f); continue; }
      fclose(f);
      static std::vector<uint8_t> buf(aruco::workBytes(W, H));
      static std::vector<int32_t> st(W * H);
      aruco::Work wk{W, H, (uint32_t *)buf.data(), buf.data() + (W + 1) * (H + 1) * 4, st.data()};
      aruco::Marker m[8];
      int n = aruco::detect(img.data(), wk, 40, m, 8);
      printf("%s:", argv[i]);
      for (int k = 0; k < n; k++) printf(" id%d(%.0f,%.0f side %.0f)", m[k].id, m[k].cx, m[k].cy, m[k].side);
      printf("\n");
    }
    return 0;
  }
  // 바닥 카메라에서 본 모양 (15mm 가운데 구역 실측 비슷: 가로 약 70, 세로 약 27 / 아래 구역 크게)
  const float shapes[2][4][2] = {{{100, 95}, {170, 95}, {175, 122}, {95, 122}}, {{110, 160}, {205, 158}, {212, 215}, {104, 217}}};
  int ok = 0, total = 0;
  for (int s = 0; s < 2; s++)
    for (int id = 0; id < 50; id++)
      for (int r = 0; r < 4; r++) {
        std::vector<uint8_t> img(W * H, 225);
        render(img, shapes[s], aruco::DICT[id], r);
        int good = check(img, id);
        ok += good; total++;
        if (!good) printf("틀림: 모양 %d id %d 회전 %d\n", s, id, r);
      }
  // 마커 없는 화면: 검은 테이프 띠만
  std::vector<uint8_t> tape(W * H, 225);
  for (int y = 170; y < H; y++)
    for (int x = 90; x < 220; x++) tape[y * W + x] = 30;
  int noFalse = check(tape, -1);
  printf("합성 마커 %d/%d 맞음, 테이프만 있는 화면 오검출 %s\n", ok, total, noFalse ? "없음" : "있음");
  return ok == total && noFalse ? 0 : 1;
}
