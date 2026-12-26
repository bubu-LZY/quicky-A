from __future__ import annotations

import asyncio
import gc
import heapq
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

import httpx
from openai import AsyncOpenAI

from . import storage
from .file_parse import ParseOptions, ParseResult, parse_file
from .result_parse import export_excel

SYSTEM_PROMPT = (
    "你是一名严谨的数据分析助手。你会收到一条记录以及用户的分析要求。\n"
    "要求：\n"
    "1. 如果用户要求 JSON 或指定了输出字段，只输出一个合法 JSON 对象，不要使用 Markdown 代码块，不要输出解释文字。\n"
    "2. JSON 键名必须与用户要求一致；没有信息的字段用空字符串。\n"
    "3. 字段值保持简洁，不要在值的首尾添加句号、逗号、括号等标点。\n"
    "4. 如果用户没有要求 JSON，则直接给出简洁、明确的结论。"
)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


class Runner:
    def __init__(self) -> None:
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        self.task: Optional[asyncio.Task[Any]] = None
        self.started_at = time.time()


RUNNERS: dict[str, Runner] = {}
# 同时持有整表数据的任务上限，避免多个大文件同时占用内存
MAX_ACTIVE_TASKS = max(1, int(os.environ.get("BATCHSTUDIO_MAX_ACTIVE_TASKS", "2")))


def normalize_base_url(raw: str) -> str:
    value = str(raw or "").strip()
    if not value:
        return "https://api.openai.com/v1"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "https://" + value
    parsed = urlparse(value)
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
    if not path:
        path = "/v1"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", parsed.query, ""))


def normalize_api_key(raw: str) -> str:
    return re.sub(r"^Bearer\s+", "", str(raw or "").strip(), flags=re.IGNORECASE)


def _message_text(completion: Any) -> str:
    if not getattr(completion, "choices", None):
        raise RuntimeError("模型未返回 choices")
    message = completion.choices[0].message
    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        if parts:
            return "\n".join(parts)
    refusal = getattr(message, "refusal", None)
    if isinstance(refusal, str) and refusal.strip():
        raise RuntimeError(f"模型拒绝了请求：{refusal.strip()}")
    finish_reason = getattr(completion.choices[0], "finish_reason", None)
    raise RuntimeError(f"模型返回内容为空（finish_reason={finish_reason}）")


def _is_non_retryable(exc: Exception) -> bool:
    name = exc.__class__.__name__
    if name in {"AuthenticationError", "PermissionDeniedError", "NotFoundError", "BadRequestError"}:
        return True
    status = getattr(exc, "status_code", None)
    return status in {400, 401, 403, 404, 405, 413, 422}


def _friendly_error(exc: Exception, base_url: str) -> str:
    name = exc.__class__.__name__
    status = getattr(exc, "status_code", None)
    message = str(exc) or name
    if status == 401 or name == "AuthenticationError":
        return "鉴权失败（401）：请检查 API Key 是否正确、是否与接口地址匹配"
    if status == 403 or name == "PermissionDeniedError":
        return "无访问权限（403）：请检查 API Key 权限或模型是否已开通"
    if status == 404 or name == "NotFoundError":
        return f"接口或模型不存在（404）：请检查接口地址 {base_url} 与模型名称"
    if status == 429 or name == "RateLimitError":
        return "请求被限流（429）：可降低并发或稍后重试"
    if name in {"APITimeoutError", "TimeoutError"} or isinstance(exc, asyncio.TimeoutError):
        return "请求超时：可调大超时时间或降低并发"
    if name in {"APIConnectionError", "ConnectError"} or isinstance(exc, httpx.TransportError):
        return f"无法连接接口（{base_url}）：请检查地址、网络或代理"
    if status and status >= 500:
        return f"接口服务异常（{status}），已自动重试"
    return f"请求失败：{message[:300]}"


def _extract_expected_fields(value: Any) -> list[str]:
    if isinstance(value, list):
        items = [str(v).strip() for v in value]
    else:
        items = re.split(r"[,，、\n;；]+", str(value or ""))
    result: list[str] = []
    for item in items:
        item = item.strip().strip('"').strip("'")
        if item and item not in result:
            result.append(item)
    return result[:200]


