# 관제 서버 · 채웅

노트북에서 돌립니다. 여러 대를 엮는 판단을 맡습니다.

| 파일 | 하는 일 |
|---|---|
| `fleet.py` | 로봇 상태(대기·순찰·막힘 정지·출동·대피 안내·복귀) · 마커로 구역 위치 계산 |
| `events.py` | 이벤트 기록 (화재 판단은 사람: 대시보드 "화재 확정" → `POST /mode` fire) |
| `dispatch.py` | 대피 안내: 불난 마커(여러 개 가능)와 그 주변 위험 구역을 피해 반대편 출구로, 마커마다 출구 방향(화살표) 계산. 충전 교대 · 출동 · 합류점 우선권은 아직 |
| `route.py` | 동선 계산 · 다음 마커, 갈림길 방향 `turn_at(역할, 지난 마커, 지금 마커, going)` → left · right · straight · follow. 서버(교통 정리)와 Pi(보드에 방향 명령)가 같이 씀 |
| `traffic.py` | 교통 정리 · 다음 마커 예약(먼저 찍은 로봇 우선, 같은 마커면 wait), 도크 길 한 대씩, 배터리 확인 지점(A 13, B 8)에서 서버가 dock |
| `fake_robots.py` | 가짜 로봇. MQTT로 상태·이벤트를 흉내 내 로봇 없이 서버·대시보드 개발 |
| `logsetup.py` | 로그 설정 (형식 · 파일 · 레벨). 진입점(api · fake_robots)에서 한 번만 부름 |
| `api.py` | FastAPI: WebSocket `/ws`, 사진 `POST·GET /photos`, 경보 닫기(정탐·오탐), 지난 경보 `GET /events`, 관리자 잠금 (실행 진입점) |

