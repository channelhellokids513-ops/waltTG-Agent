"""Pengaman drawdown dari puncak (modal acuan $200, batas 15% = $30)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import walt_bot


def _t(day: int, pnl: float, month: int = 12) -> dict:
    return {"ts": datetime(2026, month, day, 12, tzinfo=timezone.utc), "pnl": pnl, "asset": "X"}


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(walt_bot, "RISK_CAPITAL_USD", 200.0)
    monkeypatch.setattr(walt_bot, "MAX_DRAWDOWN_PCT", 0.15)
    monkeypatch.setattr(walt_bot, "DRAWDOWN_SINCE_YYYYMMDD", 20261203)
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **k: True)


def test_drawdown_dari_puncak_bukan_dari_nol():
    cum, peak, dd = walt_bot.realized_drawdown([_t(3, 10), _t(4, -4), _t(5, -3)], 20261203)
    assert (cum, peak, dd) == pytest.approx((3.0, 10.0, 7.0))


def test_trade_sebelum_tanggal_reset_diabaikan():
    _, _, dd = walt_bot.realized_drawdown([_t(20, -50, month=11), _t(3, 1)], 20261203)
    assert dd == 0.0


def test_rugi_kecil_beruntun_memicu_pengaman(tmp_path):
    path = str(tmp_path / "r.json")
    trades = [_t(3 + i % 20, -1.6) for i in range(19)]  # -$30.4, tidak ada hari -5%
    tripped, reason = walt_bot.check_drawdown_guard(regime_path=path, trades=trades)
    assert tripped and "drawdown" in reason


def test_di_bawah_batas_tidak_memicu(tmp_path):
    tripped, _ = walt_bot.check_drawdown_guard(regime_path=str(tmp_path / "r.json"), trades=[_t(3, -29.0)])
    assert not tripped


def test_lengket_sampai_tanggal_reset_digeser(tmp_path, monkeypatch):
    path = str(tmp_path / "r.json")
    assert walt_bot.check_drawdown_guard(regime_path=path, trades=[_t(3, -31.0)])[0]
    # rugi pulih sebagian -> tetap aktif (keputusan lanjut milik pemilik)
    assert walt_bot.check_drawdown_guard(regime_path=path, trades=[_t(3, -31.0), _t(4, 20.0)])[0]
    monkeypatch.setattr(walt_bot, "DRAWDOWN_SINCE_YYYYMMDD", 20261210)
    assert not walt_bot.check_drawdown_guard(regime_path=path, trades=[_t(3, -31.0), _t(4, 20.0)])[0]


def test_ledger_tak_terbaca_memakai_status_tersimpan(tmp_path, monkeypatch):
    path = str(tmp_path / "r.json")
    walt_bot.check_drawdown_guard(regime_path=path, trades=[_t(3, -31.0)])
    import sheet_logger
    monkeypatch.setattr(sheet_logger, "fetch_sheet_csv_rows_ex", lambda *a, **k: ([], "http_error"))
    assert walt_bot.check_drawdown_guard(regime_path=path)[0]
