"""preview_schema_probe - bentuk payload `preview_order` (prepare, BUKAN execute)?

Latar: gerbang pra-eksekusi di sisi klien harus mengenali bentuk PASTI respons
`preview_order` (= tool MCP `perps_prepare_order_place`, tahap PREPARE/KUOTASI):
di mana `confirmationToken` berada, di mana `action.request.autoClose.*`
(`takeProfit`/`stopLoss`) berada, dan tipe data tiap bidang. Kalau jalurnya kita
tebak salah, gerbang hanya menjadi kode mati - pelajaran yang sama dengan
`max_size_quote` di insiden #44900424439.

Alat ini 100% NON-EKSEKUSI: `list_contracts` (baca) -> `latest_rate` (baca) ->
`preview_order` (prepare saja; `note_quote` di dalamnya hanya menyimpan kuotasi
di memori client, tidak menulis apa pun). `client.execute()` /
`perps_execute_operation` TIDAK PERNAH dipanggil: `_call` dibungkus guard yang
menolak tool mana pun di luar daftar baca+prepare, jadi kalau nanti ada panggilan
eksekusi terselip di berkas ini, alat langsung gagal alih-alih meneruskan order.

Hanya NAMA KUNCI & TIPE DATA yang dicetak (batas kedalaman 5). Nilai apa pun -
harga, margin, order_id, dan terutama `confirmationToken` - tidak pernah keluar
ke stdout/CI. Konsisten dengan kebijakan sensor Ronde 6: bentuk respons boleh
diamati, isinya tidak.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import require_diagnostic_idle  # noqa: E402
from walt_bot import WaltClient  # noqa: E402

DEFAULT_ASSET = "BTC"   # likuiditas tertinggi = bentuk payload paling representatif
LEVERAGE = 2
MARGIN_USD = 2.5
TP_FRACTION = 1.025
SL_FRACTION = 0.985
MAX_DEPTH = 5
SENSITIVE_HINTS = ("token", "secret", "password", "apikey", "api_key")

ALLOWED_TOOLS = frozenset({
    "perps_list_contracts",       # baca: daftar kontrak
    "perps_latest_rate",          # baca: harga pasar
    "perps_prepare_order_place",  # PREPARE/KUOTASI saja - NOL eksekusi
})


class ForbiddenOperation(RuntimeError):
    """Upaya memanggil tool MCP di luar baca+prepare (mis. execute) - gagal keras."""


def _guard_execution(client: WaltClient) -> WaltClient:
    """Bungkus `_call`: tolak tool apa pun di luar ALLOWED_TOOLS.

    Penegakan di lapisan pemanggil (pola sama dengan contract_economics): alat ini
    tetap aman walaupun seseorang menambahkan panggilan baru di bawah -
    `perps_execute_operation` dan sepupunya ditolak sebelum HTTP dikirim.
    """
    original = client._call

    def guarded(tool: str, args: dict | None = None, _retry: bool = False):
        if tool not in ALLOWED_TOOLS:
            raise ForbiddenOperation(
                f"{tool} DILARANG di preview_schema_probe (hanya baca + prepare; execute = nol)")
        return original(tool, args, _retry)

    client._call = guarded
    return client


def _as_contract_rows(payload: Any) -> list[dict]:
    """Terima bentuk apa pun (list, dict berisi 'contracts', dict-of-dict) jadi daftar dict."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        rows = _as_contract_rows(payload.get("contracts"))
        if rows:
            return rows
        for value in payload.values():
            rows = _as_contract_rows(value)
            if rows:
                return rows
    return []


def _pick_contract_rows(rows: list[dict], hint: str) -> tuple[Optional[dict], Optional[str]]:
    """Pilih kontrak likuid: hint `--asset` dulu, lalu fallback DEFAULT_ASSET.

    Mengembalikan (baris kontrak, label aset); (None, None) bila tidak ada yang cocok.
    """
    hint = (hint or "").strip().upper()
    candidates = [hint] if hint else []
    if DEFAULT_ASSET not in candidates:
        candidates.append(DEFAULT_ASSET)
    for asset in candidates:
        for row in rows:
            if str(row.get("base_asset", "")).upper() == asset:
                return row, asset
    return None, None


