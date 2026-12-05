// 미션맵 지도 (바탕만). 대시보드 계획 페이지의 관제 지도를 옮긴 것.
// 배치는 미션맵 약도 그대로, 코너는 직각, QR 대신 마커 번호.
// 좌표는 약도 이미지를 옮긴 값(2000 x 1600 기준, 맵 v5). 마커 1~15의 좌표는 mapdata.js · server/map_config.py의 xy와 같다
// (selfcheck.mjs가 비교한다).
//
// 바탕(baseMap)에는 경보 위치, 로봇 위치, 대피 화살표를 그리지 않는다. 받은 데이터로 위에 얹는 층은 아래 fireLayer · guideLayer · robotLayer.

const C = {
  bg: "#08111f", floor: "#0b1729", grid: "#13233a", wall: "#9fb2c8",
  rack: "#11213a", rackLine: "#34506f", fg: "#dbe7f5", muted: "#8aa0b9",
  green: "#3ee07a", blue: "#2aa6ff", yellow: "#f5c542", one: "#dfe9f5",
  cyan: "#3ee0ff", off: "#8aa0b9", orange: "#ff9f1a",
};

export const VIEWBOX = "40 40 1920 1560";

// 순찰 통로 (x1, y1, x2, y2)
export const SEGMENTS = [
  [340, 160, 1650, 160], [1650, 160, 1650, 890], [1650, 890, 340, 890], [340, 890, 340, 160],
  [340, 553, 1650, 553], [773, 160, 773, 553], [1220, 160, 1220, 553], [1000, 553, 1000, 1185],
];

// 마커 번호 위치
// 마커 1~15 배치 (11/27 회의). 위 줄 1~4, 가운데 줄 5~9 (7은 가운데 갈림길),
// 아래 줄 10~14 (12는 가운데 갈림길), 15는 벽 바로 밖 충전 고리 북쪽 변 입구 (맵 v5. 고리에는 마커 없음)
export const MARKER_POS = {
  1: [340, 160], 2: [773, 160], 3: [1220, 160], 4: [1650, 160],
  5: [340, 553], 6: [773, 553], 7: [1000, 553], 8: [1220, 553], 9: [1650, 553],
  10: [340, 890], 11: [670, 890], 12: [1000, 890], 13: [1325, 890], 14: [1650, 890],
  15: [1000, 1185],
};

// 구역 (랙이 있는 칸)
export const ZONES = {
  A1: { x: 420, y: 237, w: 290, h: 218 },
  A2: { x: 852, y: 237, w: 291, h: 218 },
  A3: { x: 1285, y: 237, w: 291, h: 218 },
  B1: { x: 420, y: 670, w: 506, h: 145 },
  B2: { x: 1068, y: 670, w: 508, h: 145 },
};

const DEFS =
  "<defs>" +
  '<filter id="map-glow" filterUnits="userSpaceOnUse" x="0" y="0" width="2000" height="1600"><feGaussianBlur stdDeviation="5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>' +
  // 대피 길 둘레의 옅은 초록 번짐 (가로 · 세로 직선은 높이가 0이라 지도 전체 좌표로 잡는다)
  '<filter id="map-guide-glow" filterUnits="userSpaceOnUse" x="0" y="0" width="2000" height="1600">' +
  '<feMorphology in="SourceAlpha" operator="dilate" radius="6" result="d"/><feGaussianBlur in="d" stdDeviation="6" result="b"/>' +
  `<feFlood flood-color="${C.green}" flood-opacity="0.45"/><feComposite in2="b" operator="in" result="g"/>` +
  '<feMerge><feMergeNode in="g"/><feMergeNode in="SourceGraphic"/></feMerge></filter>' +
  `<pattern id="map-grid" width="50" height="50" patternUnits="userSpaceOnUse"><path d="M50,0 H0 V50" fill="none" stroke="${C.grid}" stroke-width="2"/></pattern>` +
  '<pattern id="map-exit" width="18" height="18" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="18" height="18" fill="#0f3a24"/><line x1="0" y1="0" x2="0" y2="18" stroke="#1f7a45" stroke-width="6"/></pattern>' +
  `<pattern id="map-stripe" width="24" height="24" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="24" height="24" fill="#111"/><rect width="12" height="24" fill="${C.yellow}"/></pattern>` +
  "</defs>";

