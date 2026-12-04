// 화면 상태. 서버에서 받은 메시지를 모아 두고, 화면에 보여 줄 값을 계산한다.
// 화면(DOM)은 건드리지 않는다. 그래서 selfcheck.mjs에서 node로 바로 시험할 수 있다.

import { DOCK_MARKER, MARKERS, compass, flameWhere } from "./mapdata.js";
// 12/04 시연용: 불꽃 자리를 1-5 사이 길로 고정 (null이면 원래대로 로봇 방향으로 계산)
const FORCE_FLAME = [1, 5];

// 팀 로봇 4대 (Pi의 ROBOT_ID). 서버가 아직 한 번도 못 본 로봇도 "끊김"으로 센다
export const ROBOTS = ["A", "B", "C", "D"];

// 화면에 보이는 로봇 이름. 서버·Pi와 주고받는 이름(ROBOT_ID)은 A~D 그대로 두고 화면에서만 바꾼다.
// 팀 공통 이름으로 정함 (README "화면 용어")
export const ROBOT_LABEL = { A: "MD-A", B: "MD-B", C: "MD-C", D: "MD-D" };

export function robotLabel(name) {
  return ROBOT_LABEL[name] ?? String(name);
}

// 이 시간 안에 state가 와야 연결된 것으로 본다. server/fleet.py의 ONLINE_SEC과 같게 둔다
export const ONLINE_SEC = 7;

export function createStore() {
  return {
    server: "connecting", // connecting · open · closed
    serverSince: Date.now(), // 지금 server 상태가 된 시각 (ms)
    robots: {}, // 로봇 이름 → 마지막 state 메시지
    // 로봇 이름 → 가던 방향 (N·E·S·W). 마커가 바뀔 때 지난 마커 → 새 마커 방향 (server/fleet.py heading과 같은 방법).
    // 불꽃 경보 자리를 두 마커 사이 길로 셀 때 쓴다. 화면을 새로 열면 다음 마커를 지날 때까지 모름
    heading: {},
    seen: {}, // 로봇 이름 → 마지막으로 연락된 시각 (ms). 모르면 null
    offline: {}, // 로봇 이름 → 서버가 끊겼다고 알려 줌 (online:false)
    mode: "normal",
    // 대피 안내 { fire, exits, arrows }. 서버가 대피 모드로 바꾸면 mode 메시지 다음에 보내는 evac 메시지 (server/dispatch.py).
    // fire: 불난 마커(관리자가 직접 대피로 바꾸면 null), exits: 출구 마커, arrows: [{ marker, dir, exit, path }] 마커마다
    evac: null,
    events: new Map(), // id → 해제 안 된 경보
    // 경보 이력: id → { event, role }. 해제된 경보도 남긴다 (event.checked).
    // 이 화면을 연 뒤에 받은 경보 + 서버에서 꺼내 온 지난 경보(GET /events, loadHistory)
    history: new Map(),
    // 사람 호출 (이슈 #39): 로봇 이름 → 서버가 보낸 link_alert (active인 것만).
    // 로봇이 서버와 끊겨 단독 모드로 stop_marker에서 멈추면, 사람이 가서 확인하라고 서버가 보낸다
    linkAlerts: {},
    // 마커 못 읽음 정지 (server #111 NO_MARKER_STOP_S): 로봇 이름 → { marker, quiet_s, since, held }.
    // 서버가 그 로봇에 stop을 보내고 marker_alert를 한 번 보낸다. 로봇 hold가 풀리면 지운다
    markerAlerts: {},
    // 전체 정지 (server #121 POST /fleet/stop). 서버가 {"kind": "halt", "on"}로 알려 주고, 붙을 때 첫 묶음에도 넣는다.
    // 켜져 있는 동안 서버는 어떤 출발도 받지 않는다. 예전 서버는 안 보내서 false 그대로
    halted: false,
    // 다시 붙은 뒤 첫 묶음 맞추기 (startResync · finishResync). null이면 맞추는 중 아님
    resync: null,
  };
}

export function setServer(store, status, now = Date.now()) {
  if (store.server === status) return;
  store.server = status;
  store.serverSince = now;
}

// 서버 메시지 하나를 반영한다
// 과열(heat)은 온도 센서가 없어 뺌 (팀 결정 12/01). 서버 DB에 남은 예전 기록도 화면에 넣지 않는다
export const DROPPED_TYPES = ["heat"];

