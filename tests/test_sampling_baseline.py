"""Tes filter `--since` baseline sampling di `tools/perf_metrics.py`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools import perf_metrics as pm

BASELINE = "2026-12-03"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def _trade(ts: datetime | None, pnl: float, asset: str = "ETH", src: str = "autoclose_trigger", engine: str = "E2") -> dict:
    return {
        "ts": ts,
        "asset": asset,
        "side": "long",
        "pnl": pnl,
        "margin": 2.5,
        "fund": 0.0,
        "reason": "TP",
        "src": src,
        "engine": engine,
        "closed": ts,
        "opened": ts,
    }


def _cfg() -> dict:
    return {
        "risk_capital_usd": 200.0,
        "max_drawdown_pct": 0.15,
        "drawdown_since_yyyymmdd": 20261203,
        "capital_stage_a_yyyymmdd": 0,
    }


def test_parse_since_valid_and_invalid() -> None:
    assert pm.parse_since(None) is None
    assert pm.parse_since("  ") is None
    dt = pm.parse_since("2026-12-03")
    assert dt == datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)

    for bad in ("2026/12/03", "2026-02-30", "12-03-2026", "abc"):
        with pytest.raises(ValueError):
            pm.parse_since(bad)


def test_filter_trades_since_boundaries() -> None:
    since_dt = pm.parse_since(BASELINE)
    t_before = _trade(datetime(2026, 12, 2, 23, 59, 59, tzinfo=timezone.utc), 0.10, "BTC")
    t_exact = _trade(datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc), 0.20, "ETH")
    t_after_naive = _trade(datetime(2026, 12, 4, 8, 30, 0), 0.30, "SOL")
    t_none = _trade(None, 0.40, "XAU")

    filtered = pm.filter_trades_since([t_before, t_exact, t_after_naive, t_none], since_dt)
    assert [t["asset"] for t in filtered] == ["ETH", "SOL"]
    assert len(pm.filter_trades_since([t_before, t_none], None)) == 2


def test_report_two_blocks_and_edge_gate_only_since_baseline() -> None:
    assets = ("BTC", "ETH", "SOL")
    # 55 pemenang pra-baseline (cukup untuk edge gate bila tidak difilter!)
    pre_trades = [
        _trade(datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=i), 0.15, asset=assets[i % 3])
        for i in range(55)
    ]
    # Hanya 2 trade pasca-baseline
    post_trades = [
        _trade(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc), 0.10, asset="ETH"),
        _trade(datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc), -0.04, asset="BTC"),
    ]
    all_trades = pre_trades + post_trades

    txt = pm.report(all_trades, legacy=3, cfg=_cfg(), now=NOW, since=BASELINE)
    assert "-- Semua data --" in txt
    assert f"-- Sejak baseline sampling ({BASELINE}) --" in txt
    assert "SEMUA: n=57" in txt
    assert f"SEJAK {BASELINE}: n=2" in txt
    assert f"gerbang edge (fill riil + trigger, sejak {BASELINE}) -- BELUM" in txt
    assert "n_realized=2<50" in txt
    assert "2/50 trade" in txt


def test_telegram_summary_since_baseline_vs_backward_compat() -> None:
    assets = ("BTC", "ETH", "SOL")
    pre_trades = [
        _trade(datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=i), 0.15, asset=assets[i % 3])
        for i in range(55)
    ]
    post_trades = [
        _trade(datetime(2026, 12, 3, 2, 0, tzinfo=timezone.utc), 0.12, asset="SOL"),
    ]
    all_trades = pre_trades + post_trades

    msg_since = pm.telegram_summary(all_trades, legacy=1, cfg=_cfg(), now=NOW, since=BASELINE)
    assert "Semua data: n=56" in msg_since
    assert f"Sejak baseline ({BASELINE}): n=1" in msg_since
    assert f"Gerbang edge (sejak {BASELINE}): *BELUM* — 1/50 trade terukur" in msg_since

    msg_legacy = pm.telegram_summary(all_trades, legacy=1, cfg=_cfg(), now=NOW)
    assert "Total: n=56" in msg_legacy
    assert "Gerbang edge: *LULUS* — 56/50 trade terukur" in msg_legacy


def test_main_rejects_invalid_since(capsys: pytest.CaptureFixture[str]) -> None:
    rc = pm.main(["--since", "bukan-tanggal"])
    assert rc == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_sampling_baseline_doc_and_workflow_sync() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    doc = (repo_root / "docs" / "sampling_baseline.md").read_text(encoding="utf-8")
    assert pm.SAMPLING_BASELINE_DATE in doc
    assert "STRATEGY_CONFIG_JSON" in doc

    wf = (repo_root / ".github" / "workflows" / "perf-report.yml").read_text(encoding="utf-8")
    assert f"--since {pm.SAMPLING_BASELINE_DATE}" in wf
