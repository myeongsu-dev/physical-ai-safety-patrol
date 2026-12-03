# 공통: 상태 보기 · 기록

통합 테스트(`integration-test/`)와 주행 테스트(`drive-test/`)가 같이 쓰는 것입니다. 명령은 보내지 않고 보고 남기기만 합니다. 실행 위치는 서버를 띄운 PC입니다.

| 파일 | 하는 일 | 결과가 남는 곳 |
|---|---|---|
| `fleet_client.py` | 서버 HTTP 명령, 대시보드와 같은 `/ws` 받기, 로봇 · 코스 짝(`C=A B=B`) 읽기. 다른 도구가 가져다 씀 | - |
| `watch.py` | 로봇 상태가 바뀔 때마다 한 줄, 새 경보 한 줄. `--record`면 `/ws`로 받은 것 전부를 jsonl로 | 터미널, `--record` 파일 |
| `pilog.sh` | Pi 에이전트 로그(`journalctl -u potent-edge`)를 PC로 계속 받음. Pi를 끄면 Pi 쪽 로그가 사라지기 때문 | `<저장 폴더>/<호스트>.log` |

## 사용법

```
python tools/common/watch.py --server http://<서버 주소>:8000
python tools/common/watch.py --robots B,C --record ../drive-logs/1204/ws.jsonl --for 900
bash tools/common/pilog.sh ../drive-logs/1204 robot-b robot-c
```

- `--robots`를 안 주면 서버에 붙은 로봇 전부를 봅니다.
- 서버에 관리자 잠금(`ADMIN_PASSWORD`)이 켜져 있으면 환경 변수나 저장소 루트 `.env`에서 읽어 붙입니다.
- `pilog.sh`의 호스트는 `~/.ssh/config`의 이름입니다. 주소는 저장소에 적지 않습니다.
- Ctrl-C나 `--for`가 끝나면 기록 파일과 받던 연결을 모두 닫습니다. 켜 둔 채 잊지 않습니다.
- 로그 · 기록 파일은 커밋하지 않습니다. 저장소 밖에 둡니다.
