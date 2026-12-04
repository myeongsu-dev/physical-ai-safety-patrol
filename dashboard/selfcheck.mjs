// 대시보드 셀프 체크. 저장소 맨 위에서: node dashboard/selfcheck.mjs
// 1) js/mapdata.js가 server/map_config.py와 같은지
// 2) 가짜 서버가 진짜 서버와 같은 순서·모양으로 메시지를 보내는지
// 3) 로봇 연결 끊김 판단 (js/store.js)
// 4) 안전 현황 단계와 건수
// 5) 화면 파일(js/app.js)이 오류 없이 돌아가는지

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { MARKERS, ROUTES, DOCK_MARKER, BATTERY_RETURN, RETURN_POINT, EXITS, flameWhere } from "./js/mapdata.js";
import { FakeServer, EVENT_TYPES, evacPlan, dangerZone, fireItem } from "./js/fake.js";
import { createStore, apply, setServer, robotOnline, connectionSummary, safetySummary, openAlerts, robotPlace, robotLabel, evacView, loadHistory, alarmStats, robotStop, robotWaiting, helmetLog, ONLINE_SEC, alertWhere } from "./js/store.js";
import { robotLayer, fireLayer, guideLayer, corridorPoints, MARKER_POS, alertSpot } from "./js/map.js";
import { checkAdmin, withPassword, ADMIN_HEADER } from "./js/auth.js";

// 화면에 오류를 띄우는 catch는 console.error(설명, …, err)로 스택도 남긴다 (공통 로그 규칙 R8).
// 시험에서 일부러 만든 실패가 출력에 섞이지 않게 모아 두고, 끝에서 스택이 남았는지 본다
const loggedErrors = [];
console.error = (...args) => loggedErrors.push(args);

// ---------- 1) 지도 데이터 ----------
function readMapConfig() {
  const code =
    "import json; from server import map_config as m, fleet; " +
    "print(json.dumps({'markers': {k: list(v['xy']) for k, v in m.MARKERS.items()}, " +
    "'routes': m.ROUTES, 'dock': m.DOCK_MARKER, 'ret': m.BATTERY_RETURN, 'online': fleet.ONLINE_SEC, " +
    "'retpt': {k: v['marker'] for k, v in m.RETURN_POINT.items()}, 'exits': getattr(m, 'EXITS', None)}))";
  for (const py of ["python3", "python"]) {
    try {
      return JSON.parse(execFileSync(py, ["-c", code], { encoding: "utf8" }));
    } catch {
      // 다음 이름으로
    }
  }
  return null;
}

const cfg = readMapConfig();
if (cfg) {
  const ours = Object.fromEntries(Object.entries(MARKERS).map(([k, v]) => [k, [...v]]));
  assert.deepEqual(ours, cfg.markers, "mapdata.js MARKERS가 map_config.py와 다름");
  assert.deepEqual(ROUTES, cfg.routes, "mapdata.js ROUTES가 map_config.py와 다름");
  assert.equal(DOCK_MARKER, cfg.dock);
  assert.equal(BATTERY_RETURN, cfg.ret);
  assert.equal(ONLINE_SEC, cfg.online, "store.js ONLINE_SEC가 server/fleet.py와 다름");
  assert.deepEqual(RETURN_POINT, cfg.retpt, "mapdata.js RETURN_POINT가 map_config.py와 다름");
  // EXITS는 PR #23부터. 서버 설정이 아직 다르면 대시보드 CI를 막지 않고 알리기만 한다
  if (cfg.exits && JSON.stringify(cfg.exits) !== JSON.stringify(EXITS)) {
    console.log(`알림: 대피 출구가 다름. 대시보드 ${JSON.stringify(EXITS)}, server/map_config.py ${JSON.stringify(cfg.exits)}`);
  }
} else {
  console.log("python을 못 찾아 지도 비교는 건너뜀");
}

// ---------- 시험용 도구 ----------
// 소켓 콜백을 바로 실행하지 않고 쌓아 두었다가 flush()로 한꺼번에 돌린다
const queue = [];
const flush = () => {
  while (queue.length) queue.shift()();
};
const fake = new FakeServer({ seed: 7, defer: (fn) => queue.push(fn) });

function listen(sock) {
  const got = { open: false, msgs: [], close: null };
  sock.onopen = () => (got.open = true);
  sock.onmessage = (ev) => got.msgs.push(JSON.parse(ev.data));
  sock.onclose = (ev) => (got.close = ev);
  return got;
}

// ---------- 2) 붙자마자 받는 것 ----------
const a = listen(fake.socket());
flush();
assert.ok(a.open);
assert.deepEqual(a.msgs.map((m) => m.kind), ["state", "state", "state", "state", "mode", "halt"], "server #121처럼 mode 다음에 halt");
assert.deepEqual(a.msgs.slice(0, 4).map((m) => m.robot), ["A", "B", "C", "D"]);
for (const m of a.msgs.slice(0, 4)) {
  for (const k of ["marker", "status", "role", "battery", "sonar_cm", "version", "online"]) {
    assert.ok(k in m, `state에 ${k} 없음`);
  }
}
assert.equal(a.msgs[4].mode, "normal");

// 시간이 가면 state가 계속 오고, 순찰 로봇이 움직인다
a.msgs.length = 0;
for (let i = 0; i < 30; i++) fake.tick();
const states = a.msgs.filter((m) => m.kind === "state");
assert.ok(states.length >= 30 * 4 - 10, "state가 1초마다 오지 않음");
assert.ok(states.filter((m) => m.robot === "A").some((m) => m.marker !== DOCK_MARKER), "A가 안 움직임");

// 경보: 모양, 해제하면 같은 id가 checked:true로 다시 옴
a.msgs.length = 0;
for (const t of EVENT_TYPES) fake.emit(t, "A");
const evs = a.msgs.filter((m) => m.kind === "event");
assert.deepEqual(evs.map((e) => e.type), EVENT_TYPES);
for (const e of evs) {
  for (const k of ["id", "robot", "type", "ts", "marker", "photo", "checked"]) assert.ok(k in e, `event에 ${k} 없음`);
  assert.equal(e.checked, false);
}
assert.equal(typeof evs.find((e) => e.type === "obstacle").person, "boolean");
assert.ok(!EVENT_TYPES.includes("heat"), "과열은 빼기로 함 (온도 센서 없음)");

const first = evs[0];
let res = await fake.fetch(`/events/${first.id}/check`, { method: "POST" });
assert.equal(res.status, 200);
const again = a.msgs.filter((m) => m.kind === "event" && m.id === first.id);
assert.equal(again.at(-1).checked, true);
assert.equal((await fake.fetch("/events/9999/check", { method: "POST" })).status, 404);

// 새로 붙으면 해제 안 된 경보만 받는다
const b = listen(fake.socket());
flush();
const openIds = b.msgs.filter((m) => m.kind === "event").map((m) => m.id);
// (앞의 30초 동안 순찰 로봇이 저절로 낸 경보도 섞여 있으므로 방금 보낸 것만 센다)
const mine = new Set(evs.map((e) => e.id));
assert.ok(!openIds.includes(first.id) && openIds.filter((id) => mine.has(id)).length === EVENT_TYPES.length - 1);

// 모드
res = await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate" }) });
assert.equal((await res.json()).mode, "evacuate");
// 진짜 서버처럼 mode 다음에 evac. fire 없이 바꾸면 최근 열린 불꽃 감지 경보 자리를 불로 (server #89)
assert.deepEqual(a.msgs.at(-2), { kind: "mode", mode: "evacuate" });
{
  const flames = [...new Set(fake.events.filter((e) => e.type === "flame" && !e.checked).map((e) => e.marker))];
  assert.ok(flames.length > 0, "앞에서 보낸 불꽃 감지가 열려 있음");
  assert.deepEqual(a.msgs.at(-1), { kind: "evac", fire: flames[0], fires: flames, danger: [...dangerZone(flames)].sort((x, y) => x - y), exits: EXITS, arrows: evacPlan(flames) });
}
const cSock = fake.socket();
const c = listen(cSock);
flush();
assert.deepEqual(c.msgs.filter((m) => m.kind === "mode" || m.kind === "evac").map((m) => m.kind), ["mode", "evac"], "새로 붙어도 evac을 받음");
cSock.close();
fake.tick();
assert.ok(a.msgs.filter((m) => m.kind === "state").slice(-4).every((m) => m.status === "guide"));
assert.equal((await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "x" }) })).status, 400);
await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
assert.ok(!fake._snapshot().some((m) => m.kind === "evac"), "평상시로 돌아가면 evac 없음");


// ---------- 3) 로봇 연결 끊김 ----------
{
  const st = createStore();
  const T = 1_000_000;
  setServer(st, "open", T);
  // 처음 붙었을 때: A·B는 연결, C는 이미 끊긴 채로 옴, D는 서버가 본 적 없음
  apply(st, { kind: "state", robot: "A", marker: DOCK_MARKER, online: true }, T);
  apply(st, { kind: "state", robot: "B", marker: DOCK_MARKER, online: true }, T);
  apply(st, { kind: "state", robot: "C", marker: 7, online: false }, T);
  let sum = connectionSummary(st, T);
  assert.equal(sum.total, 4);
  assert.equal(sum.online, 2);
  assert.deepEqual(sum.robots.filter((r) => !r.online).map((r) => r.name), ["C", "D"]);
  assert.equal(sum.robots.find((r) => r.name === "D").known, false);

  // A만 계속 state를 보내고 B는 멈춤 → ONLINE_SEC(7초)까지는 연결, 넘으면 끊김
  apply(st, { kind: "state", robot: "A", online: true }, T + 4000);
  assert.ok(robotOnline(st, "B", T + ONLINE_SEC * 1000));
  assert.ok(!robotOnline(st, "B", T + ONLINE_SEC * 1000 + 1));
  assert.ok(robotOnline(st, "A", T + ONLINE_SEC * 1000 + 1));
  assert.equal(connectionSummary(st, T + ONLINE_SEC * 1000 + 1000).online, 1);

  // B가 다시 보내면 바로 연결
  apply(st, { kind: "state", robot: "B", online: true }, T + 7000);
  assert.ok(robotOnline(st, "B", T + 7000));

  // 서버가 끊김을 알려 줌 (server/link-status): online:false + seen_ago
  // 보고 있던 중이면 마지막 수신 시각이 남고, seen_ago가 있으면 그걸로 맞춘다
  apply(st, { kind: "state", robot: "B", online: false, seen_ago: 5.5 }, T + 12500);
  assert.ok(!robotOnline(st, "B", T + 12500));
  assert.equal(connectionSummary(st, T + 12500).robots.find((r) => r.name === "B").lastSeen, T + 7000);
  // seen_ago 없이 online:false만 오면, 이 화면이 마지막으로 받은 시각을 그대로 둔다
  apply(st, { kind: "state", robot: "A", online: true }, T + 20000);
  apply(st, { kind: "state", robot: "A", online: false }, T + 26000);
  assert.ok(!robotOnline(st, "A", T + 26000));
  assert.equal(connectionSummary(st, T + 26000).robots.find((r) => r.name === "A").lastSeen, T + 20000);
  // 화면을 새로 열었는데 seen_ago가 있으면 마지막 수신 시각을 알 수 있다
  const st3 = createStore();
  apply(st3, { kind: "state", robot: "C", online: false, seen_ago: 30 }, T);
  assert.equal(connectionSummary(st3, T).robots.find((r) => r.name === "C").lastSeen, T - 30000);
  // state가 다시 오면 연결
  apply(st, { kind: "state", robot: "B", online: true }, T + 27000);
  assert.ok(robotOnline(st, "B", T + 27000));

  // 4대 말고 다른 이름이 오면 함께 센다
  apply(st, { kind: "state", robot: "E", online: true }, T + 7000);
  assert.equal(connectionSummary(st, T + 7000).total, 5);

  // 경보와 모드
  apply(st, { kind: "event", id: 3, type: "flame", checked: false });
  apply(st, { kind: "mode", mode: "evacuate" });
  assert.ok(st.events.has(3) && st.mode === "evacuate");
  apply(st, { kind: "event", id: 3, type: "flame", checked: true });
  assert.ok(!st.events.has(3));
  // 과열은 빼기로 함: 예전 서버 · Pi가 보내도 화면에 넣지 않음 (경보 목록, 기록 모두)
  apply(st, { kind: "event", id: 4, type: "heat", checked: false });
  assert.ok(!st.events.has(4));
  loadHistory(st, [{ id: 4, type: "heat", checked: true }]);
  assert.ok(!st.history.has(4));

  // 가짜 서버 메시지를 그대로 넣으면 4대 모두 연결
  const st2 = createStore();
  const f2 = new FakeServer({ seed: 1, defer: (fn) => queue.push(fn) });
  const s2 = f2.socket();
  s2.onmessage = (ev) => apply(st2, JSON.parse(ev.data), T);
  flush();
  assert.equal(connectionSummary(st2, T).online, 4);
}

// ---------- 4) 안전 현황 ----------
{
  const T = 2_000_000;
  const st = createStore();
  assert.equal(safetySummary(st, T).level, "unknown"); // 서버에 아직 못 붙음
  setServer(st, "open", T);
  for (const r of ["A", "B", "C", "D"]) apply(st, { kind: "state", robot: r, online: true }, T);
  let s = safetySummary(st, T);
  assert.equal(s.level, "safe");
  assert.deepEqual(s.counts, { flame: 0, obstacle: 0, floor: 0 });

  // 안전모 미착용은 단계와 건수에 안 들어감
  apply(st, { kind: "event", id: 1, type: "helmet", checked: false }, T);
  assert.equal(safetySummary(st, T).level, "safe");

  // 통로 차단 · 밟힘 주의 · 불꽃 감지 → 주의, 건수
  apply(st, { kind: "event", id: 2, type: "obstacle", checked: false }, T);
  apply(st, { kind: "event", id: 3, type: "floor_object", checked: false }, T);
  apply(st, { kind: "event", id: 4, type: "flame", checked: false }, T);
  s = safetySummary(st, T);
  assert.equal(s.level, "caution");
  assert.deepEqual(s.counts, { flame: 1, obstacle: 1, floor: 1 });

  // 해제하면 빠짐
  for (const id of [2, 3, 4]) apply(st, { kind: "event", id, checked: true }, T);
  assert.equal(safetySummary(st, T).level, "safe");

  // 로봇 한 대가 끊기면 주의
  for (const r of ["A", "B", "C"]) apply(st, { kind: "state", robot: r, online: true }, T + 9000);
  s = safetySummary(st, T + 9000);
  assert.equal(s.level, "caution");
  assert.equal(s.offline, 1);

  // 불꽃 감지(flame)는 관리자가 화재로 확정하기 전이라 주의. 화재는 대피 모드가 됐을 때만
  for (const r of ["A", "B", "C", "D"]) apply(st, { kind: "state", robot: r, online: true }, T + 9000);
  apply(st, { kind: "event", id: 5, type: "flame", checked: false }, T + 9000);
  assert.equal(safetySummary(st, T + 9000).level, "caution");
  assert.equal(safetySummary(st, T + 9000).counts.flame, 1);
  apply(st, { kind: "mode", mode: "evacuate" });
  assert.equal(safetySummary(st, T + 9000).level, "fire");
  apply(st, { kind: "event", id: 5, checked: true });
  assert.equal(safetySummary(st, T + 9000).level, "fire", "경보를 해제해도 대피 중이면 화재");
  apply(st, { kind: "mode", mode: "normal" });
  assert.equal(safetySummary(st, T + 9000).level, "safe");

  // 최근 경보: 해제 안 된 것만, 새것부터, 안전모 미착용 뺌
  apply(st, { kind: "event", id: 6, type: "obstacle", checked: false });
  apply(st, { kind: "event", id: 7, type: "floor_object", checked: false });
  assert.deepEqual(openAlerts(st).map((e) => e.id), [7, 6]);
  for (let id = 10; id < 20; id++) apply(st, { kind: "event", id, type: "obstacle", checked: false });
  assert.equal(openAlerts(st).length, 5);

  // 서버가 끊기면 확인 불가
  setServer(st, "closed", T + 7000);
  assert.equal(safetySummary(st, T + 7000).level, "unknown");
}

