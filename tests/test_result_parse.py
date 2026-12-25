from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.result_parse import export_excel, output_headers, parse_model_output, parse_result_record  # noqa: E402

TMP = Path(__file__).resolve().parent / "tmp_result"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)


def check(name, condition, detail=""):
    if not condition:
        raise AssertionError(f"{name}: {detail}")


cases = {
    "plain": '{"结论":"合格","风险等级":"低","原因":"无违规"}',
    "fenced": '```json\n{"结论":"合格","风险等级":"低"}\n```',
    "prefixed": '分析结果如下：\n{"结论":"不合格","风险等级":"高","原因":"态度问题"}',
    "trailing": '{"结论":"合格","风险等级":"低",}',
    "wrapper": '{"text":"{\\"结论\\":\\"合格\\",\\"风险等级\\":\\"低\\"}"}',
    "nested": '{"结果":{"结论":"合格","风险等级":"低"},"备注":"完成"}',
    "array": '[{"结论":"合格","风险等级":"低"}]',
    "markdown": '| 结论 | 风险等级 | 原因 |\n| --- | --- | --- |\n| 不合格 | 高 | 情绪激动 |',
    "lines": '1. 结论：合格\n2. 风险等级：低\n- 原因: 无违规\n建议 = 保持',
    "raw": "这一段是纯文本结论，没有结构化字段。",
}

for name, text in cases.items():
    fields, method = parse_model_output(text)
    print(f"\n{name}: method={method} fields={fields}")
    if name != "raw":
        check(name, bool(fields), "no fields")
        check(name, "结论" in fields or any(k.endswith(".结论") or k.endswith("结论") for k in fields), str(fields))
    else:
        check(name, method == "raw" and not fields, f"{method} {fields}")

check("normalize punctuation", parse_model_output('{"结论":"已完成。"}')[0]["结论"] == "已完成", "trailing punctuation")
check("nested key", "结果.结论" in parse_model_output(cases["nested"])[0], str(parse_model_output(cases["nested"])[0]))

# 输出表头重名
headers = output_headers(["结论", "分析状态"], ["结论", "分析状态", "原因"])
print("\nheaders:", headers)
names = [h[2] for h in headers]
check("unique headers", len(names) == len(set(names)), str(names))
check("status header", any(kind == "status" for kind, _, _ in headers), str(headers))

# 导出 Excel
jsonl = TMP / "results.jsonl"
records = [
    {"row_index": 0, "status": "completed", "analysis": '{"结论":"合格","风险等级":"低"}', "error": "", "original": {"工单号": "A1", "城市": "北京"}, "elapsed": 0.5},
    {"row_index": 1, "status": "completed", "analysis": '```json\n{"结论":"不合格","风险等级":"高"}\n```', "error": "", "original": {"工单号": "A2", "城市": "上海"}, "elapsed": 0.7},
    {"row_index": 2, "status": "error", "analysis": "", "error": "请求超时", "original": {"工单号": "A3", "城市": "广州"}, "elapsed": 5.0},
]
with jsonl.open("w", encoding="utf-8") as f:
    for record in records:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

out = TMP / "report.xlsx"
info = export_excel(
    jsonl,
    ["工单号", "城市"],
    out,
    {"file_name": "测试.xlsx", "sheet": "数据", "model": "mock", "base_url": "", "total": 3, "started_at": "", "finished_at": "", "prompt": "测试"},
    ["结论", "风险等级"],
)
print("\nexport:", info)
check("export exists", out.exists() and out.stat().st_size > 0, "missing")
check("export fields", info["fields"] == ["结论", "风险等级"], str(info["fields"]))
check("export stats", info["stats"] == {"completed": 2, "error": 1}, str(info["stats"]))

from openpyxl import load_workbook  # noqa: E402

wb = load_workbook(out)
ws = wb["分析结果"]
rows = list(ws.iter_rows(values_only=True))
print("sheet rows:", rows)
check("excel header", rows[0][:4] == ("工单号", "城市", "分析状态", "结论"), str(rows[0]))
check("excel success", rows[1][2] == "成功", str(rows[1]))
check("excel fail", rows[3][2] == "失败" and rows[3][-1], str(rows[3]))
check("summary sheet", "运行概览" in wb.sheetnames, str(wb.sheetnames))

print("\nALL RESULT TESTS PASSED")
