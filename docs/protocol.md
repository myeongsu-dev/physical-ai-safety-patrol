# 파트 사이 약속

코드로는 `common/protocol.py`에 있습니다. 둘 중 하나를 바꾸면 다른 하나도 같은 커밋에서 고칩니다.

## 1. 보드 ↔ Pi 5 (USB 시리얼)

보드 USB와 Pi USB-A를 케이블 하나로 잇고, 동작 시험 도구(`tools/mechdog-test`)와 같은 `CMD|…|$` 형식을 씁니다. 한 줄에 메시지 하나, 줄 끝은 `\n`입니다. Pi는 포트를 열 때 보드가 다시 켜지지 않게 DTR·RTS를 끈 채 엽니다.

| 방향 | 메시지 | 뜻 |
|---|---|---|
| Pi → 보드 | `F\|보폭\|각도\|ms` | 선 따라가기 |
| Pi → 보드 | `R\|보폭\|조향\|따라갈 보폭\|따라갈 최대 각도\|ms` | 갈림길 돌기: 조향 쪽(+ 왼쪽)으로 돌다가 40° 넘게 돌고 선이 잡히면 바로 `F`로 넘어감 (`E\|turn`). 120° 돌아도 못 잡으면 멈추고 `E\|lost`. 비전 모듈 매 줄 펌웨어(0xB2)가 있어야 넘어감. ms는 돌기와 따라가기를 합친 시간. 보드 dog-1.25.0부터 |
| Pi → 보드 | `U\|보폭\|정지cm\|재개cm\|ms` | 초음파 정지 걷기 (정지 거리 안 3번 연속이면 멈춤) |
| Pi → 보드 | `S` · `P` | 정지 · 기본 자세 |
| Pi → 보드 | `L\|모드\|값` | LED 표시 (화살표·✕·숫자) |
| Pi → 보드 | `A\|번호\|볼륨` | 음성 재생 (MP3 트랙 번호, 볼륨 0~30) |
| Pi → 보드 | `T\|간격ms\|채널,…` | 측정값 보내기 시작 (`bat` · `sonar` · `line` · `color`, 시험용 `far` 위 구역 선 x · `near` 아래 구역(발 바로 앞) 선 x · `steer` 조향 각도 · `roll` · `pitch` IMU 기울기 · `yaw` 출발 뒤 돈 각도 · `loop_ms` 지난번 읽은 뒤 보드 동작 반복 한 바퀴의 최대 ms, 매 줄(0xB2) `rows` 이어진 줄 수(예전 비전 펌웨어 -1) · `phi` 선 방향 °(+오른쪽) · `off` 비켜남 cm(+오른쪽, 못 맞추면 둘 다 999) · `br` 가지 -1 왼쪽 · 0 · 1 오른쪽), 간격 0이면 끔. 보드는 읽는 데 걸린 시간을 빼고 쉬어 간격을 맞추되, 읽기가 더 길면 최소 20 ms는 쉼 |
| Pi → 보드 | `V` | 버전·지원 명령 묻기 |
| 보드 → Pi | `CMD\|D\|t\|값…\|$` | 측정값 (T에서 고른 순서대로) |
| 보드 → Pi | `CMD\|E\|t\|채널\|값\|$` | 이벤트: `stop` 막힘 정지(`U`, 그리고 `M`·`F`로 앞으로 걷는 중 10 cm 안 3번 연속이면 보드가 스스로) · `resume` 재개(`U`만) · `color` 위치 표식 ArUco id(비전 모듈 0xB1, 못 찾으면 `-`) · `done` 이동 끝 · `turn` 갈림길 돌기에서 선을 잡아 따라가기로 넘어감(값: 돈 각도, + 왼쪽) · `lost` 선을 놓쳐 제자리 돌며 찾다가 못 찾고 멈춤(값: 돈 각도) |
| 보드 → Pi | `CMD\|명령\|ok\|$` · `CMD\|!\|명령\|이유\|$` | 명령 성공 · 실패 |
| 보드 → Pi | `CMD\|!\|read\|자리 이유\|$` | 센서 · 비전 모듈 읽기 실패 (자리: 채널 이름 · `color` · `gyro` · `follow`). 값은 -1로 보내고, 같은 자리는 5초에 한 번만. Pi는 WARNING으로 기록 |

보드는 Pi가 2초 넘게 조용하면 멈추고 LED에 오류를 띄웁니다. 이동 명령은 한 번에 최대 15초입니다.

## 2. Pi 5 ↔ 서버 (Wi-Fi · MQTT)

로봇 이름은 `.env`의 `ROBOT_ID`(`A` · `B` · `C` · `D`)입니다. 내용은 모두 UTF-8 JSON입니다.