// ---------- 로봇 위치: 카드 글자와 지도 ----------
assert.equal(robotPlace({ marker: 8, status: "patrol", role: "A" }), "A 경로 · 마커 8");
assert.equal(robotPlace({ marker: DOCK_MARKER, status: "idle", role: null }), "충전 스테이션");
assert.equal(robotPlace({ marker: 14, status: "dock" }), "마커 14");
assert.equal(robotPlace({ marker: DOCK_MARKER, status: "idle", dock_phase: "queue", dock_pos: 2 }), "충전 스테이션 2번째");
assert.equal(robotPlace({ marker: null, status: "patrol", dock_phase: "out" }), "충전 스테이션에서 나가는 중");
assert.equal(robotPlace({ marker: DOCK_MARKER, status: "dock", dock_phase: "in" }), "충전 스테이션으로 들어가는 중");
assert.equal(robotPlace(undefined), "-");
// 화면 이름: A~D → MD-A~MD-D, 모르는 이름은 그대로
assert.deepEqual(["A", "B", "C", "D", "E"].map(robotLabel), ["MD-A", "MD-B", "MD-C", "MD-D", "E"]);
assert.deepEqual(Object.keys(MARKER_POS).map(Number), Object.keys(MARKERS).map(Number)); // 지도 마커 번호 = map_config 번호
{
  const svg = robotLayer([
    { name: "A", marker: 8, online: true },
    { name: "B", marker: DOCK_MARKER, online: true },
    { name: "D", marker: DOCK_MARKER, online: false },
    { name: "X", marker: 99, online: true }, // 없는 마커는 안 그림
  ]);
  assert.equal((svg.match(/class="robot"/g) || []).length, 3);
  assert.ok(svg.includes(">A</text>") && svg.includes(">D</text>") && !svg.includes(">X</text>"));
  assert.ok(svg.includes("stroke-dasharray"), "끊긴 로봇은 점선");
  // 같은 마커(충전 스테이션)에 두 대면 x가 다르다
  const xs = [...svg.matchAll(/<rect x="([\d.-]+)" y="[\d.-]+" width="120"/g)].map((m) => Number(m[1]));
  assert.equal(new Set(xs).size, 3);
}

// ---------- 화재 위치와 대피 안내 (서버 evac 메시지) ----------
{
  // 통로 구간: 직선, 꺾이는 곳(줄기), 이어지지 않는 마커
  assert.deepEqual(corridorPoints(5, 6), [MARKER_POS[5], MARKER_POS[6]]);
  assert.deepEqual(corridorPoints(1, 5), [MARKER_POS[1], MARKER_POS[5]], "세로 직선");
  assert.equal(corridorPoints(1, 3), null, "가운데 2번을 지나면 이웃 아님");
  assert.equal(corridorPoints(1, 99), null);
  assert.equal(corridorPoints(1, 1), null);
  // 순찰 경로의 이웃한 마커는 모두 지도 통로로 이어진다 (지도 그림과 순찰 경로가 맞는지)
  for (const [role, r] of Object.entries(ROUTES)) {
    const seqs = [[...r.entry, r.loop[0]], [...r.loop, r.loop[0]], [RETURN_POINT[role], ...r.back]];
    for (const seq of seqs) {
      for (let i = 0; i + 1 < seq.length; i++) {
        if (seq[i] !== seq[i + 1]) assert.ok(corridorPoints(seq[i], seq[i + 1]), `${role} 경로 ${seq[i]}–${seq[i + 1]}가 지도 통로로 안 이어짐`);
      }
    }
  }

  // 가짜 서버 대피 경로 (server/dispatch.py plan과 같은 값. python에 dispatch.plan이 있으면 직접 비교)
  const plan7 = evacPlan(7);
  const N = Object.keys(MARKERS).length;
  assert.equal(plan7.length, N);
  assert.deepEqual(plan7.find((a) => a.marker === 7), { marker: 7, dir: "x", exit: null, path: [] }, "불난 마커는 x");
  assert.ok(plan7.every((a) => !a.path.includes(7)), "불난 마커를 지나지 않음");
  for (const a of plan7) {
    if (a.dir === "x" || a.dir === "here") continue;
    assert.ok(a.path[0] === a.marker && a.path.at(-1) === a.exit && EXITS.includes(a.exit), `${a.marker}번 길이 출구로 안 감`);
  }
  for (const e of EXITS) assert.equal(plan7.find((a) => a.marker === e).dir, "here");
  const [e1, e2] = EXITS;
  assert.ok(evacPlan(e1).every((a) => a.dir === "x" || a.exit === e2), `${e1}번 출구가 불나면 모두 ${e2}번으로`);
  assert.ok(evacPlan(null, [DOCK_MARKER]).every((a) => a.dir === "here" ? a.marker === DOCK_MARKER : a.exit === DOCK_MARKER), "출구를 바꿔 넣을 수 있음");
  for (const f of [null, 7]) {
    for (const a of evacPlan(f)) {
      for (let i = 0; i + 1 < a.path.length; i++) assert.ok(corridorPoints(a.path[i], a.path[i + 1]), `${a.path} 지도 통로로 안 이어짐`);
    }
  }
  try {
    const code = `import json; from server import dispatch; print(json.dumps([dispatch.plan(fire=f, exits=${JSON.stringify(EXITS)}) for f in [None, *range(1, ${N + 1})]]))`;
    const py = JSON.parse(execFileSync("python", ["-c", code], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }));
    [null, ...Array.from({ length: N }, (_, i) => i + 1)].forEach((f, i) => assert.deepEqual(evacPlan(f), py[i], `fire ${f}: dispatch.plan과 다름`));
  } catch (e) {
    if (e instanceof assert.AssertionError) throw e; // dispatch.plan이 없는 서버(PR #23 전)면 건너뜀
  }
  // 불 여러 개 · 두 마커 사이 길 (server #89): plan과 danger_zone 둘 다 서버와 같은지
  {
    const ms = Object.keys(MARKERS).map(Number);
    const roads = ms.flatMap((a) => ms.filter((b) => a < b && fireItem([a, b])).map((b) => [a, b])); // 지도의 모든 길
    const cases = [...roads.map((r) => [r]), [6, 7], [6, [7, 8]], [[6, 7], 12], [5, 9], [3, [12, 13], 15]];
    assert.ok(roads.length > 10 && roads.every((r) => corridorPoints(r[0], r[1])), "길 불 시험 대상이 지도 통로");
    for (const f of cases) assert.ok(evacPlan(f).every((a) => a.path.every((m, i) => i === 0 || !f.some((x) => Array.isArray(x) && x.includes(m) && x.includes(a.path[i - 1])))), `불난 길 ${JSON.stringify(f)}를 지남`);
    let py = null;
    try {
      const code = `import json; from server import dispatch; cs = json.loads('${JSON.stringify(cases)}'); print(json.dumps([[dispatch.plan(fire=f, exits=${JSON.stringify(EXITS)}), sorted(dispatch.danger_zone(f))] for f in cs]))`;
      py = JSON.parse(execFileSync("python", ["-c", code], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }));
    } catch {
      // danger_zone이 없는 서버(#89 전)면 건너뜀
    }
    if (py) cases.forEach((f, i) => {
      assert.deepEqual(evacPlan(f), py[i][0], `fire ${JSON.stringify(f)}: dispatch.plan과 다름`);
      assert.deepEqual([...dangerZone(f)].sort((x, y) => x - y), py[i][1], `fire ${JSON.stringify(f)}: dispatch.danger_zone과 다름`);
    });
  }

  // 화재 층: 마커 둘레, 모르는 마커는 안 그림
  assert.ok(fireLayer(7).includes(`class="fire-marker" cx="${MARKER_POS[7][0]}" cy="${MARKER_POS[7][1]}"`));
  assert.match(fireLayer(7), /화재/);
  assert.equal(fireLayer(null), "");
  assert.equal(fireLayer(99), "");
  // 불 여러 개 (server #89): 마커 불은 원, [a, b] 길 불은 통로를 빨간 선으로, 위험 구역은 주황 점선 원
  {
    const svg2 = fireLayer([6, [7, 8], 99, [6, 8]], [2, 5, 6, 9, 99]);
    assert.equal((svg2.match(/class="fire-marker"/g) || []).length, 1, "마커 불 6만 (99 · 안 이어진 6-8은 버림)");
    assert.equal((svg2.match(/class="fire-path"/g) || []).length, 1);
    assert.ok(svg2.includes(`class="fire-path" points="${corridorPoints(7, 8).map((p) => p.join(",")).join(" ")}"`), "7-8 통로 그대로");
    {
      const [[x1, y1], [x2, y2]] = corridorPoints(7, 8);
      assert.ok(svg2.includes(`class="fire-mid" cx="${(x1 + x2) / 2}" cy="${(y1 + y2) / 2}"`), "7-8 가운데에 불 원");
    }
    assert.equal((svg2.match(/>화재</g) || []).length, 2, "불마다 화재 글자");
    assert.equal((svg2.match(/class="danger-marker"/g) || []).length, 3, "위험 구역 2 · 5 · 9 (불난 6 · 없는 99는 뺌)");
    assert.ok(svg2.indexOf("danger-marker") < svg2.indexOf("fire-marker"), "위험 구역 원을 먼저 깔고 불을 위에");
    assert.equal(fireLayer([6, 6]).match(/class="fire-marker"/g).length, 1, "같은 불은 한 번");
    assert.equal(fireLayer([]), "");
    assert.equal(fireLayer([6, 7]).match(/class="fire-marker"/g).length, 2, "맨 바깥 [6, 7]은 불 두 개 (길이 아님)");
    assert.equal(fireLayer([[6, 7]]).match(/class="fire-path"/g).length, 1, "[[6, 7]]은 6-7 사이 길");
    // 꺾인 통로도 길이 기준 가운데 (12-15는 꺾이지 않으면 그 사이 한가운데)
    for (const [a, b] of [[6, 7], [12, 15]]) {
      const pts = corridorPoints(a, b);
      if (!pts) continue;
      const m = fireLayer([[a, b]]).match(/class="fire-mid" cx="(\d+)" cy="(\d+)"/);
      assert.ok(m, `${a}-${b} 가운데 원`);
      const onSeg = pts.slice(1).some((p, i) => {
        const q = pts[i];
        return Math.min(p[0], q[0]) <= +m[1] && +m[1] <= Math.max(p[0], q[0]) && Math.min(p[1], q[1]) <= +m[2] && +m[2] <= Math.max(p[1], q[1]);
      });
      assert.ok(onSeg, `${a}-${b} 가운데 원이 통로 위`);
    }
  }

  // 대피 층: 화살표는 N·E·S·W만, 같은 통로는 한 번, 출구 표시, 불 아닌 x는 갈 수 없음 표시
  let svg = guideLayer({ fire: 7, exits: EXITS, arrows: plan7 });
  assert.equal((svg.match(/class="guide-arrow"/g) || []).length, N - 1 - EXITS.length, "불난 7(x)과 출구(here) 빼고 마커마다");
  const edges = new Set(plan7.flatMap((a) => a.path.slice(1).map((m, i) => [a.path[i], m].sort((x, y) => x - y).join("-"))));
  assert.equal((svg.match(/class="guide-path"/g) || []).length, edges.size + 2, "같은 통로는 한 번만, 출구 두 곳은 문까지 한 줄씩 더");
  assert.equal((svg.match(/class="guide-exit"/g) || []).length, 2);
  assert.ok(svg.includes("340,553 258,553") && svg.includes("1650,553 1738,553"), "출구에서 비상구 문까지");
  assert.equal(svg.match(/guide-blocked/), null, "불난 마커는 화재 층이 그림");
  {
    const fires = [6, 7];
    const svg3 = guideLayer({ fire: 6, fires, exits: EXITS, arrows: evacPlan(fires) });
    assert.equal(svg3.match(/guide-blocked/), null, "번진 불(7)도 화재 층이 그림, x 표시 없음");
  }
  svg = guideLayer({ fire: null, exits: EXITS, arrows: [{ marker: 6, dir: "W", exit: 5, path: [6, 5] }, { marker: 3, dir: "x", exit: null, path: [] }] });
  assert.ok(svg.includes("340,553 258,553"), "비상구 1 옆 출구는 문까지");
  assert.ok(svg.includes("1650,553 1738,553"), "비상구 2 옆 출구는 문까지");
  assert.equal((svg.match(/guide-blocked/g) || []).length, 1, "갈 수 없는 마커");
  svg = guideLayer({ exits: [], arrows: [{ marker: 99, dir: "N" }, { marker: 3, dir: "Q" }, { marker: 2, dir: "here", path: [2, 13] }] });
  assert.equal(svg, "", "없는 마커·모르는 방향·이어지지 않는 길은 안 그림");
  assert.equal(guideLayer(null), "");

  // 화면에 넘길 값: 대피 모드일 때 받은 evac만. 불꽃 감지 경보로는 그리지 않는다
  const st = createStore();
  apply(st, { kind: "event", id: 1, robot: "A", type: "flame", marker: 5, checked: false });
  assert.equal(evacView(st), null);
  apply(st, { kind: "mode", mode: "evacuate" });
  assert.equal(evacView(st), null, "evac이 오기 전");
  apply(st, { kind: "evac", fire: 7, exits: EXITS, arrows: plan7 });
  assert.deepEqual(evacView(st), { fire: 7, fires: [7], danger: [], exits: EXITS, arrows: plan7 }, "fires가 없는 예전 서버면 fire 하나로");
  // server #89: fires(불 전부, 마커 또는 [a, b] 길) · danger(위험 구역). 이상한 칸은 버림
  apply(st, { kind: "evac", fire: 6, fires: [6, [7, 8], "x", [1], 3.5], danger: [2, 5, "7", 12], exits: EXITS, arrows: plan7 });
  assert.deepEqual(evacView(st), { fire: 6, fires: [6, [7, 8]], danger: [2, 5, 12], exits: EXITS, arrows: plan7 });
  apply(st, { kind: "mode", mode: "normal" });
  assert.equal(evacView(st), null);
  assert.equal(st.evac, null, "평상시로 돌아가면 지움");
  apply(st, { kind: "mode", mode: "evacuate" });
  apply(st, { kind: "evac", fire: null, exits: "?", arrows: null });
  assert.deepEqual(evacView(st), { fire: null, fires: [], danger: [], exits: [], arrows: [] }, "이상한 값은 빈 값으로");
}

// ---------- 5) 화면 파일이 오류 없이 돌아가는지 ----------
// 브라우저 대신 아주 작은 가짜 document를 두고 js/app.js를 ?fake로 불러 본다
const realSetInterval = globalThis.setInterval;
const tickWait = (ms = 0) => new Promise((r) => setTimeout(r, ms));

// search: 주소 뒤 ?… 부분. 같은 app.js를 두 번 띄우려고 import 주소에 tag를 붙인다
// login: 관리자 잠금 시험용. app.js가 비밀번호를 기다리는 동안 부른다 (el을 받음)
async function bootApp(search, tag, { login } = {}) {
  const els = {};
  const el = (id) =>
    (els[id] ??= {
      id, className: "", textContent: "", innerHTML: "", hidden: false,
      querySelector(sel) { return el(id + " " + sel); },
      setAttribute(k, v) { this[k] = v; },
    });
  const timers = [];
  let onClick = null;
  const onPointer = [];
  const onPointerUp = [];
  globalThis.document = {
    getElementById: el,
    addEventListener: (type, fn) => {
      if (type === "click") onClick = fn;
      if (type === "pointerdown") onPointer.push(fn);
      if (type === "pointerup") onPointerUp.push(fn);
    },
  };
  globalThis.location = { search, protocol: "http:", host: "localhost" };
  globalThis.window = globalThis;
  globalThis.setInterval = (fn, ms) => { const t = realSetInterval(fn, ms); timers.push(t); return t; };
  const loading = import(`./js/app.js?${tag}`);
  if (login) await login(el);
  await loading;
  await tickWait(20); // 가짜 소켓이 열리고 첫 묶음이 오기까지
  const fakeServer = globalThis.fake;
  return {
    el,
    fake: fakeServer,
    // data-… 속성이 붙은 버튼을 누른 것처럼
    click: async (dataset) => {
      onClick?.({ target: { closest: () => ({ dataset }) } });
      await tickWait();
    },
    hasClick: () => onClick !== null,
    // 화면을 한 번 누름 (브라우저가 소리를 허락하는 때)
    pointer: (ev = {}) => onPointer.forEach((fn) => fn(ev)),
    pointerUp: () => onPointerUp.forEach((fn) => fn({})),
    stop: () => {
      fakeServer.stop();
      timers.forEach(clearInterval);
      globalThis.setInterval = realSetInterval;
    },
  };
}

