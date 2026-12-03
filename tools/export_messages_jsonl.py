"""Ekstrak kolom 'Messages JSONL' dari Google Sheet menjadi file .jsonl siap fine-tuning.

Dipakai untuk menyiapkan dataset pembelajaran **Asisten Riset Pasar Saham**:

  * Sumber utama: tab `Data Training Model Chat` (7.165 sampel Q&A pasar saham).
  * Setiap sel divalidasi dengan `training_data.validate_training_jsonl_line`
    (wajib tepat 3 pesan: system, user, assistant + blok  ...  ).
  * Dedupe ganda: baris identik (hash) dan pertanyaan duplikat (isi pesan user).
  * Output UTF-8 tanpa BOM, 1 objek JSON per baris (format chat-messages SFT),
    plus split validasi dan manifest statistik.

Pemakaian:
    python tools/export_messages_jsonl.py --dry-run
    python tools/export_messages_jsonl.py
    python tools/export_messages_jsonl.py --with-sheet "Data Training" --out logs/asisten_sft_all.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import push_rows_to_sheet as P  # noqa: E402
from training_data import validate_training_jsonl_line  # noqa: E402

DEFAULT_KEY = os.path.join(ROOT, "data", "gcp_service_account.json")
DEFAULT_OUT = os.path.join(ROOT, "logs", "asisten_riset_pasar_saham_sft.jsonl")
DEFAULT_VAL = os.path.join(ROOT, "logs", "asisten_riset_pasar_saham_val.jsonl")
MANIFEST = os.path.join(ROOT, "data", "sft_manifest.json")
MSG_COL = 11  # kolom L


def _norm_user_prompt(text: str) -> str:
    """Normalisasi pertanyaan user untuk deteksi duplikat isi."""
    lowered = re.sub(r"\s+", " ", text.strip().lower())
    return re.sub(r"[^a-z0-9 ]", "", lowered)


def read_sheet_rows(token: str, spreadsheet_id: str, sheet: str) -> list[list[Any]]:
    """Ambil seluruh baris data (A2:L) satu tab."""
    data = P.api_get(
        token,
        f"{spreadsheet_id}/values/'{sheet}'!A2:L",
        {"majorDimension": "ROWS", "valueRenderOption": "UNFORMATTED_VALUE"},
    )
    return data.get("values", [])


def collect(
    token: str,
    spreadsheet_id: str,
    sheets: list[str],
    *,
    dedupe_user: bool,
) -> dict[str, Any]:
    """Kumpulkan, validasi, dan dedupe baris JSONL dari beberapa tab."""
    stats = {
        "sheets": {},
        "rows_read": 0,
        "invalid": 0,
        "invalid_samples": [],
        "duplicate_exact": 0,
        "duplicate_user": 0,
    }
    lines: list[str] = []
    seen_line: set[str] = set()
    seen_user: set[str] = set()

    for sheet in sheets:
        rows = read_sheet_rows(token, spreadsheet_id, sheet)
        kept = 0
        for row in rows:
            if not row:
                continue
            stats["rows_read"] += 1
            if len(row) <= MSG_COL:
                stats["invalid"] += 1
                continue
            raw = str(row[MSG_COL]).strip()
            if not raw:
                stats["invalid"] += 1
                continue
            ok, err = validate_training_jsonl_line(raw)
            if not ok:
                stats["invalid"] += 1
                if len(stats["invalid_samples"]) < 5:
                    stats["invalid_samples"].append({
                        "sheet": sheet, "sample_id": str(row[0]).strip(), "error": err,
                    })
                continue
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            if digest in seen_line:
                stats["duplicate_exact"] += 1
                continue
            if dedupe_user:
                try:
                    user_text = json.loads(raw)["messages"][1]["content"]
                except Exception:
                    user_text = ""
                key = _norm_user_prompt(user_text)
                if key and key in seen_user:
                    stats["duplicate_user"] += 1
                    continue
                if key:
                    seen_user.add(key)
            seen_line.add(digest)
            lines.append(raw)
            kept += 1
        stats["sheets"][sheet] = {"rows": len(rows), "kept": kept}
    stats["kept"] = len(lines)
    return {"lines": lines, "stats": stats}


def write_dataset(
    lines: list[str],
    out_path: str,
    val_path: str,
    val_ratio: float,
    seed: int,
) -> dict[str, Any]:
    """Tulis file JSONL utama + split validasi (deterministik)."""
    import random

    ordered = list(lines)
    random.Random(seed).shuffle(ordered)
    val_n = int(round(len(ordered) * val_ratio)) if val_ratio > 0 else 0
    val = ordered[:val_n]
    train = ordered[val_n:]

    for path in {os.path.dirname(out_path), os.path.dirname(val_path)}:
        if path:
            os.makedirs(path, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        for line in train:
            fh.write(line + "\n")
    if val:
        with open(val_path, "w", encoding="utf-8", newline="\n") as fh:
            for line in val:
                fh.write(line + "\n")
    return {"train": len(train), "val": len(val)}


def verify_file(path: str) -> dict[str, Any]:
    """Baca ulang file dan pastikan setiap baris valid + tidak ada duplikat."""
    total = valid = invalid = dup = 0
    seen: set[str] = set()
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            clean = line.rstrip("\n")
            if not clean.strip():
                continue
            total += 1
            ok, _err = validate_training_jsonl_line(clean)
            if ok:
                valid += 1
            else:
                invalid += 1
            digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()
            if digest in seen:
                dup += 1
            seen.add(digest)
    return {"lines": total, "valid": valid, "invalid": invalid, "duplicate": dup}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ekstrak kolom 'Messages JSONL' Google Sheet -> file .jsonl SFT."
    )
    parser.add_argument("--key-file", default=DEFAULT_KEY)
    parser.add_argument("--spreadsheet-id", default=P.DEFAULT_SPREADSHEET)
    parser.add_argument("--sheet", action="append", default=[],
                        help="tab sumber (bisa diulang); default 'Data Training Model Chat'")
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--val-out", default=DEFAULT_VAL)
    parser.add_argument("--val-ratio", type=float, default=0.02, help="porsi split validasi (default 0.02)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-dedupe-user", action="store_true", help="jangan dedupe pertanyaan duplikat")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if not (args.spreadsheet_id or "").strip():
        print("spreadsheet-id wajib diisi (--spreadsheet-id atau env GOOGLE_SHEET_ID)")
        return 2
    sheets = args.sheet or ["Data Training Model Chat"]
    if not os.path.exists(args.key_file):
        print(f"file key tidak ditemukan: {args.key_file}")
        return 2

    token = P.get_token(args.key_file)
    result = collect(token, args.spreadsheet_id, sheets, dedupe_user=not args.no_dedupe_user)
    lines, stats = result["lines"], result["stats"]
    print(json.dumps({"sumber": sheets, **stats}, ensure_ascii=False, indent=2))
    if args.dry_run:
        print("dry-run: file tidak ditulis")
        return 0
    if not lines:
        print("tidak ada baris valid; batal menulis")
        return 1

    split = write_dataset(lines, args.out, args.val_out, args.val_ratio, args.seed)
    train_check = verify_file(args.out)
    val_check = verify_file(args.val_out) if split["val"] else None

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "Asisten Riset Pasar Saham (SFT chat-messages)",
        "sheets": sheets,
        "spreadsheet_id": args.spreadsheet_id,
        "stats": stats,
        "split": split,
        "files": {
            "train": {"path": os.path.relpath(args.out, ROOT), **train_check},
            "val": ({"path": os.path.relpath(args.val_out, ROOT), **val_check} if val_check else None),
        },
        "train_sha256": hashlib.sha256(open(args.out, "rb").read()).hexdigest(),
    }
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)

    print(f"train: {args.out} -> {train_check}")
    if val_check:
        print(f"val  : {args.val_out} -> {val_check}")
    print(f"manifest: {MANIFEST}")
    ok = (
        train_check["invalid"] == 0
        and train_check["duplicate"] == 0
        and (val_check is None or (val_check["invalid"] == 0 and val_check["duplicate"] == 0))
        and train_check["lines"] + (val_check["lines"] if val_check else 0) == len(lines)
    )
    print("HASIL:", "OK" if ok else "PERIKSA")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())