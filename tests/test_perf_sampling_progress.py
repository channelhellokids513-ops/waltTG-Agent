"""Regresi pelaporan sampel: angka lintas-rezim tidak boleh menyesatkan.

Konteks 2026-12-11: tab berisi 60 trade ber-PnL, tetapi hanya 22 sejak baseline
sampling 2026-12-03. Laporan yang menampilkan 60 membuat progres tampak 3x lebih
cepat dari kenyataan, dan membuat strategi baru dinilai memakai data strategi lama.
"""
from datetime import datetime, timedelta, timezone

import pytest

import tools.perf_metrics as pm


def _t(asset, pnl, days, src="autoclose_trigger"):
    return {
        "asset": asset,
        "side": "long",
        "engine": "E1",
        "src": src,
        "reason": "x",
        "pnl": pnl,
        "margin": 5.0,
        "fund": 0.0,
        "ts": datetime(2026, 12, 3, tzinfo=timezone.utc) + timedelta(days=days),
    }


def test_sampling_progress_hanya_menghitung_sesudah_baseline():
    trades = [
        _t("OLD1", 0.5, -10),  # sebelum baseline
        _t("OLD2", 0.5, -5),   # sebelum baseline
        _t("NEW1", 0.1, 1),
        _t("NEW2", -0.1, 2),
    ]
    prog = pm.sampling_progress(trades, since="2026-12-03", target=50)
    assert prog["collected"] == 2, "hanya trade sesudah baseline yang sah dihitung"
    assert prog["remaining"] == 48
    assert prog["all_pnl_trades"] == 4


def test_baris_progres_menyebut_total_mentah_sebagai_peringatan():
    prog = {
        "since": "2026-12-03",
        "collected": 22,
        "target": 50,
        "remaining": 28,
        "all_pnl_trades": 60,
    }
    line = pm.format_sampling_progress_line(prog)
    assert "22/50" in line
    assert "sisa 28" in line
    assert "jangan dipakai" in line, "total mentah harus ditandai jelas, bukan diam-diam"

    prog_nosplit = dict(prog, all_pnl_trades=22)
    assert "jangan dipakai" not in pm.format_sampling_progress_line(prog_nosplit)


def test_concentration_detects_fragile_profit():
    trades = [
        _t("BIG1", 0.31, 1),
        _t("BIG2", 0.31, 2),
        _t("BIG3", 0.30, 3),
    ] + [_t(f"LOSS{i}", -0.10, 4 + i) for i in range(6)]
    conc = pm.concentration_check(trades, top_n=3)
    assert conc["net"] == pytest.approx(0.92 - 0.60, abs=1e-9)
    assert conc["fragile"] is True
    assert conc["rest_net"] < 0


def test_concentration_healthy_when_losses_do_not_dominate():
    trades = [_t(f"W{i}", 0.10, i) for i in range(10)] + [_t("L1", -0.05, 20)]
    conc = pm.concentration_check(trades, top_n=3)
    assert conc["fragile"] is False
    assert conc["rest_net"] > 0


def test_telegram_summary_default_baseline_tidak_memakai_angka_lintas_rezim():
    trades = [
        _t("OLD", 5.0, -10, src="exchange_fill"),
        _t("NEW1", 0.2, 1, src="exchange_fill"),
        _t("NEW2", -0.1, 2, src="exchange_fill"),
    ]
    text = pm.telegram_summary(trades, legacy=0, since="2026-12-03")
    assert "2/50" in text, "progres harus berbasis baseline, bukan 3 trade"
    assert "Ketahanan" in text
