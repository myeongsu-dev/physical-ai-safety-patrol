#!/usr/bin/env bash
# MechDog 보드 프로그램 · 박명수
# CI가 저장소 맨 위에서 실행한다 (bash firmware/check.sh). 한 줄이라도 실패하면 PR에 빨간 표시가 뜬다.
# 검사를 더할 때는 아래에 명령을 한 줄씩 추가한다.
set -euo pipefail
cd "$(dirname "$0")/.."

python -m compileall -q firmware
python firmware/dog/sim_check.py
python -c "import sys; sys.path.insert(0, 'firmware/vision'); import build; assert build.trim(b'\x01' + b'\xff' * 5000) == b'\x01' + b'\xff' * 4095"
python -c "import sys; sys.path.insert(0, 'firmware/vision'); import view; view.logs_selftest()"  # 모듈 기록 줄을 영상 사이에서 골라냄
python firmware/vision/ota.py --selftest  # 통 파일에서 Wi-Fi로 굽는 앱 이미지를 잘라냄
test -s firmware/vision/patrol_cam.bin  # 팀원이 빌드 없이 굽는 펌웨어
if command -v g++ >/dev/null; then  # 매 줄 찾기 (비전 모듈 rowscan.h): 합성 화면으로 선 방향 · 비켜남 · 곡선 · 가지 · 가로지르는 선
  out="$(mktemp -d)"
  g++ -O2 -o "$out/rowscan_test" firmware/vision/rowscan_test.cpp
  "$out/rowscan_test"
  rm -rf "$out"
fi