// ---------- 누르는 처리가 있는 data-… 는 모두 click의 closest 목록에 있어야 함 ----------
{
  const src = (await import("node:fs")).readFileSync(new URL("./js/app.js", import.meta.url), "utf8");
  const list = src.match(/closest\?\.\(\s*"([^"]+)"/)[1];
  const kebab = (k) => k.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());
  const used = new Set([...src.matchAll(/if \(t\.dataset\.(\w+)\)/g)].map((m) => m[1]));
  assert.ok(used.has("themeToggle") && used.size > 10);
  for (const k of used) assert.ok(list.includes(`[data-${kebab(k)}]`), `closest 목록에 [data-${kebab(k)}] 없음`);
}

{
  const app = await bootApp("?fake", "basic");
  const { el } = app;
  // 기본 화면의 관리자 화면 버튼: ?fake는 두고 admin을 붙인다
  assert.equal(el("view-switch").textContent, "관리자모드");
  assert.equal(el("view-switch").href, "./?fake&admin");
  // 다크 모드 버튼: 누르면 해 아이콘 · "밝은 화면으로", 다시 누르면 달 · "다크 모드"
  assert.equal(el("theme").title, "다크 모드");
  await app.click({ themeToggle: "1" });
  assert.equal(el("theme").title, "밝은 화면으로");
  assert.equal(el("theme")["aria-pressed"], "true");
  assert.equal(el("theme")["aria-label"], "다크 모드", "스크린리더 이름은 고정, 켜짐은 aria-pressed");
  assert.match(el("theme").innerHTML, /<circle/);
  await app.click({ themeToggle: "1" });
  assert.equal(el("theme").title, "다크 모드");
  assert.equal(el("theme")["aria-pressed"], "false");
  assert.equal(el("conn-status .value").textContent, "연결 정상 · 로봇 4/4");
  assert.equal(el("robot-list").innerHTML, ""); // 로봇 현황 카드는 관리자 화면에만 (칸은 HTML에서 hidden 그대로)
  assert.equal(el("mode").textContent, "평상시");
  assert.equal(el("evacuate").hidden, true);
  globalThis.fake.fire("A");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(el("mode").textContent, "대피");
  assert.equal(el("evacuate").hidden, false);
  assert.equal(el("level").textContent, "화재");
  // 요약 줄: 기본 화면은 경보 3칸만 (로봇 칸 없음, 과열은 뺌). 로봇이 보낸 불꽃 감지
  assert.ok(!el("kpis").innerHTML.includes("과열"));
  assert.equal((el("kpis").innerHTML.match(/class="kpi-label"/g) || []).length, 3);
  assert.match(el("kpis").innerHTML, /<span class="kpi-label">불꽃 감지<\/span><b>1<\/b>/);
  assert.match(el("kpis").innerHTML, /<span class="kpi-label">통로 차단<\/span><b>0<\/b>/);
  assert.ok(!el("kpis").innerHTML.includes("순찰 중"));
  assert.match(el("alerts").innerHTML, /불꽃 감지/);
  assert.ok(!/>화재</.test(el("alerts").innerHTML), "경보 목록에 화재라고 쓰지 않음");
  globalThis.fake.tick();
  assert.equal(el("robot-list").innerHTML, "");
  assert.equal(el("map .robots").innerHTML, ""); // 기본 화면에는 로봇 위치 없음
  // 화재 위치·대피 안내: 서버가 대피로 바꾸면 evac도 오고, 기본 화면에도 그린다
  assert.match(el("map .fire").innerHTML, /화재/);
  assert.equal((el("map .guides").innerHTML.match(/class="guide-exit"/g) || []).length, 2);
  // 대피 중 다른 자리의 불꽃 감지 = 불이 번짐 (server #89): 처음 불과 7번 모두 그리고 대피 길을 다시 그림
  const firstFire = globalThis.fake.evac.fires[0];
  const placed = globalThis.fake.fire("B", 7);
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(el("map .fire").innerHTML.includes(`cx="${MARKER_POS[7][0]}" cy="${MARKER_POS[7][1]}"`));
  assert.ok(el("map .fire").innerHTML.includes(`cx="${MARKER_POS[firstFire][0]}" cy="${MARKER_POS[firstFire][1]}"`), "처음 불도 그대로");
  const fireCount = new Set([firstFire, 7]).size;
  assert.equal((el("map .guides").innerHTML.match(/class="guide-arrow"/g) || []).length, globalThis.fake.evac.arrows.filter((a) => "NESW".includes(a.dir) && a.dir.length === 1).length);
  assert.ok(globalThis.fake.evac.arrows.filter((a) => a.dir === "x").length >= fireCount, "불난 마커는 x");
  if (firstFire !== 7) assert.match(el("map .fire").innerHTML, /class="danger-marker"/);
  await globalThis.fake.fetch(`/events/${placed.id}/check`, { method: "POST" });
  await globalThis.fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(el("map .fire").innerHTML, "");
  assert.equal(el("map .guides").innerHTML, "");
  // fire 없이 대피로 바꾸면 서버는 최근 열린 불꽃 감지 자리를 불로 봄 (server #89)
  await globalThis.fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate" }) });
  await new Promise((r) => setTimeout(r, 0));
  {
    const open = new Set(globalThis.fake.events.filter((x) => x.type === "flame" && !x.checked).map((x) => x.marker));
    assert.ok(open.size > 0);
    assert.deepEqual(new Set(globalThis.fake.evac.fires), open);
    assert.equal((el("map .fire").innerHTML.match(/class="fire-marker"/g) || []).length, open.size);
  }
  await globalThis.fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  globalThis.fake.fire("A"); // 아래 지도 확인은 대피 중 그대로
  // 지도: 마커 전부, 구역 5개, 경보·로봇 표시는 없음
  const svg = el("map").innerHTML;
  assert.equal(el("map").viewBox, "40 40 1920 1560");
  for (const n of Object.keys(MARKERS)) assert.ok(svg.includes(`>${n}</text>`), `지도에 마커 ${n} 없음`);
  assert.deepEqual(Object.keys(MARKER_POS), Object.keys(MARKERS), "지도 그림(map.js)과 지도 데이터(mapdata.js)의 마커가 같음");
  for (const z of ["A1", "A2", "A3", "B1", "B2"]) assert.ok(svg.includes(`>${z}</text>`), `지도에 구역 ${z} 없음`);
  assert.ok(svg.includes("비상구 1") && svg.includes("비상구 2") && svg.includes("충전 스테이션"));
  assert.ok(!/화재|통로 차단|밟힘/.test(svg));
  assert.match(el("time").textContent, /^\d\d:\d\d:\d\d$/);
  // 기본 화면: 새 경보에 팝업이 저절로 뜨지 않음. 최근 경보 · 요약 칸을 누르면 위치만 보이는 팝업 (사진 · 버튼 없음)
  assert.equal(el("popup").hidden, true);
  const firstId = el("alerts").innerHTML.match(/data-alert="(\d+)"/)[1];
  await app.click({ alert: firstId });
  assert.equal(el("popup").hidden, false);
  assert.match(el("popup").innerHTML, /popup-body where-only/);
  assert.match(el("popup").innerHTML, /mini-map/);
  assert.ok(!/data-check|class="photo|<dl class="fields"/.test(el("popup").innerHTML), "사진 · 버튼 · 값 없음");
  assert.match(el("popup").innerHTML, />닫기<\/button>/);
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);
  // 요약 칸: 불꽃 감지가 여러 건이면 모두 팝업으로 한 번에 (기본 화면도 같음)
  await app.click({ kpi: "flame" });
  assert.match(el("popup").innerHTML, /불꽃 감지 경보/);
  assert.match(el("popup").innerHTML, /대기 중인 팝업 \d+건/);
  assert.ok(!el("popup").innerHTML.includes("data-check"));
  await app.click({ popupClose: "1" });
  app.stop();
}

// ---------- 6) 관리자 화면: 탭, 요약 줄, 눌러서 팝업으로 보고 경보 해제 ----------
{
  const app = await bootApp("?fake&admin", "admin");
  const { el, fake } = app;
  assert.match(el("alerts").innerHTML, /남은 경보가 없습니다/);
  // 로봇 현황 카드 4대
  assert.equal(el("robot-panel").hidden, false);
  assert.equal((el("robot-list").innerHTML.match(/<li /g) || []).length, 4);
  for (const n of ["MD-A", "MD-B", "MD-C", "MD-D"]) assert.ok(el("robot-list").innerHTML.includes(`>${n}</span>`));
  // 로봇 카드 맨 아래 프로그램 버전 (가짜 로봇은 "fake")
  assert.equal((el("robot-list").innerHTML.match(/<div class="version">버전 fake<\/div>/g) || []).length, 4);

  // 탭: 처음은 실시간 관제, 기록 탭으로 바꿀 수 있음
  assert.equal(el("tabs").hidden, false);
  assert.equal(el("records-side").hidden, false);
  assert.equal(el("shell").className, "shell has-tabs tab-live");
  await app.click({ tab: "records" });
  assert.equal(el("shell").className, "shell has-tabs tab-records");
  await app.click({ tab: "live" });
  assert.equal(el("shell").className, "shell has-tabs tab-live");

  // 요약 줄: 로봇 3칸(4대를 나눠 담음) + 경보 4칸
  const kpi = (label) => Number(el("kpis").innerHTML.match(new RegExp(`<span class="kpi-label">${label}</span><b>(\\d+)</b>`))[1]);
  assert.equal(kpi("순찰 중") + kpi("충전 스테이션") + kpi("확인 필요"), 4);
  assert.equal(kpi("충전 스테이션"), 2); // C · D는 처음에 충전 스테이션에서 대기
  assert.equal(kpi("통로 차단"), 0);
  assert.ok(!el("kpis").innerHTML.includes("data-kpi"), "0건이면 누를 수 없음");

  // 경보 (화면을 연 직후라 저절로 뜨지 않음) → 요약 칸 · 실시간 관제 탭 숫자, 눌러서 팝업
  const ob = fake.emit("obstacle", "A");
  await tickWait();
  assert.equal(el("popup").hidden, true);
  assert.equal(kpi("통로 차단"), 1);
  assert.match(el("kpis").innerHTML, /class="kpi warn kpi-btn" data-k="obstacle" data-kpi="obstacle"/);
  assert.equal(el("tab-badge").textContent, 1);
  assert.equal(el("tab-badge").hidden, false);
  await app.click({ kpi: "obstacle" });
  let d = el("popup").innerHTML;
  assert.equal(el("popup").hidden, false);
  assert.match(d, /통로 차단 경보/);
  assert.match(d, /사진 없음/); // 가짜 로봇은 사진이 없다
  assert.match(d, new RegExp(`data-check="${ob.id}"`));
  assert.match(d, /<dt>사람<\/dt>/);
  assert.match(d, /<dt>로봇<\/dt><dd>MD-A<\/dd>/);
  assert.match(d, /닫기 \(위 요약 칸이나 최근 경보를 누르면 다시 볼 수 있음\)/);
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);

  // 최근 경보를 눌러도 팝업
  const floor = fake.emit("floor_object", "B");
  await tickWait();
  await app.click({ alert: String(floor.id) });
  d = el("popup").innerHTML;
  assert.match(d, /밟힘 주의 경보/);
  assert.match(d, /<dt>신뢰도<\/dt>/);
  // 경보 해제 → 서버에 보내고, 눌러서 연 팝업도 닫히고, 목록에서 빠짐
  await app.click({ check: String(floor.id) });
  await tickWait();
  assert.equal(fake.events.find((e) => e.id === floor.id).checked, true);
  assert.equal(el("popup").hidden, true);
  assert.ok(!el("alerts").innerHTML.includes(`data-alert="${floor.id}"`));

  // 같은 종류가 여러 건이면 모두 팝업으로 한 번에 (먼저 온 것부터). X로 다음 것, 오탐으로 해제해도 닫힘
  const ob2 = fake.emit("obstacle", "B");
  await tickWait();
  await app.click({ kpi: "obstacle" });
  assert.equal(el("popup").hidden, false);
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${ob.id}"`));
  assert.match(el("popup").innerHTML, /대기 중인 팝업 1건/);
  await app.click({ popupClose: "1" });
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${ob2.id}"`));
  await app.click({ check: String(ob2.id), falseAlarm: "1" });
  await tickWait();
  assert.equal(fake.events.find((e) => e.id === ob2.id).false_alarm, true);
  assert.equal(el("popup").hidden, true);

  // 불꽃 감지: 다른 경보처럼 바로 해제. 관리자가 화재 확정을 누르지 않으면 대피 모드는 안 됨
  const flame = fake.emit("flame", "C");
  await tickWait();
  await app.click({ kpi: "flame" });
  assert.match(el("popup").innerHTML, /불꽃 감지 경보/);
  assert.equal(el("evacuate").hidden, true);
  await app.click({ check: String(flame.id) });
  await tickWait();
  assert.equal(fake.events.find((e) => e.id === flame.id).checked, true);

  // 경보 해제를 못 보내면 팝업에 알려 준다 (없는 경보 번호 → 404)
  const obId = ob.id;
  fake.events.find((e) => e.id === obId).id = 9999; // 서버 쪽에서만 번호가 바뀐 것처럼
  await app.click({ alert: String(obId) });
  await app.click({ check: String(obId) });
  await tickWait();
  assert.match(el("popup").innerHTML, /경보 해제를 보내지 못했습니다 \(서버 응답 404\)/);
  await app.click({ popupClose: "1" });

  // 지도에 로봇 위치 (화면 이름으로)
  // 대기 로봇 C, D는 충전 고리 줄 자리에 (가짜 서버도 dock_phase queue · dock_pos를 보냄)
  assert.equal((el("map .robots").innerHTML.match(/class="robot( robot-dock)?"/g) || []).length, 4);
  assert.equal((el("map .robots").innerHTML.match(/robot-dock/g) || []).length, 2);
  assert.ok(el("map .robots").innerHTML.includes(">MD-A</text>"));
  app.stop();
}

// ---------- 7) 경보음 ----------
// 소리를 내는 대신 삐 소리를 몇 번 냈는지 센다
let beeps = 0;
class FakeAudioContext {
  currentTime = 0;
  destination = {};
  resume() {}
  createOscillator() {
    return { frequency: {}, connect() {}, start() { beeps += 1; }, stop() {} };
  }
  createGain() {
    return { gain: {}, connect() {} };
  }
}
{
  const { createAlarm } = await import("./js/sound.js");
  const a = createAlarm(FakeAudioContext);
  assert.equal(a.play("evacuate"), 0); // 켜기 전에는 소리 안 남
  assert.ok(await a.enable());
  assert.equal(a.play("evacuate"), 3);
  assert.equal(a.play("obstacle"), 2);
  assert.equal(a.play("flame"), 2); // 불꽃 감지는 밟힘 주의보다 높게 2번
  assert.equal(a.play("floor_object"), 1);
  a.disable();
  assert.equal(a.play("evacuate"), 0);
  assert.equal(a.play("flame", { force: true }), 2, "꺼져 있어도 force면 소리");
  const b = createAlarm(FakeAudioContext);
  assert.equal(b.play("flame", { force: true }), 0, "화면을 한 번도 안 눌렀으면 소리 장치가 없음");
  b.unlock();
  assert.equal(b.enabled, false, "unlock은 경보음을 켜지 않음");
  assert.equal(b.play("flame", { force: true }), 2);
  assert.equal(b.play("obstacle"), 0, "다른 경보는 꺼져 있으면 소리 없음");
  assert.equal(createAlarm(undefined).supported, false);
}

