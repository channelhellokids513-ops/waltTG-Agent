"""Terjemahan massal dataset Q&A Hugging Face -> sampel SFT 'Data Training Model Chat'.

Skala: 7.165 baris (100 pertama sudah diimpor manual). Tool ini:

  1. Mengunduh halaman `/rows` Hugging Face Datasets Server dan menyimpannya
     ke cache lokal (`data/hf_pages/page_<offset>.json`) — hemat panggilan API.
  2. Menerjemahkan pertanyaan & jawaban ke Bahasa Indonesia dalam batch,
     memakai DashScope OpenAI-compatible (model dari `DASHSCOPE_MODEL`),
     dan meminta blok penalaran ringkas ("Inti: ... Implikasi: ...").
  3. Menyimpan hasil per baris ke `data/hf_translated.jsonl` sehingga proses
     bisa dilanjutkan kapan saja (resumable, idempoten per `row_idx`).
  4. Memvalidasi hasil (kelengkapan, panjang, tidak tertinggal bahasa Inggris)
     dan MERETRY batch yang gagal; kegagalan permanen dicatat ke
     `data/hf_failed.jsonl`.
  5. Membentuk baris siap-append (12 kolom sama dengan `Data Training`) lalu
     menulis `data/training_rows_all.json` + `data/training_review_all.csv`.
     Bila `--webhook-url` (Apps Script) tersedia, baris langsung dikirim ke
     sheet via `training_data.log_training_samples` (dedupe Sample ID).

Pemakaian:
    python tools/translate_hf_stock_qa.py --limit 40 --workers 2      # pilot
    python tools/translate_hf_stock_qa.py --limit 7065 --workers 6    # penuh
    python tools/translate_hf_stock_qa.py --emit-rows --webhook-url https://script.google.com/macros/s/XXX/exec
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import httpx  # noqa: E402

from import_hf_stock_qa import (  # noqa: E402
    DATA_TRAINING_HEADERS,
    HF_CONFIG,
    HF_DATASET,
    HF_QUALITY_TIER,
    HF_SOURCE_TAG,
    HF_SPLIT,
    HF_SYSTEM_PROMPT,
    THINK_CLOSE,
    THINK_OPEN,
    _make_sample_id,
)
from training_data import validate_training_jsonl_line  # noqa: E402

HF_API = "https://datasets-server.huggingface.co/rows"
DASHSCOPE_BASE = "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
PAGE_SIZE = 100  # batas maksimal endpoint /rows

# Diubah lewat --base-url / --api-key-env agar mudah berpindah provider tanpa edit kode.
_BASE_URL = DASHSCOPE_BASE
_API_KEY_ENV = "DASHSCOPE_API_KEY"

DATA_DIR = os.path.join(ROOT, "data")
PAGE_DIR = os.path.join(DATA_DIR, "hf_pages")
CACHE_PATH = os.path.join(DATA_DIR, "hf_translated.jsonl")
FAILED_PATH = os.path.join(DATA_DIR, "hf_failed.jsonl")
ROWS_OUT = os.path.join(DATA_DIR, "training_rows_all.json")
REVIEW_CSV = os.path.join(DATA_DIR, "training_review_all.csv")
SHEET_CSV = os.path.join(DATA_DIR, "training_import_sheet.csv")

_CACHE_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
_RATE_LOCK = threading.Lock()
_RATE_STATE: dict[str, float] = {"next_at": 0.0}
_MIN_INTERVAL_SEC = 0.35  # ~2.8 permintaan/detik, aman untuk kuota DashScope


class RateLimited(Exception):
    """429 dari penyedia model; bawa saran jeda agar batch diulang, bukan dipecah."""

    def __init__(self, retry_after: float = 20.0):
        super().__init__(f"rate limited ({retry_after:.0f}s)")
        self.retry_after = retry_after


def _throttle() -> None:
    """Batasi laju permintaan global (lintas thread) agar tidak menabrak 429."""
    with _RATE_LOCK:
        now = time.time()
        slot = max(now, _RATE_STATE["next_at"])
        _RATE_STATE["next_at"] = slot + _MIN_INTERVAL_SEC
    wait = slot - now
    if wait > 0:
        time.sleep(wait)


def _load_env_file() -> None:
    """Ambil kunci API dari .env bila belum ada di environment (tanpa menimpa)."""
    for key in (
        "DASHSCOPE_API_KEY",
        "DASHSCOPE_BASE_URL",
        "DASHSCOPE_MODEL",
        "DASHSCOPE_API_GEMINI_KEY",
        "GEMINI_BASE_URL",
        "GOOGLE_SHEET_WEBHOOK_URL",
    ):
        if (os.environ.get(key) or "").strip():
            continue
        env_path = os.path.join(ROOT, ".env")
        if not os.path.exists(env_path):
            return
        with open(env_path, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                clean = line.strip()
                if clean.startswith(key + "="):
                    os.environ[key] = clean.split("=", 1)[1].strip().strip('"').strip("'")
                    break


def log(msg: str) -> None:
    with _LOG_LOCK:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch_page(offset: int, length: int = PAGE_SIZE) -> dict[str, Any]:
    """Unduh satu halaman baris HF (memakai cache berkas bila sudah ada)."""
    os.makedirs(PAGE_DIR, exist_ok=True)
    path = os.path.join(PAGE_DIR, f"page_{offset:05d}.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    params = {
        "dataset": HF_DATASET,
        "config": HF_CONFIG,
        "split": HF_SPLIT,
        "offset": offset,
        "length": length,
    }
    with httpx.Client(timeout=45.0) as client:
        resp = client.get(HF_API, params=params)
        resp.raise_for_status()
        payload = resp.json()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    return payload


def iter_source_rows(offset: int, limit: int):
    """Iterator baris sumber (row_idx, question, answer) mulai offset tertentu."""
    produced = 0
    cursor = offset
    while produced < limit:
        take = min(PAGE_SIZE, limit - produced)
        page = fetch_page(cursor, take)
        page_rows = page.get("rows", [])
        if not page_rows:
            return
        for item in page_rows:
            yield int(item["row_idx"]), str(item["row"].get("question") or ""), str(item["row"].get("answer") or "")
            produced += 1
            if produced >= limit:
                return
        cursor += len(page_rows)


PROMPT_SYSTEM = (
    "Kamu penerjemah teknis bidang pasar modal. Terjemahkan pertanyaan dan jawaban tentang "
    "trading/analisis saham dari bahasa Inggris ke Bahasa Indonesia yang natural, akurat, dan "
    "mempertahankan istilah teknis yang lazim (mis. moving average, RSI, MACD, gap, breakout). "
    "Untuk setiap item, tambahkan penalaran ringkas dua bagian dalam Bahasa Indonesia: "
    "'Inti: <gagasan utama>' dan 'Implikasi: <implikasi praktis bagi trader>'. "
    "Balas HANYA JSON berbentuk {\"items\":[{\"i\":<int>,\"q\":\"...\",\"a\":\"...\",\"t\":\"...\"}]} "
    "dan pastikan setiap nilai satu baris tanpa karakter baris baru."
)

ID_MARKERS = (
    " yang ", " dan ", " dengan ", " untuk ", " dari ", " pada ", " adalah ", " atau ",
    " tidak ", " dapat ", " akan ", " dalam ", " secara ", " kepada ", " para ", " bagi ",
    " karena ", " sehingga ", " lebih ", " juga ", " ini ", " itu ", " oleh ", " terhadap ",
    " merupakan ", " melalui ", " agar ", " saat ", " antar ", " banyak ", " dapat ",
    " saham ", " harga ", " pasar ", " risiko ", " analisis ", " trading ", " investor ",
)

EN_MARKERS = (
    " the ", " and ", " of ", " to ", " is ", " are ", " for ", " with ", " that ",
    " this ", " from ", " by ", " as ", " on ", " in ", " can ", " will ", " have ",
)


def load_cache() -> dict[int, dict[str, str]]:
    """Muat terjemahan yang sudah ada (manual id_part*.jsonl + cache bulk)."""
    cache: dict[int, dict[str, str]] = {}
    paths = sorted(glob.glob(os.path.join(DATA_DIR, "id_part*.jsonl")))
    if os.path.exists(CACHE_PATH):
        paths.append(CACHE_PATH)
    for path in paths:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                clean = line.strip()
                if not clean:
                    continue
                try:
                    item = json.loads(clean)
                    idx = int(item["i"])
                except Exception:
                    continue
                q = str(item.get("q") or "").strip()
                a = str(item.get("a") or "").strip()
                t = str(item.get("t") or "").strip()
                if q and a and t:
                    cache.setdefault(idx, {"q": q, "a": a, "t": t})
    return cache


def append_cache(items: list[dict[str, Any]]) -> None:
    """Simpan hasil terjemahan per baris agar aman bila proses dihentikan."""
    if not items:
        return
    with _CACHE_LOCK:
        with open(CACHE_PATH, "a", encoding="utf-8") as fh:
            for item in items:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")


def append_failed(items: list[dict[str, Any]]) -> None:
    if not items:
        return
    with _CACHE_LOCK:
        with open(FAILED_PATH, "a", encoding="utf-8") as fh:
            for item in items:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")


def _hits(text: str, markers: tuple[str, ...]) -> int:
    lowered = f" {text.lower()} "
    return sum(lowered.count(marker) for marker in markers)


def _id_hits(text: str) -> int:
    return _hits(text, ID_MARKERS)


def _en_hits(text: str) -> int:
    return _hits(text, EN_MARKERS)


def validate_item(src_q: str, src_a: str, item: dict[str, Any]) -> Optional[str]:
    """Kembalikan alasan penolakan, atau None bila terjemahan layak dipakai."""
    q = str(item.get("q") or "").strip()
    a = str(item.get("a") or "").strip()
    t = str(item.get("t") or "").strip()
    if len(q) < 8:
        return "pertanyaan terlalu pendek"
    if len(a) < 20:
        return "jawaban terlalu pendek"
    if len(t) < 40:
        return "penalaran terlalu pendek"
    if "\n" in q or "\n" in a or "\n" in t:
        return "mengandung baris baru"
    if q.lower() == src_q.strip().lower():
        return "pertanyaan tidak diterjemahkan"
    if a.lower() == src_a.strip().lower():
        return "jawaban tidak diterjemahkan"
    id_score = _id_hits(q + " " + a)
    en_score = _en_hits(a)
    if id_score < 2:
        return "tidak terdeteksi sebagai Bahasa Indonesia"
    if en_score >= 3 and en_score > id_score:
        return "teks tampak masih bahasa Inggris"
    ratio = len(a) / max(1, len(src_a))
    if not (0.45 <= ratio <= 3.0):
        return f"rasio panjang jawaban janggal ({ratio:.2f})"
    if not t.lower().startswith("inti"):
        return "penalaran tidak diawali 'Inti:'"
    return None


def _post_chat(messages: list[dict], model: str, timeout: float = 120.0) -> dict[str, Any]:
    api_key = (os.environ.get(_API_KEY_ENV) or "").strip()
    if not api_key:
        raise RuntimeError(f"{_API_KEY_ENV} tidak tersedia")
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    with httpx.Client(
        base_url=_BASE_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
    ) as client:
        _throttle()
        resp = client.post("/chat/completions", json=payload)
        if resp.status_code == 400 and "response_format" in payload:
            # Sebagian router/proxy menolak response_format; ulangi tanpa itu.
            payload.pop("response_format", None)
            resp = client.post("/chat/completions", json=payload)
        if resp.status_code == 429:
            try:
                suggested = float(resp.headers.get("Retry-After") or 20)
            except (TypeError, ValueError):
                suggested = 20.0
            raise RateLimited(min(60.0, max(5.0, suggested)))
        resp.raise_for_status()
        data = resp.json()
    content = data["choices"][0]["message"]["content"]
    content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.MULTILINE).strip()
    return json.loads(content)


def translate_batch(
    items: list[tuple[int, str, str]], model: str, depth: int = 0
) -> list[dict[str, Any]]:
    """Terjemahkan satu batch; bila ada yang gagal, batch dipecah rekursif."""
    if not items:
        return []
    payload = [{"i": idx, "q": q, "a": a} for idx, q, a in items]
    messages = [
        {"role": "system", "content": PROMPT_SYSTEM},
        {"role": "user", "content": json.dumps({"items": payload}, ensure_ascii=False)},
    ]

    def _split_and_go(subset: list[tuple[int, str, str]]) -> list[dict[str, Any]]:
        if len(subset) == 1:
            append_failed([{"i": subset[0][0], "reason": "gagal divalidasi/diterjemahkan"}])
            return []
        mid = max(1, len(subset) // 2)
        return translate_batch(subset[:mid], model, depth + 1) + translate_batch(
            subset[mid:], model, depth + 1
        )

    for attempt in range(1, 7):
        try:
            data = _post_chat(messages, model)
            got = {int(entry["i"]): entry for entry in data.get("items", []) if "i" in entry}
            good: list[dict[str, Any]] = []
            bad: list[tuple[int, str, str]] = []
            for idx, src_q, src_a in items:
                entry = got.get(idx)
                if entry is None or validate_item(src_q, src_a, entry):
                    bad.append((idx, src_q, src_a))
                    continue
                good.append({
                    "i": idx,
                    "q": str(entry["q"]).strip(),
                    "a": str(entry["a"]).strip(),
                    "t": str(entry["t"]).strip(),
                })
            if not bad:
                return good
            return good + _split_and_go(bad)
        except RateLimited as exc:
            wait_s = min(90.0, exc.retry_after) + random.uniform(0.0, 2.0)
            log(f"  ~ 429 rate limit, jeda {wait_s:.0f}s (percobaan {attempt}/6)")
            time.sleep(wait_s)
            continue
        except Exception as exc:  # noqa: BLE001
            wait_s = min(25.0, 1.5 * (2 ** attempt)) + random.uniform(0.0, 1.0)
            log(f"  ! error ({type(exc).__name__}: {str(exc)[:90]}) percobaan {attempt}/6, tunggu {wait_s:.1f}s")
            time.sleep(wait_s)

    return _split_and_go(items)


def build_rows(
    source_rows: list[tuple[int, str, str]],
    cache: dict[int, dict[str, str]],
    timestamp_utc: str,
) -> list[dict[str, Any]]:
    """Bentuk baris 12 kolom (schema Data Training) dari cache terjemahan."""
    rows: list[dict[str, Any]] = []
    for idx, src_q, src_a in source_rows:
        tr = cache.get(idx)
        if not tr:
            continue
        messages = {
            "messages": [
                {"role": "system", "content": HF_SYSTEM_PROMPT},
                {"role": "user", "content": tr["q"]},
                {"role": "assistant", "content": f"{THINK_OPEN}\n{tr['t']}\n\n{THINK_CLOSE}\n{tr['a']}"},
            ]
        }
        line = json.dumps(messages, ensure_ascii=False)
        ok, _err = validate_training_jsonl_line(line)
        if not ok:
            continue
        rows.append({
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
            "Messages JSONL": line,
        })
    return rows


def write_outputs(
    source_rows: list[tuple[int, str, str]],
    rows: list[dict[str, Any]],
    cache: dict[int, dict[str, str]],
) -> None:
    """Tulis JSON baris siap-append + CSV review EN/ID."""
    with open(ROWS_OUT, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False)
    by_id = {r["Sample ID"]: r for r in rows}
    with open(REVIEW_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["row_idx", "Question (EN)", "Pertanyaan (ID)", "Answer (EN)",
                         "Jawaban (ID)", "Penalaran (ID)", "Sample ID"])
        for idx, src_q, src_a in source_rows:
            tr = cache.get(idx)
            if not tr:
                continue
            sid = _make_sample_id(idx, tr["q"])
            if sid not in by_id:
                continue
            writer.writerow([idx, src_q, tr["q"], src_a, tr["a"], tr["t"], sid])
    log(f"output: {ROWS_OUT} ({len(rows)} baris) + {REVIEW_CSV}")
    # CSV 12 kolom sesuai header sheet, untuk File -> Import -> Append to current sheet.
    with open(SHEET_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(DATA_TRAINING_HEADERS)
        for row in rows:
            writer.writerow([row.get(col, "") for col in DATA_TRAINING_HEADERS])
    log(f"csv import sheet: {SHEET_CSV} ({len(rows)} baris x {len(DATA_TRAINING_HEADERS)} kolom)")


def push_to_sheet(
    rows: list[dict[str, Any]],
    webhook_url: str,
    sheet_name: str,
    chunk: int = 200,
) -> int:
    """Kirim baris ke sheet via Apps Script webhook (dedupe berdasarkan Sample ID)."""
    import sheet_logger

    url = sheet_logger._normalize_webhook_url(webhook_url)
    sent = 0
    for start in range(0, len(rows), chunk):
        batch = rows[start : start + chunk]
        payload = {
            "action": "log_training_data",
            "sheet": sheet_name,
            "header": DATA_TRAINING_HEADERS,
            "records": batch,
            "rows": [[r.get(c, "") for c in DATA_TRAINING_HEADERS] for r in batch],
            "dedupe": {"field": "Sample ID", "scan_rows": 12000},
        }
        if not sheet_logger._post_webhook(payload, url):
            log(f"  ! gagal kirim batch {start}-{start + len(batch)}")
            break
        sent += len(batch)
        log(f"  → terkirim {sent}/{len(rows)}")
    return sent


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Terjemahan massal Q&A Hugging Face -> baris 'Data Training Model Chat'."
    )
    parser.add_argument("--offset", type=int, default=100, help="row_idx awal (default 100)")
    parser.add_argument("--limit", type=int, default=100, help="jumlah baris diproses (default 100)")
    parser.add_argument("--batch", type=int, default=8, help="item per permintaan LLM (default 8)")
    parser.add_argument("--workers", type=int, default=4, help="permintaan paralel (default 4)")
    parser.add_argument("--model", default="", help="model (default dari .env)")
    parser.add_argument("--base-url", default="", help="base URL OpenAI-compatible (default DashScope)")
    parser.add_argument("--api-key-env", default="", help="nama env var berisi API key")
    parser.add_argument("--emit-rows", action="store_true", help="hanya bentuk output, tanpa menerjemahkan")
    parser.add_argument("--webhook-url", default="", help="Apps Script webhook untuk kirim ke sheet")
    parser.add_argument("--sheet-name", default="Data Training Model Chat")
    parser.add_argument("--timestamp", default="", help="Timestamp (UTC) seragam")
    args = parser.parse_args(argv)

    _load_env_file()
    global _BASE_URL, _API_KEY_ENV
    _BASE_URL = (
        args.base_url.strip()
        or (os.environ.get("DASHSCOPE_BASE_URL") or "").strip()
        or DASHSCOPE_BASE
    ).rstrip("/")
    if args.api_key_env.strip():
        _API_KEY_ENV = args.api_key_env.strip()
    model = args.model.strip() or os.environ.get("DASHSCOPE_MODEL", "glm-5.3-prime").strip()
    log(f"model={model} base={_BASE_URL} key_env={_API_KEY_ENV}")
    started = time.time()

    log(f"mengumpulkan {args.limit} baris sumber mulai row_idx {args.offset} ...")
    source_rows: list[tuple[int, str, str]] = list(
        iter_source_rows(args.offset, args.limit)
    )
    log(f"sumber siap: {len(source_rows)} baris")

    cache = load_cache()
    log(f"cache terjemahan tersedia: {len(cache)} baris")

    if not args.emit_rows:
        todo = [row for row in source_rows if row[0] not in cache]
        log(f"perlu diterjemahkan: {len(todo)} baris (sudah ada: {len(source_rows) - len(todo)})")
        batches = [todo[i : i + args.batch] for i in range(0, len(todo), args.batch)]
        done = 0
        failed_batches = 0
        batches_done = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {pool.submit(translate_batch, b, model): len(b) for b in batches}
            for fut in as_completed(futures):
                try:
                    results = fut.result()
                except Exception as exc:  # noqa: BLE001
                    failed_batches += 1
                    log(f"  ! batch gagal total: {type(exc).__name__}: {exc}")
                    continue
                if results:
                    append_cache(results)
                    for item in results:
                        cache[int(item["i"])] = {
                            "q": item["q"], "a": item["a"], "t": item["t"],
                        }
                done += len(results)
                batches_done += 1
                total = len(todo)
                if batches_done % 10 != 0 and done < total:
                    continue
                pct = (done / total * 100) if total else 100.0
                elapsed = max(0.001, time.time() - started)
                speed = done / elapsed
                eta_min = ((total - done) / speed / 60) if speed > 0 else 0
                log(f"progres {done}/{total} ({pct:.1f}%) | {speed:.2f} baris/det | ETA {eta_min:.1f} mnt | gagal_batch={failed_batches}")
        log(f"terjemahan selesai: {done} baru, total cache {len(cache)}")

    timestamp_utc = args.timestamp.strip() or datetime.now(timezone.utc).isoformat()
    rows = build_rows(source_rows, cache, timestamp_utc)
    write_outputs(source_rows, rows, cache)
    missing = len(source_rows) - len(rows)
    log(f"baris siap: {len(rows)} | belum lengkap: {missing}")

    webhook = args.webhook_url.strip() or os.environ.get("GOOGLE_SHEET_WEBHOOK_URL", "").strip()
    if webhook and rows:
        log(f"mengirim ke sheet '{args.sheet_name}' via webhook ...")
        pushed = push_to_sheet(rows, webhook, args.sheet_name)
        log(f"selesai kirim: {pushed}/{len(rows)} baris")
    elif rows:
        log("webhook tidak tersedia — impor manual lewat CSV:")
        log(f"  Google Sheets → File → Import → {REVIEW_CSV} (butuh kolom Messages JSONL)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())