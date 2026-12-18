"""Batch 2 (2026-12-18, keputusan pemilik):
- W-1: doPost Apps Script menolak tulis saat baris 1 tab tanpa label header
  (row1_has_no_labels_write_skipped) — bukan menulis baris sampah + verified:true.
- MG-1: guard `<= 0` Market Gravity tidak meloloskan NaN (current_atr/final_atr/
  distance_to_zone_atr/pool_atr/atr snapshot ke forecast).
- T5: telegram_bot /finance dan /history membaca kolom CSV dengan header yang benar
  ("PnL ($)", "Alasan Close", "Closed At (exchange)", "Sisi").

Catatan: conftest mematikan subprocess Popen di dalam pytest, jadi tingkah Apps
Script diuji lewat kontrak-sumber di sini dan lewat harness node
`tools/test_apps_script.js` (skenario 7) yang dijalankan di luar pytest.
"""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

import pytest

import market_gravity as mg

ROOT = Path(__file__).resolve().parents[1]
APPS_SCRIPT = ROOT / "google_apps_script.js"
HARNESS = ROOT / "tools" / "test_apps_script.js"


def _candles(count: int, start_time: int = 1_700_000_000, interval: int = 3600) -> list[dict]:
    """Rangkaian sintetis deterministik (salinan pola dari test_market_gravity.py)."""
    out = []
    for index in range(count):
        drift = index * 0.05
        wave = math.sin(index / 6.0) * 1.2
        spike = 6.0 if index == count // 2 else 0.0
        close = 100.0 + drift + wave + spike
        open_ = close - 0.1
        high = max(open_, close) + 0.4 + spike * 0.6
        low = min(open_, close) - 0.4
        out.append({
            "time": start_time + index * interval,
            "open": open_, "high": high, "low": low, "close": close,
            "volume": 1000.0 + (500.0 if spike else 0.0) + (index % 7) * 10.0,
        })
    return out


# ---------------------------------------------------------------------------
# W-1 (google_apps_script.js): doPost menolak baris 1 tanpa label.
# ---------------------------------------------------------------------------


def test_w1_do_post_menolak_row1_tanpa_label_sebelum_menulis():
    """Kontrak-sumber: guard resolved.warning hadir, dan blok penolakan muncul
    SEBELUM jalur penulisan baris mana pun di doPost."""
    text = APPS_SCRIPT.read_text(encoding="utf-8")
    guard = 'if (resolved.warning === "row1_has_no_labels_write_skipped")'
    error_key = 'error: "row1_has_no_labels_write_skipped"'
    write_marker = "toAppend.push"
    assert guard in text, "guard W-1 hilang dari doPost"
    assert error_key in text
    assert "rows_added: 0" in text
    # Penolakan harus terjadi sebelum append row apa pun ke sheet.
    assert text.index(guard) < text.index(write_marker)
    assert text.index(error_key) < text.index(write_marker)


def test_w1_harness_node_mencakup_skenario_perilaku():
    """Harness node (tools/test_apps_script.js) memuat skenario W-1 dengan asersi
    perilaku (status error + nol baris ditulis); dijalankan lewat node di luar pytest."""
    js = HARNESS.read_text(encoding="utf-8")
    assert '"row1_has_no_labels_write_skipped"' in js
    assert "W-1: status error" in js
    assert "rows_added === 0" in js


# ---------------------------------------------------------------------------
# MG-1 (market_gravity.py): guard numerik tidak meloloskan NaN.
# ---------------------------------------------------------------------------


def test_mg1_distance_to_zone_atr_nan_returns_zero():
    # NaN <= 0 bernilai False -> tanpa guard, fungsi ini mengembalikan NaN.
    assert mg.distance_to_zone_atr(100.0, 110.0, 95.0, float("nan")) == 0.0
    assert mg.distance_to_zone_atr(100.0, 110.0, 120.0, float("nan")) == 0.0


def test_mg1_zone_bounds_pool_atr_nan_tetap_nan():
    # zone_bounds harus tetap mengembalikan (nan, nan) untuk ATR yang tak layak.
    zl, zh = mg.zone_bounds(120.0, 121.0, 1, 120.5, float("nan"), mg.GravityParams())
    assert math.isnan(zl) and math.isnan(zh)


def test_mg1_candle_high_low_hilang_tidak_menghasilkan_skor_ok_nan():
    """Satu candle kehilangan field high/low -> ekor atr_values jadi NaN. Tanpa guard,
    hasilnya diam-diam status='ok' dengan angka NaN. Dengan guard: tidak boleh ada skor
    NaN yang lolos berstatus ok."""
    bars = _candles(80)
    bad = [dict(b) for b in bars]
    middle = len(bad) // 2
    del bad[middle]["high"]
    del bad[middle]["low"]  # field hilang -> _series menghasilkan NaN untuk bar itu

    res = mg.analyze_market_gravity(bad)
    assert res.status == "insufficient_data", f"NaN tidak boleh menghasilkan status ok: {res.status}"
    assert not res.usable
    assert "ATR unavailable on the last bar" in res.notes

    # Data bersih tetap memberi status ok (guard baru tidak merusak jalur normal).
    good = mg.analyze_market_gravity(bars)
    assert good.status == "ok"
    assert isinstance(good.atr, float) and good.atr > 0