export function apply(store, msg, now = Date.now()) {
  if (msg.kind === "state") {
    const prevMarker = store.robots[msg.robot]?.marker;
    if (prevMarker in MARKERS && msg.marker in MARKERS && prevMarker !== msg.marker) {
      store.heading[msg.robot] = compass(prevMarker, msg.marker);
    }
    store.robots[msg.robot] = msg;
    // 마커 못 읽음 정지: hold가 온 뒤 풀리면(다시 출발) 이유도 끝
    const ma = store.markerAlerts[msg.robot];
    if (ma && msg.hold) ma.held = true;
    else if (ma?.held && msg.online !== false) delete store.markerAlerts[msg.robot];
    // 사람 호출 띠는 active:false로 내리지만, 대시보드가 끊긴 사이에 풀렸거나 서버가 다시 켜지면
    // 그 메시지를 못 받는다. state의 call_human이 false면 띠도 내린다 (칸이 없으면 그대로 둠)
    if (msg.call_human === false) delete store.linkAlerts[msg.robot];
    if (msg.online === false) {
      // 서버가 끊겼다고 알려 준 경우: 화면을 새로 열 때의 첫 묶음, 또는 5초 넘게 state가 안 와서
      // 서버가 한 번 보내 주는 알림 (server/link-status). 이 state의 다른 값은 마지막으로 받은 것
      store.offline[msg.robot] = true;
      // 마지막 연락 시각: seen_ago(초)가 있으면 그걸로, 없으면 이 화면이 마지막으로 받은 시각 그대로
      if (typeof msg.seen_ago === "number") store.seen[msg.robot] = now - msg.seen_ago * 1000;
      else store.seen[msg.robot] ??= null;
    } else {
      store.offline[msg.robot] = false;
      store.seen[msg.robot] = now;
    }
  } else if (msg.kind === "mode") {
    store.mode = msg.mode;
    if (msg.mode !== "evacuate") store.evac = null; // 평상시로 돌아가면 대피 안내도 끝 (서버는 따로 알리지 않음)
  } else if (msg.kind === "evac") {
    // fires: 불 전부 (마커 또는 두 마커 사이 길 [a, b]), danger: 불 주변 위험 구역 마커 (server #89).
    // 불이 번지면 evac이 다시 온다. fires가 없는 예전 서버면 fire 하나로
    const fire = Number.isInteger(msg.fire) ? msg.fire : null;
    const okFire = (f) => Number.isInteger(f) || (Array.isArray(f) && f.length === 2 && f.every(Number.isInteger));
    store.evac = {
      fire,
      fires: Array.isArray(msg.fires) ? msg.fires.filter(okFire) : fire != null ? [fire] : [],
      danger: Array.isArray(msg.danger) ? msg.danger.filter(Number.isInteger) : [],
      exits: Array.isArray(msg.exits) ? msg.exits : [],
      arrows: Array.isArray(msg.arrows) ? msg.arrows : [],
    };
  } else if (msg.kind === "halt") {
    store.halted = msg.on === true;
  } else if (msg.kind === "marker_alert") {
    // {"kind": "marker_alert", robot, marker(마지막으로 읽은 마커), quiet_s(못 읽은 초)}
    if (!msg.robot) return;
    store.markerAlerts[msg.robot] = { marker: msg.marker ?? null, quiet_s: msg.quiet_s ?? null, since: now, held: !!store.robots[msg.robot]?.hold };
  } else if (msg.kind === "link_alert") {
    // {"kind": "link_alert", robot, marker, stop_marker, online, active}. active가 false면 내린다
    if (!msg.robot) return;
    store.resync?.links.add(msg.robot);
    if (msg.active) store.linkAlerts[msg.robot] = { ...msg, since: store.linkAlerts[msg.robot]?.since ?? now };
    else delete store.linkAlerts[msg.robot];
  } else if (msg.kind === "event") {
    if (DROPPED_TYPES.includes(msg.type)) return;
    store.resync?.events.add(msg.id);
    if (msg.checked) store.events.delete(msg.id);
    else store.events.set(msg.id, msg);
    remember(store, msg);
  }
}

