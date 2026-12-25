"""把模型返回文本解析成结构化字段，并导出 Excel。"""
from __future__ import annotations

import ast
import csv
import json
import re
from pathlib import Path
from typing import Any, Optional

MAX_FIELDS = 200
MAX_FIELD_NAME = 80


def _strip_fences(text: str) -> str:
    raw = str(text or "").strip().lstrip("\ufeff")
    if raw.startswith("```") or raw.startswith("~~~"):
        lines = raw.splitlines()
        fence = lines[0].strip()[:3]
        body = lines[1:]
        if body and body[-1].strip().startswith(fence):
            body = body[:-1]
        raw = "\n".join(body).strip()
    return raw


def _extract_balanced(text: str, open_ch: str, close_ch: str) -> Optional[str]:
    start = text.find(open_ch)
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _repair_json(text: str) -> str:
    # 去掉尾随逗号（不处理字符串内部）
    text = re.sub(r",\s*([}\]])", r"\1", text)
    # 常见的中文引号被误用为 JSON 边界
    if text and not text.lstrip().startswith(("{", "[")):
        return text
    return text


def _loads_json(text: str) -> Any:
    for candidate in (text, _repair_json(text)):
        try:
            return json.loads(candidate)
        except Exception:
            pass
    try:
        return ast.literal_eval(text)
    except Exception:
        return None


def _normalize_short_value(value: str) -> str:
    if not value:
        return value
    if len(value) > 20 or "\n" in value or "\r" in value:
        return value
    inner = value.strip()
    if re.search(r"[。！？!?]", inner[:-1] if inner else inner):
        return value
    return re.sub(
        r'^[\s\u3000\.,，。、；;：:！!？?…·""\'\'「」【】《》（）()\[\]{}\-—~～]+|'
        r'[\s\u3000\.,，。、；;：:！!？?…·""\'\'「」【】《》（）()\[\]{}\-—~～]+$',
        "",
        inner,
    ) or value


def _normalize_spaces(value: str) -> str:
    if not value or len(value) > 30:
        return value
    normalized = re.sub(r"[\s\u3000]+", " ", value).strip()
    normalized = re.sub(r"([\u4e00-\u9fff\u3400-\u4dbf])\s+(\d)", r"\1\2", normalized)
    normalized = re.sub(r"(\d)\s+([\u4e00-\u9fff\u3400-\u4dbf])", r"\1\2", normalized)
    normalized = re.sub(r"([\u4e00-\u9fff\u3400-\u4dbf])\s+([\u4e00-\u9fff\u3400-\u4dbf])", r"\1\2", normalized)
    return normalized


def _value_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _flatten(data: dict, prefix: str = "", depth: int = 0) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        name = str(key).strip()
        if not name:
            continue
        name = re.sub(r"\s+", " ", name)[:MAX_FIELD_NAME]
        full = f"{prefix}.{name}" if prefix else name
        if isinstance(value, dict) and depth == 0:
            out.update(_flatten(value, full, depth + 1))
        else:
            out[full] = _normalize_spaces(_normalize_short_value(_value_to_text(value)))
        if len(out) >= MAX_FIELDS:
            break
    return out


def _unwrap_payload(data: Any) -> Any:
    """处理 {"text": "{...}"}、{"result": {...}} 之类的常见包装。"""
    for _ in range(3):
        if not isinstance(data, dict):
            break
        if len(data) != 1:
            break
        key, value = next(iter(data.items()))
        if str(key).lower() not in {"text", "result", "output", "content", "data", "answer", "response"}:
            break
        if isinstance(value, str):
            inner = _strip_fences(value.strip())
            parsed = _loads_json(inner)
            if isinstance(parsed, (dict, list)):
                data = parsed
                continue
        if isinstance(value, (dict, list)):
            data = value
            continue
        break
    return data


