from __future__ import annotations

import ctypes
import json
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

DEFAULT_PORT = 8788
LOCK_PORT = 59987


def resource_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base.joinpath(*parts)


def get_local_ipv4() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def message_box(text: str, title: str = "Quick小A", flags: int = 0x40) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:
        print(f"{title}: {text}")


def copy_text(text: str) -> None:
    try:
        ctypes.windll.user32.OpenClipboard(None)
        ctypes.windll.user32.EmptyClipboard()
        size = (len(text) + 1) * ctypes.sizeof(ctypes.c_wchar)
        handle = ctypes.windll.kernel32.GlobalAlloc(0x0042, size)
        if handle:
            pointer = ctypes.windll.kernel32.GlobalLock(handle)
            ctypes.cdll.msvcrt.wcscpy(ctypes.c_wchar_p(pointer), text)
            ctypes.windll.kernel32.GlobalUnlock(handle)
            ctypes.windll.user32.SetClipboardData(13, handle)
        ctypes.windll.user32.CloseClipboard()
    except Exception:
        pass


def find_free_port(start: int) -> int:
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            # 不能设 SO_REUSEADDR：Windows 上它允许绑定已被占用的端口，导致选到冲突端口
            try:
                sock.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    return start


def single_instance_lock():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
        sock.listen(1)
        return sock
    except OSError:
        sock.close()
        return None


def read_runtime_port() -> Optional[int]:
    try:
        from app import storage

        runtime = storage.DATA_ROOT / "runtime.json"
        data = json.loads(runtime.read_text(encoding="utf-8"))
        port = int(data.get("port"))
        return port if 0 < port < 65536 else None
    except Exception:
        return None