// 서버에 다시 붙으면 서버가 지금 열린 경보 · 사람 호출을 처음부터 다시 보낸다 (server api.snapshot).
// 끊긴 사이에 해제된 경보는 해제 메시지를 못 받았으니, 다시 받은 묶음에 없으면 지운다.
// 붙자마자 지우지 않는 이유: 묶음이 오기 전 잠깐 경보가 사라져 떠 있던 팝업이 닫힘
export function startResync(store) {
  store.resync = { events: new Set(), links: new Set() };
}
// 맞추는 중에 다시 끊기면 그만둔다 (받은 것이 덜 와서 열린 경보를 지울 수 있음)
export function cancelResync(store) {
  store.resync = null;
}
export function finishResync(store) {
  const r = store.resync;
  if (!r) return;
  store.resync = null;
  for (const id of [...store.events.keys()]) if (!r.events.has(id)) store.events.delete(id);
  for (const robot of Object.keys(store.linkAlerts)) if (!r.links.has(robot)) delete store.linkAlerts[robot];
}

// 마커 못 읽음 정지 이유 (카드). 로봇이 hold로 멈췄을 때만 쓴다
export function markerAlertText(a) {
  const secs = Number.isFinite(a.quiet_s) ? `${a.quiet_s}초 동안 ` : "";
  const last = a.marker != null ? ` (마지막 마커 ${a.marker})` : "";
  return `마커를 ${secs}못 읽어 서버가 정지${last}`;
}

export const HISTORY_MAX = 2000; // 화면이 들고 있는 경보 이력 최대 건수 (넘으면 오래된 것부터 뺌)

function remember(store, msg) {
  const prev = store.history.get(msg.id);
  store.history.set(msg.id, {
    event: { ...(prev?.event ?? {}), ...msg },
    // 경보에는 경로가 없어서, 받은 순간 그 로봇이 맡고 있던 경로를 같이 적어 둔다
    role: prev?.role ?? store.robots[msg.robot]?.role ?? null,
    // 불꽃 경보 자리: 받은 순간 로봇이 가던 방향으로 센 [마커, 다음 마커] 길, 방향을 모르면 마커 하나.
    // 사진이 뒤에 붙어 다시 와도 처음 값 그대로 (그 사이 로봇이 움직였을 수 있음)
    where: prev ? prev.where : msg.type === "flame" ? (FORCE_FLAME || flameWhere(msg.marker, store.heading[msg.robot])) : null,
  });
  while (store.history.size > HISTORY_MAX) {
    store.history.delete(Math.min(...store.history.keys()));
  }
}

// 경보 자리: 불꽃 경보면 [마커, 다음 마커] 길일 수 있고, 아니면 마커 번호 (모르면 null)
export function alertWhere(store, e) {
  return store.history.get(e?.id)?.where ?? e?.marker ?? null;
}

// 서버에서 꺼내 온 지난 경보(GET /events)를 경보 이력에 합친다. 해제 안 된 경보 목록(events)은 건드리지 않는다
// (WebSocket이 붙자마자 보내 줌). 지난 경보는 받은 때의 경로를 모르니 role은 null.
// 이미 해제로 받은 경보를 예전 값(해제 전)으로 되돌리지 않는다
export function loadHistory(store, list) {
  if (!Array.isArray(list)) return;
  for (const e of list) {
    if (!e || typeof e.id !== "number" || DROPPED_TYPES.includes(e.type)) continue;
    const prev = store.history.get(e.id);
    const keep = prev?.event.checked && !e.checked;
    store.history.set(e.id, {
      event: keep ? { ...e, ...pick(prev.event, ["checked", "checked_at", "false_alarm"]) } : { ...(prev?.event ?? {}), ...e },
      role: prev?.role ?? null,
      where: prev?.where ?? null, // 지난 경보는 받은 때의 방향을 모름: 마커 하나로 봄
    });
  }
  while (store.history.size > HISTORY_MAX) {
    store.history.delete(Math.min(...store.history.keys()));
  }
}

function pick(o, keys) {
  return Object.fromEntries(keys.filter((k) => k in o).map((k) => [k, o[k]]));
}