function line(s, attr) {
  return `<line x1="${s[0]}" y1="${s[1]}" x2="${s[2]}" y2="${s[3]}" ${attr}/>`;
}

function pill(x, y, text, size = 24) {
  const w = Math.round(text.length * size * 0.82 + 30), h = size + 20;
  return `<rect x="${x - w / 2}" y="${y - h / 2}" width="${w}" height="${h}" rx="${h / 2}" fill="#0d1a2c" stroke="${C.wall}" stroke-width="2.5"/>` +
    `<text x="${x}" y="${y + size * 0.36}" font-size="${size}" font-weight="700" text-anchor="middle" fill="${C.fg}">${text}</text>`;
}

function bolt(x, y) {
  return `<path transform="translate(${x},${y})" d="M4,-22 L-12,4 H0 L-4,22 L12,-4 H0Z" fill="${C.yellow}"/>`;
}

// 충전 스테이션 노란 구역과 네모 고리 (맵 v5 그림과 같은 값)
const DOCK_AREA = { x: 705, y: 1150, w: 650, h: 435 };
const DOCK_RING = { x1: 770, y1: 1185, x2: 1290, y2: 1545 };
// 고리 진행 방향 (시계 반대): 북쪽 변 서쪽, 서쪽 변 남쪽, 남쪽 변 동쪽(줄 자리 사이), 동쪽 변 북쪽
// 남쪽 변 화살표는 줄 자리(DOCK_SLOTS) 사이 빈칸에 둔다 (줄이 차도 이름표에 안 가림)
const DOCK_ARROWS = [
  [885, 1185, "W"], [1160, 1185, "W"], [770, 1365, "S"],
  [915, 1545, "E"], [1065, 1545, "E"], [1215, 1545, "E"], [1290, 1340, "N"],
];
function ringArrow(x, y, dir) {
  const a = { E: 0, S: 90, W: 180, N: -90 }[dir];
  return `<path transform="translate(${x},${y}) rotate(${a})" d="M-10,-14 L10,0 L-10,14" fill="none" stroke="${C.muted}" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>`;
}

