"""Harness evaluasi 'Asisten Riset Pasar Saham' (generate -> cek deterministik -> judge rubrik).

Alur:
  1. System prompt diambil BYTE-IDENTIK dari dataset latih (`--train-file`), bukan diketik ulang.
  2. Pertanyaan uji diambil dari split validasi (`--val-file`); jawaban rujukan = pesan assistant
     tanpa blok penalaran.
  3. Model diuji (OpenAI-compatible: `--base-url` + `--api-key-env` + `--model`) digenerate
     greedy (temperature 0).
  4. 10 cek deterministik dijalankan tanpa LLM (format, panjang, bahasa, loop, verbatim, dll).
  5. Judge terpisah (`--judge-model`, sebaiknya model lain yang lebih kuat) memberi skor rubrik.
  6. Artefak: logs/eval_outputs.jsonl, logs/eval_per_sample.csv, logs/eval_report.json.

Pemakaian:
    python tools/eval_asisten.py --n 20 --model minimax-m3 --base-url $BASE \
        --api-key-env DASHSCOPE_API_GEMINI_KEY --judge-model claude-haiku-5.5 \
        --judge-base-url $BASE --judge-api-key-env DASHSCOPE_API_GEMINI_KEY
    python tools/eval_asisten.py --n 123 --skip-judge          # hanya cek deterministik
    python tools/eval_asisten.py --n 5 --dry-run               # tanpa panggilan model
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TRAIN_FILE = os.path.join(ROOT, "logs", "asisten_riset_pasar_saham_sft.jsonl")
VAL_FILE = os.path.join(ROOT, "logs", "asisten_riset_pasar_saham_val.jsonl")
OUT_DIR = os.path.join(ROOT, "logs")
OUT_JSONL = os.path.join(OUT_DIR, "eval_outputs.jsonl")
OUT_CSV = os.path.join(OUT_DIR, "eval_per_sample.csv")
OUT_REPORT = os.path.join(OUT_DIR, "eval_report.json")

THINK_OPEN = "<" + "think" + ">"
THINK_CLOSE = "<" + "/think" + ">"

ID_MARKERS = (
    " yang ", " dan ", " dengan ", " untuk ", " dari ", " pada ", " adalah ", " atau ",
    " tidak ", " dapat ", " akan ", " dalam ", " secara ", " kepada ", " karena ",
    " sehingga ", " lebih ", " juga ", " ini ", " itu ", " oleh ", " saham ", " pasar ",
)
PLACEHOLDERS = re.compile(r"(\[isi\]|lorem ipsum|\bTODO\b|\bTBD\b|\.\.\.\s*$)", re.IGNORECASE)


def load_env_file(keys: tuple[str, ...]) -> None:
    for key in keys:
        if (os.environ.get(key) or "").strip():
            continue
        env_path = os.path.join(ROOT, ".env")
        if not os.path.exists(env_path):
            return
        with open(env_path, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if line.strip().startswith(key + "="):
                    os.environ[key] = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break


def load_system_prompt(path: str) -> str:
    """System prompt diambil dari sampel pertama dataset latih (harus seragam)."""
    with open(path, "r", encoding="utf-8") as fh:
        prompt = json.loads(fh.readline())["messages"][0]["content"]
    if THINK_OPEN not in prompt:
        raise RuntimeError("system prompt latih tidak memuat tag penalaran; cek dataset")
    return prompt


def strip_think(text: str) -> str:
    """Ambil bagian jawaban final (setelah blok penalaran)."""
    if THINK_CLOSE in text:
        return text.rsplit(THINK_CLOSE, 1)[-1].strip()
    return text.strip()


def load_val(path: str, n: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            clean = line.strip()
            if not clean:
                continue
            obj = json.loads(clean)
            msgs = obj["messages"]
            items.append({
                "question": msgs[1]["content"].strip(),
                "reference": strip_think(msgs[2]["content"]),
                "reference_full": msgs[2]["content"],
            })
            if n and len(items) >= n:
                break
    return items


def chat(base_url: str, api_key_env: str, model: str, messages: list[dict],
         *, temperature: float = 0.0, max_tokens: int = 256,
         json_mode: bool = False, retries: int = 3) -> tuple[str, str]:
    """Satu panggilan chat-completions; kembalikan (content, finish_reason)."""
    api_key = (os.environ.get(api_key_env) or "").strip()
    if not api_key:
        raise RuntimeError(f"{api_key_env} tidak tersedia")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "top_p": 1.0,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            with httpx.Client(
                base_url=base_url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                timeout=180.0,
            ) as client:
                resp = client.post("/chat/completions", json=payload)
                if resp.status_code == 400 and "response_format" in payload:
                    payload.pop("response_format", None)
                    resp = client.post("/chat/completions", json=payload)
                resp.raise_for_status()
                data = resp.json()
            choice = data["choices"][0]
            return str(choice["message"]["content"] or ""), str(choice.get("finish_reason") or "")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(min(10.0, 1.5 * attempt))
    raise RuntimeError(f"gagal memanggil model setelah {retries} percobaan: {last_exc}")


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def det_checks(output: str, reference: str, finish_reason: str, question: str) -> dict[str, Any]:
    """10 cek deterministik tanpa LLM (verba=metrik overfit, bukan gate)."""
    final = strip_think(output)
    m_open = output.count(THINK_OPEN)
    m_close = output.count(THINK_CLOSE)
    padded = f" {final.lower()} "

    words = _tokens(final)
    trigrams: dict[tuple, int] = {}
    for i in range(len(words) - 2):
        key = tuple(words[i : i + 3])
        trigrams[key] = trigrams.get(key, 0) + 1
    max_tri = max(trigrams.values()) if trigrams else 0

    ref_tokens = set(_tokens(reference))
    out_tokens = set(words)
    union = ref_tokens | out_tokens
    jaccard = (len(ref_tokens & out_tokens) / len(union)) if union else 0.0

    q_norm = re.sub(r"[^a-z0-9 ]", "", question.lower())
    f_norm = re.sub(r"[^a-z0-9 ]", "", final.lower())
    echo = bool(q_norm) and len(q_norm) > 25 and q_norm[:60] in f_norm

    ratio = (len(final) / len(reference)) if reference else 0.0
    checks = {
        "think_block": m_open == 1 and m_close == 1,
        "jawaban_final": len(final) >= 20,
        "selesai": finish_reason in ("stop", "eos", "end_turn", ""),
        "rasio_panjang": 0.45 <= ratio <= 3.0,
        "bahasa_id": sum(1 for mk in ID_MARKERS if mk in padded) >= 2,
        "tidak_echo": not echo,
        "tanpa_placeholder": not PLACEHOLDERS.search(final),
        "tanpa_loop": max_tri <= 3,
        "tag_tidak_bocor": m_close <= 1 and m_open <= 1,
    }
    return {
        "checks": checks,
        "pass": all(checks.values()),
        "gagal": [k for k, v in checks.items() if not v],
        "panjang_final": len(final),
        "rasio": round(ratio, 3),
        "max_trigram": max_tri,
        "jaccard_rujukan": round(jaccard, 3),
        "verbatim": jaccard >= 0.9,
        "final": final,
    }


JUDGE_SYSTEM = """Kamu adalah evaluator independen untuk model "Asisten Riset Pasar Saham" berbahasa Indonesia.
Tugasmu menilai SATU jawaban model atas satu pertanyaan, dibandingkan dengan jawaban rujukan.

