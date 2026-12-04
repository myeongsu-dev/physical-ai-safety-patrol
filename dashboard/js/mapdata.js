// 미션맵 마커와 순찰 순서. server/map_config.py에서 옮겨 왔다.
// map_config.py가 바뀌면 여기도 같이 고친다 (selfcheck.mjs가 두 파일을 비교한다).
//
// 마커 1~15 (11/27 회의, 16은 12/03에 뺌. 15가 충전 고리 입구). 값은 서버 담당이 새 맵 기준으로 준비한 것을 받아 대시보드가 먼저 넣었다.
// 서버 map_config.py가 이 값에 맞춰 올라온다.

// xy: 새 맵 SVG(map.js MARKER_POS)의 마커 중심 좌표
export const MARKERS = {
  1: [340, 160],
  2: [773, 160],
  3: [1220, 160],
  4: [1650, 160],
  5: [340, 553],
  6: [773, 553],
  7: [1000, 553],
  8: [1220, 553],
  9: [1650, 553],
  10: [340, 890],
  11: [670, 890],
  12: [1000, 890],
  13: [1325, 890],
  14: [1650, 890],
  15: [1000, 1185],
};

// 도크 출입구: 벽 바로 밖, 줄기(12)가 충전 고리(마커 없음) 북쪽 변과 만나는 곳. 로봇은 고리 위에 줄지어 선다
export const DOCK_MARKER = 15;

// entry: 충전 스테이션에서 나가며 지나는 마커, loop: 반복하는 고리, back: 복귀 지점에서 충전 스테이션까지 지나는 마커
// A: 15 → 12 11 10 5 1 2 3 4 9 14 13 반복, 12번 서쪽에서 충전 복귀
// B: 15 12 → 7 6 5 1 2 6 7 8 3 4 9 8 반복, 7번 서쪽에서 충전 복귀
export const ROUTES = {
  A: {
    entry: [15],
    loop: [12, 11, 10, 5, 1, 2, 3, 4, 9, 14, 13],
    back: [15],
  },
  B: {
    entry: [15, 12],
    loop: [7, 6, 5, 1, 2, 6, 7, 8, 3, 4, 9, 8],
    back: [12, 15],
  },
};

export const BATTERY_RETURN = 35;

// 충전 복귀 지점: 이 마커에서 back 순서로 충전 스테이션에 간다 (map_config.RETURN_POINT의 marker, 둘 다 서쪽으로 지날 때)
export const RETURN_POINT = { A: 12, B: 7 };

// 대피 출구 마커: 5번(비상구 1 옆), 9번(비상구 2 옆). 가짜 서버가 대피 경로를 셀 때만 쓴다.
// 화면은 서버가 보낸 evac 메시지의 exits를 그린다. 서버 map_config.EXITS도 [5, 9]
export const EXITS = [5, 9];

// 마커 → 이웃 마커. ROUTES의 entry → loop 첫 마커, loop 한 바퀴, 복귀 지점 → back (양방향)
export function evacEdges() {
  const nb = {};
  for (const m of Object.keys(MARKERS)) nb[m] = new Set();
  const link = (seq) => {
    for (let i = 0; i + 1 < seq.length; i++) {
      if (seq[i] === seq[i + 1]) continue;
      nb[seq[i]].add(seq[i + 1]);
      nb[seq[i + 1]].add(seq[i]);
    }
  };
  for (const [role, r] of Object.entries(ROUTES)) {
    link([...r.entry, r.loop[0]]);
    link([...r.loop, r.loop[0]]);
    link([RETURN_POINT[role], ...r.back]);
  }
  return nb;
}

// 마커 a에서 b로 가는 지도 방향 (위쪽이 N)
export function compass(a, b) {
  const [x1, y1] = MARKERS[a], [x2, y2] = MARKERS[b];
  const dx = x2 - x1, dy = y2 - y1;
  if (Math.abs(dx) >= Math.abs(dy)) return dx > 0 ? "E" : "W";
  return dy > 0 ? "S" : "N";
}

// 불꽃 경보 자리 (server/api.py flame_at과 같음). 카메라는 앞을 보니, 로봇이 가던 방향(heading)을 알면
// 지난 마커와 그 방향 다음 마커 사이 길 [마커, 다음], 모르면 마커 하나
export function flameWhere(marker, heading) {
  if (!(marker in MARKERS)) return null;
  const ahead = [...evacEdges()[marker]].filter((n) => compass(marker, n) === heading);
  return ahead.length ? [marker, ahead[0]] : marker;
}