// ---------- 8) 관리자 화면: 경보 팝업 (4종 모두), 경보음 ----------
{
  globalThis.AudioContext = FakeAudioContext;
  const app = await bootApp("?fake&admin", "popup");
  const { el, fake } = app;
  await tickWait(550); // 화면을 연 직후의 첫 묶음 시간이 지나야 새 경보로 친다

  // 경보음 켜기 버튼
  assert.ok(el("sound").title.startsWith("경보음 켜기") && el("sound").innerHTML.includes("M3 3l18 18"), "꺼져 있으면 사선 아이콘");
  await app.click({ sound: "1" });
  assert.ok(el("sound").title === "경보음 끄기" && !el("sound").innerHTML.includes("M3 3l18 18"));
  beeps = 0;

  // 통로 차단 → 팝업 + 경보음 2번
  const ob = fake.emit("obstacle", "A");
  await tickWait();
  assert.equal(el("popup").hidden, false);
  assert.match(el("popup").innerHTML, /통로 차단 경보/);
  assert.match(el("popup").innerHTML, /mini-map/);
  assert.match(el("popup").innerHTML, /stroke="#ff4d4d"/); // 작은 지도에 위치 표시
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${ob.id}"`));
  assert.equal(beeps, 2);
  assert.match(el("popup").innerHTML, /<div class="photo none">사진 없음<\/div>/);

  // 사진이 경보 뒤에 같은 id로 붙어 옴 (server #85): 떠 있는 팝업에 바로 보이고, 팝업 · 경보음은 다시 안 남
  fake.attachPhoto(ob.id, "/photos/A_1201_120000.jpg");
  await tickWait();
  assert.match(el("popup").innerHTML, /<img src="\/photos\/A_1201_120000.jpg"/);
  assert.ok(!el("popup").innerHTML.includes("대기 중인 팝업"), "같은 경보가 대기 줄에 다시 들어가지 않음");
  assert.equal(beeps, 2);

  // 밟힘 주의 → 경보음 1번, 팝업은 통로 차단 다음으로 대기
  fake.emit("floor_object", "B");
  await tickWait();
  assert.equal(beeps, 3);
  assert.match(el("popup").innerHTML, /통로 차단 경보/);
  assert.match(el("popup").innerHTML, /대기 중인 팝업 1건/);
  await app.click({ popupClose: "1" });
  assert.match(el("popup").innerHTML, /밟힘 주의 경보/);
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);

  // 불꽃 감지 → 팝업 + 높은 경보음 2번. 대피 모드는 아님
  fake.emit("flame", "C");
  await tickWait();
  assert.equal(beeps, 5);
  assert.match(el("popup").innerHTML, /불꽃 감지 경보/);
  assert.equal(el("evacuate").hidden, true);
  // 불꽃 감지 팝업에만 화재 확정 버튼
  const flameId = el("popup").innerHTML.match(/data-fire="(\d+)"/)[1];
  assert.ok(!el("popup").innerHTML.includes("data-sure"), "처음에는 묻기 전");
  await app.click({ fire: flameId });
  assert.match(el("popup").innerHTML, /불을 확인했나요/);
  await app.click({ fireCancel: "1" });
  assert.ok(!el("popup").innerHTML.includes("불을 확인했나요"));
  await app.click({ popupClose: "1" });

  // 밟힘 주의 → 팝업 + 경보음 1번
  fake.emit("floor_object", "D");
  await tickWait();
  assert.equal(beeps, 6);
  assert.match(el("popup").innerHTML, /밟힘 주의 경보/);
  await app.click({ popupClose: "1" });
  assert.ok(!el("alerts").innerHTML.includes("blink"), "깜빡임 없음");

  // 기록 탭을 보고 있어도 팝업 · 경보음
  await app.click({ tab: "records" });
  fake.emit("obstacle", "B");
  await tickWait();
  assert.equal(beeps, 8);
  assert.match(el("popup").innerHTML, /통로 차단 경보/);
  await app.click({ popupClose: "1" });
  await app.click({ tab: "live" });

  // 화재 확정(대피 모드로 바꿈) → 불꽃 감지 2 + 대피 3, 대피 띠에 "경보음 멈춤"
  beeps = 0;
  fake.fire("D");
  await tickWait();
  assert.equal(beeps, 2 + 3);
  assert.equal(el("evacuate").hidden, false);
  assert.match(el("evacuate-actions").innerHTML, /data-evac-mute="1"/);
  await app.click({ evacMute: "1" });
  assert.ok(!el("evacuate-actions").innerHTML.includes("data-evac-mute"));
  await app.click({ popupClose: "1" });
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await tickWait();

  // 팝업이 여러 개면 차례로
  fake.emit("obstacle", "A");
  fake.emit("obstacle", "B");
  await tickWait();
  assert.match(el("popup").innerHTML, /대기 중인 팝업 1건/);
  await app.click({ popupClose: "1" });
  assert.match(el("popup").innerHTML, /통로 차단 경보/);
  assert.ok(!el("popup").innerHTML.includes("대기 중인 팝업"));
  await app.click({ popupClose: "1" });

  // 경보음 끄기 → 소리 안 남. 불꽃 감지와 대피는 꺼져 있어도 남
  await app.click({ sound: "1" });
  beeps = 0;
  fake.emit("obstacle", "D");
  await tickWait();
  assert.equal(beeps, 0);
  fake.emit("flame", "A");
  await tickWait();
  assert.equal(beeps, 2, "경보음을 꺼도 불꽃 감지 소리는 남");
  beeps = 0;
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate" }) });
  await tickWait();
  assert.equal(beeps, 3, "경보음을 꺼도 대피 소리는 남");
  await app.click({ evacMute: "1" });
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await tickWait();

  app.stop();
  delete globalThis.AudioContext;
}

// ---------- 옆 팝업 (넓은 화면 · 실시간 관제 탭) ----------
// 사진 · 위치 글 · 버튼만 (작은 지도 · 값 없음), 큰 지도에 경보 위치, 뒤 화면을 막지 않음.
// 기록 탭으로 가면 가운데 팝업 (작은 지도 · 값, 뒤 화면 막음). 위 시험들은 matchMedia가 없어 가운데 팝업
{
  globalThis.matchMedia = (q) => ({ matches: q === "(min-width: 901px)" });
  const app = await bootApp("?fake&admin", "dock");
  const { el, fake } = app;
  const bodyClass = new Set();
  globalThis.document.body = { classList: { toggle: (c, on) => (on ? bodyClass.add(c) : bodyClass.delete(c)) } };
  el("shell").inert = false; // setInert는 inert가 있는 칸만 바꾼다
  el("viewer").hidden = true; // index.html처럼 사진 보기는 닫힌 채로 시작
  await tickWait(550);

  const ob = fake.emit("obstacle", "A");
  await tickWait();
  let html = el("popup").innerHTML;
  assert.equal(el("popup").hidden, false);
  assert.equal(el("popup").className, "popup-wrap docked");
  assert.ok(bodyClass.has("popup-docked"), "탭 칸을 넓힘");
  assert.ok(!/mini-map|<dl class="fields"/.test(html), "옆 팝업은 작은 지도 · 값 없음");
  assert.match(html, /class="popup-where"/);
  assert.match(html, /class="popup-actions"/);
  assert.match(html, new RegExp(`data-check="${ob.id}"`));
  assert.match(html, /aria-modal="false"/);
  assert.match(html, /class="popup-x"[^>]*aria-label="닫기"><svg/, "닫기는 X 아이콘");
  assert.match(el("map .alert-spot").innerHTML, /stroke="#ff4d4d"/, "큰 지도에 경보 위치");
  assert.equal(el("shell").inert, false, "뒤 화면을 막지 않음");

  // 기록 탭: 가운데 팝업, 큰 지도 표시는 지움
  await app.click({ tab: "records" });
  html = el("popup").innerHTML;
  assert.equal(el("popup").className, "popup-wrap");
  assert.ok(!bodyClass.has("popup-docked"));
  assert.match(html, /mini-map/);
  assert.match(html, /<dl class="fields"/);
  assert.match(html, /aria-modal="true"/);
  assert.equal(el("map .alert-spot").innerHTML, "");
  assert.equal(el("shell").inert, true, "가운데 팝업은 뒤 화면을 막음");

  // 실시간 관제로 돌아오면 다시 옆 팝업. 닫으면 표시도 같이 지움
  await app.click({ tab: "live" });
  assert.equal(el("popup").className, "popup-wrap docked");
  assert.equal(el("shell").inert, false);
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);
  assert.equal(el("popup").className, "popup-wrap");
  assert.ok(!bodyClass.has("popup-docked"));
  assert.equal(el("map .alert-spot").innerHTML, "");

  // 위치 글은 마커 번호와 로봇만 (구역 · 자리 이름 없음)
  fake.emit("obstacle", "B");
  await tickWait();
  html = el("popup").innerHTML;
  assert.match(html, /<span class="where-main">마커 \d+<\/span> <span class="where-robot">MD-B<\/span>/);
  assert.ok(!/ 앞<| 옆<|갈림길|출입구/.test(html), "자리 이름 없음");

  // -: 대기 중인 팝업까지 모두 닫는다. 경보는 열린 채, 새 경보는 다시 뜸
  fake.emit("floor_object", "C");
  await tickWait();
  assert.ok(el("popup").innerHTML.includes('<span class="queue-count">대기 1건</span>'), "옆 팝업은 짧게");
  assert.match(el("popup").innerHTML, /class="popup-x popup-min" data-popup-min="1" aria-label="팝업 모두 닫기"/);
  await app.click({ popupMin: "1" });
  assert.equal(el("popup").hidden, true);
  assert.ok(!bodyClass.has("popup-docked"));
  assert.equal(el("map .alert-spot").innerHTML, "");
  fake.emit("obstacle", "D");
  await tickWait();
  assert.equal(el("popup").hidden, false, "새 경보는 다시 뜸");
  await app.click({ popupMin: "1" });

  // 좁은 화면이면 실시간 관제 탭이어도 가운데 팝업
  globalThis.matchMedia = () => ({ matches: false });
  fake.emit("floor_object", "B");
  await tickWait();
  assert.equal(el("popup").hidden, false);
  assert.equal(el("popup").className, "popup-wrap");
  assert.match(el("popup").innerHTML, /mini-map/);

  app.stop();
  delete globalThis.matchMedia;
}

// ---------- 9) 관리자 화면: 대피 해제, 경보 이력 ----------
{
  const app = await bootApp("?fake&admin", "evac");
  const { el, fake } = app;
  await tickWait(550);

  // 대피 해제: 대피 중에만 버튼, 한 번 더 확인
  assert.equal(el("evacuate-actions").innerHTML, "");
  fake.robots.A.role = "A";
  fake.tick(); // A가 A 경로를 맡고 있다는 state
  const fire = fake.fire("A");
  await tickWait();
  fake.tick(); // 로봇 상태는 다음 state(1초 뒤)에 바뀌어 온다
  assert.match(el("robot-list").innerHTML, /대피 안내/);
  assert.match(el("robot-list").innerHTML, /충전 스테이션/); // C·D는 충전 스테이션에서 대기
  assert.match(el("evacuate-actions").innerHTML, /data-evac="1"/);
  // 화재와 상관없는 경보 하나 (대피 중에도 경보 해제 그대로, 대피 해제 때 같이 닫히지 않음)
  const other = fake._addEvent(fake.robots.B, "obstacle", { marker: fire.marker === 1 ? 2 : 1 });
  await tickWait();
  await app.click({ alert: String(other.id) });
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${other.id}">경보 해제`), "다른 경보는 대피 중에도 경보 해제 그대로");
  await app.click({ popupClose: "1" });
  await app.click({ alert: String(fire.id) });
  const fp = el("popup").innerHTML;
  assert.ok(!fp.includes(`data-check="${fire.id}">경보 해제`), "대피 중 불꽃 감지에는 경보 해제 없음");
  assert.match(fp, new RegExp(`data-check="${fire.id}" data-false-alarm="1">오탐</button>`));
  assert.ok(!fp.includes("불이 맞으면") && !fp.includes("대피 모드입니다"), "대피 중 팝업 안내 문구는 뺌 (위 빨간 띠가 알림)");
  assert.match(fp, /불이 아니면 오탐을 누르세요/);
  assert.match(fp, /data-evac-view="1">대피 경로 확인<\/button>/);
  // 오탐은 한 번 더 묻고, 취소하면 그대로
  await app.click({ check: String(fire.id), falseAlarm: "1" });
  assert.match(el("popup").innerHTML, /오탐으로 해제하면 대피 모드도 해제되어/);
  await app.click({ checkCancel: "1" });
  assert.ok(!el("popup").innerHTML.includes("대피 모드도 해제되어"));
  assert.equal(fake.mode, "evacuate");
  // 대피 경로 확인: 기록 탭에서 열었어도 팝업을 닫고 실시간 관제 지도로
  await app.click({ tab: "records" });
  await app.click({ alert: String(fire.id) });
  await app.click({ popupClose: "1", evacView: "1" });
  assert.equal(el("shell").className, "shell has-tabs tab-live");
  // 불꽃 감지 팝업은 다시 안 뜨고, 다른 경보만 차례로 뜬다
  assert.ok(!el("popup").innerHTML.includes(`data-check="${fire.id}"`), "불꽃 감지 팝업은 다시 안 뜸");
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${other.id}"`));
  while (!el("popup").hidden) await app.click({ popupClose: "1" });
  await app.click({ evac: "1" });
  assert.match(el("evacuate-actions").innerHTML, /현장 안전을 확인했나요\?<\/span>/);
  assert.ok(!el("evacuate-actions").innerHTML.includes("data-evac-map"), "확인 단계에서는 대피 지도 보기를 숨김");
  await app.click({ evacCancel: "1" });
  assert.match(el("evacuate-actions").innerHTML, /data-evac-map="show"/, "취소하면 다시 보임");
  assert.ok(!el("evacuate-actions").innerHTML.includes("현장 안전을"));
  await app.click({ evac: "1" });
  await app.click({ evac: "1", sure: "1" });
  await tickWait();
  assert.equal(fake.mode, "normal");
  assert.equal(el("evacuate").hidden, true);
  assert.equal(el("mode").textContent, "평상시");
  // 대피 해제와 함께 불꽃 감지도 정탐으로 해제 (요약 칸 · 최근 경보에서 빠짐). 다른 경보는 그대로
  for (const x of fake.events.filter((x) => x.type === "flame")) {
    assert.equal(x.checked, true, `대피 해제 때 불꽃 감지 ${x.id}도 해제`);
    assert.ok(!x.false_alarm, "정탐으로");
  }
  assert.ok(!el("alerts").innerHTML.includes(`data-alert="${fire.id}"`));
  assert.equal(fake.events.find((x) => x.id === other.id).checked, false, "다른 경보는 그대로");

  // 경보 이력: 사진이 있으면 "사진 보기" 버튼, 없으면 "사진 없음"
  assert.match(el("history").innerHTML, /사진 없음/);
  const orig = fake.robots.B.eventFields.bind(fake.robots.B);
  fake.robots.B.eventFields = (t) => ({ ...orig(t), photo: "/photos/B_1123_120000.jpg" });
  fake.emit("obstacle", "B");
  await tickWait();
  assert.match(el("history").innerHTML, /<a class="photo-btn" href="\/photos\/B_1123_120000.jpg" data-photo="\/photos\/B_1123_120000.jpg"/);
  // 사진 보기: 다른 페이지가 아니라 대시보드 위에 띄우고 닫기로 닫는다
  await app.click({ photo: "/photos/B_1123_120000.jpg" });
  assert.equal(el("viewer").hidden, false);
  assert.match(el("viewer").innerHTML, /<img src="\/photos\/B_1123_120000.jpg"/);
  await app.click({ viewerClose: "1" });
  assert.equal(el("viewer").hidden, true);

  // 경보 이력: 해제한 경보도 남고, 눌러 보면 팝업에 버튼 없이 "경보 해제"
  assert.match(el("history").innerHTML, new RegExp(`data-alert="${fire.id}"`));
  assert.match(el("history").innerHTML, /해제 전/); // 다른 경보는 아직 열려 있음
  assert.match(el("history").innerHTML, /A 경로/);
  assert.match(el("history").innerHTML, /<td class="state done"><span>경보 해제<\/span> <span>\d\d:\d\d:\d\d<\/span><\/td>/);
  assert.ok(!el("alerts").innerHTML.includes(`data-alert="${fire.id}"`)); // 최근 경보에서는 빠짐
  await app.click({ alert: String(fire.id) });
  const d = el("popup").innerHTML;
  assert.match(d, /<p class="done-text">경보 해제<\/p>/);
  assert.ok(!d.includes("data-check"));
  assert.match(d, /<dt>경로<\/dt><dd>A 경로<\/dd>/);
  await app.click({ popupClose: "1" });
  app.stop();
}

// ---------- 지도 "화재" 글자 자리: 기본은 원 아래, 아래가 벽이면 오른쪽, 충전 고리 입구면 고리 안쪽 ----------
{
  const { fireLayer } = await import("./js/map.js");
  // 글자가 지도 폭에 맞춰 커져도 원에서 멀어지는 쪽으로 자라게 기준선을 잡는다 (아래: hanging, 옆: central)
  const at = (m) => fireLayer(m).match(/x="(\d+)" y="(\d+)" text-anchor="(\w+)" dominant-baseline="(\w+)"[^>]*>화재/).slice(1).join(" ");
  assert.equal(at(7), "1000 633 middle hanging", "원 아래 (위는 로봇 표시 자리)");
  assert.equal(at(12), "1000 970 middle hanging");
  assert.equal(at(15), "1000 1265 middle hanging", "벽 밖 충전 고리 입구면 고리 안쪽 아래");
}

