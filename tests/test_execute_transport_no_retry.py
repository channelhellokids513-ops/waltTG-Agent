from unittest.mock import Mock

import httpx
import pytest

from walt_bot import WaltClient


@pytest.fixture
def client(monkeypatch):
    tokens = Mock()
    tokens.get_access_token.return_value = "test-token"
    instance = WaltClient(token_manager=tokens)
    instance.client.close()
    instance.client = Mock()
    monkeypatch.setattr("walt_bot.time.sleep", Mock())
    return instance


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout])
def test_execute_network_failure_is_not_retried(client, error):
    client.client.post.side_effect = error("failure")
    with pytest.raises(RuntimeError, match="outcome unknown.*reconcile before retry"):
        client.execute("confirmation")
    assert client.client.post.call_count == 1


@pytest.mark.parametrize("status", [401, 429, 500, 502, 503, 504, 400])
def test_execute_http_failure_is_not_retried_or_refreshed(client, status):
    client.client.post.return_value = httpx.Response(status)
    with pytest.raises(RuntimeError, match="outcome unknown.*reconcile before retry"):
        client.execute("confirmation")
    assert client.client.post.call_count == 1
    client.tokens.get_access_token.assert_called_once_with(force_refresh=False)


def test_execute_success(client):
    client.client.post.return_value = httpx.Response(200, json={"result": {"content": [
        {"type": "text", "text": '{"order_id": "123"}'}
    ]}})
    assert client.execute("confirmation") == {"order_id": "123"}
    assert client.client.post.call_count == 1


def test_read_only_still_retries_and_refreshes(client):
    client.client.post.side_effect = [
        httpx.Response(503), httpx.Response(401),
        httpx.Response(200, json={"result": {"content": []}}),
    ]
    assert client.balance() == {"content": []}
    assert client.client.post.call_count == 3
    assert client.tokens.get_access_token.call_count == 4
    client.tokens.get_access_token.assert_any_call(force_refresh=True)
