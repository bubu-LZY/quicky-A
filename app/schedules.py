from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from . import storage


def _now() -> datetime:
    return datetime.now().astimezone()


def read_schedules() -> list[dict[str, Any]]:
    data = storage.read_json(storage.SCHEDULES_PATH, {"schedules": []})
    items = data.get("schedules") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def write_schedules(items: list[dict[str, Any]]) -> None:
    storage.write_json_atomic(storage.SCHEDULES_PATH, {"schedules": items})


def read_schedule(schedule_id: str) -> Optional[dict[str, Any]]:
    for item in read_schedules():
        if item.get("id") == schedule_id:
            return item
    return None


def _parse_time(value: Any) -> tuple[int, int]:
    match = re.match(r"^(\d{1,2}):(\d{2})$", str(value or "").strip())
    if not match:
        return 9, 0
    hour, minute = int(match.group(1)), int(match.group(2))
    return max(0, min(23, hour)), max(0, min(59, minute))


def normalize_weekdays(value: Any) -> list[int]:
    if value in (None, "", []):
        return []
    raw = value if isinstance(value, (list, tuple)) else re.split(r"[,\uff0c\s]+", str(value))
    days: list[int] = []
    for item in raw:
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if 1 <= day <= 7 and day not in days:
            days.append(day)
    return sorted(days)


def compute_next(schedule: dict[str, Any], now: Optional[datetime] = None) -> str:
    now = now or _now()
    mode = str(schedule.get("mode") or "daily")
    if mode == "interval":
        minutes = max(1, int(schedule.get("interval_minutes") or 60))
        base = now
        last = schedule.get("last_run_at")
        if last:
            try:
                parsed = datetime.fromisoformat(str(last))
                if parsed.tzinfo is None:
                    parsed = parsed.astimezone()
                base = max(now, parsed)
            except Exception:
                base = now
        return (base + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    hour, minute = _parse_time(schedule.get("daily_time"))
    weekdays = normalize_weekdays(schedule.get("weekdays"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    for _ in range(8):
        if not weekdays or candidate.isoweekday() in weekdays:
            break
        candidate = candidate + timedelta(days=1)
    return candidate.isoformat(timespec="seconds")


def due_schedules(now: Optional[datetime] = None) -> list[dict[str, Any]]:
    now = now or _now()
    due: list[dict[str, Any]] = []
    for item in read_schedules():
        if not item.get("enabled", True):
            continue
        next_run = item.get("next_run_at")
        if not next_run:
            continue
        try:
            target = datetime.fromisoformat(str(next_run))
            if target.tzinfo is None:
                target = target.astimezone()
        except Exception:
            continue
        if target <= now:
            due.append(item)
    return due


def public_schedule(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id", ""),
        "name": item.get("name", ""),
        "prompt": item.get("prompt", ""),
        "skill": item.get("skill", ""),
        "mode": item.get("mode", "daily"),
        "daily_time": item.get("daily_time", "09:00"),
        "weekdays": item.get("weekdays", []),
        "interval_minutes": item.get("interval_minutes", 60),
        "enabled": bool(item.get("enabled", True)),
        "last_run_at": item.get("last_run_at", ""),
        "last_status": item.get("last_status", ""),
        "last_error": item.get("last_error", ""),
        "last_conversation_id": item.get("last_conversation_id", ""),
        "next_run_at": item.get("next_run_at", ""),
        "created_at": item.get("created_at", ""),
        "updated_at": item.get("updated_at", ""),
    }
