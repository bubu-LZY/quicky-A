from __future__ import annotations

import datetime
import io
import re
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Optional

from . import storage

# 旧版本曾经内置过的技能 id：不再内置技能，启动时会清理这些历史遗留文件
LEGACY_BUILTIN_IDS = ("quality-report", "batch-assistant", "daily-report")

MAX_PACKAGE_BYTES = 100 * 1024 * 1024
MAX_SKILL_FILES = 500
MAX_SKILL_BYTES = 80 * 1024 * 1024
MAX_EXTRACT_BYTES = 300 * 1024 * 1024

TEXT_SUFFIXES = {
    "", ".md", ".markdown", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".csv", ".tsv",
    ".py", ".js", ".mjs", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".xml", ".toml",
    ".ini", ".cfg", ".conf", ".sh", ".bat", ".ps1", ".cmd", ".sql", ".r", ".rb", ".go",
    ".java", ".c", ".h", ".cpp", ".hpp", ".rs", ".env", ".gitignore", ".dockerfile",
}

SKIP_NAMES = {"__MACOSX", "__pycache__", ".DS_Store", "Thumbs.db", "desktop.ini", ".git"}


def _slug(value: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(value or "").strip(), flags=re.UNICODE)
    text = text.strip("_")[:60]
    return text or "skill"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _iso_from_ts(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


# ── SKILL.md 解析 ─────────────────────────────────────────────────────

def _parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    raw = str(text or "").replace("\r\n", "\n")
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---", 4)
    if end < 0:
        return {}, raw
    meta: dict[str, str] = {}
    current_key = ""
    for line in raw[4:end].split("\n"):
        if not line.strip():
            continue
        if line[:1] in {" ", "\t"} and current_key:
            meta[current_key] = (meta.get(current_key, "") + " " + line.strip()).strip()
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            current_key = key.strip().lower()
            meta[current_key] = value.strip().strip('"').strip("'")
    body = raw[end + 4 :]
    if body.startswith("\n"):
        body = body[1:]
    return meta, body


def _build_skill_md(name: str, description: str, body: str) -> str:
    safe_name = re.sub(r"[\r\n]+", " ", str(name or "")).strip()
    safe_desc = re.sub(r"[\r\n]+", " ", str(description or "")).strip()
    return (
        "---\n"
        f"name: {safe_name}\n"
        f"description: {safe_desc}\n"
        "---\n"
        f"{str(body or '').strip()}\n"
    )


def _first_paragraph(body: str) -> str:
    for block in re.split(r"\n\s*\n", str(body or "")):
        line = " ".join(part.strip() for part in block.splitlines() if part.strip())
        line = re.sub(r"^[#>\-\*\s]+", "", line).strip()
        if line:
            return line[:200]
    return ""


def _skip_rel(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return True
    if any(part in SKIP_NAMES or part.startswith(".") for part in parts):
        return True
    return rel.name in {"Thumbs.db", "desktop.ini"}


def _clean_rel(value: Any) -> str:
    text = str(value or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    if not text:
        raise ValueError("请提供技能包内的文件路径")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("文件路径不能包含 ..")
    if parts and ":" in parts[0]:
        raise ValueError("文件路径不合法")
    return "/".join(parts)


# ── 读取技能 ──────────────────────────────────────────────────────────

def _read_skill_dir(path: Path) -> Optional[dict[str, Any]]:
    md = None
    for candidate in (path / "SKILL.md", path / "skill.md"):
        if candidate.is_file():
            md = candidate
            break
    if md is None:
        return None
    try:
        text = md.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    meta, body = _parse_front_matter(text)
    files: list[dict[str, Any]] = []
    total = 0
    for item in sorted(p for p in path.rglob("*") if p.is_file()):
        rel = item.relative_to(path)
        if _skip_rel(rel):
            continue
        try:
            size = item.stat().st_size
        except OSError:
            size = 0
        total += size
        files.append({"path": rel.as_posix(), "size": size})
    try:
        mtime = md.stat().st_mtime
    except OSError:
        mtime = 0.0
    return {
        "id": path.name,
        "name": meta.get("name") or path.name,
        "description": meta.get("description", ""),
        "content": body.strip(),
        "files": files,
        "file_count": len(files),
        "size": total,
        "source": "package",
        "updated_at": _iso_from_ts(mtime) if mtime else "",
        "path": str(path),
    }


def _read_legacy(md: Path) -> Optional[dict[str, Any]]:
    try:
        text = md.read_text(encoding="utf-8", errors="ignore")
        size = md.stat().st_size
        mtime = md.stat().st_mtime
    except OSError:
        return None
    meta, body = _parse_front_matter(text)
    return {
        "id": md.stem,
        "name": meta.get("name") or md.stem,
        "description": meta.get("description", ""),
        "content": body.strip(),
        "files": [{"path": "SKILL.md", "size": size}],
        "file_count": 1,
        "size": size,
        "source": "legacy",
        "updated_at": _iso_from_ts(mtime),
        "path": str(md),
    }


def _public_skill(item: dict[str, Any], with_content: bool = False) -> dict[str, Any]:
    payload = {
        "id": item.get("id", ""),
        "name": item.get("name", ""),
        "description": item.get("description", ""),
        "file_count": item.get("file_count", 0),
        "size": item.get("size", 0),
        "source": item.get("source", "package"),
        "updated_at": item.get("updated_at", ""),
    }
    if with_content:
        payload["content"] = item.get("content", "")
        payload["files"] = item.get("files", [])
        payload["path"] = item.get("path", "")
    return payload


def migrate_legacy() -> int:
    """清理旧版本内置技能文件；不创建任何内置技能。"""
    storage.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    removed = 0
    for sid in LEGACY_BUILTIN_IDS:
        legacy = storage.SKILLS_DIR / f"{sid}.md"
        if legacy.exists() and not (storage.SKILLS_DIR / sid).exists():
            try:
                legacy.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def list_skills() -> list[dict[str, Any]]:
    storage.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(storage.SKILLS_DIR.iterdir(), key=lambda p: p.name.lower()):
        if path.is_dir():
            item = _read_skill_dir(path)
            if item:
                items.append(_public_skill(item))
                seen.add(item["id"])
        elif path.suffix.lower() == ".md":
            item = _read_legacy(path)
            if item and item["id"] not in seen:
                items.append(_public_skill(item))
                seen.add(item["id"])
    items.sort(key=lambda item: item["id"].lower())
    return items


def read_skill(key: str) -> Optional[dict[str, Any]]:
    target = str(key or "").strip()
    if not target:
        return None
    storage.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    slug = _slug(target)
    best: Optional[dict[str, Any]] = None
    for path in sorted(storage.SKILLS_DIR.iterdir(), key=lambda p: p.name.lower()):
        if path.is_dir():
            item = _read_skill_dir(path)
        elif path.suffix.lower() == ".md":
            item = _read_legacy(path)
        else:
            continue
        if not item:
            continue
        if item["id"] == target or item["id"] == slug or item["name"] == target:
            return item
        if best is None and (item["name"].lower() == target.lower() or item["id"].lower() == slug.lower()):
            best = item
    return best


def skill_root(key: str) -> Path:
    item = read_skill(key)
    if item is None:
        raise ValueError(f"技能不存在：{key}，可先调用 list_skills 查看已安装的技能")
    if item.get("source") == "legacy":
        raise ValueError("该技能是旧版单文件技能，请重新导入为技能包（zip，含 SKILL.md 及可选脚本/资料）")
    return Path(item["path"])


def skill_file_path(key: str, rel_path: Any) -> Path:
    item = read_skill(key)
    if item is None:
        raise ValueError(f"技能不存在：{key}，可先调用 list_skills 查看已安装的技能")
    rel = _clean_rel(rel_path)
    if item.get("source") == "legacy":
        path = Path(item["path"])
        if rel.lower() in {"skill.md", path.name.lower()}:
            return path
        raise ValueError("该技能是旧版单文件技能，不包含其他文件；请导入技能包（zip）")
    root = Path(item["path"]).resolve()
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("文件路径不能超出技能目录")
    if not target.exists() or not target.is_file():
        available = "、".join(f["path"] for f in item.get("files", [])[:20]) or "无"
        raise ValueError(f"技能包中不存在文件：{rel}（可用文件：{available}）")
    return target


def read_skill_file(key: str, rel_path: Any, max_chars: int = 12000) -> dict[str, Any]:
    target = skill_file_path(key, rel_path)
    rel = _clean_rel(rel_path)
    if target.suffix.lower() == ".md" and target.stem.lower() == "skill":
        rel = "SKILL.md"
    size = target.stat().st_size
    suffix = target.suffix.lower()
    if suffix.lower() not in TEXT_SUFFIXES:
        return {
            "path": rel,
            "size": size,
            "binary": True,
            "truncated": False,
            "content": "",
            "note": "这是二进制文件，无法直接以文本读取。可以在 run_python / run_skill_script 中通过环境变量 SKILL_DIR 拼接相对路径访问。",
        }
    text = target.read_text(encoding="utf-8", errors="ignore")
    limit = max(200, min(60000, int(max_chars or 12000)))
    return {
        "path": rel,
        "size": size,
        "binary": False,
        "truncated": len(text) > limit,
        "content": text[:limit],
    }


# ── 写入与删除 ────────────────────────────────────────────────────────

def save_skill(name: str, description: str, content: str, skill_id: str = "") -> dict[str, Any]:
    """新建或更新一个技能包（只写 SKILL.md，不删除包内已有文件）。"""
    storage.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    clean_name = str(name or "").strip()[:120]
    if not clean_name:
        raise ValueError("请填写技能名称")
    sid = _slug(skill_id or clean_name)
    directory = storage.SKILLS_DIR / sid
    # 如果目录被其他同名文件占用（例如旧版单文件技能），改用不冲突的 id
    legacy = storage.SKILLS_DIR / f"{sid}.md"
    if not skill_id and legacy.exists() and not directory.exists():
        sid = f"{sid}_skill"
        directory = storage.SKILLS_DIR / sid
    directory.mkdir(parents=True, exist_ok=True)
    text = _build_skill_md(clean_name, str(description or "").strip()[:300], str(content or ""))
    (directory / "SKILL.md").write_text(text, encoding="utf-8")
    item = read_skill(sid)
    return _public_skill(item or {"id": sid, "name": clean_name, "description": description}, with_content=True)


def delete_skill(skill_id: str) -> bool:
    target = str(skill_id or "").strip()
    if not target:
        return False
    directory = storage.SKILLS_DIR / _slug(target)
    if directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)
        return True
    legacy = storage.SKILLS_DIR / f"{_slug(target)}.md"
    if legacy.exists():
        try:
            legacy.unlink()
            return True
        except OSError:
            return False
    return False


# ── 技能包导入（解压 zip / tar.gz）────────────────────────────────────

def _extract_zip(data: bytes, root: Path) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 zip 文件")
    total = 0
    count = 0
    with zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            rel = Path(name)
            if rel.is_absolute() or any(part == ".." for part in rel.parts) or (rel.parts and ":" in rel.parts[0]):
                raise ValueError(f"技能包内含非法路径：{name}")
            if _skip_rel(rel):
                continue
            count += 1
            total += max(0, info.file_size)
            if count > MAX_SKILL_FILES * 2 or total > MAX_EXTRACT_BYTES:
                raise ValueError("技能包内文件过多或解压后体积过大")
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _extract_tar(data: bytes, root: Path) -> None:
    try:
        tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
    except tarfile.TarError:
        raise ValueError("不是有效的 tar 压缩包")
    total = 0
    count = 0
    with tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name.replace("\\", "/")
            rel = Path(name)
            if rel.is_absolute() or any(part == ".." for part in rel.parts) or (rel.parts and ":" in rel.parts[0]):
                raise ValueError(f"技能包内含非法路径：{name}")
            if _skip_rel(rel):
                continue
            count += 1
            total += max(0, member.size)
            if count > MAX_SKILL_FILES * 2 or total > MAX_EXTRACT_BYTES:
                raise ValueError("技能包内文件过多或解压后体积过大")
            src = tf.extractfile(member)
            if src is None:
                continue
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _find_skill_md(root: Path) -> Optional[Path]:
    candidates = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name.lower() != "skill.md":
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        candidates.append(path)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))
    return candidates[0]


