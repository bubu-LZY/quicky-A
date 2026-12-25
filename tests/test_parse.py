from __future__ import annotations

import csv
import datetime as dt
import io
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.file_parse import ParseOptions, parse_file  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def prepare() -> None:
    if FIXTURES.exists():
        shutil.rmtree(FIXTURES)
    FIXTURES.mkdir(parents=True)


def write_csv_cases() -> None:
    # UTF-8，含逗号、换行、引号
    rows = [
        ["工单号", "城市", "描述", "金额"],
        ["A001", "北京", "客户反馈：\"很好\"，但等待较长", "120.50"],
        ["A002", "上海", "第一行\n第二行", "80"],
        ["A003", "广州", "", "0"],
    ]
    text = io.StringIO()
    csv.writer(text).writerows(rows)
    (FIXTURES / "utf8_quoted.csv").write_text(text.getvalue(), encoding="utf-8")

    # GBK，带前导标题行
    gbk_text = "2026年5月质检数据\n导出时间：2026-05-31\n\n工单号,城市,结论,备注\nB001,北京,合格,\nB002,上海,不合格,语气生硬\nB003,深圳,合格,\n"
    (FIXTURES / "gbk_preamble.csv").write_bytes(gbk_text.encode("gbk"))

    # UTF-16 LE BOM，制表符
    tsv_text = "编号\t部门\t数量\n1\t客服\t10\n2\t运营\t20\n"
    (FIXTURES / "utf16_tab.tsv").write_bytes(b"\xff\xfe" + tsv_text.encode("utf-16-le"))

    # 分号分隔 + 欧洲小数逗号
    (FIXTURES / "semicolon.csv").write_bytes(
        "姓名;城市;评分\n张三;北京;9,5\n李四;上海;8,0\n".encode("utf-8")
    )

    # 无表头
    (FIXTURES / "no_header.csv").write_text("北京,合格,备注一\n上海,不合格,备注二\n", encoding="utf-8")

    # 只有一列
    (FIXTURES / "single_column.txt").write_text("内容\n这是一段很长的文本，用来判断表头\n这也是一段很长的文本，用来判断表头\n", encoding="utf-8")


def write_excel_cases() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "工单"
    ws.append(["工单号", "城市", "创建时间", "金额", "公式"])
    ws.append(["E001", "北京", dt.datetime(2026, 5, 1, 10, 30, 0), 12.5, "=D2*2"])
    ws.append(["E002", "上海", dt.date(2026, 5, 2), 8, "=D3*2"])
    ws2 = wb.create_sheet("汇总")
    ws2.append(["城市", "数量"])
    ws2.append(["北京", 1])
    ws2.append(["上海", 1])
    wb.save(FIXTURES / "multi_sheet.xlsx")

    wb2 = Workbook()
    ws3 = wb2.active
    ws3.title = "合并表头"
    ws3["A1"] = "基础信息"
    ws3.merge_cells("A1:B1")
    ws3["A2"] = "姓名"
    ws3["B2"] = "城市"
    ws3["C2"] = "评分"
    ws3.append(["王五", "北京", 88])
    ws3.append(["赵六", "上海", 92])
    wb2.save(FIXTURES / "merged_header.xlsx")

    # 扩展名错误：xlsx 内容但 .csv 后缀
    shutil.copy(FIXTURES / "multi_sheet.xlsx", FIXTURES / "actually_excel.csv")

    # 旧版 xls
    try:
        import xlwt

        book = xlwt.Workbook(encoding="utf-8")
        sheet = book.add_sheet("数据")
        for c, value in enumerate(["编号", "城市", "结果"]):
            sheet.write(0, c, value)
        for r, row in enumerate([["X001", "北京", "合格"], ["X002", "上海", "不合格"]], start=1):
            for c, value in enumerate(row):
                sheet.write(r, c, value)
        book.save(str(FIXTURES / "legacy.xls"))
    except Exception as exc:
        print(f"[skip] xls fixture: {exc}")


def write_html_cases() -> None:
    html = """<!doctype html><html><head><meta charset="gbk"><title>导出</title></head><body>
    <table border="1">
      <tr><th rowspan="2">工单号</th><th colspan="2">客户信息</th><th rowspan="2">结论</th></tr>
      <tr><th>姓名</th><th>城市</th></tr>
      <tr><td>H001</td><td>张三</td><td>北京</td><td>合格</td></tr>
      <tr><td>H002</td><td>李四</td><td>上海</td><td>不合格</td></tr>
    </table>
    <table><tr><td>第二张</td><td>表</td></tr><tr><td>1</td><td>2</td></tr></table>
    </body></html>"""
    (FIXTURES / "fake_excel.xls").write_bytes(html.encode("gbk"))


def write_xml_case() -> None:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
 xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
 <Worksheet ss:Name="报告">
  <Table>
   <Row><Cell><Data ss:Type="String">编号</Data></Cell><Cell><Data ss:Type="String">城市</Data></Cell><Cell><Data ss:Type="String">结论</Data></Cell></Row>
   <Row><Cell><Data ss:Type="String">M001</Data></Cell><Cell><Data ss:Type="String">北京</Data></Cell><Cell><Data ss:Type="String">合格</Data></Cell></Row>
   <Row><Cell ss:Index="1"><Data ss:Type="String">M002</Data></Cell><Cell><Data ss:Type="String">上海</Data></Cell><Cell><Data ss:Type="String">不合格</Data></Cell></Row>
  </Table>
 </Worksheet>
