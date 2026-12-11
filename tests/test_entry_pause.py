from pathlib import Path

import pytest
import walt_bot
from tools import watchdog_check, slippage_probe
from test_min_size_retry import RetryClient, make_opp


@pytest.mark.parametrize("value,expected", [(None, False), ("", False), (" false ", False), ("0", False), ("off", False), ("no", False), ("true", True), ("1", True), ("typo", True)])
def test_entry_pause_values(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("ENTRY_PAUSED", raising=False)
    else:
        monkeypatch.setenv("ENTRY_PAUSED", value)
    assert walt_bot.entry_paused() is expected


def test_paused_before_preview_and_adaptive(monkeypatch):
    monkeypatch.setenv("ENTRY_PAUSED", "true")
    client = RetryClient()
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 524.94)) is None
    assert not client.preview_margins
    assert walt_bot._maybe_run_adaptive_executions(client, {}, 0) == []
    assert any("ENTRY_PAUSED" in reason for reason in slippage_probe.check_gates())


@pytest.mark.parametrize("pause_on_preview,expected_executes", [(1, 0), (2, 1)])
def test_pause_rechecked_before_each_execute(monkeypatch, pause_on_preview, expected_executes):
    monkeypatch.delenv("ENTRY_PAUSED", raising=False)
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)
    monkeypatch.setattr(walt_bot, "is_dynamic_sl_enabled", lambda: False)

    class Client(RetryClient):
        def preview_order(self, *args, **kwargs):
            result = super().preview_order(*args, **kwargs)
            if len(self.preview_margins) == pause_on_preview:
                monkeypatch.setenv("ENTRY_PAUSED", "true")
            return result

    client = Client()
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 524.94)) is None
    assert len(client.execute_tokens) == expected_executes


def test_watchdog_keeps_monitor_fallback_but_blocks_entry(monkeypatch):
    monkeypatch.setenv("ENTRY_PAUSED", "invalid")
    monkeypatch.setenv("WALT_WATCHDOG_DISPATCH_ENTRY", "true")
    assert watchdog_check.dispatch_enabled_for("risk-monitor.yml")
    assert not watchdog_check.dispatch_enabled_for("market-execute.yml")
    monkeypatch.delenv("ENTRY_PAUSED")
    assert watchdog_check.dispatch_enabled_for("market-execute.yml")


def test_probe_direct_no_tpsl_rechecks_pause_before_execute(monkeypatch):
    import sys
    monkeypatch.setenv("ENTRY_PAUSED", "false")
    monkeypatch.setenv("SLIPPAGE_PROBE_CONFIRM", slippage_probe.CONFIRM_PHRASE)
    monkeypatch.setenv("SLIPPAGE_PROBE_REAL_ORDER", "YA_ORDER_NYATA")
    monkeypatch.setenv("MAINTENANCE_MODE", "true")
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setattr(sys, "argv", ["slippage_probe", "--no-tpsl"])
    monkeypatch.setattr(walt_bot, "resolve_order_margin", lambda *args: (2.5, 100.0))
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)

    class Client:
        def list_contracts(self):
            return {"contracts": [{"contract_id": 1, "base_asset": "BTC", "max_leverage": 2}]}

        def list_positions(self, **kwargs):
            return {"positions": []}

        def latest_rate(self, *args):
            return {"rate": 100.0}

        def preview_order(self, *args):
            monkeypatch.setenv("ENTRY_PAUSED", "true")
            return {"ok": True, "confirmationToken": "token"}

        def execute(self, token):
            pytest.fail("paused probe must not execute")

    monkeypatch.setattr(walt_bot, "WaltClient", Client)
    assert slippage_probe.main() == 1


def test_probe_close_remains_available_while_paused(monkeypatch):
    monkeypatch.setenv("ENTRY_PAUSED", "true")

    class Client:
        def preview_close(self, contract_id):
            return {"ok": True, "confirmationToken": "close"}

        def execute(self, token):
            assert token == "close"
            return {"ok": True}

    assert slippage_probe.close_position(Client(), 1)[0]


def test_workflows_propagate_pause_without_changing_maintenance_guard():
    base = Path('.github/workflows')
    for name in ('risk-monitor.yml', 'market-execute.yml', 'crypto-execute.yml', 'daily-scan.yml'):
        text = (base / name).read_text(encoding='utf-8')
        assert "if: vars.MAINTENANCE_MODE != 'true'" in text
        assert 'ENTRY_PAUSED: ${{ vars.ENTRY_PAUSED }}' in text
    for name in ('watchdog.yml', 'diagnostics.yml'):
        assert 'ENTRY_PAUSED: ${{ vars.ENTRY_PAUSED }}' in (base / name).read_text(encoding='utf-8')
