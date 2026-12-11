"""Isolated regression tests for shared account leases and callbacks."""
import json
import time
from unittest.mock import Mock

import pytest

import account_lock as al
import telegram_bot


@pytest.fixture
def lease_backend(monkeypatch):
    state = {}
    writes = []
    monkeypatch.setenv("ACCOUNT_LOCK", "on")
    monkeypatch.setattr(al, "_LEASES", {})
    monkeypatch.setattr(al, "_read_state", lambda: (state.copy(), ""))

    def write(value):
        writes.append(value)
        state.clear()
        state.update(json.loads(value))
        return True, ""

    monkeypatch.setattr(al, "_write_state", write)
    return state, writes


def test_same_holder_without_matching_token_cannot_take_active_lease(lease_backend):
    state, writes = lease_backend
    state.update(holder="telegram", token="other", acquired_at=time.time(), ttl_sec=60)
    al._LEASES["telegram"] = "stale"
    assert al.acquire("telegram", 60, settle_sec=0) == (False, "held:telegram")
    assert not writes
    assert state["token"] == "other"


@pytest.mark.parametrize("timing", [
    {}, {"acquired_at": "bad", "ttl_sec": 60},
    {"acquired_at": time.time(), "ttl_sec": 0},
    {"acquired_at": float("nan"), "ttl_sec": 60},
    {"acquired_at": time.time(), "ttl_sec": float("inf")},
])
def test_malformed_occupied_lease_blocks_takeover_and_peek(lease_backend, timing):
    state, writes = lease_backend
    state.update(holder="ci:monitor", token="other", **timing)
    assert al.acquire("telegram", 60, settle_sec=0) == (False, "held:ci:monitor")
    assert not writes
    assert al.peek()["free"] is False


@pytest.mark.parametrize("outcome", ["success", "failure", "denied"])
def test_confirm_callback_releases_only_acquired_lock(monkeypatch, outcome):
    api = Mock()
    bot = telegram_bot.WaltTelegramBot(api, auth=Mock())
    monkeypatch.setattr(bot, "_owner_gate", lambda update: False)
    release = Mock()
    monkeypatch.setattr(al, "release", release)

    def close(*args):
        if outcome != "denied":
            bot._account_lock_held = True
        if outcome == "failure":
            raise RuntimeError("close failed")

    monkeypatch.setattr(bot, "_exec_close_asset", close)
    update = {"callback_query": {"id": "cb", "from": {"id": 1},
                                 "message": {"chat": {"id": 1}},
                                 "data": "confirm_close:BTC"}}
    if outcome == "failure":
        with pytest.raises(RuntimeError, match="close failed"):
            bot.handle_update(update)
    else:
        bot.handle_update(update)
    assert bot._account_lock_held is False
    if outcome == "denied":
        release.assert_not_called()
    else:
        release.assert_called_once_with("telegram")