// ---------- 불꽃 감지 팝업은 최우선 ----------
{
  const app = await bootApp("?fake&admin", "flame-first");
  const { el, fake } = app;
  await tickWait(550);
  const shown = () => (el("popup").innerHTML.match(/data-check="(\d+)"/) || [])[1];
  const ob = fake.emit("obstacle", "A");
  const fo = fake.emit("floor_object", "B");
  await tickWait();
  assert.equal(shown(), String(ob.id), "먼저 온 경보부터");
  const f1 = fake.emit("flame", "C");
  await tickWait();
  assert.equal(shown(), String(f1.id), "불꽃 감지는 떠 있던 팝업보다 먼저");
  const f2 = fake.emit("flame", "A");
  await tickWait();
  assert.equal(shown(), String(f1.id), "불꽃 감지끼리는 온 순서");
  await app.click({ popupClose: "1" });
  assert.equal(shown(), String(f2.id));
  await app.click({ popupClose: "1" });
  assert.equal(shown(), String(ob.id), "불꽃 감지를 다 본 뒤 원래 순서");
  // 눌러서 보던 다른 경보 팝업도 불꽃 감지가 오면 바뀜
  await app.click({ popupClose: "1" });
  await app.click({ popupClose: "1" });
  await app.click({ alert: String(fo.id) });
  assert.equal(shown(), String(fo.id));
  const f3 = fake.emit("flame", "B");
  await tickWait();
  assert.equal(shown(), String(f3.id), "눌러서 보던 팝업보다도 불꽃 감지 먼저");
  app.stop();
}

// ---------- 감지부터 화면까지 (시험 G1): 새 경보 팝업에 참고용으로 ----------
{
  const app = await bootApp("?fake&admin", "delay");
  const { el, fake } = app;
  await tickWait(550);
  const ob = fake.emit("obstacle", "A");
  await tickWait();
  assert.match(el("popup").innerHTML, /<dt>감지→화면<\/dt><dd>0\.\d초 \(서버까지 0\.\d초\) · 참고용<\/dd>/);
  await app.click({ popupClose: "1" });
  // ts_ms가 없는 예전 Pi 경보는 줄 없음
  const old = fake._addEvent(fake.robots.B, "obstacle", { ts_ms: undefined, received_ms: undefined });
  await tickWait();
  assert.match(el("popup").innerHTML, new RegExp(`data-check="${old.id}"`));
  assert.ok(!el("popup").innerHTML.includes("감지→화면"));
  // 카드 진단 정보에 응답 시간, 느리면 주황 줄과 문구
  fake.healthBad("A", "slow");
  await tickWait();
  const card = el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-A<"));
  assert.match(card, /health-bad/);
  assert.match(card, /서버 응답 느림 \(왕복 650ms\)/);
  assert.match(card, /<span class="over">서버 왕복 650ms<\/span>/);
  app.stop();
}

// ---------- 대피 중 불꽃 감지 오탐 → 대피도 해제 ----------
{
  const app = await bootApp("?fake&admin", "evac-false");
  const { el, fake } = app;
  await tickWait(550);
  // 불꽃 감지 두 건: 하나를 오탐으로 닫아도 다른 하나가 남으면 대피 유지
  const f1 = fake.fire("A");
  const f2 = fake._addEvent(fake.robots.B, "flame");
  await tickWait();
  await app.click({ alert: String(f2.id) });
  await app.click({ check: String(f2.id), falseAlarm: "1" });
  assert.match(el("popup").innerHTML, /다른 불꽃 감지 경보 1건이 남아 있어 대피 모드는 유지됩니다/);
  await app.click({ check: String(f2.id), falseAlarm: "1", sure: "1" });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === f2.id).false_alarm, true);
  assert.equal(fake.mode, "evacuate", "다른 불꽃 감지가 남으면 대피 유지");
  // 마지막 불꽃 감지를 오탐으로: 대피 해제
  await app.click({ alert: String(f1.id) });
  await app.click({ check: String(f1.id), falseAlarm: "1", sure: "1" });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === f1.id).false_alarm, true);
  assert.equal(fake.mode, "normal", "마지막 불꽃 감지가 오탐이면 대피 해제");
  assert.equal(el("evacuate").hidden, true);
  app.stop();
}

// ---------- 관리자 잠금 (server/api.py, PR #23) ----------
{
  // 서버에 묻기: 맞음, 틀림, 잠금 없는 예전 서버(404), 그 밖
  const answer = (status) => async () => ({ ok: status === 200, status });
  assert.equal(await checkAdmin(answer(200), "x"), "ok");
  assert.equal(await checkAdmin(answer(401), "x"), "wrong");
  assert.equal(await checkAdmin(answer(404), ""), "ok", "/admin/check가 없는 서버는 잠금 없음");
  assert.equal(await checkAdmin(answer(500), "x"), "error");
  assert.equal(await checkAdmin(async () => { throw new Error("끊김"); }, "x"), "error");
  let sent = null;
  await checkAdmin(async (path, opts) => { sent = { path, opts }; return { ok: true, status: 200 }; }, "pw");
  assert.deepEqual(sent, { path: "/admin/check", opts: { headers: { [ADMIN_HEADER]: "pw" } } });
  assert.deepEqual(withPassword({ method: "POST", headers: { "Content-Type": "application/json" } }, "pw").headers,
    { "Content-Type": "application/json", [ADMIN_HEADER]: "pw" });
  assert.deepEqual(withPassword({ method: "POST" }, ""), { method: "POST" }, "비밀번호가 없으면 헤더 안 붙임");

  // 가짜 서버도 진짜 서버처럼: 바꾸는 요청만 잠그고 보기는 열어 둠
  const locked = new FakeServer({ seed: 1, adminPassword: "pw", defer: (fn) => fn() });
  const ok = { headers: { [ADMIN_HEADER]: "pw" } };
  assert.equal((await locked.fetch("/admin/check")).status, 401);
  assert.equal((await locked.fetch("/admin/check", ok)).status, 200);
  assert.equal((await locked.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate" }) })).status, 401);
  assert.equal(locked.mode, "normal");
  assert.equal((await locked.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate" }), ...ok })).status, 200);
  const e = locked.emit("floor_object", "A");
  assert.equal((await locked.fetch(`/events/${e.id}/check`, { method: "POST" })).status, 401);
  assert.equal((await locked.fetch(`/events/${e.id}/check`, { method: "POST", ...ok })).status, 200);
  assert.equal((await locked.fetch("/status")).status, 200);
  assert.equal((await new FakeServer({ seed: 1 }).fetch("/admin/check")).status, 200, "비밀번호가 없으면 잠그지 않음");

  // 화면: 잠긴 서버면 비밀번호를 맞힐 때까지 관리자 화면을 열지 않는다
  delete globalThis.document?.title;
  const submit = (el, pw) => {
    el("login-password").value = pw;
    return el("login-form").onsubmit({ preventDefault() {} });
  };
  const app = await bootApp("?fake&admin&lock", "lock", {
    login: async (el) => {
      await tickWait(20);
      assert.equal(el("login").hidden, false, "비밀번호 칸");
      assert.equal(globalThis.document.title, undefined, "관리자 화면은 아직 안 엶");
      assert.equal(el("login-back").href, "./?fake&lock", "기본모드 (admin만 뺌)");
      assert.equal(el("view-switch").textContent, "기본모드");
      await submit(el, "nope");
      assert.equal(el("login-error").textContent, "비밀번호가 맞지 않습니다.");
      assert.equal(el("login-error").hidden, false);
      assert.equal(el("login").hidden, false);
      await submit(el, "1234");
    },
  });
  const { el, fake } = app;
  assert.equal(el("login").hidden, true);
  assert.match(globalThis.document.title, /관리자/);
  assert.equal(el("view-switch").href, "./?fake&lock");

  // 비밀번호를 붙여 보내므로 경보 해제가 됨
  const ob = fake.emit("obstacle", "A");
  await tickWait();
  await app.click({ check: String(ob.id) });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === ob.id).checked, true);

  // 서버 비밀번호가 바뀌면 401 → 해제 안 됨, 다시 묻는다. 새 비밀번호를 넣으면 다시 됨
  fake.adminPassword = "5678";
  const ob2 = fake.emit("obstacle", "B");
  await tickWait();
  await app.click({ alert: String(ob2.id) });
  await app.click({ check: String(ob2.id) });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === ob2.id).checked, false);
  assert.equal(el("login").hidden, false);
  assert.match(el("login-error").textContent, /바뀌었습니다/);
  assert.match(el("popup").innerHTML, /관리자 비밀번호가 맞지 않음/);
  await submit(el, "5678");
  await tickWait();
  assert.equal(el("login").hidden, true);
  await app.click({ check: String(ob2.id) });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === ob2.id).checked, true);
  const { loadPassword } = await import("./js/auth.js");
  assert.equal(loadPassword(), "5678");
  el("view-switch").onclick();
  assert.equal(loadPassword(), "", "관리자 화면에서 나가면 비밀번호를 지움");
  app.stop();
}

// ---------- 오탐으로 해제 (PR #23: POST /events/{id}/check body {"false_alarm": true}) ----------
{
  // 가짜 서버: 진짜 서버처럼 정탐·오탐 기록, 이미 닫힌 경보는 그대로
  const f = new FakeServer({ seed: 3, defer: (fn) => fn() });
  const a1 = f.emit("obstacle", "A");
  const a2 = f.emit("floor_object", "B");
  assert.equal(a1.false_alarm, null);
  assert.equal(a1.checked_at, null);
  const post = (id, body) => f.fetch(`/events/${id}/check`, { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) });
  const r1 = await (await post(a1.id)).json();
  assert.equal(r1.checked, true);
  assert.equal(r1.false_alarm, false, "body 없으면 정탐");
  assert.equal(typeof r1.checked_at, "number");
  assert.equal((await (await post(a2.id, { false_alarm: true })).json()).false_alarm, true);
  assert.equal((await (await post(a1.id, { false_alarm: true })).json()).false_alarm, false, "이미 닫힌 건 그대로");

  // 화면: 팝업에 경보 해제 · 오탐 두 버튼, 오탐을 누르면 서버에 오탐으로 기록되고 이력에 "오탐으로 해제"
  const app = await bootApp("?fake&admin", "false-alarm");
  const { el, fake } = app;
  const ob = fake.emit("obstacle", "C");
  await tickWait();
  await app.click({ alert: String(ob.id) });
  const d = el("popup").innerHTML;
  assert.match(d, new RegExp(`data-check="${ob.id}">경보 해제</button>`));
  assert.match(d, new RegExp(`data-check="${ob.id}" data-false-alarm="1">오탐</button>`));
  await app.click({ check: String(ob.id), falseAlarm: "1" });
  await tickWait();
  const sent = fake.events.find((x) => x.id === ob.id);
  assert.equal(sent.checked, true);
  assert.equal(sent.false_alarm, true);
  assert.match(el("history").innerHTML, /<td class="state done false-alarm"><span>오탐으로 해제<\/span> <span>\d\d:\d\d:\d\d<\/span><\/td>/);
  await app.click({ alert: String(ob.id) });
  assert.match(el("popup").innerHTML, /<p class="done-text">오탐으로 해제<\/p>/);
  await app.click({ popupClose: "1" });
  // 정탐은 그대로 "경보 해제"
  const ob2 = fake.emit("floor_object", "D");
  await tickWait();
  await app.click({ check: String(ob2.id) });
  await tickWait();
  assert.equal(fake.events.find((x) => x.id === ob2.id).false_alarm, false);
  assert.match(el("history").innerHTML, /<td class="state done"><span>경보 해제<\/span> <span>\d\d:\d\d:\d\d<\/span><\/td>/);
  app.stop();
}

// ---------- 지난 경보 목록과 정탐률 (PR #23: GET /events) ----------
{
  // 합치기: 지난 경보는 이력에만, 해제 안 된 목록(events)은 그대로. 이미 해제로 받은 것은 되돌리지 않음
  const st = createStore();
  apply(st, { kind: "event", id: 5, robot: "A", type: "floor_object", checked: false });
  apply(st, { kind: "event", id: 5, robot: "A", type: "floor_object", checked: true, checked_at: 200, false_alarm: true });
  loadHistory(st, [
    { kind: "event", id: 5, robot: "A", type: "floor_object", checked: false, checked_at: null, false_alarm: null },
    { kind: "event", id: 4, robot: "B", type: "obstacle", checked: true, checked_at: 100, false_alarm: false },
    { kind: "event", id: 3, robot: "C", type: "obstacle", checked: true, checked_at: 90, false_alarm: true },
    { kind: "event", id: 2, robot: "D", type: "helmet", checked: true, false_alarm: true },
    { kind: "event", id: 1, robot: "A", type: "flame", checked: false, false_alarm: null },
    { id: "x" }, null,
  ]);
  assert.equal(st.events.size, 0, "지난 경보는 해제 안 된 목록에 넣지 않음");
  assert.equal(st.history.get(5).event.checked, true);
  assert.equal(st.history.get(5).event.false_alarm, true);
  assert.equal(st.history.get(4).role, null);
  assert.equal(st.history.size, 5);
  loadHistory(st, "nope");

  // 정탐률: 해제한 것만, 안전모 미착용 빼고
  const { rows, total } = alarmStats(st);
  const ob = rows.find((r) => r.type === "obstacle");
  assert.deepEqual([ob.closed, ob.falseAlarm, ob.real, ob.rate], [2, 1, 1, 0.5]);
  const fo = rows.find((r) => r.type === "floor_object");
  assert.deepEqual([fo.closed, fo.real, fo.rate], [1, 0, 0]);
  assert.ok(!rows.some((r) => r.type === "heat"), "과열은 정탐률에서도 뺌");
  assert.equal(rows.find((r) => r.type === "flame").rate, null, "해제한 게 없으면 null");
  assert.deepEqual([total.closed, total.falseAlarm, total.real], [3, 2, 1]);
  assert.ok(!rows.some((r) => r.type === "helmet"));

  // 가짜 서버 GET /events: 최근 것부터, limit · before · type
  const f = new FakeServer({ seed: 5, past: 30, defer: (fn) => fn() });
  const get = async (q) => (await f.fetch(`/events${q}`)).json();
  const first = await get("?limit=10");
  assert.equal(first.length, 10);
  assert.deepEqual(first.map((e) => e.id), [30, 29, 28, 27, 26, 25, 24, 23, 22, 21]);
  assert.ok(first.every((e) => e.checked && typeof e.false_alarm === "boolean" && e.checked_at > e.ts));
  assert.equal((await get("?limit=10&before=5")).length, 4);
  assert.ok((await get("?type=flame")).every((e) => e.type === "flame"));
  assert.equal((await get("")).length, 30);
  assert.equal(f._openEvents().length, 0, "지난 경보는 붙자마자 받는 묶음에 없음");

  // 화면: 관리자 화면을 열면 지난 경보를 받아 이력과 정탐률을 보여 주고, 10건씩 쪽 번호
  const app = await bootApp("?fake&admin&past", "past");
  const { el, fake } = app;
  await tickWait(20);
  assert.equal(el("history-sub").textContent, "서버에 기록된 경보, 최근 것부터");
  const rowsShown = () => (el("history").innerHTML.match(/<tr>/g) || []).length;
  const want = fake.events.filter((e) => e.type !== "helmet").length;
  assert.equal(rowsShown(), Math.min(10, want));
  assert.equal(el("stats-panel").hidden, false);
  assert.match(el("stats").innerHTML, /<th scope="row">전체<\/th>/);
  assert.match(el("stats").innerHTML, /<th scope="row">통로 차단<\/th>/);
  // 서버에 더 없으면 "이전 기록 더 받기" 없음 (가짜는 40건 중 안전모 빼고)
  assert.ok(!el("history-more").innerHTML.includes("data-more"));
  assert.match(el("history-tools").innerHTML, new RegExp(`data-htype="all" aria-pressed="true">전체 <span>${want}</span>`));
  // 다음 쪽
  const firstRow = el("history").innerHTML.match(/data-alert="(\d+)"/)[1];
  await app.click({ hpage: "1" });
  assert.notEqual(el("history").innerHTML.match(/data-alert="(\d+)"/)[1], firstRow);
  assert.match(el("history-more").innerHTML, /class="pg on" data-hpage="1" aria-current="page">2</);
  // 종류 거르기: 그 종류만, 첫 쪽으로
  await app.click({ htype: "flame" });
  assert.ok(!/>통로 차단</.test(el("history").innerHTML) && !/>밟힘 주의</.test(el("history").innerHTML));
  assert.match(el("history-more").innerHTML, /data-hpage="0" aria-current="page"/);
  await app.click({ htype: "all" });
  // 오탐으로 해제하면 정탐률에 바로 들어감
  const before = alarmStats({ history: new Map(fake.events.map((e) => [e.id, { event: e }])) }).total.closed;
  const ob2 = fake.emit("obstacle", "A");
  await tickWait();
  await app.click({ check: String(ob2.id), falseAlarm: "1" });
  await tickWait();
  const totalText = el("stats").innerHTML.match(/<th scope="row">전체<\/th><td>[^<]*<\/td>\s*<td class="muted">정탐 (\d+) · 오탐 (\d+) \/ (\d+)건/);
  assert.equal(Number(totalText[3]), before + 1);
  assert.equal(Number(totalText[1]) + Number(totalText[2]), Number(totalText[3]), "정탐 + 오탐 = 해제");
  app.stop();

  // 쪽 번호: 120건이면 첫 쪽 10건, 끝 쪽 번호, 범위 밖 쪽은 끝 쪽으로
  {
    const app2 = await bootApp("?fake&admin", "more");
    const f2 = app2.fake;
    f2._seedPast(120);
    await app2.click({ pastRetry: "1" }); // 다시 받기와 같은 길로 첫 쪽을 다시 받음
    await tickWait(20);
    const n = f2.events.filter((e) => e.type !== "helmet").length;
    const pages = Math.ceil(n / 10);
    assert.equal((app2.el("history").innerHTML.match(/<tr>/g) || []).length, 10);
    assert.match(app2.el("history-more").innerHTML, new RegExp(`data-hpage="${pages - 1}">${pages}<`));
    assert.match(app2.el("history-more").innerHTML, new RegExp(`${n}건 중 1–10`));
    await app2.click({ hpage: String(pages + 5) });
    assert.match(app2.el("history-more").innerHTML, new RegExp(`data-hpage="${pages - 1}" aria-current="page"`));
    assert.equal((app2.el("history").innerHTML.match(/<tr>/g) || []).length, n - (pages - 1) * 10);
    app2.stop();
  }

  // GET /events가 없는 예전 서버(404): 이 화면을 연 뒤 받은 경보만, 안내 글
  {
    const app3 = await bootApp("?fake&admin", "old");
    const f3 = app3.fake;
    const orig = f3.fetch.bind(f3);
    f3.fetch = async (path, opts) => (/^\/events(\?|$)/.test(path) ? { ok: false, status: 404, json: async () => ({}) } : orig(path, opts));
    await app3.click({ pastRetry: "1" });
    await tickWait(20);
    assert.match(app3.el("history-sub").textContent, /서버가 지난 경보를 주지 않음/);
    assert.equal(app3.el("history-more").innerHTML, "");
    app3.stop();
  }
}

