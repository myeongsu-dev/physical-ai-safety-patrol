# 주행 테스트 도구

사람이나 스크립트가 흐름을 정하는 시험입니다. 서버 규칙을 넘는 명령도 보냅니다 (`tools/README.md`의 기준). 실행 위치가 두 곳입니다.

| 어디서 | 파일 | 하는 일 |
|---|---|---|
| 서버 PC | `fleet_run.py` | 로봇 여러 대를 원하는 순서 · 코스로 내보내고 상태를 봄. 대수는 정해 두지 않음 |
| 로봇 Pi | 아래 "파일" 표 | edge agent 없이 보드에 바로 명령해 선 따라가기 · 걷는 속도 · 도는 속도를 잼 |

## 서버 PC: 여러 대 내보내기 (`fleet_run.py`)

```
python tools/drive-test/fleet_run.py C=A B=B                      # C를 A 코스로, C가 도크 길을 빠지면 B를 B 코스로
python tools/drive-test/fleet_run.py C=A B=B --force              # 서버의 도크 줄 · 도크 길 · 예약 검사를 넘김
python tools/drive-test/fleet_run.py D=A B=B --forget --restart-pi  # 서버 · Pi의 마커 기억을 지우고 출발
python tools/drive-test/fleet_run.py C=A B=B --gap 0              # 한꺼번에 (숫자는 앞 로봇 출발 뒤 초)
python tools/drive-test/fleet_run.py B=B --dock-order B,C,D       # 도크 줄 순서를 실제로 선 순서로 다시 정함
```

- `로봇=코스`를 보낼 순서대로 몇 개든 줍니다. 안 주면 서버에 붙은 로봇 전부를 지금 코스로 보냅니다.
- 순서: 기억 지우기(`--forget`, `--restart-pi`) → 전체 정지 풀기 → 도크 줄(`--dock-order`) → 앞에서부터 한 대씩 출발.
- 다음 로봇은 `--gap dock`(기본)이면 앞 로봇이 도크 길(12-15)을 빠진 뒤, 숫자면 그 초 뒤에 보냅니다.
- 앞 로봇이 정지 이유(`hold`: line, stop, no_ack …)와 함께 서면 다음 로봇을 보내지 않습니다. 교통 정리의 `wait`과 꺾기 끝의 짧은 멈춤은 섬으로 보지 않습니다. `--keep-going`이면 그래도 보냅니다.
- 서버가 거절하면 이유를 찍고 멈춥니다. `--force`면 서버의 강제 출발(`POST /robots/…/patrol?force=true`)로 보냅니다. 로봇에 직접 보내지 않으니 교통 정리가 그 로봇을 다시 세우지 않습니다.
- `--restart-pi`는 `ssh robot-<소문자 이름>`으로 Pi 에이전트를 다시 켭니다 (`--pi-host`로 이름 틀을 바꿈). Pi 쪽 마커 기억을 지우는 방법이 지금은 이것뿐입니다.
- 상태가 바뀔 때마다 한 줄씩 찍습니다 (`tools/common/watch.py`와 같은 줄). `--record 파일`이면 `/ws`로 받은 것 전부를 jsonl로 남깁니다.
- 끝나면(Ctrl-C, `--for 초`) 이번에 내보낸 로봇에 `stop`을 보냅니다. `--no-stop`이면 보내지 않습니다.
- 서버에 관리자 잠금(`ADMIN_PASSWORD`)이 켜져 있으면 환경 변수나 저장소 루트 `.env`에서 읽습니다.

## 로봇 Pi: 보드에 바로 명령하는 도구

edge agent 없이 보드에 바로 명령을 보내니, agent가 켜져 있으면 먼저 끕니다.

## Pi 찾기 (MechDog 위 Raspberry Pi 5)

호스트명은 `rpi5`, SSH 사용자는 `pi5`(`ssh pi5@<주소>`)입니다. 주소와 MAC은 저장소에 적지 않습니다.

