"""Unit test dukungan Alibaba Cloud Model Studio Token Plan pada llm_research & workflow."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

import llm_research


def test_resolve_dashscope_base_url_auto_detect_dan_override(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)
    assert (
        llm_research.resolve_dashscope_base_url("sk-sp-example")
        == llm_research.DASHSCOPE_TOKEN_PLAN_BASE
    )
    assert (
        llm_research.resolve_dashscope_base_url("sk-ws-example")
        == llm_research.DASHSCOPE_BASE_DEFAULT
    )

    monkeypatch.setenv("DASHSCOPE_BASE_URL", "")
    assert (
        llm_research.resolve_dashscope_base_url("sk-sp-example")
        == llm_research.DASHSCOPE_TOKEN_PLAN_BASE
    )
    assert (
        llm_research.resolve_dashscope_base_url("sk-ws-example")
        == llm_research.DASHSCOPE_BASE_DEFAULT
    )

    custom_url = "https://custom.example.com/v1/"
    monkeypatch.setenv("DASHSCOPE_BASE_URL", custom_url)
    assert llm_research.resolve_dashscope_base_url("sk-ws-example") == "https://custom.example.com/v1"
    assert llm_research.resolve_dashscope_base_url("sk-sp-example") == "https://custom.example.com/v1"

    assert (
        llm_research.resolve_dashscope_base_url("sk-ws-example", base_url="https://explicit.example/v1/")
        == "https://explicit.example/v1"
    )


def test_qwen_client_memilih_base_url_token_plan(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)
    qc = llm_research.QwenClient(api_key="sk-sp-dummy")
    assert qc.base_url == llm_research.DASHSCOPE_TOKEN_PLAN_BASE
    assert str(qc.client.base_url).rstrip("/") == llm_research.DASHSCOPE_TOKEN_PLAN_BASE
    assert qc._is_token_plan() is True


def test_dashscope_only_swarm_forces_all_voters_and_aggregator_to_qwen(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_ONLY_SWARM", "true")
    monkeypatch.setenv("RESEARCH_MODE", "swarm")
    monkeypatch.setattr(llm_research, "MODEL_V1", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "MODEL_V2", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "MODEL_V3_GLM", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "MODEL_V4_GLM", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "MODEL_AGGREGATOR", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "AGGREGATOR_MODEL_CHAIN", ["qwen3.8-flash"])
    monkeypatch.setattr(llm_research, "fetch_earnings_days_with_status", lambda t: (None, "no_data"))
    monkeypatch.setattr(llm_research, "fetch_headlines", lambda t, limit=10: ["Headline 1", "Headline 2"])

    assert llm_research.should_use_glm_for_secondary_voters(opportunity_count=0, is_idle=True) is True

    def _forbid_gemini(*a, **kw):
        raise AssertionError("GeminiClient/ClassAI tidak boleh dipanggil saat DASHSCOPE_ONLY_SWARM=true")

    monkeypatch.setattr(llm_research, "GeminiClient", _forbid_gemini)

    class _FakeQwenOnly:
        def __init__(self):
            self.called_models: list[str] = []
            self._effective_models: dict[str, str] = {}  # L6: kontrak client baru

        def chat_json(self, messages, model=None, timeout=None, caller_tag=""):
            self.called_models.append(model or "")
            joined = " ".join(str(m.get("content", "")) for m in messages)
            if "per_parameter_final" in joined:
                return {
                    "per_parameter_final": {
                        p: {"final_score": 0.6 if p in ("P1_sentiment_polarity", "P4_momentum_direction", "P7_historical_pattern") else 0.7, "trusted_voter": "CONSENSUS", "rationale": "ok"}
                        for p in llm_research.PARAM_WEIGHTS
                    },
                    "final_score": 0.6,
                    "overall_confidence": 0.85,
                    "overall_consensus_level": "unanimous",
                    "vendor_alignment": "both_agree",
                    "most_influential_parameter": "P1_sentiment_polarity",
                    "justification": "Token Plan OK",
                    "disagreement_summary": [],
                }
            return {
                "P1_sentiment_polarity": {"score": 0.6, "reasoning": "ok"},
                "P2_signal_strength": {"score": 0.7, "reasoning": "ok"},
                "P3_source_credibility": {"score": 0.8, "reasoning": "ok"},
                "P4_momentum_direction": {"score": 0.5, "reasoning": "ok"},
                "P5_risk_catalysts": {"score": 0.1, "reasoning": "aman"},
                "P6_contrarian_check": {"score": 0.2, "reasoning": "aman"},
                "P7_historical_pattern": {"score": 0.5, "reasoning": "ok"},
                "overall_voter_confidence": 0.85,
            }

    class _FailGemini:
        def chat_json(self, *a, **kw):
            raise AssertionError("Gemini mock tidak boleh dipanggil saat DASHSCOPE_ONLY_SWARM=true")

    qc = _FakeQwenOnly()
    res = llm_research.research_stock(
        "BTC", qwen=qc, gemini=_FailGemini(), opportunity_count=0, is_idle=True
    )
    assert res.secondary_provider == "glm"
    assert res.voters_count == 4
    assert qc.called_models == ["qwen3.8-flash"] * 5


def test_qwen_client_skips_v2_clamp_when_same_model_and_skips_qwen_plus_on_token_plan(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)
    monkeypatch.setattr(llm_research, "MODEL_V1", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "MODEL_V2", "qwen3.8-flash")
    monkeypatch.setattr(llm_research, "_V2_TIMED_OUT_MODELS", {})  # L8: dict per (model, caller_tag)

    calls: list[tuple[str, float | None]] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        t_ext = request.extensions.get("timeout") or {}
        read_t = t_ext.get("read") if isinstance(t_ext, dict) else t_ext
        calls.append((body.get("model", ""), read_t))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    qc = llm_research.QwenClient(api_key="sk-sp-dummy")
    qc.client = httpx.Client(
        base_url=llm_research.DASHSCOPE_TOKEN_PLAN_BASE,
        transport=httpx.MockTransport(_ok_handler),
        timeout=60.0,
    )
    out = qc.chat_json([{"role": "user", "content": "hi"}], model="qwen3.8-flash")
    assert out == {"ok": True}
    assert calls == [("qwen3.8-flash", 60.0)]

    # Sekarang uji skenario berbeda model (V2 != V1) di Token Plan: ReadTimeout V2 & V1 tidak boleh fallback ke qwen-plus (404)
    monkeypatch.setattr(llm_research, "MODEL_V2", "deepseek-v4.1-flash")
    fallback_models: list[str] = []

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        fallback_models.append(body.get("model", ""))
        raise httpx.ReadTimeout("simulated timeout")

    qc.client = httpx.Client(
        base_url=llm_research.DASHSCOPE_TOKEN_PLAN_BASE,
        transport=httpx.MockTransport(_timeout_handler),
        timeout=60.0,
    )
    with pytest.raises(httpx.ReadTimeout):
        qc.chat_json([{"role": "user", "content": "hi"}], model="deepseek-v4.1-flash")
    assert fallback_models == ["deepseek-v4.1-flash", "qwen3.8-flash"]
    assert "qwen-plus" not in fallback_models


def test_semua_workflow_meneruskan_dashscope_base_dan_agg_fallback():
    for nama in ("daily-scan.yml", "market-execute.yml", "crypto-execute.yml", "risk-monitor.yml"):
        wf = yaml.safe_load(Path(f".github/workflows/{nama}").read_text(encoding="utf-8"))
        steps = next(iter(wf["jobs"].values()))["steps"]
        merged: dict[str, str] = {}
        for step in steps:
            if step.get("run"):
                merged.update(step.get("env") or {})
        assert "vars.DASHSCOPE_BASE_URL" in str(merged.get("DASHSCOPE_BASE_URL", "")), (
            f"{nama}: wajib meneruskan DASHSCOPE_BASE_URL dari vars.DASHSCOPE_BASE_URL"
        )
        assert "vars.DASHSCOPE_MODEL_AGG_FALLBACK" in str(
            merged.get("DASHSCOPE_MODEL_AGG_FALLBACK", "")
        ), f"{nama}: wajib meneruskan DASHSCOPE_MODEL_AGG_FALLBACK dari vars.DASHSCOPE_MODEL_AGG_FALLBACK"
        assert "vars.DASHSCOPE_ONLY_SWARM" in str(
            merged.get("DASHSCOPE_ONLY_SWARM", "")
        ), f"{nama}: wajib meneruskan DASHSCOPE_ONLY_SWARM dari vars.DASHSCOPE_ONLY_SWARM"
        assert "vars.DASHSCOPE_MODEL_V3_GLM" in str(
            merged.get("DASHSCOPE_MODEL_V3_GLM", "")
        ), f"{nama}: wajib meneruskan DASHSCOPE_MODEL_V3_GLM dari vars.DASHSCOPE_MODEL_V3_GLM"
        assert "vars.DASHSCOPE_MODEL_V4_GLM" in str(
            merged.get("DASHSCOPE_MODEL_V4_GLM", "")
        ), f"{nama}: wajib meneruskan DASHSCOPE_MODEL_V4_GLM dari vars.DASHSCOPE_MODEL_V4_GLM"


def test_translate_tool_dan_env_example_memakai_token_plan_base_url():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_test_translate_tp",
        Path("tools/translate_hf_stock_qa.py"),
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    expected = llm_research.DASHSCOPE_TOKEN_PLAN_BASE
    assert expected == "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    assert mod.DASHSCOPE_BASE == expected

    env_ex = Path(".env.example").read_text(encoding="utf-8")
    assert f"DASHSCOPE_BASE_URL={expected}" in env_ex


