from __future__ import annotations

import asyncio
import codecs
import gc
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openai import AsyncOpenAI

from . import agent, batch, mcp_server, network, scheduler, schedules, skills, storage, task_service, updater
from .file_parse import SUPPORTED_EXTENSIONS, ParseOptions, parse_file
from .result_parse import output_headers, output_headers_dual, parse_result_record
from .schedules import normalize_weekdays

MAX_UPLOAD_BYTES = 300 * 1024 * 1024
DEFAULT_BASE_URL = "https://api.openai.com/v1"


def resource_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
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


def _now_task_id() -> str:
    return storage.new_id()


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.cleanup_uploads()
    storage.cleanup_agent_logs()
    batch.mark_interrupted_tasks()
    # 清理上次排序中断留下的临时分块
    for pattern in ("*.jsonl.sort*", "*.jsonl.sorted.tmp"):
        for path in storage.TASKS_DIR.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass
    skills.migrate_legacy()
    scheduler.start()
    yield
    try:
        await scheduler.stop()
    except Exception:
        pass
    for task_id in list(batch.RUNNERS.keys()):
        try:
            await batch.stop_task(task_id, wait_seconds=0.2)
        except Exception:
            pass


app = FastAPI(title=storage.APP_TITLE, version=storage.VERSION, docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _no_cache_static(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") or path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


def _asset_version() -> str:
    digest = hashlib.md5()
    for name in ("styles.css", "app.js"):
        try:
            digest.update(resource_path("web", name).read_bytes())
        except Exception:
            pass
    return digest.hexdigest()[:10]

# 同一时刻只解析一个文件，避免多个大表解析同时抬高内存峰值
PARSE_LOCK = asyncio.Semaphore(1)

_web_dir = resource_path("web")
if _web_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_web_dir)), name="static")
_assets_dir = resource_path("assets")
if _assets_dir.exists():
    app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")


# ── 基础工具 ──────────────────────────────────────────────────────────

async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求内容不是合法 JSON")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="请求内容格式错误")
    return data


def _text(value: Any, limit: int = 200000) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _int(value: Any, default: int, minimum: int, maximum: int, label: str) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label}必须是整数")
    if number < minimum or number > maximum:
        raise HTTPException(status_code=400, detail=f"{label}需在 {minimum}~{maximum} 之间")
    return number


def _float(value: Any, default: Optional[float], minimum: float, maximum: float, label: str) -> Optional[float]:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label}必须是数字")
    if number < minimum or number > maximum:
        raise HTTPException(status_code=400, detail=f"{label}需在 {minimum}~{maximum} 之间")
    return number


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _expected_fields(value: Any) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = re.split(r"[,，、\n;；]+", str(value or ""))
    fields: list[str] = []
    for item in raw:
        name = str(item).strip().strip('"').strip("'")
        if name and name not in fields:
            fields.append(name)
    return fields[:200]


def _parse_options(payload: dict[str, Any]) -> ParseOptions:
    header_mode = _text(payload.get("header_mode"), 20) or "auto"
    if header_mode not in {"auto", "first", "none"}:
        header_mode = "auto"
    header_row = payload.get("header_row")
    parsed_header: Optional[int] = None
    if header_row not in (None, "", 0, "0"):
        parsed_header = _int(header_row, 1, 1, 100000, "表头行号")
    encoding = _text(payload.get("encoding"), 40) or None
    if encoding:
        try:
            codecs.lookup(encoding)
        except LookupError:
            raise HTTPException(status_code=400, detail=f"不支持的编码：{encoding}")
    delimiter = payload.get("delimiter")
    if delimiter is not None:
        delimiter = str(delimiter)
        if delimiter in {"\\t", "tab", "TAB"}:
            delimiter = "\t"
        if len(delimiter) > 1:
            raise HTTPException(status_code=400, detail="分隔符只能是一个字符")
        delimiter = delimiter or None
    return ParseOptions(
        sheet=_text(payload.get("sheet"), 200) or None,
        header_mode=header_mode,
        header_row=parsed_header,
        encoding=encoding,
        delimiter=delimiter,
    )


def _api_config(payload: dict[str, Any], require_prompt: bool = True) -> dict[str, Any]:
    api_key = batch.normalize_api_key(_text(payload.get("api_key"), 4000))
    if not api_key:
        raise HTTPException(status_code=400, detail="请先在“设置”中填写 API Key")
    model = _text(payload.get("model"), 300)
    if not model:
        raise HTTPException(status_code=400, detail="请先在“设置”中填写模型名称")
    prompt = _text(payload.get("prompt"), 200000)
    if require_prompt and not prompt:
        raise HTTPException(status_code=400, detail="请填写提示词")
    base_url = batch.normalize_base_url(_text(payload.get("base_url"), 2000))
    expected = _expected_fields(payload.get("expected_fields"))
    dual_enabled = _bool(payload.get("dual_model_enabled"), False)
    second_model = _text(payload.get("second_model"), 300)
    if dual_enabled and not second_model:
        raise HTTPException(status_code=400, detail="启用双模型质检时，请填写第二个模型名称")
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "dual_model_enabled": dual_enabled,
        "second_model": second_model,
        "prompt": prompt,
        "expected_fields": expected,
        "temperature": _float(payload.get("temperature"), 0.2, 0.0, 2.0, "温度"),
        "max_tokens": _int(payload["max_tokens"], 0, 0, 200000, "最大输出 tokens") if payload.get("max_tokens") not in (None, "") else None,
        "response_format_json": _bool(payload.get("response_format_json"), True),
        "concurrency": _int(payload.get("concurrency"), 6, 1, 256, "并发数"),
        "retries": _int(payload.get("retries"), 2, 0, 10, "重试次数"),
        "timeout": _int(payload.get("timeout"), 120, 5, 900, "超时时间"),
        "interval": _float(payload.get("interval"), 0.0, 0.0, 120.0, "请求间隔") or 0.0,
    }