// 지도 바탕 SVG 내용 (<svg> 안에 넣는 문자열)
// under: 통로 위, 마커 번호 아래에 넣을 내용 (화재 위치·대피 화살표 층). 마커 번호가 가려지지 않게
export function baseMap(under = "") {
  let s = DEFS;
  s += `<rect x="40" y="40" width="1920" height="1560" fill="${C.bg}"/>`;

  // 바닥과 벽 (비상구 자리는 비워 둠)
  s += `<rect x="258" y="73" width="1480" height="1065" fill="${C.floor}"/><rect x="258" y="73" width="1480" height="1065" fill="url(#map-grid)"/>`;
  s += `<path d="M258,500 V73 H1738 V500 M1738,620 V1138 H1030 M970,1138 H258 V620" fill="none" stroke="${C.wall}" stroke-width="10" stroke-linecap="square"/>`;
  s += '<path d="M268,500 V83 H1728 V500 M1728,620 V1128 H1030 M970,1128 H268 V620" fill="none" stroke="#5b6f88" stroke-width="2"/>';

  // 비상구
  s += `<rect x="96" y="500" width="152" height="120" fill="url(#map-exit)" stroke="${C.green}" stroke-width="3"/>`;
  s += '<text class="map-label map-label-exit" x="96" y="486" font-size="28" font-weight="700" text-anchor="start" fill="#eafff1" paint-order="stroke" stroke-width="8" stroke-linejoin="round">비상구 1</text><path d="M200,585 H140 M140,585 l14,-10 M140,585 l14,10" stroke="#eafff1" stroke-width="4" fill="none"/>';
  s += `<rect x="1748" y="500" width="152" height="120" fill="url(#map-exit)" stroke="${C.green}" stroke-width="3"/>`;
  s += '<text class="map-label map-label-exit" x="1900" y="486" font-size="28" font-weight="700" text-anchor="end" fill="#eafff1" paint-order="stroke" stroke-width="8" stroke-linejoin="round">비상구 2</text><path d="M1796,585 H1856 M1856,585 l-14,-10 M1856,585 l-14,10" stroke="#eafff1" stroke-width="4" fill="none"/>';

  // 충전 스테이션 (맵 v5): 노란 테두리 구역 안 네모 고리. 시계 반대 방향으로만 돈다.
  // 들어올 때 15에서 서쪽 → 서쪽 변 → 남쪽 변 줄 맨 뒤, 줄 맨 앞(남동쪽 모서리)이 동쪽 변으로 올라와 15에서 북쪽으로 나감
  s += `<rect class="map-dock-area" x="${DOCK_AREA.x}" y="${DOCK_AREA.y}" width="${DOCK_AREA.w}" height="${DOCK_AREA.h}" fill="#0d1a2c" stroke="${C.yellow}" stroke-width="8"/>`;
  const { x1, y1, x2, y2 } = DOCK_RING;
  s += `<rect class="map-dock-ring" x="${x1}" y="${y1}" width="${x2 - x1}" height="${y2 - y1}" rx="36" fill="none" stroke="#16263d" stroke-width="56"/>`;
  s += `<path d="M${x1},${y1} H${x2} V${y2} H${x1}Z" fill="none" stroke="${C.one}" stroke-width="5" stroke-dasharray="20 12" filter="url(#map-glow)"/>`;
  for (const [x, y, dir] of DOCK_ARROWS) s += ringArrow(x, y, dir);
  // 번개 · 이름표는 고리 안쪽 아래로: 15에서 불나면 "화재" 글자가 15 바로 아래(고리 안쪽 위)에 들어감 (fireLabelAt)
  s += bolt((x1 + x2) / 2, (y1 + y2) / 2 + 30);
  s += pill((x1 + x2) / 2, (y1 + y2) / 2 + 100, "충전 스테이션");

  // 구역
  for (const [id, r] of Object.entries(ZONES)) {
    s += `<rect x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}" rx="4" fill="${C.rack}" stroke="${C.rackLine}" stroke-width="3"/>`;
    s += `<text x="${r.x + r.w / 2}" y="${r.y + r.h / 2 + 18}" font-size="52" font-weight="700" text-anchor="middle" fill="#c9daf0">${id}</text>`;
  }

  // 순찰 통로
  for (const sg of SEGMENTS) {
    s += line(sg, `stroke="${C.one}" stroke-width="5" stroke-dasharray="20 12" filter="url(#map-glow)"`);
  }

  s += under;

  // 마커 번호
  for (const [n, [x, y]] of Object.entries(MARKER_POS)) {
    s += `<rect x="${x - 24}" y="${y - 24}" width="48" height="48" rx="8" fill="#0b1626" stroke="${C.yellow}" stroke-width="4"/>`;
    s += `<text x="${x}" y="${y + 9}" font-size="26" font-weight="700" text-anchor="middle" fill="#fff">${n}</text>`;
  }
  return s;
}