// ---------- 길 중간에 멈춘 로봇 (이슈 #22) ----------
{
  assert.equal(robotStop({ status: "idle", marker: DOCK_MARKER }), null, "충전 스테이션에서 쉬는 건 멈춤 아님");
  assert.equal(robotStop({ status: "idle", marker: DOCK_MARKER, hold: null }), null);
  assert.deepEqual(robotStop({ status: "idle", marker: DOCK_MARKER, hold: "stop" }), { hold: "stop", reason: "관리자 정지" },
    "충전 스테이션이어도 hold가 있으면 멈춤 (서버가 자동 출발시키지 않음)");
  assert.equal(robotStop({ status: "guide", marker: 7, hold: "guide" }), null, "대피 안내는 따로 있음");
  assert.equal(robotStop({ status: "patrol", marker: 7 }), null);
  assert.equal(robotStop({ status: "blocked", marker: 7 }), null, "막힘 정지는 따로 있음");
  assert.equal(robotStop({ status: "idle", marker: null }), null);
  assert.equal(robotStop(undefined), null);
  assert.deepEqual(robotStop({ status: "idle", marker: 7 }), { hold: null, reason: null });
  assert.deepEqual(robotStop({ status: "idle", marker: 7, hold: "line" }), { hold: "line", reason: "안전 정지: 선을 놓침" });
  // 서버 대기(wait: 교통 정리 · 교차 확인)는 멈춤이 아님. 서버가 다시 출발시킨다
  assert.equal(robotStop({ status: "idle", marker: 7, hold: "wait" }), null);
  assert.equal(robotWaiting({ status: "idle", marker: 7, hold: "wait" }), true);
  assert.equal(robotWaiting({ status: "idle", marker: 7, hold: "stop" }), false);
  assert.equal(robotWaiting({ status: "patrol", marker: 7, hold: null }), false);
  // edge/agent.py가 쓰는 hold 값은 모두 문구가 있음
  const { HOLD_TEXT } = await import("./js/store.js");
  const agent = (await import("node:fs")).readFileSync(new URL("../edge/agent.py", import.meta.url), "utf8");
  const holdPats = [/_safe_halt\("(\w+)"\)/g, /self\.hold = (?:self\.hold or )?"(\w+)"/g, /self\.hold, [^=\n]*= "idle", "(\w+)"/g];
  const holds = new Set(holdPats.flatMap((re) => [...agent.matchAll(re)].map((m) => m[1])));
  assert.ok(holds.size >= 10, `edge/agent.py에서 hold 값을 못 찾음: ${[...holds]}`);
  for (const h of holds) assert.ok(h in HOLD_TEXT, `HOLD_TEXT에 ${h} 문구 없음 (edge/agent.py)`);
  assert.deepEqual(robotStop({ status: "idle", marker: 7, hold: "new_one" }), { hold: "new_one", reason: "new_one" }, "모르는 이유는 그대로");
  // 이슈 #39 · 엣지 PR #47이 더하는 값
  assert.equal(robotStop({ status: "idle", marker: 1, hold: "server" }).reason, "서버 연결 끊김으로 정지");
  assert.match(robotStop({ status: "idle", marker: 1, hold: "battery" }).reason, /^배터리 부족으로 정지/);

  // 지도: 멈춘 로봇은 주황 테두리
  assert.ok(robotLayer([{ name: "MD-A", marker: 7, online: true, stopped: true }]).includes("#ff9f1a"));
  // 도크 줄에 선 로봇은 충전 고리 위에 줄 순서대로 (1번째가 남동쪽 모서리)
  const dockSvg = robotLayer([{ name: "MD-B", marker: 15, online: true, dock: "queue", dockPos: 2 },
    { name: "MD-A", marker: 15, online: true, dock: "queue", dockPos: 1 }]);
  assert.equal((dockSvg.match(/robot-dock/g) ?? []).length, 2);
  assert.ok(dockSvg.indexOf("MD-A") < dockSvg.indexOf("MD-B") && dockSvg.includes('x="1290" y="1499"'));
  assert.ok(!robotLayer([{ name: "MD-A", marker: 7, online: true, stopped: false }]).includes("#ff9f1a"));

  // 화면: 로봇 카드 "멈춤" + 현장 확인 필요, hold가 오면 이유. 안전 현황은 그대로
  const app = await bootApp("?fake&admin", "halt");
  const { el, fake } = app;
  await tickWait(20);
  const levelBefore = el("level").textContent;
  fake.robots.A.marker = 7;
  fake.halt("A");
  await tickWait();
  const card = () => el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-A<"));
  assert.match(card(), /class="ok stopped"/);
  assert.match(card(), /<span class="state">멈춤<\/span>/);
  assert.match(card(), /현장 확인 필요/);
  assert.ok(el("map .robots").innerHTML.includes("#ff9f1a"));
  assert.equal(el("level").textContent, levelBefore, "안전 현황 단계는 올리지 않음");
  fake.halt("A", "no_ack");
  await tickWait();
  assert.match(card(), /안전 정지: 보드가 명령에 답 없음/);
  fake.resume("A");
  await tickWait();
  assert.ok(!/멈춤/.test(card()));
  assert.ok(!el("map .robots").innerHTML.includes("#ff9f1a"));

  // 충전 스테이션에 있어도 hold가 있으면 멈춤 (서버가 자동 출발시키지 않음), 요약 줄은 "확인 필요"로
  const kpiN = (label) => Number(el("kpis").innerHTML.match(new RegExp(`<span class="kpi-label">${label}</span><b>(\\d+)</b>`))[1]);
  const cardD = () => el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-D<"));
  const dockBefore = kpiN("충전 스테이션");
  const checkBefore = kpiN("확인 필요");
  fake.halt("D", "stop");
  await tickWait();
  assert.match(cardD(), /<span class="state">멈춤<\/span>/);
  assert.match(cardD(), /관리자 정지/);
  assert.match(cardD(), /충전 스테이션/);
  assert.equal(kpiN("충전 스테이션"), dockBefore - 1);
  assert.equal(kpiN("확인 필요"), checkBefore + 1);
  fake.resume("D");
  await tickWait();
  assert.ok(!/멈춤/.test(cardD()), "hold가 풀리면 다시 대기");
  assert.equal(kpiN("충전 스테이션"), dockBefore);

  // 다시 출발: 멈춘 로봇 카드에 버튼, 누르면 서버에 resume (관리자 요청), 로봇이 풀림
  assert.ok(!el("robot-list").innerHTML.includes("data-resume"), "멈춘 로봇이 없으면 버튼 없음");
  fake.robots.A.marker = 6;
  fake.robots.A.role = "A";
  fake.halt("A", "line");
  await tickWait();
  assert.match(card(), /data-resume="A">다시 출발<\/button>/);
  await app.click({ resume: "A" });
  await tickWait();
  assert.equal(fake.robots.A.hold, null);
  assert.equal(fake.robots.A.status, "patrol");
  assert.ok(!/멈춤|data-resume/.test(card()));
  // 서버 대기(wait: 교통 정리 · 교차 확인)는 멈춤이 아니라 버튼 없음, 주황 테두리 없음
  fake.robots.B.marker = 7;
  fake.halt("B", "wait");
  await tickWait();
  const cardB = el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-B<"));
  assert.match(cardB, /class="state">서버 대기</);
  assert.match(cardB, /길이 비면 서버가 다시 출발시킴/);
  assert.ok(!cardB.includes("data-resume") && !cardB.includes("stopped") && !cardB.includes("멈춤"));
  // 못 보내면 카드에 알림 (가짜 서버가 모르는 로봇 → 404)
  fake.robots.C.marker = 9;
  fake.halt("C", "stop");
  await tickWait();
  const realC = fake.robots.C;
  delete fake.robots.C;
  await app.click({ resume: "C" });
  await tickWait();
  fake.robots.C = realC;
  assert.match(el("robot-list").innerHTML, /다시 출발을 보내지 못했습니다 \(서버 응답 404: 모르는 로봇\)/, "서버가 준 까닭(detail)도");
  fake.resume("C");
  fake.resume("B");
  await tickWait();

  // 정지: 멈추지 않은 로봇 카드에 버튼. 요청 보냄(서버가 받음)과 실제 정지(state의 hold)를 나눠 보인다
  assert.match(card(), /data-stop="A">정지<\/button>/);
  assert.ok(!cardD().includes("data-resume") && cardD().includes('data-stop="D"'), "충전 스테이션 대기 로봇도 세울 수 있음");
  fake.stopLag = true; // 서버는 받았지만 로봇은 아직 안 멈춤
  await app.click({ stop: "A" });
  await tickWait();
  assert.match(card(), /정지 요청 보냄: 로봇이 멈추기를 기다리는 중/);
  assert.match(card(), /data-stop="A">정지 다시 보내기<\/button>/);
  assert.ok(!/멈춤/.test(card()), "요청만으로는 멈춤이 아님");
  fake.halt("A", "stop"); // 로봇 state에 hold가 옴
  await tickWait();
  assert.match(card(), /<span class="state">멈춤<\/span>/);
  assert.match(card(), /관리자 정지/);
  assert.ok(!/정지 요청 보냄|data-stop/.test(card()), "실제로 멈추면 요청 표시 · 정지 버튼 대신 다시 출발");
  assert.match(card(), /data-resume="A"/);
  fake.stopLag = false;
  fake.resume("A");
  await tickWait();
  // 가짜 서버가 바로 멈추면 요청 표시 없이 멈춤
  await app.click({ stop: "A" });
  await tickWait();
  assert.match(card(), /관리자 정지/);
  assert.ok(!/정지 요청 보냄/.test(card()));
  fake.resume("A");
  await tickWait();
  // 못 보내면 카드에 알림
  const realA = fake.robots.A;
  delete fake.robots.A;
  await app.click({ stop: "A" });
  await tickWait();
  fake.robots.A = realA;
  assert.match(card(), /정지를 보내지 못했습니다 \(서버 응답 404: 모르는 로봇\)/);
  app.stop();
}

// ---------- 정지 요청 상태: 보냄 → (STOP_WAIT_MS 지나면) 늦음, 실제로 멈추면 끝 ----------
{
  const { stopRequestView, STOP_WAIT_MS } = await import("./js/store.js");
  const moving = { status: "patrol", marker: 7 };
  assert.equal(stopRequestView(undefined, moving, 1000), null, "보낸 요청 없음");
  assert.equal(stopRequestView(1000, moving, 1000 + STOP_WAIT_MS - 1), "sent");
  assert.equal(stopRequestView(1000, moving, 1000 + STOP_WAIT_MS), "late");
  assert.equal(stopRequestView(1000, { status: "idle", marker: 7, hold: "stop" }, 1000 + STOP_WAIT_MS), null, "실제로 멈춤");
  assert.equal(stopRequestView(1000, { status: "idle", marker: 7, hold: "wait" }, 1001), "sent", "서버 대기는 정지가 아님");
}

// ---------- 마커 못 읽음 정지 (server #111 marker_alert): 카드에 "관리자 정지" 대신 그 이유, 다시 출발하면 끝 ----------
{
  const { createStore, apply, markerAlertText } = await import("./js/store.js");
  const st = createStore();
  apply(st, { kind: "state", robot: "A", marker: 6, status: "patrol", hold: null, online: true });
  apply(st, { kind: "marker_alert", robot: "A", marker: 6, quiet_s: 21 });
  apply(st, { kind: "state", robot: "A", marker: 6, status: "patrol", hold: null, online: true });
  assert.ok(st.markerAlerts.A, "stop이 닿기 전 state(hold 없음)로는 안 지움");
  apply(st, { kind: "state", robot: "A", marker: 6, status: "idle", hold: "stop", online: true });
  apply(st, { kind: "state", robot: "A", marker: 6, status: "patrol", hold: null, online: true });
  assert.equal(st.markerAlerts.A, undefined, "hold가 풀리면 끝");
  assert.equal(markerAlertText({ marker: 6, quiet_s: 21 }), "마커를 21초 동안 못 읽어 서버가 정지 (마지막 마커 6)");
  assert.equal(markerAlertText({ marker: null, quiet_s: null }), "마커를 못 읽어 서버가 정지");

  const app = await bootApp("?fake&admin", "marker-alert");
  const { el, fake } = app;
  const card = () => el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-A<"));
  fake.robots.A.marker = 6;
  fake.noMarker("A", 21);
  await tickWait();
  assert.match(card(), /<span class="state">멈춤<\/span>/);
  assert.match(card(), /마커를 21초 동안 못 읽어 서버가 정지 \(마지막 마커 6\)/);
  assert.ok(!card().includes("관리자 정지"));
  await app.click({ resume: "A" });
  await tickWait();
  fake.halt("A", "stop"); // 그 뒤 관리자가 세우면 다시 "관리자 정지"
  await tickWait();
  assert.match(card(), /관리자 정지/);
  app.stop();
}

