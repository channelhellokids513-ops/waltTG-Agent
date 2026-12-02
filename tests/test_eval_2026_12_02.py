"""Perbaikan hasil evaluasi transaksi 2026-12-02.

P1: exit auto-close bursa memakai trigger TP/SL bila mark sudah melewatinya.
P2: tier aset volatil (pengali margin, tidak dinaikkan ke floor).
P3/P5: perf_metrics mengeluarkan baris warisan, memisah sumber exit, gerbang edge.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import walt_bot  # noqa: E402
from tools import perf_metrics as pm  # noqa: E402

snap = walt_bot._snap_exit_to_autoclose_trigger


# ---------------- P1 ----------------
@pytest.mark.parametrize(
    "side,mark,tp,sl,expected",
    [
        ("long", 97.0, 102.5, 98.5, 98.5),    # SL long: mark di bawah SL
        ("long", 103.4, 102.5, 98.5, 102.5),  # TP long: mark di atas TP
        ("short", 103.0, 97.5, 101.5, 101.5), # SL short: mark di atas SL
        ("short", 96.0, 97.5, 101.5, 97.5),   # TP short
    ],
)
def test_trigger_dipakai_bila_mark_melewati(side, mark, tp, sl, expected):
    assert snap(side, mark, tp, sl, 100.0) == (pytest.approx(expected), "autoclose_trigger")


def test_mark_di_antara_tp_sl_ambigu_tetap_mark():
    assert snap("long", 100.4, 102.5, 98.5, 100.0) is None
    assert snap("short", 99.0, 97.5, 101.5, 100.0) is None


def test_tanpa_tp_sl_tetap_mark():
    assert snap("long", 90.0, None, None, 100.0) is None


def test_reconcile_mencatat_trigger_untuk_sl(tmp_path, captured_closes):
    import json
    from unittest.mock import MagicMock
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cp = {
        "auto_close": None, "avg_entry_price": "100.0", "contract_base_asset": "NVDA",
        "contract_id": 10, "contract_name": "NVDA-USD-PERP", "contract_quote_asset": "USD",
        "created_at": now, "funding_paid_quote": "0", "leverage": 2, "liquidation_price": "50",
        "margin_quote": "2.5", "margin_type": "isolated", "side": "long", "status": "closed",
        "synced_at": now, "updated_at": now, "value_base": "0.05",
    }
    key = walt_bot.make_position_dedupe_key(cp)
    snap_path = tmp_path / "snap.json"
    snap_path.write_text(json.dumps({key: {
        "position_id": key, "contract_id": 10, "base_asset": "NVDA", "side": "long",
        "leverage": 2, "margin": 2.5, "entry_price": 100.0, "funding_paid": 0.0,
        "tp": 102.5, "sl": 98.5, "opened_at": now, "verdict": "GO",
    }}), encoding="utf-8")

    client = MagicMock()
    client.list_positions.return_value = {"positions": [cp]}
    client.latest_rate.return_value = {"rate": "96.0"}  # 10 menit kemudian, jauh di bawah SL

    walt_bot._detect_and_log_exchange_closes(
        client, active_positions=[], snapshot_path=str(snap_path),
        closed_ids_path=str(tmp_path / "ids.json"), closed_csv_path=str(tmp_path / "c.csv"),
    )
    assert len(captured_closes) == 1
    c = captured_closes[0]
    assert c["exit_source"] == "autoclose_trigger"
    assert c["exit_price"] == pytest.approx(98.5)
    assert c["pnl_quote"] == pytest.approx((98.5 - 100.0) * 0.05)
    assert "SL" in c["reason"] and "[exit=trigger]" in c["reason"]


# ---------------- P2 ----------------
class _Opp:
    def __init__(self, asset, funding=0.005):
        self.base_asset = asset
        self.funding_daily = funding


def _margin(asset, atr=None, funding=0.005, balance=20.0, equity=None):
    return walt_bot.calculate_dynamic_margin(
        available_balance=balance, active_slots=0, max_slots=5,
        opp=_Opp(asset, funding), total_equity=equity or balance, atr_24h_pct=atr,
    )


def test_klasifikasi_volatil():
    assert walt_bot.is_volatile_asset("MON")
    assert walt_bot.is_volatile_asset("ZEC")          # di luar whitelist (Engine 2)
    assert walt_bot.is_volatile_asset("NVDA", 0.08)   # ATR tinggi
    assert not walt_bot.is_volatile_asset("NVDA", 0.02)
    assert not walt_bot.is_volatile_asset("BTC")


def test_volatil_di_floor_diskip_bukan_dinaikkan():
    # base = 15*0.85/5 = 2.55 -> bluechip >= floor; MON 2.55*0.85=2.17 < 2.50 -> SKIP (0.0)
    assert _margin("SOL", balance=15.0) >= walt_bot.DEFAULT_MARGIN
    assert _margin("MON", balance=15.0) == 0.0


def test_volatil_conviction_tinggi_tetap_masuk_dengan_ukuran_lebih_kecil():
    # equity besar -> plafon 15% tidak mengikat, sehingga pengali terlihat
    big = _margin("MON", funding=0.01, balance=20.0, equity=200.0)
    ref = _margin("SOL", funding=0.01, balance=20.0, equity=200.0)
    assert walt_bot.DEFAULT_MARGIN <= big < ref


def test_mult_satu_menonaktifkan(monkeypatch):
    monkeypatch.setattr(walt_bot, "VOLATILE_MARGIN_MULT", 1.0)
    assert not walt_bot.is_volatile_asset("MON")
    assert _margin("MON", balance=15.0) >= walt_bot.DEFAULT_MARGIN


def test_config_spec_baru_tervalidasi():
    import strategy_config as sc
    v = sc.validate_strategy_dict({"volatile_margin_mult": 5.0, "volatile_atr_pct": 0.1})
    assert v["volatile_margin_mult"] == sc.DEFAULT_STRATEGY_CONFIG["volatile_margin_mult"]
    assert v["volatile_atr_pct"] == pytest.approx(0.1)


# ---------------- P3 / P5 ----------------
HDR = ["Timestamp (UTC)", "Asset", "Sisi", "Margin ($)", "PnL ($)", "Funding ($)",
       "Alasan Close", "Exit Price Source"]


def _row(asset, pnl, src, ts="2026-11-30T10:00:00+00:00"):
    return [ts, asset, "LONG", "2.5", str(pnl), "0", "x", src]


def test_baris_warisan_pnl_nol_dikeluarkan():
    rows = [HDR, _row("A", 0, ""), _row("B", 0.0, ""), _row("C", -0.1, ""), _row("D", 0, "snapshot_estimate")]
    trades, legacy = pm.parse_trades(rows)
    assert legacy == 2
    assert [t["asset"] for t in trades] == ["C", "D"]
    assert trades[0]["src"] == "legacy"


def test_gerbang_edge_butuh_realized_dan_tanpa_aset_top():
    rows = [HDR] + [_row("X", 1.0, "exchange_realized_pnl")] * 10
    rows += [_row(f"A{i}", -0.05, "exchange_realized_pnl") for i in range(45)]
    trades, _ = pm.parse_trades(rows)
    g = pm.edge_gate(trades)
    assert g["realized"]["n"] == 55 and g["realized"]["expectancy"] > 0
    assert g["top_asset"] == "X"
    assert not g["passed"]  # tanpa X semuanya rugi
    assert any("PF_ex_top" in r for r in g["reasons"])


def test_estimasi_tidak_dihitung_sebagai_realized():
    rows = [HDR] + [_row(f"A{i}", 0.1, "mark_at_detection") for i in range(60)]
    trades, _ = pm.parse_trades(rows)
    g = pm.edge_gate(trades)
    assert g["realized"]["n"] == 0 and not g["passed"]


def test_report_tidak_crash_dengan_karakter_unicode():
    rows = [HDR, _row("A", 0.1, "autoclose_trigger"), ["", "B", "SHORT", "2", "-0.1", "", "SL [exit≈mark@deteksi]", "mark_at_detection"]]
    trades, legacy = pm.parse_trades(rows)
    out = pm.report(trades, legacy)
    assert "legacy_excluded=0" in out and "gerbang edge" in out


def test_autoclose_trigger_dihitung_di_gerbang_edge():
    rows = [HDR] + [_row(f"A{i}", 0.1 if i % 2 else -0.04, "autoclose_trigger") for i in range(60)]
    trades, _ = pm.parse_trades(rows)
    g = pm.edge_gate(trades)
    assert g["realized"]["n"] == 60 and g["passed"]


def test_telegram_summary_memuat_progres_gerbang():
    rows = [HDR, _row("A", 0.1, "autoclose_trigger"), _row("B", -0.05, "mark_at_detection")]
    trades, legacy = pm.parse_trades(rows)
    msg = pm.telegram_summary(trades, legacy)
    assert "1/50" in msg and "BELUM" in msg


# ---------------- Kolom Engine (2026-12-03) ----------------
def test_engine_label():
    assert walt_bot.engine_label("price_forecast") == "E2"
    assert walt_bot.engine_label("funding") == "E1"
    assert walt_bot.engine_label(None) == ""


def test_log_close_menulis_kolom_engine(tmp_path, monkeypatch):
    import csv
    import sheet_logger

    monkeypatch.delenv("GOOGLE_SHEET_WEBHOOK_URL", raising=False)
    path = tmp_path / "c.csv"
    sheet_logger.log_close(
        asset="ETH", side="long", contract_id=1, entry_price=100, exit_price=101, margin=2.5,
        pnl_quote=0.05, funding_quote=0.0, reason="TP", filepath=str(path), engine="E2",
    )
    rows = list(csv.reader(path.open(encoding="utf-8")))
    assert rows[0][-1] == "Engine" and rows[1][-1] == "E2"


def test_perf_metrics_memisah_per_engine():
    hdr = HDR + ["Engine"]
    rows = [hdr, _row("A", 0.1, "autoclose_trigger") + ["E2"], _row("B", -0.1, "autoclose_trigger") + ["E1"],
            _row("C", -0.2, "mark_at_detection")]
    trades, _ = pm.parse_trades(rows)
    assert [t["engine"] for t in trades] == ["E2", "E1", "?"]
    assert "-- per engine --" in pm.report(trades, 0)
def test_log_close_mengirim_dedupe_position_id(monkeypatch, tmp_path):
    import sheet_logger

    sent = []
    monkeypatch.setenv("GOOGLE_SHEET_WEBHOOK_URL", "https://script.google.com/macros/s/x/exec")
    monkeypatch.setattr(sheet_logger, "_post_webhook", lambda payload, url, *a, **k: sent.append(payload) or True)
    sheet_logger.log_close(
        asset="BRENTOIL", side="long", contract_id=159, entry_price=94.56, exit_price=95.13,
        margin=2.94, pnl_quote=0.0353, funding_quote=0.0, reason="TP", position_id="pid-1", exit_source="autoclose_trigger",
        filepath=str(tmp_path / "c.csv"),
    )
    assert sent and sent[0]["dedupe"] == {"field": "Position ID", "scan_rows": 500}
