from __future__ import annotations

import email.utils
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from . import storage

CURRENT_VERSION = storage.VERSION
REPO = "bubu-LZY/quicky-A"
DEFAULT_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DEFAULT_RELEASE_URL = f"https://github.com/{REPO}/releases"
CHECK_INTERVAL_SECONDS = 6 * 3600
FIRST_CHECK_DELAY_SECONDS = 10
AUTO_MIN_CHECK_INTERVAL = 10 * 60
RATE_LIMIT_DEFAULT_SECONDS = 30 * 60

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD: Optional[threading.Thread] = None
_EXIT_HANDLER: Optional[Callable[[], None]] = None
_RATE_LIMIT_UNTIL: float = 0.0
_RUNNER: Optional[Callable[[list[str]], Any]] = None

STATE: dict[str, Any] = {
    "phase": "idle",  # idle | checking | downloading | available | pending | uptodate | error | installing
    "checking": False,
    "downloading": False,
    "progress": 0.0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "latest_version": "",
    "has_update": False,
    "asset_name": "",
    "asset_size": 0,
    "release_url": "",
    "published_at": "",
    "notes": "",
    "last_checked_at": "",
    "last_checked_ts": 0.0,
    "error": "",
    "rate_limited_until": "",
}


class UpdateError(Exception):
    pass


class UpdateRateLimitError(UpdateError):
    """GitHub 更新接口限流（403 / 429），按响应头建议退避，避免反复弹错。"""

    def __init__(self, retry_after: int = RATE_LIMIT_DEFAULT_SECONDS):
        self.retry_after = max(60, min(3600, int(retry_after)))
        super().__init__("更新服务暂时限流，已自动延后检查，不影响正常使用")


def _retry_after_seconds(headers: Any) -> int:
    try:
        raw = str(headers.get("Retry-After") or "").strip()
        if raw.isdigit():
            return int(raw)
        if raw:
            dt = email.utils.parsedate_to_datetime(raw)
            if dt is not None:
                return max(0, int(dt.timestamp() - time.time()))
        reset = str(headers.get("X-RateLimit-Reset") or "").strip()
        if reset.isdigit():
            return max(0, int(reset) - int(time.time()))
    except Exception:
        pass
    return RATE_LIMIT_DEFAULT_SECONDS


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _now_iso() -> str:
    return storage.now_iso()


def parse_version(value: Any) -> tuple[int, ...]:
    """把 v1.2.3 / 1.2.3-beta 之类文本解析为可比较的数字元组。"""
    text = str(value or "").strip().lstrip("vV")
    nums: list[int] = []
    for part in re.split(r"[._\-+]", text):
        match = re.match(r"(\d+)", part)
        if not match:
            if nums:
                break
            continue
        nums.append(int(match.group(1)))
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def is_newer(remote: Any, current: Any = CURRENT_VERSION) -> bool:
    remote_tuple = parse_version(remote)
    current_tuple = parse_version(current)
    if not remote_tuple:
        return False
    return remote_tuple > current_tuple