// 로봇 위치 층 (관리자 화면). robots: [{ name(화면 이름), marker, online, stopped }]
// 길 중간에 멈춘 로봇(stopped)은 주황 테두리
// 지난 마커 위치에 그린다. 같은 마커에 여러 대면 옆으로 나란히.
// 끊긴 로봇은 회색 점선으로 마지막 위치에 그린다.
// 도크 줄에 선 로봇(dock "queue")은 충전 고리 위에 줄 순서(dockPos)대로.
// 1번은 남동쪽 모서리(줄 맨 앞), 2~4번은 남쪽 변을 따라 서쪽으로. 이름표(폭 116) 사이에 고리 화살표 자리를 남김
const DOCK_SLOTS = [[1290, 1490], [1140, 1539], [990, 1539], [840, 1539]];
export function robotLayer(robots) {
  const byMarker = {};
  const queued = [];
  for (const r of robots) {
    if (r.dock === "queue") {
      queued.push(r);
      continue;
    }
    if (!(r.marker in MARKER_POS)) continue;
    (byMarker[r.marker] ??= []).push(r);
  }
  let s = "";
  queued.sort((a, b) => (a.dockPos ?? 99) - (b.dockPos ?? 99)).forEach((r, i) => {
    const [x, y] = DOCK_SLOTS[i % DOCK_SLOTS.length];
    const color = !r.online ? C.off : C.cyan;
    const dash = r.online ? "" : ' stroke-dasharray="8 6"';
    s += `<g class="robot robot-dock">`;
    s += `<rect x="${x - 58}" y="${y - 25}" width="116" height="50" rx="25" fill="#062033" stroke="${color}" stroke-width="5"${dash}/>`;
    s += `<text x="${x}" y="${y + 9}" font-size="26" font-weight="700" text-anchor="middle" fill="#fff">${esc(r.name)}</text>`;
    s += "</g>";
  });
  for (const [marker, list] of Object.entries(byMarker)) {
    const [mx, my] = MARKER_POS[marker];
    list.forEach((r, i) => {
      const x = mx + (i - (list.length - 1) / 2) * 130;
      const y = my - 62;
      const color = !r.online ? C.off : r.stopped ? C.orange : C.cyan;
      const dash = r.online ? "" : ' stroke-dasharray="8 6"';
      s += `<g class="robot">`;
      s += `<line x1="${x}" y1="${y + 27}" x2="${mx}" y2="${my - 24}" stroke="${color}" stroke-width="3"${dash}/>`;
      s += `<rect x="${x - 60}" y="${y - 27}" width="120" height="54" rx="27" fill="#062033" stroke="${color}" stroke-width="5"${dash}/>`;
      s += `<text x="${x}" y="${y + 10}" font-size="28" font-weight="700" text-anchor="middle" fill="#fff">${esc(r.name)}</text>`;
      s += "</g>";
    });
  }
  return s;
}

// ---------- 화재 위치와 대피 안내 (서버 evac 메시지, server/dispatch.py) ----------

const FIRE = "#ff4d4d";
// 지도 위 글자(화재, 출구)가 통로 선 위에 놓여도 읽히게 바탕색 테두리를 두른다
const HALO = `stroke="${C.bg}" stroke-width="10" stroke-linejoin="round" paint-order="stroke"`;
// 비상구 문 자리 (벽 안쪽 x, 문이 뚫린 y 범위)
const EXIT_DOORS = [{ x: 258, y1: 500, y2: 620 }, { x: 1738, y1: 500, y2: 620 }];
const DIR_ANGLE = { E: 0, S: 90, W: 180, N: -90 };

// 두 점이 같은 순찰 통로(SEGMENTS) 위에 있는지
function onCorridor([x1, y1], [x2, y2]) {
  return SEGMENTS.some(([ax, ay, bx, by]) => {
    const within = (v, a, b) => v >= Math.min(a, b) && v <= Math.max(a, b);
    if (ax === bx) return x1 === ax && x2 === ax && within(y1, ay, by) && within(y2, ay, by);
    if (ay === by) return y1 === ay && y2 === ay && within(x1, ax, bx) && within(x2, ax, bx);
    return false;
  });
}

// 선분 p–q 사이(끝 제외)에 다른 마커가 있는지. 있으면 a, b는 이웃이 아니다
function passesMarker(p, q, skip) {
  return Object.entries(MARKER_POS).some(([n, [x, y]]) => {
    if (skip.includes(Number(n))) return false;
    const inX = x >= Math.min(p[0], q[0]) && x <= Math.max(p[0], q[0]);
    const inY = y >= Math.min(p[1], q[1]) && y <= Math.max(p[1], q[1]);
    return inX && inY && (p[0] === q[0] ? x === p[0] : y === p[1]);
  });
}