// ---------- 다시 붙으면 끊긴 사이 해제된 경보 · 사람 호출을 지움 (첫 묶음에 없으면) ----------
{
  const { createStore, apply, startResync, finishResync, cancelResync } = await import("./js/store.js");
  const st = createStore();
  apply(st, { kind: "event", id: 1, type: "obstacle", checked: false });
  apply(st, { kind: "event", id: 2, type: "obstacle", checked: false });
  apply(st, { kind: "link_alert", robot: "B", active: true });
  startResync(st);
  apply(st, { kind: "event", id: 2, type: "obstacle", checked: false }); // 서버가 다시 보낸 열린 경보
  apply(st, { kind: "event", id: 3, type: "flame", checked: false });    // 끊긴 사이 새로 생긴 경보
  assert.deepEqual([...st.events.keys()].sort(), [1, 2, 3], "묶음을 다 받기 전에는 지우지 않음");
  finishResync(st);
  assert.deepEqual([...st.events.keys()].sort(), [2, 3]);
  assert.deepEqual(st.linkAlerts, {});
  // 맞추는 중 다시 끊기면 그만둠: 그 뒤 finishResync가 불려도 아무것도 안 지움
  startResync(st);
  cancelResync(st);
  finishResync(st);
  assert.deepEqual([...st.events.keys()].sort(), [2, 3]);

  const app = await bootApp("?fake&admin", "resync");
  const { el, fake } = app;
  const ob = fake.emit("obstacle", "A");
  const fl = fake.emit("floor_object", "B");
  await tickWait();
  await app.click({ popupClose: "1" });
  fake.drop();
  await tickWait();
  fake.events.find((e) => e.id === ob.id).checked = true; // 다른 화면에서 해제됨 (이 화면은 못 받음)
  await tickWait(2100 + 1600); // 다시 붙고(2초) 첫 묶음 맞추기(1.5초)
  const list = el("alerts").innerHTML;
  assert.ok(!list.includes(`data-alert="${ob.id}"`), "끊긴 사이 해제된 경보는 지움");
  assert.ok(list.includes(`data-alert="${fl.id}"`), "열린 경보는 그대로");
  app.stop();
}

// ---------- 로봇 카드: 같은 내용이면 다시 넣지 않고, 카드를 누르고 있는 동안은 미룸 (버튼 클릭이 안 빠지게) ----------
{
  const app = await bootApp("?fake&admin", "card-press");
  const { el, fake } = app;
  fake.robots.A.marker = 6;
  fake.halt("A", "stop"); // 세워 둬야 tick에 배터리가 줄지 않아 시험 값이 그대로
  await tickWait();
  const before = el("robot-list").innerHTML;
  app.pointer({ target: { closest: (sel) => (sel === "#robot-list" ? {} : null) } });
  fake.robots.A.battery = 12; // 카드 내용이 바뀌는 state
  fake.tick();
  await tickWait();
  assert.equal(el("robot-list").innerHTML, before, "누르는 동안은 그대로");
  app.pointerUp();
  await tickWait(5);
  assert.notEqual(el("robot-list").innerHTML, before, "손을 떼면 그림");
  assert.match(el("robot-list").innerHTML, /배터리 12%/);
  // pointerup이 안 와도(창 밖에서 손을 뗌) 1.5초가 지나면 다시 그림
  app.pointer({ target: { closest: (sel) => (sel === "#robot-list" ? {} : null) } });
  fake.robots.A.battery = 11;
  fake.tick();
  await tickWait();
  assert.match(el("robot-list").innerHTML, /배터리 12%/, "누른 직후는 미룸");
  await tickWait(1600);
  fake.tick();
  await tickWait();
  assert.match(el("robot-list").innerHTML, /배터리 11%/, "1.5초 지나면 pointerup 없이도 그림");
  app.stop();
}

// ---------- 맵 v5: 가짜 로봇 4대의 충전 고리 단계 (out · in · queue)와 줄 순서 ----------
{
  const app = await bootApp("?fake&admin", "dock-v5");
  const { el, fake } = app;
  const card = (n) => el("robot-list").innerHTML.split("<li").find((x) => x.includes(`>MD-${n}<`));
  assert.match(card("C"), /충전 스테이션 1번째/);
  assert.match(card("D"), /충전 스테이션 2번째/);
  fake.dock("A", "out");
  fake.dock("B", "in");
  await tickWait();
  assert.match(card("A"), /충전 스테이션에서 나가는 중/);
  assert.match(card("B"), /충전 스테이션으로 들어가는 중/);
  // 들어온 B는 줄 맨 뒤 (3번째). 지도에서는 줄 자리 3번 (990, 1539)
  fake.dock("B", "queue");
  await tickWait();
  assert.match(card("B"), /충전 스테이션 3번째/);
  const svg = el("map .robots").innerHTML;
  assert.equal((svg.match(/robot-dock/g) || []).length, 3);
  assert.ok(svg.includes('x="990" y="1548"') && svg.indexOf(">MD-B<") > svg.indexOf(">MD-D<"), "줄 순서대로 자리");
  // 맨 앞 C가 나가면 D가 1번째, B가 2번째
  fake.dock("C", "out");
  await tickWait();
  assert.match(card("D"), /충전 스테이션 1번째/);
  assert.match(card("B"), /충전 스테이션 2번째/);
  app.stop();
}

// ---------- 전체 정지 (server #121 POST /fleet/stop): 켜기는 바로, 풀기만 한 번 더 묻기, 띠, 켜져 있으면 다시 출발 대신 까닭 ----------
{
  const { createStore, apply } = await import("./js/store.js");
  const st = createStore();
  assert.equal(st.halted, false, "예전 서버는 halt를 안 보냄");
  apply(st, { kind: "halt", on: true });
  assert.equal(st.halted, true);
  apply(st, { kind: "halt", on: false });
  assert.equal(st.halted, false);

  const app = await bootApp("?fake&admin", "fleet-stop");
  const { el, fake } = app;
  const card = (n) => el("robot-list").innerHTML.split("<li").find((x) => x.includes(`>MD-${n}<`));
  assert.match(el("fleet-stop").innerHTML, /data-fleet-stop="on">전체 정지<\/button>/);
  assert.equal(el("halt-banner").hidden, true);
  // 비상 정지라 묻지 않고 한 번에 켜짐: 띠, 모든 로봇 멈춤, 다시 출발 대신 까닭
  await app.click({ fleetStop: "on" });
  await tickWait();
  assert.equal(fake.halted, true);
  assert.equal(el("halt-banner").hidden, false);
  assert.match(el("fleet-stop").innerHTML, /전체 정지 중.*data-fleet-stop="off">전체 정지 풀기/s);
  for (const n of ["A", "B", "C", "D"]) assert.match(card(n), /관리자 정지/);
  assert.match(card("A"), /전체 정지 중이라 다시 출발할 수 없음/);
  assert.ok(!card("A").includes("data-resume"), "켜져 있는 동안은 다시 출발 버튼 없음 (서버가 409)");
  // 다시 붙어도 서버 첫 묶음의 halt로 그대로
  fake.drop();
  await tickWait(2100);
  assert.equal(el("halt-banner").hidden, false);
  // 풀기는 한 번 더 묻고(취소하면 그대로), 풀어도 로봇은 그대로 서 있음 (서버가 스스로 안 내보냄)
  await app.click({ fleetStop: "off" });
  assert.equal(fake.halted, true, "묻는 동안은 아직 안 보냄");
  assert.match(el("fleet-stop").innerHTML, /로봇은 스스로 출발하지 않으니/);
  await app.click({ fleetStopCancel: "1" });
  assert.ok(!el("fleet-stop").innerHTML.includes("로봇은 스스로 출발하지 않으니"), "취소");
  assert.equal(fake.halted, true);
  await app.click({ fleetStop: "off" });
  await app.click({ fleetStop: "off", sure: "1" });
  await tickWait();
  assert.equal(fake.halted, false);
  assert.equal(el("halt-banner").hidden, true);
  assert.match(card("A"), /data-resume="A">다시 출발/);
  // 못 보내면 까닭 (가짜 서버 잠금: 비밀번호가 틀린 것처럼 401)
  fake.adminPassword = "nope";
  await app.click({ fleetStop: "on" });
  await tickWait();
  fake.adminPassword = null;
  assert.match(el("fleet-stop").innerHTML, /전체 정지를 보내지 못했습니다/);
  app.stop();
}

// 가짜 서버: 대피 안내 중인 로봇에는 stop을 보내지 않음, 켜져 있으면 resume 409 + 까닭
{
  const f = new FakeServer({ seed: 3, defer: (fn) => fn() });
  f.setMode("evacuate");
  const guided = Object.values(f.robots).filter((r) => r.status === "guide").map((r) => r.name);
  const res = await f.fetch("/fleet/stop", { method: "POST", body: JSON.stringify({ on: true }) });
  assert.deepEqual(await res.json(), { halted: true });
  for (const n of guided) assert.equal(f.robots[n].status, "guide", "대피 안내는 그대로");
  const r409 = await f.fetch("/robots/A/cmd", { method: "POST", body: JSON.stringify({ cmd: "resume" }) });
  assert.equal(r409.status, 409);
  assert.match((await r409.json()).detail, /^전체 정지 중/);
  assert.equal((await f.fetch("/fleet/stop", { method: "POST", body: JSON.stringify({ on: "yes" }) })).status, 400);
}

// ---------- 안전모 미착용 기록 (관리자 화면 따로 칸, 사진 없음) ----------
{
  const NOW = new Date(2026, 10, 26, 15, 0, 0).getTime();
  const sec = (d, h) => Math.floor(new Date(2026, 10, d, h, 0, 0).getTime() / 1000);
  const st = createStore();
  apply(st, { kind: "event", id: 1, robot: "A", type: "helmet", ts: sec(25, 10), marker: 7, photo: "/photos/1.jpg", checked: false });
  apply(st, { kind: "event", id: 2, robot: "B", type: "helmet", ts: sec(26, 9), marker: 7, checked: false });
  apply(st, { kind: "event", id: 3, robot: "C", type: "helmet", ts: sec(26, 11), marker: 3, checked: false });
  apply(st, { kind: "event", id: 4, robot: "C", type: "obstacle", ts: sec(26, 12), marker: 3, checked: false });
  loadHistory(st, [{ kind: "event", id: 0, robot: "D", type: "helmet", ts: sec(24, 8), marker: 7, checked: true, false_alarm: false }]);
  const h = helmetLog(st, NOW);
  assert.equal(h.today, 2);
  assert.equal(h.total, 4, "지난 경보에서 받아 온 것도 셈");
  assert.deepEqual(h.byMarker, [{ marker: 7, count: 3 }, { marker: 3, count: 1 }]);
  assert.deepEqual(h.recent.map((e) => e.id), [3, 2, 1, 0]);

  // 화면: 기록 탭 안전모 칸에 오늘 건수 · 위치 · 최근 기록. 새 안전모 경보에 팝업 · 경보음은 없고,
  // 최근 경보 · 경보 이력 · 안전 현황에도 안 나옴. 칸의 줄을 누르면 사진 팝업 (해제 버튼 없음)
  const app = await bootApp("?fake&admin", "helmet");
  const { el, fake } = app;
  await tickWait(550);
  assert.equal(el("helmet-panel").hidden, false);
  assert.match(el("helmet").innerHTML, /기록이 없습니다/);
  const levelBefore = el("level").textContent;
  fake.robots.A.marker = 7;
  const orig = fake.robots.A.eventFields.bind(fake.robots.A);
  fake.robots.A.eventFields = (t) => ({ ...orig(t), photo: "/photos/A_1127_100000.jpg" });
  const hm = fake.emit("helmet", "A");
  await tickWait();
  assert.match(el("helmet").innerHTML, /<b>오늘 1건<\/b>/);
  assert.match(el("helmet").innerHTML, /마커 7 1건/);
  assert.match(el("helmet").innerHTML, />MD-A</);
  assert.match(el("helmet").innerHTML, new RegExp(`data-alert="${hm.id}"`));
  assert.match(el("helmet").innerHTML, /<span class="helmet-photo">사진<\/span>/);
  assert.ok(!el("alerts").innerHTML.includes(`data-alert="${hm.id}"`));
  assert.ok(!el("history").innerHTML.includes(`data-alert="${hm.id}"`));
  // 안전모 기록도 10건씩 쪽 번호
  assert.ok(!el("helmet").innerHTML.includes("data-mpage"), "10건 이하면 쪽 번호 없음");
  for (let i = 0; i < 11; i++) fake.emit("helmet", "B");
  await tickWait();
  assert.equal((el("helmet").innerHTML.match(/class="helmet-btn"/g) || []).length, 10);
  assert.match(el("helmet").innerHTML, /data-mpage="1">2</);
  await app.click({ mpage: "1" });
  assert.equal((el("helmet").innerHTML.match(/class="helmet-btn"/g) || []).length, 2);
  assert.match(el("helmet").innerHTML, new RegExp(`data-alert="${hm.id}"`), "가장 오래된 것은 둘째 쪽");
  await app.click({ mpage: "0" });
  assert.equal(el("popup").hidden, true, "새 안전모 경보에 팝업 안 뜸");
  assert.equal(el("level").textContent, levelBefore);
  // 누르면 사진 팝업, 해제 · 오탐 버튼 없음
  await app.click({ alert: String(hm.id) });
  const d = el("popup").innerHTML;
  assert.equal(el("popup").hidden, false);
  assert.match(d, /안전모 미착용 경보/);
  assert.match(d, /<img src="\/photos\/A_1127_100000.jpg"/);
  assert.match(d, /<dt>위치<\/dt><dd>마커 7<\/dd>/);
  assert.ok(!d.includes("data-check"), "해제 버튼 없음");
  assert.match(d, /현장에서 음성으로 안내함/);
  await app.click({ popupClose: "1" });
  assert.equal(el("popup").hidden, true);
  app.stop();
}

// 경보 이력: 해제된 경보도 남는다. 해제 시각은 두지 않는다
{
  const st = createStore();
  apply(st, { kind: "event", id: 1, robot: "A", type: "obstacle", checked: false }, 1000);
  apply(st, { kind: "event", id: 1, robot: "A", type: "obstacle", checked: true }, 5000);
  const { alertHistory } = await import("./js/store.js");
  const h = alertHistory(st);
  assert.equal(h.length, 1);
  assert.equal(h[0].event.checked, true);
  assert.ok(!("checkedAt" in h[0]));
}

