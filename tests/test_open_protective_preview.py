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
    client.execute.assert_not_called()


@pytest.mark.parametrize("response", [
    None, [], {"ok": False}, {"ok": True, "confirmationToken": "t"},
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
