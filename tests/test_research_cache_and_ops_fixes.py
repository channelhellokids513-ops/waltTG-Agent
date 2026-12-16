"""Unit tests untuk perbaikan cache poisoning riset AI, fallback 404 Token Plan, OAK XMR/cache, dedupe log_execution, dan Markdown perf_metrics."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

import llm_research
import oak_mcp_client
import sheet_logger
import walt_bot
from tools import perf_metrics as pm


def test_is_usable_research_rejects_unknown_and_none() -> None:
    good = llm_research.Research(
        ticker="XMR", days_to_earnings=None, news_sentiment="bullish",
        narrative="ok", confidence=0.8, fetched_at="2026-12-16T10:00:00+00:00",
        consensus="STRONG", final_score=0.5,
    )
    bad_sent = llm_research.Research(
        ticker="XMR", days_to_earnings=None, news_sentiment="unknown",
        narrative="fail", confidence=0.0, fetched_at="2026-12-16T10:00:00+00:00",
        consensus="STRONG", final_score=0.0,
    )
    bad_cons = llm_research.Research(
        ticker="XMR", days_to_earnings=None, news_sentiment="neutral",
        narrative="fail", confidence=0.0, fetched_at="2026-12-16T10:00:00+00:00",
        consensus="NONE", final_score=0.0,
    )
    assert llm_research.is_usable_research(good) is True
    assert llm_research.is_usable_research(bad_sent) is False
    assert llm_research.is_usable_research(bad_cons) is False
    assert llm_research.is_usable_research(None) is False


def test_fetch_latest_research_skips_poisoned_unknown_rows_in_webhook_gviz_and_csv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
    t_old_ok = (now - timedelta(hours=3)).isoformat()
    t_new_bad = (now - timedelta(hours=1)).isoformat()

    # 1. GVIZ: baris gagal lebih baru TIDAK boleh menimpa baris sehat lebih lama,
    #    dan aset yang hanya punya baris unknown tidak masuk cache.
    header = ["Timestamp (UTC)", "Asset", "Swarm Score", "Sentiment", "Consensus", "Narrative"]
    rows = [
        header,
        [t_old_ok, "BTC", "+0.65", "bullish", "STRONG", "sehat"],
        [t_new_bad, "BTC", "+0.00", "unknown", "NONE", "semua voter gagal"],
        [t_new_bad, "XMR", "+0.00", "unknown", "NONE", "semua voter gagal"],
    ]
    monkeypatch.setattr(sheet_logger, "fetch_sheet_csv_rows_ex", lambda *a, **k: (rows, "ok"))
    gviz_res, status = sheet_logger.fetch_latest_research_from_gviz(max_age_hours=13.0, now_utc=now)
    assert status == "ok"
    assert list(gviz_res.keys()) == ["BTC"]
    assert gviz_res["BTC"].news_sentiment == "bullish"
    assert sheet_logger._gviz_scan_stats["tidak_layak"] == 2

    # 2. Webhook: data unknown diabaikan
    class _FakeResp:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = "{}"

        def json(self):
            return {
                "status": "success",
                "data": {
                    "XMR": {"timestamp": t_new_bad, "sentiment": "unknown", "consensus": "NONE", "swarm_score": "0.0"},
                    "ETH": {"timestamp": t_old_ok, "sentiment": "bearish", "consensus": "STRONG", "swarm_score": "-0.4"},
                },
            }

    monkeypatch.setattr(sheet_logger.httpx, "get", lambda *a, **k: _FakeResp())
    wh_res = sheet_logger.fetch_latest_research_from_sheet(
        webhook_url="https://script.google.com/macros/s/your-deployment-id/exec",
        csv_path=str(tmp_path / "missing.csv"),
        max_age_hours=13.0,
        now_utc=now,
    )
    assert list(wh_res.keys()) == ["ETH"]
    assert "XMR" not in wh_res

    # 3. Local CSV: data unknown diabaikan, data sehat bertahan
    csv_file = tmp_path / "scan_history.csv"
    with csv_file.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp_utc", "asset", "swarm_score", "sentiment", "consensus", "narrative"])
        w.writerow([t_old_ok, "SOL", "+0.50", "bullish", "STRONG", "bagus"])
        w.writerow([t_new_bad, "SOL", "0.00", "unknown", "NONE", "gagal"])
        w.writerow([t_new_bad, "XMR", "0.00", "unknown", "NO_DATA", "kosong"])

    monkeypatch.setattr(sheet_logger, "fetch_latest_research_from_gviz", lambda **k: ({}, "empty"))
    csv_res = sheet_logger.fetch_latest_research_from_sheet(
        webhook_url="",
        csv_path=str(csv_file),
        max_age_hours=13.0,
        now_utc=now,
    )
    assert list(csv_res.keys()) == ["SOL"]
    assert csv_res["SOL"].news_sentiment == "bullish"


def test_qwen_client_token_plan_404_falls_back_to_aggregator_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)
    monkeypatch.setattr(llm_research, "MODEL_V1", "bad-v1-404")
    monkeypatch.setattr(llm_research, "MODEL_V2", "bad-v2-404")
    monkeypatch.setattr(llm_research, "AGGREGATOR_MODEL_CHAIN", ["glm-5.3", "qwen3.8-flash"])

    attempted: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content.decode("utf-8")).get("model", "")
        attempted.append(model)
        if model.startswith("bad-"):
            return httpx.Response(404, json={"error": {"message": "Model not exist."}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    qc = llm_research.QwenClient(api_key="sk-sp-dummy")
    qc.client = httpx.Client(
        base_url=llm_research.DASHSCOPE_TOKEN_PLAN_BASE,
        transport=httpx.MockTransport(_handler),
    )
    out = qc.chat_json([{"role": "user", "content": "hi"}], model="bad-v1-404")
    assert out == {"ok": True}
    assert attempted == ["bad-v1-404", "bad-v2-404", "glm-5.3"]


def test_xmr_recognized_as_crypto_and_oak_does_not_cache_failed_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "XMR" in llm_research._NO_EARNINGS_TICKERS
    assert "XMR" in llm_research._CRYPTO_NEWS_TICKERS
    assert oak_mcp_client._CRYPTO_TICKER_TO_OAK_ID.get("XMR") == "monero"

    monkeypatch.setattr(oak_mcp_client, "_ASSET_CACHE", {})
    monkeypatch.setattr(oak_mcp_client, "is_oak_mcp_configured", lambda: True)
    monkeypatch.setattr(
        oak_mcp_client,
        "fetch_oak_global_brief",
        lambda client=None: {"available": False, "errors": ["timeout"], "news_items": []},
    )

    class _FailingClient:
        def call_tool(self, name: str, args: dict):
            raise RuntimeError("transient error")

    res = oak_mcp_client.fetch_oak_market_context("XMR", client=_FailingClient())
    assert res["asset_type"] == "crypto"
    assert "XMR" not in oak_mcp_client._ASSET_CACHE


def test_log_execution_sends_order_id_dedupe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[dict] = []
    monkeypatch.setenv("GOOGLE_SHEET_WEBHOOK_URL", "https://script.google.com/macros/s/your-deployment-id/exec")
    monkeypatch.setattr(sheet_logger, "_post_webhook", lambda payload, url, *a, **k: captured.append(payload) or True)

    sheet_logger.log_execution(
        [{"asset": "BTC", "side": "long", "margin": 2.5, "price": 90000.0, "order_id": "ord-1", "verdict": "EXECUTED"}],
        filepath=str(tmp_path / "exec.csv"),
    )
    assert captured and captured[0]["dedupe"] == {"field": "Order ID", "scan_rows": 500}


def test_perf_metrics_telegram_summary_has_no_unbalanced_underscore() -> None:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    cfg = {
        "risk_capital_usd": 200.0,
        "max_drawdown_pct": 0.15,
        "drawdown_since_yyyymmdd": 20261203,
        "capital_stage_a_yyyymmdd": 0,
    }
    msg = pm.telegram_summary([], legacy=0, cfg=cfg, now=now, since="2026-12-03")
    assert "PF_ex=" not in msg
    assert "PF ex-top=" in msg
    assert msg.count("_") % 2 == 0


def test_workflow_default_agg_consistent_glm_5_3() -> None:
    for nama in ("daily-scan.yml", "market-execute.yml", "crypto-execute.yml", "risk-monitor.yml"):
        wf = yaml.safe_load(Path(f".github/workflows/{nama}").read_text(encoding="utf-8"))
        steps = next(iter(wf["jobs"].values()))["steps"]
        merged: dict[str, str] = {}
        for step in steps:
            if step.get("run"):
                merged.update(step.get("env") or {})
        assert "'glm-5.3'" in str(merged.get("DASHSCOPE_MODEL_AGG", "")), f"{nama}: default AGG harus glm-5.3"


def test_qwen_client_token_plan_enable_thinking_policy_and_400_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)
    monkeypatch.delenv("DASHSCOPE_DISABLE_THINKING", raising=False)

    seen_payloads: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if body.get("model") == "strict-thinking-model" and "enable_thinking" in body:
            return httpx.Response(
                400,
                json={"error": {"code": "invalid_parameter_error", "message": "enable_thinking restricted to True"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    qc = llm_research.QwenClient(api_key="sk-sp-dummy")
    qc.client = httpx.Client(
        base_url=llm_research.DASHSCOPE_TOKEN_PLAN_BASE,
        transport=httpx.MockTransport(_handler),
    )

    # 1. qwen3.8-flash & deepseek-v4-flash-0731: kirim enable_thinking=False
    assert qc.chat_json([{"role": "user", "content": "hi"}], model="qwen3.8-flash") == {"ok": True}
    assert seen_payloads[-1].get("enable_thinking") is False

    assert qc.chat_json([{"role": "user", "content": "hi"}], model="deepseek-v4-flash-0731") == {"ok": True}
    assert seen_payloads[-1].get("enable_thinking") is False

    # 2. glm-5.3: JANGAN kirim enable_thinking=False (menghindari HTTP 400)
    assert qc.chat_json([{"role": "user", "content": "hi"}], model="glm-5.3") == {"ok": True}
    assert "enable_thinking" not in seen_payloads[-1]

    # 3. Model baru yang menolak enable_thinking=False -> auto retry tanpa parameter tsb
    seen_payloads.clear()
    assert qc.chat_json([{"role": "user", "content": "hi"}], model="strict-thinking-model") == {"ok": True}
    assert len(seen_payloads) == 2
    assert seen_payloads[0].get("enable_thinking") is False
    assert "enable_thinking" not in seen_payloads[1]

    # 4. Opt-out via env DASHSCOPE_DISABLE_THINKING=false
    monkeypatch.setenv("DASHSCOPE_DISABLE_THINKING", "false")
    assert qc.chat_json([{"role": "user", "content": "hi"}], model="qwen3.8-flash") == {"ok": True}
    assert "enable_thinking" not in seen_payloads[-1]

    # 5. Non-Token-Plan base URL: perilaku lama tetap utuh (tidak menambahkan enable_thinking)
    monkeypatch.delenv("DASHSCOPE_DISABLE_THINKING", raising=False)
    std_base = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    qc_std = llm_research.QwenClient(api_key="sk-std-dummy", base_url=std_base)
    qc_std.client = httpx.Client(
        base_url=std_base,
        transport=httpx.MockTransport(_handler),
    )
    assert qc_std.chat_json([{"role": "user", "content": "hi"}], model="qwen3.8-flash") == {"ok": True}
    assert "enable_thinking" not in seen_payloads[-1]

