"""Utility CLI tools for Walt Trading Bot ledger maintenance."""

from __future__ import annotations

import os


def require_diagnostic_idle(tool_name: str) -> int:
    """Fail-closed: tolak tool diagnostik WaltClient saat run trading aktif.

    T3 (keputusan pemilik 2026-12-18): refresh token Walt bersifat single-use dan
    dipakai bersama CI (risk-monitor/daily-scan/market-execute/crypto-execute). Tool
    lokal yang memaksa refresh saat run trading aktif bisa membakar token yang sedang
    dipakai CI. Guard memakai gerbang yang SAMA dengan Telegram bot
    (`telegram_bot.is_trading_run_active`).

    override sadar: env `WALT_DIAGNOSTIC_FORCE=1` melewati guard.
    Return 0 = aman dilanjutkan; 1 = tolak (sudah mencetak alasan).
    """
    if os.environ.get("WALT_DIAGNOSTIC_FORCE", "").strip().lower() in ("1", "true", "yes", "on"):
        print(f"[{tool_name}] WALT_DIAGNOSTIC_FORCE=1: guard run-aktif dilewati (risiko sadar).")
        return 0
    try:
        from telegram_bot import is_trading_run_active  # lazy: hindari impor berat di top-level
        busy, detail = is_trading_run_active()
    except Exception as exc:  # noqa: BLE001 - tool lokal tidak boleh mati karena env rusak
        print(
            f"[{tool_name}] PERINGATAN: tak bisa mengecek run trading aktif "
            f"({type(exc).__name__}); lanjut (fail-open posisi cek)."
        )
        return 0
    if busy:
        print(
            f"[{tool_name}] DITOLAK: ada run trading aktif ({detail}). Menghindari tabrakan "
            "refresh token single-use. Tunggu run selesai atau set WALT_DIAGNOSTIC_FORCE=1."
        )
        return 1
    return 0

