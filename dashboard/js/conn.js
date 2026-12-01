// 서버 연결. 진짜 서버의 WebSocket /ws에 붙고, 끊기면 다시 붙는다.
// fake에 가짜 서버(js/fake.js의 FakeServer)를 넘기면 그쪽에 붙는다.

const RETRY_MS = 2000; // 끊기면 이만큼 기다렸다가 다시 붙는다

// onMessage(msg): 서버 메시지 하나
// onStatus(status): "connecting" · "open" · "closed"
export function connect({ fake = null, onMessage, onStatus }) {
  const server = fake;
  let sock = null;
  let timer = null;

  function open() {
    onStatus("connecting");
    if (server) {
      sock = server.socket();
    } else {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      sock = new WebSocket(`${proto}//${location.host}/ws`);
    }
    sock.onopen = () => onStatus("open");
    sock.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        // 원문이 길거나 다른 데이터가 섞일 수 있어 앞부분만
        const raw = String(ev.data);
        console.warn("깨진 메시지 버림", raw.length > 200 ? `${raw.slice(0, 200)}… (${raw.length}자)` : raw);
        return;
      }
      onMessage(msg);
    };
    sock.onclose = () => {
      onStatus("closed");
      clearTimeout(timer);
      timer = setTimeout(open, RETRY_MS);
    };
  }

  open();

  return {
    fake: server, // 가짜 서버일 때만. 개발자 도구에서 fake.emit("obstacle") 처럼 쓴다
    // 화면 → 서버 요청 (경보 해제, 대피 해제 등)
    request(path, opts) {
      return request(server, path, opts);
    },
  };
}

// 화면 → 서버 요청. 가짜 서버가 있으면 그쪽으로
export function request(server, path, opts) {
  return server ? server.fetch(path, opts) : fetch(path, opts);
}
