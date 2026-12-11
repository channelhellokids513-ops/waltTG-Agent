"""Regresi pengaman fail-closed: G2, G8, G10.

Prinsip yang dikunci di sini: **"tidak ada data" bukan bukti "tidak ada risiko"**.
Ketiga pengaman ini sebelumnya membiarkan entry berjalan justru saat datanya rusak,
yaitu saat perlindungan paling dibutuhkan.

Ini BUKAN perubahan strategi: tidak ada ambang entry/exit, leverage, sizing, atau
parameter sinyal yang disentuh. Hanya jalur "data gagal dibaca" yang dibalik dari
lolos menjadi menahan.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import walt_bot
from tools import perf_metrics


# ------------------------------------------------------------------------------
# G2 — circuit breaker harian: ekuitas awal hari tidak valid
# ------------------------------------------------------------------------------
def _seed_cb(regime: Path, start_equity):
    regime.write_text(
        json.dumps(
            {
                "daily_circuit_breaker": {
                    "date_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    "start_equity": start_equity,
                    "tripped": False,
                    "alert_sent": False,
                }
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("bad_start", [0, 0.0, -5.0, "rusak", float("nan")])
def test_g2_start_equity_tidak_valid_menahan_entry(tmp_path, monkeypatch, bad_start):
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    _seed_cb(regime, bad_start)

    tripped, reason = walt_bot.check_daily_circuit_breaker(
        total_equity=19.91, regime_path=str(regime), send_alert=False
    )

    assert tripped is True, "start_equity rusak harus menahan entry, bukan lolos"
    assert "tidak valid" in reason


def test_g2_ekuitas_hari_ini_tidak_valid_juga_menahan(tmp_path, monkeypatch):
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    tripped, reason = walt_bot.check_daily_circuit_breaker(
        total_equity=float("nan"), regime_path=str(regime), send_alert=False
    )
    assert tripped is True
    assert "tidak valid" in reason


def test_g2_jalur_normal_tetap_bisa_lolos(tmp_path, monkeypatch):
    """Pastikan fail-closed tidak ikut memblokir kasus sehat (tidak over-blocking)."""
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    tripped, _ = walt_bot.check_daily_circuit_breaker(
        total_equity=19.81, regime_path=str(regime), send_alert=False
    )
    assert tripped is False, "hari baru dengan ekuitas sehat harus mengizinkan entry"

    tripped, _ = walt_bot.check_daily_circuit_breaker(
        total_equity=19.80, regime_path=str(regime), send_alert=False
    )
    assert tripped is False, "turun 0.05% jauh di bawah batas 5%"


def test_g2_tetap_menahan_saat_rugi_melewati_batas(tmp_path, monkeypatch):
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    walt_bot.check_daily_circuit_breaker(total_equity=100.0, regime_path=str(regime), send_alert=False)
    tripped, reason = walt_bot.check_daily_circuit_breaker(
        total_equity=90.0, regime_path=str(regime), send_alert=False
    )
    assert tripped is True
    assert "circuit breaker harian aktif" in reason


# ------------------------------------------------------------------------------
# G8 — posisi tanpa proteksi: state tak terbaca
# ------------------------------------------------------------------------------
def test_g8_state_tak_terbaca_memblokir_entry(tmp_path, monkeypatch):
    regime = tmp_path / "rusak.json"
    regime.write_text("{ini bukan json", encoding="utf-8")

    reason = walt_bot.unprotected_positions_block_entry(regime_path=str(regime))

    assert reason is not None, "state rusak tidak boleh dianggap 'tidak ada posisi tak terlindungi'"
    assert "fail-closed" in reason


def test_g8_state_bersih_tidak_memblokir(tmp_path):
    regime = tmp_path / "bersih.json"
    regime.write_text(json.dumps({"unprotected_positions": {}}), encoding="utf-8")
    assert walt_bot.unprotected_positions_block_entry(regime_path=str(regime)) is None


def test_g8_ada_posisi_tak_terlindungi_tetap_memblokir(tmp_path):
    regime = tmp_path / "flag.json"
    regime.write_text(
        json.dumps({"unprotected_positions": {"123": {"asset": "SOL", "margin": 5.0}}}),
        encoding="utf-8",
    )
    reason = walt_bot.unprotected_positions_block_entry(regime_path=str(regime))
    assert reason is not None
    assert "SOL" in reason


# ------------------------------------------------------------------------------
# G10 — drawdown guard: baris ledger tanpa PnL
# ------------------------------------------------------------------------------
HEADER = ["Timestamp (UTC)", "Asset", "Sisi", "Margin ($)", "PnL ($)", "Funding ($)",
          "Alasan Close", "Exit Price Source", "Engine"]


def test_g10_hitung_baris_tanpa_pnl():
    rows = [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
        ["2026-12-05 11:00:00", "XPL", "long", "5", "", "0", "SL", "autoclose_trigger", "E1"],
        ["2026-12-05 12:00:00", "UNI", "long", "5", "abc", "0", "SL", "autoclose_trigger", "E1"],
        ["", "", "", "", "", "", "", "", ""],
    ]
    assert perf_metrics.count_unparsed_pnl_rows(rows) == 2, "hanya baris berdata yang dihitung"


def test_g10_semua_pnl_terbaca_menghasilkan_nol():
    rows = [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
        ["2026-12-05 11:00:00", "XRP", "long", "5", "-0.05", "0", "SL", "autoclose_trigger", "E1"],
    ]
    assert perf_metrics.count_unparsed_pnl_rows(rows) == 0


def test_g10_baris_warisan_sebelum_reset_tidak_menahan_trading():
    """Baris lama tanpa PnL (sebelum tanggal reset drawdown) tidak relevan.

    Tanpa batas tanggal, 41 baris warisan 2026-11-19/20 menghentikan SELURUH trading
    selamanya — pengaman yang membekukan sistem alih-alih melindunginya.
    """
    rows = [
        HEADER,
        ["2026-11-19 10:40:16", "AAVE", "long", "5", "", "", "", "", ""],
        ["2026-11-20 11:11:08", "CRCL", "long", "5", "", "", "", "", ""],
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
    ]
    assert perf_metrics.count_unparsed_pnl_rows(rows) == 0, "warisan lama tidak boleh menahan entry"


def test_g10_baris_baru_tanpa_pnl_tetap_menahan():
    rows = [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
        ["2026-12-08 11:00:00", "XPL", "long", "5", "", "0", "SL", "autoclose_trigger", "E1"],
    ]
    assert perf_metrics.count_unparsed_pnl_rows(rows) == 1, "baris baru tak terbaca tetap bahaya"


def test_g10_parse_trades_tidak_berubah_untuk_baris_sah():
    """Fail-closed tidak boleh mengubah hasil parsing baris yang sah."""
    rows = [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0.01", "TP", "autoclose_trigger", "E1"],
    ]
    trades, legacy = perf_metrics.parse_trades(rows)
    assert len(trades) == 1
    assert legacy == 0
    assert trades[0]["asset"] == "SOL"
    assert trades[0]["pnl"] == pytest.approx(0.10)


def _stub_sheet(monkeypatch, rows):
    """Ganti pembacaan sheet pada modul NYATA (conftest sudah meng-import-nya lebih dulu)."""
    import sheet_logger

    monkeypatch.setattr(
        sheet_logger, "fetch_sheet_csv_rows_ex", lambda *a, **kw: (rows, "ok")
    )


def test_g10_drawdown_guard_menahan_saat_ledger_punya_baris_tak_terbaca(tmp_path, monkeypatch):
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    _stub_sheet(monkeypatch, [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
        ["2026-12-05 11:00:00", "XPL", "long", "5", "", "0", "SL", "autoclose_trigger", "E1"],
    ])

    tripped, reason = walt_bot.check_drawdown_guard(regime_path=str(regime), send_alert=False)
    assert tripped is True, "baris tanpa PnL bisa menyembunyikan rugi -> harus menahan"
    assert "tanpa PnL" in reason


def test_g10_drawdown_guard_meloloskan_ledger_bersih(tmp_path, monkeypatch):
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: None)
    regime = tmp_path / "regime.json"
    _stub_sheet(monkeypatch, [
        HEADER,
        ["2026-12-05 10:00:00", "SOL", "long", "5", "0.10", "0", "TP", "autoclose_trigger", "E1"],
        ["2026-12-05 11:00:00", "XRP", "long", "5", "-0.05", "0", "SL", "autoclose_trigger", "E1"],
    ])

    tripped, reason = walt_bot.check_drawdown_guard(regime_path=str(regime), send_alert=False)
    assert tripped is False
    assert reason == "OK"
