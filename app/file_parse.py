"""表格解析：CSV / TSV / TXT / XLSX / XLS / XLSM / XLSB / ODS / HTML / SpreadsheetML。

目标是“传进来就能读”：按文件内容而非扩展名判断格式，自动识别编码、分隔符、
表头与工作表，并尽量给出可用的列名与字符串化的单元格值。
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

SUPPORTED_EXTENSIONS = {".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"}

_MOJIBAKE_PATTERNS = (
    "Ã©", "Ã¨", "Ã ", "Ã¢", "Ã¤", "Ã§", "Ã®", "Ã´", "Ã»", "Ã±",
    "â€", "â€œ", "â€\x9d", "â€™", "â€“", "â€”", "ï»¿",
    "å¤", "æ–", "çš", "ä¸", "å·", "è¡", "é‡", "äº", "ç³", "æœ",
    "Ð¸", "Ñ‚", "Ð°", "Ð¾", "Ðµ", "Ñ€", "Ñ�",
)


@dataclass
class ParseOptions:
    sheet: Optional[str] = None
    header_mode: str = "auto"          # auto | first | none
    header_row: Optional[int] = None   # 1-based，覆盖 header_mode
    encoding: Optional[str] = None
    delimiter: Optional[str] = None


@dataclass
class ParseResult:
    rows: list[Any]
    columns: list[str]
    sheet_names: list[str] = field(default_factory=list)
    sheet: str = ""
    header_row: int = 0
    encoding: str = ""
    delimiter: str = ""
    fmt: str = ""
    warnings: list[str] = field(default_factory=list)
    total_rows: int = 0

    def _row_preview(self, row: Any) -> dict[str, Any]:
        if isinstance(row, dict):
            return row
        return {self.columns[i]: (row[i] if i < len(row) else "") for i in range(len(self.columns))}

    @property
    def preview(self) -> list[dict[str, Any]]:
        return [self._row_preview(row) for row in self.rows[:20]]

    def meta(self) -> dict[str, Any]:
        return {
            "columns": self.columns,
            "sheet_names": self.sheet_names,
            "sheet": self.sheet,
            "header_row": self.header_row,
            "encoding": self.encoding,
            "delimiter": self.delimiter,
            "format": self.fmt,
            "warnings": self.warnings,
            "total_rows": len(self.rows),
            "preview": self.preview,
        }


def sniff_kind(path: Path) -> str:
    """根据文件头判断真实格式。"""
    with path.open("rb") as f:
        head = f.read(8192)
    if not head:
        return "empty"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "excel"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "excel"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<"):
        sample = stripped[:4096].decode("utf-8", errors="ignore").lower()
        if "<workbook" in sample or "urn:schemas-microsoft-com:office:spreadsheet" in sample:
            return "spreadsheetml"
        if "<html" in sample or "<table" in sample or "<!doctype html" in sample:
            return "html"
        return "xml"
    return "text"


# ── 编码检测 ──────────────────────────────────────────────────────────

def _bom_encoding(head: bytes) -> Optional[str]:
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if head.startswith(b"\xff\xfe\x00\x00"):
        return "utf-32-le"
    if head.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32-be"
    if head.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if head.startswith(b"\xfe\xff"):
        return "utf-16-be"
    return None


def _decode_score(text: str) -> float:
    if not text:
        return 1e9
    n = max(len(text), 1)
    replacement = text.count("\ufffd")
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\r\n\t")
    nulls = text.count("\x00")
    mojibake = sum(text.count(p) for p in _MOJIBAKE_PATTERNS)
    private = sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF)
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")
    latin1 = sum(1 for ch in text if 0xA0 <= ord(ch) <= 0xFF)
    score = replacement * 900 + controls * 120 + nulls * 600 + mojibake * 45 + private * 80
    score += latin1 * 2.2
    if cjk:
        score -= min(cjk, 4000) * 0.45
    score += (n - cjk) / n * 0.2
    return score


def _charset_normalizer_guess(sample: bytes) -> Optional[str]:
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(sample).best()
        if best is not None and best.encoding:
            enc = str(best.encoding).lower().replace("-", "_")
            aliases = {
                "utf_8_sig": "utf-8-sig", "utf_8": "utf-8",
                "gb2312": "gb18030", "gbk": "gb18030", "gb18030": "gb18030",
                "big5": "big5", "utf_16": "utf-16", "utf_16_le": "utf-16-le",
                "utf_16_be": "utf-16-be", "ascii": "utf-8",
            }
            return aliases.get(enc, enc)
    except Exception:
        return None
    return None


def decode_text(raw: bytes, forced: Optional[str] = None) -> tuple[str, str, list[str]]:
    """返回 (文本, 编码, 警告)。"""
    warnings: list[str] = []
    if forced:
        try:
            text = raw.decode(forced, errors="replace")
            bad = text.count("\ufffd")
            # 声明编码经常不可信（例如 GBK 页面声明 UTF-8），乱码比例高时回退自动识别
            if bad <= max(2, len(text) // 50000):
                if bad:
                    warnings.append(f"按 {forced} 解码时出现少量无法识别的字符，已用替换符处理")
                return text, forced, warnings
            warnings.append(f"按声明的 {forced} 解码出现乱码，已改为自动识别编码")
        except LookupError:
            warnings.append(f"未知编码 {forced}，已自动识别")
        except Exception as exc:
            warnings.append(f"按 {forced} 解码失败（{exc}），已自动识别")

    bom = _bom_encoding(raw[:4])
    candidates: list[str] = []
    if bom:
        candidates.append(bom)
    guess = _charset_normalizer_guess(raw[:1024 * 1024])
    if guess:
        candidates.append(guess)
    candidates.extend([
        "utf-8-sig", "utf-8", "gb18030", "gbk", "big5",
        "utf-16", "utf-16-le", "utf-16-be", "shift_jis", "cp932", "euc-kr",
        "cp1252", "latin-1",
    ])

    seen: set[str] = set()
    scored: list[tuple[float, int, str, str]] = []
    sample = raw[:1024 * 1024]
    for order, enc in enumerate(candidates):
        key = enc.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            text = sample.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
        score = _decode_score(text) + order * 0.01
        # 严格合法的 UTF-8 是很强的证据；避免 GBK 字节被误判成 UTF-8 的同时，
        # 也避免 UTF-8 中文被 GB18030 用“另一个合法中文串”解错。
        if enc.lower() in {"utf-8", "utf-8-sig"} and any(ord(ch) > 127 for ch in text):
            score -= 60
        scored.append((score, order, enc, text))

    if not scored:
        text = raw.decode("utf-8", errors="replace")
        warnings.append("未能识别文件编码，已按 UTF-8 容错读取")
        return text, "utf-8", warnings

    scored.sort(key=lambda item: (item[0], item[1]))
    _, _, encoding, _ = scored[0]
    try:
        text = raw.decode(encoding, errors="replace")
    except Exception:
        text = raw.decode("utf-8", errors="replace")
    if encoding not in ("utf-8", "utf-8-sig"):
        warnings.append(f"检测到文件编码为 {encoding}")
    return text, encoding, warnings


# ── CSV / 文本 ────────────────────────────────────────────────────────

_DELIMITER_NAMES = {",": "逗号", "\t": "制表符", ";": "分号", "|": "竖线", "^": "脱字符"}


def detect_delimiter(text: str) -> tuple[str, list[str]]:
    warnings: list[str] = []
    sample = text[:256 * 1024]
    lines = sample.splitlines()
    candidates = [",", "\t", ";", "|", "^", "~"]
    best: tuple[float, str] | None = None
    for idx, delim in enumerate(candidates):
        try:
            reader = csv.reader(io.StringIO(sample), delimiter=delim)
            counts: list[int] = []
            for i, row in enumerate(reader):
                if i > 200:
                    break
                if any(str(c).strip() for c in row):
                    counts.append(len(row))
        except csv.Error:
            continue
        usable = [c for c in counts if c > 1]
        if not usable:
            continue
        mode = max(set(usable), key=usable.count)
        consistency = sum(1 for c in usable if c == mode) / len(usable)
        score = consistency * 100 + min(mode, 30) * 1.5 + len(usable) * 0.02 - idx * 0.01
        if mode <= 1:
            continue
        if best is None or score > best[0]:
            best = (score, delim)
    if best is None:
        # 单列文件：纯文本也可能合法
        return ",", warnings
    delim = best[1]
    if delim != ",":
        warnings.append(f"检测到分隔符为“{_DELIMITER_NAMES.get(delim, delim)}”")
    if len(lines) > 1:
        first = lines[0].count(delim)
        if first == 0 and best[0] < 60:
            warnings.append("表头中未出现分隔符，请留意列是否拆分正确")
    return delim, warnings


def _read_csv_text(text: str, delimiter: str) -> list[list[str]]:
    text = text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, quotechar='"', doublequote=True)
    grid: list[list[str]] = []
    try:
        for row in reader:
            grid.append([str(c) for c in row])
    except csv.Error:
        # 容错：按行粗切，保证不整份失败
        grid = [line.split(delimiter) for line in text.splitlines()]
    return grid


# ── HTML 表格 ─────────────────────────────────────────────────────────

class _TableCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[dict[str, Any]] = []
        self._cell: Optional[dict[str, Any]] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag == "table":
            self._stack.append({"rows": [], "row": None})
        elif tag == "tr" and self._stack:
            self._stack[-1]["row"] = []
        elif tag in ("td", "th") and self._stack:
            attr = dict(attrs)
            try:
                colspan = max(1, int(str(attr.get("colspan") or 1)))
            except ValueError:
                colspan = 1
            try:
                rowspan = max(1, int(str(attr.get("rowspan") or 1)))
            except ValueError:
                rowspan = 1
            self._cell = {"text": [], "colspan": colspan, "rowspan": rowspan}
        elif tag == "br" and self._cell is not None:
            self._cell["text"].append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("td", "th") and self._cell is not None and self._stack:
            cell = self._cell
            text = re.sub(r"[ \t\u00a0]+", " ", "".join(cell["text"]))
            text = "\n".join(part.strip() for part in text.splitlines() if part.strip())
            row = self._stack[-1]["row"]
            if row is None:
                row = []
                self._stack[-1]["row"] = row
            row.append({"text": text.strip(), "colspan": cell["colspan"], "rowspan": cell["rowspan"]})
            self._cell = None
        elif tag == "tr" and self._stack:
            row = self._stack[-1]["row"]
            if row is not None:
                self._stack[-1]["rows"].append(row)
            self._stack[-1]["row"] = None
        elif tag == "table" and self._stack:
            item = self._stack.pop()
            if item["row"] is not None:
                item["rows"].append(item["row"])
            if item["rows"]:
                self.tables.append(item["rows"])

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"].append(data)


def _expand_html_rows(rows: list[list[dict[str, Any]]]) -> list[list[str]]:
    grid: dict[tuple[int, int], str] = {}
    occupied: set[tuple[int, int]] = set()
    for r_idx, row in enumerate(rows):
        c_idx = 0
        for cell in row:
            while (r_idx, c_idx) in occupied:
                c_idx += 1
            text = str(cell.get("text", "")).strip()
            for dr in range(int(cell.get("rowspan", 1))):
                for dc in range(int(cell.get("colspan", 1))):
                    pos = (r_idx + dr, c_idx + dc)
                    occupied.add(pos)
                    # 合并单元格只在左上角保留值，避免造出重复列
                    grid[pos] = text if dr == 0 and dc == 0 else ""
            c_idx += int(cell.get("colspan", 1))
    if not grid:
        return []
    max_row = max(r for r, _ in grid)
    max_col = max(c for _, c in grid)
    out: list[list[str]] = []
    for r in range(max_row + 1):
        out.append([grid.get((r, c), "") for c in range(max_col + 1)])
    return out


def _html_charset(head: bytes) -> Optional[str]:
    sample = head[:8192].decode("ascii", errors="ignore")
    m = re.search(r"charset\s*=\s*[\"']?\s*([\w\-]+)", sample, re.IGNORECASE)
    if m:
        enc = m.group(1).lower()
        aliases = {"gb2312": "gb18030", "gbk": "gb18030", "utf8": "utf-8"}
        return aliases.get(enc, enc)
    return None


def _read_html(path: Path) -> tuple[list[list[str]], list[str], list[str]]:
    raw = path.read_bytes()
    encoding = _html_charset(raw[:8192])
    text, used, warnings = decode_text(raw, forced=encoding)
    parser = _TableCollector()
    parser.feed(text)
    parser.close()
    grids = [_expand_html_rows(t) for t in parser.tables]
    grids = [g for g in grids if len(g) >= 1 and any(any(c.strip() for c in row) for row in g)]
    if not grids:
        raise ValueError("未在 HTML 文件中找到可读取的表格")
    if encoding and used != encoding:
        warnings.append(f"HTML 声明编码为 {encoding}，实际按 {used} 解码")
    if len(grids) > 1:
        warnings.append(f"文件包含 {len(grids)} 个表格，已按表格拆分为多个工作表")
    names = [f"表格{i + 1}" for i in range(len(grids))]
    return grids, names, warnings


# ── SpreadsheetML 2003 ────────────────────────────────────────────────

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _read_spreadsheetml(path: Path) -> tuple[list[list[list[str]]], list[str], list[str]]:
    raw = path.read_bytes()
    text, encoding, warnings = decode_text(raw)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"XML 表格解析失败：{exc}") from exc

    grids: list[list[list[str]]] = []
    names: list[str] = []
    for ws in root.iter():
        if _local(ws.tag) != "Worksheet":
            continue
        name = ws.attrib.get(f"{{urn:schemas-microsoft-com:office:spreadsheet}}Name") or ws.attrib.get("Name") or f"工作表{len(names) + 1}"
        rows_out: list[list[str]] = []
        for table in ws:
            if _local(table.tag) != "Table":
                continue
            for row_el in table:
                if _local(row_el.tag) != "Row":
                    continue
                cells: dict[int, str] = {}
                auto_col = 0
                for cell_el in row_el:
                    if _local(cell_el.tag) != "Cell":
                        continue
                    idx_attr = None
                    for k, v in cell_el.attrib.items():
                        if _local(k) == "Index":
                            idx_attr = v
                    if idx_attr:
                        try:
                            auto_col = max(0, int(idx_attr) - 1)
                        except ValueError:
                            pass
                    data_text = ""
                    for data_el in cell_el:
                        if _local(data_el.tag) == "Data":
                            data_text = "".join(data_el.itertext())
                    cells[auto_col] = data_text
                    auto_col += 1
                if cells:
                    max_c = max(cells)
                    rows_out.append([cells.get(i, "") for i in range(max_c + 1)])
                else:
                    rows_out.append([])
        if rows_out:
            grids.append(rows_out)
            names.append(str(name))
    if not grids:
        raise ValueError("XML 中未找到工作表数据")
    return grids, names, warnings


# ── Excel（calamine / openpyxl）───────────────────────────────────────

def _excel_serial_to_date(value: float) -> Optional[_dt.datetime]:
    # 1900 日期系统，含 Excel 的闰年 bug
    try:
        if value <= 0 or value > 2958465:
            return None
        base = _dt.datetime(1899, 12, 30)
        return base + _dt.timedelta(days=float(value))
    except Exception:
        return None


def _cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, _dt.datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, _dt.date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, _dt.time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        if value.is_integer():
            return str(int(value))
        text = format(value, ".15g")
        return text
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:
            return ""
    return str(value)


def _read_excel_calamine(path: Path, sheet: Optional[str]) -> tuple[list[list[str]], list[str], str, list[str]]:
    from python_calamine import CalamineWorkbook

    warnings: list[str] = []
    workbook = CalamineWorkbook.from_path(str(path))
    names = list(workbook.sheet_names)
    if not names:
        raise ValueError("Excel 中没有工作表")
    target = sheet if sheet in names else names[0]
    if sheet and sheet not in names:
        warnings.append(f"工作表“{sheet}”不存在，已读取“{target}”")
    ws = workbook.get_sheet_by_name(target)
    try:
        raw_rows = ws.to_python(skip_empty_area=False)
    except TypeError:
        raw_rows = ws.to_python()
    grid = [[_cell_to_text(v) for v in row] for row in raw_rows]
    return grid, names, target, warnings


def _read_excel_openpyxl(path: Path, sheet: Optional[str]) -> tuple[list[list[str]], list[str], str, list[str]]:
    from openpyxl import load_workbook

    warnings: list[str] = []
    workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        names = list(workbook.sheetnames)
        if not names:
            raise ValueError("Excel 中没有工作表")
        target = sheet if sheet in names else names[0]
        if sheet and sheet not in names:
            warnings.append(f"工作表“{sheet}”不存在，已读取“{target}”")
        ws = workbook[target]
        grid: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            grid.append([_cell_to_text(v) for v in row])
        return grid, names, target, warnings
    finally:
        workbook.close()


def _read_excel(path: Path, sheet: Optional[str], kind: str) -> tuple[list[list[str]], list[str], str, list[str], str]:
    import shutil
    import tempfile

    warnings: list[str] = []
    ext = path.suffix.lower()
    work_path = path
    tmp_path: Optional[Path] = None
    excel_exts = {".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"}

    # 扩展名与实际内容不符（如 xlsx 被改成 .csv）：补一个正确后缀再交给解析器
    if ext not in excel_exts:
        with path.open("rb") as fh:
            head = fh.read(8)
        proper = ".xlsx" if head.startswith(b"PK") else ".xls"
        fh = tempfile.NamedTemporaryFile(prefix="batchstudio_sniff_", suffix=proper, delete=False)
        tmp_path = Path(fh.name)
        fh.close()
        shutil.copyfile(path, tmp_path)
        work_path = tmp_path
        warnings.append(f"文件内容实际为 Excel（{proper}），已按内容解析")
        ext = proper

    last_exc: Optional[Exception] = None
    try:
        if ext in excel_exts:
            try:
                grid, names, target, w = _read_excel_calamine(work_path, sheet)
                return grid, names, target, w, ext.lstrip(".")
            except Exception as exc:
                last_exc = exc
        if ext in {".xlsx", ".xlsm"}:
            try:
                grid, names, target, w = _read_excel_openpyxl(work_path, sheet)
                return grid, names, target, w, "xlsx"
            except Exception as exc:
                last_exc = exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    detail = str(last_exc) if last_exc else "未知错误"
    if "encrypted" in detail.lower() or "password" in detail.lower() or "加密" in detail:
        raise ValueError("Excel 文件已加密，请先用 Excel 取消密码后重新上传")
    raise ValueError(f"Excel 解析失败：{detail}")

# ── 表头识别与整形 ────────────────────────────────────────────────────

_NUMERIC_RE = re.compile(r"^[+-]?(\d{1,3}(,\d{3})*|\d+)(\.\d+)?%?$")


def _is_numeric_like(value: str) -> bool:
    text = str(value).strip()
    if not text:
        return False
    if _NUMERIC_RE.match(text):
        return True
    try:
        float(text.replace(",", ""))
        return True
    except Exception:
        return False


def _clean_header(value: Any, index: int) -> str:
    text = str(value or "").replace("\ufeff", "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip().strip('"').strip("'")
    if not text:
        return f"列{index + 1}"
    if len(text) > 120:
        text = text[:120].rstrip()
    return text


def _dedupe_headers(headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for header in headers:
        base = header or "列"
        count = seen.get(base, 0) + 1
        seen[base] = count
        out.append(base if count == 1 else f"{base}_{count}")
    return out


_ID_LIKE_RE = re.compile(r"^[A-Za-z]{1,8}[-_]?\d+$")
_DATE_LIKE_RE = re.compile(r"\d{4}\s*[-/年]\s*\d{1,2}|\d{1,2}:\d{2}")


def _row_cells(row: list[str]) -> list[str]:
    return [str(c).strip() for c in row if str(c).strip()]


def _is_headerish(row: list[str], allow_single: bool = False) -> bool:
    cells = _row_cells(row)
    if not cells:
        return False
    if len(cells) == 1 and not allow_single:
        return False
    data_like = sum(
        1 for c in cells if _is_numeric_like(c) or _ID_LIKE_RE.match(c) or _DATE_LIKE_RE.search(c)
    )
    if len(cells) >= 2:
        if data_like / len(cells) >= 0.25:
            return False
        if sum(1 for c in cells if re.search(r"\d", c)) / len(cells) > 0.45:
            return False
        if sum(1 for c in cells if _is_numeric_like(c)) / len(cells) > 0.3:
            return False
    elif data_like:
        return False
    avg_len = sum(len(c) for c in cells) / len(cells)
    if avg_len > 45 or any(len(c) > 100 for c in cells):
        return False
    return True


def _pick_header_row(grid: list[list[str]], max_scan: int = 25) -> int:
    """兜底表头评分：返回 0-based 行号，-1 表示不设表头。"""
    if not grid:
        return -1
    limit = min(len(grid), max_scan)
    best_score = -1e9
    best_idx = -1
    for i in range(limit):
        row = grid[i]
        nonempty = _row_cells(row)
        if not nonempty:
            continue
        ncols = len(nonempty)
        numeric = sum(1 for c in nonempty if _is_numeric_like(c))
        numeric_ratio = numeric / ncols
        unique_ratio = len(set(nonempty)) / ncols
        avg_len = sum(len(c) for c in nonempty) / ncols
        after = [r for r in grid[i + 1:i + 6] if _row_cells(r)]
        if not after:
            continue
        widths = [len(r) for r in after]
        mode_w = max(set(widths), key=widths.count)
        consistent = widths.count(mode_w) / len(widths)
        headerish = _is_headerish(row, allow_single=(max(len(r) for r in grid[:limit]) <= 1))
        score = 0.0
        score += min(ncols, 40) * 2.2
        score += (1.0 - numeric_ratio) * 12
        score += unique_ratio * 10
        score += consistent * 8
        score += 8 if headerish else 0
        score += 3 if avg_len <= 30 else (0 if avg_len <= 60 else -4)
        if numeric_ratio >= 0.8:
            score -= 20
        if ncols == 1:
            score -= 12
        score -= i * 1.5
        if score > best_score:
            best_score = score
            best_idx = i
    if best_score < 14:
        return -1
    return best_idx


def _looks_numeric_header_free(grid: list[list[str]]) -> bool:
    """单列文本：若首行短且后续行明显更长，首行更像表头。"""
    if not grid or len(grid) < 2:
        return False
    first = str(grid[0][0]).strip() if grid[0] else ""
    rest = [str(r[0]).strip() for r in grid[1:6] if r and str(r[0]).strip()]
    if not first or not rest:
        return False
    avg_rest = sum(len(x) for x in rest) / len(rest)
    return len(first) <= 20 and avg_rest > len(first) * 1.4


def _detect_data_start(grid: list[list[str]], max_scan: int = 25) -> Optional[int]:
    """找到第一行明显“像数据”的行；找不到返回 None。"""
    allow_single = max((len(r) for r in grid[:max_scan]), default=0) <= 1
    widths = [len(r) for r in grid[:max_scan] if _row_cells(r)]
    typical_width = max(set(widths), key=widths.count) if widths else 0
    limit = min(len(grid), max_scan)
    for i in range(limit):
        cells = _row_cells(grid[i])
        if not cells:
            continue
        # 跳过标题、导出说明等“只占一两格”的前导行
        if typical_width > 1 and len(cells) < max(2, typical_width * 0.5):
            continue
        if _is_headerish(grid[i], allow_single=allow_single):
            continue
        after = [r for r in grid[i + 1:i + 4] if _row_cells(r)]
        if after:
            widths = [len(r) for r in after]
            mode_w = max(set(widths), key=widths.count)
            if widths.count(mode_w) / len(widths) < 0.5:
                continue
        return i
    return None


def _detect_header_indices(grid: list[list[str]]) -> tuple[list[int], int]:
    """返回 (表头行号列表, 数据起始行号)。支持最多两行的多级表头。"""
    if not grid:
        return [], 0
    data_start = _detect_data_start(grid)
    if data_start is None:
        idx = _pick_header_row(grid)
        if idx < 0:
            if len(grid[0]) <= 1 and _looks_numeric_header_free(grid):
                idx = 0
            else:
                return [], 0
        return [idx], idx + 1
    if data_start == 0:
        return [], 0
    allow_single = max((len(r) for r in grid[:25]), default=0) <= 1
    block: list[int] = []
    j = data_start - 1
    while j >= 0 and len(block) < 2:
        if _is_headerish(grid[j], allow_single=allow_single):
            block.insert(0, j)
            j -= 1
        else:
            break
    if not block:
        candidate = _pick_header_row(grid[:data_start])
        if 0 <= candidate < data_start:
            block = [candidate]
    return block, data_start


def _combine_header_cells(rows: list[list[str]], indices: list[int], width: int) -> list[str]:
    cells = ["" for _ in range(width)]
    for idx in indices:
        row = rows[idx]
        for c in range(min(width, len(row))):
            value = str(row[c]).strip()
            if value:
                cells[c] = value
    return cells


def _build_table(
    grid: list[list[str]],
    opts: ParseOptions,
    warnings: list[str],
    rows_as_lists: bool = False,
) -> tuple[list[Any], list[str], int]:
    raw_rows = [row for row in grid if any(str(c).strip() for c in row)]
    dropped = len(grid) - len(raw_rows)
    if dropped:
        warnings.append(f"已跳过 {dropped} 个空白行")
    if not raw_rows:
        return [], [], 0

    header_indices: list[int] = []
    data_start = 0
    if opts.header_row is not None and opts.header_row > 0:
        idx = opts.header_row - 1
        if idx < len(raw_rows):
            header_indices = [idx]
            data_start = idx + 1
        else:
            warnings.append(f"指定的表头行 {opts.header_row} 超出范围，已自动识别")
    if not header_indices and opts.header_mode == "first":
        header_indices = [0]
        data_start = 1
    elif not header_indices and opts.header_mode == "auto":
        header_indices, data_start = _detect_header_indices(raw_rows)

    width = max(len(r) for r in raw_rows)
    width = max(width, 1)
    if header_indices:
        header_cells = _combine_header_cells(raw_rows, header_indices, width)
        columns = [_clean_header(v, i) for i, v in enumerate(header_cells)]
        data_rows = raw_rows[data_start:]
        header_row_number = header_indices[-1] + 1
        if len(header_indices) > 1:
            warnings.append(
                f"已将第 {header_indices[0] + 1}–{header_indices[-1] + 1} 行合并为多级表头"
            )
    else:
        columns = [f"列{i + 1}" for i in range(width)]
        data_rows = raw_rows
        header_row_number = 0

    data_width = max((len(r) for r in data_rows), default=0)
    if data_width > len(columns):
        extra = data_width - len(columns)
        columns.extend([f"列{len(columns) + i + 1}" for i in range(extra)])
        warnings.append(f"数据行比表头多 {extra} 列，已自动补充列名")

    keep_cols = list(range(len(columns)))
    dropped_cols = 0
    header_cells_all = _combine_header_cells(raw_rows, header_indices, width) if header_indices else []
    while keep_cols:
        i = keep_cols[-1]
        header_text = str(header_cells_all[i]).strip() if i < len(header_cells_all) else ""
        column_name = str(columns[i]).strip() if i < len(columns) else ""
        header_is_generated = not header_indices or (not header_text and column_name.startswith("列"))
        all_empty = all(i >= len(r) or not str(r[i]).strip() for r in data_rows)
        if all_empty and header_is_generated:
            keep_cols.pop()
            dropped_cols += 1
        else:
            break
    if dropped_cols:
        columns = [columns[i] for i in keep_cols]
        warnings.append(f"已忽略 {dropped_cols} 个空白列")
    data_rows = [[(r[i] if i < len(r) else "") for i in keep_cols] for r in data_rows]

    columns = _dedupe_headers(columns)

    rows: list[Any] = []
    for raw in data_rows:
        if not any(str(c).strip() for c in raw):
            continue
        if rows_as_lists:
            rows.append([str(raw[i]) if i < len(raw) else "" for i in range(len(columns))])
        else:
            rows.append({columns[i]: str(raw[i]) if i < len(raw) else "" for i in range(len(columns))})
    return rows, columns, header_row_number


# ── 主入口 ────────────────────────────────────────────────────────────

def parse_file(path: Path, opts: Optional[ParseOptions] = None, rows_as_lists: bool = False) -> ParseResult:
    opts = opts or ParseOptions()
    kind = sniff_kind(path)
    warnings: list[str] = []
    fmt = ""
    sheet_names: list[str] = []
    sheet = ""
    encoding = ""
    delimiter = ""

    if kind == "empty":
        raise ValueError("文件为空")
    if kind == "rtf":
        raise ValueError("该文件实际是 RTF 文档（常见于网页导出的“伪 Excel”），请用 Excel 另存为 xlsx/csv 后上传")
    if kind == "excel":
        grid, sheet_names, sheet, w, fmt = _read_excel(path, opts.sheet, kind)
        warnings.extend(w)
    elif kind in ("html", "spreadsheetml"):
        if kind == "html":
            grids, names, w = _read_html(path)
        else:
            grids, names, w = _read_spreadsheetml(path)
        warnings.extend(w)
        sheet_names = names
        target_idx = 0
        if opts.sheet and opts.sheet in names:
            target_idx = names.index(opts.sheet)
        elif opts.sheet:
            warnings.append(f"工作表“{opts.sheet}”不存在，已读取第一个")
        grid = grids[target_idx]
        sheet = names[target_idx]
        fmt = kind
    elif kind in ("text", "xml"):
        if kind == "xml":
            warnings.append("未识别为 HTML/SpreadsheetML，已按文本方式读取")
        raw = path.read_bytes()
        text, encoding, w = decode_text(raw, forced=opts.encoding)
        warnings.extend(w)
        if opts.delimiter:
            delimiter = opts.delimiter
        else:
            delimiter, w2 = detect_delimiter(text)
            warnings.extend(w2)
        grid = _read_csv_text(text, delimiter)
        # Excel 导出的 CSV 可能带有 "sep=," 指令行
        if grid and len(grid[0]) == 1 and str(grid[0][0]).strip().lower().startswith("sep="):
            declared = str(grid[0][0]).strip()[4:5]
            if declared:
                delimiter = declared
            grid = grid[1:]
            warnings.append("已去掉 CSV 首行的 sep= 分隔符声明")
        sheet_names = ["数据"]
        sheet = "数据"
        fmt = "csv" if path.suffix.lower() != ".tsv" else "tsv"
        if path.suffix.lower() == ".tsv" and not opts.delimiter:
            delimiter = "\t"
            grid = _read_csv_text(text, delimiter)
    else:
        raise ValueError(f"不支持的文件类型：{kind}")

    if not grid:
        raise ValueError("文件中没有可读取的数据")

    # 去掉右侧由格式造成的空列
    max_c = 0
    for row in grid:
        for idx in range(len(row) - 1, -1, -1):
            if str(row[idx]).strip():
                max_c = max(max_c, idx + 1)
                break
    if max_c and any(len(r) > max_c for r in grid):
        grid = [r[:max_c] for r in grid]

    rows, columns, header_row = _build_table(grid, opts, warnings, rows_as_lists=rows_as_lists)
    if not rows:
        warnings.append("表头之后没有数据行")
    return ParseResult(
        rows=rows,
        columns=columns,
        sheet_names=sheet_names,
        sheet=sheet,
        header_row=header_row,
        encoding=encoding,
        delimiter=delimiter,
        fmt=fmt,
        warnings=warnings,
        total_rows=len(rows),
    )