def test_mg1_forecast_snapshot_atr_nan_ditolak():
    """forecast_first_passage dengan snapshot ber-atr NaN -> usable 0, bukan
    probabilities keyakinan penuh dari drift yang tak bermakna."""
    snap = mg.GravitySnapshot(
        bar_index=0, close=100.0, atr=float("nan"), trend_bias=0.0, regime="Range",
        net_gravity=0.0, bullish_pressure=50.0,
    )
    out = mg.forecast_first_passage(snap, alpha=0.12, beta=0.08, gamma=0.65)
    assert out == {"usable": 0.0}


# ---------------------------------------------------------------------------
# T5 (telegram_bot.py): kolom CSV dibaca dengan header yang benar.
# ---------------------------------------------------------------------------


def test_t5_csv_get_memakai_header_aktual_dan_toleran_varian_lama():
    from telegram_bot import _csv_get

    # Header baku menang; varian lama tetap dibaca bila header baku kosong/tidak ada.
    assert _csv_get({"PnL ($)": "1.5", "pnl_usd": "99.0"}, "PnL ($)", "pnl_usd") == "1.5"
    assert _csv_get({"pnl_usd": "1.5"}, "PnL ($)", "pnl_usd") == "1.5"
    assert _csv_get({"realized_pnl": "2.0"}, "PnL ($)", "pnl_usd", "realized_pnl") == "2.0"
    assert _csv_get({"Alasan Close": "TP hit"}, "Alasan Close", "close_reason", "reason") == "TP hit"
    assert _csv_get({"close_reason": "TP hit"}, "Alasan Close", "close_reason") == "TP hit"
    assert _csv_get({}, "Alasan Close", "close_reason", default="-") == "-"


def test_t5_finance_menghitung_pnl_dari_header_baku():
    """/finance memakai statistik realized dari closed_history.csv dengan header baku
    CLOSED_POSITIONS_HEADERS (kolom PnL = "PnL ($)")."""
    from telegram_bot import _closed_history_stats
    from sheet_logger import CLOSED_POSITIONS_HEADERS

    rows = [
        "2026-12-17T01:00:00+00:00,BTC,Long,C1,100.0,105.0,10.0,4.5,0.0,TP hit,P1,2026-12-17T01:10:00+00:00,v1,2026-12-17T00:00:00+00:00,order,engine",
        "2026-12-17T02:00:00+00:00,ETH,Short,C2,100.0,98.0,5.0,-2.0,0.0,SL hit,P2,2026-12-17T02:10:00+00:00,v1,2026-12-17T01:00:00+00:00,order,engine",
    ]
    with tempfile.TemporaryDirectory() as td:
        csv_path = Path(td) / "closed_history.csv"
        csv_path.write_text(
            ",".join(CLOSED_POSITIONS_HEADERS) + "\n" + "\n".join(rows) + "\n",
            encoding="utf-8",
        )
        closed, wins, realized = _closed_history_stats(csv_path)

    assert closed == 2
    assert wins == 1                       # 4.5 menang, -2.0 kalah
    assert realized == pytest.approx(4.5 + -2.0)
    # /finance menghitung win rate dari statistik ini: 1 dari 2 = 50%.
    assert (wins / closed * 100.0) == pytest.approx(50.0)


def test_t5_finance_toleran_header_lama():
    """File lama (pnl_usd) tetap terhitung, jangan sampai nol diam-diam."""
    from telegram_bot import _closed_history_stats

    with tempfile.TemporaryDirectory() as td:
        csv_path = Path(td) / "closed_history.csv"
        csv_path.write_text(
            "pnl_usd,reason,closed_at\n1.5,TP,2026-12-17T01:00:00\n-0.5,SL,2026-12-17T02:00:00\n",
            encoding="utf-8",
        )
        closed, wins, realized = _closed_history_stats(csv_path)
    assert closed == 2
    assert wins == 1
    assert realized == pytest.approx(1.0)


def test_t5_history_membaca_kolom_benar():
    """/history memformat baris dari kunci header aktual: Asset/Sisi/PnL ($)/
    Alasan Close/Closed At (exchange)."""
    from telegram_bot import _history_row_line

    row = {
        "Asset": "ETH",
        "Sisi": "Short",
        "PnL ($)": "-2.0",
        "Alasan Close": "SL hit",
        "Closed At (exchange)": "2026-12-17T02:10:00+00:00",
    }
    line = _history_row_line(row)
    # Format asli memotong timestamp ke 16 karakter (menit, tanpa detik).
    assert "2026-12-17T02:10" in line
    assert "ETH" in line and "SHORT" in line
    assert "-2.0000" in line
    assert "SL hit" in line
