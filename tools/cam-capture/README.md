# 전면 카메라 무선 촬영 도구 (`cam-capture`)

MechDog 위 Pi 5에 연결된 XIAO 전면 카메라 영상을 PC·스마트폰 브라우저로 무선 확인하면서 학습용 사진을 찍는 도구입니다. 보드나 MQTT 없이 카메라와 통합 모델(`models/safety/`)만 단독으로 띄웁니다.

## 1. Pi 5에서 서버 켜기

`edge.agent`가 켜져 있으면 카메라 포트가 겹치므로 먼저 끕니다.

```bash
ssh pi5@<Pi 주소>
cd ~/physical-ai-safety-patrol
.venv/bin/python tools/cam-capture/capture_server.py
```

백그라운드로 띄워 두고 SSH를 닫으려면:

```bash
nohup .venv/bin/python tools/cam-capture/capture_server.py > ~/cam_capture.log 2>&1 < /dev/null &
```

종료할 때: 포그라운드는 `Ctrl+C`, 백그라운드는 `pkill -f capture_server.py`.

### 주요 옵션

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--port` | `8081` | 웹 서버 포트 |
| `--out` | `~/captures` | 사진·라벨 저장 상위 폴더 |
| `--session` | `YYYY-MM-DD_front` | 세션 하위 폴더 이름 |
| `--imgsz` | `.env`의 `DETECT_IMGSZ` | 모델 추론 입력 크기 (Pi 5 권장 `640`) |
| `--no-model` | 꺼짐 | 모델 추론 없이 원본 촬영만 |
| `--fps` | `12` | 웹 스트림 최대 FPS |

## 2. PC · 스마트폰에서 촬영하기

같은 Wi-Fi에서 브라우저로 **`http://<Pi 주소>:8081`**에 접속합니다.

- **실시간 화면**: XIAO 전면 카메라 화면 + 현재 배포된 모델(`models/safety/`) 인식 상자 표시 (`인식 상자` 체크로 on/off)
- **태그 선택 (`1`~`5` 키 또는 버튼)**:
  - `1 fire` (불꽃), `2 helmet` (안전모), `3 head` (맨머리), `4 bg` (오탐 방지용 배경), `5 mixed` (복합)
  - `직접 태그` 칸에 원하는 접두사(예: `glare`, `stove`)를 적어 쓸 수도 있습니다.
- **한 장 촬영 (`Space` 키 또는 버튼)**:
  - 인식 상자가 그려지지 않은 **깨끗한 원본 `.jpg`**를 `~/captures/<세션>/<태그>_<시각>.jpg`로 저장합니다.
  - `자동 라벨(.json)`이 켜져 있으면 현재 모델 예측을 X-AnyLabeling `.json` 초안으로 함께 저장합니다. (`bg` 태그는 빈 라벨 `shapes: []`로 저장)
- **연사 (`R` 키 또는 버튼)**: `0.5초` · `1.0초` · `2.0초` 간격으로 자동 촬영 시작/중지
- **최근 촬영 확인 · 삭제**: 오른쪽 썸네일에서 바로 확인하고 흔들린 사진은 `삭제` 버튼으로 `.jpg`·`.json`을 같이 지웁니다.

## 3. PC로 가져와 검수하기

1. 화면 오른쪽의 **ZIP 내려받기** 버튼 클릭 → `<세션>.zip` 다운로드 (`.jpg` · `.json` · `classes.txt` 포함)
2. PC에서 압축을 풀고 X-AnyLabeling으로 폴더를 열어 자동 라벨 초안을 검수·수정합니다.

## 자가 점검

카메라 없이 가짜 프레임으로 API·저장·ZIP·삭제 전체 동작을 확인합니다.

```bash
python tools/cam-capture/capture_server.py --selfcheck
```
