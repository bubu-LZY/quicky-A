"""测试 GitHub 更新接口 403/429 限流时的退避与提示。"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(__file__).resolve().parent / "tmp_update_ratelimit"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ.pop("QXA_UPDATE_DISABLE", None)

from app import storage, updater  # noqa: E402

STATE = {"limited": True, "calls": 0}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_GET(self):  # noqa: N802
        STATE["calls"] += 1
        if STATE["limited"]:
            body = json.dumps({"message": "API rate limit exceeded"}).encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "1800")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({
            "tag_name": "v1.0.0",
            "html_url": "https://example.com/releases/tag/v1.0.0",
            "published_at": "2026-12-25T00:00:00Z",
            "assets": [],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    os.environ["QXA_UPDATE_API"] = f"http://127.0.0.1:{port}/releases/latest"
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        try:
            updater.fetch_release()
            raise AssertionError("限流时应抛出 UpdateRateLimitError")
        except updater.UpdateRateLimitError as exc:
            assert 1700 <= exc.retry_after <= 1900, exc.retry_after
            print("OK  识别 403 限流并读取 Retry-After")

        status = updater.check_for_update(False)
        assert status["phase"] == "idle" and not status["error"], status
        assert status["rate_limited_until"], status
        assert "过于频繁" not in status.get("error", ""), status
        print("OK  限流不显示吓人的错误状态，改为延后提示")

        calls = STATE["calls"]
        assert updater.trigger_auto_check() is False, "限流期间不再自动请求"
        assert updater.trigger_manual_check() is False, "限流期间手动检查也不重复请求"
        assert STATE["calls"] == calls, (calls, STATE["calls"])
        print("OK  退避期内不再请求 GitHub 接口")

        saved = json.loads(storage.UPDATE_STATE_PATH.read_text(encoding="utf-8"))
        assert saved.get("rate_limit_until_ts", 0) > time.time(), saved
        updater._RATE_LIMIT_UNTIL = 0.0
        updater._load_saved_state()
        assert updater._RATE_LIMIT_UNTIL > time.time(), "重启后仍保留退避"
        assert updater.trigger_auto_check() is False
        print("OK  重启程序后仍沿用退避时间")

        STATE["limited"] = False
        updater._RATE_LIMIT_UNTIL = 0.0
        ok = updater.check_for_update(False)
        assert ok["phase"] == "uptodate" and not ok.get("rate_limited_until"), ok
        print("OK  限流解除后恢复正常检查")
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(TMP, ignore_errors=True)
    print("UPDATE RATE-LIMIT TESTS PASSED")


if __name__ == "__main__":
    main()
