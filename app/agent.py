from __future__ import annotations

import asyncio
import csv
import datetime as _dt
import inspect
import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx
from openai import AsyncOpenAI

from . import batch, code_runner, schedules, skills, storage, task_service
from .file_parse import ParseOptions, parse_file
from .result_parse import parse_result_record

MAX_STEPS = 12
MAX_TOOL_RESULT_CHARS = 12000
MAX_TOOL_CALLS_PER_TURN = 24
MAX_EMPTY_RETRIES = 2          # 空回复 / 被 max_tokens 截断时最多再追问答几次
MAX_OUTPUT_TOKENS = 32000      # 截断重试时 max_tokens 翻倍的上限
HISTORY_MAX_CHARS = 120000     # 历史超过 12 万字符或 40 条时触发滚动摘要压缩
HISTORY_MAX_MESSAGES = 40

_SKILL_REF_BOUNDARY_BEFORE = set(" \t\r\n（(【[「《“\"'")
_SKILL_REF_BOUNDARY_AFTER = set(" \t\r\n，,。；;、）)】]」》”\"':：!！?？")


def parse_skill_refs(content: str, explicit_skill: str = "") -> list[str]:
    """解析消息中通过 /技能名 引用的全部技能（支持一条消息多个技能）。

    同时兼容外部调用（如定时任务）传入的 skill 参数；技能名按长度优先匹配，
    因此支持包含空格或中文的技能名，且不会把普通文件路径误判为技能。
    """
    text = str(content or "")
    candidates: list[tuple[str, str]] = []
    for item in skills.list_skills():
        for key in (item.get("id"), item.get("name")):
            if key:
                candidates.append((str(key), str(item["id"])))
    candidates.sort(key=lambda pair: len(pair[0]), reverse=True)

    found: list[str] = []

    def add(sid: str) -> None:
        if sid and sid not in found:
            found.append(sid)

    for key, sid in candidates:
        prefix = "/"
        start = 0
        while True:
            pos = text.find(prefix + key, start)
            if pos < 0:
                break
            before = text[pos - 1] if pos > 0 else ""
            if before and before not in _SKILL_REF_BOUNDARY_BEFORE:
                start = pos + 1
                continue
            end = pos + len(prefix) + len(key)
            after = text[end] if end < len(text) else ""
            if after and after not in _SKILL_REF_BOUNDARY_AFTER:
                start = pos + 1
                continue
            add(sid)
            start = end

    for raw in re.split(r"[,，;；\s]+", str(explicit_skill or "")):
        if not raw.strip():
            continue
        item = skills.read_skill(raw.strip())
        if item:
            add(str(item["id"]))
    return found


def _normalize_skill_list(raw: Any, limit: int = 300) -> str:
    """把逗号/空格分隔的多个技能名或 ID 规范化为技能 ID 列表字符串。"""
    text = str(raw or "")
    if len(text) > limit:
        raise AgentError("技能列表过长")
    ids: list[str] = []
    for part in re.split(r"[,，;；\s]+", text):
        if not part.strip():
            continue
        item = skills.read_skill(part.strip())
        if item is None:
            raise AgentError(f"技能不存在：{part.strip()}")
        sid = str(item["id"])
        if sid not in ids:
            ids.append(sid)
    return ",".join(ids)


class AgentError(ValueError):
    pass


@dataclass
class TurnContext:
    conversation_id: str
    workspace: Path
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)


# ══════════════════════════════════════════════════════════════════════
# 会话存储
# ══════════════════════════════════════════════════════════════════════