def _pending_file(token: str) -> Optional[Path]:
    if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        return None
    matches = sorted(storage.UPLOADS_DIR.glob(f"pending_{token}.*"))
    return matches[0] if matches else None


def _safe_task(task_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", task_id or ""):
        raise HTTPException(status_code=404, detail="任务不存在")
    task = storage.read_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在或已删除")
    return task


def _task_summary(task: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "id", "status", "stage", "progress", "total", "completed", "success", "failed",
        "file_name", "sheet", "model", "second_model", "dual_model_enabled", "base_url",
        "created_at", "started_at", "finished_at", "output_file", "error", "avg_sec",
        "items_per_minute", "items_per_second", "avg_per_second", "is_paused", "concurrency",
    ]
    summary = {key: task.get(key) for key in keys if key in task}
    summary["column_count"] = len(task.get("columns") or [])
    summary["field_count"] = len(task.get("result_fields") or [])
    summary["warnings_count"] = len(task.get("warnings") or [])
    summary["prompt_preview"] = str(task.get("prompt") or "")[:80]
    return summary


# ── 页面与图标 ────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    page = resource_path("web", "index.html")
    if not page.exists():
        return HTMLResponse("<h1>界面文件缺失</h1>", status_code=500)
    html = page.read_text(encoding="utf-8")
    html = html.replace("__APP_VERSION__", storage.VERSION)
    html = html.replace("__ASSET_VERSION__", _asset_version())
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    icon = resource_path("assets", "icon.ico")
    if icon.exists():
        return FileResponse(icon)
    return Response(status_code=204)


@app.get("/assets/icon.ico", include_in_schema=False)
async def icon_file():
    icon = resource_path("assets", "icon.ico")
    if icon.exists():
        return FileResponse(icon)
    raise HTTPException(status_code=404, detail="icon not found")


# ── 系统信息 ──────────────────────────────────────────────────────────

@app.get("/api/system")
async def system_info() -> dict[str, Any]:
    port = int(os.environ.get("BATCHSTUDIO_PORT", "8788") or 8788)
    ip = get_local_ipv4()
    settings = storage.read_settings()
    interfaces = network.list_interfaces()
    endpoints = network.build_endpoints(settings.get("network_ips"), port, interfaces)
    return {
        "title": storage.APP_TITLE,
        "version": storage.VERSION,
        "ip": ip,
        "port": port,
        "lan_url": endpoints[0]["url"] if endpoints else f"http://127.0.0.1:{port}",
        "endpoints": endpoints,
        "data_dir": str(storage.DATA_ROOT),
        "active_tasks": len(batch.RUNNERS),
        "max_active_tasks": batch.MAX_ACTIVE_TASKS,
        "task_count": len(storage.list_tasks()),
    }


@app.get("/api/update/status")
async def update_status() -> dict[str, Any]:
    return {"update": updater.public_status()}


@app.post("/api/update/check")
async def update_check() -> dict[str, Any]:
    updater.trigger_manual_check()
    return {"update": updater.public_status()}


@app.post("/api/update/apply")
async def update_apply() -> dict[str, Any]:
    if not updater.pending_update():
        raise HTTPException(status_code=400, detail="没有已下载完成的更新")
    if not updater.can_install():
        raise HTTPException(status_code=400, detail="当前运行方式不支持自动安装更新")
    updater.apply_now()
    return {"ok": True, "applying": True}


@app.get("/api/network/interfaces")
async def network_interfaces() -> dict[str, Any]:
    settings = storage.read_settings()
    selected = _network_names(settings.get("network_ips"))
    port = int(os.environ.get("BATCHSTUDIO_PORT", "8788") or 8788)
    interfaces = network.list_interfaces()
    endpoints = network.build_endpoints(selected, port, interfaces)
    return {"interfaces": interfaces, "selected": selected, "endpoints": endpoints, "port": port}


# ── 上传与解析预览 ────────────────────────────────────────────────────

@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
    original_name = Path(file.filename or "未命名文件").name
    suffix = Path(original_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="仅支持 CSV、TSV、TXT、XLSX、XLS、XLSM、XLSB、ODS 文件")
    token = storage.new_id()
    save_path = storage.UPLOADS_DIR / f"pending_{token}{suffix}"
    size = 0
    try:
        with save_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="文件超过 300MB 限制")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="文件内容为空")
        async with PARSE_LOCK:
            parsed = await asyncio.to_thread(parse_file, save_path, ParseOptions(), True)
    except HTTPException:
        if save_path.exists():
            save_path.unlink()
        raise
    except Exception as exc:
        if save_path.exists():
            save_path.unlink()
        raise HTTPException(status_code=400, detail=f"文件解析失败：{exc}")

    meta = parsed.meta()
    parsed.rows.clear()
    del parsed
    gc.collect()
    meta.update({
        "file_token": token,
        "file_name": original_name,
        "size": size,
        "suffix": suffix,
    })
    return meta


@app.post("/api/preview")
async def preview_file(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    token = _text(payload.get("file_token"), 64)
    path = _pending_file(token)
    if path is None:
        raise HTTPException(status_code=404, detail="上传文件不存在或已过期，请重新上传")
    opts = _parse_options(payload)
    try:
        async with PARSE_LOCK:
            parsed = await asyncio.to_thread(parse_file, path, opts, True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"文件解析失败：{exc}")
    meta = parsed.meta()
    parsed.rows.clear()
    del parsed
    gc.collect()
    meta["file_token"] = token
    meta["file_name"] = _text(payload.get("file_name"), 500) or path.name
    return meta


# ── API 连接 ──────────────────────────────────────────────────────────

def _client(api_key: str, base_url: str, timeout: float = 20.0) -> tuple[AsyncOpenAI, httpx.AsyncClient]:
    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=12.0, read=timeout, write=30.0, pool=12.0),
        follow_redirects=True,
    )
    client = AsyncOpenAI(
        api_key=batch.normalize_api_key(api_key),
        base_url=batch.normalize_base_url(base_url),
        timeout=httpx.Timeout(connect=12.0, read=timeout, write=30.0, pool=12.0),
        max_retries=0,
        http_client=http_client,
    )
    return client, http_client


