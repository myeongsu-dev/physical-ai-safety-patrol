// 가짜 서버. 서버(server/api.py) 없이 화면을 만들 때 쓴다.
//
// 진짜 서버와 같은 모양으로 흉내 낸다.
//   - fake.socket()  : new WebSocket(".../ws") 대신. onopen · onmessage · onclose · close()
//                      붙자마자 로봇 state 전부, mode, 해제 안 된 경보를 보내고, 그 뒤로 새 메시지
//   - fake.fetch()   : fetch() 대신. POST /events/{id}/check (body {"false_alarm": true}면 오탐), POST /mode, GET /status, GET /admin/check
//                      GET /events?limit=50&before=id&type=flame: 지난 경보 (닫힌 것 포함), 최근 것부터
//                      new FakeServer({ past: 40 })면 지난 경보 40건(닫힘, 일부 오탐)을 미리 넣어 둔다
//                      new FakeServer({ adminPassword: "1234" })면 진짜 서버의 관리자 잠금처럼
//                      경보 해제·모드 변경은 헤더 X-Admin-Password가 맞아야 받는다 (틀리면 401)
//
// 시험용 조작 (진짜 서버에는 없음)
//   - fake.emit(종류, 로봇) : 경보 하나 바로 보냄. 종류는 obstacle · floor_object · helmet · flame
//   - fake.fire(로봇)      : 화재 확정까지 한 번에. 로봇이 불꽃 감지 경보를 보내고, 관리자가 화재 확정을
//                            누른 것처럼 대피 모드로 바꾼다. 불난 마커는 그 로봇의 마커
//   과열(heat)은 온도 센서가 없어 빼기로 함 (12/01). 가짜 서버도 보내지 않는다
//   - fake.fire(로봇, 마커): 위와 같고, 불난 마커를 정해서. 마커 자리에 [6, 7]을 주면 6-7 사이 길이 불
//                            이미 대피 중이면 불이 번진 것: 그 자리를 더해 evac을 다시 보냄 (server #89)
//   - fake.halt(로봇, 이유): 길 중간에 멈춤 (state status idle). 이유(hold)를 주면 state에 hold로 실음
//                            (진짜 엣지는 아직 안 보냄, 이슈 #22). fake.resume(로봇)으로 다시 순찰
//   - fake.noMarker(로봇)  : 마커 못 읽음 정지 (server #111). 서버처럼 stop을 걸고 marker_alert를 보냄
//   - fake.dock(로봇, 단계): 충전 고리 단계로 옮김. queue(줄에 섬) · out(줄에서 나가는 중) · in(줄로 들어가는 중)
//                            줄 순서(dock_pos)는 줄에 선 차례. 처음에는 대기 로봇 C, D가 줄 1, 2번째
//   - fake.drop()          : 연결이 끊긴 것처럼 소켓을 모두 닫음 (화면은 2초 뒤 다시 붙음)
// 전체 정지 POST /fleet/stop {"on"} (server #121): 켜면 대피 안내 중이 아닌 로봇에 stop, halt 메시지, 풀 때까지 resume은 409
//
// 대피 모드가 되면 진짜 서버(server/api.py start_evac)처럼 mode 메시지 뒤에 evac 메시지를 보낸다.
// 대피 경로는 server/dispatch.py plan()을 옮긴 evacPlan()으로, 위험 구역은 danger_zone()을 옮긴 dangerZone()으로 센다.
// evac: { fire: 처음 불난 마커, fires: 불 전부, danger: 위험 구역 마커, exits, arrows }
//
// 메시지 필드는 server/fake_robots.py, common/protocol.py와 같다.

import { MARKERS, DOCK_MARKER, ROUTES, RETURN_POINT, EXITS, BATTERY_RETURN } from "./mapdata.js";

// ---------- 대피 경로 (server/dispatch.py를 옮긴 것) ----------

