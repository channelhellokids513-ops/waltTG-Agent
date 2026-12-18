"""Batch 2 OAK (2026-12-18): regresi perbaikan O1-O5 pada oak_mcp_client.py.

  - O1: hasil failure TIDAK membeku di cache 15 menit (TTL failure 90s) dan ada alert
        transisi ok -> gagal beruntun.
  - O2: rotasi refresh-token single-use dicerminkan ke repository variable
        OAK_MCP_REFRESH_TOKEN_LATEST; invalid_grant membaca mirror SATU KALI (tanpa retry
        tanpa batas).
  - O3: mode OAK_MCP_ACCESS_TOKEN-only tanpa refresh -> 401 didiagnosis + alert sekali,
        tidak loop.
  - O4: parser SSE mengakumulasi event data multi-baris sebelum di-parse.
  - O5: update .env memakai re.sub + lambda (aman untuk token ber-backreference).
"""
from __future__ import annotations

import json
import time

import httpx
import pytest

import oak_mcp_client
import token_manager


class _Resp:
    """Respons httpx tiruan berstatus tetap (tanpa jaringan nyata)."""

    def __init__(self, status_code=200, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {"content-type": "application/json"}
        self._json_data = json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", oak_mcp_client.OAK_TOKEN_URL),
                response=self,
            )

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)


def test_o1_failure_cache_ttl_pendek_tidak_dipakai_15_menit(monkeypatch):
    """Serangan O1 utama: sakitnya semua tool OAK tidak lagi dibekukan 15 menit di cache."""
    oak_mcp_client.reset_oak_cache()
    monkeypatch.setenv("OAK_MCP_PREMIUM", "off")
    calls = {"n": 0}

    class _FailCli:
        def call_tool(self, name, arguments=None):
            calls["n"] += 1
            raise RuntimeError("OAK down")

    cli = _FailCli()
    first = oak_mcp_client.fetch_oak_global_brief(client=cli)
    assert first["available"] is False
    assert calls["n"] == 3  # market_overview + calendar + news semuanya gagal

    # Dalam jendela TTL failure (90s) hasil gagal tetap di-serve dari cache (anti hammering).
    second = oak_mcp_client.fetch_oak_global_brief(client=cli)
    assert second["available"] is False
    assert calls["n"] == 3

    # Simulasikan cache failure sudah basi (200s > 90s tapi jauh < 900s TTL sukses):
    # hasil gagal TIDAK boleh dipakai lagi -> harus fetch ulang, bukan membeku 15 menit.
    now = time.time()
    oak_mcp_client._GLOBAL_CACHE["global"] = (now - 200.0, dict(first))
    again = oak_mcp_client.fetch_oak_global_brief(client=cli)
    assert again["available"] is False
    assert calls["n"] == 6


def test_o1_success_cache_tetap_ttl_15_menit(monkeypatch):
    """Pembeda: hasil SUKSES tetap TTL 15 menit meski sudah 200 detik berlalu."""
    oak_mcp_client.reset_oak_cache()
    monkeypatch.setenv("OAK_MCP_PREMIUM", "off")
    calls = {"n": 0}

    class _OkCli:
        def call_tool(self, name, arguments=None):
            calls["n"] += 1
            if name == "get_market_overview":
                return json.dumps({"totalMarketCapUsd": {"value": 2.1e12, "change30dPct": -1.0}})
            if name == "get_calendar":
                return json.dumps({"events": []})
            if name == "get_news":
                return json.dumps({"items": []})
            raise AssertionError(f"Unexpected tool: {name}")

    cli = _OkCli()
    ok = oak_mcp_client.fetch_oak_global_brief(client=cli)
    assert ok["available"] is True
    assert calls["n"] == 3

    now = time.time()
    oak_mcp_client._GLOBAL_CACHE["global"] = (now - 200.0, dict(ok))
    ok2 = oak_mcp_client.fetch_oak_global_brief(client=cli)
    assert ok2["available"] is True
    assert calls["n"] == 3  # masih dari cache, tidak fetch ulang