@app.post("/api/models")
async def list_models(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    api_key = batch.normalize_api_key(_text(payload.get("api_key"), 4000))
    base_url = _text(payload.get("base_url"), 2000) or DEFAULT_BASE_URL
    if not api_key:
        raise HTTPException(status_code=400, detail="请先填写 API Key")
    client, http_client = _client(api_key, base_url, 25.0)
    try:
        models = await asyncio.wait_for(client.models.list(), timeout=25.0)
        ids = sorted({str(item.id) for item in getattr(models, "data", []) if getattr(item, "id", None)})
        return {"models": ids, "base_url": batch.normalize_base_url(base_url)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=batch._friendly_error(exc, batch.normalize_base_url(base_url)))
    finally:
        try:
            await client.close()
            if not http_client.is_closed:
                await http_client.aclose()
        except Exception:
            pass


def _test_reply_text(completion: Any) -> tuple[str, str]:
    """从测试连接的响应里提取正文与备注；推理模型无正文也算连通成功。"""
    choices = getattr(completion, "choices", None)
    if not choices:
        raise RuntimeError("模型未返回 choices")
    choice = choices[0]
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    parts: list[str] = []
    if isinstance(content, str) and content.strip():
        parts.append(content.strip())
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                parts.append(item["text"].strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
    if parts:
        return "\n".join(parts).strip()[:200], ""
    refusal = getattr(message, "refusal", None)
    if isinstance(refusal, str) and refusal.strip():
        raise RuntimeError(f"模型拒绝了请求：{refusal.strip()}")
    finish_reason = getattr(choice, "finish_reason", None)
    for field in ("reasoning_content", "reasoning", "thinking"):
        thinking = getattr(message, field, None)
        if isinstance(thinking, str) and thinking.strip():
            return "", "模型已响应（仅返回推理内容，说明连接正常；跑批时请调大最大输出 tokens）"
    if finish_reason == "length":
        return "", "模型已响应但输出被截断（finish_reason=length，说明连接正常；跑批时请调大最大输出 tokens）"
    return "", f"模型已响应但未返回正文（finish_reason={finish_reason}，连接正常）"


@app.post("/api/test")
async def test_connection(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    api_key = batch.normalize_api_key(_text(payload.get("api_key"), 4000))
    base_url = _text(payload.get("base_url"), 2000) or DEFAULT_BASE_URL
    model = _text(payload.get("model"), 300)
    if not api_key:
        raise HTTPException(status_code=400, detail="请先填写 API Key")
    if not model:
        raise HTTPException(status_code=400, detail="请先填写模型名称")
    client, http_client = _client(api_key, base_url, 60.0)
    started = time.monotonic()
    messages = [{"role": "user", "content": "请只回复四个字：连接成功"}]
    try:
        try:
            completion = await asyncio.wait_for(
                client.chat.completions.create(model=model, messages=messages, max_tokens=2048),
                timeout=60.0,
            )
        except Exception as exc:
            detail = str(exc).lower()
            status = getattr(exc, "status_code", None)
            if status == 400 and ("max_tokens" in detail or "max_completion_tokens" in detail):
                # 兼容只接受 max_completion_tokens 的新一代推理模型
                completion = await asyncio.wait_for(
                    client.chat.completions.create(model=model, messages=messages, max_completion_tokens=2048),
                    timeout=60.0,
                )
            else:
                raise
        reply, note = _test_reply_text(completion)
        return {
            "ok": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "reply": reply or note or "模型已响应",
            "note": note,
            "base_url": batch.normalize_base_url(base_url),
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=batch._friendly_error(exc, batch.normalize_base_url(base_url)))
    finally:
        try:
            await client.close()
            if not http_client.is_closed:
                await http_client.aclose()
        except Exception:
            pass


# ── 运行设置 ──────────────────────────────────────────────────────────

CONFIG_KEYS = (
    "base_url", "api_key", "model", "temperature", "max_tokens",
    "response_format_json", "concurrency", "retries", "timeout", "interval",
    "dual_model_enabled", "second_model",
)


def _network_names(value: Any) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = re.split(r"[,，\n]+", str(value or ""))
    names: list[str] = []
    for item in raw:
        name = str(item).strip()[:120]
        if name and name not in names:
            names.append(name)
    return names[:50]


def _normalize_settings(payload: dict[str, Any], base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    merged = {**storage.DEFAULT_SETTINGS, **(base or {}), **payload}
    return {
        "base_url": batch.normalize_base_url(_text(merged.get("base_url"), 2000)),
        "api_key": batch.normalize_api_key(_text(merged.get("api_key"), 4000)),
        "model": _text(merged.get("model"), 300),
        "temperature": _float(merged.get("temperature"), 0.2, 0.0, 2.0, "温度"),
        "max_tokens": _int(merged["max_tokens"], 0, 0, 200000, "最大输出 tokens") if merged.get("max_tokens") not in (None, "") else None,
        "response_format_json": _bool(merged.get("response_format_json"), True),
        "concurrency": _int(merged.get("concurrency"), 6, 1, 256, "并发数"),
        "retries": _int(merged.get("retries"), 2, 0, 10, "重试次数"),
        "timeout": _int(merged.get("timeout"), 120, 5, 900, "超时时间"),
        "interval": _float(merged.get("interval"), 0.0, 0.0, 120.0, "请求间隔") or 0.0,
        "dual_model_enabled": _bool(merged.get("dual_model_enabled"), False),
        "second_model": _text(merged.get("second_model"), 300),
        "network_ips": _network_names(merged.get("network_ips")),
        "agent_model": _text(merged.get("agent_model"), 300),
        "auto_update": _bool(merged.get("auto_update"), True),
    }


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": storage.read_settings()}


@app.put("/api/settings")
async def update_settings(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    current = storage.read_settings()
    settings = storage.write_settings(_normalize_settings(payload, current))
    if settings.get("auto_update") and not current.get("auto_update"):
        updater.trigger_auto_check()
    return {"settings": settings}


def _task_config(payload: dict[str, Any]) -> dict[str, Any]:
    saved = storage.read_settings()
    merged: dict[str, Any] = dict(saved)
    for key in CONFIG_KEYS:
        if key in payload:
            merged[key] = payload[key]
    merged["prompt"] = payload.get("prompt", "")
    merged["expected_fields"] = payload.get("expected_fields")
    return _api_config(merged, require_prompt=True)


# ── 模板 ──────────────────────────────────────────────────────────────

def _template_payload(payload: dict[str, Any], existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    name = _text(payload.get("name"), 120) or _text((existing or {}).get("name"), 120)
    if not name:
        raise HTTPException(status_code=400, detail="请填写模板名称")
    merged = {**(existing or {}), **payload}
    merged["name"] = name
    config = _api_config(merged, require_prompt=False)
    return {
        "name": name,
        **config,
    }


@app.get("/api/templates")
async def get_templates() -> dict[str, Any]:
    return {"templates": storage.list_templates()}


@app.post("/api/templates")
async def create_template(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    now = storage.now_iso()
    template = {
        "id": storage.new_id(),
        **_template_payload(payload),
        "created_at": now,
        "updated_at": now,
    }
    storage.write_json_atomic(storage.template_path(template["id"]), template)
    return {"template": template}


@app.put("/api/templates/{template_id}")
async def update_template(template_id: str, request: Request) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", template_id or ""):
        raise HTTPException(status_code=404, detail="模板不存在")
    existing = storage.read_template(template_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="模板不存在")
    payload = await _body(request)
    updated = {
        **existing,
        **_template_payload(payload, existing),
        "updated_at": storage.now_iso(),
    }
    storage.write_json_atomic(storage.template_path(template_id), updated)
    return {"template": updated}


@app.delete("/api/templates/{template_id}")
async def delete_template(template_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", template_id or ""):
        raise HTTPException(status_code=404, detail="模板不存在")
    path = storage.template_path(template_id)
    if path.exists():
        path.unlink()
    return {"ok": True}


# ── 任务 ──────────────────────────────────────────────────────────────

@app.post("/api/tasks")
async def create_task(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    token = _text(payload.get("file_token"), 64)
    pending = _pending_file(token)
    if pending is None:
        raise HTTPException(status_code=404, detail="上传文件不存在或已过期，请重新上传")
    if len(batch.RUNNERS) >= batch.MAX_ACTIVE_TASKS:
        raise HTTPException(
            status_code=429,
            detail=f"同时运行的跑批任务已达上限（{batch.MAX_ACTIVE_TASKS} 个）。请等待现有任务完成，或通过环境变量 BATCHSTUDIO_MAX_ACTIVE_TASKS 调整上限。",
        )
    config = _task_config(payload)
    opts = _parse_options(payload)
    try:
        async with PARSE_LOCK:
            if len(batch.RUNNERS) >= batch.MAX_ACTIVE_TASKS:
                raise HTTPException(
                    status_code=429,
                    detail=f"同时运行的跑批任务已达上限（{batch.MAX_ACTIVE_TASKS} 个）。请稍后再试。",
                )
            parsed = await asyncio.to_thread(parse_file, pending, opts, True)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"文件解析失败：{exc}")
    if not parsed.rows:
        raise HTTPException(status_code=400, detail="表格中没有可处理的数据行，请检查表头设置")

    task_id = _now_task_id()
    suffix = pending.suffix.lower()
    source_path = storage.TASKS_DIR / f"{task_id}_source{suffix}"
    try:
        os.replace(pending, source_path)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"保存任务文件失败：{exc}")

    display_name = _text(payload.get("file_name"), 500) or pending.name
    display_name = Path(display_name).name or pending.name
    now = storage.now_iso()
    task: dict[str, Any] = {
        "id": task_id,
        "status": "pending",
        "stage": "queued",
        "progress": 0,
        "total": len(parsed.rows),
        "completed": 0,
        "success": 0,
        "failed": 0,
        "success_b": 0,
        "failed_b": 0,
        "file_name": display_name,
        "source_suffix": suffix,
        "sheet": parsed.sheet,
        "sheet_names": parsed.sheet_names,
        "header_mode": opts.header_mode,
        "header_row": parsed.header_row or None,
        "encoding": parsed.encoding,
        "delimiter": parsed.delimiter,
        "format": parsed.fmt,
        "columns": parsed.columns,
        "warnings": parsed.warnings,
        "created_at": now,
        "updated_at": now,
        "started_at": "",
        "finished_at": "",
        "output_file": "",
        "error": "",
        "is_paused": False,
        "avg_sec": 0,
        "items_per_minute": 0,
        "items_per_second": 0.0,
        "avg_per_second": 0.0,
        "result_fields": [],
        "result_fields_b": [],
        "result_stats": {},
        "template_id": _text(payload.get("template_id"), 64),
        "template_name": _text(payload.get("template_name"), 120),
        **config,
    }
    storage.write_task(task)
    batch.start(task, parsed)
    return {"task": storage.public_task(task)}


@app.get("/api/tasks")
async def get_tasks() -> dict[str, Any]:
    return {"tasks": [_task_summary(t) for t in storage.list_tasks()], "active": len(batch.RUNNERS)}


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str) -> dict[str, Any]:
    task = _safe_task(task_id)
    payload = storage.public_task(task)
    payload["active"] = task_id in batch.RUNNERS
    return {"task": payload}


def _active_runner(
    task_id: str,
    task: dict[str, Any],
    statuses: Optional[set[str]] = None,
) -> batch.Runner:
    runner = batch.RUNNERS.get(task_id)
    allowed = statuses or {"pending", "processing", "paused"}
    if (
        runner is None
        or (runner.task is not None and runner.task.done())
        or task.get("status") not in allowed
    ):
        raise HTTPException(status_code=400, detail="任务当前不在运行")
    return runner


@app.post("/api/tasks/{task_id}/pause")
async def pause_task(task_id: str) -> dict[str, Any]:
    task = _safe_task(task_id)
    runner = _active_runner(task_id, task)
    runner.pause_event.set()
    task["status"] = "paused"
    task["is_paused"] = True
    storage.write_task(task)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/resume")
async def resume_task(task_id: str) -> dict[str, Any]:
    task = _safe_task(task_id)
    runner = _active_runner(task_id, task)
    runner.pause_event.clear()
    task["status"] = "processing"
    task["is_paused"] = False
    storage.write_task(task)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/stop")
async def stop_task(task_id: str) -> dict[str, Any]:
    task = _safe_task(task_id)
    runner = _active_runner(task_id, task, {"pending", "processing", "paused", "stopped"})
    runner.stop_event.set()
    runner.pause_event.clear()
    task["status"] = "stopped"
    task["is_paused"] = False
    task["error"] = task.get("error") or "正在停止并保存已完成部分…"
    storage.write_task(task)
    return {"ok": True}


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str) -> dict[str, Any]:
    task = _safe_task(task_id)
    if task_id in batch.RUNNERS:
        await batch.stop_task(task_id, wait_seconds=1.0)
        # 停止过程中可能刚导出结果文件，重新读取以拿到最新的 output_file
        task = storage.read_task(task_id) or task
    paths = [
        storage.task_path(task_id),
        storage.task_jsonl_path(task_id),
        storage.task_log_path(task_id),
        storage.TASKS_DIR / f"{task_id}_source{task.get('source_suffix', '')}",
    ]
    output = task.get("output_file")
    if output:
        paths.append(storage.RESULTS_DIR / Path(output).name)
    paths.extend(storage.TASKS_DIR.glob(f"{task_id}.jsonl.sort*"))
    paths.extend(storage.TASKS_DIR.glob(f"{task_id}.jsonl.sorted.tmp"))
    for path in paths:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
    return {"ok": True}


def _read_jsonl_page(path: Path, offset: int, limit: int) -> tuple[list[dict[str, Any]], int]:
    """只读取目标页，读满即停；不再为了一页结果扫描整个结果文件。"""
    records: list[dict[str, Any]] = []
    scanned = 0
    if not path.exists():
        return records, 0
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if scanned < offset:
                scanned += 1
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    records.append(item)
            except Exception:
                pass
            scanned += 1
            if len(records) >= limit:
                break
    return records, scanned


@app.get("/api/tasks/{task_id}/results")
async def task_results(
    task_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    task = _safe_task(task_id)
    limit = min(limit, 200)
    records, _ = _read_jsonl_page(storage.task_jsonl_path(task_id), offset, limit)
    original_columns = [str(c) for c in (task.get("columns") or [])]
    expected = _expected_fields(task.get("expected_fields"))
    dual = bool(task.get("dual_model_enabled")) and bool(task.get("second_model"))
    second_model = _text(task.get("second_model"), 300) if dual else ""
    fields = list(task.get("result_fields") or [])
    fields_b = list(task.get("result_fields_b") or []) if dual else []
    if not fields:
        fields = expected[:]
        for record in records:
            parsed = parse_result_record(record, expected)
            for key in parsed["fields"]:
                if key not in fields:
                    fields.append(key)
    if dual and not fields_b:
        fields_b = expected[:]
        for record in records:
            parsed = parse_result_record(record, expected)
            for key in parsed["fields_b"]:
                if key not in fields_b:
                    fields_b.append(key)
    if dual:
        headers = output_headers_dual(original_columns, fields, fields_b, second_model, include_raw=False)
    else:
        headers = output_headers(original_columns, fields, include_raw=False)
    display_columns = [h for _, _, h in headers]
    status_column = next((h for kind, _, h in headers if kind == "status"), "分析状态")
    status_column_b = next((h for kind, _, h in headers if kind == "status_b"), "")
    rows: list[dict[str, Any]] = []
    for record in records:
        parsed = parse_result_record(record, expected)
        original = parsed["original"] if isinstance(parsed["original"], dict) else {}
        row: dict[str, Any] = {}
        for kind, key, header in headers:
            if kind == "original":
                row[header] = original.get(key, "")
            elif kind == "status":
                row[header] = "成功" if parsed["status"] == "completed" else "失败"
            elif kind == "parsed":
                row[header] = parsed["fields"].get(key, "")
            elif kind == "status_b":
                row[header] = "成功" if parsed["status_b"] == "completed" else "失败"
            elif kind == "parsed_b":
                row[header] = parsed["fields_b"].get(key, "")
            else:
                row[header] = ""
        row["_index"] = int(parsed["row_index"]) + 1
        row["_status"] = parsed["status"]
        row["_raw"] = parsed["analysis"]
        row["_error"] = parsed["error"]
        row["_method"] = parsed["parse_method"]
        if dual:
            row["_status_b"] = parsed["status_b"]
            row["_raw_b"] = parsed["analysis_b"]
            row["_error_b"] = parsed["error_b"]
            row["_method_b"] = parsed["parse_method_b"]
        rows.append(row)
    total = max(int(task.get("completed") or 0), offset + len(records))
    return {
        "task_id": task_id,
        "columns": display_columns,
        "original_columns": original_columns,
        "status_column": status_column,
        "status_column_b": status_column_b,
        "fields": fields,
        "fields_b": fields_b,
        "dual_model_enabled": dual,
        "second_model": second_model,
        "stats": task.get("result_stats") or {"completed": task.get("success", 0), "error": task.get("failed", 0)},
        "total": total,
        "offset": offset,
        "limit": limit,
        "rows": rows,
    }


@app.get("/api/tasks/{task_id}/errors")
async def task_errors(task_id: str, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    task = _safe_task(task_id)
    path = storage.task_jsonl_path(task_id)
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
                if record.get("status") != "error":
                    continue
                original = record.get("original") if isinstance(record.get("original"), dict) else {}
                errors.append({
                    "row": int(record.get("row_index", 0)) + 1,
                    "error": record.get("error", ""),
                    "original": original,
                })
    total_errors = max(int(task.get("failed") or 0), len(errors))
    return {"task_id": task_id, "total": total_errors, "errors": errors, "columns": task.get("columns") or []}


@app.get("/api/tasks/{task_id}/download")
async def download_result(task_id: str):
    task = _safe_task(task_id)
    name = _text(task.get("output_file"), 300)
    if not name:
        raise HTTPException(status_code=404, detail="结果文件尚未生成")
    path = storage.RESULTS_DIR / Path(name).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="结果文件不存在")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=path.name,
    )


@app.get("/api/tasks/{task_id}/download-jsonl")
async def download_jsonl(task_id: str):
    task = _safe_task(task_id)
    path = storage.task_jsonl_path(task_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="暂无原始结果")
    return FileResponse(path, media_type="application/x-ndjson", filename=f"{task_id}_results.jsonl")


# ── AI 智能体：会话附件 ───────────────────────────────────────────────

# 对话附件允许表格、常见文档与图片；禁止可执行/脚本文件
AGENT_ATTACHMENT_EXTENSIONS = set(SUPPORTED_EXTENSIONS) | {
    ".json", ".jsonl", ".md", ".log", ".yaml", ".yml", ".xml", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf", ".zip",
}


def _safe_attachment_name(raw: Any) -> str:
    name = Path(str(raw or "附件")).name
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    if not name:
        name = "附件"
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: max(1, 120 - len(ext) - 1)] + dot + ext) if dot else name[:120]
    return name


async def _save_agent_attachment(file: UploadFile) -> dict[str, Any]:
    name = _safe_attachment_name(file.filename)
    suffix = Path(name).suffix.lower()
    if suffix not in AGENT_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的附件类型：{suffix or '未知'}，请上传 CSV/Excel 表格或常见文档、图片",
        )
    token = storage.new_id()
    folder = storage.AGENT_UPLOADS_DIR / token
    folder.mkdir(parents=True, exist_ok=True)
    save_path = folder / name
    size = 0
    try:
        with save_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="附件超过 300MB 限制")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="附件内容为空")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {
        "file_token": token,
        "name": name,
        "size": size,
        "suffix": suffix,
        "tabular": suffix in SUPPORTED_EXTENSIONS,
        "url": f"/api/agent/files/_uploads/{token}/{quote(name)}",
    }


