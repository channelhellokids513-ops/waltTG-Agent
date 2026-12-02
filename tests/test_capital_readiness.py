"""Tabel kebenaran syarat kesiapan modal bertahap ($20 -> $100 -> $200 batas akhir)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import strategy_config as sc
from tools import perf_metrics as pm

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _trade(days_ago: int, pnl: float, asset: str = "ETH", src: str = "autoclose_trigger") -> dict:
    return {
        "ts": NOW - timedelta(days=days_ago),
        "asset": asset,
        "side": "long",
        "pnl": pnl,
        "margin": 2.5,
        "fund": 0.01,
        "reason": "TP",
        "src": src,
        "engine": "E2",
    }


def _healthy_trades(n_days_ago_start: int = 25) -> list[dict]:
    """54 trade terukur lintas 3 aset seimbang (+$0.12/-$0.04) -> edge LULUS & net 28h > 0."""
    assets = ("BTC", "ETH", "SOL")
    trades: list[dict] = []
    for i in range(54):
        pnl = 0.12 if i % 3 != 0 else -0.04
        trades.append(_trade(days_ago=i % n_days_ago_start, pnl=pnl, asset=assets[i % 3]))
    return trades


def _cfg(**overrides) -> dict:
    base = {
        "risk_capital_usd": 200.0,
        "max_drawdown_pct": 0.15,
        "drawdown_since_yyyymmdd": 20261201,
        "capital_stage_a_yyyymmdd": 0,
    }
    base.update(overrides)
    return base


def test_config_capital_stage_a_validasi():
    v0 = sc.validate_strategy_dict({"capital_stage_a_yyyymmdd": 0})
    assert v0["capital_stage_a_yyyymmdd"] == 0

    v_ok = sc.validate_strategy_dict({"capital_stage_a_yyyymmdd": 20261205})
    assert v_ok["capital_stage_a_yyyymmdd"] == 20261205

    with pytest.raises(ValueError):
        sc.validate_strategy_dict({"capital_stage_a_yyyymmdd": 20250101}, strict=True)
    with pytest.raises(ValueError):
        sc.validate_strategy_dict({"capital_stage_a_yyyymmdd": 20260230}, strict=True)


def test_tahap_a_lulus_saat_semua_syarat_terpenuhi():
    r = pm.capital_readiness(_healthy_trades(), cfg=_cfg(), now=NOW)
    assert r["current_stage"] == "0"
    assert r["stage_a_ready"] is True
    assert r["stage_b_ready"] is False
    assert all(c["passed"] for c in r["checks"])
    assert "Siap setor ke Tahap A ($100)" in r["recommendation"]


@pytest.mark.parametrize(
    "case",
    ["kurang_n_realized", "expectancy_non_positif", "pf_ex_top_rendah", "drawdown_guard_terpicu", "net_28d_negatif"],
)
def test_tahap_a_tabel_kebenaran_tiap_syarat_gagal_sendiri(case):
    trades = _healthy_trades()
    if case == "kurang_n_realized":
        trades = trades[:49]
    elif case == "expectancy_non_positif":
        trades = [_trade(i % 20, -0.05, asset=("BTC", "ETH", "SOL")[i % 3]) for i in range(54)]
    elif case == "pf_ex_top_rendah":
        trades = [_trade(i % 20, 1.0, asset="BTC") for i in range(10)] + [
            _trade(i % 20, -0.05, asset=("ETH", "SOL")[i % 2]) for i in range(44)
        ]
    elif case == "drawdown_guard_terpicu":
        # Puncak +5 lalu rugi beruntun -$31 (>= 15% * $200 = $30), lalu pulih besar agar edge & net_28d tetap > 0.
        trades = (
            [_trade(26, 5.0, asset="ETH")]
            + [_trade(25, -31.0, asset="ETH")]
            + [_trade(i % 20, 1.2, asset=("BTC", "ETH", "SOL")[i % 3]) for i in range(52)]
        )
    elif case == "net_28d_negatif":
        # Semua untung > 28 hari lalu (edge lulus), tapi trade 28 hari terakhir rugi kecil.
        trades = [
            _trade(days_ago=35 + (i % 10), pnl=(0.20 if i % 2 == 0 else -0.04), asset=("BTC", "ETH", "SOL")[i % 3])
            for i in range(50)
        ] + [
            _trade(days_ago=5, pnl=-0.10, asset="BTC"),
            _trade(days_ago=4, pnl=-0.10, asset="ETH"),
        ]

    r = pm.capital_readiness(trades, cfg=_cfg(drawdown_since_yyyymmdd=20261101), now=NOW)
    assert r["stage_a_ready"] is False
    assert r["stage_b_ready"] is False
    assert "Belum setor" in r["recommendation"]


def test_tahap_b_lulus_saat_semua_syarat_terpenuhi():
    # NOW = 2026-12-30 -> start Stage A = 2026-12-05 (25 hari >= 21 hari)
    r = pm.capital_readiness(
        _healthy_trades(),
        cfg=_cfg(capital_stage_a_yyyymmdd=20261205),
        now=NOW,
    )
    assert r["current_stage"] == "A"
    assert r["stage_a_ready"] is True
    assert r["stage_b_ready"] is True
    assert all(c["passed"] for c in r["checks"])
    assert "Tahap B ($200, batas akhir)" in r["recommendation"]


@pytest.mark.parametrize("case", ["belum_mulai_a", "durasi_kurang_21h", "net_sejak_a_negatif", "dd_sejak_a_terlampaui", "syarat_a_gagal"])
def test_tahap_b_tabel_kebenaran_tiap_syarat_gagal_sendiri(case):
    trades = _healthy_trades()
    stage_a = 20261205  # 25 hari sebelum 2026-12-30
    if case == "belum_mulai_a":
        stage_a = 0
    elif case == "durasi_kurang_21h":
        stage_a = 20261215  # baru 15 hari
    elif case == "net_sejak_a_negatif":
        trades = [
            _trade(days_ago=27, pnl=2.0, asset=("BTC", "ETH", "SOL")[i % 3]) for i in range(50)
        ] + [
            _trade(days_ago=2, pnl=-0.30, asset="ETH"),
            _trade(days_ago=1, pnl=-0.30, asset="SOL"),
            _trade(days_ago=1, pnl=-0.30, asset="BTC"),
            _trade(days_ago=1, pnl=-0.30, asset="ETH"),
        ]
    elif case == "dd_sejak_a_terlampaui":
        # Sejak 2026-12-05 rugi puncak -$10.5 (>= 10% * $100 = $10), tetap net_since_a > 0 & < $30 guard
        trades = (
            [_trade(days_ago=20, pnl=-10.5, asset="ETH")]
            + [_trade(days_ago=i % 15, pnl=0.5, asset=("BTC", "ETH", "SOL")[i % 3]) for i in range(53)]
        )
    elif case == "syarat_a_gagal":
        trades = trades[:40]

    r = pm.capital_readiness(trades, cfg=_cfg(capital_stage_a_yyyymmdd=stage_a), now=NOW)
    assert r["stage_b_ready"] is False


def test_output_report_dan_telegram_memuat_kesiapan_modal_jujur():
    trades = _healthy_trades()[:4]
    rep = pm.report(trades, legacy=0, cfg=_cfg(), now=NOW)
    tg = pm.telegram_summary(trades, legacy=0, cfg=_cfg(), now=NOW)
    for text in (rep, tg):
        assert "Kesiapan modal" in text
        assert "✓" in text and "✗" in text
        assert "4/50 trade terukur" in text
        assert "$6/bulan" in text and "$10/bulan" in text
        assert "$100/bulan" not in text
