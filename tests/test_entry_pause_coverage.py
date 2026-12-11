"""Cakupan ENTRY_PAUSED: semua jalur entry harus diblokir, penutupan harus tetap bisa (blocker E).

`ENTRY_PAUSED` berbeda dari `MAINTENANCE_MODE`: entry baru berhenti, tetapi risk monitor tetap
mengelola posisi yang sudah ada sehingga kemampuan MENUTUP tidak boleh ikut hilang.
"""
import inspect

import pytest

import tools.slippage_probe as sp
import walt_bot


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on", "true "])
def test_pause_values_block_entry(monkeypatch, value):
    monkeypatch.setenv("ENTRY_PAUSED", value)
    assert walt_bot.entry_paused() is True


@pytest.mark.parametrize("value", ["", "false", "0", "no", "off", " FALSE "])
def test_only_explicit_false_values_allow_entry(monkeypatch, value):
    monkeypatch.setenv("ENTRY_PAUSED", value)
    assert walt_bot.entry_paused() is False


def test_every_production_entry_path_goes_through_guarded_open_position():
    """Tidak boleh ada pemanggilan execute() untuk MEMBUKA posisi di luar open_position."""
    src = inspect.getsource(walt_bot)
    # Satu-satunya pintu entry adalah open_position; gerbang ENTRY_PAUSED ada di sana.
    assert "def open_position(" in src
    guard = src.split("def open_position(", 1)[1]
    assert guard.index("entry_paused()") < guard.index("client.execute(token)")


def test_probe_checks_pause_before_execute():
    src = inspect.getsource(sp)
    idx = src.index("walt_bot.entry_paused()")
    assert idx < src.index('client.execute(preview["confirmationToken"])'), \
        "probe wajib memeriksa ENTRY_PAUSED sebelum mengirim order"


def test_close_paths_remain_available_while_paused(monkeypatch):
    """Penutupan posisi tidak boleh ikut terhenti oleh ENTRY_PAUSED."""
    monkeypatch.setenv("ENTRY_PAUSED", "true")

    class Client:
        def preview_close(self, contract_id):
            return {"ok": True, "confirmationToken": "close"}

        def execute(self, token):
            assert token == "close"
            return {"ok": True}

    ok, _resp, _note = sp.close_position(Client(), 1)
    assert ok is True


def test_paused_entry_returns_none_before_any_exchange_call(monkeypatch):
    monkeypatch.setenv("ENTRY_PAUSED", "true")

    class ExplodingClient:
        def __getattr__(self, name):
            raise AssertionError(f"paused entry tidak boleh menyentuh bursa ({name})")

    opp = walt_bot.Opportunity(contract_id=1, base_asset="BTC", funding_daily=0.01,
                               volume_24h=1e9, max_leverage=2, side="long")
    assert walt_bot.open_position(ExplodingClient(), opp, margin=2.5, leverage=2,
                                  resolved=(2.5, 100.0)) is None