@app.post("/api/agent/attachments")
async def agent_upload_attachment(file: UploadFile = File(...)) -> dict[str, Any]:
    """上传对话附件（先暂存草稿，发送消息时归入对应会话）。"""
    return {"attachment": await _save_agent_attachment(file)}


@app.post("/api/agent/attachments/text")
async def agent_upload_pasted_text(request: Request) -> dict[str, Any]:
    """把从 Excel/表格中复制粘贴的文本直接保存为可跑批的表格附件。"""
    payload = await _body(request)
    text = _text(payload.get("text"), 3_000_000)
    if not text.strip():
        raise HTTPException(status_code=400, detail="粘贴内容为空")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise HTTPException(status_code=400, detail="粘贴内容为空")
    suffix = ".tsv" if "\t" in lines[0] else ".csv"
    name = _safe_attachment_name(payload.get("name") or ("粘贴表格" + suffix))
    if not Path(name).suffix:
        name += suffix
    data = text.encode("utf-8-sig")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="粘贴内容超过 300MB 限制")
    token = storage.new_id()
    folder = storage.AGENT_UPLOADS_DIR / token
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return {
        "attachment": {
            "file_token": token,
            "name": name,
            "size": len(data),
            "suffix": Path(name).suffix.lower(),
            "tabular": True,
            "url": f"/api/agent/files/_uploads/{token}/{quote(name)}",
        }
    }