// 이웃한 마커 a, b 사이 통로의 점 목록. 직선이면 두 점, 꺾이면(예: 9–6, 14–11) 모퉁이를 넣어 세 점.
// 통로로 이어지지 않거나 중간에 다른 마커를 지나면(이웃이 아님) null
export function corridorPoints(a, b) {
  const pa = MARKER_POS[a], pb = MARKER_POS[b];
  if (!pa || !pb || a === b) return null;
  const ok = (list) => list.every((p, i) => i === 0 || (onCorridor(list[i - 1], p) && !passesMarker(list[i - 1], p, [a, b])));
  if (ok([pa, pb])) return [pa, pb];
  for (const c of [[pa[0], pb[1]], [pb[0], pa[1]]]) {
    if (ok([pa, c, pb])) return [pa, c, pb];
  }
  return null;
}

function points(list) {
  return list.map(([x, y]) => `${x},${y}`).join(" ");
}

// 화재 층. fires: 불 전부 (evac의 fires, server #89). 마커 하나(예전 evac의 fire)나 null도 받는다
//   - 불난 마커: 마커 둘레를 빨갛게
//   - 불난 길 [a, b]: 두 마커 사이 통로를 빨간 굵은 선으로, "화재" 글자는 길 가운데 아래
//   - danger: 불 주변 위험 구역 마커 (서버가 구함). 주황 점선 원. 대피 길은 되도록 피하지만 지날 수도 있음
// 불난 마커의 "화재" 글자는
//   - 기본은 원 아래 (위에 쓰면 그 마커에 선 로봇 표시에 가려진다)
//   - 아래가 바깥벽이면 원 오른쪽
//   - 벽 밖 충전 고리 입구(15)면 원 아래 고리 안쪽 (비어 있는 자리)
const FLOOR_BOTTOM = 1128; // 바깥벽 안쪽 선 y (baseMap)
// 글자는 지도 폭에 맞춰 커지므로(css .map-label) 원에서 멀어지는 쪽으로 자라게 기준선을 잡는다
const FIRE_GAP = 80;       // 마커 중심에서 글자까지 (원 반지름 64 + 테두리)
const FIRE_ROOM = 90;      // 아래에 글자가 들어갈 자리 (가장 커졌을 때)
function fireLabelAt(x, y) {
  if (y + FIRE_GAP + FIRE_ROOM <= FLOOR_BOTTOM || y > FLOOR_BOTTOM) return `x="${x}" y="${y + FIRE_GAP}" text-anchor="middle" dominant-baseline="hanging"`;
  return `x="${x + FIRE_GAP}" y="${y}" text-anchor="start" dominant-baseline="central"`;
}
const DANGER = C.orange;
const fireLabel = (at) => `<text class="map-label map-label-alert" ${at} font-size="32" font-weight="700" fill="#ffc2c2" ${HALO}>화재</text>`;

// evac의 fires 한 칸: 마커 번호, 또는 두 마커 사이 길 [a, b]. 둘 다 아니면 null
export function fireSpot(f) {
  if (Number.isInteger(f)) return MARKER_POS[f] ? f : null;
  if (Array.isArray(f) && f.length === 2 && f.every(Number.isInteger) && corridorPoints(f[0], f[1])) return [...f].sort((a, b) => a - b);
  return null;
}

// 선의 길이 기준 가운데 점 (꺾인 통로도)
function midPoint(list) {
  const lens = list.slice(1).map((p, i) => Math.hypot(p[0] - list[i][0], p[1] - list[i][1]));
  let left = lens.reduce((a, b) => a + b, 0) / 2;
  for (let i = 0; i < lens.length; i++) {
    if (left <= lens[i]) {
      const t = lens[i] ? left / lens[i] : 0;
      return [Math.round(list[i][0] + (list[i + 1][0] - list[i][0]) * t), Math.round(list[i][1] + (list[i + 1][1] - list[i][1]) * t)];
    }
    left -= lens[i];
  }
  return list[0];
}

