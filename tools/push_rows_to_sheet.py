"""Push baris training ke tab Google Sheet memakai Service Account (Sheets API v4).

Dirancang untuk volume besar (ribuan baris): kirim per chunk, idempoten lewat
dedupe kolom `Sample ID`, dan otomatis menyiapkan tab + header bila belum ada.

Prasyarat:
  1. Buat Service Account di Google Cloud, unduh JSON key.
  2. Share spreadsheet ke email service account (`...iam.gserviceaccount.com`) sebagai Editor.

Pemakaian:
    python tools/push_rows_to_sheet.py --key-file data/gcp_service_account.json \
        --rows-file data/training_rows_all.json --sheet "Data Training Model Chat" --dry-run
    python tools/push_rows_to_sheet.py --key-file data/gcp_service_account.json \
        --rows-file data/training_rows_all.json --sheet "Data Training Model Chat"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Optional

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from training_data import DATA_TRAINING_HEADERS, validate_training_jsonl_line  # noqa: E402

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
API = "https://sheets.googleapis.com/v4/spreadsheets"
DEFAULT_SPREADSHEET = os.getenv("GOOGLE_SHEET_ID", "").strip()


def get_token(key_file: str) -> str:
    """Ambil access token OAuth dari file JSON service account."""
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(key_file, scopes=SCOPES)
    creds.refresh(Request())
    if not creds.token:
        raise RuntimeError("gagal memperoleh access token service account")
    return creds.token


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def api_get(token: str, path: str, params: Optional[dict] = None) -> dict:
    with httpx.Client(timeout=60.0) as client:
        resp = client.get(f"{API}/{path}", headers=_headers(token), params=params or {})
    if resp.status_code >= 400:
        raise RuntimeError(f"GET {path} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def api_post(token: str, path: str, body: dict, params: Optional[dict] = None) -> dict:
    with httpx.Client(timeout=180.0) as client:
        resp = client.post(f"{API}/{path}", headers=_headers(token), json=body, params=params or {})
    if resp.status_code >= 400:
        raise RuntimeError(f"POST {path} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def ensure_sheet(token: str, spreadsheet_id: str, title: str, min_rows: int) -> int:
    """Pastikan tab ada dan kapasitas barisnya cukup; kembalikan sheetId."""
    meta = api_get(token, spreadsheet_id, {"fields": "sheets(properties(sheetId,title,gridProperties))"})
    for sheet in meta.get("sheets", []):
        props = sheet.get("properties", {})
        if props.get("title") == title:
            sheet_id = int(props["sheetId"])
            current = int(props.get("gridProperties", {}).get("rowCount", 0))
            if current < min_rows:
                api_post(
                    token,
                    f"{spreadsheet_id}:batchUpdate",
                    {"requests": [{"appendDimension": {
                        "sheetId": sheet_id, "dimension": "ROWS",
                        "length": min_rows - current,
                    }}]},
                )
                print(f"tab '{title}' diperluas: {current} -> {min_rows} baris")
            return sheet_id
    resp = api_post(
        token,
        f"{spreadsheet_id}:batchUpdate",
        {"requests": [{"addSheet": {"properties": {
            "title": title,
            "gridProperties": {"rowCount": max(min_rows, 1000), "columnCount": 12},
        }}}]},
    )
    sheet_id = int(resp["replies"][0]["addSheet"]["properties"]["sheetId"])
    print(f"tab '{title}' dibuat (sheetId={sheet_id})")
    return sheet_id


def read_existing_ids(token: str, spreadsheet_id: str, title: str) -> set[str]:
    """Kumpulkan Sample ID yang sudah ada di kolom A untuk dedupe."""
    rng = f"'{title}'!A2:A"
    with httpx.Client(timeout=120.0) as client:
        resp = client.get(
            f"{API}/{spreadsheet_id}/values/{rng}",
            headers=_headers(token),
            params={"majorDimension": "ROWS"},
        )
    if resp.status_code == 404:
        return set()
    if resp.status_code >= 400:
        raise RuntimeError(f"GET values -> {resp.status_code}: {resp.text[:300]}")
    values = resp.json().get("values", [])
    return {str(row[0]).strip() for row in values if row and str(row[0]).strip()}


def ensure_header(token: str, spreadsheet_id: str, title: str) -> None:
    """Tulis baris header bila A1 masih kosong."""
    with httpx.Client(timeout=60.0) as client:
        resp = client.get(
            f"{API}/{spreadsheet_id}/values/'{title}'!A1:L1",
            headers=_headers(token),
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"GET header -> {resp.status_code}: {resp.text[:200]}")
    existing = resp.json().get("values", [[]])
    if existing and existing[0] and str(existing[0][0]).strip():
        return
    api_post(
        token,
        f"{spreadsheet_id}/values/'{title}'!A1:L1",
        {"values": [DATA_TRAINING_HEADERS]},
        {"valueInputOption": "RAW"},
    )
    print("header 12 kolom ditulis ke baris 1")


def append_rows(
    token: str,
    spreadsheet_id: str,
    title: str,
    rows: list[dict[str, Any]],
    chunk: int = 400,
) -> int:
    """Append baris per chunk; kembalikan jumlah baris terkirim."""
    sent = 0
    total = len(rows)
    for start in range(0, total, chunk):
        batch = rows[start : start + chunk]
        values = [[row.get(col, "") for col in DATA_TRAINING_HEADERS] for row in batch]
        resp = api_post(
            token,
            f"{spreadsheet_id}/values/'{title}'!A:L:append",
            {"values": values, "majorDimension": "ROWS"},
            {"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
        )
        updates = resp.get("updates", {})
        sent += int(updates.get("updatedRows", len(batch)))
        rng = updates.get("updatedRange", "?")
        print(f"  {sent}/{total} baris terkirim (range {rng})")
        time.sleep(0.5)
    return sent


def load_rows(path: str) -> list[dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        rows = json.load(fh)
    valid: list[dict[str, Any]] = []
    invalid = 0
    for row in rows:
        ok, _err = validate_training_jsonl_line(str(row.get("Messages JSONL") or ""))
        if ok:
            valid.append(row)
        else:
            invalid += 1
    if invalid:
        print(f"peringatan: {invalid} baris gagal validasi JSONL dan dilewati")
    return valid


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Push baris training ke Google Sheet via Service Account."
    )
    parser.add_argument("--key-file", required=True, help="path JSON service account")
    parser.add_argument("--spreadsheet-id", default=DEFAULT_SPREADSHEET)
    parser.add_argument("--sheet", default="Data Training Model Chat")
    parser.add_argument("--rows-file", default=os.path.join(ROOT, "data", "training_rows_all.json"))
    parser.add_argument("--chunk", type=int, default=400)
    parser.add_argument("--dry-run", action="store_true", help="hanya hitung, tanpa menulis")
    args = parser.parse_args(argv)

    if not (args.spreadsheet_id or "").strip():
        print("spreadsheet-id wajib diisi (--spreadsheet-id atau env GOOGLE_SHEET_ID)")
        return 2
    if not os.path.exists(args.key_file):
        print(f"file key tidak ditemukan: {args.key_file}")
        return 2
    rows = load_rows(args.rows_file)
    print(f"baris siap dikirim: {len(rows)}")
    if not rows:
        return 1

    token = get_token(args.key_file)
    existing = read_existing_ids(token, args.spreadsheet_id, args.sheet)
    print(f"baris sudah ada di sheet: {len(existing)} (dipakai untuk dedupe)")
    fresh = [row for row in rows if str(row.get("Sample ID")).strip() not in existing]
    print(f"baru akan ditambahkan: {len(fresh)} | dilewati karena duplikat: {len(rows) - len(fresh)}")

    if args.dry_run:
        print("dry-run: tidak ada penulisan dilakukan")
        return 0
    if not fresh:
        print("tidak ada baris baru; selesai")
        return 0

    ensure_sheet(token, args.spreadsheet_id, args.sheet, min_rows=len(existing) + len(fresh) + 10)
    ensure_header(token, args.spreadsheet_id, args.sheet)
    sent = append_rows(token, args.spreadsheet_id, args.sheet, fresh, chunk=args.chunk)
    print(f"selesai: {sent} baris ditambahkan ke '{args.sheet}'")
    return 0 if sent == len(fresh) else 1


if __name__ == "__main__":
    raise SystemExit(main())