// 마커 → 이웃 마커. ROUTES의 entry → loop 첫 마커, loop 한 바퀴, 복귀 지점 → back (양방향)
function evacEdges() {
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
function compass(a, b) {
  const [x1, y1] = MARKERS[a], [x2, y2] = MARKERS[b];
  const dx = x2 - x1, dy = y2 - y1;
  if (Math.abs(dx) >= Math.abs(dy)) return dx > 0 ? "E" : "W";
  return dy > 0 ? "S" : "N";
}

// 대피에서 불 주변을 피하는 값. server/map_config.py의 FIRE_DANGER_HOPS · FIRE_DANGER_PENALTY · FIRE_EXIT_PENALTY와 같게
const FIRE_DANGER_HOPS = 1, FIRE_DANGER_PENALTY = 2000, FIRE_EXIT_PENALTY = 1000;

// 불: null · 마커 하나 · 목록(마커 또는 [a, b] 두 마커 사이 길) → { markers: Set, cut: Set("a-b") }
function fireParts(fire) {
  const markers = new Set(), cut = new Set();
  if (fire == null) return { markers, cut };
  for (const f of Array.isArray(fire) ? fire : [fire]) {
    if (Array.isArray(f)) cut.add([...f].sort((x, y) => x - y).join("-"));
    else markers.add(f);
  }
  return { markers, cut };
}

// 불 하나: 마커면 그대로, 두 마커 사이 길이면 작은 번호부터 [a, b]. 잘못되면 null (서버 dispatch.fire_item은 ValueError)
export function fireItem(f) {
  if (Number.isInteger(f) && f in MARKERS) return f;
  if (Array.isArray(f) && f.length === 2 && f.every(Number.isInteger) && f[0] in MARKERS && evacEdges()[f[0]].has(f[1])) return [...f].sort((a, b) => a - b);
  return null;
}
const FIRE_EVENT_S = 300; // server/map_config.py와 같게. 마커 없이 화재 확정하면 최근 이 초 안의 열린 불꽃 경보 자리를 불로

// 위험 구역: 불난 마커에서 FIRE_DANGER_HOPS 칸 안, 불난 길은 양 끝 마커부터 (불난 마커는 뺌). 서버 dispatch.danger_zone과 같음
export function dangerZone(fire) {
  const { markers, cut } = fireParts(fire);
  const nb = evacEdges();
  const hops = new Map([...markers].map((m) => [m, 0]));
  for (const c of cut) for (const m of c.split("-").map(Number)) if (!hops.has(m)) hops.set(m, 1);
  const q = [...hops.keys()].sort((a, b) => hops.get(a) - hops.get(b));
  while (q.length) {
    const m = q.shift();
    if (hops.get(m) >= FIRE_DANGER_HOPS) continue;
    for (const n of nb[m]) if (!hops.has(n)) { hops.set(n, hops.get(m) + 1); q.push(n); }
  }
  return new Set([...hops].filter(([, h]) => h >= 1).map(([m]) => m));
}

// 마커마다 대피 방향. 서버 plan()과 같은 값: [{ marker, dir, exit, path }] 마커 번호 순.
// 출구에 있으면 dir "here", 갈 수 없거나 불난 마커면 dir "x" · exit null · path []
// 불난 마커 · 길은 못 지나가고, 위험 구역은 지날 때마다 FIRE_DANGER_PENALTY, 위험 구역 출구는 FIRE_EXIT_PENALTY를 더 쳐서 반대편 출구로
export function evacPlan(fire = null, exits = EXITS) {
  const { markers: fires, cut } = fireParts(fire);
  const danger = dangerZone(fire);
  const goals = exits.filter((e) => !fires.has(e));
  const nb = evacEdges();
  const len = (a, b) => Math.hypot(MARKERS[b][0] - MARKERS[a][0], MARKERS[b][1] - MARKERS[a][1]);
  const enter = (m) => (danger.has(m) ? FIRE_DANGER_PENALTY : 0);
  const best = {};
  for (const e of goals) {
    const dist = { [e]: enter(e) }, nxt = { [e]: null };
    const done = new Set();
    for (;;) {
      let m = null;
      for (const k of Object.keys(dist).map(Number)) if (!done.has(k) && (m === null || dist[k] < dist[m])) m = k;
      if (m === null) break;
      done.add(m);
      for (const n of nb[m]) {
        if (fires.has(n) || cut.has([m, n].sort((x, y) => x - y).join("-"))) continue;
        const d = dist[m] + len(m, n) + (m !== e ? enter(m) : 0);
        if (d < (dist[n] ?? Infinity)) [dist[n], nxt[n]] = [d, m];
      }
    }
    const extra = danger.has(e) ? FIRE_EXIT_PENALTY : 0;
    for (const [k, d] of Object.entries(dist)) if (!(k in best) || d + extra < best[k][0]) best[k] = [d + extra, e, nxt];
  }
  return Object.keys(MARKERS).map(Number).sort((a, b) => a - b).map((m) => {
    if (goals.includes(m)) return { marker: m, dir: "here", exit: m, path: [m] };
    if (fires.has(m) || !(m in best)) return { marker: m, dir: "x", exit: null, path: [] };
    const [, e, nxt] = best[m];
    const path = [m];
    while (nxt[path.at(-1)] != null) path.push(nxt[path.at(-1)]);
    return { marker: m, dir: compass(m, path[1]), exit: e, path };
  });
}

export const EVENT_TYPES = ["obstacle", "floor_object", "helmet", "flame"];
export const MODES = ["normal", "evacuate"];

const MARKER_TICKS = 3;     // 마커 하나 지나는 데 걸리는 초
const DRAIN_PER_MARKER = 0.4;
const BLOCK_TICKS = 6;      // 통로 차단이 풀리기까지 초
const EVENT_CHANCE = 1 / 60; // 순찰 중인 로봇 한 대가 1초에 경보를 낼 확률

// 같은 seed면 같은 순서로 움직인다 (시험용)
function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

class FakeRobot {
  constructor(name, { battery, role, rng }) {
    this.name = name;
    this.rng = rng;
    this.battery = battery;
    this.role = role;
    this.marker = DOCK_MARKER;
    this.status = role ? "patrol" : "idle";
    this.path = role ? ROUTES[role].entry.filter((m) => m !== DOCK_MARKER) : [];
    this.wait = 0;          // blocked 남은 초
    this.step = MARKER_TICKS;
    this.before = null;     // 대피 모드 전 상태
    this.sonar = 120;
    this.hold = null;       // 멈춘 이유 (stop · wait · line ...), 없으면 null
    this.dockPhase = role ? "out" : "queue"; // 충전 고리 단계 (edge dock_phase): queue · out · in, 고리 밖이면 null
    this.fault = {};        // 로봇 상태 시험용 고장: { board, cam, undervolt } (fake.healthBad)
  }

  // edge/health.py와 같은 모양. 지금 로봇처럼 AI 모델은 없음(false)
  health() {
    const f = this.fault;
    return {
      board: { ok: !f.board, version: "fake", age_s: f.board ? 5.2 : 0.1, line: 80, sonar_cm: Math.round(this.sonar * 10) / 10, error: f.board ? "no reply" : null,
        ack_ms: f.board ? null : 40, d_gap_ms: f.board ? 5200 : 60 },
      cam: { ok: !f.cam, fps: f.cam ? 0 : 14, age_s: f.cam ? 6.1 : 0.04 },
      model: { ready: false, version: null, ms: 85 },
      pi: { cpu_temp_c: 46.9, cpu_pct: 23, mem_pct: 41, undervolt: !!f.undervolt, throttled: false, loop_ms: 30 },
      web: "http://127.0.0.1:8080",
      floor_web: null,
    };
  }

  state() {
    return {
      marker: this.marker,
      status: this.status,
      role: this.role,
      battery: Math.round(this.battery),
      sonar_cm: Math.round(this.sonar * 10) / 10,
      version: "fake",
      hold: this.hold, // 멈춘 이유, 없으면 null (server/fake_robots.py · edge/agent.py와 같게)
      dock_phase: this.dockPhase,
      health: this.health(),
    };
  }

  // 길 중간에 멈춤: idle로 바뀌고 resume 전에는 안 움직인다 (edge/agent.py 안전 정지·wait 흉내)
  halt(hold = null) {
    this.status = "idle";
    this.wait = 0;
    this.hold = hold;
  }

  resume() {
    if (this.status !== "idle") return;
    this.hold = null;
    if (this.marker !== DOCK_MARKER && this.role) this.status = "patrol";
  }

  // 1초. 내보낼 경보 종류(없으면 null)
  tick() {
    this.sonar = 80 + this.rng() * 60;

    if (this.wait > 0) {
      this.wait -= 1;
      if (this.wait === 0) this.status = "patrol";
      return null;
    }
    if (this.status === "idle" && this.marker === DOCK_MARKER && this.battery < 100) {
      this.battery = Math.min(100, this.battery + 1);
    }
    if (this.status !== "patrol" && this.status !== "dock") return null;

    this.step -= 1;
    if (this.step > 0) return null;
    this.step = MARKER_TICKS;
    this.move();

    if (this.status === "patrol" && this.rng() < EVENT_CHANCE * MARKER_TICKS) {
      const r = this.rng();
      if (r < 0.45) return "obstacle";
      if (r < 0.7) return "floor_object";
      return "helmet"; // 불꽃 감지는 저절로 내지 않음 (fake.emit("flame") · fake.fire로)
    }
    return null;
  }

  move() {
    if (this.path.length === 0) {
      if (this.status === "dock") {
        this.status = "idle";
        this.dockPhase = "queue";
        return;
      }
      const route = ROUTES[this.role];
      if (this.battery <= BATTERY_RETURN && this.marker === route.loop[route.loop.length - 1]) {
        this.status = "dock";
        this.path = [...route.back];
      } else {
        this.path = [...route.loop];
      }
    }
    this.marker = this.path.shift();
    this.dockPhase = this.marker === DOCK_MARKER && this.status === "dock" ? "in" : null;
    this.battery = Math.max(0, this.battery - DRAIN_PER_MARKER);
  }

  // 경보에 붙일 값. 로봇 상태도 같이 바뀐다
  eventFields(type) {
    if (type === "obstacle") {
      this.status = "blocked";
      this.wait = BLOCK_TICKS;
      this.sonar = 12;
      return { sonar_cm: 12, person: this.rng() < 0.3 };
    }
    if (type === "flame") return { flame: true, conf: round2(0.8 + this.rng() * 0.15) };
    return { conf: round2(0.6 + this.rng() * 0.35) };
  }

  setMode(mode) {
    if (mode === "evacuate" && this.status !== "guide") {
      this.before = this.status;
      this.status = "guide";
      this.wait = 0;
    } else if (mode === "normal" && this.status === "guide") {
      this.status = this.before === "guide" || !this.before ? "idle" : this.before;
      if (this.status === "blocked") this.status = "patrol";
      this.before = null;
    }
  }
}

function round2(x) {
  return Math.round(x * 100) / 100;
}

// WebSocket과 같은 모양의 가짜 소켓
class FakeSocket {
  constructor(server) {
    this.server = server;
    this.readyState = 0; // CONNECTING
    this.onopen = null;
    this.onmessage = null;
    this.onclose = null;
    this.onerror = null;
  }

  send() {
    // 화면 → 서버는 HTTP로 한다. 진짜 서버도 소켓으로 온 내용은 버린다.
  }

  close() {
    if (this.readyState >= 2) return;
    this.readyState = 2;
    this.server.defer(() => this._closed(1000, "closed by client"));
  }

  _deliver(msg) {
    if (this.readyState !== 1) return;
    this.onmessage?.({ data: JSON.stringify(msg) });
  }

  _closed(code, reason) {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.server.sockets.delete(this);
    this.onclose?.({ code, reason, wasClean: code === 1000 });
  }
}

export class FakeServer {
  // seed: 같은 값이면 같은 움직임. defer: 소켓 콜백을 미루는 방법 (시험에서 바꿔 끼움)
  constructor({ seed = Date.now(), defer = (fn) => setTimeout(fn, 0), adminPassword = null, past = 0 } = {}) {
    this.adminPassword = adminPassword || null; // 없으면 잠그지 않음 (진짜 서버도 같음)
    this.rng = makeRng(seed);
    this.defer = defer;
    this.mode = "normal";
    this.fires = [];        // 불 전부 (마커 또는 [a, b] 길), 생긴 순서. 서버 #89처럼 대피 중 번지면 더하고 normal이면 비움
    this.events = [];       // 해제 여부와 상관없이 모두
    this.nextId = 1;
    this.sockets = new Set();
    this.timer = null;
    this.robots = {
      A: new FakeRobot("A", { battery: 90, role: "A", rng: this.rng }),
      B: new FakeRobot("B", { battery: 70, role: "B", rng: this.rng }),
      C: new FakeRobot("C", { battery: 100, role: null, rng: this.rng }),
      D: new FakeRobot("D", { battery: 40, role: null, rng: this.rng }),
    };
    this.linkAlerts = {}; // 로봇 이름 → active인 link_alert
    this.halted = false;    // 전체 정지 (POST /fleet/stop)
    this.dockLine = ["C", "D"]; // 충전 고리 줄 (앞부터). 서버 fleet의 dock_line처럼 dock_pos를 센다
    if (past > 0) this._seedPast(past);
  }

  // 1초마다 tick. 브라우저에서 쓸 때 부른다
  start() {
    if (!this.timer) this.timer = setInterval(() => this.tick(), 1000);
    return this;
  }

  stop() {
    clearInterval(this.timer);
    this.timer = null;
  }

  tick() {
    for (const r of Object.values(this.robots)) {
      const type = r.tick();
      if (type) {
        this._addEvent(r, type);
        if (type === "flame") this._spread(r.marker);
      }
      this._push(this._stateMsg(r));
    }
  }

  // ---------- 진짜 서버와 같은 입구 ----------

  socket() {
    const s = new FakeSocket(this);
    this.sockets.add(s);
    this.defer(() => this._open(s));
    return s;
  }

  async fetch(path, opts = {}) {
    const method = (opts.method || "GET").toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : {};
    const admin = !this.adminPassword || (opts.headers ?? {})["X-Admin-Password"] === this.adminPassword;
    const locked = method === "POST" && /^\/(events\/\d+\/check|mode|fleet\/start|fleet\/stop|robots\/)/.test(path);
    if (path === "/admin/check" && method === "GET") {
      return admin ? jsonResponse(200, { ok: true }) : jsonResponse(401, { detail: "관리자 비밀번호가 틀림" });
    }
    if (locked && !admin) return jsonResponse(401, { detail: "관리자 비밀번호가 틀림" });

    if (method === "GET" && /^\/events(\?|$)/.test(path)) {
      const q = new URL(path, "http://fake").searchParams;
      const limit = Math.max(1, Math.min(Number(q.get("limit")) || 50, 500));
      const before = q.has("before") ? Number(q.get("before")) : null;
      const type = q.get("type");
      const list = this.events
        .filter((e) => (before == null || e.id < before) && (!type || e.type === type))
        .sort((a, b) => b.id - a.id)
        .slice(0, limit)
        .map((e) => ({ ...e }));
      return jsonResponse(200, list);
    }

    let m = path.match(/^\/events\/(\d+)\/check$/);
    if (m && method === "POST") {
      const e = this.events.find((x) => x.id === Number(m[1]));
      if (!e) return jsonResponse(404, { detail: "이벤트 없음" });
      // 진짜 서버처럼: body {"false_alarm": true}면 오탐, 없으면 정탐. 이미 닫힌 경보는 그대로
      if (!e.checked) {
        e.checked = true;
        e.checked_at = Date.now() / 1000;
        e.false_alarm = body.false_alarm === true;
      }
      this._push({ ...e });
      return jsonResponse(200, { ...e });
    }
    m = path.match(/^\/robots\/([A-Z])\/cmd$/);
    if (m && method === "POST") {
      const r = this.robots[m[1]];
      if (!r) return jsonResponse(404, { detail: "모르는 로봇" });
      if (body.cmd === "resume" && this.halted) return jsonResponse(409, { detail: "전체 정지 중 (POST /fleet/stop {\"on\": false}로 풀어야 출발)" });
      if (body.cmd === "stop") { if (!this.stopLag) r.halt("stop"); } // stopLag: 서버는 받았지만 로봇이 아직 안 멈춘 때를 흉내
      else if (body.cmd === "resume") r.resume();
      else return jsonResponse(400, { detail: "가짜 서버는 stop · resume만" });
      this._push(this._stateMsg(r));
      return jsonResponse(200, { sent: [{ topic: `potent/${r.name}/cmd`, msg: { cmd: body.cmd } }] });
    }
    if (path === "/fleet/stop" && method === "POST") {
      if (typeof body.on !== "boolean") return jsonResponse(400, { detail: "on은 true · false" });
      this.halted = body.on;
      if (this.halted) {
        // 대피 안내(guide) 중인 로봇은 이미 서 있고 화살표를 띄우므로 stop을 보내지 않는다 (#121 리뷰)
        for (const r of Object.values(this.robots)) {
          if (r.status === "guide") continue;
          r.halt("stop");
          this._push(this._stateMsg(r));
        }
      }
      this._push({ kind: "halt", on: this.halted });
      return jsonResponse(200, { halted: this.halted });
    }
    if (path === "/mode" && method === "POST") {
      if (!MODES.includes(body.mode)) return jsonResponse(400, { detail: "모르는 모드: " + body.mode });
      // fire: 관리자가 화재로 확정한 마커 하나 또는 목록 (목록 안의 [a, b]는 두 마커 사이 길, server #89)
      // 진짜 서버처럼: 지도에 없는 마커 · 안 이어진 길 · 빈 목록, normal에 fire를 주면 400
      let fire = null;
      if (body.fire != null) {
        fire = Array.isArray(body.fire) ? body.fire : [body.fire];
        if (body.mode !== "evacuate" || !fire.length || fire.some((f) => fireItem(f) == null)) {
          return jsonResponse(400, { detail: "모르는 fire: " + JSON.stringify(body.fire) });
        }
      }
      this.setMode(body.mode, fire);
      return jsonResponse(200, { mode: this.mode });
    }
    if (path === "/status" && method === "GET") {
      return jsonResponse(200, {
        mode: this.mode,
        robots: Object.values(this.robots).map((r) => this._stateMsg(r)),
        open_events: this._openEvents(),
      });
    }
    return jsonResponse(404, { detail: "Not Found" });
  }

  // ---------- 시험용 조작 ----------

  emit(type, name) {
    if (!EVENT_TYPES.includes(type)) throw new Error("모르는 경보: " + type);
    const r = this.robots[name] || this._pickRobot();
    const e = this._addEvent(r, type);
    if (type === "flame") this._spread(r.marker);
    return e;
  }

  // 진짜 서버 POST /photos (robot, ts_ms)처럼: 이미 보낸 경보에 사진을 붙여 같은 id로 다시 보냄 (server #85)
  attachPhoto(id, url) {
    const e = this.events.find((x) => x.id === id);
    if (!e) return null;
    e.photo = url;
    this._push({ ...e });
    return e;
  }

  // 사람 호출 (이슈 #39): 로봇이 서버와 끊겨 stopMarker에서 멈춤. linkBack으로 내림
  // 진짜 서버처럼: 멈춘 state(call_human false)가 먼저 오고, 30초 뒤 사람 호출은 link_alert만 온다
  linkLost(name, stopMarker) {
    const r = this.robots[name] || this._pickRobot();
    r.halt("server");
    this._push(this._stateMsg(r));
    r.callHuman = true;
    const msg = { kind: "link_alert", robot: r.name, marker: r.marker, stop_marker: stopMarker ?? r.marker, online: false, active: true };
    this.linkAlerts[r.name] = msg;
    this._push(msg);
    return msg;
  }

  // 마커 못 읽음 정지 (server api.check_no_marker): stop을 걸고 marker_alert. 로봇 state(hold stop)는 그 뒤에
  noMarker(name, quietS = 21) {
    const r = this.robots[name] || this._pickRobot();
    const msg = { kind: "marker_alert", robot: r.name, marker: r.marker, quiet_s: quietS };
    this._push(msg);
    r.halt("stop");
    this._push(this._stateMsg(r));
    return msg;
  }

  dock(name, phase) {
    const r = this.robots[name];
    if (!r) return;
    r.marker = DOCK_MARKER;
    r.hold = null;
    r.dockPhase = phase;
    if (phase === "queue") { r.status = "idle"; r.path = []; }
    else if (phase === "out") { r.status = "patrol"; r.path = r.role ? ROUTES[r.role].entry.filter((m) => m !== DOCK_MARKER) : [12]; }
    else if (phase === "in") { r.status = "dock"; r.path = []; }
    // 줄이 바뀌면 다른 로봇의 dock_pos도 바뀐다 (진짜 서버는 다음 state마다 새 순서를 실음)
    for (const x of Object.values(this.robots)) this._push(this._stateMsg(x));
  }

  drop() {
    for (const s of [...this.sockets]) s._closed(1006, "fake drop");
  }

  linkBack(name) {
    const r = this.robots[name];
    if (!r) return;
    r.callHuman = false;
    delete this.linkAlerts[r.name];
    this._push({ kind: "link_alert", robot: r.name, marker: r.marker, stop_marker: r.marker, online: true, active: false });
    this._push(this._stateMsg(r));
  }

  halt(name, hold = null) {
    const r = this.robots[name] || this._pickRobot();
    r.halt(hold);
    this._push(this._stateMsg(r));
    return r.name;
  }

  resume(name) {
    const r = this.robots[name];
    if (!r) return;
    r.resume();
    this._push(this._stateMsg(r));
  }

  // 로봇 상태 고장 흉내 (콘솔 fake.healthBad("A", "cam")). part: board · cam · undervolt · slow(서버 왕복 650ms). healthOk로 되돌림
  healthBad(name, part) {
    const r = this.robots[name] || this._pickRobot();
    r.fault[part] = true;
    this._push(this._stateMsg(r));
    return r.name;
  }

  healthOk(name) {
    const r = this.robots[name];
    if (!r) return;
    r.fault = {};
    this._push(this._stateMsg(r));
  }

  // 돌려주는 값: 불꽃 감지(flame) 경보. marker: 불난 마커 또는 [a, b] 길 (안 주면 그 로봇의 마커)
  // 이미 대피 중이면 불이 번진 것: 그 자리를 더해 evac을 다시 보냄 (서버 #89)
  fire(name, marker) {
    const r = this.robots[name] || this._pickRobot();
    const e = this._addEvent(r, "flame");
    if (this.mode === "evacuate") this._spread(marker ?? r.marker);
    else this.setMode("evacuate", [marker ?? r.marker]);
    return e;
  }

  // fire: 관리자가 확정한 불 목록 (없으면 null). 진짜 서버(server #89)와 같이
  //   - 대피 중 다시 주면 더함. fire 없이 대피가 되면 최근 FIRE_EVENT_S초 안의 열린 불꽃 경보 마커를 불로
  //   - 대피가 되면 mode 메시지 다음에 evac 메시지. 평상시로 돌아가면 불과 evac은 없어진다
  setMode(mode, fire = null) {
    this.mode = mode;
    for (const r of Object.values(this.robots)) r.setMode(mode);
    this._push({ kind: "mode", mode });
    this.evac = null;
    if (mode !== "evacuate") {
      this.fires = [];
      return;
    }
    for (const f of fire ?? []) this._addFire(f);
    if (!this.fires.length) {
      const since = Date.now() - FIRE_EVENT_S * 1000;
      for (const e of this.events) {
        if (e.type === "flame" && !e.checked && (e.received_ms ?? e.ts * 1000) >= since && e.marker in MARKERS) this._addFire(e.marker);
      }
    }
    this._sendEvac();
  }

  // 불 더하기. 새로 더했으면 true
  _addFire(f) {
    const w = fireItem(f);
    if (w == null || this.fires.some((x) => String(x) === String(w))) return false;
    this.fires.push(w);
    return true;
  }

  // 대피 중 새 자리의 불꽃 경보: 불이 번진 것으로 보고 다시 계산해 보냄
  _spread(where) {
    if (this.mode === "evacuate" && this._addFire(where)) this._sendEvac();
  }

  _sendEvac() {
    const fires = this.fires.map((f) => (Array.isArray(f) ? [...f] : f));
    const first = fires[0] ?? null;
    this.evac = {
      kind: "evac",
      fire: Array.isArray(first) ? first[0] : first, // 처음 불난 마커 (길이면 앞 마커), 서버와 같음
      fires,
      danger: [...dangerZone(fires)].sort((a, b) => a - b),
      exits: [...EXITS],
      arrows: evacPlan(fires),
    };
    this._push(this.evac);
  }

  // ---------- 안쪽 ----------

  _open(s) {
    if (s.readyState !== 0) return;
    s.readyState = 1;
    s.onopen?.({});
    for (const msg of this._snapshot()) s._deliver(msg);
  }

  _snapshot() {
    return [
      ...Object.values(this.robots).map((r) => this._stateMsg(r)),
      { kind: "mode", mode: this.mode },
      { kind: "halt", on: this.halted },
      ...(this.evac ? [this.evac] : []),
      ...this._openEvents(),
      ...Object.values(this.linkAlerts), // 사람 호출: 붙자마자 active인 것 (서버도 같게 보내 달라고 부탁)
    ];
  }

  _openEvents() {
    return this.events.filter((e) => !e.checked).map((e) => ({ ...e }));
  }

  // 줄에 선 로봇만 줄에 남기고, 새로 선 로봇은 맨 뒤로
  _syncDock() {
    const on = (n) => this.robots[n]?.dockPhase === "queue";
    this.dockLine = this.dockLine.filter(on);
    for (const n of Object.keys(this.robots)) if (on(n) && !this.dockLine.includes(n)) this.dockLine.push(n);
  }

  _stateMsg(r) {
    this._syncDock();
    const pos = this.dockLine.indexOf(r.name);
    // rtt_ms: 서버가 계산해 붙이는 왕복 시간 (공통 약속). fake.healthBad(로봇, "slow")면 느리게
    return { kind: "state", robot: r.name, ...r.state(), ...(pos >= 0 ? { dock_pos: pos + 1 } : {}), call_human: !!r.callHuman, online: true, rtt_ms: r.fault.slow ? 650 : 120 };
  }

  _addEvent(r, type, extra = {}) {
    const e = {
      kind: "event",
      id: this.nextId++,
      robot: r.name,
      type,
      ts: Math.floor(Date.now() / 1000),
      // 공통 약속: ts_ms는 Pi가 감지한 순간, received_ms는 서버가 받은 순간 (가짜는 감지 0.3초 뒤 서버, 그 뒤 바로 화면)
      ts_ms: Date.now() - 300,
      received_ms: Date.now() - 50,
      marker: r.marker,
      photo: null,
      ...r.eventFields(type),
      ...extra,
      checked: false,
      checked_at: null, // 닫은 시각(초). 안 닫혔으면 null (PR #23 서버와 같음)
      false_alarm: null, // 오탐으로 닫았으면 true, 정탐이면 false, 안 닫혔으면 null
    };
    this.events.push(e);
    this._push({ ...e });
    return e;
  }

  // 지난 경보 n건: 지난 하루에 걸쳐, 모두 닫혔고 일부는 오탐. 화면에 보내지는 않는다 (GET /events로만 보임)
  _seedPast(n) {
    const types = ["obstacle", "obstacle", "floor_object", "floor_object", "flame", "helmet"];
    const falseRate = { obstacle: 0.15, floor_object: 0.35, flame: 0.2, helmet: 0.25 };
    const names = Object.keys(this.robots);
    const now = Math.floor(Date.now() / 1000);
    for (let i = 0; i < n; i++) {
      const type = types[Math.floor(this.rng() * types.length)];
      const ts = now - Math.floor(((n - i) / n) * 86400) - 600;
      const fields = type === "obstacle" ? { sonar_cm: 12, person: this.rng() < 0.3 }
        : type === "flame" ? { flame: true, conf: 0.86 }
        : { conf: 0.74 };
      this.events.push({
        kind: "event",
        id: this.nextId++,
        robot: names[Math.floor(this.rng() * names.length)],
        type,
        ts,
        marker: 1 + Math.floor(this.rng() * 14),
        photo: null,
        ...fields,
        checked: true,
        checked_at: ts + 60 + Math.floor(this.rng() * 600),
        false_alarm: this.rng() < falseRate[type],
      });
    }
  }

  _pickRobot() {
    const on = Object.values(this.robots).filter((r) => r.status === "patrol");
    const pool = on.length ? on : Object.values(this.robots);
    return pool[Math.floor(this.rng() * pool.length)];
  }

  _push(msg) {
    for (const s of this.sockets) s._deliver(msg);
  }
}

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}