- 입력: `potent/{로봇}/state` · `event`, 사진 업로드, 대시보드 체크
- 출력: `potent/{로봇}/cmd` · `potent/mode`, 대시보드 WebSocket ([docs/protocol.md](../docs/protocol.md) 2·3절)
- 기록: 이벤트·사진을 SQLite에 (`server/photos/`, `*.sqlite3`은 커밋 안 함)
- MQTT 브로커: Mosquitto (노트북에 설치, 포트 1883)
- 도크: 마커 15(줄기 끝 출입구) 아래 사각형 검정 선. 로봇은 그 위에 줄지어 섬. 들어온 순서가 줄 순서이고, 서버를 켤 때 이미 서 있던 로봇은 `.env` `DOCK_ORDER`(맨 앞부터, 예 `A,B,C,D`) 또는 이름 순
- 출발: 서버 자동. 빈 역할(A·B)이 있으면 도크 줄 맨 앞 로봇을 내보냄 (배터리 `BATTERY_START` 60% 이상일 때. 맨 앞이 못 나가면 뒤 로봇도 안 나감). Pi가 state에 hold(정지 이유)를 보내면 안 내보냄 (hold 칸이 없는 예전 Pi도 안 내보냄), 대피 중에도 안 내보냄. 켜고 마커를 아직 못 읽었으면 도크로 봄
- 대피 안내: evacuate가 되면 (`POST /mode {"mode": "evacuate", "fire": 마커 또는 [마커, …]}`, `fire`는 관리자 화재 확정 · 지도에 없는 마커면 400) 대시보드에 `{"kind": "evac", "fire", "fires", "danger", "exits", "arrows": [{"marker", "dir", "exit", "path"}]}`, 로봇에 `guide(arrow)` (도크에서 쉬는 로봇 제외). 대피를 해제하면 guide로 세운 로봇에 `resume`을 보내 순찰로 돌려보냄 (관리자 stop · 안전 정지된 로봇은 그대로). 출구는 `map_config.EXITS` (5 비상구 1 옆, 9 비상구 2 옆)
- 불 자리는 마커 또는 두 마커 사이 길: `fire`에 `[[6, 7]]`처럼 주면 6-7 사이 길이 불 (그 길은 못 지나가고 양 끝 6 · 7이 위험 구역). 불꽃 경보는 로봇이 가던 방향을 알면 지난 마커와 앞 마커 사이 길로, 모르면 지난 마커로 봄
- 불 위치는 고정이 아님: `fire` 없이 확정하면 최근 `FIRE_EVENT_S`(300초) 안의 닫히지 않은 불꽃 경보 마커를 불로 봄. 대피 중에 다른 마커에서 불꽃 경보가 오면 불이 번진 것으로 보고 더해서 대피 길을 다시 구해 대시보드 · 로봇에 다시 보냄 (`fire`는 처음 불, `fires`는 전부)
- 반대편으로 유도: 불난 마커는 길에서 빼고, 거기서 `FIRE_DANGER_HOPS`(1칸) 안은 위험 구역(`danger`). 위험 구역 마커를 지날 때마다 `FIRE_DANGER_PENALTY`(2000, 지도 폭)만큼 먼 길로 치고, 위험 구역 안 출구는 `FIRE_EXIT_PENALTY`(1000)를 더 쳐서 반대편 출구를 고름. 예: 6에서 불 → 2 · 7 · 10은 9로, 바로 옆이 출구인 1만 5로. 출구에 서 있으면 거기서 나감. 값은 `map_config.py`에서 바꿈
- 연결 끊김 (#39): 서버가 1초마다 `potent/server/alive` `{"ts", "mode"}` (retain 안 함). 로봇은 5초(`ROBOT_LOST_S`) 안 오면 다음 마커까지 가서 멈춤(`hold: "server"`), 서버는 7초(`ONLINE_SEC`) 넘게 state가 없으면 끊김으로 보고 그 로봇의 지금 · 다음 마커를 막고 역할을 비우지 않음. 30초(`CALL_HUMAN_SEC`) 안에 다시 붙으면 길이 빈 걸 확인하고 한 대씩 `resume`, 넘으면 대시보드에 `{"kind": "link_alert", "robot", "marker", "stop_marker", "online", "active"}`로 사람 호출하고 자동 출발 안 함 (관리자가 `resume`을 보내 hold가 풀리면 `active: false`)
- 로그: `날짜 시각 레벨 로거 파일:줄 문구` 형식으로 화면과 `server/logs/server.log`(가짜 로봇은 `fake.log`)에 같이 남김. 1MB씩 5개까지 돌려 씀, utf-8, 커밋 안 함. server 계층은 INFO, paho · uvicorn은 WARNING 이상만. `--verbose`나 `.env`의 `LOG_LEVEL=DEBUG`로 DEBUG까지, `LOG_DIR`로 폴더 변경
- 마커 못 읽음 안전장치: 걷는 중(patrol · go · dock) `NO_MARKER_STOP_S`(20초) 넘게 새 마커를 못 읽으면 서버가 그 로봇에 `stop`을 한 번 보내고 대시보드에 `{"kind": "marker_alert", "robot", "marker", "quiet_s"}`. 새 마커를 읽거나 걷기를 멈추면 풀림 (12/02 실기: 마커를 못 읽은 로봇이 갈림길을 지나쳐 벽까지 직진)
- 출발 규칙 (12/03 검수 반영): 사람이 출발시키는 `POST /fleet/start` · `/robots/{로봇}/patrol` · `/robots/{로봇}/cmd` resume과 대피 해제 뒤 재출발도 자동 출발과 같은 규칙을 거침 (`Server.depart`). 도크의 로봇은 줄 맨 앞이고 도크 길(12-15)이 비었을 때만, 현장 로봇은 다음 마커를 예약할 수 있을 때만. 안 되면 409와 이유. `/fleet/start`는 한 번에 한 대. 대피 해제 뒤 guide로 세운 로봇은 대기 목록(`pending`)에 넣고 예약이 될 때 한 대씩(`RESUME_GAP_S`) resume
- 전체 정지: `POST /fleet/stop {"on": true}` → 모든 로봇에 stop, 대시보드에 `{"kind": "halt", "on": true}`. 풀 때까지(`{"on": false}`) 자동 출발 · 재연결 출발 · 대피 해제 출발 · 사람 출발을 모두 거부. 풀어도 스스로 출발시키지 않음. `/status`에 `halted`
- 대피 때 위치 · 방향을 몰라 화살표(guide)를 못 받은 현장 로봇에는 stop
- 마커 못 읽음 정지(`marker_alert`)는 그 로봇이 멈춰 있는 동안 대시보드 처음 상태(snapshot)에도 들어감. 다시 걷거나 새 마커를 읽으면 빠짐 (새로 연 대시보드가 "관리자 정지"로 잘못 보이지 않게)
- 배터리가 숫자가 아니면(None 등) 출발 대상에서 빼고 교통 우선순위 · 충전 복귀 비교도 하지 않음. JSON 객체가 아닌 MQTT 메시지와 처리 중 예외는 그 메시지만 버리고 수신은 계속. 이벤트의 `kind` · `id` · `robot`은 서버 값이 우선
- 사진 올리기(`POST /photos`): `robot`은 영문 · 숫자 1~16자만(아니면 400), 한 장 5MB까지(넘으면 413), 사진 폴더 밖에는 저장 안 함
- 관리자 잠금: 저장소 맨 위 `.env`에 `ADMIN_PASSWORD=...`를 적으면 경보 닫기 · 출발 · 명령 · 모드 변경은 헤더 `X-Admin-Password`가 맞아야 받음. 비워 두면 잠그지 않음 (개발용)

```bash
pip install -r server/requirements.txt
python -m server.fake_robots     # 로봇 대신
python -m server.api             # http://localhost:8000 (--verbose: DEBUG 로그까지)
```

## 교통 정리 (우선순위)

A·B가 같은 마커나 도크 길에서 부딪히지 않게 서버가 `wait`으로 세우고 풀어 줍니다. 값은 모두 `map_config.py`에 있습니다.

1. 다음 마커 예약: 로봇이 마커를 찍으면 동선상 다음 마커를 예약합니다. 다른 로봇이 있거나 예약했으면 그 자리에서 `wait`, 비면 풀어 줍니다 (순찰은 `resume`, 복귀 · 출동은 `dock` · `go`를 다시 보냄)
2. 도크 길(`SINGLE_LANES`, 12-15)은 한 번에 한 대만. 들어오는 로봇은 사각형 줄에 서야(`dock_phase` `queue`) 길이 풀림. 출발은 길이 비었을 때 한 대씩, 복귀는 배터리 확인 지점(`BATTERY_CHECK`: A 13번, B 8번에서 서쪽으로 갈 때)에서 길이 비었을 때만 서버가 `dock`, 로봇은 다음 마커(12 · 7)에서 도크 쪽으로 꺾음 (안 비었으면 한 바퀴 더)
3. 거의 같이(`TIE_WINDOW_S` 0.5초 안) 원하면 `TIE_BREAK`: `PRIORITY`(복귀 > 출동 > 순찰) → 배터리 낮은 쪽 → 이름 순

| 바꾸고 싶은 것 | 값 |
|---|---|
| 우선순위 순서 | `PRIORITY` |
| 동시로 보는 시간 | `TIE_WINDOW_S` |
| 동점일 때 순서 | `TIE_BREAK` |
| 한 대만 다니는 길 | `SINGLE_LANES` |
| 복귀를 서버가 정할지 | `SERVER_DOCK` |
| 배터리 확인 지점 | `BATTERY_CHECK` |

대피 중에는 쓰지 않습니다 (guide가 로봇을 세움).

## 갈림길 방향 (Pi가 쓰는 법)

```python
from server import route
route.turn_at("A", prev=13, cur=12)                 # "straight" 순찰: 12를 지나 11로
route.turn_at("A", prev=13, cur=12, going="dock")   # "left"     복귀: 도크 쪽
route.turn_at("B", prev=15, cur=12)                 # "straight" 출발: 줄기 따라 7로
```

- 마커를 읽을 때마다 (역할, 지난 마커, 지금 마커, 지금 하는 일)로 부르고, `left` · `right` · `straight`면 보드에 그 방향을 보냅니다. `follow`는 갈림길이 아님(선만 따라감), `None`은 모름
- `going`: 순찰 `"patrol"`, `dock` 명령 뒤 `"dock"`, `go` 명령 뒤 `"go"`(+ `zone`)
- 동선은 `map_config.py`만 보고 계산하므로 동선이 바뀌어도 Pi 코드는 그대로입니다. 갈림길 표 `TURNS`와 계산이 같은지 셀프 체크가 확인합니다