def test_o1_asset_failure_tidak_pernah_dicache(monkeypatch):
    """Invariant upstream (#27): kegagalan aset TIDAK boleh masuk _ASSET_CACHE (anti
    unknown cache poisoning). Alert/streak tetap jalan via _note_oak_failure; TTL pendek
    90s hanya berlaku untuk cache GLOBAL hasil gagal (test_o1_global di atas)."""
    oak_mcp_client.reset_oak_cache()
    calls = {"n": 0}

    class _FailAllCli:
        def call_tool(self, name, arguments=None):
            calls["n"] += 1
            raise RuntimeError("OAK down")

    cli = _FailAllCli()
    ctx = oak_mcp_client.fetch_oak_market_context("SOL", is_crypto=True, client=cli)
    assert ctx["available"] is False
    assert calls["n"] >= 3  # global brief (3 tool) + try get_crypto
    assert "SOL" not in oak_mcp_client._ASSET_CACHE, "failure tidak boleh di-cache"

    n_after_first = calls["n"]
    # Karena tidak di-cache, pemanggilan berikutnya tetap mencoba lagi (bukan membeku).
    ctx2 = oak_mcp_client.fetch_oak_market_context("SOL", is_crypto=True, client=cli)
    assert ctx2["available"] is False
    assert calls["n"] > n_after_first
    assert "SOL" not in oak_mcp_client._ASSET_CACHE