// 정탐률: 해제한 경보 중 실제였던(오탐이 아닌) 비율. 경보 종류별과 전체.
// 로봇이 놓친 위험은 경보가 없어서 셀 수 없다. 그래서 "정확도"가 아니라 정탐률이다.
// 화면이 가진 경보 이력(서버에서 꺼내 온 것 포함)만 센다. 안전모 미착용은 뺀다 (현장 음성 안내만, 대시보드에 안 보임)
export const STAT_TYPES = ["obstacle", "floor_object", "flame"];
export function alarmStats(store) {
  const rows = Object.fromEntries(STAT_TYPES.map((t) => [t, { type: t, closed: 0, falseAlarm: 0 }]));
  for (const { event: e } of store.history.values()) {
    if (!e.checked || !rows[e.type]) continue;
    rows[e.type].closed += 1;
    if (e.false_alarm === true) rows[e.type].falseAlarm += 1;
  }
  const list = STAT_TYPES.map((t) => withRate(rows[t]));
  const total = withRate(list.reduce((a, r) => ({ ...a, closed: a.closed + r.closed, falseAlarm: a.falseAlarm + r.falseAlarm }),
    { type: "all", closed: 0, falseAlarm: 0 }));
  return { rows: list, total };
}

function withRate(r) {
  const real = r.closed - r.falseAlarm;
  return { ...r, real, rate: r.closed ? real / r.closed : null };
}

// 안전모 미착용 기록 (관리자 화면 따로 칸, 사진 없음). 현장에서는 음성 안내로 처리하고, 대시보드는 기록만 본다.
// 화면이 가진 경보 이력(이 화면을 연 뒤 받은 것 + 서버에서 꺼내 온 것)만 센다.
//   today: 오늘 건수, total: 전체 건수, byMarker: 위치별 건수(많은 순), recent: 최근 기록(새것부터)
export function helmetLog(store, now = Date.now(), recentMax = 10) {
  const list = [...store.history.values()].map((h) => h.event).filter((e) => e.type === "helmet").sort((a, b) => b.id - a.id);
  const day = new Date(now).toDateString();
  const today = list.filter((e) => e.ts && new Date(e.ts * 1000).toDateString() === day).length;
  const counts = new Map();
  for (const e of list) if (e.marker != null) counts.set(e.marker, (counts.get(e.marker) ?? 0) + 1);
  const byMarker = [...counts].map(([marker, count]) => ({ marker, count })).sort((a, b) => b.count - a.count || a.marker - b.marker);
  return { today, total: list.length, byMarker, recent: list.slice(0, recentMax) };
}

// 경보 이력, 새것부터. 안전모 미착용은 뺀다 (openAlerts와 같은 기준)
export function alertHistory(store, limit = 50) {
  return [...store.history.values()]
    .filter((h) => h.event.type !== "helmet")
    .sort((a, b) => b.event.id - a.event.id)
    .slice(0, limit);
}

// 로봇 한 대가 지금 서버와 연결돼 있는지.
// 서버는 로봇이 끊겨도 따로 알려 주지 않고 그 로봇의 state를 더 보내지 않는다.
// 그래서 마지막으로 받은 시각으로 판단한다.
export function robotOnline(store, name, now = Date.now()) {
  if (store.offline[name]) return false; // 서버가 끊겼다고 알려 줌
  const t = store.seen[name];
  return t != null && now - t <= ONLINE_SEC * 1000;
}

// 안전 현황 (README "안전 현황")
//   화재: 대피 모드. 관리자가 불꽃 감지 팝업의 "화재 확정"으로 대피 모드로 바꾼다 (교차 확인은 하지 않기로 함).
//         대피 모드가 되기 전에는 화재라고 하지 않는다
//   주의: 해제 안 된 통로 차단 · 밟힘 주의 · 불꽃 감지 경보가 있거나, 끊긴 로봇이 있음.
//         불꽃 감지(flame)는 관리자가 화재로 확정하기 전이다
//   안전: 그 밖
// 안전모 미착용(helmet)은 현장 음성 안내만 하고 대시보드에는 보여 주지 않는다 (팀 결정). 서버는 보내지만 화면이 거른다.
// 서버가 끊겨 있으면 지금 상태를 알 수 없으므로 level은 "unknown"
export function safetySummary(store, now = Date.now()) {
  const counts = { flame: 0, obstacle: 0, floor: 0 }; // 불꽃 감지, 통로 차단, 밟힘 주의
  for (const e of store.events.values()) {
    if (e.type === "flame") counts.flame += 1;
    else if (e.type === "obstacle") counts.obstacle += 1;
    else if (e.type === "floor_object") counts.floor += 1;
  }
  const offline = connectionSummary(store, now).robots.filter((r) => !r.online).length;

  let level = "safe";
  if (store.server !== "open") level = "unknown";
  else if (store.mode === "evacuate") level = "fire";
  else if (counts.flame || counts.obstacle || counts.floor || offline) level = "caution";

  return { level, mode: store.mode, counts, offline };
}

