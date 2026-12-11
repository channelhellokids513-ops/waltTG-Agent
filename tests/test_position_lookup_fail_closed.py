from unittest.mock import MagicMock

import pytest

import walt_bot


@pytest.mark.parametrize("response", [RuntimeError("unavailable"), None, {}, {"positions": None}, {"positions": [{}]}])
def test_scan_position_lookup_failure_blocks_entry(monkeypatch, response, caplog):
    import oak_mcp_client
    import sheet_logger

    opp = walt_bot.Opportunity(contract_id=1, base_asset="XAU", funding_daily=0.02,
                                volume_24h=50000000, max_leverage=2, side="short",
                                min_size_base=0.01, price_slippage=0.0, min_margin_2x=0)
    monkeypatch.setattr(walt_bot, "daily_scan", lambda *a, **kw: {
        "top_opportunities": [], "_raw_opportunities": [opp],
        "balance": [{"balance_available": "20"}],
    })
    monkeypatch.setattr(oak_mcp_client, "is_oak_mcp_configured", lambda: False)
    monkeypatch.setattr(walt_bot, "evaluate_execution_gear", lambda *a, **kw: ("GEAR_1", 120, "ok"))
    monkeypatch.setattr(walt_bot, "check_daily_circuit_breaker", lambda *a: (False, "ok"))
    monkeypatch.setattr(walt_bot, "check_drawdown_guard", lambda: (False, "ok"))
    monkeypatch.setattr(walt_bot, "check_cold_state_entry_gate", lambda: (True, "ok"))
    monkeypatch.setattr(walt_bot, "format_summary_telegram", lambda *a, **kw: "summary")
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(sheet_logger, "log_scan", lambda *a, **kw: {})
    monkeypatch.setattr(sheet_logger, "log_pnl_tracker", lambda *a, **kw: {})
    opened = MagicMock()
    monkeypatch.setattr(walt_bot, "open_position", opened)
    client = MagicMock()
    if isinstance(response, Exception):
        client.list_positions.side_effect = response
    else:
        client.list_positions.return_value = response

    result = walt_bot.scan_with_research(client, auto_execute=True, dry_run=False)

    client.list_positions.assert_called_once_with(statuses=["open"])
    opened.assert_not_called()
    assert result["executions"] == []
    assert "lewati pembukaan demi keamanan" in caplog.text