export function fireLayer(fires, danger = []) {
  // 맨 바깥 목록은 언제나 불 목록 ([6, 7]은 불 두 개, 6-7 사이 길은 [[6, 7]]). server dispatch.fire_parts와 같음
  const list = (Array.isArray(fires) ? fires : fires == null ? [] : [fires]).map(fireSpot).filter(Boolean);
  const fireMarkers = new Set(list.filter(Number.isInteger));
  let s = "";
  for (const m of new Set(Array.isArray(danger) ? danger : [])) {
    const p = MARKER_POS[m];
    if (!p || fireMarkers.has(m)) continue;
    s += `<circle class="danger-marker" cx="${p[0]}" cy="${p[1]}" r="58" fill="${DANGER}" fill-opacity="0.12" stroke="${DANGER}" stroke-width="6" stroke-dasharray="14 10"/>`;
  }
  const seen = new Set();
  for (const f of list) {
    const key = String(f);
    if (seen.has(key)) continue;
    seen.add(key);
    if (Number.isInteger(f)) {
      const [x, y] = MARKER_POS[f];
      s += `<circle class="fire-marker" cx="${x}" cy="${y}" r="64" fill="${FIRE}" fill-opacity="0.3" stroke="${FIRE}" stroke-width="8"/>` + fireLabel(fireLabelAt(x, y));
    } else {
      const seg = corridorPoints(f[0], f[1]);
      const [x, y] = midPoint(seg);
      // 통로를 빨갛게 칠하고, 두 마커 사이 가운데에 마커 불과 같은 원 (작게: 양 끝 마커 번호를 가리지 않게)
      s += `<polyline class="fire-path" points="${points(seg)}" fill="none" stroke="${FIRE}" stroke-width="30" stroke-opacity="0.75" stroke-linecap="round" stroke-linejoin="round"/>` +
        `<circle class="fire-mid" cx="${x}" cy="${y}" r="44" fill="${FIRE}" fill-opacity="0.3" stroke="${FIRE}" stroke-width="8"/>` +
        // 글자: 가로 통로면 원 아래, 세로 통로면 원 오른쪽 (아래에 쓰면 짧은 세로 길(12-15)에서 끝 마커와 겹침)
        fireLabel(Math.abs(seg.at(-1)[1] - seg[0][1]) > Math.abs(seg.at(-1)[0] - seg[0][0])
          ? `x="${x + 60}" y="${y}" text-anchor="start" dominant-baseline="central"`
          : `x="${x}" y="${y + 60}" text-anchor="middle" dominant-baseline="hanging"`);
    }
  }
  return s;
}

// 출구 마커 옆에 비상구 문이 있으면 그 문 (마커 높이가 문 범위 안이고 가까운 쪽)
function doorFor(marker) {
  const p = MARKER_POS[marker];
  if (!p) return null;
  const near = EXIT_DOORS.filter((d) => p[1] >= d.y1 && p[1] <= d.y2);
  near.sort((a, b) => Math.abs(a.x - p[0]) - Math.abs(b.x - p[0]));
  return near[0] ?? null;
}