// 최근 경보: 해제 안 된 경보, 새것부터.
// 안전모 미착용은 대시보드에 보여 주지 않는다 (safetySummary와 같은 기준)
export function openAlerts(store, limit = 5) {
  return [...store.events.values()]
    .filter((e) => e.type !== "helmet")
    .sort((a, b) => b.id - a.id)
    .slice(0, limit);
}

// 지도에 그릴 대피 안내: 대피 모드일 때 서버가 보낸 evac 메시지. 아니면 null.
// 불꽃 감지(flame) 경보만으로는 그리지 않는다. 화재는 대피 모드가 된 것만 보여 준다
export function evacView(store) {
  return store.mode === "evacuate" ? store.evac : null;
}

// 멈춘 로봇 (이슈 #22). "대기"(idle)인데 다음 중 하나면 멈춤으로 본다. 안전 현황 단계는 올리지 않는다.
// 단, 서버가 세운 대기(hold "wait")는 멈춤이 아니다. 교통 정리(길이 빌 때까지, PR #35)와 교차 확인 대기에 쓰고,
// 서버가 알아서 다시 출발시킨다. 화면은 robotWaiting()으로 "서버 대기"라고만 보여 준다
//   - state에 hold(멈춘 이유, edge/agent.py)가 있음: 어디에 있든. 서버는 hold가 있는 로봇을 자동 출발시키지 않으므로
//     충전 스테이션에 있어도 저절로 나가지 않는다 (server/fleet.py)
//   - 충전 스테이션이 아닌 곳에 있음: hold가 없거나 null이어도 (예전 Pi는 hold를 안 보냄)
// reason: hold를 화면 말로. hold가 없으면 null (화면은 "현장 확인 필요")
export const HOLD_TEXT = {
  wait: "서버 대기: 길이 비면 서버가 다시 출발시킴",
  server: "서버 연결 끊김으로 정지", // 이슈 #39: 서버 신호가 끊겨 단독 모드로 다음 마커에서 멈춤
  battery: "배터리 부족으로 정지: 충전 스테이션으로 옮겨 주세요", // 15% 이하. 배터리가 그대로면 Pi가 patrol · resume을 안 받음
  stop: "관리자 정지",
  guide: "대피 안내 중",
  link: "안전 정지: 보드 연결 끊김",
  stream: "안전 정지: 보드 센서 값 끊김",
  no_ack: "안전 정지: 보드가 명령에 답 없음",
  board: "안전 정지: 보드 동작 오류",
  send: "안전 정지: 보드에 명령 못 보냄",
  route: "안전 정지: 동선에 없는 길로 들어섬 (갈림길에서 잘못 꺾음)",
  line: "안전 정지: 선을 놓침",
  not_ready: "출발 못 함: 보드·센서 준비 안 됨",
  exit: "Pi 프로그램 꺼짐",
  lap_done: "순찰 완료: 정한 바퀴를 돌고 충전 스테이션에 도착",
  calib: "정지: 바닥 카메라 각도 맞추는 중 (끝나면 저절로 풀림)",
  dock: "안전 정지: 충전 스테이션 출입이 제시간에 안 끝남", // Pi가 도크 출입(꺾기 포함) 시간 상한을 넘김 (DOCK_IN_MAX_S · DOCK_OUT_MAX_S)
};
export function robotStop(msg) {
  if (!msg || msg.status !== "idle") return null;
  const hold = typeof msg.hold === "string" && msg.hold ? msg.hold : null;
  if (hold === "wait") return null;
  const offDock = msg.marker != null && msg.marker !== DOCK_MARKER;
  if (!hold && !offDock) return null;
  return { hold, reason: hold ? HOLD_TEXT[hold] ?? hold : null };
}

// 관리자 정지 요청의 화면 상태. sentAt: 정지 요청을 보낸 시각(ms), msg: 로봇 state, now: 지금(ms)
//   - null: 보낸 요청이 없거나, 로봇이 실제로 멈춤 (state의 hold, robotStop). 멈춘 뒤에는 카드가 "멈춤"과 이유를 보여 준다
//   - "sent": 요청은 보냈고 로봇이 아직 멈추지 않음
//   - "late": 보낸 지 STOP_WAIT_MS가 지나도 멈추지 않음 (로봇이 못 받았을 수 있음. 다시 보내거나 현장 확인)
export const STOP_WAIT_MS = 10000;
export function stopRequestView(sentAt, msg, now) {
  if (sentAt == null || robotStop(msg)) return null;
  return now - sentAt >= STOP_WAIT_MS ? "late" : "sent";
}