Aturan:
1) Nilai isi, bukan selera gaya. Abaikan perbedaan susunan kalimat.
2) Fakta salah, angka/ticker/istilah keliru, atau klaim yang tidak didukung rujukan dan tidak benar
   secara umum => turunkan "kesetiaan" dan set "halusinasi": true.
3) "kelengkapan" = seberapa banyak poin kunci rujukan tercakup.
4) "penalaran" menilai blok penalaran (Inti/Implikasi): harus menambah nilai (sebab-akibat, implikasi
   praktis), bukan mengulang jawaban final. Jika blok penalaran tidak ada => beri 1.
5) "keringkasan" menilai kepadatan: tidak bertele-tele, tidak mengulang pertanyaan, tidak mengulang diri.
6) Jika jawaban kosong, terpotong, atau tidak selesai => "format_ok": false dan skor_total maksimum 30.
7) Jangan menilai berdasarkan panjang jawaban. Jawaban pendek yang tepat lebih baik daripada panjang tapi kabur.

Balas HANYA JSON valid:
{"format_ok": true|false, "bahasa": 1-5, "kesetiaan": 1-5, "kelengkapan": 1-5,
 "penalaran": 1-5, "keringkasan": 1-5, "halusinasi": true|false,
 "skor_total": 0-100, "alasan": "maksimal 240 karakter"}

