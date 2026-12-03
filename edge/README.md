# 라즈베리 파이 5 프로그램 · 김건주

로봇마다 1대. 카메라와 보드 센서로 판단하고, 결과와 사진만 서버로 보냅니다. 서버가 끊겨도 순찰은 계속합니다.

| 파일 | 하는 일 |
|---|---|
| `agent.py` | 판단 · 보드 명령 · 서버 명령 처리 (실행 진입점) |
| `dog_link.py` | 보드와 `CMD` 주고받기 (USB 시리얼, DTR·RTS 끈 채 열기, 0.8초마다 살아 있음 알림 — 단 메인 반복이 `MAIN_STALL_S`(1.5초) 넘게 멈추면 끊어 보드가 2초 감시로 멈춤, 쓰기는 `DOG_WRITE_TIMEOUT_S`(0.5초)까지만, 끊기면 다시 열기). `FakeDog`는 보드 오류·무응답·끊김·선 유실도 흉내 |
| `camera.py` | XIAO 머리 카메라. 시리얼 JPEG 또는 UVC. 밀린 장은 버리고 가장 최근 장만. `CAM_PORT`가 auto면 끊길 때마다 포트를 다시 찾음 |
| `detect.py` | YOLO 추론. 통합 모델(`0 fire`·`1 head`·`2 helmet`·`3 person`) 하나를 `models/safety/버전/`에서 불러 한 장에 한 번 추론. 클래스별 기준(`HELMET_CONF`·`FLAME_CONF`). 5장 중 3장 확정 |
| `reporter.py` | MQTT state·event 보내기, cmd·mode 받기, 사진 `POST /photos`. 끊긴 동안 이벤트·사진을 쌓아 둠. 디스크에 못 써도 제어는 계속(이벤트는 메모리, 사진은 빼고), 깨진 outbox는 `.bad-시각`으로 옮기고 새로 시작 |
| `config.py` | `.env` 읽기와 기준값 (45℃, 5장 중 3장, 14·18cm …) |
| `hwcheck.py` | 장치 하나씩 확인 (포트, 보드, 선 위치, 짧은 주행, 카메라, 추론 속도, MQTT, 브로커 + 가짜 보드 흐름) |
| `PATROL.md` | 서버 → Pi → MechDog 순찰 통신·선 따라가기 시험 순서, Pi 설치, 서버 명령 보내기 |
| `selfcheck.py` | 장치 없이 판단 흐름 시험 → `edge ok` |
| `health.py` | state의 `health`: 보드 · 카메라 · 모델 `ok`, Pi CPU 온도 · 사용률 · 메모리 · 저전압, 디버그 화면 주소 (#54). 매초 state에 같이 실어 대시보드로 감 |
| `webview.py` · `webview.html` | 디버그 웹 화면 (agent 안에서 같이 뜸, 읽기 전용): 머리 카메라 영상 + 인식 상자, 판단·보드·MQTT 상태, Pi CPU 온도·사용률·메모리·저전압, 최근 기록. 브라우저로 `http://<Pi IP>:8080` (`WEB_PORT`, `--web 0`이면 끔) |
| `xiao_cam/xiao_cam.ino` | XIAO ESP32-S3 Sense에 올리는 카메라 프로그램 (JPEG를 USB 시리얼로) |
| `potent-edge.service` | Pi가 켜지면 자동 실행 (systemd, pi5 계정). 기록은 journald (`journalctl -u potent-edge -f`) |
| `logs.py` | 기록 설정: 루트 WARNING · edge INFO(-v면 DEBUG), 날짜 · 밀리초 · 파일:줄, `--log-file`이면 돌려 쓰는 파일 |

## 판단

| 상황 | Pi가 하는 일 | 보고 |
|---|---|---|
| 순찰 (`patrol`·`go`·`dock`) | 보드에 `F` 선 따라가기, 15초 끝나기 전에 다시 보냄. `go`는 `zone` 마커, `dock`은 `zone`이 없으면 도크 출입구(`DOCK_MARKER`, 기본 15)에서 `DOCK_TURN` 쪽으로 사각형에 들어가 선을 따라 걷다가, 꺾기를 마친 뒤 앞 로봇에 막히거나(초음파, 사람이 안 보일 때만, 경보 없음) `DOCK_WALK_S`(12초)가 지나면 줄에 섬(`dock_phase` `queue`). 15 근처에서 꺾기 전·꺾는 중 막힘은 보통 막힘으로 보고, 풀리면 다시 꺾음. 들어가기·나가기에 걸은 시간이 `DOCK_IN_MAX_S`(30초)·`DOCK_OUT_MAX_S`(40초)를 넘으면 안전 정지(`hold` `dock`). 줄에서 `patrol`을 받으면 15까지 가서 같은 쪽으로 꺾어 줄기로 나감. 갈림길에서 어느 쪽으로 갈지는 아직 못 정함(보드 `F`는 보이는 선만 따라감) | state `status` |
| 막힘 (보드 `E stop`, 또는 Pi가 초음파 14cm 안 3번 연속) | 사진을 안전모 모델로 봄. 사람이면 기다림(10초 넘게 서 있으면 보고), 아니면 보고 + 음성 1번. 18cm 밖이면 다시 걸음 | `obstacle` + 사진 |
| 안전모 | 순찰 중 매 장 추론, 맨머리(`head`)가 최근 5장 중 3장 → 보고 + 음성 2번 (30초 안 반복 안 함) | `helmet` + 사진 |
| 불꽃 | 대피 안내 중이 아니면 매 장 추론, `fire`가 최근 5장 중 3장 → 보고 (30초 안 반복 안 함). 멈추지 않음, 화재 확정은 관리자 | `flame` + 사진 |
| 서버 `guide` | 정지 + `L\|arrow\|left` 같은 LED 화살표. `mode normal`이 오면 끔. 하던 일(`patrol`·`go`·`dock`)과 목표를 남겨 해제 뒤 `resume`이 그 일로 돌아감 | |
| LED 이름 | 모듈이 모두 정상이면 순찰 코스 글자(`L\|arrow\|A`·`B`, 보드 dog-1.28.0부터), 코스가 없으면 로봇 이름(`L\|char\|ROBOT_ID`). 모듈이 빠지면 끔 | |
| 서버 `patrol`·`resume` | 보드 연결·측정값·선이 보일 때만 `F`. 보드 `F\|ok`가 와야 state가 `patrol` (`role`도 알림) | state `status`·`role` |
| 서버 `stop` | `S`, 서버가 `resume`·`patrol`을 보내기 전에는 `F`를 다시 보내지 않음 | state `idle`, `hold` `stop` |
| 서버 신호 끊김 | `potent/server/alive`가 5초(`ALIVE_TIMEOUT_S`) 안 오면 다음 마커까지 가서 `S` (20초 안에 마커가 없으면 그 자리). 다시 붙어도 `resume`·`patrol`을 기다림 | state `idle`, `hold` `server` |
| 배터리 부족 | 최근 3초(`BATTERY_AVG_S`) 평균이 15%(`BATTERY_STOP_PCT`) 이하면 그 자리에서 `S`, 배터리가 그대로면 `patrol`도 안 받음. state `battery`도 이 평균 | state `idle`, `hold` `battery` |
| 안전 정지 | 선 유실 1초, 보드 끊김·다시 붙음, 측정값 끊김, `F` 거부·무응답 → `S`, 다시 붙어도 저절로 안 걸음 ([PATROL.md](PATROL.md)) | state `idle`, `hold`에 이유 |

state는 1초마다, 그리고 새 마커를 읽은 순간과 멈춘 순간에 바로 보냄

state의 `status`: `idle`(대기) · `patrol`(순찰) · `blocked`(막힘 정지) · `go`(출동) · `guide`(대피 안내) · `dock`(복귀)

state의 `hold`: 다시 걷지 않는 이유. 없으면 `null`, 있으면 `stop` · `wait` · `guide`(서버 명령) · `line` · `link` · `stream` · `board` · `no_ack` · `send` · `route`(안전 정지) · `server`(서버 신호 끊김) · `battery`(배터리 15% 이하) · `not_ready`(걸을 준비 안 됨) · `dock`(도크 출입 시간 초과) · `exit`(프로그램 종료). 서버 `patrol`·`resume`으로만 풀리고, 서버는 `null`일 때만 자동 출발시킴

## 실행

```bash
pip install -r edge/requirements.txt
python -m edge.selfcheck                 # 장치 없이: "edge ok"
python -m edge.agent --fake              # 장치 없이 전체 흐름 (10초 막힘 장면)
python -m edge.agent                     # 실기. 서버의 patrol 명령을 기다림
python -m edge.agent --patrol            # 서버 없이 바로 순찰
python -m edge.agent --drive             # 통신·주행만 (실제 보드 + MQTT, 머리 카메라·AI 없이)
```

서버 → Pi → MechDog 선 따라가기 시험 순서와 Pi 설치는 [PATROL.md](PATROL.md).

설정은 저장소 맨 위 `.env`: `ROBOT_ID` · `DOG_PORT` · `CAM_PORT` · `MQTT_HOST` · `MQTT_PORT` · `SERVER_URL`.
`DOG_PORT` · `CAM_PORT` · `VISION_PORT`는 비워 두면 `edge/ports.py`가 USB를 보고 찾습니다(`python -m edge.hwcheck ports`로 확인). 찾기가 틀릴 때만 적습니다.
그 밖의 값(`DOG_BAUD`, `VOTE_K`, `VOICE_OBSTACLE` …)은 `config.py`에 기본값이 있고 `.env`에 같은 이름으로 적으면 바뀝니다.
못 보낸 이벤트와 사진은 `~/potent-spool/`에 남습니다 (`EDGE_SPOOL`로 바꿈).

## Pi 처음 준비

```bash
sudo usermod -aG dialout $USER           # 시리얼 권한 (다시 로그인)
python -m venv ~/venv && ~/venv/bin/pip install -r edge/requirements.txt

python -m edge.hwcheck ports             # 포트 목록 + 알아서 찾은 보드 · 비전 모듈 · XIAO 포트
python -m edge.hwcheck dog               # V 응답·지원 명령, 측정값(bat·sonar·line), S ok, 오류 답. 포트 열 때 보드가 다시 켜지지 않는지
python -m edge.hwcheck line              # 걷지 않고 선 위치 (left·straight·right·lost)
python -m edge.hwcheck drive             # 로봇이 움직임: 짧게 선 따라 걷고 멈춤
python -m edge.hwcheck cam               # 초당 장 수 (목표 15), cam_check.jpg
python -m edge.hwcheck detect           # 초당 장 수 (목표 10), --imgsz 320/640 비교
python -m edge.hwcheck mqtt              # 서버 노트북 브로커와 연결 (운영 서비스와 다른 client id · 임시 spool이라 서비스가 켜져 있어도 됨)
python -m edge.hwcheck flow              # 브로커 + 가짜 보드로 patrol·stop·resume 흐름 (시험용 로봇 이름 flowtest)
```

모델 두는 법: `models/safety/v1/best_ncnn_model/` (`yolo export model=best.pt format=ncnn imgsz=320`으로 만든 폴더). 새 버전은 `v2/`로 추가하면 다음 실행부터 씁니다.

## 다른 파트와 맞출 것

- 보드(박명수): 선 유실 시 보드도 멈추고 알림, 2초 감시로 멈출 때 알림 (제안은 [PATROL.md](PATROL.md) 끝), 시리얼 속도(지금 115200 가정), 살아 있음 알림 명령(지금 `V`를 0.8초마다), 선 따라가기(`F`) 중에도 보드가 초음파로 멈추는지(아니면 Pi 보조 정지가 맡음, `PI_GUARD`), LED 화살표 명령 `L|arrow|left·right·up·x`와 `L|clear`, 배터리 값 단위(mV로 가정해 6.4~8.4V → %), MP3 트랙 번호(1 막힘, 2 안전모)
- 서버(채웅): 이벤트는 사진 없이 먼저 보내고, 사진은 `POST /photos` multipart `file` + `robot` + `ts_ms`(그 이벤트의 `ts_ms`)로 올리면 서버가 붙임. 답 `{"url", "event"}`. 사진 올리기는 3번 실패하면 포기 (파일은 Pi에 남음). state `status` 값 7가지, `marker`는 보드가 준 색 마커 값 그대로
- 위 약속이 정해지면 `common/protocol.py`와 `docs/protocol.md`에 함께 넣습니다
