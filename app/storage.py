from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

APP_NAME = "QuickXiaoA"
APP_TITLE = "Quick小A"
VERSION = "1.0.0"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def data_root() -> Path:
    env = os.environ.get("BATCHSTUDIO_DATA_DIR", "").strip()
    if env:
        root = Path(env)
    else:
        exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
        if (exe_dir / "portable.flag").exists():
            root = exe_dir / "data"
        elif getattr(sys, "frozen", False):
            base = os.environ.get("LOCALAPPDATA") or str(Path.home())
            root = Path(base) / APP_NAME
        else:
            root = Path(__file__).resolve().parent.parent / "data"
    root.mkdir(parents=True, exist_ok=True)
    return root


DATA_ROOT = data_root()
UPLOADS_DIR = DATA_ROOT / "uploads"
TASKS_DIR = DATA_ROOT / "tasks"
RESULTS_DIR = DATA_ROOT / "results"
TEMPLATES_DIR = DATA_ROOT / "templates"
LOGS_DIR = DATA_ROOT / "logs"
SETTINGS_PATH = DATA_ROOT / "settings.json"
CONVERSATIONS_DIR = DATA_ROOT / "conversations"
SKILLS_DIR = DATA_ROOT / "skills"
AGENT_FILES_DIR = DATA_ROOT / "agent_files"
AGENT_UPLOADS_DIR = AGENT_FILES_DIR / "_uploads"
AGENT_LOGS_DIR = DATA_ROOT / "agent_logs"
SCHEDULES_PATH = DATA_ROOT / "schedules.json"
UPDATES_DIR = DATA_ROOT / "updates"
UPDATE_STATE_PATH = DATA_ROOT / "update_state.json"
UPDATE_PENDING_PATH = DATA_ROOT / "update_pending.json"

for _dir in (UPLOADS_DIR, TASKS_DIR, RESULTS_DIR, TEMPLATES_DIR, LOGS_DIR, CONVERSATIONS_DIR, SKILLS_DIR, AGENT_FILES_DIR, AGENT_UPLOADS_DIR, AGENT_LOGS_DIR, UPDATES_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

DEFAULT_SETTINGS: dict[str, Any] = {
    "base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "",
    "temperature": 0.2,
    "max_tokens": None,
    "response_format_json": True,
    "concurrency": 6,
    "retries": 2,
    "timeout": 120,
    "interval": 0.0,
    "dual_model_enabled": False,
    "second_model": "",
    "network_ips": [],
    "agent_model": "",
    "auto_update": True,
}


def now_iso() -> str:
    return _now()


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        last_error: Optional[Exception] = None
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except OSError as exc:
                # Windows 上目标文件可能被杀毒/索引/并发读取短暂占用
                last_error = exc
                time.sleep(0.02 * (attempt + 1))
        else:
            raise last_error if last_error else OSError("写入任务文件失败")
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def read_json(path: Path, default: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else (default or {})
    except Exception:
        return default or {}


def task_path(task_id: str) -> Path:
    return TASKS_DIR / f"{task_id}.json"


def task_source_path(task: dict[str, Any]) -> Path:
    return TASKS_DIR / f"{task['id']}_source{task.get('source_suffix', '')}"


def task_jsonl_path(task_id: str) -> Path:
    return TASKS_DIR / f"{task_id}.jsonl"


def task_log_path(task_id: str) -> Path:
    return LOGS_DIR / f"{task_id}.log"


def read_task(task_id: str) -> Optional[dict[str, Any]]:
    if not task_id or not all(ch.isalnum() or ch in "-_" for ch in task_id):
        return None
    path = task_path(task_id)
    if not path.exists():
        return None
    data = read_json(path)
    return data if data.get("id") else None


def write_task(task: dict[str, Any]) -> None:
    task["updated_at"] = now_iso()
    write_json_atomic(task_path(str(task["id"])), task)


def list_tasks() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in TASKS_DIR.glob("*.json"):
        if path.name.endswith("_source.json"):
            continue
        data = read_json(path)
        if data.get("id"):
            items.append(data)
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


def public_task(task: dict[str, Any]) -> dict[str, Any]:
    """返回给前端的任务对象，去掉密钥等敏感字段。"""
    payload = {k: v for k, v in task.items() if k not in {"api_key", "system_prompt"}}
    payload["has_api_key"] = bool(task.get("api_key"))
    return payload


def template_path(template_id: str) -> Path:
    return TEMPLATES_DIR / f"{template_id}.json"


def read_template(template_id: str) -> Optional[dict[str, Any]]:
    if not template_id or not all(ch.isalnum() or ch in "-_" for ch in template_id):
        return None
    data = read_json(template_path(template_id))
    return data if data.get("id") else None


def list_templates() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in TEMPLATES_DIR.glob("*.json"):
        data = read_json(path)
        if data.get("id"):
            items.append(data)
    items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return items


def read_settings() -> dict[str, Any]:
    saved = read_json(SETTINGS_PATH, {})
    settings = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key in saved:
            settings[key] = saved[key]
    return settings


def write_settings(settings: dict[str, Any]) -> dict[str, Any]:
    payload = {key: settings.get(key, DEFAULT_SETTINGS[key]) for key in DEFAULT_SETTINGS}
    write_json_atomic(SETTINGS_PATH, payload)
    return payload


def new_id() -> str:
    return uuid.uuid4().hex


def append_log(task_id: str, message: str) -> None:
    try:
        with task_log_path(task_id).open("a", encoding="utf-8") as f:
            f.write(f"{now_iso()} {message}\n")
    except Exception:
        pass


def cleanup_uploads(max_age_hours: int = 24) -> None:
    cutoff = datetime.now().timestamp() - max_age_hours * 3600
    for path in UPLOADS_DIR.glob("pending_*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass
    # 对话中上传但尚未发送的草稿附件
    for folder in AGENT_UPLOADS_DIR.iterdir():
        try:
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


# ── 智能体对话日志（按会话隔离，每月自动清除旧月份）──────────────────

def current_agent_log_month(moment: Optional[datetime] = None) -> str:
    return (moment or datetime.now()).strftime("%Y-%m")


def cleanup_agent_logs(current_month: str = "") -> None:
    """只保留当前自然月的对话日志目录，跨月后旧月份日志自动清除。"""
    keep = current_month or current_agent_log_month()
    if not AGENT_LOGS_DIR.exists():
        return
    for child in AGENT_LOGS_DIR.iterdir():
        try:
            if child.is_dir() and child.name != keep:
                shutil.rmtree(child, ignore_errors=True)
            elif child.is_file() and child.suffix == ".log":
                child.unlink()
        except OSError:
            pass


def append_agent_log(cid: str, message: str) -> None:
    if not cid:
        return
    text = str(message or "").strip()
    if not text:
        return
    moment = datetime.now()
    month = current_agent_log_month(moment)
    folder = AGENT_LOGS_DIR / month
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{cid}.log"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"[{moment.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    cleanup_agent_logs(month)


def read_agent_log(cid: str, max_chars: int = 300000) -> str:
    if not cid or not AGENT_LOGS_DIR.exists():
        return ""
    texts: list[str] = []
    for path in sorted(AGENT_LOGS_DIR.glob(f"*/{cid}.log")):
        try:
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    text = "".join(texts)
    if len(text) > max_chars:
        text = "…（更早日志已省略）\n" + text[-max_chars:]
    return text