| 토픽 | 방향 · 주기 | 내용 |
|---|---|---|
| `potent/{로봇}/state` | Pi → 서버, 1초마다 | `marker`(지난 마커), `status`, `role`(받은 순찰 역할, 없으면 `null`), `battery`(%, 최근 3초 평균), `sonar_cm`, `version`(git 커밋), `hold`(다시 걷지 않는 이유, 없으면 `null`), `dock_phase`(도크, 아래), `alive_ts_ms` · `alive_hold_ms`(서버 신호 왕복, 아래), `health`(로봇 상태, 아래) |
| `potent/{로봇}/event` | Pi → 서버, 생길 때 | `type`, `ts`(초), `ts_ms`(감지한 순간, Pi 시각 ms), 값, `conf`(신뢰도), `photo`(Pi는 `null`로 보냄. 서버가 사진을 붙임) |
| `potent/{로봇}/cmd` | 서버 → Pi | `cmd` + 필요한 값 |
| `potent/mode` | 서버 → 전체 | `{"mode": "normal"}` · `{"mode": "evacuate"}` |
| `potent/server/alive` | 서버 → 전체, 1초마다 (retain 없음) | `{"ts": 1763343312.4, "ts_ms": 1763343312412, "mode": "normal"}`. 서버가 살아 있다는 신호 (`ALIVE_TOPIC`). `ts_ms`는 서버 시각(ms 정수) |
| 사진 | Pi → 서버, HTTP | 이벤트를 사진 없이 먼저 보낸 뒤 `POST /photos` (form: `file`, `robot`, `ts_ms`=그 이벤트의 `ts_ms`) → `{"url", "event": 붙인 이벤트 번호 또는 null}`. 서버가 그 이벤트의 `photo`를 채워 화면에 다시 보냄. 사진이 먼저 닿으면 60초 기억했다가 붙임 |

이벤트 `type`: `obstacle`(통로 막힘) · `floor_object`(바닥 물건) · `helmet`(안전모 미착용) · `flame`(불꽃)

state `dock_phase`: 도크 출입구(마커 15) 기준. `out`(도크 줄에서 나가는 중, 12를 지나면 `null`) · `in`(12에서 15를 지나 도크 사각형으로 들어가는 중) · `queue`(사각형 위 줄에 섬) · `null`(현장). 15를 읽었을 때 지난 마커가 12면 들어오는 중, 지난 마커 없이(줄에서 출발) 읽으면 나가는 중입니다. 사각형 위에는 마커가 없어서, 들어온 로봇은 앞 로봇에 막히거나(초음파) `DOCK_WALK_S`가 지나면 멈춥니다.

state `hold`: `stop` · `wait` · `guide`(서버 명령 뒤) · `line` · `link` · `stream` · `board` · `no_ack` · `send` · `route`(Pi 안전 정지) · `server`(서버 신호 끊김) · `battery`(배터리 3초 평균 15% 이하) · `not_ready`(걸을 준비 안 됨) · `dock`(도크 출입이 시간 상한을 넘김) · `exit`(Pi 프로그램 종료) · `calib`(바닥 카메라 각도 맞추는 중). `null`이 아니면 Pi는 서버가 `patrol`·`resume`을 보내기 전까지 걷지 않습니다. `calib`만 예외로, 각도 맞추는 동안은 `patrol`·`resume`·`go`·`dock`도 받지 않고, 끝나면 Pi가 스스로 전 hold(보통 `null`)로 되돌립니다.

