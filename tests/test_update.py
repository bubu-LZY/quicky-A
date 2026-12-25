from __future__ import annotations

import hashlib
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
TMP = Path(__file__).resolve().parent / "tmp_update"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
os.environ["BATCHSTUDIO_DATA_DIR"] = str(TMP / "data")
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["QXA_UPDATE_ALLOW_APPLY"] = "1"
os.environ.pop("QXA_UPDATE_DISABLE", None)

from app import storage, updater  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

SETUP_BYTES = b"MZ" + b"quick-xiaoa-setup-test" * 4096
SERVER = {
    "tag": "v1.0.1",
    "digest": "sha256:" + hashlib.sha256(SETUP_BYTES).hexdigest(),
    "bytes": SETUP_BYTES,
    "downloads": 0,
    "port": 0,
}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/releases/latest"):
            version = SERVER["tag"].lstrip("vV")
            payload = {
                "tag_name": SERVER["tag"],
                "html_url": f"https://example.com/releases/tag/{SERVER['tag']}",
                "published_at": "2026-12-25T00:00:00Z",
                "body": "修复若干问题并改进体验",
                "assets": [
                    {"name": "QuickXiaoA-Portable-1.0.1.zip", "browser_download_url": f"http://127.0.0.1:{SERVER['port']}/download/portable", "size": 12},
                    {"name": "QuickXiaoA.exe", "browser_download_url": f"http://127.0.0.1:{SERVER['port']}/download/raw", "size": 12},
                    {
                        "name": f"QuickXiaoA-Setup-{version}.exe",
                        "browser_download_url": f"http://127.0.0.1:{SERVER['port']}/download/setup",
                        "size": len(SERVER["bytes"]),
                        "digest": SERVER["digest"],
                    },
                ],
            }
            self._send_bytes(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")
            return
        if self.path.startswith("/download/setup"):
            SERVER["downloads"] += 1
            self._send_bytes(200, SERVER["bytes"], "application/octet-stream")
            return
        if self.path.startswith("/download/portable"):
            self._send_bytes(200, b"portable-zip", "application/octet-stream")
            return
        if self.path.startswith("/download/raw"):
            self._send_bytes(200, b"raw-exe", "application/octet-stream")
            return
        self._send_bytes(404, b"not found", "text/plain")


def assert_true(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)
    print("OK  " + message)


def wait_until(fn, timeout: float = 10.0, interval: float = 0.1):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    return last


def main() -> None:
    try:
        # 1) 版本比较
        assert_true(updater.parse_version("v1.2.3") == (1, 2, 3), "解析版本号 v1.2.3")
        assert_true(updater.is_newer("v1.0.1", "1.0.0"), "1.0.1 比 1.0.0 新")
        assert_true(not updater.is_newer("v1.0.0", "1.0.0"), "同版本不算更新")
        assert_true(not updater.is_newer("1.0", "1.0.0"), "1.0 与 1.0.0 等价")
        assert_true(updater.is_newer("1.1", "1.0.9"), "1.1 比 1.0.9 新")
        assert_true(updater.is_newer("2.0.0-beta", "1.9.9"), "2.0.0-beta 比 1.9.9 新")
        assert_true(not updater.is_newer("", "1.0.0"), "空版本号不算更新")

        # 2) 默认设置：自动检查更新默认开启
        settings = storage.read_settings()
        assert_true(settings.get("auto_update") is True, "自动检查更新默认开启")
        assert_true(storage.DEFAULT_SETTINGS.get("auto_update") is True, "默认设置包含 auto_update=True")

        # 3) 启动 mock GitHub API
        port = free_port()
        SERVER["port"] = port
        mock = ThreadingHTTPServer(("127.0.0.1", port), MockHandler)
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        os.environ["QXA_UPDATE_API"] = f"http://127.0.0.1:{port}/releases/latest"

        # 4) 已是最新版本
        SERVER["tag"] = "v1.0.0"
        status = updater.check_for_update(True)
        assert_true(status["has_update"] is False and status["phase"] == "uptodate", "同版本判定为已是最新")
        assert_true(updater.pending_update() is None, "无更新时没有待安装包")
        assert_true(bool(status["last_checked_at"]), "记录上次检查时间")

        # 5) 发现更新但只看不下载
        SERVER["tag"] = "v1.0.1"
        status = updater.check_for_update(False)
        assert_true(status["has_update"] is True and status["latest_version"] == "1.0.1", "发现新版本 1.0.1")
        assert_true(status["phase"] == "available" and status["pending"] is None, "allow_download=False 时不下载")
        assert_true(status["asset_name"] == "QuickXiaoA-Setup-1.0.1.exe", "优先选择 Setup 安装包资产")

        # 6) 自动下载并写入 pending
        status = updater.check_for_update(True)
        assert_true(status["phase"] == "pending", "下载完成后进入待安装状态")
        assert_true(SERVER["downloads"] == 1, "安装包只下载一次")
        assert_true(status["pending"] is not None and status["pending"]["version"] == "1.0.1", "状态返回待安装版本")
        pending = updater.pending_update()
        assert_true(pending is not None and Path(pending["path"]).is_file(), "更新安装包已保存到本地")
        assert_true(Path(pending["path"]).stat().st_size == len(SETUP_BYTES), "安装包大小正确")
        assert_true(pending["sha256"] == hashlib.sha256(SETUP_BYTES).hexdigest(), "安装包 SHA-256 与发布一致")

        # 7) 相同版本重复检查不重复下载
        updater.check_for_update(True)
        assert_true(SERVER["downloads"] == 1, "重复检查不重复下载同版本")

        # 8) 退出安装命令
        commands: list[list[str]] = []
        ok = updater.launch_pending_on_exit(runner=commands.append)
        assert_true(ok is True and len(commands) == 1, "退出时启动静默安装命令")
        line = commands[0][-1]
        assert_true(commands[0][0].lower().startswith("cmd"), "通过隐藏 cmd 执行安装")
        assert_true("taskkill /F /T /IM QuickXiaoA.exe" in line, "安装前自动结束正在运行的程序")
        assert_true("start \"\" /wait" in line and pending["path"] in line, "等待安装程序完成")
        for flag in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"):
            assert_true(flag in line, f"静默安装参数 {flag}")
        assert_true(str(storage.UPDATE_PENDING_PATH) in line, "安装完成后清理待安装标记")

        # 9) 关闭自动检查后不再自动检查；手动检查仍可用
        storage.write_settings({**storage.read_settings(), "auto_update": False})
        assert_true(updater.trigger_auto_check() is False, "关闭自动检查后不触发后台检查")
        assert_true(updater.public_status()["auto_update"] is False, "状态返回自动检查已关闭")

        # 10) 校验失败不会覆盖已有可用安装包
        SERVER["tag"] = "v1.0.2"
        SERVER["digest"] = "sha256:" + "0" * 64
        updater.check_for_update(True)
        assert_true("校验失败" in updater.STATE["error"], "安装包摘要不匹配时报错")
        assert_true(updater.pending_update() is not None and updater.pending_update()["version"] == "1.0.1", "校验失败保留原有可用更新包")
        bad_file = storage.UPDATES_DIR / "QuickXiaoA-Setup-1.0.2.exe"
        bad_part = storage.UPDATES_DIR / "QuickXiaoA-Setup-1.0.2.exe.part"
        assert_true(not bad_file.exists() and not bad_part.exists(), "校验失败清理残留文件")

        # 11) 恢复设置并清理旧包
        SERVER["digest"] = "sha256:" + hashlib.sha256(SETUP_BYTES).hexdigest()
        SERVER["tag"] = "v1.0.0"
        storage.write_settings({**storage.read_settings(), "auto_update": True})
        updater.clear_pending()
        status = updater.check_for_update(True)
        assert_true(status["has_update"] is False and updater.pending_update() is None, "重新检查已是最新并清理待安装包")
        assert_true(not list(storage.UPDATES_DIR.glob("QuickXiaoA-Setup-*")), "清理旧的更新包文件")

        # 12) 开启自动检查后的后台检查
        SERVER["tag"] = "v1.0.1"
        assert_true(updater.trigger_auto_check() is True, "开启自动检查后触发后台检查")
        done = wait_until(lambda: updater.public_status()["pending"] and updater.public_status()["pending"]["version"] == "1.0.1", 10)
        assert_true(bool(done), "后台自动检查并下载完成")
        SERVER["tag"] = "v1.0.0"

        # 13) HTTP API：状态 / 设置 / 手动检查 / 立即安装
        updater.clear_pending()

        applied: list[int] = []
        updater.set_exit_handler(lambda: applied.append(1))

        with TestClient(app) as client:
            info = client.get("/api/update/status").json()["update"]
            assert_true(info["current_version"] == storage.VERSION == "1.0.0", "更新状态返回当前版本")
            assert_true(info["auto_update"] is True, "更新状态返回默认开启自动检查")

            saved = client.put("/api/settings", json={"auto_update": False}).json()["settings"]
            assert_true(saved["auto_update"] is False, "设置接口可关闭自动检查更新")
            assert_true(client.get("/api/update/status").json()["update"]["auto_update"] is False, "关闭后状态同步")

            SERVER["tag"] = "v1.0.1"
            r = client.post("/api/update/check")
            assert_true(r.status_code == 200 and r.json()["update"]["checking"] is True, "手动检查立即进入检查状态")
            pending = wait_until(lambda: client.get("/api/update/status").json()["update"]["pending"], 10)
            assert_true(bool(pending) and pending["version"] == "1.0.1", "关闭自动检查后手动检查仍可下载更新")
            info = client.get("/api/update/status").json()["update"]
            assert_true(info["phase"] == "pending" and info["can_install"] is True, "状态显示待安装且可安装")
            assert_true("校验" not in (info.get("error") or ""), "下载流程无错误")

            r = client.post("/api/update/apply")
            assert_true(r.status_code == 200 and r.json().get("applying") is True, "立即安装接口响应成功")
            assert_true(bool(wait_until(lambda: applied, 3)), "立即安装触发退出流程")

            updater.clear_pending()
            r = client.post("/api/update/apply")
            assert_true(r.status_code == 400, "没有待安装包时拒绝安装")
        updater.set_exit_handler(None)

        # 14) 自动更新关闭时保存/读取设置
        assert_true(storage.read_settings()["auto_update"] is False, "自动检查开关已持久化")
        storage.write_settings({**storage.read_settings(), "auto_update": True})

        mock.shutdown()
        print("UPDATE TESTS PASSED")
    finally:
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