- 주소는 DHCP라 켤 때마다 바뀔 수 있습니다. 지난번 주소를 그대로 믿지 않습니다.
- MAC은 흔히 아는 라즈베리파이 앞자리(`b8:27:eb`, `dc:a6:32`, `e4:5f:01`, `d8:3a:dd`, `2c:cf:67`)로 시작하지 않습니다. 제조사 앞자리로 거르면 못 찾습니다. 전체 MAC은 팀 공유 메모(에이전트는 memory MCP에서 "MechDog Pi MAC" 검색)에 있습니다.
- `pi5`라는 이름으로 ping · ssh하지 않습니다. Tailscale에 있는 다른 기기로 갑니다.
- 찾는 순서
  1. 내 PC가 붙은 대역을 확인 (`ipconfig`의 IPv4, 예: `<a.b.c>.x`)
  2. 그 대역을 ping으로 한 번 깨우고 ARP 표에서 MAC을 찾음 (Windows Git Bash, Windows 표기는 `aa-bb-cc-…`)
     ```sh
     NET=<a.b.c>; for i in $(seq 1 254); do (ping -n 1 -w 300 $NET.$i >/dev/null 2>&1 &); done; sleep 3; arp -a | grep -i "<Pi MAC, - 로 이은 것>"
     ```
  3. 찾은 주소에서 `ssh pi5@<주소> hostname`이 `rpi5`인지 확인
- 바닥 카메라(비전 모듈)는 호스트명 `patrol-cam`이고, Pi에서 `patrol-cam.local`이 안 풀리면 같은 방법으로 찾습니다(모듈 MAC도 같은 메모에 있음).

## Pi에 두는 곳

| 무엇 | 경로 |
|---|---|
| 이 폴더 사본 | `~/psp-tools/` (`scp tools/drive-test/* pi5@<Pi 주소>:psp-tools/`) |
| 시험할 코드 | `~/psp-dev` (dev worktree), 파이썬은 `~/physical-ai-safety-patrol/.venv/bin/python` |
| 기록 | `~/test_logs/<시험>/날짜_시각.log`. 시험별 폴더: `drive`(주행), `speed`(걷는 속도), `turn`(도는 속도) |
| 주행 영상 | `~/test_logs/drive/날짜_시각.mjpg` (같은 이름의 `.log`와 짝, 바닥 카메라 화면 그대로) |
| 카메라 화면 실행 기록 | `~/test_logs/view.log` |

`/tmp`는 전원을 끄면 지워집니다(Debian 13). 기록과 도구를 `/tmp`에 두지 않습니다(2026-11-27 배터리 방전으로 껐다가 주행 기록을 잃음).

## 파일

| 파일 | 하는 일 |
|---|---|
| `drive_test.sh 보폭 최대각도` | 주행 시험. `walk_forever.py`로 선을 따라가며 기록하고, 바닥 카메라 영상(`view_run.sh`가 띄운 8090)을 같은 이름으로 저장 |
| `walk_forever.py` | 선 따라가기를 시간 제한 없이(최대 5분). 보드가 `E lost` · `E stop`을 보내거나 `/tmp/walk.stop`이 생기면 멈춤. 기록은 파일과 화면에 같이 |
| `turn_rate.py speed · turn · rest` | `speed`: 벽을 보고 앞뒤로 걸어 초음파로 걷는 속도. `turn`: 조향별 도는 속도(자이로). `rest`: 벽에 막혀 못 잰 회전만 |
| `view_run.sh` | 바닥 카메라 화면 `http://<Pi>:8090` (Wi-Fi, 모듈은 `patrol-cam.local`) |
| `repl.py 코드파일` | 보드 main을 멈추고 raw REPL에서 코드를 돌린 뒤 소프트 리셋으로 main.py를 다시 띄움 (라이브러리 함수 목록 보기, 업로드 뒤 메모리 부족일 때) |
| `i2cdump.py [횟수]` | 보드가 비전 모듈에서 받는 0xB0 21바이트를 그대로 찍음 |

## 안전

- 로봇을 움직이는 스크립트는 `ssh -tt`로 돌립니다. ssh가 끊기면 SIGHUP을 받아 정지(S)를 보내고 끝납니다. `-tt` 없이 돌리면 ssh를 끊어도 Pi에서 계속 돌아 벽에 부딪힌 적이 있습니다.
- 멈출 때는 `touch /tmp/walk.stop`.
- 앞으로 걷는 중 초음파 20 cm 안이면 시험 스크립트가, 10 cm 안이면 보드가 스스로 멈춥니다. 초음파는 앞만 봅니다.
- 배터리: 출발 전 7.0 V 밑이면 안 가고, 걷는 중 6.7 V 밑이 3번 연속이면 멈춥니다. MechDog 자체 부저는 약 6.8~6.9 V에서 울립니다.