state `health` (#54, 매초 state에 같이): `board`(`ok` · `version` · `age_s` · `line` · `sonar_cm` · `error` · `ack_ms` · `d_gap_ms`) · `cam`(`ok` · `fps` · `age_s`) · `model`(`ready` · `version` · `ms`) · `pi`(`cpu_temp_c` · `cpu_pct` · `mem_pct` · `undervolt` · `throttled` · `loop_ms`) · `web`(Pi 디버그 화면 주소) · `floor_web`(바닥 비전 모듈 화면 주소, 켜져 있을 때만). `ok`는 Pi가 판단합니다: 보드는 측정값이 1초 안에 옴, 카메라는 장이 2초 안에 옴, 온도 센서는 마지막에 읽은 값이 있음. 주소는 `http://`로 시작하는 전체 주소이고 모르면 `null`입니다. 가짜 장치(`--fake`)도 같은 모양입니다.

지연 측정 값 (모르면 `null`):
- `health.board.ack_ms`: 마지막 `F`를 보내고 보드 `ok`를 처리하기까지
- `health.board.d_gap_ms`: 최근 1초 동안 가장 긴 측정값 `D` 간격 (Pi 받는 스레드에서 잼. `STREAM_MS`보다 많이 크면 보드나 USB가 늦음)
- `health.model.ms`: 마지막 추론 한 장
- `health.pi.loop_ms`: 최근 1초 동안 가장 오래 걸린 Pi 반복 한 번 (추론 · 사진 저장이 보드 · 서버 메시지 처리를 막는 정도)
- `alive_ts_ms` · `alive_hold_ms`: 마지막 서버 신호의 `ts_ms`(없으면 `ts` × 1000)와, Pi가 그것을 받고 이 state를 보내기까지 걸린 시간. 서버는 `state 받은 시각 - alive_ts_ms - alive_hold_ms`로 Pi 시계와 상관없이 서버 → Pi → 서버 왕복 지연을 구할 수 있습니다

명령 `cmd`: `patrol`(`role`: `A`·`B`) · `stop` · `resume` · `go`(`zone`) · `wait` · `dock` · `guide`(`arrow`: `left`·`right`·`up`·`down`·`x`, 꺾는 화살표 `up_left`·`up_right`·`down_left`·`down_right`·`left_up`·`left_down`·`right_up`·`right_down` = 먼저 갈 쪽_다음 갈림길에서 꺾는 쪽, 모두 로봇 기준. 보드 dog-1.23.0부터. 보드에는 `both`(양쪽)·`uturn`(유턴) 그림도 있음)

```json
// potent/B/event
{ "type": "obstacle", "ts": 1763343312, "marker": 14, "sonar_cm": 12,
  "person": false, "photo": "/photos/B_1117_103512.jpg" }

// potent/A/cmd
{ "cmd": "go", "zone": 7 }

// potent/C/cmd  (로봇 C에게 A 동선 순찰을 맡기며 출발)
{ "cmd": "patrol", "role": "A" }
```

**순찰 역할(`role`)**: 서버가 출발시킬 때 `patrol` 명령에 `role`로 동선을 정해 줍니다. `A`는 바깥 큰 고리, `B`는 안쪽 길을 포함한 고리입니다(마커 순서는 `server/map_config.py`). 로봇 이름(`ROBOT_ID`)과 역할은 별개라서, 어느 로봇이든 A나 B를 맡을 수 있습니다. Pi는 받은 역할을 기억해 `state`의 `role`로 알리고, 역할에 맞는 갈림길 동작을 합니다. 역할 없이 온 `patrol`은 지난 역할을 이어 갑니다.

서버가 끊긴 동안 Pi는 이벤트를 쌓아 두었다가 다시 붙으면 보냅니다.

**서버 신호 끊김(단독 모드)**: Pi는 `potent/server/alive`가 5초 안 오면 걷던 중이면 다음 마커까지 가서 멈추고 `hold: "server"`로 알립니다 (다음 마커가 20초 안에 안 나오면 그 자리에서 멈춤). 막힘 정지 중이었으면 풀려도 걷지 않습니다. 신호가 다시 와도 스스로 걷지 않고 서버의 `resume`·`patrol`을 기다립니다. 신호를 한 번도 받지 못한 Pi(예전 서버)는 이 감시를 하지 않습니다. 신호의 `mode`가 Pi의 모드와 다르면 Pi는 그 모드로 맞춥니다.

## 3. 서버 ↔ 대시보드

| 방향 | 방식 | 내용 |
|---|---|---|
| 서버 → 화면 | WebSocket `/ws` | `{"kind": "state", "robot": "A", …}` · `{"kind": "event", "id": 12, "robot": "B", …}` · `{"kind": "mode", "mode": "evacuate"}` · `{"kind": "evac", "fire": 처음 불난 마커, "fires": [불난 마커 전부], "danger": [불 주변 마커], "exits": [5, 9], "arrows": […]}` (불이 번지면 다시 옴) |
| 화면 → 서버 | HTTP `POST /events/{id}/check` | 관리자가 조치를 확인하고 해제 |
| 화면 | HTTP `GET /photos/…` | 사진 |

화면으로 가는 state에는 `seen_ago`(마지막 state 뒤 지난 초), `dock_pos`(도크 줄 순서, 1이 맨 앞이고 다음에 나감, 줄에 없으면 `null`)와 `rtt_ms`(서버 → Pi → 서버 왕복 ms = 지금 − `alive_ts_ms` − `alive_hold_ms`, Pi가 안 보내면 `null`)가, event에는 `received_ms`(서버가 받은 시각 ms)가 붙습니다. 이벤트 지연은 `received_ms − ts_ms`라 서버 PC와 Pi 시계가 NTP로 맞아 있어야 믿을 수 있습니다.

이벤트는 2초 안에 화면에 뜨는 것이 목표입니다.