// ---------- 로봇 상태 (health, 이슈 #54 · edge #55) ----------
{
  const { robotHealth, safeLink, HEALTH_NOT_YET } = await import("./js/store.js");
  const good = {
    board: { ok: true, version: "dog-1.18.2", age_s: 0.16, line: 80, sonar_cm: 60, error: null },
    cam: { ok: true, fps: 14, age_s: 0.04 },
    model: { ready: false, version: null },
    pi: { cpu_temp_c: 46.9, cpu_pct: 23.4, mem_pct: 41, undervolt: false, throttled: false },
    web: "http://192.168.0.141:8080",
    floor_web: null,
  };
  assert.equal(robotHealth({ status: "patrol" }), null, "health가 없으면(예전 Pi) 표시 안 함");
  const h = robotHealth({ health: good });
  assert.deepEqual(h.problems, [], "아직 없는 AI 모델은 문제로 안 봄");
  assert.deepEqual(h.notYet, ["AI 모델"]);
  assert.deepEqual(HEALTH_NOT_YET, ["model"]);
  assert.deepEqual(h.pi, ["46.9°C", "CPU 23%", "메모리 41%"]);
  assert.equal(h.web, "http://192.168.0.141:8080");
  assert.equal(h.floorWeb, null, "바닥 비전 화면이 꺼져 있으면 링크 없음");

  const bad = robotHealth({ health: { ...good, board: { ...good.board, ok: false, error: "E1" }, cam: { ok: false, fps: 0, age_s: 6 },
    pi: { ...good.pi, undervolt: true }, floor_web: "http://192.168.0.141:8090" } });
  assert.deepEqual(bad.problems, ["보드 응답 없음 (마지막 오류 E1)", "카메라 영상 끊김", "Pi 전원 전압 부족"]);
  assert.equal(bad.floorWeb, "http://192.168.0.141:8090");
  // edge는 board.error를 배열로 보냄 (dog_link.last_error 튜플): 쉼표 없이 띄어 씀
  const arr = (error) => robotHealth({ health: { ...good, board: { ...good.board, ok: false, error } } }).problems[0];
  assert.equal(arr(["F", "비전 모듈 없음"]), "보드 응답 없음 (마지막 오류 F 비전 모듈 없음)");
  assert.equal(arr(["F", null]), "보드 응답 없음 (마지막 오류 F)");
  assert.equal(arr([]), "보드 응답 없음", "빈 배열이면 오류 없음과 같음");
  // 응답 시간: 오는 칸만 숫자로, 기준(TIMING_LIMITS, 지금은 rtt_ms 500)을 넘으면 상태 문제로
  {
    const { TIMING_LIMITS } = await import("./js/store.js");
    assert.deepEqual(TIMING_LIMITS, { rtt_ms: 500 });
    const t = robotHealth({ rtt_ms: 120, health: { ...good, board: { ...good.board, age_s: 0.1, ack_ms: 40 }, pi: { ...good.pi, loop_ms: 30 }, model: { ready: false, ms: 85 } } });
    assert.deepEqual(t.timing.map((x) => `${x.name} ${x.text}`), ["서버 왕복 120ms", "보드 값 0.1초 전", "보드 응답 40ms", "Pi 한 바퀴 30ms", "추론 85ms"]);
    assert.deepEqual(t.problems, []);
    const slow = robotHealth({ rtt_ms: 650, health: good });
    assert.deepEqual(slow.problems, ["서버 응답 느림 (왕복 650ms)"]);
    assert.equal(slow.timing[0].over, true);
    assert.deepEqual(robotHealth({ rtt_ms: 90 }).timing.map((x) => x.name), ["서버 왕복"], "health 없이 rtt만 와도 보임");
    assert.equal(robotHealth({ status: "idle" }), null, "둘 다 없으면 없음");
  }
  // 보드가 괜찮으면 지난 오류는 안 보여 줌
  assert.deepEqual(robotHealth({ health: { ...good, board: { ...good.board, error: "old" } } }).problems, []);
  // Pi가 아닌 곳: pi 값이 모두 null이면 줄을 숨김, undervolt null은 문제 아님
  const win = robotHealth({ health: { ...good, pi: { cpu_temp_c: null, cpu_pct: null, mem_pct: null, undervolt: null, throttled: null }, web: null } });
  assert.deepEqual(win.pi, []);
  assert.deepEqual(win.problems, []);
  assert.equal(win.web, null);
  // 링크는 http(s)만
  for (const u of ["javascript:alert(1)", "http://a b", 'http://x"onmouseover', "ftp://x", 3, null]) assert.equal(safeLink(u), null, String(u));
  assert.equal(safeLink("https://10.0.0.5:8080/"), "https://10.0.0.5:8080/");

  // 관리자 화면 카드: 평소에는 Pi 줄 · 아직 없음 · 디버그 화면 링크, 고장이면 주황 줄과 문구 (소리 · 팝업 없음)
  globalThis.AudioContext = FakeAudioContext;
  const app = await bootApp("?fake&admin", "health");
  const { el, fake } = app;
  await tickWait(550);
  await app.click({ sound: "1" });
  const card = (label) => el("robot-list").innerHTML.split("<li").find((x) => x.includes(`>${label}<`));
  assert.match(card("MD-A"), /Pi <span>46\.9°C<\/span> · <span>CPU 23%<\/span> · <span>메모리 41%<\/span>/);
  assert.match(card("MD-A"), /아직 없음:<\/span> <span>AI 모델<\/span><\/div>/);
  assert.match(card("MD-A"), /<a href="http:\/\/127\.0\.0\.1:8080" target="_blank" rel="noopener noreferrer">디버그 화면<\/a>/);
  assert.ok(!card("MD-A").includes("바닥 비전 화면"));
  assert.ok(!card("MD-A").includes("health-bad"));
  beeps = 0;
  fake.healthBad("A", "cam");
  await tickWait();
  assert.match(card("MD-A"), /class="ok health-bad"/);
  assert.match(card("MD-A"), /<div class="place">[^<]*<\/div><div class="health-problem">카메라 영상 끊김<\/div>/, "문제 문구는 위치 바로 아래");
  assert.equal(beeps, 0, "로봇 상태 문제는 소리 없음");
  assert.equal(el("popup").hidden, true, "팝업 없음");
  fake.healthOk("A");
  await tickWait();
  assert.ok(!card("MD-A").includes("health-bad"));
  assert.ok(!card("MD-A").includes("카메라 영상 끊김"));
  app.stop();

  // 기본 화면에는 로봇 카드가 없으니 상태도 없음
  const app2 = await bootApp("?fake", "health-basic");
  assert.ok(!app2.el("robot-list").innerHTML.includes("디버그 화면"));
  app2.stop();
}

// ---------- 불꽃 경보 자리: 로봇이 가던 방향으로 [마커, 다음 마커] 길 (server/api.py flame_at과 같음) ----------
{
  assert.deepEqual(flameWhere(11, "W"), [11, 10], "11에서 서쪽으로 가면 11-10 사이");
  assert.deepEqual(flameWhere(7, "S"), [7, 12]);
  assert.equal(flameWhere(11, null), 11, "방향을 모르면 마커 하나");
  assert.equal(flameWhere(10, "W"), 10, "그 방향에 길이 없으면 마커 하나");
  assert.equal(flameWhere(99, "W"), null);
  const st = createStore();
  apply(st, { kind: "state", robot: "A", marker: 12 });
  apply(st, { kind: "event", id: 1, type: "flame", robot: "A", marker: 12 });
  assert.equal(alertWhere(st, { id: 1, marker: 12 }), 12, "처음 마커만 봤으면 방향 모름");
  apply(st, { kind: "state", robot: "A", marker: 11 });
  assert.equal(st.heading.A, "W");
  apply(st, { kind: "event", id: 2, type: "flame", robot: "A", marker: 11 });
  apply(st, { kind: "event", id: 3, type: "obstacle", robot: "A", marker: 11 });
  assert.deepEqual(alertWhere(st, { id: 2, marker: 11 }), [11, 10]);
  assert.equal(alertWhere(st, { id: 3, marker: 11 }), 11, "불꽃 감지만 길로 봄");
  apply(st, { kind: "state", robot: "A", marker: 10 });
  apply(st, { kind: "event", id: 2, type: "flame", robot: "A", marker: 11, photo: "x" });
  assert.deepEqual(alertWhere(st, { id: 2, marker: 11 }), [11, 10], "사진이 뒤에 붙어 와도 처음 자리 그대로");
  assert.match(alertSpot([11, 10]), /alert-path/, "작은 지도는 길을 칠함");
  assert.match(alertSpot(11), /<circle/);
}

// ---------- 불꽃 감지 팝업에서 화재 확정 → 대피 모드, 불난 곳은 그 경보의 마커 ----------
{
  globalThis.AudioContext = FakeAudioContext;
  const app = await bootApp("?fake&admin", "fireconfirm");
  const { el, fake } = app;
  await tickWait(550);
  fake.robots.A.marker = 6;
  const fl = fake.emit("flame", "A");
  await tickWait();
  await app.click({ fire: String(fl.id) });
  await app.click({ fire: String(fl.id), sure: "1" });
  await tickWait();
  assert.equal(fake.mode, "evacuate");
  assert.equal(fake.evac.fire, 6, "불꽃 감지 마커가 불난 곳");
  assert.equal(el("evacuate").hidden, false);
  assert.match(el("popup").innerHTML, /data-evac-view="1"/, "화재 확정 뒤 팝업은 대피 경로 확인으로 바뀜");
  assert.ok(!el("popup").innerHTML.includes("data-fire="), "대피 중에는 화재 확정 버튼 없음");
  assert.match(el("evacuate-actions").innerHTML, /data-evac-mute="1"/, "경보음을 안 켰어도 대피 소리는 나므로 멈춤 버튼");
  // 로봇이 가던 방향을 알면 두 마커 사이 길: 12 → 11로 서쪽으로 가다 11에서 불꽃 → 11-10 사이 길을 [[11, 10]]으로 보냄
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await fake.fetch(`/events/${fl.id}/check`, { method: "POST" });
  fake._push({ ...fake.robots.A.state?.() ?? {}, kind: "state", robot: "A", marker: 12 });
  fake._push({ ...fake.robots.A.state?.() ?? {}, kind: "state", robot: "A", marker: 11 });
  fake.robots.A.marker = 11;
  const flSeg = fake.emit("flame", "A");
  await tickWait();
  await app.click({ alert: String(flSeg.id) });
  assert.match(el("popup").innerHTML, /마커 11-10 사이/, "팝업 위치 글은 두 마커 사이");
  await app.click({ fire: String(flSeg.id), sure: "1" });
  await tickWait();
  assert.deepEqual(fake.evac.fires, [[10, 11]], "11-10 사이 길이 불");
  await fake.fetch(`/events/${flSeg.id}/check`, { method: "POST" });
  // 마커가 지도에 없는 값이면(보드가 두 마커를 같이 읽은 "12+15" 등) fire 없이 대피
  // (서버 #89는 fire 없이 대피하면 열린 불꽃 감지 자리를 불로 보므로, 앞의 6번 경보는 닫아 둔다)
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await fake.fetch(`/events/${fl.id}/check`, { method: "POST" });
  assert.equal((await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate", fire: 99 }) })).status, 400, "가짜 서버도 없는 마커는 400");
  for (const bad of [[], [6, 99], [[6, 8]], ["7"], true]) {
    assert.equal((await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "evacuate", fire: bad }) })).status, 400, `fire ${JSON.stringify(bad)}는 400`);
  }
  await tickWait();
  const odd = fake._addEvent(fake.robots.B, "flame", { marker: "12+15" });
  await app.click({ alert: String(odd.id) });
  await app.click({ fire: String(odd.id), sure: "1" });
  await tickWait();
  assert.equal(fake.mode, "evacuate", "마커가 이상해도 대피는 됨");
  assert.equal(fake.evac.fire, null);
  assert.deepEqual(fake.evac.fires, [], "지도에 없는 마커의 불꽃 감지는 불로 안 봄");

  // 화재 확정 응답이 WebSocket mode보다 먼저 와도(여기서는 mode가 아예 안 옴) 누른 화면에서 대피 소리
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await tickWait();
  await app.click({ popupClose: "1" });
  app.pointer(); // 경보음은 꺼 둔 채로, 누른 적만 있음
  const realPush = fake._push.bind(fake);
  fake._push = (m) => { if (m.kind !== "mode" && m.kind !== "evac") realPush(m); };
  const fl2 = fake.emit("flame", "A");
  await tickWait();
  beeps = 0;
  await app.click({ fire: String(fl2.id), sure: "1" });
  assert.equal(fake.mode, "evacuate");
  assert.ok(beeps > 0, "응답만 받아도 대피 소리");
  assert.match(el("evacuate-actions").innerHTML, /data-evac-mute="1"/);
  fake._push = realPush;
  await fake.fetch("/mode", { method: "POST", body: JSON.stringify({ mode: "normal" }) });
  await tickWait();
  await app.click({ popupClose: "1" });

  // 보내기 실패 문구는 팝업을 닫으면 지움
  const realFetch = fake.fetch.bind(fake);
  fake.fetch = async (path, opts) => (path === "/mode" ? new Response("{}", { status: 500 }) : realFetch(path, opts));
  const fl3 = fake.emit("flame", "A");
  await tickWait();
  await app.click({ alert: String(fl3.id) });
  await app.click({ fire: String(fl3.id), sure: "1" });
  assert.match(el("popup").innerHTML, /화재 확정을 보내지 못했습니다/);
  fake.fetch = realFetch;
  await app.click({ popupClose: "1" });
  await app.click({ alert: String(fl3.id) });
  assert.ok(!el("popup").innerHTML.includes("보내지 못했습니다"), "닫았다 열면 지난 오류 없음");

  // 해제한(오탐) 불꽃 감지를 경보 이력에서 열면 화재 확정 버튼 없음
  await app.click({ check: String(fl3.id), falseAlarm: "1" });
  await tickWait();
  await app.click({ alert: String(fl3.id) });
  assert.match(el("popup").innerHTML, /불꽃 감지/);
  assert.ok(!el("popup").innerHTML.includes("data-fire="), "해제한 경보에는 화재 확정 버튼 없음");
  app.stop();
}

// ---------- 사람 호출 (link_alert, 이슈 #39) ----------
{
  const { linkAlertList, linkAlertText, HOLD_TEXT } = await import("./js/store.js");
  const st = createStore();
  apply(st, { kind: "link_alert", robot: "B", marker: 3, stop_marker: 1, online: false, active: true }, 1000);
  apply(st, { kind: "link_alert", robot: "A", marker: 9, stop_marker: null, online: false, active: true }, 2000);
  assert.deepEqual(linkAlertList(st).map((a) => a.robot), ["B", "A"], "먼저 온 것부터");
  assert.equal(linkAlertText(linkAlertList(st)[0]), "MD-B 연결 끊김, 마커 1로 가 주세요");
  assert.equal(linkAlertText(linkAlertList(st)[1]), "MD-A 연결 끊김, 마커 9로 가 주세요", "멈출 마커를 모르면 마지막 마커");
  apply(st, { kind: "link_alert", robot: "B", marker: 3, stop_marker: 1, online: true, active: false }, 3000);
  assert.deepEqual(linkAlertList(st).map((a) => a.robot), ["A"], "active false면 내림");
  apply(st, { kind: "state", robot: "A", status: "idle", marker: 9, hold: "server" }, 3500);
  assert.deepEqual(linkAlertList(st).map((a) => a.robot), ["A"], "call_human 칸이 없으면 그대로");
  apply(st, { kind: "state", robot: "A", status: "idle", marker: 9, hold: "server", call_human: true }, 3600);
  assert.equal(linkAlertList(st).length, 1);
  apply(st, { kind: "state", robot: "A", status: "patrol", marker: 9, hold: null, call_human: false }, 3700);
  assert.equal(linkAlertList(st).length, 0, "active:false를 못 받아도 state call_human false면 내림");
  assert.equal(HOLD_TEXT.server, "서버 연결 끊김으로 정지");
  assert.deepEqual(robotStop({ status: "idle", marker: 1, hold: "server" }), { hold: "server", reason: "서버 연결 끊김으로 정지" });

  globalThis.AudioContext = FakeAudioContext;
  const app = await bootApp("?fake&admin", "link");
  const { el, fake } = app;
  // 화면을 연 직후 첫 묶음에 온 사람 호출은 울리지 않음 (이미 떠 있던 것)
  await app.click({ sound: "1" });
  beeps = 0;
  fake.linkLost("A", 9);
  await tickWait();
  assert.equal(el("link-alerts").hidden, false);
  assert.equal(beeps, 0, "첫 묶음의 사람 호출은 소리 없음");
  fake.linkBack("A");
  await tickWait(550);
  beeps = 0;
  fake.robots.B.marker = 3;
  fake.linkLost("B", 1);
  await tickWait();
  assert.equal(el("link-alerts").hidden, false);
  assert.match(el("link-alerts").innerHTML, /사람 호출<\/b> MD-B 연결 끊김, 마커 1로 가 주세요/);
  assert.match(el("link-alerts").innerHTML, /마지막으로 본 마커 3/);
  assert.equal(beeps, 2, "사람 호출 경보음 2번");
  fake._push(fake.linkAlerts.B);
  await tickWait();
  assert.equal(beeps, 2, "같은 사람 호출이 다시 와도 안 울림");
  // 서버는 사람 호출 때 state를 다시 보내지 않으므로(call_human은 끊기기 전 값 false) 카드는 link_alert로 판단
  const card = el("robot-list").innerHTML.split("<li").find((x) => x.includes(">MD-B<"));
  assert.match(card, /사람 호출 중/);
  assert.match(card, /서버 연결 끊김으로 정지/);
  fake.linkBack("B");
  await tickWait();
  assert.equal(el("link-alerts").hidden, true);
  assert.ok(!el("robot-list").innerHTML.includes("사람 호출 중"));

  // 대시보드가 끊긴 사이에 풀린 경우: active:false는 못 받고 state(call_human false)만 옴
  fake.linkLost("B", 1);
  await tickWait();
  assert.equal(el("link-alerts").hidden, false);
  fake.robots.B.callHuman = false;
  delete fake.linkAlerts.B;
  fake._push(fake._stateMsg(fake.robots.B));
  await tickWait();
  assert.equal(el("link-alerts").hidden, true, "state call_human false로 띠 내림");

  // stop_marker를 모르면 "마커 5로 가 주세요"만 (같은 마커를 괄호로 또 쓰지 않음)
  fake._push({ kind: "link_alert", robot: "B", marker: 5, stop_marker: null, online: false, active: true });
  await tickWait();
  assert.match(el("link-alerts").innerHTML, /마커 5로 가 주세요/);
  assert.ok(!el("link-alerts").innerHTML.includes("마지막으로 본 마커"));
  app.stop();

  // 기본 화면에도 띠 (경보음은 없음). 화면을 열 때 이미 떠 있던 사람 호출도 보임
  const app2 = await bootApp("?fake", "link-basic");
  app2.fake.linkLost("C", 12);
  await tickWait();
  assert.match(app2.el("link-alerts").innerHTML, /MD-C 연결 끊김, 마커 12로 가 주세요/);
  app2.stop();
}

{
  const seen = (label) => loggedErrors.find((a) => a[0] === label);
  for (const label of ["경보 해제 실패", "다시 출발 실패", "화재 확정 실패", "관리자 확인 실패 (서버에 못 물음)"]) {
    const a = seen(label);
    assert.ok(a, `console.error 없음: ${label}`);
    assert.ok(a.at(-1) instanceof Error && a.at(-1).stack, `스택 없음: ${label}`);
  }
}

console.log("dashboard selfcheck OK");