def import_skill_package(file_name: str, data: bytes) -> dict[str, Any]:
    """解析上传的技能包（zip / tar.gz），解压到 SKILLS_DIR/<id>/ 并返回技能详情。"""
    if not data:
        raise ValueError("技能包内容为空")
    if len(data) > MAX_PACKAGE_BYTES:
        raise ValueError("技能包过大（最大 100MB）")
    lower_name = str(file_name or "").lower()
    with tempfile.TemporaryDirectory(prefix="qxiao_skill_") as tmp:
        extract_root = Path(tmp) / "extract"
        extract_root.mkdir(parents=True, exist_ok=True)
        if zipfile.is_zipfile(io.BytesIO(data)):
            _extract_zip(data, extract_root)
        elif lower_name.endswith((".tar", ".tar.gz", ".tgz")):
            _extract_tar(data, extract_root)
        else:
            raise ValueError("仅支持 .zip 或 .tar.gz 格式的技能包（包内需包含 SKILL.md）")
        skill_md = _find_skill_md(extract_root)
        if skill_md is None:
            raise ValueError("技能包中未找到 SKILL.md（技能说明文件，可带 name / description 的 front-matter）")
        src_root = skill_md.parent
        raw = skill_md.read_text(encoding="utf-8", errors="ignore")
        meta, body = _parse_front_matter(raw)
        folder_name = src_root.name if src_root != extract_root else Path(str(file_name or "skill")).name
        folder_name = re.sub(r"\.(zip|tar\.gz|tgz|tar)$", "", folder_name, flags=re.IGNORECASE) or "skill"
        name = (meta.get("name") or folder_name).strip()[:120] or "技能"
        description = (meta.get("description") or _first_paragraph(body)).strip()[:300]
        # 优先用 SKILL.md 显式 id，否则用技能包目录名 / 压缩包文件名，保证 id 稳定可预期
        sid = _slug(meta.get("id") or folder_name)
        replaced = (storage.SKILLS_DIR / sid).exists()

        files: list[tuple[Path, Path]] = []
        total = 0
        for path in sorted(src_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(src_root)
            if _skip_rel(rel):
                continue
            total += path.stat().st_size
            if len(files) >= MAX_SKILL_FILES or total > MAX_SKILL_BYTES:
                raise ValueError("技能包内文件过多或体积过大（最多 500 个文件 / 80MB）")
            files.append((path, rel))

        dest = storage.SKILLS_DIR / sid
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        for src, rel in files:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)

        # 缺少 name / description 时补全 front-matter，便于列表展示与自动匹配
        if not meta.get("name") or not meta.get("description") or meta.get("name") != name:
            (dest / "SKILL.md").write_text(_build_skill_md(name, description, body), encoding="utf-8")
        item = read_skill(sid)
        if item is None:
            raise ValueError("技能导入失败")
        detail = _public_skill(item, with_content=True)
        detail["replaced"] = replaced
        return detail


def skill_prompt_summary() -> str:
    items = list_skills()
    if not items:
        return "（当前没有安装任何技能；用户可在“技能”弹窗中导入 .zip 技能包）"
    lines = []
    for item in items:
        desc = item.get("description") or "无描述"
        lines.append(f"- {item['name']}（id: {item['id']}，{item.get('file_count', 1)} 个文件）：{desc}")
    return "\n".join(lines)