def _normalize_digest(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("sha256:"):
        text = text.split(":", 1)[1]
    if re.fullmatch(r"[0-9a-f]{64}", text):
        return text
    return ""


def _api_url() -> str:
    return (os.environ.get("QXA_UPDATE_API") or DEFAULT_API_URL).strip()


def _settings_auto_update() -> bool:
    try:
        return bool(storage.read_settings().get("auto_update", True))
    except Exception:
        return True


def is_portable() -> bool:
    if not getattr(sys, "frozen", False):
        return False
    try:
        return (Path(sys.executable).resolve().parent / "portable.flag").exists()
    except Exception:
        return False


def can_install() -> bool:
    if _env_flag("QXA_UPDATE_DISABLE"):
        return False
    if is_portable():
        return False
    if _env_flag("QXA_UPDATE_ALLOW_APPLY"):
        return True
    return bool(getattr(sys, "frozen", False))


def set_exit_handler(handler: Optional[Callable[[], None]]) -> None:
    global _EXIT_HANDLER
    _EXIT_HANDLER = handler


def set_runner(runner: Optional[Callable[[list[str]], Any]]) -> None:
    """测试注入：替换真正启动安装命令的函数。"""
    global _RUNNER
    _RUNNER = runner


def _save_state() -> None:
    payload = {
        key: STATE.get(key)
        for key in (
            "latest_version", "has_update", "asset_name", "asset_size",
            "release_url", "published_at", "notes", "last_checked_at", "last_checked_ts",
            "rate_limit_until_ts",
        )
    }
    try:
        storage.write_json_atomic(storage.UPDATE_STATE_PATH, payload)
    except Exception:
        pass


def _load_saved_state() -> None:
    try:
        saved = json.loads(storage.UPDATE_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(saved, dict):
        return
    global _RATE_LIMIT_UNTIL
    for key in (
        "latest_version", "has_update", "asset_name", "asset_size",
        "release_url", "published_at", "notes", "last_checked_at", "last_checked_ts",
        "rate_limit_until_ts",
    ):
        if key in saved:
            STATE[key] = saved[key]
    try:
        until = float(saved.get("rate_limit_until_ts") or 0)
    except (TypeError, ValueError):
        until = 0.0
    _RATE_LIMIT_UNTIL = until if until > time.time() else 0.0
    if _RATE_LIMIT_UNTIL:
        STATE["rate_limited_until"] = datetime.fromtimestamp(_RATE_LIMIT_UNTIL).astimezone().isoformat(timespec="seconds")
    if STATE.get("last_checked_at"):
        STATE["phase"] = "available" if STATE.get("has_update") else "uptodate"


def pending_update() -> Optional[dict[str, Any]]:
    try:
        data = json.loads(storage.UPDATE_PENDING_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    path = Path(str(data.get("path") or ""))
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0:
        return None
    if data.get("size") and int(data["size"]) != size:
        return None
    if not is_newer(data.get("version"), CURRENT_VERSION):
        return None
    return {**data, "path": str(path)}


def clear_pending() -> None:
    _clear_pending_files()


def _clear_pending_files(keep: Optional[Path] = None) -> None:
    if keep is None:
        try:
            storage.UPDATE_PENDING_PATH.unlink()
        except OSError:
            pass
    try:
        for item in storage.UPDATES_DIR.glob("QuickXiaoA-Setup-*"):
            try:
                if keep is not None and item.resolve() == keep.resolve():
                    continue
                item.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _pick_asset(assets: Any) -> Optional[dict[str, Any]]:
    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or asset.get("url") or "")
        if not url or not name.lower().endswith(".exe"):
            continue
        lowered = name.lower()
        if "setup" in lowered or "installer" in lowered:
            rank = 0
        elif "portable" in lowered:
            rank = 2
        else:
            rank = 1
        ranked.append((rank, name, asset))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    return ranked[0][2]


def fetch_release(timeout: float = 15.0) -> dict[str, Any]:
    url = _api_url()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"QuickXiaoA/{CURRENT_VERSION}",
    }
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
            res = client.get(url)
    except httpx.TimeoutException as exc:
        raise UpdateError("检查更新超时，请稍后重试") from exc
    except httpx.HTTPError as exc:
        raise UpdateError(f"检查更新失败：{exc}") from exc
    if res.status_code == 404:
        raise UpdateError("未找到可用的更新发布")
    if res.status_code in {403, 429}:
        raise UpdateRateLimitError(_retry_after_seconds(res.headers))
    if res.status_code >= 400:
        raise UpdateError(f"更新服务返回 {res.status_code}")
    try:
        data = res.json()
    except Exception as exc:
        raise UpdateError("更新信息格式错误") from exc
    if not isinstance(data, dict):
        raise UpdateError("更新信息格式错误")
    tag = str(data.get("tag_name") or data.get("version") or "").strip()
    if not tag:
        raise UpdateError("更新信息缺少版本号")
    asset = _pick_asset(data.get("assets"))
    version = tag.lstrip("vV") or tag
    return {
        "version": version,
        "tag": tag,
        "release_url": str(data.get("html_url") or DEFAULT_RELEASE_URL),
        "published_at": str(data.get("published_at") or ""),
        "notes": str(data.get("body") or "")[:4000],
        "asset_name": str(asset.get("name") or "") if asset else "",
        "asset_size": int(asset.get("size") or 0) if asset else 0,
        "download_url": str(asset.get("browser_download_url") or asset.get("url") or "") if asset else "",
        "sha256": _normalize_digest(asset.get("digest")) if asset else "",
    }


def _download_update(info: dict[str, Any]) -> bool:
    url = str(info.get("download_url") or "")
    if not url:
        raise UpdateError("更新发布中缺少安装包")
    version = str(info.get("version") or "")
    storage.UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", version) or "latest"
    final = storage.UPDATES_DIR / f"QuickXiaoA-Setup-{safe}.exe"
    part = storage.UPDATES_DIR / f"QuickXiaoA-Setup-{safe}.exe.part"

    existing = pending_update()
    if existing and parse_version(existing.get("version")) == parse_version(version):
        with _LOCK:
            STATE["downloading"] = False
            STATE["progress"] = 100.0
            STATE["phase"] = "pending"
            STATE["error"] = ""
        return True

    total = int(info.get("asset_size") or 0)
    with _LOCK:
        STATE["downloading"] = True
        STATE["checking"] = False
        STATE["phase"] = "downloading"
        STATE["progress"] = 0.0
        STATE["downloaded_bytes"] = 0
        STATE["total_bytes"] = total
        STATE["error"] = ""

    headers = {"Accept": "application/octet-stream", "User-Agent": f"QuickXiaoA/{CURRENT_VERSION}"}
    digest = hashlib.sha256()
    got = 0
    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=20.0), follow_redirects=True, headers=headers) as client:
            with client.stream("GET", url) as res:
                if res.status_code >= 400:
                    raise UpdateError(f"下载更新失败（HTTP {res.status_code}）")
                length = res.headers.get("content-length")
                if length and str(length).isdigit():
                    total = int(length) if not total else total
                with part.open("wb") as fh:
                    for chunk in res.iter_bytes(65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        digest.update(chunk)
                        got += len(chunk)
                        with _LOCK:
                            STATE["downloaded_bytes"] = got
                            STATE["total_bytes"] = total or got
                            if total:
                                STATE["progress"] = round(min(100.0, got / total * 100.0), 1)
        if total and got != total:
            raise UpdateError("更新包下载不完整，请稍后重试")
        sha = digest.hexdigest()
        expected = str(info.get("sha256") or "").lower()
        if expected and sha != expected:
            raise UpdateError("更新包校验失败，请稍后重试")
        try:
            if final.exists():
                final.unlink()
        except OSError:
            pass
        part.replace(final)
        pending = {
            "version": version,
            "tag": info.get("tag") or f"v{version}",
            "asset_name": info.get("asset_name") or final.name,
            "path": str(final),
            "size": got,
            "sha256": sha,
            "downloaded_at": _now_iso(),
            "release_url": info.get("release_url") or "",
        }
        storage.write_json_atomic(storage.UPDATE_PENDING_PATH, pending)
        _clear_pending_files(keep=final)
        with _LOCK:
            STATE["downloading"] = False
            STATE["progress"] = 100.0
            STATE["phase"] = "pending"
            STATE["error"] = ""
        return True
    except Exception as exc:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        message = str(exc) if isinstance(exc, UpdateError) else f"下载更新失败：{exc}"
        with _LOCK:
            STATE["downloading"] = False
            STATE["phase"] = "error"
            STATE["error"] = message
        return False


def _check_worker(allow_download: bool) -> dict[str, Any]:
    global _RATE_LIMIT_UNTIL
    try:
        info = fetch_release()
    except UpdateRateLimitError as exc:
        _RATE_LIMIT_UNTIL = time.time() + exc.retry_after
        with _LOCK:
            STATE.update({
                "checking": False,
                "phase": "idle",
                "error": "",
                "rate_limit_until_ts": _RATE_LIMIT_UNTIL,
                "rate_limited_until": datetime.fromtimestamp(_RATE_LIMIT_UNTIL).astimezone().isoformat(timespec="seconds"),
            })
        _save_state()
        return public_status()
    except Exception as exc:
        message = str(exc) if isinstance(exc, UpdateError) else f"检查更新失败：{exc}"
        with _LOCK:
            STATE["checking"] = False
            STATE["phase"] = "error"
            STATE["error"] = message
        return public_status()

    has_update = is_newer(info["version"], CURRENT_VERSION)
    _RATE_LIMIT_UNTIL = 0.0
    with _LOCK:
        STATE.update({
            "rate_limit_until_ts": 0.0,
            "rate_limited_until": "",
            "checking": False,
            "latest_version": info["version"],
            "has_update": has_update,
            "asset_name": info["asset_name"],
            "asset_size": info["asset_size"],
            "release_url": info["release_url"],
            "published_at": info["published_at"],
            "notes": info["notes"],
            "last_checked_at": _now_iso(),
            "last_checked_ts": time.time(),
            "error": "",
        })
        _save_state()

    if not has_update:
        _clear_pending_files()
        with _LOCK:
            STATE["phase"] = "uptodate"
            STATE["progress"] = 0.0
        return public_status()

    if not allow_download:
        with _LOCK:
            STATE["phase"] = "available"
        return public_status()

    try:
        _download_update(info)
    except Exception as exc:
        message = str(exc) if isinstance(exc, UpdateError) else f"下载更新失败：{exc}"
        with _LOCK:
            STATE["downloading"] = False
            STATE["phase"] = "error"
            STATE["error"] = message
    return public_status()


def check_for_update(allow_download: bool = True) -> dict[str, Any]:
    """同步检查更新；如果发现新版本且 allow_download，则在后台线程外直接下载（供测试/内部调用）。"""
    with _LOCK:
        if STATE["checking"] or STATE["downloading"]:
            return public_status()
        STATE["checking"] = True
        STATE["phase"] = "checking"
        STATE["error"] = ""
    return _check_worker(allow_download)


def _begin_check() -> bool:
    if _RATE_LIMIT_UNTIL > time.time():
        return False
    with _LOCK:
        if STATE["checking"] or STATE["downloading"]:
            return False
        STATE["checking"] = True
        STATE["phase"] = "checking"
        STATE["error"] = ""
        return True


def trigger_manual_check() -> bool:
    """设置页「立即检查」：发现新版本时自动下载（即使用户关闭了自动检查）。"""
    if _env_flag("QXA_UPDATE_DISABLE"):
        return False
    if not _begin_check():
        return False
    threading.Thread(target=_check_worker, args=(True,), name="qxiao-update-check", daemon=True).start()
    return True


def trigger_auto_check() -> bool:
    if _env_flag("QXA_UPDATE_DISABLE"):
        return False
    if not _settings_auto_update():
        return False
    if pending_update():
        return False
    if not _begin_check():
        return False
    threading.Thread(target=_check_worker, args=(True,), name="qxiao-update-check", daemon=True).start()
    return True


def _loop() -> None:
    if _STOP.wait(FIRST_CHECK_DELAY_SECONDS):
        return
    while True:
        try:
            with _LOCK:
                recent = time.time() - float(STATE.get("last_checked_ts") or 0) < AUTO_MIN_CHECK_INTERVAL
            if not recent:
                trigger_auto_check()
        except Exception:
            pass
        if _STOP.wait(CHECK_INTERVAL_SECONDS):
            return


def start_auto_check() -> None:
    global _THREAD
    if _env_flag("QXA_UPDATE_DISABLE"):
        return
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        _THREAD = threading.Thread(target=_loop, name="qxiao-updater", daemon=True)
        _THREAD.start()


def stop_auto_check() -> None:
    _STOP.set()


def _quote(path: str) -> str:
    return '"' + str(path).replace('"', "") + '"'


def build_apply_command(pending: dict[str, Any]) -> list[str]:
    """退出时静默安装：等待主进程退出 → 结束残留同名进程 → 等待安装完成 → 清理安装包与待办标记。"""
    setup = str(pending.get("path") or "")
    pending_path = str(storage.UPDATE_PENDING_PATH)
    line = (
        "ping 127.0.0.1 -n 3 >nul & "
        "taskkill /F /T /IM QuickXiaoA.exe >nul 2>&1 & "
        f"start \"\" /wait {_quote(setup)} /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /AUTOUPDATE=1 & "
        f"del /f /q {_quote(pending_path)} >nul 2>&1 & "
        f"del /f /q {_quote(setup)} >nul 2>&1"
    )
    return ["cmd.exe", "/d", "/s", "/c", line]


def launch_pending_on_exit(runner: Optional[Callable[[list[str]], Any]] = None) -> bool:
    pending = pending_update()
    if not pending or not can_install():
        return False
    command = build_apply_command(pending)
    runner = runner or _RUNNER
    try:
        if runner is not None:
            runner(command)
        else:
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(
                command,
                creationflags=flags,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        with _LOCK:
            STATE["phase"] = "installing"
        return True
    except Exception as exc:
        with _LOCK:
            STATE["error"] = f"启动更新安装失败：{exc}"
        return False


def _perform_apply() -> None:
    handler = _EXIT_HANDLER
    if handler is not None:
        try:
            handler()
            return
        except Exception:
            pass
    if launch_pending_on_exit():
        time.sleep(0.8)
        os._exit(0)


def apply_now(delay: float = 0.6) -> bool:
    """立即退出并安装已下载的更新（给 API 调用，延迟一点让响应返回）。"""
    if not pending_update() or not can_install():
        return False
    timer = threading.Timer(delay, _perform_apply)
    timer.daemon = True
    timer.start()
    return True


def public_status() -> dict[str, Any]:
    with _LOCK:
        snap = dict(STATE)
    pending = pending_update()
    snap["current_version"] = CURRENT_VERSION
    snap["auto_update"] = _settings_auto_update()
    snap["can_install"] = can_install()
    snap["portable"] = is_portable()
    if _RATE_LIMIT_UNTIL > time.time():
        snap["rate_limited_until"] = datetime.fromtimestamp(_RATE_LIMIT_UNTIL).astimezone().isoformat(timespec="seconds")
        snap["phase"] = "idle" if snap.get("phase") == "error" else snap.get("phase")
        snap["error"] = ""
    snap["pending"] = None
    if pending:
        snap["pending"] = {
            "version": pending.get("version") or "",
            "asset_name": pending.get("asset_name") or "",
            "size": int(pending.get("size") or 0),
            "downloaded_at": pending.get("downloaded_at") or "",
            "release_url": pending.get("release_url") or "",
        }
        snap["phase"] = "pending"
        snap["has_update"] = True
        snap["progress"] = 100.0
        snap["latest_version"] = pending.get("version") or snap.get("latest_version") or ""
        snap["checking"] = False
        snap["downloading"] = False
    elif snap.get("phase") in {"pending", "installing"}:
        snap["phase"] = "available" if snap.get("has_update") else "idle"
    return snap


_load_saved_state()