// 서버가 세운 대기 (hold "wait"). 멈춤이 아니라 순찰 중으로 센다
export function robotWaiting(msg) {
  return !!msg && msg.status === "idle" && msg.hold === "wait";
}

// 사람 호출 목록 (먼저 온 것부터). 화면 말: "MD-B 연결 끊김, 마커 1로 가 주세요"
// 갈 곳은 멈출 마커(stop_marker). 모르면 마지막 마커(marker)
export function linkAlertList(store) {
  return Object.values(store.linkAlerts).sort((a, b) => a.since - b.since || String(a.robot).localeCompare(String(b.robot)));
}
export function linkAlertText(a) {
  const where = Number.isInteger(a.stop_marker) ? a.stop_marker : Number.isInteger(a.marker) ? a.marker : null;
  return `${robotLabel(a.robot)} 연결 끊김, ${where != null ? `마커 ${where}로 가 주세요` : "로봇 위치를 확인해 주세요"}`;
}

// 로봇 위치를 글자로. 예: "A 경로 · 마커 8", "충전 스테이션", "충전 스테이션 2번째", "마커 14"
// 충전 중인지는 서버가 알려 주지 않아서 짐작하지 않는다.
// dock_phase (Pi, 도크 출입구 15 기준): queue 줄에 섬 · out 줄에서 나가는 중 · in 줄로 들어가는 중. dock_pos: 서버가 센 줄 순서
export function robotPlace(msg) {
  if (!msg) return "-";
  if (msg.dock_phase === "queue") return Number.isInteger(msg.dock_pos) ? `충전 스테이션 ${msg.dock_pos}번째` : "충전 스테이션";
  if (msg.dock_phase === "out") return "충전 스테이션에서 나가는 중";
  if (msg.dock_phase === "in") return "충전 스테이션으로 들어가는 중";
  if (msg.marker == null) return "-";
  if (msg.marker === DOCK_MARKER) return "충전 스테이션";
  if (msg.status === "patrol" && msg.role) return `${msg.role} 경로 · 마커 ${msg.marker}`;
  return `마커 ${msg.marker}`;
}

// 화면에 보여 줄 로봇 연결 요약
export function connectionSummary(store, now = Date.now()) {
  const names = [...new Set([...ROBOTS, ...Object.keys(store.robots)])];
  const robots = names.map((name) => ({
    name,
    online: robotOnline(store, name, now),
    lastSeen: store.seen[name] ?? null,
    known: name in store.robots,
  }));
  return {
    server: store.server,
    serverSince: store.serverSince,
    online: robots.filter((r) => r.online).length,
    total: robots.length,
    robots,
  };
}

// 로봇 상태 (state의 health, 이슈 #54 · edge #55). Pi가 ok를 판단해 매초 state에 실어 보낸다.
// 대시보드는 ok 값만 본다 (시간 기준을 따로 두지 않음). 문제가 있으면 카드 색과 한 줄 문구만 (소리 · 팝업 없음)
//
// 아직 로봇에 안 붙은 장치: false가 와도 문제로 보지 않고 "아직 없음"으로 흐리게 보여 준다.
// 실제로 붙이면 여기서 지우면 된다 (그때부터 false면 경고 색)
export const HEALTH_NOT_YET = ["model"];

// 보드 마지막 오류. edge는 dog_link.last_error 튜플을 그대로 보내 배열(["F", "비전 모듈 없음"])로 오고,
// 문서 예시 · 가짜 서버는 문자열이다. 배열이면 빈 칸을 빼고 띄어 써서 "F 비전 모듈 없음"으로
function boardError(err) {
  if (Array.isArray(err)) return err.filter((x) => x != null && x !== "").join(" ");
  return err == null ? "" : String(err);
}

