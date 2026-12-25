from __future__ import annotations

import re
from typing import Any, Optional

from . import storage

DEFAULT_SKILLS: list[dict[str, str]] = [
    {
        "id": "quality-report",
        "name": "质检结果分析报告",
        "description": "读取跑批任务结果，统计成功率、字段分布与失败原因，生成带图表的 HTML 报告",
        "content": """执行步骤：
1. 调用 list_tasks 查看任务；若用户指定了任务 ID 则直接使用，否则选择最近完成的任务（status=completed）。
2. 调用 get_task 获取任务概览（模型、总行数、成功/失败、平均速度、是否双模型等）。
3. 调用 get_task_results 分页读取结果（每页 50 条，最多读取 500 条）；如有失败记录，调用 get_task_errors 获取失败原因。
4. 调用 run_python 编写并执行 Python 代码：
   - 使用标准库统计：总体成功率、各解析字段的取值分布（Top 10）、失败原因分类；若为双模型任务，统计两个模型结论一致与不一致的行数。
   - 在当前工作目录生成 report.html：内联 CSS + 手写 SVG 柱状图/环形图，展示关键指标、分布表格与典型样例；同时生成 report.md 摘要。
   - 代码不要依赖 pandas / numpy / matplotlib。
5. 用 Markdown 向用户汇报：关键结论（3-5 条）、报告与摘要文件链接（从 run_python 返回的 artifacts 中获取）。""",
    },
    {
        "id": "batch-assistant",
        "name": "表格跑批助手",
        "description": "从表格文件或对话数据发起批量质检任务，等待完成后汇总结果",
        "content": """执行步骤：
1. 若用户给了文件路径，调用 read_table 读取并确认列名与行数；若用户直接给出数据，调用 save_table 生成表格。
2. 调用 list_templates 查看可用模板；有合适模板则使用 template_id，否则与用户确认提示词与期望字段（可先给出建议）。
3. 调用 create_batch_task 发起任务（可指定 model、second_model、dual_model_enabled）。
4. 调用 wait_for_task 等待任务结束（超时后继续调用，直到结束）。
5. 调用 get_task_results 与 get_task_errors 汇总结果，用 Markdown 表格展示前 10 行与失败原因，并给出 Excel 下载地址。""",
    },
    {
        "id": "daily-report",
        "name": "每日质检日报",
        "description": "汇总最近跑批任务的结果，生成每日质检日报（HTML + Markdown）",
        "content": """执行步骤：
1. 调用 list_tasks 取最近 24 小时创建或完成的任务。
2. 对每个已完成任务调用 get_task 与 get_task_results（每任务最多 100 条），统计成功率与主要问题类型。
3. 调用 run_python 生成 daily_report.html（含概览表格与内联 SVG 分布图）与 daily_report.md。
4. 用 Markdown 汇报当日总体情况、风险提示与报告链接。""",
    },
]


def _slug(value: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(value or "").strip(), flags=re.UNICODE)
    return text.strip("_")[:60] or "skill"


def _parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    raw = str(text or "").replace("\r\n", "\n")
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---", 4)
    if end < 0:
        return {}, raw
    meta: dict[str, str] = {}
    for line in raw[4:end].split("\n"):
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    body = raw[end + 4 :]
    if body.startswith("\n"):
        body = body[1:]
    return meta, body


def _skill_from_path(path) -> Optional[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None
    meta, body = _parse_front_matter(text)
    stat = path.stat()
    return {
        "id": path.stem,
        "name": meta.get("name") or path.stem,
        "description": meta.get("description", ""),
        "content": body.strip(),
        "updated_at": meta.get("updated_at") or "",
        "mtime": stat.st_mtime,
    }


def _write_skill_file(skill_id: str, name: str, description: str, content: str) -> dict[str, Any]:
    import datetime

    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    safe_name = re.sub(r"[\r\n]+", " ", str(name or "")).strip()
    safe_desc = re.sub(r"[\r\n]+", " ", str(description or "")).strip()
    body = (
        "---\n"
        f"name: {safe_name}\n"
        f"description: {safe_desc}\n"
        f"updated_at: {now}\n"
        "---\n"
        f"{str(content or '').strip()}\n"
    )
    path = storage.SKILLS_DIR / f"{skill_id}.md"
    path.write_text(body, encoding="utf-8")
    return {
        "id": skill_id,
        "name": safe_name,
        "description": safe_desc,
        "content": str(content or "").strip(),
        "updated_at": now,
    }


def ensure_default_skills() -> None:
    storage.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    existing = {p.stem for p in storage.SKILLS_DIR.glob("*.md")}
    for item in DEFAULT_SKILLS:
        if item["id"] in existing:
            continue
        _write_skill_file(item["id"], item["name"], item["description"], item["content"])


def list_skills() -> list[dict[str, Any]]:
    ensure_default_skills()
    items: list[dict[str, Any]] = []
    for path in sorted(storage.SKILLS_DIR.glob("*.md")):
        skill = _skill_from_path(path)
        if not skill:
            continue
        items.append({
            "id": skill["id"],
            "name": skill["name"],
            "description": skill["description"],
            "updated_at": skill["updated_at"],
            "size": len(skill["content"]),
        })
    items.sort(key=lambda item: item["id"])
    return items


def read_skill(key: str) -> Optional[dict[str, Any]]:
    ensure_default_skills()
    target = str(key or "").strip()
    if not target:
        return None
    for path in storage.SKILLS_DIR.glob("*.md"):
        skill = _skill_from_path(path)
        if not skill:
            continue
        if skill["id"] == target or skill["name"] == target or skill["id"] == _slug(target):
            return skill
    return None


def save_skill(name: str, description: str, content: str, skill_id: str = "") -> dict[str, Any]:
    ensure_default_skills()
    clean_name = str(name or "").strip()[:120]
    if not clean_name:
        raise ValueError("请填写技能名称")
    sid = _slug(skill_id or clean_name)
    return _write_skill_file(sid, clean_name, str(description or "").strip()[:300], str(content or ""))


def delete_skill(skill_id: str) -> bool:
    target = _slug(skill_id)
    path = storage.SKILLS_DIR / f"{target}.md"
    if not path.exists():
        return False
    path.unlink()
    return True


def skill_prompt_summary() -> str:
    items = list_skills()
    if not items:
        return "（暂无技能）"
    return "\n".join(f"- {item['name']}（id: {item['id']}）：{item['description'] or '无描述'}" for item in items)