skor_total = 20 x (0.35*kesetiaan + 0.25*kelengkapan + 0.20*penalaran + 0.10*bahasa + 0.10*keringkasan).
Jika halusinasi=true: kurangi 15 dan batasi maksimum 70."""


def judge_sample(base_url: str, api_key_env: str, model: str, question: str,
                 reference: str, output: str) -> dict[str, Any]:
    """Panggil judge rubrik; kembalikan skor ternormalisasi + alasan singkat."""
    user = (
        f"PERTANYAAN:\n{question}\n\n"
        f"JAWABAN RUJUKAN (acuan fakta; jangan dinilai gayanya):\n{reference}\n\n"
        f"JAWABAN MODEL (mentah, termasuk blok penalaran):\n{output}\n"
    )
    content, _finish = chat(
        base_url, api_key_env, model,
        [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": user}],
        temperature=0.0, max_tokens=400, json_mode=True,
    )
    clean = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(clean)
    except Exception:
        return {"judge_error": True, "raw": content[:200], "skor_total": 0.0}

    def scale(value: Any, default: int = 1) -> int:
        try:
            return max(1, min(5, int(round(float(value)))))
        except (TypeError, ValueError):
            return default

    scores = {k: scale(data.get(k)) for k in ("bahasa", "kesetiaan", "kelengkapan", "penalaran", "keringkasan")}
    halluc = bool(data.get("halusinasi"))
    skor = 20 * (
        0.35 * scores["kesetiaan"] + 0.25 * scores["kelengkapan"] + 0.20 * scores["penalaran"]
        + 0.10 * scores["bahasa"] + 0.10 * scores["keringkasan"]
    )
    if halluc:
        skor = min(70.0, skor - 15)
    return {
        "format_ok": bool(data.get("format_ok")),
        **scores,
        "halusinasi": halluc,
        "skor_total": round(max(0.0, skor), 1),
        "alasan": str(data.get("alasan") or "")[:240],
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluasi Asisten Riset Pasar Saham (generate + cek + judge).")
    parser.add_argument("--train-file", default=TRAIN_FILE)
    parser.add_argument("--val-file", default=VAL_FILE)
    parser.add_argument("--n", type=int, default=123, help="jumlah sampel uji (0 = semua)")
    parser.add_argument("--model", default="minimax-m3")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--api-key-env", default="DASHSCOPE_API_GEMINI_KEY")
    parser.add_argument("--max-new-tokens", type=int, default=256)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--skip-judge", action="store_true")
    parser.add_argument("--judge-model", default="claude-haiku-5.5")
    parser.add_argument("--judge-base-url", default="")
    parser.add_argument("--judge-api-key-env", default="DASHSCOPE_API_GEMINI_KEY")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out-jsonl", default=OUT_JSONL)
    parser.add_argument("--out-csv", default=OUT_CSV)
    parser.add_argument("--out-report", default=OUT_REPORT)
    args = parser.parse_args(argv)

    load_env_file(("DASHSCOPE_API_KEY", "DASHSCOPE_API_GEMINI_KEY", "GEMINI_BASE_URL"))
    gen_base = args.base_url.strip() or (os.environ.get("GEMINI_BASE_URL") or "").strip()
    judge_base = args.judge_base_url.strip() or gen_base
    if not gen_base:
        print("base-url kosong; isi --base-url atau GEMINI_BASE_URL di .env")
        return 2

    system_prompt = load_system_prompt(args.train_file)
    items = load_val(args.val_file, args.n)
    if not items:
        print("tidak ada sampel validasi")
        return 1
    print(json.dumps({
        "system_prompt_chars": len(system_prompt),
        "samples": len(items),
        "model": args.model,
        "judge": None if args.skip_judge else f"{args.judge_model} @ {judge_base}",
    }, ensure_ascii=False, indent=2))

    if args.dry_run:
        first = items[0]
        print("\n--- contoh prompt yang dikirim ---")
        print("SYSTEM :", system_prompt[:160], "...")
        print("USER   :", first["question"])
        print("RUJUKAN:", first["reference"][:160], "...")
        print("\ndry-run: tidak ada panggilan model")
        return 0

    def run_one(idx: int, item: dict[str, Any]) -> dict[str, Any]:
        output, finish = chat(
            gen_base, args.api_key_env, args.model,
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": item["question"]}],
            temperature=0.0, max_tokens=args.max_new_tokens,
        )
        det = det_checks(output, item["reference"], finish, item["question"])
        judged = None
        if not args.skip_judge:
            try:
                judged = judge_sample(judge_base, args.judge_api_key_env, args.judge_model,
                                      item["question"], item["reference"], output)
            except Exception as exc:  # noqa: BLE001
                judged = {"judge_error": True, "raw": str(exc)[:200], "skor_total": 0.0}
        return {"idx": idx, "question": item["question"], "reference": item["reference"],
                "output": output, "finish_reason": finish, "det": det, "judge": judged}

    results: list[dict[str, Any]] = []
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(run_one, i, item): i for i, item in enumerate(items)}
        for done, fut in enumerate(as_completed(futures), start=1):
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                print(f"  ! sampel {futures[fut]} gagal: {type(exc).__name__}: {str(exc)[:120]}")
            if done % 10 == 0 or done == len(items):
                print(f"  progres {done}/{len(items)}")

    judged_rows = [r["judge"] for r in results if r.get("judge") and not r["judge"].get("judge_error")]
    summary: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": args.model,
        "samples": len(items),
        "elapsed_sec": round(time.time() - started, 1),
        "format_pass_rate": round(sum(1 for r in results if r["det"]["pass"]) / len(items), 4),
        "selesai_rate": round(sum(1 for r in results if r["det"]["checks"]["selesai"]) / len(items), 4),
        "verbatim_rate": round(sum(1 for r in results if r["det"]["verbatim"]) / len(items), 4),
        "gagal_terbanyak": {},
    }
    for row in results:
        for reason in row["det"]["gagal"]:
            summary["gagal_terbanyak"][reason] = summary["gagal_terbanyak"].get(reason, 0) + 1

    if not args.skip_judge:
        summary["judge_samples"] = len(judged_rows)
        summary["judge_error_rate"] = round(1 - len(judged_rows) / len(items), 4)
        if judged_rows:
            count = len(judged_rows)
            summary.update({
                "skor_rata2": round(sum(j["skor_total"] for j in judged_rows) / count, 1),
                "kesetiaan_rata2": round(sum(j["kesetiaan"] for j in judged_rows) / count, 2),
                "kelengkapan_rata2": round(sum(j["kelengkapan"] for j in judged_rows) / count, 2),
                "penalaran_rata2": round(sum(j["penalaran"] for j in judged_rows) / count, 2),
                "bahasa_rata2": round(sum(j["bahasa"] for j in judged_rows) / count, 2),
                "halusinasi_rate": round(sum(1 for j in judged_rows if j["halusinasi"]) / count, 4),
            })

    thresholds = {
        "format_pass_rate>=0.99": summary["format_pass_rate"] >= 0.99,
        "verbatim_rate<0.10": summary["verbatim_rate"] < 0.10,
    }
    if "skor_rata2" in summary:
        thresholds["skor_rata2>=75"] = summary["skor_rata2"] >= 75
        thresholds["halusinasi_rate<=0.05"] = summary["halusinasi_rate"] <= 0.05
    summary["lulus"] = all(thresholds.values())
    summary["thresholds"] = thresholds

    with open(args.out_jsonl, "w", encoding="utf-8") as fh:
        for row in results:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(args.out_csv, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["no", "pertanyaan", "lolos_cek", "gagal_cek", "rasio", "verbatim",
                         "skor_judge", "halusinasi", "finish_reason", "alasan_judge"])
        for row in sorted(results, key=lambda r: r["idx"]):
            judged = row.get("judge") or {}
            writer.writerow([
                row["idx"] + 1,
                row["question"][:120],
                row["det"]["pass"],
                ";".join(row["det"]["gagal"]),
                row["det"]["rasio"],
                row["det"]["verbatim"],
                judged.get("skor_total", ""),
                judged.get("halusinasi", ""),
                row["finish_reason"],
                judged.get("alasan", ""),
            ])
    with open(args.out_report, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"artefak: {args.out_jsonl} | {args.out_csv} | {args.out_report}")
    return 0 if summary["lulus"] else 1


if __name__ == "__main__":
    raise SystemExit(main())