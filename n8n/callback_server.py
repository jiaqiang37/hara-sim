"""HARA 侧回调接收器（NP-01 用的最小桩）。

只做三件事：收 POST、把 JSON 原样追加到 callback.log、回 200。
故意不做校验——这一版验的是「链路通不通」，不是「回调对不对」。

跑： python n8n/callback_server.py
"""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = 8765
LOG = Path(__file__).resolve().parent / "callback.log"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:                     # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8", "replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"_raw": raw}
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"path": self.path, "body": payload},
                                ensure_ascii=False) + "\n")
        body = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:  # 静音，别刷屏
        pass


def main() -> int:
    LOG.write_text("", encoding="utf-8")
    # 必须监听 0.0.0.0：容器里的 host.docker.internal 走宿主机网卡，
    # 绑 127.0.0.1 的话容器连不进来。
    srv = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"callback server on http://127.0.0.1:{PORT}/hara/callback", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
