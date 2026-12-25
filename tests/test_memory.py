from __future__ import annotations

import json
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.batch import _sort_results_file  # noqa: E402
from app.main import _read_jsonl_page  # noqa: E402

TMP = Path(__file__).resolve().parent / "tmp_memory"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)

path = TMP / "results.jsonl"
records = [
    {
        "row_index": i,
        "status": "completed",
        "analysis": '{"结论":"合格","原因":"测试"}',
        "error": "",
        "original": {"编号": f"R{i:05d}", "城市": "北京"},
        "elapsed": 0.01,
    }
    for i in range(9000)
]
random.shuffle(records)
with path.open("w", encoding="utf-8") as f:
    for record in records:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

_sort_results_file(path, chunk_size=500)

indices = []
with path.open("r", encoding="utf-8") as f:
    for line in f:
        indices.append(json.loads(line)["row_index"])
assert indices == list(range(9000)), "external sort did not restore row order"
assert not list(TMP.glob("*.sort*")), "temporary sort chunks were not cleaned"

page, scanned = _read_jsonl_page(path, 0, 100)
assert len(page) == 100 and scanned == 100, (len(page), scanned)
assert page[0]["row_index"] == 0 and page[-1]["row_index"] == 99
page2, scanned2 = _read_jsonl_page(path, 6000, 100)
assert len(page2) == 100 and scanned2 == 6100, (len(page2), scanned2)
assert page2[0]["row_index"] == 6000

shutil.rmtree(TMP)
print("MEMORY / LAZY PAGING TESTS PASSED")