def test_o3_401_tanpa_refresh_token_alert_sekali_dan_tidak_loop(monkeypatch):
    oak_mcp_client.reset_oak_cache()
    # Netralkan kredensial OAK yang mungkin bocor dari env mesin lokal agar klien ini
    # benar-benar mode OAK_MCP_ACCESS_TOKEN-only (tanpa client_id/refresh_token).
    monkeypatch.delenv("OAK_MCP_CLIENT_ID", raising=False)
    monkeypatch.delenv("OAK_MCP_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("OAK_MCP_ACCESS_TOKEN", raising=False)
    alerts = []
    monkeypatch.setattr(oak_mcp_client, "_notify_telegram_safe", lambda msg: alerts.append(msg))
    posts = {"n": 0}

    def _fake_post(url, json=None, data=None, headers=None):
        posts["n"] += 1
        return _Resp(401, text='{"error":"unauthorized"}')

    cli = oak_mcp_client.OakMCPClient(access_token="oak-static-tok")
    monkeypatch.setattr(cli.client, "post", _fake_post)

    with pytest.raises(RuntimeError):
        cli.call_tool("get_crypto", {"id": "bitcoin", "locale": "en"})
    assert posts["n"] == 1  # tidak ada percobaan refresh/retry -> tidak loop
    assert len(alerts) == 1

    # Panggilan berikutnya juga gagal cepat, alert TIDAK diulang (sekali saja).
    with pytest.raises(RuntimeError):
        cli.call_tool("get_crypto", {"id": "bitcoin", "locale": "en"})
    assert posts["n"] == 2
    assert len(alerts) == 1


def test_o2_invalid_grant_membaca_mirror_dan_coba_sekali(monkeypatch):
    """Token env basi -> invalid_grant -> pakai OAK_MCP_REFRESH_TOKEN_LATEST sekali -> sukses."""
    oak_mcp_client.reset_oak_cache()
    posted = []

    def _fake_post(url, json=None, data=None, headers=None):
        posted.append(dict(data or {}))
        if len(posted) == 1:
            return _Resp(400, text='{"error":"invalid_grant"}', json_data={"error": "invalid_grant"})
        return _Resp(200, json_data={"access_token": "AT_NEW", "expires_in": 3600, "refresh_token": "RT_NEW"})

    cli = oak_mcp_client.OakMCPClient(client_id="cid", refresh_token="RT_STALE")
    monkeypatch.setattr(cli.client, "post", _fake_post)
    monkeypatch.setattr(oak_mcp_client, "read_oak_rotation_mirror", lambda: "RT_FRESH")
    persisted = []
    monkeypatch.setattr(oak_mcp_client, "_persist_oak_refresh_token",
                        lambda tok: persisted.append(tok) or True)
    monkeypatch.setattr(oak_mcp_client, "_notify_telegram_safe", lambda m: None)

    at = cli.refresh_access_token()
    assert at == "AT_NEW"
    # Urutan pertukaran: token env lalu token mirror — mirror hanya dicoba SATU kali.
    assert [p["refresh_token"] for p in posted] == ["RT_STALE", "RT_FRESH"]
    assert persisted == ["RT_NEW"]
    assert cli.refresh_token == "RT_NEW"


def test_o2_invalid_grant_tanpa_mirror_berhenti_pada_satu_percobaan(monkeypatch):
    """Tanpa mirror tidak ada retry tanpa batas: gagal sekali lalu menyerah."""
    oak_mcp_client.reset_oak_cache()
    posted = []

    def _fake_post(url, json=None, data=None, headers=None):
        posted.append(dict(data or {}))
        return _Resp(400, text='{"error":"invalid_grant"}', json_data={"error": "invalid_grant"})

    cli = oak_mcp_client.OakMCPClient(client_id="cid", refresh_token="RT_STALE")
    monkeypatch.setattr(cli.client, "post", _fake_post)
    monkeypatch.setattr(oak_mcp_client, "read_oak_rotation_mirror", lambda: None)
    monkeypatch.setattr(oak_mcp_client, "_notify_telegram_safe", lambda m: None)

    with pytest.raises(httpx.HTTPStatusError):
        cli.refresh_access_token()
    assert len(posted) == 1


def test_o2_rotasi_mencerminkan_mirror_variable_saat_gh_pat_ada(monkeypatch):
    """Saat refresh menghasilkan token baru, mirror variable ditulis bila GH_PAT tersedia (O2a)."""
    oak_mcp_client.reset_oak_cache()
    monkeypatch.setenv("GH_PAT", "pat-oak-test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")  # lewati tulis .env lokal, fokus ke mirror
    mirrored = []
    monkeypatch.setattr(oak_mcp_client, "publish_oak_rotation_mirror",
                        lambda repo, tok, pat: mirrored.append((repo, tok, pat)) or True)
    monkeypatch.setattr(oak_mcp_client, "_notify_telegram_safe", lambda m: None)
    monkeypatch.setattr(token_manager, "update_github_secret", lambda *a, **k: True)

    persisted = oak_mcp_client._persist_oak_refresh_token("RT_ROTATED")
    assert persisted is True
    assert mirrored == [("owner/repo", "RT_ROTATED", "pat-oak-test")]
    assert oak_mcp_client.OAK_ROTATION_MIRROR_VAR == "OAK_MCP_REFRESH_TOKEN_LATEST"


def test_o4_sse_event_data_multibaris_diakumulasi_sebelum_parse():
    """Satu event SSE yang JSON-nya terpecah beberapa baris data: tetap ter-parse utuh."""
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{\n'
        'data:  "content":[{"type":"text","text":"BTC narrative kuat"}]\n'
        "data:  }}\n\n"
    )
    parsed = oak_mcp_client._parse_mcp_http_body("text/event-stream", sse)
    assert parsed["result"]["content"][0]["text"] == "BTC narrative kuat"


def test_o4_sse_multiple_events_mengambil_objek_terakhir():
    """Banyak event: yang diambil tetap objek dict TERAKHIR (perilaku lama dipertahankan)."""
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,"result":{"a":1}}\n\n'
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"a":2}}\n\n'
    )
    parsed = oak_mcp_client._parse_mcp_http_body("text/event-stream", sse)
    assert parsed["result"]["a"] == 2


def test_o5_update_env_lambda_aman_untuk_token_backreference(monkeypatch, tmp_path):
    """Token yang mengandung backreference tidak boleh mengubah makna replacement re.sub (O5)."""
    oak_mcp_client.reset_oak_cache()
    env_path = tmp_path / ".env"
    env_path.write_text(
        "OAK_MCP_REFRESH_TOKEN=RT_LAMA\nTELEGRAM_BOT_TOKEN=dummy\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(token_manager, "env_file_path", lambda: env_path)
    monkeypatch.delenv("GH_PAT", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)

    tricky = r"RT_\1\g<1>\g<name>!!"
    persisted = oak_mcp_client._persist_oak_refresh_token(tricky)
    assert persisted is True
    content = env_path.read_text(encoding="utf-8")
    assert f"OAK_MCP_REFRESH_TOKEN={tricky}" in content
    assert "RT_LAMA" not in content