"""测试连接接口兼容性：空正文、推理模型、max_completion_tokens、拒答。"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(__file__).resolve().parent / "tmp_connection"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["QXA_UPDATE_DISABLE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

STATE = {"mode": "normal", "seen": []}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        STATE["seen"].append(req)
        mode = STATE["mode"]
        if mode == "max_tokens_reject" and "max_tokens" in req:
            self._send(400, {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens' instead.", "type": "invalid_request_error"}})
            return
        if mode == "reasoning":
            msg = {"role": "assistant", "content": None, "reasoning_content": "先思考一下，再回答。"}
            self._send(200, {"id": "c1", "object": "chat.completion", "choices": [{"index": 0, "message": msg, "finish_reason": "length"}]})
            return
        if mode == "refusal":
            msg = {"role": "assistant", "content": None, "refusal": "内容不合规"}
            self._send(200, {"id": "c2", "object": "chat.completion", "choices": [{"index": 0, "message": msg, "finish_reason": "content_filter"}]})
            return
        self._send(200, {"id": "c3", "object": "chat.completion", "choices": [{"index": 0, "message": {"role": "assistant", "content": "连接成功"}, "finish_reason": "stop"}]})


def main() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}/v1"
    try:
        with TestClient(app) as client:
            def test_once(mode: str):
                STATE["mode"] = mode
                STATE["seen"].clear()
                return client.post("/api/test", json={"api_key": "sk-test", "base_url": base_url, "model": "mock-model"})

            r = test_once("normal")
            assert r.status_code == 200 and r.json()["ok"] and r.json()["reply"] == "连接成功", r.text
            assert STATE["seen"][0]["max_tokens"] >= 512, STATE["seen"][0]
            print("OK  正常模型返回正文")

            r = test_once("reasoning")
            assert r.status_code == 200 and r.json()["ok"], r.text
            assert "推理" in r.json()["reply"] or "截断" in r.json()["reply"], r.json()
            print("OK  推理模型仅返回 reasoning_content 不误报空正文")

            r = test_once("max_tokens_reject")
            assert r.status_code == 200 and r.json()["ok"], r.text
            assert "max_tokens" in STATE["seen"][0] and "max_completion_tokens" in STATE["seen"][1], STATE["seen"]
            print("OK  max_tokens 被拒时自动改用 max_completion_tokens")

            r = test_once("refusal")
            assert r.status_code == 400 and "拒绝" in r.json()["detail"], r.text
            print("OK  模型拒答仍明确报错")
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(TMP, ignore_errors=True)
    print("CONNECTION TESTS PASSED")


if __name__ == "__main__":
    main()
