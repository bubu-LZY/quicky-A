from __future__ import annotations

import codecs
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from . import batch, storage
from .file_parse import ParseOptions, ParseResult, parse_file

DEFAULT_BASE_URL = "https://api.openai.com/v1"

CONFIG_KEYS = (
    "base_url", "api_key", "model", "temperature", "max_tokens",
    "response_format_json", "concurrency", "retries", "timeout", "interval",
    "dual_model_enabled", "second_model",
)


class TaskError(ValueError):
    """参数或状态校验失败，消息可直接展示给用户。"""


# ── 基础校验 ──────────────────────────────────────────────────────────

def _text(value: Any, limit: int = 200000) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _int(value: Any, default: int, minimum: int, maximum: int, label: str) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        raise TaskError(f"{label}必须是整数")
    if number < minimum or number > maximum:
        raise TaskError(f"{label}需在 {minimum}~{maximum} 之间")
    return number


def _float(value: Any, default: Optional[float], minimum: float, maximum: float, label: str) -> Optional[float]:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise TaskError(f"{label}必须是数字")
    if number < minimum or number > maximum:
        raise TaskError(f"{label}需在 {minimum}~{maximum} 之间")
    return number


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def expected_fields(value: Any) -> list[str]:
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


def parse_options(payload: dict[str, Any]) -> ParseOptions:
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
            raise TaskError(f"不支持的编码：{encoding}")
    delimiter = payload.get("delimiter")
    if delimiter is not None:
        delimiter = str(delimiter)
        if delimiter in {"\\t", "tab", "TAB"}:
            delimiter = "\t"
        if len(delimiter) > 1:
            raise TaskError("分隔符只能是一个字符")
        delimiter = delimiter or None
    return ParseOptions(
        sheet=_text(payload.get("sheet"), 200) or None,
        header_mode=header_mode,
        header_row=parsed_header,
        encoding=encoding,
        delimiter=delimiter,
    )


def normalize_config(payload: dict[str, Any], saved: Optional[dict[str, Any]] = None, require_prompt: bool = True) -> dict[str, Any]:
    """把运行设置与本次请求合并成一份完整配置。"""
    merged: dict[str, Any] = dict(saved or {})
    for key in CONFIG_KEYS:
        if key in payload:
            merged[key] = payload[key]
    if require_prompt:
        merged["prompt"] = payload.get("prompt", "")
        merged["expected_fields"] = payload.get("expected_fields")
    api_key = batch.normalize_api_key(_text(merged.get("api_key"), 4000))
    if not api_key:
        raise TaskError("请先在“设置”中填写 API Key")
    model = _text(merged.get("model"), 300)
    if not model:
        raise TaskError("请先在“设置”中填写模型名称")
    prompt = _text(merged.get("prompt"), 200000)
    if require_prompt and not prompt:
        raise TaskError("请填写提示词")
    base_url = batch.normalize_base_url(_text(merged.get("base_url"), 2000))
    expected = expected_fields(merged.get("expected_fields"))
    dual_enabled = _bool(merged.get("dual_model_enabled"), False)
    second_model = _text(merged.get("second_model"), 300)
    if dual_enabled and not second_model:
        raise TaskError("启用双模型质检时，请填写第二个模型名称")
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "dual_model_enabled": dual_enabled,
        "second_model": second_model,
        "prompt": prompt,
        "expected_fields": expected,
        "temperature": _float(merged.get("temperature"), 0.2, 0.0, 2.0, "温度"),
        "max_tokens": _int(merged["max_tokens"], 0, 0, 200000, "最大输出 tokens") if merged.get("max_tokens") not in (None, "") else None,
        "response_format_json": _bool(merged.get("response_format_json"), True),
        "concurrency": _int(merged.get("concurrency"), 6, 1, 256, "并发数"),
        "retries": _int(merged.get("retries"), 2, 0, 10, "重试次数"),
        "timeout": _int(merged.get("timeout"), 120, 5, 900, "超时时间"),
        "interval": _float(merged.get("interval"), 0.0, 0.0, 120.0, "请求间隔") or 0.0,
    }


# ── 任务创建 ──────────────────────────────────────────────────────────

def active_limit_reached() -> bool:
    return len(batch.RUNNERS) >= batch.MAX_ACTIVE_TASKS


def active_limit_message() -> str:
    return (
        f"同时运行的跑批任务已达上限（{batch.MAX_ACTIVE_TASKS} 个）。"
        "请等待现有任务完成，或通过环境变量 BATCHSTUDIO_MAX_ACTIVE_TASKS 调整上限。"
    )


def parse_source(path: Path, opts: ParseOptions) -> ParseResult:
    return parse_file(path, opts, True)


def register_task(
    source_path: Path,
    display_name: str,
    payload: dict[str, Any],
    parsed: ParseResult,
    config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """在解析完成后登记任务并启动跑批（必须在事件循环线程中调用）。"""
    if active_limit_reached():
        raise TaskError(active_limit_message())
    if not parsed.rows:
        raise TaskError("表格中没有可处理的数据行，请检查表头设置")
    if config is None:
        config = normalize_config(payload, storage.read_settings(), True)
    opts = parse_options(payload)
    task_id = storage.new_id()
    suffix = source_path.suffix.lower()
    dest = storage.TASKS_DIR / f"{task_id}_source{suffix}"
    try:
        os.replace(source_path, dest)
    except OSError as exc:
        raise TaskError(f"保存任务文件失败：{exc}")
    name = Path(str(display_name or source_path.name)).name or source_path.name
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
        "file_name": name,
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
    return task


def network_names(value: Any) -> list[str]:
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


def normalize_settings(payload: dict[str, Any], base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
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
        "network_ips": network_names(merged.get("network_ips")),
        "agent_model": _text(merged.get("agent_model"), 300),
        "auto_update": _bool(merged.get("auto_update"), True),
    }


def read_jsonl_page(path: Path, offset: int, limit: int) -> tuple[list[dict[str, Any]], int]:
    """只读取目标页，读满即停。"""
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


def task_brief(task: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "id", "status", "stage", "progress", "total", "completed", "success", "failed",
        "success_b", "failed_b", "file_name", "model", "second_model", "dual_model_enabled",
        "items_per_second", "avg_per_second", "created_at", "started_at", "finished_at",
        "output_file", "error", "template_name",
    ]
    brief = {key: task.get(key) for key in keys if key in task}
    brief["prompt_preview"] = str(task.get("prompt") or "")[:120]
    brief["expected_fields"] = list(task.get("expected_fields") or [])
    brief["columns"] = list(task.get("columns") or [])
    if task.get("output_file"):
        brief["download_url"] = f"/api/tasks/{task.get('id')}/download"
    return brief