const HEALTH_PARTS = [
  // [칸, ok 값을 꺼내는 함수, 아직 없음일 때 이름, 문제일 때 문구]
  ["board", (h) => h.board?.ok, "보드", (h) => (boardError(h.board?.error) ? `보드 응답 없음 (마지막 오류 ${boardError(h.board.error)})` : "보드 응답 없음")],
  ["cam", (h) => h.cam?.ok, "카메라", () => "카메라 영상 끊김"],
  ["model", (h) => h.model?.ready, "AI 모델", () => "AI 모델 없음"],
];

// 로봇이 보낸 주소는 http(s)로 시작할 때만 링크로 쓴다 (javascript: 같은 것 막기)
export function safeLink(url) {
  return typeof url === "string" && /^https?:\/\/[^\s"'<>`]+$/i.test(url) ? url : null;
}

// { problems: [문구], notYet: [이름], pi: ["46.9°C", "CPU 23%", "메모리 41%"] (없으면 []), web, floorWeb } 또는 null (health 없음)
// 응답 시간 (공통 약속: 서버가 state에 rtt_ms, Pi가 health에 board.age_s · board.ack_ms · pi.loop_ms · model.ms).
// 진단 정보에 숫자로 보여 주고, 기준을 넘으면 상태 문제처럼 주황 줄과 한 줄 문구.
// 기준값은 실기 숫자를 보고 정한다. 여기 없는 칸은 숫자만 보여 주고 경고하지 않는다
export const TIMING_LIMITS = { rtt_ms: 500 };
const TIMING_PARTS = [
  // [칸, 값을 꺼내는 함수, 이름, 화면 글자, 넘었을 때 문구]
  ["rtt_ms", (m) => m.rtt_ms, "서버 왕복", (v) => `${Math.round(v)}ms`, (v) => `서버 응답 느림 (왕복 ${Math.round(v)}ms)`],
  ["board.age_s", (m) => m.health?.board?.age_s, "보드 값", (v) => `${v < 10 ? Math.round(v * 10) / 10 : Math.round(v)}초 전`, (v) => `보드 값이 늦음 (${Math.round(v * 10) / 10}초 전)`],
  ["board.ack_ms", (m) => m.health?.board?.ack_ms, "보드 응답", (v) => `${Math.round(v)}ms`, (v) => `보드 응답 느림 (${Math.round(v)}ms)`],
  ["pi.loop_ms", (m) => m.health?.pi?.loop_ms, "Pi 한 바퀴", (v) => `${Math.round(v)}ms`, (v) => `Pi 처리 느림 (한 바퀴 ${Math.round(v)}ms)`],
  ["model.ms", (m) => m.health?.model?.ms, "추론", (v) => `${Math.round(v)}ms`, (v) => `추론 느림 (${Math.round(v)}ms)`],
];

export function robotHealth(msg) {
  const hasRtt = typeof msg?.rtt_ms === "number";
  const h = msg?.health && typeof msg.health === "object" ? msg.health : hasRtt ? {} : null;
  if (!h) return null;
  const problems = [], notYet = [];
  for (const [part, ok, name, text] of HEALTH_PARTS) {
    if (ok(h) !== false) continue; // 칸이 없거나 true면 문제 아님
    if (HEALTH_NOT_YET.includes(part)) notYet.push(name);
    else problems.push(text(h));
  }
  // Pi가 아닌 곳(Windows --fake 등)에서는 pi 값이 모두 null. true일 때만 문제
  const p = h.pi ?? {};
  if (p.undervolt === true) problems.push("Pi 전원 전압 부족");
  if (p.throttled === true) problems.push("Pi 성능 제한 (과열 또는 전원)");
  const num = (v) => typeof v === "number" && Number.isFinite(v);
  const pi = [
    num(p.cpu_temp_c) ? `${p.cpu_temp_c}°C` : null,
    num(p.cpu_pct) ? `CPU ${Math.round(p.cpu_pct)}%` : null,
    num(p.mem_pct) ? `메모리 ${Math.round(p.mem_pct)}%` : null,
  ].filter(Boolean);
  const timing = [];
  for (const [key, get, name, text, slow] of TIMING_PARTS) {
    const v = get(msg);
    if (!num(v)) continue; // 아직 안 보내는 칸은 숨김
    const over = num(TIMING_LIMITS[key]) && v > TIMING_LIMITS[key];
    if (over) problems.push(slow(v));
    timing.push({ name, text: text(v), over });
  }
  return { problems, notYet, pi, timing, web: safeLink(h.web), floorWeb: safeLink(h.floor_web) };
}