def _consume_agent_attachments(cid: str, raw: Any) -> tuple[list[dict[str, Any]], list[tuple[Path, Path]]]:
    """把已上传的草稿附件移入会话工作目录，返回附件元信息与失败回滚记录。"""
    items = raw if isinstance(raw, list) else []
    if not items:
        return [], []
    if len(items) > 20:
        raise HTTPException(status_code=400, detail="单条消息最多附带 20 个文件")
    uploads = agent.workspace_dir(cid) / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    result: list[dict[str, Any]] = []
    moved: list[tuple[Path, Path]] = []
    for item in items:
        token = ""
        if isinstance(item, dict):
            token = str(item.get("file_token") or item.get("token") or "").strip()
        elif isinstance(item, str):
            token = item.strip()
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise HTTPException(status_code=400, detail="附件标识无效，请重新上传")
        folder = storage.AGENT_UPLOADS_DIR / token
        files = [p for p in folder.iterdir() if p.is_file()] if folder.exists() else []
        if len(files) != 1:
            raise HTTPException(status_code=400, detail="附件不存在或已过期，请重新上传")
        src = files[0]
        target_name = _safe_attachment_name(src.name)
        target = uploads / target_name
        idx = 2
        while target.exists():
            stem, dot, ext = target_name.rpartition(".")
            base = stem if dot else target_name
            target = uploads / f"{base}_{idx}{dot + ext if dot else ''}"
            idx += 1
        try:
            shutil.move(str(src), str(target))
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"附件保存失败：{exc}")
        moved.append((target, folder))
        rel = f"uploads/{target.name}"
        result.append({
            "name": target.name,
            "path": rel,
            "size": target.stat().st_size,
            "suffix": target.suffix.lower(),
            "tabular": target.suffix.lower() in SUPPORTED_EXTENSIONS,
            "url": f"/api/agent/files/{cid}/{quote(rel)}",
        })
    return result, moved


