"""Batch 1 (2026-12-18, keputusan pemilik): guard DRY_RUN di jalur close,
perketat _close_executed_ok (non-dict tidak boleh dianggap sukses), dan rekonsiliasi
retry min-size di open_position (jangan kirim order kedua bila posisi sudah ada)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import walt_bot


def _pos(asset: str = "NVDA", contract_id: int = 1) -> walt_bot.Position:
    return walt_bot.Position(
        contract_id=contract_id,
        base_asset=asset,
        side="long",
        leverage=2,
        margin=2.5,
        entry_price=100.0,
        current_price=101.0,
        tp=102.5,
        sl=98.5,
        funding_paid=0.0,
        liquidation_price=50.0,
        position_id=f"p_{contract_id}",
        opened_at="2026-12-18T00:00:00+00:00",
    )


@pytest.mark.parametrize("res", [False, [], "", "error: something", 42])
def test_close_executed_ok_menolak_non_dict(res):
    """P1-3: respons execute close non-dict (str/bool/list) tidak boleh dianggap sukses
    - produksi pernah membuktikan execute() close mengembalikan str; menyebutnya sukses
    memicu phantom close (posisi masih terbuka dicatat tertutup + cooldown)."""
    assert walt_bot._close_executed_ok(res) is False


def test_close_executed_ok_terima_dict_bersih():
    assert walt_bot._close_executed_ok({"ok": True, "order": {"order_id": "x"}}) is True
    assert walt_bot._close_executed_ok({"ok": True, "error": None}) is True


def test_close_executed_ok_tolak_error_non_null_dan_status_failed():
    assert walt_bot._close_executed_ok({"ok": True, "error": "boom"}) is False
    assert walt_bot._close_executed_ok({"status": "FAILED"}) is False
    assert walt_bot._close_executed_ok({"ok": False}) is False


def test_execute_validated_close_dry_run_tidak_memanggil_execute(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")
    client = MagicMock()
    preview = {"ok": True, "confirmationToken": "tok"}
    recorded = []
    monkeypatch.setattr(walt_bot, "_record_position_close",
                        lambda *a, **kw: recorded.append(a))
    res = walt_bot._execute_validated_close(
        client, _pos(), preview, reason="Funding Flip Sign"
    )
    assert res is not None
    assert res["action"] == "CLOSE_DRY_RUN"
    client.execute.assert_not_called()
    assert recorded == []


def test_open_position_retry_min_size_reconcile_sebelum_order_kedua(monkeypatch):
    opp = walt_bot.Opportunity(contract_id=7, base_asset="SOL", funding_daily=0.006,
                               volume_24h=5_000_000.0, max_leverage=2, side="long")
    client = MagicMock()
    client.preview_order.return_value = {
        "ok": True, "confirmationToken": "tok1",
        "action": {"request": {"autoClose": {"stopLoss": {"priceQuote": "98.5"}}}},
    }
    client.execute.side_effect = RuntimeError("margin < contract.min_size_base")
    reconciled = {
        "position_id": "new_pos", "contract_id": 7, "margin_quote": "2.5",
        "entry_price": "100.0", "opened_at": "2026-12-18T00:10:00+00:00",
    }

    def _reconcile(client_obj, contract_id, baseline_ids):
        return reconciled

    monkeypatch.setattr(walt_bot, "reconcile_open_after_execute", _reconcile)
    monkeypatch.setattr(walt_bot, "is_min_size_rejection", lambda exc: True)
    monkeypatch.setattr(walt_bot, "_plan_fill_reanchor", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "_apply_auto_close_with_retry", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "entry_paused", lambda: False)
    monkeypatch.setattr(walt_bot, "unprotected_positions_block_entry", lambda: None)
    monkeypatch.setattr(walt_bot, "resolve_order_margin",
                        lambda c, o, m, l: (2.5, 100.0))
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda *a, **kw: True)

    client.list_positions.return_value = {"positions": []}

    res = walt_bot.open_position(client, opp)
    assert res is not None
    assert client.preview_order.call_count == 1, "retry kedua tidak boleh dibuat"