def _parse_markdown_table(text: str) -> dict[str, str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for i in range(len(lines) - 1):
        if not (lines[i].startswith("|") and lines[i + 1].startswith("|")):
            continue
        separator = lines[i + 1]
        if not re.match(r"^\|?\s*:?-{2,}", separator.replace("|", " | ").strip()):
            if not re.search(r"\|\s*:?-{2,}", separator):
                continue
        header = [c.strip() for c in lines[i].strip("|").split("|")]
        rows = []
        for line in lines[i + 2:]:
            if not line.startswith("|"):
                break
            rows.append([c.strip() for c in line.strip("|").split("|")])
        if not header or not rows:
            continue
        if len(header) == 2 and header[0] in {"字段", "字段名", "key", "Key"}:
            fields = {}
            for row in rows:
                if len(row) >= 2 and row[0]:
                    fields[row[0]] = _normalize_short_value(row[1])
            if fields:
                return fields
        first = rows[0]
        fields = {}
        for idx, name in enumerate(header):
            if name and idx < len(first):
                fields[name] = _normalize_short_value(first[idx])
        if fields:
            return fields
    return {}


def _parse_key_value_lines(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^[\d\u2460-\u2473]+[\.\u3001\)\uff09]\s*", "", s)
        s = re.sub(r"^[-*\u2022]\s+", "", s)
        sep = None
        for candidate in ("：", ":", "=", "=>"):
            if candidate in s:
                sep = candidate
                break
        if sep is None:
            continue
        left, right = s.split(sep, 1)
        key = re.sub(r"\*\*(.+?)\*\*", r"\1", left.strip().strip('"').strip("'")).strip()
        value = right.strip().strip('"').strip("'").strip()
        if not key or len(key) > MAX_FIELD_NAME:
            continue
        if key in fields and fields[key]:
            continue
        fields[key] = _normalize_spaces(_normalize_short_value(value))
        if len(fields) >= MAX_FIELDS:
            break
    return fields


def parse_model_output(text: str) -> tuple[dict[str, str], str]:
    """返回 (字段字典, 解析方式)。解析方式用于界面提示：json / markdown / lines / raw。"""
    raw = _strip_fences(text)
    if not raw:
        return {}, "raw"

    # 1) 直接 JSON
    data = _loads_json(raw)
    if data is None:
        # 2) 从文本中截取 JSON
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            fragment = _extract_balanced(raw, open_ch, close_ch)
            if fragment:
                data = _loads_json(fragment)
                if data is not None:
                    break
    if data is not None:
        data = _unwrap_payload(data)
        if isinstance(data, dict):
            fields = _flatten(data)
            if fields:
                return fields, "json"
        elif isinstance(data, list):
            dicts = [item for item in data if isinstance(item, dict)]
            if len(dicts) == 1:
                fields = _flatten(dicts[0])
                if fields:
                    return fields, "json"
            if dicts and all(len(d) == 2 for d in dicts):
                kv: dict[str, str] = {}
                for item in dicts:
                    values = list(item.values())
                    key, value = _value_to_text(values[0]), _value_to_text(values[1])
                    if key.strip():
                        kv[key.strip()] = _normalize_short_value(value)
                if kv:
                    return kv, "json"

    # 3) Markdown 表格
    fields = _parse_markdown_table(raw)
    if fields:
        return fields, "markdown"

    # 4) 逐行 key: value
    fields = _parse_key_value_lines(raw)
    if fields:
        return fields, "lines"

    return {}, "raw"


def _order_fields(fields: dict[str, str], expected_fields: list[str] | None) -> dict[str, str]:
    if not expected_fields:
        return fields
    ordered: dict[str, str] = {}
    for name in expected_fields:
        name = str(name).strip()
        if name:
            ordered[name] = fields.get(name, "")
    for key, value in fields.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def parse_result_record(record: dict, expected_fields: list[str] | None = None) -> dict[str, Any]:
    status = record.get("status", "error")
    raw_text = str(record.get("analysis", "") or "")
    fields, method = parse_model_output(raw_text) if status == "completed" else ({}, "raw")
    fields = _order_fields(fields, expected_fields)
    status_b = record.get("status_b")
    raw_text_b = str(record.get("analysis_b", "") or "")
    if status_b:
        fields_b, method_b = parse_model_output(raw_text_b) if status_b == "completed" else ({}, "raw")
        fields_b = _order_fields(fields_b, expected_fields)
    else:
        fields_b, method_b = {}, "raw"
    return {
        "row_index": record.get("row_index", 0),
        "status": status,
        "fields": fields,
        "parse_method": method,
        "analysis": raw_text,
        "error": record.get("error", ""),
        "status_b": status_b or "",
        "fields_b": fields_b,
        "parse_method_b": method_b,
        "analysis_b": raw_text_b,
        "error_b": record.get("error_b", ""),
        "original": record.get("original", {}),
        "elapsed": record.get("elapsed", 0),
    }


def scan_jsonl(jsonl_path: Path) -> tuple[list[str], dict[str, int], int]:
    """扫描结果文件，返回解析字段顺序、状态计数、记录数。"""
    fields: dict[str, None] = {}
    stats = {"completed": 0, "error": 0}
    count = 0
    if not jsonl_path.exists():
        return [], stats, 0
    with jsonl_path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except Exception:
                continue
            count += 1
            status = record.get("status", "error")
            stats[status] = stats.get(status, 0) + 1
            if status != "completed":
                continue
            record_fields, _ = parse_model_output(str(record.get("analysis", "") or ""))
            for key in record_fields:
                if len(fields) >= MAX_FIELDS:
                    break
                fields.setdefault(key, None)
    return list(fields.keys()), stats, count


def scan_jsonl_dual(jsonl_path: Path) -> tuple[list[str], list[str], dict[str, int], int]:
    """双模型结果扫描：返回 (模型1字段, 模型2字段, 状态计数, 记录数)。"""
    fields_a: dict[str, None] = {}
    fields_b: dict[str, None] = {}
    stats: dict[str, int] = {"completed": 0, "error": 0, "completed_b": 0, "error_b": 0}
    count = 0
    if not jsonl_path.exists():
        return [], [], stats, 0
    with jsonl_path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except Exception:
                continue
            count += 1
            status = record.get("status", "error")
            stats[status] = stats.get(status, 0) + 1
            if status == "completed":
                record_fields, _ = parse_model_output(str(record.get("analysis", "") or ""))
                for key in record_fields:
                    if len(fields_a) >= MAX_FIELDS:
                        break
                    fields_a.setdefault(key, None)
            status_b = record.get("status_b")
            if status_b:
                stats[f"{status_b}_b"] = stats.get(f"{status_b}_b", 0) + 1
                if status_b == "completed":
                    record_fields_b, _ = parse_model_output(str(record.get("analysis_b", "") or ""))
                    for key in record_fields_b:
                        if len(fields_b) >= MAX_FIELDS:
                            break
                        fields_b.setdefault(key, None)
    return list(fields_a.keys()), list(fields_b.keys()), stats, count


def _unique_header(base: str, used: set[str], suffix: str = "（解析）") -> str:
    if base not in used:
        return base
    candidate = f"{base}{suffix}"
    index = 2
    while candidate in used:
        candidate = f"{base}{suffix}{index}"
        index += 1
    return candidate


def output_headers(columns: list[str], parsed_fields: list[str], include_raw: bool = True) -> list[tuple[str, str, str]]:
    """返回 (类型, key, 表头)。类型：original / status / parsed / raw / error。

    原始列、系统列与解析字段彼此重名时自动加后缀，避免导出后出现同名两列。
    """
    used: set[str] = set()
    headers: list[tuple[str, str, str]] = []
    for col in columns:
        header = _unique_header(str(col), used)
        used.add(header)
        headers.append(("original", col, header))
    status_header = _unique_header("分析状态", used, "（系统）")
    used.add(status_header)
    headers.append(("status", "__status__", status_header))
    for key in parsed_fields:
        header = _unique_header(key, used)
        used.add(header)
        headers.append(("parsed", key, header))
    if include_raw:
        for kind, key, base in (
            ("raw", "__raw__", "原始返回"),
            ("error", "__error__", "错误信息"),
            ("method", "__method__", "结果解析方式"),
        ):
            header = _unique_header(base, used, "（系统）")
            used.add(header)
            headers.append((kind, key, header))
    return headers


def _merge_fields(parsed_fields: list[str], expected_fields: list[str] | None) -> list[str]:
    if not expected_fields:
        return parsed_fields[:MAX_FIELDS]
    merged: list[str] = []
    for name in expected_fields:
        name = str(name).strip()
        if name and name not in merged:
            merged.append(name)
    for name in parsed_fields:
        if name not in merged:
            merged.append(name)
    return merged[:MAX_FIELDS]


def output_headers_dual(
    columns: list[str],
    fields_a: list[str],
    fields_b: list[str],
    model_b: str = "",
    include_raw: bool = True,
) -> list[tuple[str, str, str]]:
    """双模型结果表头。模型 2 的字段统一加后缀，避免与模型 1 重名。"""
    used: set[str] = set()
    headers: list[tuple[str, str, str]] = []

    def add(kind: str, key: str, base: str, suffix: str = "（解析）") -> None:
        header = _unique_header(base, used, suffix)
        used.add(header)
        headers.append((kind, key, header))

    tag = f"（{model_b}）" if model_b else "（模型2）"
    for col in columns:
        add("original", col, str(col))
    add("status", "__status__", "分析状态", "（系统）")
    for key in fields_a:
        add("parsed", key, key)
    add("status_b", "__status_b__", f"分析状态{tag}", "（系统）")
    for key in fields_b:
        add("parsed_b", key, f"{key}{tag}")
    if include_raw:
        for kind, key, base in (
            ("raw", "__raw__", "原始返回"),
            ("error", "__error__", "错误信息"),
            ("method", "__method__", "结果解析方式"),
            ("raw_b", "__raw_b__", f"原始返回{tag}"),
            ("error_b", "__error_b__", f"错误信息{tag}"),
            ("method_b", "__method_b__", f"结果解析方式{tag}"),
        ):
            add(kind, key, base, "（系统）")
    return headers


def _write_summary_sheet(workbook: Any, task_info: dict[str, Any], stats: dict[str, int], fields: list[str]) -> None:
    ws = workbook.add_worksheet("运行概览")
    title_fmt = workbook.add_format({"bold": True, "font_size": 16, "font_color": "#1d1d1f"})
    label_fmt = workbook.add_format({"bold": True, "font_color": "#6e6e73", "bg_color": "#f5f5f7"})
    value_fmt = workbook.add_format({"text_wrap": True, "valign": "top"})
    ws.set_column(0, 0, 18)
    ws.set_column(1, 1, 90)
    ws.write(0, 0, "批次分析结果", title_fmt)
    dual = bool(task_info.get("second_model"))
    rows = [
        ("任务文件", task_info.get("file_name", "")),
        ("工作表", task_info.get("sheet", "")),
        ("模型", task_info.get("model", "")),
    ]
    if dual:
        rows.append(("模型 2", task_info.get("second_model", "")))
    rows.extend([
        ("API 地址", task_info.get("base_url", "")),
        ("总行数", task_info.get("total", 0)),
        ("成功", stats.get("completed", 0)),
        ("失败", stats.get("error", 0)),
    ])
    if dual:
        rows.extend([
            ("成功（模型 2）", stats.get("completed_b", 0)),
            ("失败（模型 2）", stats.get("error_b", 0)),
        ])
    rows.extend([
        ("开始时间", task_info.get("started_at", "")),
        ("完成时间", task_info.get("finished_at", "")),
        ("解析字段", "、".join(fields) if fields else "（模型未输出结构化字段）"),
        ("提示词", task_info.get("prompt", "")),
    ])
    for idx, (label, value) in enumerate(rows, start=2):
        ws.write(idx, 0, label, label_fmt)
        ws.write(idx, 1, value, value_fmt)
    ws.write(len(rows) + 3, 0, "说明", label_fmt)
    ws.write(len(rows) + 3, 1, "“分析状态”为“成功”表示该行模型调用成功；失败行可在“错误信息”列查看原因。", value_fmt)


def export_excel(
    jsonl_path: Path,
    columns: list[str],
    output_path: Path,
    task_info: dict[str, Any],
    expected_fields: list[str] | None = None,
    dual_enabled: bool = False,
    second_model: str = "",
) -> dict[str, Any]:
    import xlsxwriter

    if dual_enabled:
        fields_a, fields_b, stats, count = scan_jsonl_dual(jsonl_path)
        fields_a = _merge_fields(fields_a, expected_fields)
        fields_b = _merge_fields(fields_b, expected_fields)
        headers = output_headers_dual(columns, fields_a, fields_b, second_model, include_raw=True)
    else:
        parsed_fields, stats, count = scan_jsonl(jsonl_path)
        parsed_fields = _merge_fields(parsed_fields, expected_fields)
        fields_a = fields_b = []
        headers = output_headers(columns, parsed_fields, include_raw=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook = xlsxwriter.Workbook(str(output_path), {"constant_memory": True, "in_memory": False})
    try:
        ws = workbook.add_worksheet("分析结果")
        header_fmt = workbook.add_format({
            "bold": True, "font_color": "#ffffff", "bg_color": "#ea6a0c",
            "border": 0, "valign": "vcenter",
        })
        status_fmt = {
            "completed": workbook.add_format({"bg_color": "#e8f8ee", "font_color": "#1d6b3a"}),
            "error": workbook.add_format({"bg_color": "#fdecec", "font_color": "#a12622"}),
        }
        wrap_fmt = workbook.add_format({"text_wrap": False, "valign": "top"})
        raw_fmt = workbook.add_format({"text_wrap": False, "valign": "top", "font_color": "#6e6e73"})
        for idx, (_, _, header) in enumerate(headers):
            ws.write(0, idx, header, header_fmt)
        ws.freeze_panes(1, 0)
        ws.autofilter(0, 0, max(count, 1), max(len(headers) - 1, 0))
        widths = [min(max(len(h) * 1.6 + 4, 10), 40) for _, _, h in headers]
        for idx, width in enumerate(widths):
            ws.set_column(idx, idx, width)

        if jsonl_path.exists():
            with jsonl_path.open("r", encoding="utf-8", errors="ignore") as f:
                out_row = 1
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    parsed = parse_result_record(record, expected_fields)
                    original = parsed["original"] if isinstance(parsed["original"], dict) else {}
                    for col_idx, (kind, key, _) in enumerate(headers):
                        fmt = wrap_fmt
                        if kind == "original":
                            value = original.get(key, "")
                        elif kind == "status":
                            value = "成功" if parsed["status"] == "completed" else "失败"
                            fmt = status_fmt.get(parsed["status"], wrap_fmt)
                        elif kind == "parsed":
                            value = parsed["fields"].get(key, "")
                        elif kind == "status_b":
                            value = "成功" if parsed["status_b"] == "completed" else "失败"
                            fmt = status_fmt.get(parsed["status_b"], wrap_fmt)
                        elif kind == "parsed_b":
                            value = parsed["fields_b"].get(key, "")
                        elif kind == "raw":
                            value = parsed["analysis"]
                            fmt = raw_fmt
                        elif kind == "error":
                            value = parsed["error"]
                            fmt = status_fmt["error"] if parsed["status"] != "completed" else wrap_fmt
                        elif kind == "raw_b":
                            value = parsed["analysis_b"]
                            fmt = raw_fmt
                        elif kind == "error_b":
                            value = parsed["error_b"]
                            fmt = status_fmt["error"] if parsed["status_b"] != "completed" else wrap_fmt
                        elif kind == "method_b":
                            value = parsed["parse_method_b"]
                            fmt = raw_fmt
                        else:
                            value = parsed["parse_method"]
                            fmt = raw_fmt
                        ws.write(out_row, col_idx, "" if value is None else str(value), fmt)
                    out_row += 1
        summary_info = {**task_info, "second_model": second_model if dual_enabled else ""}
        _write_summary_sheet(workbook, summary_info, stats, fields_a if dual_enabled else parsed_fields)
    finally:
        workbook.close()
    if dual_enabled:
        return {"fields": fields_a, "fields_b": fields_b, "stats": stats, "records": count}
    return {"fields": parsed_fields, "stats": stats, "records": count}


def export_csv(jsonl_path: Path, columns: list[str], output_path: Path, expected_fields: list[str] | None = None) -> dict[str, Any]:
    parsed_fields, stats, count = scan_jsonl(jsonl_path)
    if expected_fields:
        merged = []
        for name in expected_fields:
            name = str(name).strip()
            if name and name not in merged:
                merged.append(name)
        for name in parsed_fields:
            if name not in merged:
                merged.append(name)
        parsed_fields = merged[:MAX_FIELDS]
    headers = output_headers(columns, parsed_fields, include_raw=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([h for _, _, h in headers])
        if jsonl_path.exists():
            with jsonl_path.open("r", encoding="utf-8", errors="ignore") as src:
                for line in src:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    parsed = parse_result_record(record, expected_fields)
                    original = parsed["original"] if isinstance(parsed["original"], dict) else {}
                    row = []
                    for kind, key, _ in headers:
                        if kind == "original":
                            row.append(original.get(key, ""))
                        elif kind == "status":
                            row.append("成功" if parsed["status"] == "completed" else "失败")
                        elif kind == "parsed":
                            row.append(parsed["fields"].get(key, ""))
                        elif kind == "raw":
                            row.append(parsed["analysis"])
                        elif kind == "error":
                            row.append(parsed["error"])
                        else:
                            row.append(parsed["parse_method"])
                    writer.writerow(["" if v is None else str(v) for v in row])
    return {"fields": parsed_fields, "stats": stats, "records": count}