// 대피 층. evac: { fire, exits: [마커], arrows: [{ marker, dir: N·E·S·W·here·x, exit, path }] }
//   - 대피 길: 모든 arrows의 path를 합친 통로를 초록 점으로 (같은 통로는 한 번만).
//     path는 마커 → 출구 순서라 선도 그 순서로 긋고, 점이 출구 쪽으로 흐른다 (theme.css guide-flow)
//   - 출구: 초록 테두리와 "출구". 옆에 비상구 문이 있으면 문까지 잇는다
//   - 화살표: 마커마다 출구 쪽 첫 걸음 방향. here(출구)는 화살표 없음
//   - x: 갈 수 없는 마커 (불난 마커는 화재 층이 따로 그린다. evac.fires 전부, 예전 서버면 evac.fire)
const GUIDE_LINE = `fill="none" stroke="${C.green}" stroke-width="14" stroke-dasharray="2 28" stroke-linecap="round" stroke-linejoin="round" filter="url(#map-guide-glow)"`;
export function guideLayer(evac) {
  if (!evac) return "";
  const arrows = Array.isArray(evac.arrows) ? evac.arrows : [];
  const exits = Array.isArray(evac.exits) ? evac.exits : [];
  const fireMarkers = new Set([...(Array.isArray(evac.fires) ? evac.fires : []), evac.fire].filter(Number.isInteger));
  let s = "";
  const drawn = new Set();
  for (const g of arrows) {
    const path = Array.isArray(g.path) ? g.path : [];
    for (let i = 0; i + 1 < path.length; i++) {
      const key = [path[i], path[i + 1]].sort((a, b) => a - b).join("-");
      if (drawn.has(key)) continue;
      drawn.add(key);
      const seg = corridorPoints(path[i], path[i + 1]);
      if (!seg) continue; // 지도 통로로 이어지지 않으면 그리지 않는다
      s += `<polyline class="guide-path" points="${points(seg)}" ${GUIDE_LINE}/>`;
    }
  }
  for (const e of exits) {
    const p = MARKER_POS[e];
    if (!p) continue;
    const door = doorFor(e);
    if (door) {
      s += `<polyline class="guide-path" points="${points([p, [door.x, p[1]]])}" ${GUIDE_LINE}/>`;
    }
    s += `<rect class="guide-exit" x="${p[0] - 40}" y="${p[1] - 40}" width="80" height="80" rx="14" fill="none" stroke="${C.green}" stroke-width="8"/>`;
    s += `<text x="${p[0]}" y="${p[1] + 74}" font-size="30" font-weight="700" text-anchor="middle" fill="${C.green}" ${HALO}>출구</text>`;
  }
  for (const g of arrows) {
    const p = MARKER_POS[g.marker];
    if (!p) continue;
    if (g.dir in DIR_ANGLE) {
      s += `<g class="guide-arrow" transform="translate(${p[0]},${p[1]}) rotate(${DIR_ANGLE[g.dir]})">` +
        `<polygon points="30,-9 76,-9 76,-24 112,0 76,24 76,9 30,9" fill="${C.green}" stroke="#062b16" stroke-width="4" stroke-linejoin="round"/></g>`;
    } else if (g.dir === "x" && !fireMarkers.has(g.marker)) {
      const [x, y] = [p[0] + 44, p[1] - 44];
      s += `<g class="guide-blocked" stroke="${C.off}" stroke-width="7" stroke-linecap="round">` +
        `<line x1="${x - 14}" y1="${y - 14}" x2="${x + 14}" y2="${y + 14}"/><line x1="${x + 14}" y1="${y - 14}" x2="${x - 14}" y2="${y + 14}"/></g>`;
    }
  }
  return s;
}

// 작은 지도(경보 팝업)의 "경보" 글자 자리. 기본은 원 위 (작은 지도에는 로봇 표시가 없음).
// 큰 지도의 "화재"는 로봇 표시를 피해 fireLabelAt (원 아래)
//   15번: 위에 다른 마커가 가까워 원 왼쪽
//   5 · 9번(출구): 위에 비상구 이름이 있어 원 아래 ("출구" 글자보다 더 아래)
// gap: 마커 중심에서 글자까지 거리 (SVG 단위)
function labelAt(marker, gap) {
  const [x, y] = MARKER_POS[marker];
  if (marker === 15) return `x="${x - gap}" y="${y}" text-anchor="end" dominant-baseline="central"`;
  if (marker === 5 || marker === 9) return `x="${x}" y="${y + gap + 24}" text-anchor="middle" dominant-baseline="hanging"`;
  return `x="${x}" y="${y - gap}" text-anchor="middle"`;
}

