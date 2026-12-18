from unittest.mock import MagicMock

import pytest

import walt_bot
from test_min_size_retry import MIN_SIZE_MSG, make_opp


def preview(stop, token="token"):
    return {"ok": True, "confirmationToken": token,
            "action": {"request": {"autoClose": {"stopLoss": stop}}}}


def test_preview_exception_never_falls_back(monkeypatch):
    client = MagicMock()
    client.preview_order.side_effect = RuntimeError("failed")
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 100)) is None
    assert client.preview_order.call_count == 1
    assert client.preview_order.call_args.kwargs["sl"] is not None
    assert "preview error" in walt_bot._get_last_open_failure()
    client.execute.assert_not_called()


@pytest.mark.parametrize("response", [
    None, [], {"ok": False}, {"ok": True},
    preview(None), preview({}), preview({"priceQuote": "0"}),
    preview({"priceQuote": "nan"}), preview({"priceQuote": "101"}),
    preview({"priceQuote": "99", "action": "delete"}), preview({"priceQuote": "99"}, None),
])
def test_invalid_preview_never_executes(response, monkeypatch):
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)
    client = MagicMock()
    client.preview_order.return_value = response
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 100)) is None
    client.execute.assert_not_called()


def test_strict_mode_rejects_preview_without_stop_echo(monkeypatch):
    monkeypatch.setenv("ALLOW_PREVIEW_WITHOUT_STOP_ECHO", "false")
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)
    client = MagicMock()
    client.preview_order.return_value = {"ok": True, "confirmationToken": "tok_no_echo"}
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 100)) is None
    assert "stop protektif" in walt_bot._get_last_open_failure()
    client.execute.assert_not_called()


def test_default_mode_accepts_ok_preview_without_echo_when_valid_sl_sent(monkeypatch):
    monkeypatch.delenv("ALLOW_PREVIEW_WITHOUT_STOP_ECHO", raising=False)
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)
    client = MagicMock()
    client.list_positions.side_effect = [
        {"positions": []},
        {"positions": [{"contract_id": 1, "side": "long", "margin_quote": "2.5", "auto_close": None}]},
    ]
    client.preview_order.return_value = {
        "ok": True,
        "confirmationToken": "tok_ok",
        "expiresAt": "2026-12-18T00:00:00Z",
    }
    client.execute.side_effect = [
        {"ok": True, "order": {"order_id": "ord_1"}},
        {"ok": True},
    ]
    client.preview_auto_close.return_value = {"ok": True, "confirmationToken": "tok_ac"}
    res = walt_bot.open_position(client, make_opp(), resolved=(2.5, 100))
    assert res is not None
    assert client.execute.call_args_list[0].args == ("tok_ok",)
    # Pasca-fill tetap wajib memasang/mengonfirmasi SL saat posisi belum menampilkan auto_close
    assert client.preview_auto_close.called


def test_alternative_walt_preview_stop_schemas():
    p_top = {"ok": True, "confirmationToken": "t", "autoClose": {"stopLoss": {"triggerPrice": "98.5"}}}
    assert walt_bot._preview_has_protective_stop(p_top, "long", 100)
    assert not walt_bot._preview_has_protective_stop(p_top, "short", 100)

    p_order = {"ok": True, "confirmationToken": "t", "order": {"auto_close": {"stop_loss": {"price": "102.5"}}}}
    assert walt_bot._preview_has_protective_stop(p_order, "short", 100)
    assert not walt_bot._preview_has_protective_stop(p_order, "long", 100)


def test_summarize_preview_keys_never_leaks_token_values():
    summary = walt_bot._summarize_preview_keys({
        "ok": True,
        "confirmationToken": "SECRET_TOKEN_SHOULD_NEVER_APPEAR",
        "action": {"request": {"contractId": 1}},
    })
    assert "confirmationToken" in summary
    assert "SECRET_TOKEN_SHOULD_NEVER_APPEAR" not in summary


def test_retry_preview_also_requires_stop(monkeypatch):
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _: True)
    client = MagicMock()
    client.preview_order.side_effect = [preview({"priceQuote": "99"}), preview({})]
    client.execute.side_effect = RuntimeError(MIN_SIZE_MSG)
    assert walt_bot.open_position(client, make_opp(), resolved=(2.5, 100)) is None
    assert client.execute.call_count == 1
    assert client.preview_order.call_count == 2


def test_short_stop_must_be_above_entry():
    assert walt_bot._preview_has_protective_stop(preview({"priceQuote": "101"}), "short", 100)
    assert not walt_bot._preview_has_protective_stop(preview({"priceQuote": "99"}), "short", 100)
