"""Audit tab 'Data Training Model Chat' terhadap data hasil impor lokal (read-only).

Membandingkan setiap baris di sheet dengan `data/training_rows_ready.json`:
  - valid: lolos `training_data.validate_training_jsonl_line`
  - identik_byte: teks JSONL persis sama
  - identik_semantik: hasil `json.loads` sama (menoleransi escape \\u003c pada
    sel yang dipakai saat impor via API)

Pemakaian:
    python tools/verify_hf_import.py
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import sheet_logger  # noqa: E402
from training_data import validate_training_jsonl_line  # noqa: E402

SHEET_NAME = "Data Training Model Chat"
READY_PATH = os.path.join(ROOT, "data", "training_rows_ready.json")


def audit(sheet_name: str = SHEET_NAME, ready_path: str = READY_PATH) -> dict:
    local = json.load(open(ready_path, encoding="utf-8"))
    by_id = {r["Sample ID"]: r["Messages JSONL"] for r in local}

    rows, status = sheet_logger.fetch_sheet_csv_rows_ex(
        sheet_name, expected_col_name="Messages JSONL"
    )
    if not rows:
        return {"sheet": sheet_name, "status": status, "rows": 0}

    header = [c.strip() for c in rows[0]]
    i_id = header.index("Sample ID")
    i_msg = header.index("Messages JSONL")

    stat = {"sheet": sheet_name, "status": status, "rows": 0, "valid": 0,
            "invalid": 0, "hf_rows": 0, "identical_byte": 0, "identical_semantic": 0}
    seen: set[str] = set()
    for row in rows[1:]:
        if len(row) <= i_msg:
            continue
        sid = str(row[i_id]).strip()
        msg = str(row[i_msg]).strip()
        if not sid and not msg:
            continue
        stat["rows"] += 1
        ok, _err = validate_training_jsonl_line(msg)
        stat["valid" if ok else "invalid"] += 1
        if sid not in by_id:
            continue
        stat["hf_rows"] += 1
        seen.add(sid)
        if msg == by_id[sid]:
            stat["identical_byte"] += 1
            stat["identical_semantic"] += 1
            continue
        try:
            if json.loads(msg) == json.loads(by_id[sid]):
                stat["identical_semantic"] += 1
        except Exception:
            pass
    stat["missing_locally"] = len(by_id) - len(seen)
    return stat


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Audit tab 'Data Training Model Chat' (read-only).")
    parser.add_argument("--ready-path", default=READY_PATH, help="JSON referensi (default: 100 baris awal)")
    parser.add_argument("--sheet", default=SHEET_NAME)
    cli = parser.parse_args()

    result = audit(sheet_name=cli.sheet, ready_path=cli.ready_path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    expected = len(json.load(open(cli.ready_path, encoding="utf-8")))
    ok = (
        result.get("rows") == expected
        and result.get("invalid", 0) == 0
        and result.get("identical_semantic", 0) == result.get("rows")
    )
    raise SystemExit(0 if ok else 1)