// 작은 지도(경보 팝업)의 경보 자리 표시: 빨간 원과 "경보" 글자. 글자는 지도 폭에 맞춰 커진다 (css .map-label)
// 불꽃 경보 자리가 두 마커 사이 길 [a, b]면 그 길을 빨간 띠로 칠하고 "경보" 글자는 길 가운데 (fireLayer의 불난 길과 같은 자리)
export function alertSpot(where) {
  if (Array.isArray(where)) {
    const seg = corridorPoints(where[0], where[1]);
    if (!seg) return alertSpot(where[0]);
    const [x, y] = midPoint(seg);
    const upright = Math.abs(seg.at(-1)[1] - seg[0][1]) > Math.abs(seg.at(-1)[0] - seg[0][0]);
    return `<polyline class="alert-path" points="${points(seg)}" fill="none" stroke="#ff4d4d" stroke-width="34" stroke-opacity="0.55" stroke-linecap="round" stroke-linejoin="round"/>` +
      `<text class="map-label map-label-alert" ${upright ? `x="${x + 50}" y="${y}" text-anchor="start" dominant-baseline="central"` : `x="${x}" y="${y + 50}" text-anchor="middle" dominant-baseline="hanging"`} font-size="40" font-weight="700" fill="#ff4d4d" ${HALO}>경보</text>`;
  }
  const marker = where;
  const p = MARKER_POS[marker];
  if (!p) return "";
  const [x, y] = p;
  return `<circle cx="${x}" cy="${y}" r="70" fill="none" stroke="#ff4d4d" stroke-width="12"/>` +
    `<text class="map-label map-label-alert" ${labelAt(marker, 92)} font-size="40" font-weight="700" fill="#ff4d4d" ${HALO}>경보</text>`;
}

function esc(x) {
  return String(x).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function swatch(inner) {
  return `<svg width="30" height="18" viewBox="0 0 30 18" aria-hidden="true">${inner}</svg>`;
}

// 범례 HTML
export function legendHtml({ robots = false } = {}) {
  const items = [
    swatch(`<line x1="1" y1="9" x2="29" y2="9" stroke="${C.one}" stroke-width="3" stroke-dasharray="7 4"/>`) + "순찰 통로",
    swatch(`<rect x="7" y="1" width="16" height="16" rx="3" fill="#0b1626" stroke="${C.yellow}" stroke-width="2"/>`) + `마커 번호 1~${Object.keys(MARKER_POS).length}`,
    swatch(`<rect x="3" y="2" width="24" height="14" fill="#0f3a24" stroke="${C.green}" stroke-width="2"/>`) + "비상구",
    swatch(`<rect class="map-dock-area" x="3" y="2" width="24" height="14" fill="none" stroke="${C.yellow}" stroke-width="3"/>`) + "충전 스테이션",
  ];
  items.push(swatch(`<circle cx="15" cy="9" r="7" fill="${FIRE}" fill-opacity="0.3" stroke="${FIRE}" stroke-width="2"/>`) + "화재 위치");
  items.push(swatch(`<circle cx="15" cy="9" r="7" fill="${DANGER}" fill-opacity="0.12" stroke="${DANGER}" stroke-width="2" stroke-dasharray="3 2"/>`) + "불 주변 위험 구역");
  items.push(swatch(`<polygon points="3,6 18,6 18,2 28,9 18,16 18,12 3,12" fill="${C.green}"/>`) + "대피 방향");
  items.push(swatch(`<rect x="8" y="2" width="14" height="14" rx="3" fill="none" stroke="${C.green}" stroke-width="2"/>`) + "대피 출구");
  if (robots) {
    items.push(swatch(`<circle cx="15" cy="9" r="7" fill="#062033" stroke="${C.cyan}" stroke-width="2"/>`) + "로봇 위치 (지난 마커)");
    items.push(swatch(`<circle cx="15" cy="9" r="7" fill="#062033" stroke="${C.off}" stroke-width="2" stroke-dasharray="3 2"/>`) + "끊긴 로봇 (마지막 위치)");
    items.push(swatch(`<circle cx="15" cy="9" r="7" fill="#062033" stroke="${C.orange}" stroke-width="2"/>`) + "길 중간에 멈춘 로봇");
  }
  return items.map((t) => `<span>${t}</span>`).join("");
}
