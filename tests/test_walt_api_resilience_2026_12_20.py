# -*- coding: utf-8 -*-
"""Test resiliency WaltClient terhadap error payload transien (2026-12-20).

Latar bukti: outage relay Walt 19-12-2026 — 44 run workflow gagal beruntun karena
relay membalas HTTP 200 dengan result.isError dan penanda transien
(perps.unknown_error status 503 / perps.upstream_error "Unable to load accounts").
_call lama hanya me-retry level HTTP; patch ini menambah retry payload-level
(backoff 1s/2s, max 3x) khusus tool baca & prepare — perps_execute_operation
tidak pernah di-retry (hasil order tidak bisa dipastikan). Selain itu, bila risk
monitor gagal total karena relay Walt, _handle_monitor_failure menulis summary
jujur + alert Telegram dedup (1x/30 mnt) lalu exception tetap di-raise.
"""

import json
import os
import sys
from unittest.mock import MagicMock

import httpx
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import walt_bot


def _make_client():
    tm = MagicMock()
    tm.get_access_token.return_value = "tok_secret_xyz"
    return walt_bot.WaltClient(token_manager=tm)


def _err_mcp_response(err_text: str) -> httpx.Response:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": err_text}],
        },
    }
    return httpx.Response(200, json=body, request=httpx.Request("POST", walt_bot.WALT_MCP_URL))


def _ok_mcp_response(payload_obj: dict) -> httpx.Response:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": json.dumps(payload_obj)}]},
    }
    return httpx.Response(200, json=body, request=httpx.Request("POST", walt_bot.WALT_MCP_URL))


UPSTREAM_ERR = (
    '{"error":{"code":"perps.upstream_error","message":"Unable to load accounts",'
    '"retryable":true,"details":[]}}'
)
UNKNOWN_ERR = (
    '{"error":{"code":"perps.unknown_error","message":"Perps error with status 503",'
    '"retryable":false,"details":[]}}'
)
DEFINITIVE_ERR = (
    '{"error":{"code":"agent.incorrect.order_params","message":"Incorrect data",'
    '"retryable":false}}'
)


def test_transient_marker_detection():
    assert walt_bot.WaltClient._is_transient_mcp_error(UPSTREAM_ERR)
    assert walt_bot.WaltClient._is_transient_mcp_error(UNKNOWN_ERR)
    assert not walt_bot.WaltClient._is_transient_mcp_error(DEFINITIVE_ERR)
    assert not walt_bot.WaltClient._is_transient_mcp_error("order rejected by exchange")


def test_call_payload_transient_retries_then_succeeds(monkeypatch):
    client = _make_client()
    sleeps = []
    monkeypatch.setattr(walt_bot.time, "sleep", lambda s: sleeps.append(s))
    posts = {"n": 0}

    def fake_post(url, json=None, headers=None):
        posts["n"] += 1
        if posts["n"] == 1:
            return _err_mcp_response(UPSTREAM_ERR)
        return _ok_mcp_response({"positions": []})

    monkeypatch.setattr(client.client, "post", fake_post)
    res = client.list_positions(statuses=["open"])
    assert res == {"positions": []}
    assert posts["n"] == 2
    assert sleeps == [1.0]


def test_call_payload_transient_exhausts_and_raises(monkeypatch):
    client = _make_client()
    sleeps = []
    monkeypatch.setattr(walt_bot.time, "sleep", lambda s: sleeps.append(s))
    posts = {"n": 0}

    def fake_post(url, json=None, headers=None):
        posts["n"] += 1
        return _err_mcp_response(UNKNOWN_ERR)

    monkeypatch.setattr(client.client, "post", fake_post)
    with pytest.raises(RuntimeError) as exc_info:
        client.list_positions(statuses=["open"])
    assert posts["n"] == 3
    assert sleeps == [1.0, 2.0]
    assert "perps_list_positions" in str(exc_info.value)
    assert "status 503" in str(exc_info.value)


def test_call_does_not_retry_execute_operation_payload(monkeypatch):
    client = _make_client()
    sleeps = []
    monkeypatch.setattr(walt_bot.time, "sleep", lambda s: sleeps.append(s))
    posts = {"n": 0}

    def fake_post(url, json=None, headers=None):
        posts["n"] += 1
        return _err_mcp_response(UNKNOWN_ERR)

    monkeypatch.setattr(client.client, "post", fake_post)
    with pytest.raises(RuntimeError) as exc_info:
        client._call("perps_execute_operation")
    assert posts["n"] == 1
    assert sleeps == []


def test_call_does_not_retry_definitive_payload_error(monkeypatch):
    client = _make_client()
    sleeps = []
    monkeypatch.setattr(walt_bot.time, "sleep", lambda s: sleeps.append(s))
    posts = {"n": 0}

    def fake_post(url, json=None, headers=None):
        posts["n"] += 1
        return _err_mcp_response(DEFINITIVE_ERR)

    monkeypatch.setattr(client.client, "post", fake_post)
    with pytest.raises(RuntimeError) as exc_info:
        client.balance()
    assert posts["n"] == 1
    assert sleeps == []


def test_handle_monitor_failure_writes_summary_and_dedup_alert(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sent = []
    monkeypatch.setattr(walt_bot, "send_telegram", lambda text, **kw: sent.append(text) or True)
    monkeypatch.setattr(walt_bot, "MONITOR_ALERT_STATE_PATH", str(tmp_path / "alert_state.json"))
    (tmp_path / "logs").mkdir(exist_ok=True)

    err = RuntimeError("Walt MCP error (perps_list_positions): " + UNKNOWN_ERR)
    walt_bot._handle_monitor_failure(err)
    assert len(sent) == 1
    summary_path = tmp_path / "logs" / "last_safe_summary.json"
    assert summary_path.exists()
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    assert data["status"] == "error"
    assert "perps_list_positions" in data["error"]

    # Panggilan kedua dalam cooldown (state ts baru) -> tidak kirim lagi.
    walt_bot._handle_monitor_failure(err)
    assert len(sent) == 1


def test_handle_monitor_failure_no_alert_for_non_walt_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sent = []
    monkeypatch.setattr(walt_bot, "send_telegram", lambda text, **kw: sent.append(text) or True)
    monkeypatch.setattr(walt_bot, "MONITOR_ALERT_STATE_PATH", str(tmp_path / "alert_state.json"))
    (tmp_path / "logs").mkdir(exist_ok=True)

    walt_bot._handle_monitor_failure(RuntimeError("ValueError: config rusak"))
    assert sent == []
    assert (tmp_path / "logs" / "last_safe_summary.json").exists()


def test_main_monitor_reraises_after_handler(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    fake_client = MagicMock()
    monkeypatch.setattr(walt_bot, "WaltClient", lambda: fake_client)

    err = RuntimeError("Walt MCP error (perps_list_positions): " + UNKNOWN_ERR)

    def boom(client):
        raise err

    monkeypatch.setattr(walt_bot, "risk_monitor_run", boom)
    handled = []
    monkeypatch.setattr(walt_bot, "_handle_monitor_failure", lambda exc: handled.append(exc))
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "MONITOR_ALERT_STATE_PATH", str(tmp_path / "alert_state.json"))

    with pytest.raises(RuntimeError) as exc_info:
        walt_bot.main("monitor")
    assert handled == [err]
    assert "perps_list_positions" in str(exc_info.value)