</Workbook>"""
    (FIXTURES / "spreadsheetml.xml").write_bytes(xml.encode("utf-8"))


def show(name: str, result) -> None:
    print(f"\n=== {name} ===")
    print("format:", result.fmt, "| sheet:", result.sheet, "| sheets:", result.sheet_names)
    print("encoding:", result.encoding, "| delimiter:", repr(result.delimiter), "| header_row:", result.header_row)
    print("columns:", result.columns)
    print("rows:", len(result.rows))
    for row in result.rows[:3]:
        print("  ", row)
    if result.warnings:
        print("warnings:", result.warnings)


def run() -> None:
    prepare()
    write_csv_cases()
    write_excel_cases()
    write_html_cases()
    write_xml_case()

    failures = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if not condition:
            failures.append(f"{name}: {detail}")

    r = parse_file(FIXTURES / "utf8_quoted.csv")
    show("utf8_quoted.csv", r)
    compact = parse_file(FIXTURES / "utf8_quoted.csv", rows_as_lists=True)
    check("compact rows are lists", isinstance(compact.rows[0], list), type(compact.rows[0]))
    check("compact preview converts to dict", isinstance(compact.meta()["preview"][0], dict), type(compact.meta()["preview"][0]))
    check("utf8_quoted columns", r.columns == ["工单号", "城市", "描述", "金额"], str(r.columns))
    check("utf8_quoted newline", "第二行" in r.rows[1]["描述"], str(r.rows[1]))

    r = parse_file(FIXTURES / "gbk_preamble.csv")
    show("gbk_preamble.csv", r)
    check("gbk_preamble header", r.header_row == 3, str(r.header_row))
    check("gbk_preamble columns", r.columns[:2] == ["工单号", "城市"], str(r.columns))
    check("gbk_preamble rows", len(r.rows) == 3, str(len(r.rows)))

    r = parse_file(FIXTURES / "utf16_tab.tsv")
    show("utf16_tab.tsv", r)
    check("utf16 columns", r.columns == ["编号", "部门", "数量"], str(r.columns))
    check("utf16 encoding", "utf-16" in r.encoding, r.encoding)

    r = parse_file(FIXTURES / "semicolon.csv")
    show("semicolon.csv", r)
    check("semicolon delimiter", r.delimiter == ";", repr(r.delimiter))
    check("semicolon columns", r.columns == ["姓名", "城市", "评分"], str(r.columns))

    r = parse_file(FIXTURES / "no_header.csv", ParseOptions(header_mode="none"))
    show("no_header.csv", r)
    check("no_header generated", r.columns == ["列1", "列2", "列3"], str(r.columns))
    check("no_header rows", len(r.rows) == 2, str(len(r.rows)))

    r = parse_file(FIXTURES / "single_column.txt")
    show("single_column.txt", r)
    check("single column", len(r.columns) == 1, str(r.columns))

    r = parse_file(FIXTURES / "multi_sheet.xlsx")
    show("multi_sheet.xlsx", r)
    check("xlsx sheets", r.sheet_names == ["工单", "汇总"], str(r.sheet_names))
    check("xlsx columns", r.columns == ["工单号", "城市", "创建时间", "金额", "公式"], str(r.columns))
    check("xlsx date", str(r.rows[0]["创建时间"]).startswith("2026-05-01"), str(r.rows[0]))
    check("xlsx formula cached", r.rows[0]["公式"] in {"", "25", "=D2*2"}, repr(r.rows[0]["公式"]))

    r = parse_file(FIXTURES / "multi_sheet.xlsx", ParseOptions(sheet="汇总"))
    show("multi_sheet.xlsx / 汇总", r)
    check("xlsx second sheet", r.sheet == "汇总" and len(r.rows) == 2, f"{r.sheet} {len(r.rows)}")

    r = parse_file(FIXTURES / "merged_header.xlsx")
    show("merged_header.xlsx", r)
    check("merged rows", len(r.rows) == 2, str(len(r.rows)))

    if (FIXTURES / "legacy.xls").exists():
        r = parse_file(FIXTURES / "legacy.xls")
        show("legacy.xls", r)
        check("xls columns", r.columns == ["编号", "城市", "结果"], str(r.columns))
        check("xls rows", len(r.rows) == 2, str(len(r.rows)))

    r = parse_file(FIXTURES / "fake_excel.xls")
    show("fake_excel.xls (HTML)", r)
    check("html format", r.fmt == "html", r.fmt)
    check("html tables", r.sheet_names == ["表格1", "表格2"], str(r.sheet_names))
    check("html rows", len(r.rows) == 2, str(len(r.rows)))

    r = parse_file(FIXTURES / "spreadsheetml.xml")
    show("spreadsheetml.xml", r)
    check("xml format", r.fmt == "spreadsheetml", r.fmt)
    check("xml columns", r.columns == ["编号", "城市", "结论"], str(r.columns))
    check("xml rows", len(r.rows) == 2, str(len(r.rows)))

    r = parse_file(FIXTURES / "actually_excel.csv")
    show("actually_excel.csv", r)
    check("sniff excel", r.columns[:2] == ["工单号", "城市"], str(r.columns))

    if failures:
        print("\nFAILURES:")
        for item in failures:
            print(" -", item)
        sys.exit(1)
    print("\nALL PARSE TESTS PASSED")


if __name__ == "__main__":
    run()
