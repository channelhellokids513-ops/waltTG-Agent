"""Batch 3 (P3 backlog) 2026-12-18.

Item P3 yang diselesaikan setelah batch 2 live (PR #31):
  - PF-2: window sinyal Rejected->Comfort diperlebar ke 2 bar (market_gravity)
  - L6: model EFEKTIF tiap voter ditandai (Research.effective_models + log duplikasi)
  - L7: deadline fase voter swarm (VOTER_CALL_TIMEOUT_SEC/VOTER_PHASE_BUDGET_SEC)
  - L8: _V2_TIMED_OUT_MODELS kini dict ber-TTL & dipisah per caller_tag
  - L9: strip "thinking..response" di-anchor ke prefiks (tidak merusak JSON berisi teks itu)
  - F-8: koersi int menolak float berpecahan (12.7 -> tolak, bukan 12)
  - T3: tool diagnostik WaltClient ditolak saat run trading aktif (is_trading_run_active)
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import llm_research
import market_gravity as mg
import strategy_config
import tools


# ---------------------------------------------------------------------------
# PF-2: window sinyal Rejected -> Comfort kini 2 bar
# ---------------------------------------------------------------------------

def _mk_pool(centroid: float, state: int, resolution_bar: int) -> mg.LiquidityPool:
    return mg.LiquidityPool(
        centroid=centroid, origin_bar=0, active_bar=0, legacy_strength=0.5,
        legacy_volume=0.5, sources="x", zone_low=centroid - 0.5, zone_high=centroid + 0.5,
        member_min=centroid - 0.5, member_max=centroid + 0.5, member_count=2,
        total_weight=1.0, last_touch_bar=-1, pool_atr=2.0, independent_touches=0,
        max_swing_prominence=0.5, swing_evidence_count=1, volume_evidence_sum=1.0,
        volume_evidence_count=1, state=state, sweep_bar=-1, beyond_close_count=0,
        resolution_bar=resolution_bar, lifecycle_touch_bar=-1,
    )


def test_pf2_rejected_centroids_window_2_bar():
    """PF-2: pool REJECTED pada bar reject dan 1-2 bar setelahnya ikut; delta 3 tidak."""
    pools = [
        _mk_pool(101.0, mg.REJECTED, 10),  # reject di bar ini (delta 0)
        _mk_pool(102.0, mg.REJECTED, 9),   # reject 1 bar lalu (delta 1)
        _mk_pool(103.0, mg.REJECTED, 8),   # reject 2 bar lalu (delta 2)
        _mk_pool(104.0, mg.REJECTED, 7),   # reject 3 bar lalu (delta 3 - di luar window)
        _mk_pool(105.0, mg.ACCEPTED, 10),  # bukan REJECTED
    ]
    # index 12: delta 2,3,4,5 -> tidak ada yang masuk window <= 2?
    # index 12 - resolution 10 = 2 (masuk), 12-9=3, 12-8=4, 12-7=5
    res = mg._rejected_centroids(pools, index=12, window_bars=2)
    assert res == [101.0], res

    # index 10 -> delta 0/1/2 untuk pool 10/9/8 -> semuanya masuk window
    res0 = mg._rejected_centroids(pools, index=10, window_bars=2)
    assert res0 == [101.0, 102.0, 103.0], res0

    # index 11 -> delta 1/2/3 -> pool 10/9 masuk, pool 8 (delta 3) keluar
    res1 = mg._rejected_centroids(pools, index=11, window_bars=2)
    assert res1 == [101.0, 102.0], res1

    # index 12 -> delta 2/3/4/5 -> hanya pool 10 (delta 2) yang masuk
    res2 = mg._rejected_centroids(pools, index=12, window_bars=2)
    assert res2 == [101.0], res2


def test_pf2_snapshot_trace_memakai_helper_window():
    src = open(mg.__file__, encoding="utf-8").read()
    assert "_rejected_centroids(upper.pools" in src
    assert "_rejected_centroids(lower.pools" in src


# ---------------------------------------------------------------------------
# L6: model efektif per voter ditandai (tetap dihitung)
# ---------------------------------------------------------------------------

def test_l6_effective_model_default_kosong_dan_field_tersedia():
    r = llm_research.Research(ticker="X", days_to_earnings=None, news_sentiment="neutral",
                              narrative="", confidence=0.5,
                              fetched_at="2026-12-18T00:00:00Z")
    assert r.effective_models == {}


def test_l6_voter_mencatat_effective_model_setelah_fallback():
    """Voter 3/4 mengisi res["effective_model"] dari client._effective_models[tag]."""
    fake = MagicMock()
    fake._effective_models = {"V3": "claude-haiku-5.5"}  # mis. minimax-m3 404 -> fallback
    fake.chat_json.return_value = {
        "P1_sentiment_polarity": {"score": 0.6, "reasoning": "x"},
        "P2_signal_strength": {"score": 0.5, "reasoning": "x"},
        "P3_source_credibility": {"score": 0.5, "reasoning": "x"},
        "P4_momentum_direction": {"score": 0.5, "reasoning": "x"},
        "P5_risk_catalysts": {"score": 0.1, "reasoning": "x"},
        "P6_contrarian_check": {"score": 0.2, "reasoning": "x"},
        "P7_historical_pattern": {"score": 0.5, "reasoning": "x"},
        "overall_voter_confidence": 0.8,
    }
    res = llm_research.run_voter_3(fake, "NVDA", ["Headline 1"])
    assert res is not None
    assert res["effective_model"] == "claude-haiku-5.5"
    assert fake.chat_json.call_args.kwargs.get("caller_tag") == "V3"


# ---------------------------------------------------------------------------
# L7: deadline fase voter swarm
# ---------------------------------------------------------------------------

def test_l7_konstanta_deadline_terdefinisi_dan_positif():
    assert llm_research.VOTER_CALL_TIMEOUT_SEC > 0
    assert llm_research.VOTER_PHASE_BUDGET_SEC > 0
    assert llm_research.VOTER_CALL_TIMEOUT_SEC < 60  # lebih ketat dari kap HTTP default


# ---------------------------------------------------------------------------
# L8: penanda timeout V2 ber-TTL dan dipisah per caller
# ---------------------------------------------------------------------------

def test_l8_v2_timed_out_dipisah_per_caller_tag(monkeypatch):
    monkeypatch.setattr(llm_research, "_V2_TIMED_OUT_MODELS", {})
    # V2 timeout => V4_GLM (model SAMA) TIDAK ikut teralihkan
    llm_research._v2_mark_timed_out("glm-5.3-prime", "V2")
    assert llm_research._v2_is_timed_out("glm-5.3-prime", "V2") is True
    assert llm_research._v2_is_timed_out("glm-5.3-prime", "V4_GLM") is False
    assert llm_research._v2_is_timed_out("glm-5.3-prime", "") is False


def test_l8_v2_cooldown_kedaluwarsa(monkeypatch):
    monkeypatch.setattr(llm_research, "V2_TIMEOUT_COOLDOWN_SEC", -1.0)  # segera kedaluwarsa
    monkeypatch.setattr(llm_research, "_V2_TIMED_OUT_MODELS", {})
    llm_research._v2_mark_timed_out("glm-5.3-prime", "V2")
    assert llm_research._v2_is_timed_out("glm-5.3-prime", "V2") is False


# ---------------------------------------------------------------------------
# L9: strip thinking di-anchor, tidak merusak JSON yang memuat teks itu
# ---------------------------------------------------------------------------

def test_l9_thinking_anchor_prefix_masih_ditangani():
    noisy = (" thinking\nanalisa internal...\n response\n"
             "```json\n{\n  \"ok\": true,\n  \"score\": 0.45,\n}\n```")
    parsed = llm_research._parse_json_lenient(noisy)
    assert parsed["ok"] is True
    assert parsed["score"] == 0.45


def test_l9_blok_thinking_di_tengah_json_tidak_dipotong():
    """Regex lama (non-anchored) memotong JSON yang nilai string-nya memuat
    "thinking .. response" - L9 menambatkannya ke prefiks sehingga JSON utuh."""
    json_text = (
        "```json\n{"
        "  \"note\": \"saya thinking tentang hal ini lalu response akhir\","
        "  \"ok\": true"
        "}\n```"
    )
    parsed = llm_research._parse_json_lenient(json_text)
    assert parsed["ok"] is True
    assert "thinking" in parsed["note"]  # teks di dalam nilai tetap utuh


# ---------------------------------------------------------------------------
# F-8: koersi int menolak float berpecahan
# ---------------------------------------------------------------------------

def test_f8_validate_menolak_float_pecahan_untuk_int():
    with pytest.raises(ValueError, match="bilangan bulat"):
        strategy_config.validate_strategy_dict({"max_slots_cap": 12.7}, strict=True)
    # float bulat TETAP diterima
    ok = strategy_config.validate_strategy_dict({"max_slots_cap": 12.0}, strict=True)
    assert ok["max_slots_cap"] == 12


def test_f8_update_strategy_param_menolak_pecahan(tmp_path):
    cfg = tmp_path / "cfg.json"
    with pytest.raises(ValueError, match="bilangan bulat"):
        strategy_config.update_strategy_param("max_slots_cap", "12.7", config_path=cfg)
    updated = strategy_config.update_strategy_param("max_slots_cap", "12", config_path=cfg)
    assert updated["max_slots_cap"] == 12


# ---------------------------------------------------------------------------
# T3: tool diagnostik ditolak saat run trading aktif
# ---------------------------------------------------------------------------

def test_t3_require_diagnostic_idle_menolak_saat_busy(monkeypatch, capsys):
    monkeypatch.delenv("WALT_DIAGNOSTIC_FORCE", raising=False)
    import telegram_bot

    monkeypatch.setattr(telegram_bot, "is_trading_run_active",
                        lambda: (True, "risk-monitor.yml status in_progress"))
    assert tools.require_diagnostic_idle("contract_schema_probe") == 1
    assert "DITOLAK" in capsys.readouterr().out


def test_t3_require_diagnostic_idle_izin_saat_idle(monkeypatch):
    monkeypatch.delenv("WALT_DIAGNOSTIC_FORCE", raising=False)
    import telegram_bot

    monkeypatch.setattr(telegram_bot, "is_trading_run_active", lambda: (False, "idle"))
    assert tools.require_diagnostic_idle("contract_schema_probe") == 0


def test_t3_force_env_melewati_guard(monkeypatch):
    monkeypatch.setenv("WALT_DIAGNOSTIC_FORCE", "1")
    import telegram_bot

    monkeypatch.setattr(telegram_bot, "is_trading_run_active",
                        lambda: (True, "risk-monitor.yml status in_progress"))
    assert tools.require_diagnostic_idle("contract_schema_probe") == 0


def test_t3_guard_terpasang_di_tool_yang_memakai_waltclient():
    import inspect
    import pathlib

    root = pathlib.Path(inspect.getfile(tools)).parent
    for tool in ("contract_economics", "contract_schema_probe", "slippage_probe", "preview_schema_probe"):
        src = (root / f"{tool}.py").read_text(encoding="utf-8")
        assert "require_diagnostic_idle" in src, tool
