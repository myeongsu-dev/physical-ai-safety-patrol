#!/usr/bin/env bash
# Pi 에이전트 로그를 PC로 계속 받아 둔다. Pi를 끄면 Pi 쪽 로그(journalctl)가 사라지기 때문 (12-03 시연).
#   bash tools/common/pilog.sh <저장 폴더> <ssh 호스트>...
#   예: bash tools/common/pilog.sh logs/2026-12-04 robot-b robot-c
# 호스트마다 <저장 폴더>/<호스트>.log. 끊기면 5초 뒤 다시 붙음 (덧붙임). Ctrl-C로 끝내면 받던 ssh를 모두 끈다.
set -u
[ $# -ge 2 ] || { sed -n 2,5p "$0"; exit 2; }
out=$1; shift
mkdir -p "$out"
pids=()
for h in "$@"; do
  (
    while true; do
      echo "=== $(date '+%F %T') $h 붙음" >> "$out/$h.log"
      ssh -o ConnectTimeout=5 -o BatchMode=yes -o ServerAliveInterval=5 "$h" \
        journalctl -u potent-edge -f -n 0 -o short-iso >> "$out/$h.log" 2>&1
      echo "=== $(date '+%F %T') $h 끊김" >> "$out/$h.log"
      sleep 5
    done
  ) &
  pids+=($!)
  echo "$h → $out/$h.log"
done
trap 'trap - INT TERM; echo "Pi 로그 받기 끝"; kill 0' INT TERM   # 프로세스 묶음 전체 (반복 셸과 ssh까지)
wait