def _task_prompt(task: dict[str, Any], row: dict[str, Any], expected_fields: list[str]) -> tuple[str, str]:
    prompt = str(task.get("prompt", ""))

    def repl(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        if key in row:
            return str(row.get(key, ""))
        return match.group(0)

    rendered = _PLACEHOLDER_RE.sub(repl, prompt)
    parts = [f"用户分析要求：\n{rendered}"]
    if expected_fields:
        parts.append(
            "请严格输出以下字段（JSON 键名必须完全一致，未提及的不要输出）：\n"
            + json.dumps(expected_fields, ensure_ascii=False)
        )
    parts.append("当前记录（JSON）：\n" + json.dumps(row, ensure_ascii=False))
    parts.append("请直接输出结果。")
    return SYSTEM_PROMPT, "\n\n".join(parts)


async def _call_model(
    client: AsyncOpenAI,
    task: dict[str, Any],
    row: dict[str, Any],
    expected_fields: list[str],
    state: dict[str, Any],
) -> str:
    system_prompt, user_prompt = _task_prompt(task, row, expected_fields)
    timeout = float(task.get("timeout") or 120)
    retries = int(task.get("retries") if task.get("retries") is not None else 2)
    retries = max(0, min(10, retries))
    base_url = str(task.get("base_url", ""))
    last_error: Optional[Exception] = None
    attempt = 0

    while True:
        kwargs: dict[str, Any] = {
            "model": task.get("model", ""),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if task.get("max_tokens"):
            kwargs["max_tokens"] = int(task["max_tokens"])
        if task.get("temperature") is not None:
            kwargs["temperature"] = float(task["temperature"])
        if state.get("json_mode"):
            kwargs["response_format"] = {"type": "json_object"}
        try:
            completion = await asyncio.wait_for(
                client.chat.completions.create(**kwargs),
                timeout=timeout,
            )
            return _message_text(completion)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_error = exc
            text = str(exc).lower()
            # 有的兼容接口不支持 response_format：自动降级重试，不计入重试次数
            if state.get("json_mode") and ("response_format" in text or "json_object" in text):
                state["json_mode"] = False
                state.setdefault("warnings", []).append("当前接口不支持 JSON 输出模式，已自动改为普通文本请求")
                continue
            if attempt >= retries or _is_non_retryable(exc):
                break
            delay = min(12.0, 1.0 * (2 ** attempt) + random.uniform(0, 0.6))
            await asyncio.sleep(delay)
            attempt += 1
    raise RuntimeError(_friendly_error(last_error or RuntimeError("未知错误"), base_url))



def _append_jsonl_bulk(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    with path.open("a", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _sort_results_file(path: Path, chunk_size: int = 4000) -> None:
    """外部归并排序：按 row_index 排序结果文件，内存只保留一个分块。

    结果完成顺序不一定等于原始行序。不在内存里累积全部乱序结果，
    而是按分块落盘后归并，避免慢行导致大量结果堆在内存中。
    """
    if not path.exists() or path.stat().st_size == 0:
        return
    chunk_paths: list[Path] = []

    def parse_index(line: str) -> int:
        try:
            return int(json.loads(line).get("row_index", 0))
        except Exception:
            return 10 ** 12

    def flush_chunk(chunk: list[tuple[int, str]]) -> None:
        chunk.sort(key=lambda item: item[0])
        tmp = path.parent / f"{path.name}.sort{len(chunk_paths)}"
        with tmp.open("w", encoding="utf-8") as f:
            for _, line in chunk:
                f.write(line + "\n")
        chunk_paths.append(tmp)

    chunk: list[tuple[int, str]] = []
    chunk_bytes = 0
    max_chunk_bytes = 8 * 1024 * 1024
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            chunk.append((parse_index(line), line))
            chunk_bytes += len(line) + 1
            if len(chunk) >= chunk_size or chunk_bytes >= max_chunk_bytes:
                flush_chunk(chunk)
                chunk = []
                chunk_bytes = 0
    if chunk:
        flush_chunk(chunk)
    if not chunk_paths:
        return

    if len(chunk_paths) == 1:
        os.replace(chunk_paths[0], path)
        return

    def iter_chunk(chunk_path: Path):
        with chunk_path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.rstrip("\n")
                if line:
                    yield parse_index(line), line

    merged_path = path.parent / f"{path.name}.sorted.tmp"
    with merged_path.open("w", encoding="utf-8") as out:
        for _, line in heapq.merge(*(iter_chunk(p) for p in chunk_paths), key=lambda item: item[0]):
            out.write(line + "\n")
    os.replace(merged_path, path)
    for chunk_path in chunk_paths:
        try:
            chunk_path.unlink()
        except OSError:
            pass


async def run_task(task_id: str, runner: Runner, parsed: Optional[ParseResult] = None) -> None:
    task = storage.read_task(task_id)
    if task is None:
        RUNNERS.pop(task_id, None)
        return
    jsonl_path = storage.task_jsonl_path(task_id)
    source_path = storage.task_source_path(task)
    client: Optional[AsyncOpenAI] = None
    http_client: Optional[httpx.AsyncClient] = None
    if runner.stop_event.is_set():
        task["status"] = "stopped"
        task["stage"] = "done"
        task["is_paused"] = False
        task["error"] = task.get("error") or "任务已停止"
        task["finished_at"] = storage.now_iso()
        storage.write_task(task)
        storage.append_log(task_id, "任务在开始前已被停止")
        RUNNERS.pop(task_id, None)
        return
    paused = runner.pause_event.is_set()
    task.update({
        "status": "paused" if paused else "processing",
        "stage": "parsing",
        "progress": 0,
        "completed": 0,
        "success": 0,
        "failed": 0,
        "success_b": 0,
        "failed_b": 0,
        "error": "",
        "items_per_second": 0.0,
        "avg_per_second": 0.0,
        "is_paused": paused,
        "started_at": task.get("started_at") or storage.now_iso(),
        "pid_note": "",
    })
    storage.write_task(task)
    storage.append_log(task_id, f"开始任务：{task.get('file_name')}")

    try:
        if parsed is None:
            opts = ParseOptions(
                sheet=task.get("sheet") or None,
                header_mode=task.get("header_mode") or "auto",
                header_row=task.get("header_row") if task.get("header_row") else None,
                encoding=task.get("encoding") or None,
                delimiter=task.get("delimiter") or None,
            )
            parsed = await asyncio.to_thread(parse_file, source_path, opts, True)
        rows = parsed.rows
        columns = parsed.columns or task.get("columns") or []
        task["columns"] = columns
        task["total"] = len(rows)
        task["completed"] = 0
        task["success"] = 0
        task["failed"] = 0
        task["progress"] = 0
        task["stage"] = "requesting"
        task["warnings"] = list(dict.fromkeys((task.get("warnings") or []) + parsed.warnings))
        storage.write_task(task)
        if not rows:
            raise RuntimeError("表格中没有可处理的数据行")
        if jsonl_path.exists():
            jsonl_path.unlink()

        expected_fields = _extract_expected_fields(task.get("expected_fields"))
        api_key = normalize_api_key(str(task.get("api_key", "")))
        if not api_key:
            raise RuntimeError("缺少 API Key")
        base_url = normalize_base_url(str(task.get("base_url", "")))
        task["base_url"] = base_url
        concurrency = max(1, min(256, int(task.get("concurrency") or 6)))
        interval = max(0.0, float(task.get("interval") or 0))
        timeout_value = max(5.0, float(task.get("timeout") or 120))

        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=timeout_value, write=30.0, pool=15.0),
            limits=httpx.Limits(max_connections=concurrency + 8, max_keepalive_connections=concurrency),
            follow_redirects=True,
        )
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=httpx.Timeout(connect=15.0, read=timeout_value, write=30.0, pool=15.0),
            max_retries=0,
            http_client=http_client,
        )

        index_queue: asyncio.Queue[int] = asyncio.Queue()
        for idx in range(len(rows)):
            index_queue.put_nowait(idx)
        # 有界队列：写入端偶发变慢时给 worker 施加背压，避免结果无限堆积在内存
        result_queue: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue(maxsize=200)
        state: dict[str, Any] = {
            "json_mode": bool(task.get("response_format_json")),
            "warnings": [],
            "interval": interval,
            "last_request": 0.0,
            "rate_lock": asyncio.Lock() if interval > 0 else None,
        }
        second_model = str(task.get("second_model") or "").strip()
        dual_enabled = bool(task.get("dual_model_enabled")) and bool(second_model)
        task_b: Optional[dict[str, Any]] = {**task, "model": second_model} if dual_enabled else None
        state_b: Optional[dict[str, Any]] = (
            {
                "json_mode": state["json_mode"],
                "warnings": state["warnings"],
                "interval": interval,
                "last_request": 0.0,
                "rate_lock": asyncio.Lock() if interval > 0 else None,
            }
            if dual_enabled
            else None
        )

        async def rate_limit() -> None:
            lock = state.get("rate_lock")
            if lock is None:
                return
            async with lock:
                wait = state["interval"] - (time.monotonic() - state["last_request"])
                if wait > 0:
                    await asyncio.sleep(wait)
                state["last_request"] = time.monotonic()

        async def wait_if_paused() -> None:
            while runner.pause_event.is_set() and not runner.stop_event.is_set():
                await asyncio.sleep(0.2)

        async def worker() -> None:
            while not runner.stop_event.is_set():
                try:
                    idx = index_queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                await wait_if_paused()
                if runner.stop_event.is_set():
                    return
                await rate_limit()
                raw_row = rows[idx]
                # 解析阶段用紧凑数组保存整表，逐行处理时再转成字典，避免整表常驻大量 dict
                row = (
                    raw_row
                    if isinstance(raw_row, dict)
                    else {columns[i]: (raw_row[i] if i < len(raw_row) else "") for i in range(len(columns))}
                )
                start_ts = time.monotonic()
                record: dict[str, Any]
                try:
                    if task_b is not None:
                        results = await asyncio.gather(
                            _call_model(client, task, row, expected_fields, state),
                            _call_model(client, task_b, row, expected_fields, state_b or state),
                            return_exceptions=True,
                        )
                        for item in results:
                            if isinstance(item, asyncio.CancelledError):
                                raise item
                        res_a, res_b = results
                    else:
                        res_a = await _call_model(client, task, row, expected_fields, state)
                        res_b = None
                    a_ok = isinstance(res_a, str)
                    record = {
                        "row_index": idx,
                        "status": "completed" if a_ok else "error",
                        "analysis": res_a if a_ok else "",
                        "error": "" if a_ok else str(res_a)[:1000],
                        "original": row,
                        "elapsed": round(time.monotonic() - start_ts, 3),
                    }
                    if task_b is not None:
                        b_ok = isinstance(res_b, str)
                        record.update({
                            "analysis_b": res_b if b_ok else "",
                            "status_b": "completed" if b_ok else "error",
                            "error_b": "" if b_ok else str(res_b)[:1000],
                            "model_b": second_model,
                        })
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    record = {
                        "row_index": idx,
                        "status": "error",
                        "analysis": "",
                        "error": str(exc)[:1000],
                        "original": row,
                        "elapsed": round(time.monotonic() - start_ts, 3),
                    }
                    if task_b is not None:
                        record.update({"analysis_b": "", "status_b": "error", "error_b": str(exc)[:1000], "model_b": second_model})
                await result_queue.put(record)

        workers = [asyncio.create_task(worker()) for _ in range(min(concurrency, len(rows)))]
        run_start = time.monotonic()
        last_persist = 0.0

        async def consume() -> None:
            nonlocal last_persist
            completed = 0
            success = 0
            failed = 0
            success_b = 0
            failed_b = 0
            write_buf: list[dict[str, Any]] = []

            def flush_write() -> None:
                if write_buf:
                    _append_jsonl_bulk(jsonl_path, write_buf)
                    write_buf.clear()

            try:
                while True:
                    item = await result_queue.get()
                    if item is None:
                        break
                    # 最多缓存 50 条写盘，不再按原始行序把全部结果攒在内存里
                    write_buf.append(item)
                    if len(write_buf) >= 50:
                        flush_write()
                    completed += 1
                    if item["status"] == "completed":
                        success += 1
                    else:
                        failed += 1
                    if item.get("status_b"):
                        if item["status_b"] == "completed":
                            success_b += 1
                        else:
                            failed_b += 1
                    now = time.monotonic()
                    task["completed"] = completed
                    task["success"] = success
                    task["failed"] = failed
                    task["success_b"] = success_b
                    task["failed_b"] = failed_b
                    task["progress"] = int(completed / max(len(rows), 1) * 100)
                    # 实时速度与平均速度统一按「截止目前已返回记录数 ÷ 累计耗时」计算
                    total_elapsed = max(now - run_start, 0.001)
                    per_sec = completed / total_elapsed
                    task["items_per_second"] = round(per_sec, 2)
                    task["avg_per_second"] = round(per_sec, 2)
                    task["items_per_minute"] = round(per_sec * 60, 2)
                    task["avg_sec"] = round(1 / per_sec, 3) if per_sec > 0 else 0
                    if completed % 3000 == 0:
                        gc.collect()
                    if now - last_persist >= 0.8 or completed >= len(rows):
                        # 先落盘缓冲结果再写任务进度，保证磁盘上的 completed 不会超过 JSONL 实际行数
                        flush_write()
                        task["is_paused"] = runner.pause_event.is_set()
                        if runner.pause_event.is_set() and not runner.stop_event.is_set():
                            task["status"] = "paused"
                        elif not runner.stop_event.is_set() and task.get("status") != "stopped":
                            task["status"] = "processing"
                        storage.write_task(task)
                        last_persist = now
            finally:
                flush_write()

        consumer = asyncio.create_task(consume())

        def _on_consumer_done(done_task: asyncio.Task[Any]) -> None:
            if done_task.cancelled():
                return
            if done_task.exception() is not None:
                # 写盘失败时让 worker 尽快退出，避免有界队列被填满后互相等待
                runner.stop_event.set()
                for worker_task in workers:
                    worker_task.cancel()

        consumer.add_done_callback(_on_consumer_done)
        try:
            await asyncio.gather(*workers)
        except asyncio.CancelledError:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            consumer_exc: Optional[BaseException] = None
            if consumer.done() and not consumer.cancelled():
                consumer_exc = consumer.exception()
            if not consumer.done():
                consumer.cancel()
                await asyncio.gather(consumer, return_exceptions=True)
            if consumer_exc is not None:
                raise consumer_exc
            raise
        # 所有 worker 已退出：投递结束信号。队列满时等待消费端腾出空间，
        # 避免 put_nowait 抛 QueueFull 掩盖真正的错误；消费端若提前失败也能及时退出。
        put_task = asyncio.create_task(result_queue.put(None))
        done, _ = await asyncio.wait({put_task, consumer}, return_when=asyncio.FIRST_COMPLETED)
        if consumer in done:
            put_task.cancel()
            await asyncio.gather(put_task, return_exceptions=True)
            await consumer
        else:
            await put_task
            await consumer

        # 处理完成后立刻释放原始行数据，导出只看 JSONL，不再持有整表
        try:
            rows.clear()
        except Exception:
            pass
        if parsed is not None:
            try:
                parsed.rows.clear()
            except Exception:
                pass
        rows = []
        parsed = None
        gc.collect()

        if storage.read_task(task_id) is None:
            return

        # 结果按完成顺序写盘；导出前做外部归并排序，保证 Excel/结果页仍是原始行序
        try:
            await asyncio.to_thread(_sort_results_file, jsonl_path)
        except Exception as exc:
            storage.append_log(task_id, f"结果排序失败，保留完成顺序：{exc}")

        if state.get("warnings"):
            task["warnings"] = list(dict.fromkeys((task.get("warnings") or []) + state["warnings"]))

        if storage.read_task(task_id) is None:
            return

        stopped = runner.stop_event.is_set()
        task["completed"] = task.get("completed", 0)
        task["stage"] = "finalizing"
        task["is_paused"] = False
        storage.write_task(task)

        if task["completed"] > 0:
            from datetime import datetime
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            stem = Path(str(task.get("file_name") or "结果")).stem
            stem = re.sub(r'[\\/:*?"<>|]+', "_", stem)[:60] or "结果"
            output_name = f"{stem}_{stamp}_{task_id[:6]}.xlsx"
            output_path = storage.RESULTS_DIR / output_name
            info = {
                "file_name": task.get("file_name", ""),
                "sheet": task.get("sheet", ""),
                "model": task.get("model", ""),
                "second_model": second_model if dual_enabled else "",
                "base_url": task.get("base_url", ""),
                "total": task.get("total", 0),
                "started_at": task.get("started_at", ""),
                "finished_at": storage.now_iso(),
                "prompt": task.get("prompt", ""),
            }
            export_info = await asyncio.to_thread(
                export_excel,
                jsonl_path,
                task.get("columns") or [],
                output_path,
                info,
                expected_fields,
                dual_enabled,
                second_model if dual_enabled else "",
            )
            task["output_file"] = output_name
            task["result_fields"] = export_info.get("fields", [])
            task["result_fields_b"] = export_info.get("fields_b", [])
            task["result_stats"] = export_info.get("stats", {})
            storage.append_log(task_id, f"导出 Excel：{output_name}")
        task["finished_at"] = storage.now_iso()
        task["avg_sec"] = task.get("avg_sec", 0)
        task["items_per_second"] = task.get("items_per_second", 0.0)
        task["avg_per_second"] = task.get("avg_per_second", 0.0)
        task["progress"] = 100 if not stopped else task.get("progress", 0)
        task["stage"] = "done"
        task["status"] = "stopped" if stopped else "completed"
        if stopped:
            task["error"] = "任务已手动停止，已保存已完成部分的结果"
        storage.append_log(task_id, f"任务结束：{task['status']}，成功 {task.get('success')}，失败 {task.get('failed')}")
        storage.write_task(task)

    except asyncio.CancelledError:
        task = storage.read_task(task_id) or task
        if task.get("status") not in {"stopped", "completed"}:
            task["status"] = "stopped"
            task["stage"] = "done"
            task["error"] = "任务已停止"
            storage.write_task(task)
        raise
    except Exception as exc:
        task = storage.read_task(task_id) or task
        task["status"] = "error"
        task["stage"] = "done"
        task["error"] = str(exc)[:1500]
        task["finished_at"] = storage.now_iso()
        storage.write_task(task)
        storage.append_log(task_id, f"任务失败：{exc}")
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
        gc.collect()
        RUNNERS.pop(task_id, None)


def start(task: dict[str, Any], parsed: Optional[ParseResult] = None) -> Runner:
    runner = Runner()
    RUNNERS[str(task["id"])] = runner
    runner.task = asyncio.create_task(run_task(str(task["id"]), runner, parsed))
    return runner


async def stop_task(task_id: str, wait_seconds: float = 2.0) -> None:
    runner = RUNNERS.get(task_id)
    if runner is None:
        return
    runner.stop_event.set()
    runner.pause_event.clear()
    if runner.task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(runner.task), timeout=wait_seconds)
        except asyncio.TimeoutError:
            runner.task.cancel()
            await asyncio.gather(runner.task, return_exceptions=True)
        except Exception:
            pass
    RUNNERS.pop(task_id, None)


def mark_interrupted_tasks() -> int:
    changed = 0
    for task in storage.list_tasks():
        if task.get("status") in {"processing", "paused", "pending", "finalizing"}:
            task["status"] = "interrupted"
            task["stage"] = "done"
            task["error"] = "程序重启，任务已中断。可重新提交。"
            storage.write_task(task)
            changed += 1
    return changed