def write_runtime(port: int) -> None:
    try:
        from app import storage

        (storage.DATA_ROOT / "runtime.json").write_text(
            json.dumps({"pid": os.getpid(), "port": port, "started_at": time.time()}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def clear_runtime() -> None:
    try:
        from app import storage

        runtime = storage.DATA_ROOT / "runtime.json"
        if runtime.exists():
            runtime.unlink()
    except Exception:
        pass


class DesktopLauncher:
    def __init__(self, port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
        self.port = port
        self.open_browser = open_browser
        self.server = None
        self.server_thread: Optional[threading.Thread] = None
        self.tray = None
        self.tray_thread: Optional[threading.Thread] = None
        self.local_url = f"http://127.0.0.1:{port}"
        self.lan_url = f"http://{get_local_ipv4()}:{port}"
        self.server_error = ""
        self.keep_awake_stop = threading.Event()

    def _set_keep_awake(self, enabled: bool) -> None:
        try:
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enabled else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass

    def _keep_awake_loop(self) -> None:
        while not self.keep_awake_stop.wait(30):
            self._set_keep_awake(True)

    def _wait_for_port(self, timeout: float = 40.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.server_error:
                return False
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.4)
                if sock.connect_ex(("127.0.0.1", self.port)) == 0:
                    return True
            time.sleep(0.15)
        return False

    def _run_server(self) -> None:
        try:
            import uvicorn

            self.server = uvicorn.Server(
                uvicorn.Config(
                    self.server_app,
                    host="0.0.0.0",
                    port=self.port,
                    log_level="warning",
                    log_config=None,
                    access_log=False,
                )
            )
            self.server.run()
        except Exception as exc:
            self.server_error = str(exc)
            try:
                from app import storage

                with (storage.LOGS_DIR / "launcher.log").open("a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} server error: {exc}\n")
            except Exception:
                pass

    def start_server(self) -> bool:
        os.environ["BATCHSTUDIO_PORT"] = str(self.port)
        from app.main import app as fastapi_app

        self.server_app = fastapi_app
        self.server_thread = threading.Thread(target=self._run_server, daemon=True)
        self.server_thread.start()
        return self._wait_for_port()

    def open_web(self) -> None:
        try:
            webbrowser.open(self.local_url, new=2)
        except Exception:
            pass

    def _tray_image(self):
        try:
            from PIL import Image

            icon_path = resource_path("assets", "icon.ico")
            if icon_path.exists():
                return Image.open(icon_path)
            icon_png = resource_path("assets", "icon.png")
            if icon_png.exists():
                return Image.open(icon_png)
            image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            from PIL import ImageDraw

            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((2, 2, 62, 62), radius=15, fill=(0, 113, 227, 255))
            draw.rounded_rectangle((16, 16, 48, 48), radius=8, outline=(255, 255, 255, 255), width=4)
            draw.ellipse((27, 27, 37, 37), fill=(255, 255, 255, 255))
            return image
        except Exception:
            return None

    def start_tray(self) -> None:
        try:
            import pystray
        except Exception:
            return
        try:
            from app import network, storage

            endpoints = network.build_endpoints(storage.read_settings().get("network_ips"), self.port)
            if endpoints:
                self.lan_url = endpoints[0]["url"]
        except Exception:
            pass
        image = self._tray_image()
        if image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("打开界面", lambda: self.open_web(), default=True),
            pystray.MenuItem("复制局域网地址", lambda: copy_text(self.lan_url)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda: self.exit_app()),
        )
        try:
            self.tray = pystray.Icon("QuickXiaoA", image, f"Quick小A · {self.lan_url}", menu)
            self.tray_thread = threading.Thread(target=self.tray.run, daemon=True)
            self.tray_thread.start()
        except Exception:
            self.tray = None

    def exit_app(self) -> None:
        try:
            self.keep_awake_stop.set()
            self._set_keep_awake(False)
            if self.tray is not None:
                self.tray.stop()
            if self.server is not None:
                self.server.should_exit = True
            clear_runtime()
        finally:
            os._exit(0)

    def run(self) -> None:
        self._set_keep_awake(True)
        threading.Thread(target=self._keep_awake_loop, daemon=True).start()
        if not self.start_server():
            detail = self.server_error or f"端口 {self.port} 未能监听"
            message_box(f"服务启动失败：{detail}", "Quick小A", 0x10)
            clear_runtime()
            return
        write_runtime(self.port)
        self.start_tray()
        if self.open_browser:
            self.open_web()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            self.exit_app()


def selftest() -> int:
    os.environ.setdefault("BATCHSTUDIO_PORT", str(DEFAULT_PORT))
    from app.main import app  # noqa: F401
    from app import agent, mcp_server, skills, storage  # noqa: F401
    from app.file_parse import parse_file  # noqa: F401
    from app.result_parse import parse_model_output

    fields, method = parse_model_output('{"结论": "合格", "风险等级": "低"}')
    skills.migrate_legacy()
    checks = {
        "app": app.title,
        "version": storage.VERSION,
        "data_root": str(storage.DATA_ROOT),
        "web": resource_path("web", "index.html").exists(),
        "styles": resource_path("web", "styles.css").exists(),
        "script": resource_path("web", "app.js").exists(),
        "parse": {"fields": fields, "method": method},
        "agent_tools": len(agent.TOOL_SCHEMAS),
        "agent_skills": len(skills.list_skills()),
        "mcp_tools": len(mcp_server.agent.mcp_tool_definitions()),
    }
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    ok = (
        checks["web"]
        and checks["styles"]
        and checks["script"]
        and fields.get("结论") == "合格"
        and checks["agent_tools"] >= 30
        and checks["mcp_tools"] == checks["agent_tools"]
    )
    return 0 if ok else 1


def main() -> None:
    if "--run-code" in sys.argv:
        idx = sys.argv.index("--run-code")
        if idx + 2 < len(sys.argv):
            from app.code_runner import child_main

            sys.exit(child_main(sys.argv[idx + 1], sys.argv[idx + 2]))
        sys.exit(2)
    if "--mcp" in sys.argv:
        from app.mcp_server import stdio_main

        stdio_main()
        return
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    skip_lock = os.environ.get("BATCHSTUDIO_SKIP_LOCK", "").strip().lower() in {"1", "true", "yes"}
    if not skip_lock:
        lock = single_instance_lock()
        if lock is None:
            port = read_runtime_port() or DEFAULT_PORT
            try:
                webbrowser.open(f"http://127.0.0.1:{port}", new=2)
            except Exception:
                pass
            message_box("程序已经在运行，已为你打开浏览器。", "Quick小A")
            return
    port = DEFAULT_PORT
    if "--port" in sys.argv:
        try:
            port = int(sys.argv[sys.argv.index("--port") + 1])
        except Exception:
            port = DEFAULT_PORT
    if not (0 < port < 65536):
        port = DEFAULT_PORT
    port = find_free_port(port)
    open_browser = os.environ.get("BATCHSTUDIO_NO_BROWSER", "") not in {"1", "true", "yes"}
    DesktopLauncher(port=port, open_browser=open_browser).run()


if __name__ == "__main__":
    main()