# ── AI 智能体：会话 ───────────────────────────────────────────────────


def _agent_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except agent.AgentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/agent/conversations")
async def agent_conversations() -> dict[str, Any]:
    return {"conversations": agent.list_conversations(), "active": len(agent.RUNNING)}


@app.post("/api/agent/conversations")
async def agent_create_conversation(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    conv = agent.create_conversation(_text(payload.get("title"), 120), _text(payload.get("skill"), 120))
    return {"conversation": agent.conversation_public(conv)}


@app.get("/api/agent/conversations/{cid}")
async def agent_get_conversation(cid: str) -> dict[str, Any]:
    conv = agent.read_conversation(cid)
    if conv is None:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    return {"conversation": agent.conversation_public(conv)}


@app.patch("/api/agent/conversations/{cid}")
async def agent_rename_conversation(cid: str, request: Request) -> dict[str, Any]:
    conv = agent.read_conversation(cid)
    if conv is None:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    payload = await _body(request)
    title = _text(payload.get("title"), 120)
    if not title:
        raise HTTPException(status_code=400, detail="请填写会话标题")
    conv["title"] = title
    agent.write_conversation(conv)
    return {"conversation": agent.conversation_public(conv)}


@app.delete("/api/agent/conversations/{cid}")
async def agent_delete_conversation(cid: str) -> dict[str, Any]:
    if not agent.delete_conversation(cid):
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    return {"ok": True}


@app.post("/api/agent/conversations/{cid}/messages")
async def agent_send_message(cid: str, request: Request) -> dict[str, Any]:
    if agent.read_conversation(cid) is None:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    payload = await _body(request)
    content = _text(payload.get("content"), 20000)
    skill = _text(payload.get("skill"), 120)
    attachments, moved = _consume_agent_attachments(cid, payload.get("attachments"))
    try:
        conv = _agent_call(agent.start_turn, cid, content, skill, attachments)
    except Exception:
        for target, folder in moved:
            try:
                if target.exists():
                    shutil.move(str(target), str(folder / target.name))
            except OSError:
                pass
        raise
    return {"conversation": conv}


@app.post("/api/agent/conversations/{cid}/stop")
async def agent_stop_conversation(cid: str) -> dict[str, Any]:
    return {"ok": agent.stop_conversation(cid)}


@app.get("/api/agent/conversations/{cid}/logs")
async def agent_conversation_logs(cid: str) -> dict[str, Any]:
    conv = agent.read_conversation(cid)
    if conv is None:
        raise HTTPException(status_code=404, detail="会话不存在或已删除")
    content = storage.read_agent_log(cid)
    return {
        "cid": cid,
        "title": conv.get("title") or "新对话",
        "content": content,
        "exists": bool(content),
        "lines": len(content.splitlines()) if content else 0,
        "month": storage.current_agent_log_month(),
        "running": agent.is_running(cid),
    }


@app.get("/api/agent/files/{cid}/{name:path}")
async def agent_file(cid: str, name: str):
    if not re.fullmatch(r"[0-9a-z_-]{1,64}", cid or ""):
        raise HTTPException(status_code=404, detail="文件不存在")
    workspace = storage.AGENT_FILES_DIR / cid
    if not workspace.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    target = (workspace / name).resolve()
    try:
        target.relative_to(workspace.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="文件不存在")
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(target)


# ── AI 智能体：技能 ───────────────────────────────────────────────────


@app.get("/api/agent/skills")
async def agent_list_skills() -> dict[str, Any]:
    return {"skills": skills.list_skills()}


@app.post("/api/agent/skills/import")
async def agent_import_skill(file: UploadFile = File(...)) -> dict[str, Any]:
    """导入用户自己的技能包（zip / tar.gz），自动解包并解析 SKILL.md 与包内全部文件。"""
    name = Path(file.filename or "").name
    try:
        data = await file.read(skills.MAX_PACKAGE_BYTES + 1)
    finally:
        await file.close()
    try:
        item = await asyncio.to_thread(skills.import_skill_package, name, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"skill": item}


@app.get("/api/agent/skills/{skill_id}/file")
async def agent_get_skill_file(skill_id: str, path: str = Query(...)) -> dict[str, Any]:
    """自由查看技能包内任意文本文件的内容。"""
    try:
        item = skills.read_skill_file(skill_id, path, 60000)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if item.get("binary"):
        raise HTTPException(status_code=400, detail="这是二进制文件，无法以文本预览；可在智能体对话中通过 run_skill_script / run_python 使用")
    return {"file": item}


@app.get("/api/agent/skills/{skill_id}")
async def agent_get_skill(skill_id: str) -> dict[str, Any]:
    item = skills.read_skill(skill_id)
    if item is None:
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"skill": item}