def _rate_from(payload: Any) -> Optional[float]:
    """Ambil harga pasar menjadi float; dipakai INTERNAL, nilainya tidak pernah dicetak."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("rate")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in SENSITIVE_HINTS)


def _schema_lines(payload: Any) -> list[str]:
    """Pohon nama kunci & tipe data, maks MAX_DEPTH segmen; NILAI TIDAK PERNAH dicetak.

    String yang kuncinya sensitif (token dll.) ditandai `str(present)` - ada di
    payload, tapi isinya tidak ditampilkan. String lain cukup `str`.
    """
    lines: list[str] = []

    def walk(value: Any, prefix: str, depth: int) -> None:
        if isinstance(value, dict):
            if not value:
                lines.append(f"{prefix}: dict (kosong)")
                return
            if depth >= MAX_DEPTH:
                lines.append(f"{prefix}: dict (berhenti - kedalaman maks {MAX_DEPTH})")
                return
            for key, child in value.items():
                walk(child, f"{prefix}.{key}" if prefix else str(key), depth + 1)
        elif isinstance(value, list):
            if not value:
                lines.append(f"{prefix}: list (kosong)")
                return
            if depth >= MAX_DEPTH:
                lines.append(f"{prefix}: list[{len(value)}] (berhenti - kedalaman maks {MAX_DEPTH})")
                return
            lines.append(f"{prefix}: list[{len(value)}] (hanya elemen pertama diturunkan)")
            walk(value[0], f"{prefix}[0]", depth + 1)
        elif isinstance(value, str):
            marker = "(present)" if _is_sensitive(prefix.rsplit(".", 1)[-1]) else ""
            lines.append(f"{prefix}: str{marker}")
        elif value is None:
            lines.append(f"{prefix}: None")
        elif isinstance(value, bool):
            lines.append(f"{prefix}: bool")
        elif isinstance(value, int):
            lines.append(f"{prefix}: int")
        elif isinstance(value, float):
            lines.append(f"{prefix}: float")
        else:
            lines.append(f"{prefix}: {type(value).__name__}")

    walk(payload, "", 0)
    return sorted(set(lines))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pohon nama kunci & tipe respons preview_order (prepare; NOL execute).")
    parser.add_argument(
        "--asset", default=DEFAULT_ASSET,
        help=f"kontrak yang diprobe (default {DEFAULT_ASSET}). Tidak ditemukan -> fallback {DEFAULT_ASSET}.")
    args = parser.parse_args()

    print("preview_schema_probe - bentuk payload PREVIEW order (prepare; NOL execute)")
    print("=" * 88)

    # T3: jangan sentuh refresh token single-use saat ada run trading aktif di CI
    if require_diagnostic_idle("preview_schema_probe") != 0:
        return 2

    client = _guard_execution(WaltClient())
    try:
        payload = client.list_contracts()
    except Exception as exc:  # noqa: BLE001 - diagnostik tidak boleh menjatuhkan CI
        print(f"KONEKSI_KONTRAK_GAGAL: {type(exc).__name__}")
        return 1

    rows = _as_contract_rows(payload)
    if not rows:
        print(f"BENTUK_TIDAK_DIKENAL: {type(payload).__name__} (0 baris dict)")
        return 1

    contract, asset = _pick_contract_rows(rows, args.asset)
    if contract is None:
        print(f"DITOLAK: kontrak {args.asset or DEFAULT_ASSET} tidak ditemukan di daftar bursa.")
        return 1

    try:
        contract_id = int(contract["contract_id"])
    except (KeyError, TypeError, ValueError):
        print("DITOLAK: baris kontrak tanpa contract_id yang bisa diubah ke int.")
        return 1

    try:
        rate_payload = client.latest_rate(f"{asset}-USD-PERP")
    except Exception as exc:  # noqa: BLE001
        print(f"KONEKSI_HARGA_GAGAL: {type(exc).__name__} untuk {asset}")
        return 1
    price = _rate_from(rate_payload)
    if price is None:
        print(f"HARGA_TIDAK_TERBACA: {asset} (payload tanpa bidang 'rate' numerik; nilai tidak dicetak)")
        return 1

    try:
        preview = client.preview_order(
            contract_id,
            "long",
            LEVERAGE,
            MARGIN_USD,
            price,
            tp=round(price * TP_FRACTION, 4),
            sl=round(price * SL_FRACTION, 4),
        )
    except Exception as exc:  # noqa: BLE001 - preview ditolak = informasi, bukan crash CI
        print(f"PREVIEW_GAGAL: {type(exc).__name__} (prepare saja; tidak ada order yang dibuat)")
        return 1

    if not isinstance(preview, dict):
        print(f"PREVIEW_BENTUK_TIDAK_DIKENAL: {type(preview).__name__}")
        return 1

    lines = _schema_lines(preview)
    paths = {line.split(": ", 1)[0] for line in lines}
    has_token = any(p == "confirmationToken" or p.endswith(".confirmationToken") for p in paths)
    has_auto_close = any(
        p == "action.request.autoClose" or p.startswith("action.request.autoClose.")
        for p in paths)

    print(f"ASET_DIPILIH          = {asset}")
    print(f"KONTRAK_TERBACA       = {len(rows)} (hanya nama kunci & tipe yang dicetak)")
    print(f"HARGA_DITERIMA        = ya (nilai harga tidak dicetak)")
    print(f"PREVIEW_PREPARE_OK    = {bool(preview.get('ok'))}")
    print(f"HAS_CONFIRMATION_TOKEN = {has_token}")
    print(f"HAS_AUTOCLOSE         = {has_auto_close}")
    print(f"POHON_SCHEMA          = {len(lines)} jalur unik, kedalaman maks {MAX_DEPTH}:")
    for line in lines:
        print(f"  - {line}")
    print("JAWABAN                = "
          + ("payload prepare berisi confirmationToken -> gerbang pra-eksekusi BISA "
             "diteruskan ke execute hanya dari token preview, tanpa panggilan lain"
             if has_token else
             f"confirmationToken tak terlihat dalam {MAX_DEPTH} lapis -> cek kedalaman probe "
             "atau bentuk respons yang berubah"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())