def _valid_id(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{32}", str(value or "")))


def conversation_path(cid: str) -> Path:
    return storage.CONVERSATIONS_DIR / f"{cid}.json"


def workspace_dir(cid: str) -> Path:
    path = storage.AGENT_FILES_DIR / cid
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_conversation(cid: str) -> Optional[dict[str, Any]]:
    if not _valid_id(cid):
        return None
    path = conversation_path(cid)
    if not path.exists():
        return None
    data = storage.read_json(path)
    if not data.get("id"):
        return None
    data.setdefault("messages", [])
    data.setdefault("history", [])
    return data


def write_conversation(conv: dict[str, Any]) -> None:
    conv["updated_at"] = storage.now_iso()
    storage.write_json_atomic(conversation_path(str(conv["id"])), conv)


def create_conversation(title: str = "", skill: str = "") -> dict[str, Any]:
    cid = storage.new_id()
    now = storage.now_iso()
    conv = {
        "id": cid,
        "title": (str(title or "").strip() or "新对话")[:120],
        "skill": str(skill or "").strip(),
        "created_at": now,
        "updated_at": now,
        "messages": [],
        "history": [],
    }
    workspace_dir(cid)
    write_conversation(conv)
    return conv


def list_conversations() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in storage.CONVERSATIONS_DIR.glob("*.json"):
        data = storage.read_json(path)
        if not data.get("id"):
            continue
        messages = data.get("messages") or []
        preview = ""
        for msg in reversed(messages):
            if msg.get("role") == "assistant" and str(msg.get("content") or "").strip():
                preview = str(msg.get("content")).strip()[:100]
                break
            if msg.get("role") == "user" and str(msg.get("content") or "").strip():
                preview = str(msg.get("content")).strip()[:100]
                break
        items.append({
            "id": data.get("id"),
            "title": data.get("title") or "新对话",
            "skill": data.get("skill") or "",
            "created_at": data.get("created_at") or "",
            "updated_at": data.get("updated_at") or "",
            "message_count": len(messages),
            "preview": preview,
            "running": is_running(str(data.get("id"))),
        })
    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return items


def delete_conversation(cid: str) -> bool:
    if not _valid_id(cid):
        return False
    task = RUNNING.pop(cid, None)
    if task is not None and not task.done():
        task.cancel()
    path = conversation_path(cid)
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
    files_dir = storage.AGENT_FILES_DIR / cid
    if files_dir.exists():
        shutil.rmtree(files_dir, ignore_errors=True)
    return True


# 运行中的对话任务
RUNNING: dict[str, asyncio.Task[Any]] = {}


def is_running(cid: str) -> bool:
    task = RUNNING.get(cid)
    return task is not None and not task.done()


def stop_conversation(cid: str) -> bool:
    task = RUNNING.get(cid)
    if task is None or task.done():
        return False
    task.cancel()
    return True


def conversation_public(conv: dict[str, Any]) -> dict[str, Any]:
    cid = str(conv["id"])
    return {
        "id": cid,
        "title": conv.get("title") or "新对话",
        "skill": conv.get("skill") or "",
        "skills": conv.get("skills") or [],
        "created_at": conv.get("created_at") or "",
        "updated_at": conv.get("updated_at") or "",
        "running": is_running(cid),
        "messages": conv.get("messages") or [],
        "files": list_workspace_files(cid, limit=60),
    }


# ══════════════════════════════════════════════════════════════════════
# 工具辅助
# ══════════════════════════════════════════════════════════════════════

def _file_url(cid: str, name: str) -> str:
    return f"/api/agent/files/{cid}/{quote(name)}"


def list_workspace_files(cid: str, limit: int = 100) -> list[dict[str, Any]]:
    workspace = storage.AGENT_FILES_DIR / cid
    if not workspace.exists():
        return []
    items: list[dict[str, Any]] = []
    for path in workspace.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(workspace)
        if rel.parts and rel.parts[0] == ".scripts":
            continue
        if path.name.startswith("."):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append({
            "name": rel.as_posix(),
            "size": stat.st_size,
            "modified": _dt.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
            "_mtime": stat.st_mtime,
            "url": _file_url(cid, rel.as_posix()),
        })
    items.sort(key=lambda item: item.get("_mtime", 0), reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return items[:limit]


def _resolve_path(ctx: TurnContext, raw: Any) -> Path:
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        raise AgentError("请提供文件路径")
    path = Path(text).expanduser()
    if not path.is_absolute():
        candidate = ctx.workspace / path
        if candidate.exists():
            path = candidate
        else:
            path = Path.cwd() / path
    if not path.exists():
        raise AgentError(f"文件不存在：{text}")
    if path.is_dir():
        raise AgentError(f"路径是一个目录，不是文件：{text}")
    return path.resolve()


def _must_task(task_id: Any) -> dict[str, Any]:
    tid = str(task_id or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", tid):
        raise AgentError("task_id 格式不正确（应为 32 位十六进制字符串，可通过 list_tasks 获取）")
    task = storage.read_task(tid)
    if task is None:
        raise AgentError(f"任务不存在或已删除：{tid}")
    return task


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _text(value: Any, limit: int = 20000) -> str:
    return str(value if value is not None else "").strip()[:limit]


# ══════════════════════════════════════════════════════════════════════
# 工具实现
# ══════════════════════════════════════════════════════════════════════

TOOL_HANDLERS: dict[str, Callable[..., Any]] = {}
TOOL_SCHEMAS: list[dict[str, Any]] = []


def _tool(name: str, description: str, properties: dict[str, Any], required: Optional[list[str]] = None):
    def decorator(fn: Callable[..., Any]):
        TOOL_HANDLERS[name] = fn
        TOOL_SCHEMAS.append({
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required or [],
                },
            },
        })
        return fn

    return decorator


# ── 任务相关 ──────────────────────────────────────────────────────────

@_tool(
    "list_tasks",
    "列出跑批任务（按创建时间倒序），可返回任务 ID、状态、进度、成功/失败数、模型、速度等概览。",
    {
        "status": {"type": "string", "description": "可选，按状态过滤：pending/processing/paused/completed/error/stopped/interrupted"},
        "limit": {"type": "integer", "description": "最多返回条数，默认 20，最大 100"},
    },
)
async def tool_list_tasks(ctx: TurnContext, args: dict[str, Any]) -> Any:
    limit = _clamp_int(args.get("limit"), 20, 1, 100)
    status = _text(args.get("status"), 40)
    tasks = storage.list_tasks()
    if status:
        tasks = [t for t in tasks if str(t.get("status")) == status]
    return {"total": len(tasks), "tasks": [task_service.task_brief(t) for t in tasks[:limit]]}


@_tool(
    "get_task",
    "获取单个跑批任务的完整信息：状态、进度、成功/失败数、模型、提示词、期望字段、结果字段、速度、Excel 下载地址等。",
    {"task_id": {"type": "string", "description": "任务 ID"}},
    ["task_id"],
)
async def tool_get_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    payload = storage.public_task(task)
    payload["active"] = str(task.get("id")) in batch.RUNNERS
    payload["download_url"] = f"/api/tasks/{task.get('id')}/download" if task.get("output_file") else ""
    return {"task": payload}


@_tool(
    "get_task_results",
    "分页读取任务结果（结构化字段 + 原始记录 + 状态），默认每页 50 条，最大 200 条。",
    {
        "task_id": {"type": "string", "description": "任务 ID"},
        "offset": {"type": "integer", "description": "起始偏移，默认 0"},
        "limit": {"type": "integer", "description": "读取条数，默认 50，最大 200"},
        "include_original": {"type": "boolean", "description": "是否包含原始记录字段，默认 true"},
    },
    ["task_id"],
)
async def tool_get_task_results(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    tid = str(task["id"])
    offset = _clamp_int(args.get("offset"), 0, 0, 10 ** 9)
    limit = _clamp_int(args.get("limit"), 50, 1, 200)
    include_original = args.get("include_original", True)
    if isinstance(include_original, str):
        include_original = include_original.strip().lower() in {"1", "true", "yes", "on"}
    records, _ = task_service.read_jsonl_page(storage.task_jsonl_path(tid), offset, limit)
    expected = task_service.expected_fields(task.get("expected_fields"))
    dual = bool(task.get("dual_model_enabled")) and bool(task.get("second_model"))
    rows: list[dict[str, Any]] = []
    for record in records:
        parsed = parse_result_record(record, expected)
        item: dict[str, Any] = {
            "row": int(parsed["row_index"]) + 1,
            "status": parsed["status"],
            "fields": parsed["fields"],
            "error": parsed["error"],
        }
        if include_original:
            item["original"] = parsed["original"]
        if dual:
            item["status_b"] = parsed["status_b"]
            item["fields_b"] = parsed["fields_b"]
            item["error_b"] = parsed["error_b"]
        rows.append(item)
    return {
        "task_id": tid,
        "status": task.get("status"),
        "fields": task.get("result_fields") or expected,
        "fields_b": task.get("result_fields_b") or (expected if dual else []),
        "dual_model_enabled": dual,
        "second_model": task.get("second_model") if dual else "",
        "stats": task.get("result_stats") or {},
        "total": int(task.get("total") or 0),
        "offset": offset,
        "limit": limit,
        "rows": rows,
    }


@_tool(
    "get_task_errors",
    "读取任务失败明细（行号、错误信息、原始记录）；双模型任务也包含模型 2 的错误。",
    {
        "task_id": {"type": "string", "description": "任务 ID"},
        "limit": {"type": "integer", "description": "最多返回条数，默认 100，最大 500"},
    },
    ["task_id"],
)
async def tool_get_task_errors(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    tid = str(task["id"])
    limit = _clamp_int(args.get("limit"), 100, 1, 500)
    path = storage.task_jsonl_path(tid)
    errors: list[dict[str, Any]] = []
    if path.exists():
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if len(errors) >= limit:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if record.get("status") == "completed" and record.get("status_b") in (None, "completed"):
                    continue
                if record.get("status") == "completed" and not record.get("status_b"):
                    continue
                original = record.get("original") if isinstance(record.get("original"), dict) else {}
                errors.append({
                    "row": int(record.get("row_index", 0)) + 1,
                    "status": record.get("status", ""),
                    "error": record.get("error", ""),
                    "status_b": record.get("status_b", ""),
                    "error_b": record.get("error_b", ""),
                    "original": original,
                })
    return {"task_id": tid, "total": max(int(task.get("failed") or 0), len(errors)), "errors": errors}


def _write_rows_csv(path: Path, columns: list[str], rows: list[Any]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for row in rows:
            if isinstance(row, dict):
                writer.writerow([str(row.get(col, "")) for col in columns])
            elif isinstance(row, (list, tuple)):
                writer.writerow([str(v) for v in row])
            else:
                writer.writerow([str(row)])


@_tool(
    "create_batch_task",
    "创建并立即启动一个批量质检任务。数据来源四选一：attachment（本轮用户在对话中上传的附件文件名）、file_path（本地 CSV/Excel 文件路径，可直接用本轮上传附件的相对路径如 uploads/xxx.csv）、rows（直接提供的数据行，字符串数组的数组或对象数组，可配合 columns）。配置默认取“设置”，可通过 template_id/template_name 套用模板，或直接指定 prompt、model、second_model、dual_model_enabled、expected_fields 等参数覆盖。",
    {
        "attachment": {"type": "string", "description": "本轮用户上传附件的文件名或相对路径，优先使用"},
        "file_path": {"type": "string", "description": "本地表格文件路径（绝对路径或当前会话工作目录下的相对路径，如 uploads/xxx.csv）"},
        "rows": {"type": "array", "description": "直接提供的数据行：对象数组（推荐）或数组的数组", "items": {}},
        "columns": {"type": "array", "description": "列名（rows 为数组数组时使用）", "items": {"type": "string"}},
        "file_name": {"type": "string", "description": "任务显示的文件名（可选）"},
        "prompt": {"type": "string", "description": "质检提示词，要求模型输出的格式与字段必须写清楚（未套用模板时必填；用户没有现成提示词时，请根据表格列和质检目标自行编写一份简洁提示词，不要留空、也不要反复询问）"},
        "expected_fields": {"type": "array", "description": "期望输出字段名列表", "items": {"type": "string"}},
        "template_id": {"type": "string", "description": "质检模板 ID（可通过 list_templates 获取）"},
        "template_name": {"type": "string", "description": "质检模板名称（与 template_id 二选一）"},
        "model": {"type": "string", "description": "模型名称（可选，默认取设置）"},
        "second_model": {"type": "string", "description": "双模型质检时的第二个模型名称（可选；不传则使用设置中的第二个模型）"},
        "dual_model_enabled": {"type": "boolean", "description": "是否启用双模型质检（可选；true 时会同时用主模型和第二个模型质检）"},
        "sheet": {"type": "string", "description": "Excel 工作表名（可选）"},
        "header_mode": {"type": "string", "description": "表头模式：auto/first/none（可选）"},
        "concurrency": {"type": "integer", "description": "并发数（可选）"},
        "temperature": {"type": "number", "description": "温度（可选）"},
    },
)
async def tool_create_batch_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    if len(batch.RUNNERS) >= batch.MAX_ACTIVE_TASKS:
        raise AgentError(task_service.active_limit_message())
    saved = storage.read_settings()
    payload: dict[str, Any] = {}
    template: Optional[dict[str, Any]] = None
    tid = _text(args.get("template_id"), 64)
    tname = _text(args.get("template_name"), 120)
    if tid:
        template = storage.read_template(tid)
        if template is None:
            raise AgentError(f"模板不存在：{tid}")
    elif tname:
        template = next((t for t in storage.list_templates() if str(t.get("name")) == tname), None)
        if template is None:
            raise AgentError(f"模板不存在：{tname}")
    if template:
        for key in task_service.CONFIG_KEYS + ("prompt", "expected_fields", "name"):
            if key in template:
                payload[key] = template.get(key)
        payload["template_id"] = template.get("id", "")
        payload["template_name"] = template.get("name", "")
    for key in ("prompt", "expected_fields", "model", "second_model", "dual_model_enabled",
                "temperature", "max_tokens", "response_format_json", "concurrency", "retries",
                "timeout", "interval", "base_url", "api_key"):
        if key in args and args[key] is not None and args[key] != "":
            payload[key] = args[key]
    if "expected_fields" in args and isinstance(args.get("expected_fields"), list):
        payload["expected_fields"] = args.get("expected_fields")
    for key in ("sheet", "header_mode", "header_row", "encoding", "delimiter"):
        if args.get(key) not in (None, ""):
            payload[key] = args.get(key)

    if not template and not str(payload.get("prompt") or "").strip():
        raise AgentError(
            "缺少质检提示词：create_batch_task 未套用模板时必须提供 prompt。"
            "请根据用户要求、表格列名和想要质检的目标编写一份简洁提示词后立即重试；"
            "如果用户确实没有说明要检查什么，再询问用户。"
        )

    config = task_service.normalize_config(payload, saved, require_prompt=True)
    opts = task_service.parse_options(payload)
    token = storage.new_id()
    display_name = _text(args.get("file_name"), 200)

    attachment = _text(args.get("attachment"), 200)
    if attachment and not args.get("file_path"):
        matched = None
        for item in ctx.attachments:
            name = str(item.get("name") or "")
            rel = str(item.get("path") or "")
            if attachment in (name, rel) or attachment == name.rsplit("/", 1)[-1]:
                matched = item
                break
        if matched is not None:
            args["file_path"] = matched["path"]
        elif (ctx.workspace / attachment).is_file():
            args["file_path"] = attachment
        else:
            available = "、".join(str(i.get("name")) for i in ctx.attachments) or "无"
            raise AgentError(f"未找到本轮上传的附件：{attachment}。当前可用附件：{available}")

    rows_arg = args.get("rows")
    if isinstance(rows_arg, list) and rows_arg:
        columns = [str(c) for c in (args.get("columns") or []) if str(c).strip()]
        if not columns:
            if isinstance(rows_arg[0], dict):
                for row in rows_arg:
                    if isinstance(row, dict):
                        for key in row:
                            if str(key) not in columns:
                                columns.append(str(key))
            else:
                columns = [f"列{i + 1}" for i in range(max(len(r) for r in rows_arg if isinstance(r, (list, tuple))))]
        pending = storage.UPLOADS_DIR / f"pending_{token}.csv"
        _write_rows_csv(pending, columns, rows_arg)
        display_name = display_name or "对话数据.csv"
    else:
        file_path = args.get("file_path")
        if not file_path:
            raise AgentError("请提供 file_path（表格文件路径）或 rows（数据行）")
        src = _resolve_path(ctx, file_path)
        suffix = src.suffix.lower()
        if suffix not in {".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"}:
            raise AgentError(f"不支持的文件类型：{suffix or '未知'}，请提供 CSV/Excel 文件")
        pending = storage.UPLOADS_DIR / f"pending_{token}{suffix}"
        shutil.copyfile(src, pending)
        display_name = display_name or src.name

    try:
        parsed = await asyncio.to_thread(task_service.parse_source, pending, opts)
        task = task_service.register_task(
            pending,
            display_name,
            {"template_id": payload.get("template_id", ""), "template_name": payload.get("template_name", "")},
            parsed,
            config,
        )
    except Exception:
        try:
            if pending.exists():
                pending.unlink()
        except OSError:
            pass
        raise
    brief = task_service.task_brief(task)
    brief["created"] = True
    return brief


@_tool(
    "wait_for_task",
    "等待跑批任务结束（completed/error/stopped/interrupted）或超时，返回任务当前状态概览。",
    {
        "task_id": {"type": "string", "description": "任务 ID"},
        "timeout_seconds": {"type": "integer", "description": "最多等待秒数，默认 60，最大 600"},
    },
    ["task_id"],
)
async def tool_wait_for_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    tid = str(task["id"])
    timeout = _clamp_int(args.get("timeout_seconds"), 60, 1, 600)
    terminal = {"completed", "error", "stopped", "interrupted"}
    deadline = time.monotonic() + timeout
    while True:
        current = storage.read_task(tid) or task
        if current.get("status") in terminal or time.monotonic() >= deadline:
            break
        await asyncio.sleep(1.0)
    current = storage.read_task(tid) or current
    brief = task_service.task_brief(current)
    brief["finished"] = current.get("status") in terminal
    return brief


def _active_runner(task: dict[str, Any]) -> batch.Runner:
    tid = str(task["id"])
    runner = batch.RUNNERS.get(tid)
    if runner is None or (runner.task is not None and runner.task.done()):
        raise AgentError("任务当前不在运行")
    return runner


@_tool("pause_task", "暂停正在运行的跑批任务。", {"task_id": {"type": "string"}}, ["task_id"])
async def tool_pause_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    runner = _active_runner(task)
    if task.get("status") not in {"pending", "processing"}:
        raise AgentError("任务当前不在运行")
    runner.pause_event.set()
    task["status"] = "paused"
    task["is_paused"] = True
    storage.write_task(task)
    return {"ok": True, "task": task_service.task_brief(task)}


@_tool("resume_task", "继续已暂停的跑批任务。", {"task_id": {"type": "string"}}, ["task_id"])
async def tool_resume_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    runner = _active_runner(task)
    if task.get("status") != "paused":
        raise AgentError("任务当前不在暂停状态")
    runner.pause_event.clear()
    task["status"] = "processing"
    task["is_paused"] = False
    storage.write_task(task)
    return {"ok": True, "task": task_service.task_brief(task)}


@_tool("stop_task", "停止正在运行的跑批任务（已完成的记录会保存）。", {"task_id": {"type": "string"}}, ["task_id"])
async def tool_stop_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    runner = _active_runner(task)
    if task.get("status") not in {"pending", "processing", "paused"}:
        raise AgentError("任务当前不在运行")
    runner.stop_event.set()
    runner.pause_event.clear()
    task["status"] = "stopped"
    task["is_paused"] = False
    task["error"] = task.get("error") or "正在停止并保存已完成部分…"
    storage.write_task(task)
    return {"ok": True, "task": task_service.task_brief(task)}


@_tool("delete_task", "删除跑批任务及其结果文件（不可恢复，请先确认用户意图）。", {"task_id": {"type": "string"}}, ["task_id"])
async def tool_delete_task(ctx: TurnContext, args: dict[str, Any]) -> Any:
    task = _must_task(args.get("task_id"))
    tid = str(task["id"])
    if tid in batch.RUNNERS:
        await batch.stop_task(tid, wait_seconds=1.0)
        task = storage.read_task(tid) or task
    paths = [
        storage.task_path(tid),
        storage.task_jsonl_path(tid),
        storage.task_log_path(tid),
        storage.TASKS_DIR / f"{tid}_source{task.get('source_suffix', '')}",
    ]
    output = task.get("output_file")
    if output:
        paths.append(storage.RESULTS_DIR / Path(str(output)).name)
    paths.extend(storage.TASKS_DIR.glob(f"{tid}.jsonl.sort*"))
    paths.extend(storage.TASKS_DIR.glob(f"{tid}.jsonl.sorted.tmp"))
    for path in paths:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
    return {"ok": True, "deleted": tid}


# ── 模板相关 ──────────────────────────────────────────────────────────

def _template_brief(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "model": item.get("model"),
        "second_model": item.get("second_model"),
        "dual_model_enabled": bool(item.get("dual_model_enabled")),
        "expected_fields": item.get("expected_fields") or [],
        "prompt_preview": str(item.get("prompt") or "")[:200],
        "prompt_length": len(str(item.get("prompt") or "")),
        "updated_at": item.get("updated_at"),
    }


@_tool("list_templates", "列出所有质检模板（ID、名称、模型、双模型开关、期望字段、提示词摘要）。", {})
async def tool_list_templates(ctx: TurnContext, args: dict[str, Any]) -> Any:
    items = storage.list_templates()
    return {"total": len(items), "templates": [_template_brief(item) for item in items]}


@_tool("get_template", "获取单个质检模板的完整内容（含提示词和全部运行参数）。", {"template_id": {"type": "string"}}, ["template_id"])
async def tool_get_template(ctx: TurnContext, args: dict[str, Any]) -> Any:
    tid = _text(args.get("template_id"), 64)
    if not re.fullmatch(r"[0-9a-f]{32}", tid):
        raise AgentError("模板 ID 格式不正确")
    item = storage.read_template(tid)
    if item is None:
        raise AgentError(f"模板不存在：{tid}")
    payload = {k: v for k, v in item.items() if k != "api_key"}
    payload["has_api_key"] = bool(item.get("api_key"))
    return {"template": payload}


@_tool(
    "save_template",
    "新建或更新质检模板（不传 template_id 则新建）。未提供的字段沿用当前设置。",
    {
        "template_id": {"type": "string", "description": "要更新的模板 ID（可选）"},
        "name": {"type": "string", "description": "模板名称"},
        "prompt": {"type": "string", "description": "质检提示词"},
        "expected_fields": {"type": "array", "items": {"type": "string"}, "description": "期望输出字段"},
        "model": {"type": "string"},
        "second_model": {"type": "string"},
        "dual_model_enabled": {"type": "boolean"},
        "concurrency": {"type": "integer"},
        "temperature": {"type": "number"},
    },
    ["name"],
)
async def tool_save_template(ctx: TurnContext, args: dict[str, Any]) -> Any:
    saved = storage.read_settings()
    tid = _text(args.get("template_id"), 64)
    existing: Optional[dict[str, Any]] = None
    if tid:
        if not re.fullmatch(r"[0-9a-f]{32}", tid):
            raise AgentError("模板 ID 格式不正确")
        existing = storage.read_template(tid)
        if existing is None:
            raise AgentError(f"模板不存在：{tid}")
    merged: dict[str, Any] = dict(existing or {})
    for key in task_service.CONFIG_KEYS + ("prompt", "expected_fields"):
        if key in args and args[key] is not None:
            merged[key] = args[key]
    name = _text(args.get("name"), 120) or _text((existing or {}).get("name"), 120)
    if not name:
        raise AgentError("请填写模板名称")
    merged["name"] = name
    config = task_service.normalize_config(merged, saved, require_prompt=False)
    now = storage.now_iso()
    template = {
        **(existing or {}),
        "id": (existing or {}).get("id") or storage.new_id(),
        "name": name,
        **config,
        "created_at": (existing or {}).get("created_at") or now,
        "updated_at": now,
    }
    storage.write_json_atomic(storage.template_path(str(template["id"])), template)
    return {"template": _template_brief(template), "updated": bool(existing)}


@_tool("delete_template", "删除质检模板。", {"template_id": {"type": "string"}}, ["template_id"])
async def tool_delete_template(ctx: TurnContext, args: dict[str, Any]) -> Any:
    tid = _text(args.get("template_id"), 64)
    if not re.fullmatch(r"[0-9a-f]{32}", tid):
        raise AgentError("模板 ID 格式不正确")
    path = storage.template_path(tid)
    if not path.exists():
        raise AgentError("模板不存在")
    path.unlink()
    return {"ok": True, "deleted": tid}


# ── 设置相关 ──────────────────────────────────────────────────────────

def _masked_settings() -> dict[str, Any]:
    settings = storage.read_settings()
    payload = {k: v for k, v in settings.items() if k != "api_key"}
    payload["has_api_key"] = bool(settings.get("api_key"))
    return payload


@_tool("get_settings", "查看当前运行设置（模型、接口地址、参数等，API Key 只显示是否已设置）。", {})
async def tool_get_settings(ctx: TurnContext, args: dict[str, Any]) -> Any:
    return {"settings": _masked_settings()}


@_tool(
    "update_settings",
    "修改运行设置，只需传入要改的字段。影响后续跑批与智能体默认模型，请谨慎修改。",
    {
        "base_url": {"type": "string"},
        "api_key": {"type": "string"},
        "model": {"type": "string"},
        "second_model": {"type": "string"},
        "dual_model_enabled": {"type": "boolean"},
        "agent_model": {"type": "string", "description": "智能体使用的模型（为空则用 model）"},
        "temperature": {"type": "number"},
        "max_tokens": {"type": "integer"},
        "concurrency": {"type": "integer"},
        "retries": {"type": "integer"},
        "timeout": {"type": "integer"},
        "interval": {"type": "number"},
        "response_format_json": {"type": "boolean"},
        "auto_update": {"type": "boolean", "description": "是否自动检查并安装更新（默认开启）"},
    },
)
async def tool_update_settings(ctx: TurnContext, args: dict[str, Any]) -> Any:
    allowed = {"base_url", "api_key", "model", "second_model", "dual_model_enabled", "agent_model",
               "temperature", "max_tokens", "concurrency", "retries", "timeout", "interval",
               "response_format_json", "auto_update"}
    patch = {k: v for k, v in args.items() if k in allowed and v is not None}
    if not patch:
        raise AgentError("没有提供可修改的字段")
    current = storage.read_settings()
    settings = storage.write_settings(task_service.normalize_settings(patch, current))
    if settings.get("auto_update") and not current.get("auto_update"):
        try:
            from . import updater

            updater.trigger_auto_check()
        except Exception:
            pass
    return {"settings": {k: v for k, v in settings.items() if k != "api_key"}, "has_api_key": bool(settings.get("api_key"))}


# ── 表格与文件 ────────────────────────────────────────────────────────

@_tool(
    "read_table",
    "读取本地表格文件（CSV/TSV/XLSX/XLS 等）并返回列名、总行数和前若干行数据。",
    {
        "path": {"type": "string", "description": "文件路径（绝对路径或相对当前会话工作目录）"},
        "sheet": {"type": "string", "description": "Excel 工作表名（可选）"},
        "header_mode": {"type": "string", "description": "表头模式 auto/first/none，默认 auto"},
        "limit": {"type": "integer", "description": "预览行数，默认 10，最大 50"},
    },
    ["path"],
)
async def tool_read_table(ctx: TurnContext, args: dict[str, Any]) -> Any:
    path = _resolve_path(ctx, args.get("path"))
    opts = ParseOptions(
        sheet=_text(args.get("sheet"), 200) or None,
        header_mode=_text(args.get("header_mode"), 20) or "auto",
    )
    parsed = await asyncio.to_thread(parse_file, path, opts, True)
    limit = _clamp_int(args.get("limit"), 10, 1, 50)
    columns = parsed.columns
    preview = []
    for row in parsed.rows[:limit]:
        preview.append({columns[i]: (row[i] if i < len(row) else "") for i in range(len(columns))})
    return {
        "path": str(path),
        "format": parsed.fmt,
        "sheet": parsed.sheet,
        "sheet_names": parsed.sheet_names,
        "columns": columns,
        "total_rows": len(parsed.rows),
        "preview": preview,
        "warnings": parsed.warnings,
    }


@_tool(
    "save_table",
    "在工作目录中生成表格文件（按扩展名写 CSV 或 XLSX），返回文件信息。",
    {
        "file_name": {"type": "string", "description": "文件名，如 data.csv 或 data.xlsx"},
        "columns": {"type": "array", "items": {"type": "string"}, "description": "列名（可选，rows 为对象数组时可省略）"},
        "rows": {"type": "array", "items": {}, "description": "数据行：对象数组或数组的数组"},
    },
    ["file_name", "rows"],
)
async def tool_save_table(ctx: TurnContext, args: dict[str, Any]) -> Any:
    file_name = Path(str(args.get("file_name") or "table.csv")).name
    if not file_name.lower().endswith((".csv", ".xlsx")):
        file_name += ".csv"
    rows = args.get("rows") or []
    if not isinstance(rows, list) or not rows:
        raise AgentError("rows 必须是非空数组")
    columns = [str(c) for c in (args.get("columns") or []) if str(c).strip()]
    if not columns:
        if isinstance(rows[0], dict):
            for row in rows:
                if isinstance(row, dict):
                    for key in row:
                        if str(key) not in columns:
                            columns.append(str(key))
        else:
            width = max((len(r) for r in rows if isinstance(r, (list, tuple))), default=0)
            columns = [f"列{i + 1}" for i in range(width)]
    if not columns:
        raise AgentError("无法推断列名，请提供 columns")
    target = ctx.workspace / file_name
    target.parent.mkdir(parents=True, exist_ok=True)
    if file_name.lower().endswith(".xlsx"):
        import xlsxwriter

        workbook = xlsxwriter.Workbook(str(target))
        sheet = workbook.add_worksheet("数据")
        header_fmt = workbook.add_format({"bold": True, "bg_color": "#ea6a0c", "font_color": "#ffffff"})
        for col, name in enumerate(columns):
            sheet.write(0, col, name, header_fmt)
        for r_idx, row in enumerate(rows, start=1):
            if isinstance(row, dict):
                values = [row.get(col, "") for col in columns]
            elif isinstance(row, (list, tuple)):
                values = list(row)
            else:
                values = [row]
            for c_idx, value in enumerate(values):
                sheet.write(r_idx, c_idx, "" if value is None else str(value))
        workbook.close()
    else:
        _write_rows_csv(target, columns, rows)
    rel = target.relative_to(ctx.workspace).as_posix()
    artifact = {"name": rel, "url": _file_url(ctx.conversation_id, rel), "size": target.stat().st_size}
    return {"file": artifact, "rows": len(rows), "columns": columns, "path": str(target)}


@_tool("list_files", "列出当前会话工作目录中的文件（报告、图片、数据等），返回名称、大小与访问链接。", {})
async def tool_list_files(ctx: TurnContext, args: dict[str, Any]) -> Any:
    return {"files": list_workspace_files(ctx.conversation_id, limit=100)}


@_tool(
    "read_file",
    "读取文本文件内容（最多 12000 字符），适合查看报告、CSV、日志等。",
    {
        "path": {"type": "string", "description": "文件路径（绝对路径或相对当前会话工作目录）"},
        "max_chars": {"type": "integer", "description": "最多读取字符数，默认 8000，最大 12000"},
    },
    ["path"],
)
async def tool_read_file(ctx: TurnContext, args: dict[str, Any]) -> Any:
    path = _resolve_path(ctx, args.get("path"))
    max_chars = _clamp_int(args.get("max_chars"), 8000, 100, 12000)
    raw = path.read_bytes()[: max_chars * 4]
    text = raw.decode("utf-8", errors="ignore")
    return {"path": str(path), "content": text[:max_chars], "truncated": len(text) > max_chars, "size": path.stat().st_size}


@_tool(
    "run_python",
    "在当前会话工作目录执行 Python 代码（独立子进程，默认超时 60 秒，最大 300 秒），返回 stdout、stderr、异常信息和本次生成/修改的文件（artifacts）。环境没有 pandas/numpy/matplotlib，请使用标准库并手写 SVG/HTML，位图可用 PIL。",
    {
        "code": {"type": "string", "description": "要执行的 Python 代码，使用相对路径读写当前工作目录中的文件"},
        "timeout_seconds": {"type": "integer", "description": "超时秒数，默认 60，最大 300"},
    },
    ["code"],
)
async def tool_run_python(ctx: TurnContext, args: dict[str, Any]) -> Any:
    code = str(args.get("code") or "")
    if not code.strip():
        raise AgentError("code 不能为空")
    timeout = _clamp_int(args.get("timeout_seconds"), 60, 1, 300)
    scripts_dir = ctx.workspace / ".scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    index = len(list(scripts_dir.glob("step_*.py"))) + 1
    script = scripts_dir / f"step_{index}.py"
    script.write_text(code, encoding="utf-8")
    started = time.time()
    result = await asyncio.to_thread(code_runner.execute_code, script, ctx.workspace, float(timeout))
    artifacts = []
    for item in list_workspace_files(ctx.conversation_id, limit=200):
        # 只挑出本次执行新增或修改的文件
        try:
            mtime = (ctx.workspace / item["name"]).stat().st_mtime
        except OSError:
            continue
        if mtime >= started - 1.0:
            artifacts.append({"name": item["name"], "size": item["size"], "url": item["url"]})
    result["artifacts"] = artifacts[:30]
    for item in artifacts:
        if not any(a.get("url") == item["url"] for a in ctx.artifacts):
            ctx.artifacts.append(item)
    result["workspace"] = str(ctx.workspace)
    return result


# ── 技能 ──────────────────────────────────────────────────────────────

@_tool("list_skills", "列出已安装的技能包（名称、说明、文件数量与大小）。用户请求与某个技能匹配时，会自动选用对应技能。", {})
async def tool_list_skills(ctx: TurnContext, args: dict[str, Any]) -> Any:
    items = skills.list_skills()
    return {"total": len(items), "skills": items}


@_tool(
    "read_skill",
    "读取指定技能的 SKILL.md：技能说明、执行步骤，以及技能包内全部文件清单（参考文档、脚本等）和技能目录路径。决定使用某个技能前先调用本工具。",
    {"skill": {"type": "string", "description": "技能 ID 或名称"}},
    ["skill"],
)
async def tool_read_skill(ctx: TurnContext, args: dict[str, Any]) -> Any:
    item = skills.read_skill(_text(args.get("skill"), 120))
    if item is None:
        raise AgentError(f"技能不存在：{args.get('skill')}，可先调用 list_skills 查看已安装的技能")
    return {
        "skill": {
            "id": item.get("id"),
            "name": item.get("name"),
            "description": item.get("description"),
            "content": item.get("content"),
            "files": item.get("files") or [],
            "path": item.get("path"),
            "source": item.get("source"),
            "updated_at": item.get("updated_at"),
        }
    }


@_tool(
    "list_skill_files",
    "列出技能包内的全部文件（相对路径与大小），用于了解技能附带哪些参考资料、模板与脚本。",
    {"skill": {"type": "string", "description": "技能 ID 或名称"}},
    ["skill"],
)
async def tool_list_skill_files(ctx: TurnContext, args: dict[str, Any]) -> Any:
    item = skills.read_skill(_text(args.get("skill"), 120))
    if item is None:
        raise AgentError(f"技能不存在：{args.get('skill')}，可先调用 list_skills 查看")
    return {"skill": item.get("id"), "name": item.get("name"), "files": item.get("files") or []}


@_tool(
    "read_skill_file",
    "读取技能包内的文本文件（参考文档、规则、模板、配置、脚本源码等），路径相对于技能根目录，如 references/rules.md。",
    {
        "skill": {"type": "string", "description": "技能 ID 或名称"},
        "path": {"type": "string", "description": "技能包内文件路径（相对技能根目录）"},
        "max_chars": {"type": "integer", "description": "最多读取字符数，默认 12000，最大 60000"},
    },
    ["skill", "path"],
)
async def tool_read_skill_file(ctx: TurnContext, args: dict[str, Any]) -> Any:
    try:
        return skills.read_skill_file(
            _text(args.get("skill"), 120),
            args.get("path"),
            _clamp_int(args.get("max_chars"), 12000, 200, 60000),
        )
    except ValueError as exc:
        raise AgentError(str(exc))


@_tool(
    "run_skill_script",
    "运行技能包内的 Python 脚本（如 scripts/report.py）。脚本以当前会话工作目录为工作目录执行，可通过环境变量 SKILL_DIR 访问技能包内其他文件；脚本生成的文件会作为 artifacts 返回。",
    {
        "skill": {"type": "string", "description": "技能 ID 或名称"},
        "script": {"type": "string", "description": "相对技能根目录的脚本路径，如 scripts/report.py"},
        "timeout_seconds": {"type": "integer", "description": "超时秒数，默认 60，最大 300"},
    },
    ["skill", "script"],
)
async def tool_run_skill_script(ctx: TurnContext, args: dict[str, Any]) -> Any:
    key = _text(args.get("skill"), 120)
    script_rel = _text(args.get("script"), 400) or "scripts/run.py"
    try:
        script_path = skills.skill_file_path(key, script_rel)
        root = skills.skill_root(key)
    except ValueError as exc:
        raise AgentError(str(exc))
    if script_path.suffix.lower() != ".py":
        raise AgentError("目前仅支持运行技能包内的 .py 脚本；其他脚本请读取后自行编写 run_python 代码执行")
    timeout = _clamp_int(args.get("timeout_seconds"), 60, 1, 300)
    started = time.time()
    result = await asyncio.to_thread(
        code_runner.execute_code,
        script_path,
        ctx.workspace,
        float(timeout),
        {"SKILL_DIR": str(root)},
    )
    artifacts = []
    for item in list_workspace_files(ctx.conversation_id, limit=200):
        try:
            mtime = (ctx.workspace / item["name"]).stat().st_mtime
        except OSError:
            continue
        if mtime >= started - 1.0:
            artifacts.append({"name": item["name"], "size": item["size"], "url": item["url"]})
    result["artifacts"] = artifacts[:30]
    for item in artifacts:
        if not any(a.get("url") == item["url"] for a in ctx.artifacts):
            ctx.artifacts.append(item)
    result["skill"] = key
    result["script"] = script_rel
    result["skill_dir"] = str(root)
    return result


@_tool(
    "save_skill",
    "新建或更新一个技能包中的 SKILL.md（不传 skill_id 则新建，传 skill_id 则更新该技能的说明；不会删除包内已有文件）。",
    {
        "skill_id": {"type": "string", "description": "要更新的技能 ID（可选）"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "content": {"type": "string", "description": "SKILL.md 正文（Markdown 执行步骤）"},
    },
    ["name", "content"],
)
async def tool_save_skill(ctx: TurnContext, args: dict[str, Any]) -> Any:
    try:
        item = skills.save_skill(
            _text(args.get("name"), 120),
            _text(args.get("description"), 300),
            str(args.get("content") or ""),
            _text(args.get("skill_id"), 80),
        )
    except ValueError as exc:
        raise AgentError(str(exc))
    return {"skill": {k: item.get(k) for k in ("id", "name", "description", "updated_at")}}


@_tool("delete_skill", "删除技能包（不可恢复；用户明确要求删除某个技能时使用）。", {"skill_id": {"type": "string"}}, ["skill_id"])
async def tool_delete_skill(ctx: TurnContext, args: dict[str, Any]) -> Any:
    ok = skills.delete_skill(_text(args.get("skill_id"), 80))
    if not ok:
        raise AgentError("技能不存在")
    return {"ok": True}


# ── 定时任务 ──────────────────────────────────────────────────────────

@_tool("list_schedules", "列出所有定时任务（执行时间、启用状态、上次执行结果、关联会话）。", {})
async def tool_list_schedules(ctx: TurnContext, args: dict[str, Any]) -> Any:
    items = [schedules.public_schedule(item) for item in schedules.read_schedules()]
    return {"total": len(items), "schedules": items}


@_tool(
    "create_schedule",
    "创建定时任务：到点后智能体自动执行 prompt（可同时指定多个技能，或在 prompt 中用 /技能名 引用）。支持 daily（每日/每周几固定时间）和 interval（每隔 N 分钟）两种模式。",
    {
        "name": {"type": "string", "description": "任务名称"},
        "prompt": {"type": "string", "description": "到点后发送给智能体的指令"},
        "skill": {"type": "string", "description": "指定一个或多个技能 ID 或名称，多个用逗号分隔（可选；也可在 prompt 中用 /技能名 引用；留空则由智能体自动匹配）"},
        "mode": {"type": "string", "description": "daily 或 interval，默认 daily"},
        "daily_time": {"type": "string", "description": "HH:MM，daily 模式必填，默认 09:00"},
        "weekdays": {"type": "array", "items": {"type": "integer"}, "description": "每周几执行（1=周一 … 7=周日），不传表示每天"},
        "interval_minutes": {"type": "integer", "description": "interval 模式的间隔分钟数"},
        "enabled": {"type": "boolean", "description": "是否启用，默认 true"},
    },
    ["name", "prompt"],
)
async def tool_create_schedule(ctx: TurnContext, args: dict[str, Any]) -> Any:
    prompt = _text(args.get("prompt"), 20000)
    if not prompt:
        raise AgentError("请填写 prompt")
    name = _text(args.get("name"), 120) or "定时任务"
    mode = _text(args.get("mode"), 20) or "daily"
    if mode not in {"daily", "interval"}:
        raise AgentError("mode 只能是 daily 或 interval")
    skill = _normalize_skill_list(args.get("skill"), 300)
    now = storage.now_iso()
    item: dict[str, Any] = {
        "id": storage.new_id(),
        "name": name,
        "prompt": prompt,
        "skill": skill,
        "mode": mode,
        "daily_time": _text(args.get("daily_time"), 10) or "09:00",
        "weekdays": schedules.normalize_weekdays(args.get("weekdays")),
        "interval_minutes": _clamp_int(args.get("interval_minutes"), 60, 1, 10080),
        "enabled": bool(args.get("enabled", True)),
        "last_run_at": "",
        "last_status": "",
        "last_error": "",
        "last_conversation_id": "",
        "created_at": now,
        "updated_at": now,
    }
    item["next_run_at"] = schedules.compute_next(item)
    items = schedules.read_schedules()
    items.append(item)
    schedules.write_schedules(items)
    return {"schedule": schedules.public_schedule(item)}


@_tool(
    "update_schedule",
    "修改定时任务：启用/停用、修改名称、prompt、skill、执行时间等（只传要改的字段）。",
    {
        "schedule_id": {"type": "string"},
        "name": {"type": "string"},
        "prompt": {"type": "string"},
        "skill": {"type": "string"},
        "mode": {"type": "string"},
        "daily_time": {"type": "string"},
        "weekdays": {"type": "array", "items": {"type": "integer"}},
        "interval_minutes": {"type": "integer"},
        "enabled": {"type": "boolean"},
    },
    ["schedule_id"],
)
async def tool_update_schedule(ctx: TurnContext, args: dict[str, Any]) -> Any:
    sid = _text(args.get("schedule_id"), 64)
    items = schedules.read_schedules()
    target = next((item for item in items if item.get("id") == sid), None)
    if target is None:
        raise AgentError(f"定时任务不存在：{sid}")
    for key in ("name", "prompt", "mode", "daily_time"):
        if key in args and args[key] not in (None, ""):
            target[key] = _text(args[key], 20000)
    if "skill" in args and args["skill"] is not None:
        target["skill"] = _normalize_skill_list(args["skill"])
    if "weekdays" in args:
        target["weekdays"] = schedules.normalize_weekdays(args.get("weekdays"))
    if "interval_minutes" in args:
        target["interval_minutes"] = _clamp_int(args.get("interval_minutes"), 60, 1, 10080)
    if "enabled" in args:
        target["enabled"] = bool(args["enabled"])
    if target.get("mode") not in {"daily", "interval"}:
        raise AgentError("mode 只能是 daily 或 interval")
    target["updated_at"] = storage.now_iso()
    target["next_run_at"] = schedules.compute_next(target)
    schedules.write_schedules(items)
    return {"schedule": schedules.public_schedule(target)}


@_tool("delete_schedule", "删除定时任务。", {"schedule_id": {"type": "string"}}, ["schedule_id"])
async def tool_delete_schedule(ctx: TurnContext, args: dict[str, Any]) -> Any:
    sid = _text(args.get("schedule_id"), 64)
    items = schedules.read_schedules()
    kept = [item for item in items if item.get("id") != sid]
    if len(kept) == len(items):
        raise AgentError(f"定时任务不存在：{sid}")
    schedules.write_schedules(kept)
    return {"ok": True, "deleted": sid}


# ══════════════════════════════════════════════════════════════════════
# 工具调用入口
# ══════════════════════════════════════════════════════════════════════

def tool_schema_map() -> dict[str, dict[str, Any]]:
    return {item["function"]["name"]: item for item in TOOL_SCHEMAS}


async def execute_tool(name: str, args: dict[str, Any], ctx: TurnContext) -> Any:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise AgentError(f"未知工具：{name}")
    result = handler(ctx, args if isinstance(args, dict) else {})
    if inspect.isawaitable(result):
        result = await result
    return result


def mcp_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": item["function"]["name"],
            "description": item["function"]["description"],
            "inputSchema": item["function"]["parameters"],
        }
        for item in TOOL_SCHEMAS
    ]


# ══════════════════════════════════════════════════════════════════════
# 智能体循环
# ══════════════════════════════════════════════════════════════════════

def _llm_config() -> dict[str, Any]:
    settings = storage.read_settings()
    api_key = batch.normalize_api_key(str(settings.get("api_key") or ""))
    if not api_key:
        raise AgentError("请先在“设置”中填写 API Key，AI 智能体才能调用模型")
    model = str(settings.get("agent_model") or settings.get("model") or "").strip()
    if not model:
        raise AgentError("请先在“设置”中填写模型名称（或智能体模型）")
    base_url = batch.normalize_base_url(str(settings.get("base_url") or ""))
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "timeout": max(60.0, float(settings.get("timeout") or 120)),
        "max_tokens": settings.get("max_tokens"),
        "temperature": 0.3,
    }


def _make_client(cfg: dict[str, Any]) -> tuple[AsyncOpenAI, httpx.AsyncClient]:
    timeout = httpx.Timeout(connect=15.0, read=cfg["timeout"], write=60.0, pool=15.0)
    http_client = httpx.AsyncClient(timeout=timeout, follow_redirects=True)
    client = AsyncOpenAI(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        timeout=timeout,
        max_retries=0,
        http_client=http_client,
    )
    return client, http_client


def _content_text(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p).strip()
    return ""


def _agent_log(cid: str, message: str) -> None:
    """写入当前会话专属日志；日志失败不影响正常对话。"""
    try:
        storage.append_agent_log(cid, message)
    except Exception:
        pass


def _friendly_llm_error(exc: Exception) -> str:
    """把模型服务的常见英文报错翻译成可操作的中文提示。"""
    message = str(exc) or exc.__class__.__name__
    lower = message.lower()
    if "no_healthy_account" in lower or "all accounts are temporarily unavailable" in lower:
        return (
            "模型服务暂时没有可用账号（no_healthy_account，HTTP 503）。"
            "请在“设置”中检查模型名称（例如改用网关 /models 列表中的模型）或稍后重试。原始错误：" + message[:300]
        )
    if "no such model" in lower or "model_not_found" in lower or "does not exist" in lower and "model" in lower:
        return "模型不存在或名称无效。请在“设置”中从模型列表重新选择。原始错误：" + message[:300]
    if "401" in message or "invalid api key" in lower or "incorrect api key" in lower:
        return "API Key 无效或未授权，请在“设置”中检查接口地址与 API Key。原始错误：" + message[:300]
    return message


def _parse_tool_args(raw_text: str) -> tuple[dict[str, Any], str]:
    """解析工具参数；兼容模型把 Windows 路径写成单反斜杠导致的非法 JSON。"""
    try:
        loaded = json.loads(raw_text)
    except Exception as exc:
        repaired = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", raw_text)
        try:
            loaded = json.loads(repaired)
        except Exception:
            return {}, f"参数不是合法 JSON：{exc}"
    if isinstance(loaded, dict):
        return loaded, ""
    return {}, "参数必须是 JSON 对象"


def _system_prompt(
    conv: dict[str, Any],
    skill_items: list[dict[str, Any]],
    cid: str,
    attachments: Optional[list[dict[str, Any]]] = None,
) -> str:
    now = _dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    ws = workspace_dir(cid)
    lines = [
        "你是 Quick小A 内置的 AI 智能体，运行在用户的电脑上，帮助用户完成对话质检相关的一切工作。",
        f"当前时间：{now}",
        f"当前会话工作目录：{ws}",
        "你可以通过工具完成这些工作：",
        "1. 管理跑批任务：查询任务、创建并启动跑批（支持单模型/双模型、套用模板、直接传入表格数据）、等待任务、暂停/继续/停止/删除、读取结果与失败明细。",
        "2. 管理质检模板、运行设置、表格文件；读取任意本地表格并预览。",
        "3. 用 run_python 编写并执行 Python 代码，在工作目录生成报告（HTML/Markdown）、数据文件与可视化图片；环境没有 pandas/numpy/matplotlib，请用标准库统计并手写 SVG/HTML，位图可用 PIL。",
        "4. 管理用户自己安装的技能包与定时任务（包括通过对话创建、修改、取消定时任务）；通过 MCP 工具调用本程序全部能力。",
        "",
        "已安装技能（用户自行导入的技能包；系统不内置任何技能）：",
        skills.skill_prompt_summary(),
        "",
        "规则：",
        "- 涉及真实数据时先调用工具，不要编造任务 ID、文件名或统计数字。",
        "- 用户可通过对话输入框的上传按钮、拖拽文件、Ctrl+V 粘贴文件或粘贴表格内容来添加附件；附件路径会自动出现在下方“本轮用户上传的附件”中，不要再向用户索要本地文件路径。",
        "- 用户可在消息中通过 /技能名 同时引用多个技能（例如“/质检日报 /风险分析 汇总今日结果”）；被引用的技能正文会完整附在下方，必须按全部引用技能的步骤协作执行，不要只挑其中一个；若多个技能都产出文件，在回复中分别给出链接。",
        "- 用户没有用 / 引用技能时，可先调用 list_skills 查看，再按名称/描述主动匹配一个或多个技能并调用 read_skill；需要参考文档、模板或脚本时调用 list_skill_files / read_skill_file。",
        "- 需要运行技能自带脚本时使用 run_skill_script（可通过环境变量 SKILL_DIR 访问技能包内其他文件）；没有匹配技能时直接使用通用工具完成。",
        "- 用户要求设置/修改/取消定时任务时，直接调用 create_schedule / update_schedule / delete_schedule / list_schedules 工具完成，并在执行后向用户确认结果。",
        "- run_python 或 run_skill_script 生成的文件会出现在返回的 artifacts 中；回复时用 Markdown 链接给出访问地址，例如 [report.html](/api/agent/files/" + cid + "/report.html)。",
        "- 删除任务、删除技能、修改设置等破坏性操作只在用户明确要求时执行。",
        "- 最终回复使用简体中文和 Markdown，结论先行、简洁清晰。",
    ]
    if skill_items:
        lines += ["", "本条消息用户引用的技能（全部均需执行；可结合工具与代码完成）："]
        for idx, item in enumerate(skill_items, 1):
            body = str(item.get("content") or "")
            if len(body) > 12000:
                body = body[:12000] + "\n…（SKILL.md 过长，请用 read_skill_file 分段读取）"
            file_list = "、".join(str(f.get("path")) for f in (item.get("files") or [])[:30]) or "无"
            lines += [
                f"【技能 {idx}】《{item.get('name')}》（id: {item.get('id')}，目录：{item.get('path')}）",
                "SKILL.md：",
                body,
                f"包内文件：{file_list}",
                "",
            ]
    if attachments:
        lines += ["", "本轮用户上传的附件（已保存在会话工作目录；发起跑批时可直接把“相对路径”或“完整路径”传给 create_batch_task 的 file_path，或把文件名传给 attachment）："]
        for item in attachments:
            rel = str(item.get("path") or "")
            name = str(item.get("name") or rel)
            full = ws / rel if rel and not Path(rel).is_absolute() else Path(rel)
            lines.append(f"- {name} | 相对路径：{rel} | 完整路径：{full} | 大小：{int(item.get('size') or 0)} 字节")
    else:
        lines += ["", "本轮用户上传的附件：无（如需跑批自有表格，等待用户上传或粘贴文件后再调用 create_batch_task）。"]
    return "\n".join(lines)


def _history_chars(messages: list[dict[str, Any]]) -> int:
    return sum(len(str(m.get("content") or "")) for m in messages)


def _api_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """发给模型前清理内部字段（_nudge 等下划线开头的键不能进 API 请求体）。"""
    return [{k: v for k, v in m.items() if not str(k).startswith("_")} for m in history]


async def _summarize_dropped(client: Any, cfg: dict[str, Any], cid: str, dropped: list[dict[str, Any]], prev_summary: str = "") -> str:
    """把被裁掉的旧对话压成一份滚动摘要（与已有摘要合并）；失败返回空串，由调用方保持原样。"""
    lines: list[str] = []
    for m in dropped:
        role = m.get("role")
        text = str(m.get("content") or "").strip()
        if role not in ("user", "assistant") or not text:
            continue
        lines.append(("用户：" if role == "user" else "助手：") + text[:800])
    if not lines:
        return ""
    body = "\n".join(lines)[-24000:]
    sys_prompt = (
        "你是对话摘要器。把下面的多轮对话压缩成一份 600 字以内的摘要，必须保留："
        "用户的目标与偏好、已执行的操作及结果（含关键数字）、重要决定、未完成事项。"
        "只输出摘要正文，不要评论。"
    )
    if prev_summary:
        sys_prompt += "\n\n已有摘要（请把新对话合并进摘要，不要丢掉已有摘要里的关键信息）：\n" + prev_summary[:2000]
    try:
        completion = await asyncio.wait_for(
            client.chat.completions.create(
                model=cfg["model"],
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": "需要压缩的对话记录：\n" + body},
                ],
                temperature=0.2,
                max_tokens=1200,
            ),
            timeout=cfg["timeout"],
        )
        if not getattr(completion, "choices", None):
            return ""
        text = _content_text(completion.choices[0].message)
        return text[:4000]
    except Exception as exc:  # 摘要失败不影响主流程
        _agent_log(cid, f"历史摘要失败（不影响对话）：{str(exc)[:200]}")
        return ""


async def _compact_history(
    client: Any, cfg: dict[str, Any], cid: str, conv: dict[str, Any], history: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """自动上下文压缩：历史超过预算时，把较早的轮次交给模型压成滚动摘要（存 conv['summary']），
    只保留最近若干条原文，避免长对话「失忆」（参考 LangChain ConversationSummaryBufferMemory）。"""
    if len(history) <= HISTORY_MAX_MESSAGES and _history_chars(history) <= HISTORY_MAX_CHARS:
        return history
    messages = list(history)
    cut = 0
    while len(messages) - cut > HISTORY_MAX_MESSAGES or _history_chars(messages[cut:]) > HISTORY_MAX_CHARS:
        nxt = None
        for idx in range(cut + 1, len(messages)):
            if messages[idx].get("role") == "user":
                nxt = idx
                break
        if nxt is None or len(messages) - nxt < 4:
            break
        cut = nxt
    if cut <= 0:
        return history
    dropped = messages[:cut]
    summary = await _summarize_dropped(client, cfg, cid, dropped, str(conv.get("summary") or ""))
    if not summary:
        return history  # 摘要失败：保留完整历史，交给 _trim_history 兜底
    conv["summary"] = summary
    try:
        write_conversation(conv)
    except Exception:
        pass
    _agent_log(cid, f"历史过长：已把最早的 {cut} 条对话压缩成摘要（{len(summary)} 字），后续请求以摘要开头")
    return messages[cut:]


def _trim_history(history: list[dict[str, Any]], budget: int = HISTORY_MAX_CHARS, max_messages: int = HISTORY_MAX_MESSAGES) -> list[dict[str, Any]]:
    if len(history) <= max_messages and sum(len(str(m.get("content") or "")) for m in history) <= budget:
        return list(history)
    messages = list(history)
    while len(messages) > 4:
        total = sum(len(str(m.get("content") or "")) for m in messages)
        if len(messages) <= max_messages and total <= budget:
            break
        cut = None
        for idx in range(1, len(messages)):
            if messages[idx].get("role") == "user":
                cut = idx
                break
        if cut is None:
            break
        messages = messages[cut:]
    return messages


def _tool_result_summary(name: str, result: Any, ok: bool) -> str:
    if not ok:
        if isinstance(result, dict):
            message = str(result.get("error") or result.get("message") or "").strip()
            if message:
                return f"失败：{message[:240]}"
        return f"失败：{str(result)[:200]}" if isinstance(result, str) else "失败"
    if isinstance(result, dict):
        for key in ("message", "summary", "path", "file_path"):
            if isinstance(result.get(key), str) and result.get(key):
                return result[key][:180]
        if isinstance(result.get("artifacts"), list) and result["artifacts"]:
            names = [str(a.get("name")) for a in result["artifacts"][:4]]
            return "生成文件：" + "、".join(names)
        if isinstance(result.get("files"), list):
            return f"文件 {len(result['files'])} 个"
        for key in ("total", "count", "ok", "rows"):
            if key in result and isinstance(result[key], (int, float, bool)):
                return f"{key}={result[key]}"
        if isinstance(result.get("tasks"), list):
            return f"任务 {len(result['tasks'])} 个"
        if isinstance(result.get("skills"), list):
            return f"技能 {len(result['skills'])} 个"
        if isinstance(result.get("schedules"), list):
            return f"定时任务 {len(result['schedules'])} 个"
        if isinstance(result.get("templates"), list):
            return f"模板 {len(result['templates'])} 个"
    if isinstance(result, list):
        return f"共 {len(result)} 项"
    return "完成"


def _normalize_attachments(raw: Any, cid: str) -> list[dict[str, Any]]:
    """规范化本轮附件元数据，并确认文件确实位于当前会话工作目录内。"""
    items = raw if isinstance(raw, list) else []
    ws = workspace_dir(cid).resolve()
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "").strip().lstrip("/\\")
        if not rel:
            continue
        target = (ws / rel).resolve()
        try:
            target.relative_to(ws)
        except ValueError:
            raise AgentError("附件路径无效")
        if not target.is_file():
            raise AgentError(f"附件不存在：{item.get('name') or rel}")
        result.append({
            "name": str(item.get("name") or target.name),
            "path": rel.replace("\\", "/"),
            "size": int(item.get("size") or target.stat().st_size),
            "tabular": bool(item.get("tabular")),
            "url": str(item.get("url") or _file_url(cid, rel.replace("\\", "/"))),
        })
    return result


def _append_user_turn(
    conv: dict[str, Any],
    content: str,
    skill_refs: list[str],
    attachments: Optional[list[dict[str, Any]]] = None,
) -> None:
    now = storage.now_iso()
    title = re.sub(r"\s+", " ", content).strip()
    if not conv.get("messages") and conv.get("title") in ("", "新对话") and title:
        conv["title"] = title[:40]
    refs = [str(s) for s in skill_refs if s]
    atts = [dict(a) for a in (attachments or [])]
    conv["messages"].append({
        "id": storage.new_id(), "role": "user", "content": content,
        "ts": now, "skill": refs[0] if refs else "", "skills": refs,
        "attachments": atts,
    })
    history_content = content
    if atts:
        ws = workspace_dir(str(conv["id"]))
        lines = [f"[已上传附件：{a['name']}，相对路径：{a['path']}，完整路径：{ws / a['path']}]" for a in atts]
        history_content = (content + "\n" + "\n".join(lines)).strip()
    conv["history"].append({"role": "user", "content": history_content})
    if refs:
        conv["skills"] = refs
        conv["skill"] = ",".join(refs)
    conv["messages"].append({
        "id": storage.new_id(),
        "role": "assistant",
        "content": "",
        "ts": now,
        "status": "running",
        "steps": [],
        "artifacts": [],
        "error": "",
    })


def start_turn(
    cid: str,
    content: str,
    skill: str = "",
    attachments: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """同步写入用户消息并启动后台任务。"""
    conv = read_conversation(cid)
    if conv is None:
        raise AgentError("会话不存在或已删除")
    if is_running(cid):
        raise AgentError("当前会话仍在运行，请等待完成或先停止")
    atts = _normalize_attachments(attachments, cid)
    content = str(content or "").strip()
    if not content:
        content = "请处理我上传的附件：" + "、".join(a["name"] for a in atts) if atts else ""
    if not content:
        raise AgentError("请输入内容")
    try:
        _llm_config()  # 提前校验密钥与模型
    except Exception as exc:
        _agent_log(cid, f"发起失败：{_friendly_llm_error(exc)[:500]}")
        raise
    skill_refs = parse_skill_refs(content, skill)
    _append_user_turn(conv, content, skill_refs, atts)
    write_conversation(conv)
    _agent_log(
        cid,
        "用户消息：" + content.replace("\n", " ")[:800]
        + ("｜附件：" + "、".join(a["path"] for a in atts) if atts else "")
        + ("｜技能：" + "、".join(skill_refs) if skill_refs else ""),
    )
    task = asyncio.create_task(_run_turn(cid, content, skill_refs, atts))
    RUNNING[cid] = task
    conv = read_conversation(cid) or conv
    return conversation_public(conv)


async def run_turn_sync(cid: str, content: str, skill: str = "") -> dict[str, Any]:
    start_turn(cid, content, skill)
    task = RUNNING.get(cid)
    if task is not None:
        try:
            await task
        except Exception:
            pass
    conv = read_conversation(cid)
    last = (conv or {}).get("messages", [{}])[-1] if conv else {}
    ok = last.get("status") != "error"
    return {
        "conversation_id": cid,
        "ok": ok,
        "error": str(last.get("error") or ""),
        "content": str(last.get("content") or ""),
    }


async def _run_turn(
    cid: str,
    content: str,
    skill_refs: list[str],
    attachments: Optional[list[dict[str, Any]]] = None,
) -> None:
    conv = read_conversation(cid)
    if conv is None:
        RUNNING.pop(cid, None)
        return
    assistant_msg: Optional[dict[str, Any]] = None
    for msg in reversed(conv["messages"]):
        if msg.get("role") == "assistant" and msg.get("status") == "running":
            assistant_msg = msg
            break
    if assistant_msg is None:
        assistant_msg = {
            "id": storage.new_id(), "role": "assistant", "content": "", "ts": storage.now_iso(),
            "status": "running", "steps": [], "artifacts": [], "error": "",
        }
        conv["messages"].append(assistant_msg)
    history: list[dict[str, Any]] = conv.get("history") or []
    snapshot_len = max(0, len(history) - 1)  # 去掉本轮刚追加的 user 消息后作为回滚点
    ctx = TurnContext(
        conversation_id=cid,
        workspace=workspace_dir(cid),
        attachments=list(attachments or []),
    )

    skill_items = []
    for sid in skill_refs:
        item = skills.read_skill(sid)
        if item:
            skill_items.append(item)
    # 引用过的技能已被删除时不再报错，退回自动匹配已安装技能
    if skill_refs and len(skill_items) < len(skill_refs):
        conv["skills"] = [str(item["id"]) for item in skill_items]
        conv["skill"] = ",".join(conv["skills"])
        write_conversation(conv)

    client: Optional[AsyncOpenAI] = None
    http_client: Optional[httpx.AsyncClient] = None
    use_tools = True
    final_text = ""
    tool_calls_total = 0
    abort_reason = ""
    last_tool_note = ""
    started_at = time.monotonic()
    try:
        cfg = _llm_config()
        _agent_log(
            cid,
            f"开始执行回合：模型={cfg['model']}，接口={cfg['base_url']}，"
            f"附件={len(attachments or [])} 个，引用技能={len(skill_refs)} 个",
        )
        client, http_client = _make_client(cfg)
        system_prompt = _system_prompt(conv, skill_items, cid, list(attachments or []))
        repeat_sig = ""
        repeat_count = 0
        empty_retries = 0
        turn_max_tokens: Optional[int] = None  # 截断重试时逐次翻倍，只影响本回合
        for step_index in range(MAX_STEPS + MAX_EMPTY_RETRIES):
            step_no = step_index + 1
            history = await _compact_history(client, cfg, cid, conv, history)
            req_system = system_prompt
            if conv.get("summary"):
                req_system += (
                    "\n\n【此前对话摘要｜系统自动压缩】以下摘要把更早的对话浓缩成了关键信息"
                    "（用户目标 / 已完成操作及结果 / 重要数字与决定 / 未完成事项），细节以摘要为准：\n"
                    + str(conv.get("summary") or "")
                    + "\n【摘要结束，以下是摘要之后未压缩的对话】"
                )
            messages = [{"role": "system", "content": req_system}] + _api_history(_trim_history(history))
            kwargs: dict[str, Any] = {
                "model": cfg["model"],
                "messages": messages,
                "temperature": cfg.get("temperature", 0.3),
            }
            eff_max_tokens = turn_max_tokens if turn_max_tokens else (int(cfg["max_tokens"]) if cfg.get("max_tokens") else None)
            if eff_max_tokens:
                kwargs["max_tokens"] = int(eff_max_tokens)
            if use_tools:
                kwargs["tools"] = TOOL_SCHEMAS
                kwargs["tool_choice"] = "auto"
            _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：请求模型（历史消息 {len(messages)} 条，工具调用{'开启' if use_tools else '关闭'}，max_tokens={eff_max_tokens or '默认'}）")
            try:
                completion = await asyncio.wait_for(client.chat.completions.create(**kwargs), timeout=cfg["timeout"] * 2)
            except Exception as exc:
                text = str(exc).lower()
                if use_tools and ("tool" in text or "function" in text) and getattr(exc, "status_code", None) in (400, 422, 404, None):
                    use_tools = False
                    _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：模型或接口不支持工具调用，关闭 tools 后重试：{str(exc)[:300]}")
                    continue
                raise
            if not getattr(completion, "choices", None):
                raise AgentError("模型未返回 choices")
            message = completion.choices[0].message
            finish_reason = str(getattr(completion.choices[0], "finish_reason", "") or "")
            raw_tool_calls = getattr(message, "tool_calls", None) or []
            text = _content_text(message)
            if not raw_tool_calls:
                # 空回复 / 被 max_tokens 截断（推理模型常把 token 花在思考上、正文为空）：
                # 不能直接当成「模型没有返回内容」结束——截断时翻倍 max_tokens 并追问一次，要求直接给文字答复
                if (not text.strip() or finish_reason == "length") and empty_retries < MAX_EMPTY_RETRIES:
                    empty_retries += 1
                    if finish_reason == "length":
                        base = int(turn_max_tokens or eff_max_tokens or 1600)
                        turn_max_tokens = min(MAX_OUTPUT_TOKENS, max(4096, base * 2))
                        nudge = "你上一次回复被长度上限截断了。请跳过分析过程，直接输出最终文字回答（简洁总结结果即可），不要再调用工具。"
                        _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：回复被截断（finish_reason=length），max_tokens 提升到 {turn_max_tokens} 后重试（第 {empty_retries}/{MAX_EMPTY_RETRIES} 次）")
                    else:
                        nudge = "你上一次回复没有输出任何文字。请现在直接用简体中文给出最终文字回答（总结结果 / 回答问题），不要再调用工具。"
                        _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：模型返回空回复，追问一次（第 {empty_retries}/{MAX_EMPTY_RETRIES} 次）")
                    history.append({"role": "user", "content": nudge, "_nudge": True})
                    continue
                final_text = text or "（模型没有返回内容）"
                history.append({"role": "assistant", "content": final_text})
                _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：模型返回最终回复（{len(final_text)} 字）")
                break
            calls: list[dict[str, Any]] = []
            for call in raw_tool_calls:
                fn = getattr(call, "function", None)
                fn_name = getattr(fn, "name", None) or (fn.get("name") if isinstance(fn, dict) else "")
                fn_args = getattr(fn, "arguments", None) or (fn.get("arguments") if isinstance(fn, dict) else "")
                call_id = getattr(call, "id", None) or storage.new_id()
                calls.append({"id": call_id, "name": fn_name, "arguments": fn_args})
            _agent_log(cid, f"第 {step_no}/{MAX_STEPS} 步：模型请求工具 {', '.join(str(c['name']) for c in calls)}")
            history.append({
                "role": "assistant",
                "content": text,
                "tool_calls": [
                    {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"] if isinstance(call["arguments"], str) else json.dumps(call["arguments"], ensure_ascii=False)}}
                    for call in calls
                ],
            })
            for call in calls:
                if tool_calls_total >= MAX_TOOL_CALLS_PER_TURN:
                    raise AgentError("本轮工具调用次数过多，已停止。请把任务拆小后重试。")
                tool_calls_total += 1
                raw_args = call["arguments"]
                args: dict[str, Any] = {}
                parse_error = ""
                if isinstance(raw_args, dict):
                    args = raw_args
                else:
                    raw_text = str(raw_args or "").strip()
                    if raw_text:
                        args, parse_error = _parse_tool_args(raw_text)
                try:
                    sig = call["name"] + "|" + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
                except Exception:
                    sig = call["name"] + "|" + str(raw_args)
                if sig == repeat_sig:
                    repeat_count += 1
                else:
                    repeat_sig, repeat_count = sig, 1
                started = time.monotonic()
                ok = True
                error = ""
                result: Any = {}
                try:
                    if parse_error:
                        raise AgentError(parse_error)
                    result = await execute_tool(call["name"], args, ctx)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    ok = False
                    error = str(exc)[:500]
                    result = {"error": error}
                duration_ms = int((time.monotonic() - started) * 1000)
                summary_text = _tool_result_summary(call["name"], result, ok)
                args_preview = json.dumps(args, ensure_ascii=False, default=str) if ok else str(raw_args)[:500]
                if ok:
                    _agent_log(cid, f"  工具 {call['name']} 成功（{duration_ms}ms）：{summary_text[:300]}")
                else:
                    _agent_log(cid, f"  工具 {call['name']} 失败（{duration_ms}ms）：{error[:500]}｜参数：{str(raw_args)[:300]}")
                last_tool_note = f"{call['name']}（{'成功' if ok else '失败'}：{summary_text if ok else error[:120]}）"
                result_text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
                if len(result_text) > MAX_TOOL_RESULT_CHARS:
                    result_text = result_text[:MAX_TOOL_RESULT_CHARS] + "…（结果过长已截断）"
                if repeat_count >= 2:
                    hint = (
                        f"[系统提示] 工具 {call['name']} 以完全相同参数已连续调用 {repeat_count} 次"
                        + ("且失败" if not ok else "")
                        + "。不要再次重复相同调用：请修改参数、换用其他工具，或直接向用户说明失败原因与需要补充的信息。"
                    )
                    result_text += "\n\n" + hint
                history.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "name": call["name"],
                    "content": result_text,
                })
                if isinstance(result, dict) and isinstance(result.get("artifacts"), list):
                    for item in result["artifacts"]:
                        if isinstance(item, dict) and item.get("url") and not any(a.get("url") == item.get("url") for a in assistant_msg["artifacts"]):
                            assistant_msg["artifacts"].append({"name": item.get("name"), "size": item.get("size"), "url": item.get("url")})
                elif isinstance(result, dict) and isinstance(result.get("file"), dict) and result["file"].get("url"):
                    item = result["file"]
                    if not any(a.get("url") == item.get("url") for a in assistant_msg["artifacts"]):
                        assistant_msg["artifacts"].append({"name": item.get("name"), "size": item.get("size"), "url": item.get("url")})
                assistant_msg["steps"].append({
                    "id": call["id"],
                    "name": call["name"],
                    "arguments": args_preview[:800],
                    "ok": ok,
                    "summary": summary_text,
                    "duration_ms": duration_ms,
                    "ts": storage.now_iso(),
                })
                write_conversation(conv)
                if repeat_count >= 3:
                    abort_reason = f"检测到工具 {call['name']} 连续 {repeat_count} 次以相同参数重复调用，已提前停止重试"
                    _agent_log(cid, f"  {abort_reason}")
                    break
            if abort_reason:
                break
        else:
            final_text = "已达到最大步骤数（%d 步），任务可能还没有完成。可以让我继续，或把任务拆小一些。" % MAX_STEPS
            history.append({"role": "assistant", "content": final_text})
            _agent_log(cid, f"达到最大步骤数（{MAX_STEPS} 步）仍未完成；最近工具：{last_tool_note or '无'}")

        if abort_reason and not final_text:
            final_text = f"已提前停止：{abort_reason}。请根据日志中的工具报错调整后重试，或把任务拆小一些。"
            history.append({"role": "assistant", "content": final_text})

        assistant_msg["content"] = final_text
        assistant_msg["status"] = "done"
        assistant_msg["error"] = ""
        conv["history"] = _trim_history([m for m in history if not m.get("_nudge")])
        write_conversation(conv)
        _agent_log(cid, f"本轮完成：用时 {time.monotonic() - started_at:.1f}s，工具调用 {tool_calls_total} 次")
    except asyncio.CancelledError:
        assistant_msg["status"] = "error"
        assistant_msg["error"] = "已手动停止"
        assistant_msg["content"] = assistant_msg.get("content") or "（已停止执行）"
        conv["history"] = history[:snapshot_len] + [{"role": "user", "content": content}]
        write_conversation(conv)
        _agent_log(cid, f"本轮被用户手动停止（已执行 {tool_calls_total} 次工具调用）")
    except Exception as exc:
        message_text = _friendly_llm_error(exc)
        assistant_msg["status"] = "error"
        assistant_msg["error"] = message_text[:800]
        assistant_msg["content"] = assistant_msg.get("content") or f"执行失败：{message_text[:600]}"
        conv["history"] = history[:snapshot_len] + [{"role": "user", "content": content}]
        write_conversation(conv)
        _agent_log(cid, f"本轮失败：{message_text[:800]}")
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass
        if http_client is not None and not http_client.is_closed:
            try:
                await http_client.aclose()
            except Exception:
                pass
        RUNNING.pop(cid, None)


# ══════════════════════════════════════════════════════════════════════
# 定时任务执行
# ══════════════════════════════════════════════════════════════════════

async def run_scheduled(schedule: dict[str, Any]) -> dict[str, Any]:
    """执行一个定时任务：新建会话并运行智能体，返回执行结果。"""
    name = _text(schedule.get("name"), 120) or "定时任务"
    skill = _text(schedule.get("skill"), 120)
    prompt = _text(schedule.get("prompt"), 20000) or "请按既定要求执行任务"
    conv = create_conversation(title=f"[定时] {name}", skill=skill)
    cid = str(conv["id"])
    result = await run_turn_sync(cid, prompt, skill)
    result["conversation_id"] = cid
    return result
