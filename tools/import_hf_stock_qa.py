"""Impor dataset Q&A saham dari Hugging Face menjadi baris siap-append ke tab
'Data Training Model Chat'.

Alur kerja:
  1. Sumber mentah: Hugging Face Datasets Server API
     (`yymYYM/stock_trading_QA`, config `default`, split `train`) atau salinan
     lokal hasil unduhan (`data/hf_rows_0_100.json`).
  2. Terjemahan Bahasa Indonesia disimpan terpisah di `data/id_part*.jsonl`
     dengan format {"i": row_idx, "q": pertanyaan, "a": jawaban, "t": penalaran}
     supaya bisa diperiksa manusia sebelum masuk dataset.
  3. Setiap baris dibentuk mengikuti `training_data.DATA_TRAINING_HEADERS` dan
     divalidasi dengan `training_data.validate_training_jsonl_line` (wajib
     berisi tepat 3 pesan dan blok  ...  pada jawaban assistant).

Baris hasil impor ditandai `Source = huggingface:<dataset>` dan
`Quality Tier = EXTERNAL` agar mudah difilter atau dibersihkan. Tab tujuannya
terpisah dari `Data Training` (dataset keputusan funding-carry Walt) supaya
kedua distribusi tidak tercampur.

Pemakaian:
    python tools/import_hf_stock_qa.py --review
    python tools/import_hf_stock_qa.py --emit-batch 0 --batch-size 25
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from training_data import (  # noqa: E402
    DATA_TRAINING_HEADERS,
    validate_training_jsonl_line,
)

HF_API = "https://datasets-server.huggingface.co/rows"
HF_DATASET = "yymYYM/stock_trading_QA"
HF_CONFIG = "default"
HF_SPLIT = "train"
HF_SOURCE_TAG = f"huggingface:{HF_DATASET}"
HF_QUALITY_TIER = "EXTERNAL"
TARGET_SHEET = "Data Training Model Chat"

# Tag penalaran dibangun dari potongan string agar tidak rusak oleh lapisan editor/escape apa pun.
THINK_OPEN = "<" + "think" + ">"
THINK_CLOSE = "<" + "/think" + ">"

HF_SYSTEM_PROMPT = (
    "Kamu adalah asisten riset pasar saham yang membantu trader memahami konsep trading, "
    "analisis teknikal, analisis fundamental, pemodelan kuantitatif, dan manajemen risiko "
    "secara ringkas, akurat, dan dapat ditindaklanjuti. Tuliskan penalaran konseptual secara "
    "sistematis di dalam tag " + THINK_OPEN + "..." + THINK_CLOSE + ", lalu berikan jawaban "
    "final yang padat."
)

DATA_DIR = os.path.join(ROOT, "data")
RAW_PATH = os.path.join(DATA_DIR, "hf_rows_0_100.json")
TRANSLATION_PATTERN = os.path.join(DATA_DIR, "id_part*.jsonl")
READY_PATH = os.path.join(DATA_DIR, "training_rows_ready.json")
REVIEW_CSV_PATH = os.path.join(DATA_DIR, "training_review.csv")
LOCAL_JSONL_PATH = os.path.join(ROOT, "logs", "training_dataset_hf_stock_qa.jsonl")


def fetch_rows(*, offset: int, length: int) -> dict[str, Any]:
    """Ambil satu halaman baris dari Hugging Face Datasets Server."""
    import httpx

    params = {
        "dataset": HF_DATASET,
        "config": HF_CONFIG,
        "split": HF_SPLIT,
        "offset": offset,
        "length": length,
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(HF_API, params=params)
        resp.raise_for_status()
        return resp.json()


def load_raw(*, fetch: bool, offset: int, length: int) -> dict[str, Any]:
    """Baca data mentah dari API (bila diminta) atau dari salinan lokal."""
    if fetch:
        payload = fetch_rows(offset=offset, length=length)
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(RAW_PATH, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        return payload
    with open(RAW_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_translations() -> tuple[dict[int, dict[str, str]], list[str]]:
    """Muat semua berkas terjemahan `data/id_part*.jsonl` (urut nama berkas)."""
    translations: dict[int, dict[str, str]] = {}
    problems: list[str] = []
    for path in sorted(glob.glob(TRANSLATION_PATTERN)):
        with open(path, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                clean = line.strip()
                if not clean:
                    continue
                try:
                    item = json.loads(clean)
                    idx = int(item["i"])
                except Exception as exc:  # pragma: no cover - masukan rusak
                    problems.append(f"{os.path.basename(path)}:{lineno} tidak valid: {exc}")
                    continue
                if idx in translations:
                    problems.append(f"row_idx {idx} duplikat ({os.path.basename(path)}:{lineno})")
                    continue
                translations[idx] = {
                    "q": str(item.get("q") or "").strip(),
                    "a": str(item.get("a") or "").strip(),
                    "t": str(item.get("t") or "").strip(),
                }
    return translations, problems


def _make_sample_id(row_idx: int, question_id: str) -> str:
    """ID 12-hex deterministik agar impor berulang tidak membuat baris ganda."""
    raw = "|".join([HF_SOURCE_TAG, str(row_idx), question_id])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def build_rows(
    source: dict[str, Any],
    translations: dict[int, dict[str, str]],
    *,
    timestamp_utc: str,
) -> list[dict[str, Any]]:
    """Bentuk baris sesuai `DATA_TRAINING_HEADERS` dari sumber + terjemahan."""
    rows: list[dict[str, Any]] = []
    for item in source.get("rows", []):
        idx = int(item["row_idx"])
        tr = translations.get(idx)
        if not tr:
            continue
        messages = {
            "messages": [
                {"role": "system", "content": HF_SYSTEM_PROMPT},
                {"role": "user", "content": tr["q"]},
                {"role": "assistant", "content": f"<think>\n{tr['t']}\n\n</think>\n{tr['a']}"},
            ]
        }
        rows.append(
            {
                "Sample ID": _make_sample_id(idx, tr["q"]),
                "Timestamp (UTC)": timestamp_utc,
                "Asset": "GENERAL",
                "Sisi": "-",
                "Funding/Hari": "",
                "Vonis": "-",
                "Sentimen": "-",
                "Final Score": "",
                "Konsensus": "-",
                "Quality Tier": HF_QUALITY_TIER,
                "Source": HF_SOURCE_TAG,
                "Messages JSONL": json.dumps(messages, ensure_ascii=False),
            }
        )
    return rows


def validate_rows(
    rows: list[dict[str, Any]],
    source: dict[str, Any],
    translations: dict[int, dict[str, str]],
) -> list[str]:
    """Kumpulan masalah yang membuat baris tidak layak masuk dataset."""
    problems: list[str] = []
    expected = len(source.get("rows", []))

    missing = sorted(set(range(expected)) - set(translations))
    extra = sorted(set(translations) - set(range(expected)))
    if missing:
        problems.append(f"terjemahan hilang untuk row_idx: {missing[:15]} ({len(missing)} baris)")
    if extra:
        problems.append(f"terjemahan di luar jangkauan: {extra[:15]}")
    if len(rows) != expected:
        problems.append(f"baris terbentuk {len(rows)} != {expected} baris sumber")

    for idx, tr in translations.items():
        for key, label in (("q", "pertanyaan"), ("a", "jawaban"), ("t", "penalaran")):
            if not tr.get(key):
                problems.append(f"row_idx {idx}: {label} kosong")

    ids = [str(r["Sample ID"]) for r in rows]
    if len(set(ids)) != len(ids):
        problems.append("Sample ID tidak unik (kemungkinan pertanyaan duplikat)")

    for pos, row in enumerate(rows):
        if list(row.keys()) != DATA_TRAINING_HEADERS:
            problems.append(f"baris {pos}: urutan kolom tidak sesuai DATA_TRAINING_HEADERS")
            break
        ok, err = validate_training_jsonl_line(row["Messages JSONL"])
        if not ok:
            problems.append(f"baris {pos} ({row['Sample ID']}) gagal validator: {err}")

    for pos, row in enumerate(rows):
        for col in ("Timestamp (UTC)", "Asset", "Sisi", "Vonis", "Sentimen", "Konsensus"):
            if not str(row.get(col) or "").strip():
                problems.append(f"baris {pos}: kolom '{col}' kosong")
    return problems


def write_ready_jsonl(rows: list[dict[str, Any]]) -> int:
    """Tulis JSONL lokal terpisah supaya tidak mencampur dataset riset Walt."""
    os.makedirs(os.path.dirname(LOCAL_JSONL_PATH), exist_ok=True)
    existing: set[str] = set()
    if os.path.exists(LOCAL_JSONL_PATH):
        with open(LOCAL_JSONL_PATH, "r", encoding="utf-8") as fh:
            for line in fh:
                clean = line.strip()
                if clean:
                    existing.add(clean)
    written = 0
    with open(LOCAL_JSONL_PATH, "a", encoding="utf-8") as fh:
        for row in rows:
            line = row["Messages JSONL"]
            if line in existing:
                continue
            fh.write(line + "\n")
            existing.add(line)
            written += 1
    return written


def write_review_csv(
    rows: list[dict[str, Any]],
    source: dict[str, Any],
    translations: dict[int, dict[str, str]],
) -> str:
    """CSV berdampingan EN/ID untuk pemeriksaan manusia (UTF-8 BOM, aman di Excel)."""
    src_by_idx = {int(item["row_idx"]): item["row"] for item in source.get("rows", [])}
    with open(REVIEW_CSV_PATH, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "row_idx",
            "Question (EN)",
            "Pertanyaan (ID)",
            "Answer (EN)",
            "Jawaban (ID)",
            "Penalaran (ID)",
            "Sample ID",
            "Messages JSONL valid",
        ])
        for pos, row in enumerate(rows):
            idx = int(source["rows"][pos]["row_idx"])
            src = src_by_idx.get(idx, {})
            tr = translations.get(idx, {})
            ok, err = validate_training_jsonl_line(row["Messages JSONL"])
            writer.writerow([
                idx,
                src.get("question", ""),
                tr.get("q", ""),
                src.get("answer", ""),
                tr.get("a", ""),
                tr.get("t", ""),
                row["Sample ID"],
                "YA" if ok else f"TIDAK ({err})",
            ])
    return REVIEW_CSV_PATH


def emit_batch(rows: list[dict[str, Any]], batch_index: int, batch_size: int) -> None:
    """Cetak satu batch nilai (list of list) siap dipakai append ke Google Sheet."""
    start = batch_index * batch_size
    chunk = rows[start : start + batch_size]
    if not chunk:
        raise SystemExit(f"batch {batch_index} kosong (total baris {len(rows)})")
    values = [[row[col] for col in DATA_TRAINING_HEADERS] for row in chunk]
    # Separator rapat supaya payload konsol/append tetap kecil dan tidak terpotong.
    print(json.dumps(values, ensure_ascii=False, separators=(",", ":")))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Impor Q&A saham Hugging Face -> baris 'Data Training' (validasi + review)."
    )
    parser.add_argument("--fetch", action="store_true", help="unduh ulang data mentah dari HF API")
    parser.add_argument("--offset", type=int, default=0, help="offset baris HF (default 0)")
    parser.add_argument("--length", type=int, default=100, help="jumlah baris HF (default 100)")
    parser.add_argument("--timestamp", default="", help="Timestamp (UTC) seragam; default waktu sekarang")
    parser.add_argument("--review", action="store_true", help="tulis JSONL lokal + CSV review")
    parser.add_argument("--emit-batch", type=int, default=-1, help="cetak batch ke-N sebagai JSON")
    parser.add_argument("--batch-size", type=int, default=25, help="ukuran batch append (default 25)")
    args = parser.parse_args(argv)

    source = load_raw(fetch=args.fetch, offset=args.offset, length=args.length)
    translations, tr_problems = load_translations()
    timestamp_utc = args.timestamp.strip() or datetime.now(timezone.utc).isoformat()

    rows = build_rows(source, translations, timestamp_utc=timestamp_utc)
    problems = tr_problems + validate_rows(rows, source, translations)

    if args.emit_batch >= 0:
        if problems:
            print(json.dumps({"error": "validasi gagal", "problems": problems[:20]}, ensure_ascii=False))
            return 1
        emit_batch(rows, args.emit_batch, args.batch_size)
        return 0

    summary: dict[str, Any] = {
        "dataset": HF_DATASET,
        "target_sheet": TARGET_SHEET,
        "rows_in_page": len(source.get("rows", [])),
        "num_rows_total": source.get("num_rows_total"),
        "translations_loaded": len(translations),
        "rows_built": len(rows),
        "timestamp_utc": timestamp_utc,
        "source_tag": HF_SOURCE_TAG,
        "quality_tier": HF_QUALITY_TIER,
        "problems_count": len(problems),
        "problems": problems[:20],
    }
    if args.review:
        if problems:
            summary["written"] = False
        else:
            summary["local_jsonl_written"] = write_ready_jsonl(rows)
            summary["review_csv"] = write_review_csv(rows, source, translations)
            with open(READY_PATH, "w", encoding="utf-8") as fh:
                json.dump(rows, fh, ensure_ascii=False, indent=2)
            summary["ready_json"] = READY_PATH
            summary["written"] = True
            summary["batches"] = (
                (len(rows) + args.batch_size - 1) // args.batch_size if args.batch_size else 0
            )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())