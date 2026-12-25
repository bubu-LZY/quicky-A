from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from . import agent, schedules, storage

BACKEND_TASK: Optional[asyncio.Task[Any]] = None
RUNNING: dict[str, asyncio.Task[Any]] = {}
POLL_SECONDS = 10


def _update_schedule(schedule_id: str, **fields: Any) -> dict[str, Any]:
    items = schedules.read_schedules()
    target: Optional[dict[str, Any]] = None
    for item in items:
        if item.get("id") == schedule_id:
            item.update(fields)
            item["updated_at"] = storage.now_iso()
            target = item
            break
    if target is not None:
        schedules.write_schedules(items)
    return target or {}


def _mark_started(item: dict[str, Any]) -> dict[str, Any]:
    now = storage.now_iso()
    stamped = {**item, "last_run_at": now, "last_status": "running", "last_error": ""}
    stamped["next_run_at"] = schedules.compute_next(stamped)
    return _update_schedule(str(item["id"]), last_run_at=now, last_status="running", last_error="", next_run_at=stamped["next_run_at"])


async def _execute(item: dict[str, Any]) -> None:
    sid = str(item["id"])
    started = _mark_started(item)
    if not started:
        return
    try:
        result = await agent.run_scheduled(started)
        ok = bool(result.get("ok"))
        _update_schedule(
            sid,
            last_status="success" if ok else "error",
            last_error="" if ok else str(result.get("error") or "执行失败")[:500],
            last_conversation_id=str(result.get("conversation_id") or ""),
        )
    except asyncio.CancelledError:
        _update_schedule(sid, last_status="stopped", last_error="已停止")
        raise
    except Exception as exc:
        _update_schedule(sid, last_status="error", last_error=str(exc)[:500])
    finally:
        RUNNING.pop(sid, None)


def trigger(schedule: dict[str, Any]) -> bool:
    sid = str(schedule.get("id") or "")
    if not sid:
        return False
    existing = RUNNING.get(sid)
    if existing is not None and not existing.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    RUNNING[sid] = loop.create_task(_execute(schedule))
    return True


async def _loop() -> None:
    while True:
        try:
            for item in schedules.due_schedules():
                trigger(item)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(POLL_SECONDS)


def start() -> None:
    global BACKEND_TASK
    if BACKEND_TASK is not None and not BACKEND_TASK.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    BACKEND_TASK = loop.create_task(_loop())


async def stop() -> None:
    global BACKEND_TASK
    task = BACKEND_TASK
    BACKEND_TASK = None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
    for running in list(RUNNING.values()):
        running.cancel()
    RUNNING.clear()


def is_active() -> bool:
    return BACKEND_TASK is not None and not BACKEND_TASK.done()


def run_now(schedule_id: str) -> bool:
    item = schedules.read_schedule(schedule_id)
    if item is None:
        return False
    return trigger(item)


def status() -> dict[str, Any]:
    return {
        "loop_active": is_active(),
        "running_ids": [sid for sid, task in RUNNING.items() if not task.done()],
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