@app.post("/api/agent/skills")
async def agent_create_skill(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    try:
        item = skills.save_skill(
            _text(payload.get("name"), 120),
            _text(payload.get("description"), 300),
            str(payload.get("content") or ""),
            _text(payload.get("skill_id"), 80),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"skill": item}


@app.put("/api/agent/skills/{skill_id}")
async def agent_update_skill(skill_id: str, request: Request) -> dict[str, Any]:
    existing = skills.read_skill(skill_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="技能不存在")
    payload = await _body(request)
    try:
        item = skills.save_skill(
            _text(payload.get("name"), 120) or existing["name"],
            _text(payload.get("description"), 300) if "description" in payload else existing.get("description", ""),
            str(payload.get("content")) if "content" in payload else existing.get("content", ""),
            existing["id"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"skill": item}


@app.delete("/api/agent/skills/{skill_id}")
async def agent_delete_skill(skill_id: str) -> dict[str, Any]:
    if not skills.delete_skill(skill_id):
        raise HTTPException(status_code=404, detail="技能不存在")
    return {"ok": True}


# ── AI 智能体：定时任务 ───────────────────────────────────────────────


def _schedule_payload(payload: dict[str, Any], existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    base = dict(existing or {})
    for key in ("name", "prompt", "skill", "mode", "daily_time"):
        if key in payload:
            base[key] = _text(payload[key], 20000)
    if "weekdays" in payload:
        base["weekdays"] = normalize_weekdays(payload.get("weekdays"))
    if "interval_minutes" in payload:
        base["interval_minutes"] = _int(payload.get("interval_minutes"), 60, 1, 10080, "间隔分钟数")
    if "enabled" in payload:
        base["enabled"] = _bool(payload.get("enabled"), True)
    name = _text(base.get("name"), 120) or "定时任务"
    prompt = _text(base.get("prompt"), 20000)
    if not prompt:
        raise HTTPException(status_code=400, detail="请填写定时任务的指令（prompt）")
    mode = _text(base.get("mode"), 20) or "daily"
    if mode not in {"daily", "interval"}:
        raise HTTPException(status_code=400, detail="调度模式只能是 daily 或 interval")
    daily_time = _text(base.get("daily_time"), 10) or "09:00"
    if not re.match(r"^\d{1,2}:\d{2}$", daily_time):
        raise HTTPException(status_code=400, detail="执行时间格式应为 HH:MM")
    skill = _text(base.get("skill"), 300)
    skill_ids: list[str] = []
    for part in re.split(r"[,，;；\s]+", skill):
        if not part.strip():
            continue
        found = skills.read_skill(part.strip())
        if found is None:
            raise HTTPException(status_code=400, detail=f"技能不存在：{part.strip()}")
        sid = str(found["id"])
        if sid not in skill_ids:
            skill_ids.append(sid)
    skill = ",".join(skill_ids)
    return {
        "name": name,
        "prompt": prompt,
        "skill": skill,
        "mode": mode,
        "daily_time": daily_time,
        "weekdays": base.get("weekdays") if isinstance(base.get("weekdays"), list) else [],
        "interval_minutes": int(base.get("interval_minutes") or 60),
        "enabled": bool(base.get("enabled", True)),
    }


@app.get("/api/agent/schedules")
async def agent_list_schedules() -> dict[str, Any]:
    return {
        "schedules": [schedules.public_schedule(item) for item in schedules.read_schedules()],
        "status": scheduler.status(),
    }


@app.post("/api/agent/schedules")
async def agent_create_schedule(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    data = _schedule_payload(payload)
    now = storage.now_iso()
    item = {
        "id": storage.new_id(),
        **data,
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


@app.put("/api/agent/schedules/{schedule_id}")
async def agent_update_schedule(schedule_id: str, request: Request) -> dict[str, Any]:
    payload = await _body(request)
    items = schedules.read_schedules()
    target = next((item for item in items if item.get("id") == schedule_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    data = _schedule_payload(payload, target)
    target.update(data)
    target["updated_at"] = storage.now_iso()
    target["next_run_at"] = schedules.compute_next(target)
    schedules.write_schedules(items)
    return {"schedule": schedules.public_schedule(target)}


@app.delete("/api/agent/schedules/{schedule_id}")
async def agent_delete_schedule(schedule_id: str) -> dict[str, Any]:
    items = schedules.read_schedules()
    kept = [item for item in items if item.get("id") != schedule_id]
    if len(kept) == len(items):
        raise HTTPException(status_code=404, detail="定时任务不存在")
    schedules.write_schedules(kept)
    return {"ok": True}


@app.post("/api/agent/schedules/{schedule_id}/run")
async def agent_run_schedule(schedule_id: str) -> dict[str, Any]:
    item = schedules.read_schedule(schedule_id)
    if item is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    if not scheduler.run_now(schedule_id):
        raise HTTPException(status_code=409, detail="该定时任务正在执行中")
    return {"ok": True, "schedule": schedules.public_schedule(item)}


@app.get("/api/agent/tools")
async def agent_tools() -> dict[str, Any]:
    return {
        "tools": [
            {"name": item["function"]["name"], "description": item["function"]["description"]}
            for item in agent.TOOL_SCHEMAS
        ],
        "mcp_http": "/mcp",
        "mcp_stdio": "python -m app.mcp_server",
    }


# ── MCP 服务（HTTP JSON-RPC）──────────────────────────────────────────

@app.post("/mcp")
async def mcp_endpoint(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
    response = await mcp_server.handle_request(payload)
    if response is None:
        return Response(status_code=202)
    if isinstance(response, dict) and "batch" in response:
        responses = response["batch"]
        if not responses:
            return Response(status_code=202)
        return JSONResponse(responses[0] if len(responses) == 1 else responses)
    return JSONResponse(response)


@app.get("/mcp")
async def mcp_info() -> dict[str, Any]:
    return {
        "name": mcp_server.SERVER_INFO["name"],
        "version": mcp_server.SERVER_INFO["version"],
        "transport": "streamable-http (POST JSON-RPC 2.0)",
        "tools": len(agent.TOOL_SCHEMAS),
        "stdio": "python -m app.mcp_server",
    }
