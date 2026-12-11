"""Pembatas rugi harian harus gagal-tertutup saat ekuitas tidak valid (blocker D).

Celah lama: `check_daily_circuit_breaker` mengembalikan `(False, "OK")` ketika `total_equity <= 0`.
Artinya bila pembacaan saldo rusak/kosong — tepat saat sistem paling tidak tahu keadaan sebenarnya —
pembatas rugi justru *membuka* pintu entry, bukan menutupnya.

Invarian yang dijaga: data ekuitas tidak valid => TRIPPED (entry berhenti), tanpa alert palsu.
"""
import math

import pytest

import walt_bot


@pytest.fixture
def regime(tmp_path, monkeypatch):
    box = {"state": {}}
    monkeypatch.setattr(walt_bot, "_load_execution_regime",
                        lambda *_a, **_k: dict(box["state"]))
    monkeypatch.setattr(walt_bot, "_save_execution_regime",
                        lambda data, *_a, **_k: box.__setitem__("state", data))
    return box


@pytest.mark.parametrize("value", [0.0, -1.0, -250.5])
def test_zero_or_negative_equity_trips_breaker(value, regime, monkeypatch):
    sent = []
    monkeypatch.setattr(walt_bot, "send_telegram", lambda m: sent.append(m))
    tripped, reason = walt_bot.check_daily_circuit_breaker(value)
    assert tripped is True, "ekuitas tak valid harus MENGHENTIKAN entry, bukan OK"
    assert "tidak valid" in reason.lower()
    assert sent == [], "jangan kirim alert circuit breaker palsu untuk data yang tak terbaca"


@pytest.mark.parametrize("value", [math.nan, math.inf, math.inf * -1, None, "abc"])
def test_non_finite_or_unparseable_equity_trips_breaker(value, regime):
    """nan/inf/None/string tidak boleh lolos sebagai 'OK' — itu lubang pembatas rugi."""
    tripped, reason = walt_bot.check_daily_circuit_breaker(value)
    assert tripped is True
    assert "tidak valid" in reason.lower()


def test_valid_equity_still_returns_ok(regime):
    tripped, reason = walt_bot.check_daily_circuit_breaker(100.0)
    assert tripped is False
    assert reason == "OK"


def test_real_loss_still_trips(regime):
    # Hari pertama menetapkan start_equity, hari yang sama lalu turun melewati batas.
    walt_bot.check_daily_circuit_breaker(100.0, limit_pct=0.05, send_alert=False)
    tripped, reason = walt_bot.check_daily_circuit_breaker(90.0, limit_pct=0.05, send_alert=False)
    assert tripped is True
    assert "circuit breaker harian aktif" in reason
