"""Tes tampilan alasan SKIP / FAILED / ERROR pada format_summary_telegram."""
from __future__ import annotations

import pytest

import walt_bot


def _base_summary(asset: str = "ETH") -> dict:
    return {
        "ts": "2026-12-03T06:00:00+00:00",
        "balance": [{"balance_available": "20.00", "currency": "USD"}],
        "positions_count": 0,
        "funding_earned": 0.0,
        "target": 100.0,
        "progress_pct": 0.0,
        "top_opportunities": [
            {
                "contract_id": 2,
                "asset": asset,
                "side": "long",
                "funding_daily": -0.006,
                "funding_daily_pct": -0.60,
                "price": 3000.0,
                "min_margin_2x": 2.5,
                "signal_source": "funding",
            }
        ],
    }


def _researches(asset: str = "ETH") -> dict:
    return {
        asset: walt_bot.Research(
            ticker=asset,
            days_to_earnings=None,
            news_sentiment="bullish",
            narrative="sentimen positif",
            confidence=0.80,
            fetched_at="2026-12-03T06:00:00+00:00",
            final_score=0.75,
            consensus="STRONG_CONSENSUS",
            overall_consensus_level="STRONG_CONSENSUS",
            vendor_alignment="ALIGNED",
        )
    }


def test_skip_reason_appears_with_markdown_v1_escaping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    executions = [
        {
            "asset": "ETH",
            "verdict": "SKIP",
            "reason": "gerbang_ekonomi *Engine 2* gagal (`net_edge` < [min])",
        }
    ]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    assert "⚠️ [SKIP]" in msg
    assert "ℹ️ Alasan SKIP: gerbang\\_ekonomi \\*Engine 2\\* gagal (\\`net\\_edge\\` < \\[min])" in msg
    # Pastikan tidak memakai escape MarkdownV2 `\\]` yang invalid di Markdown v1
    assert "\\]" not in msg


@pytest.mark.parametrize("verdict", ["FAILED", "ERROR"])
def test_failed_and_error_reason_appear(monkeypatch: pytest.MonkeyPatch, verdict: str) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    executions = [{"asset": "ETH", "verdict": verdict, "reason": "HTTP_502 timeout"}]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    assert f"⚠️ [{verdict}]" in msg
    assert f"ℹ️ Alasan {verdict}: HTTP\\_502 timeout" in msg


def test_empty_or_none_reason_shows_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    for reason_val in ("", "   ", None):
        executions = [{"asset": "ETH", "verdict": "SKIP", "reason": reason_val}]
        msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
        assert "ℹ️ Alasan SKIP: (tidak tercatat)" in msg


def test_long_reason_is_truncated_around_200_chars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    long_reason = "Margin tidak cukup karena alasan " + ("x" * 260)
    executions = [{"asset": "ETH", "verdict": "SKIP", "reason": long_reason}]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    reason_line = next(ln for ln in msg.splitlines() if "ℹ️ Alasan SKIP:" in ln)
    payload = reason_line.split("ℹ️ Alasan SKIP: ", 1)[1]
    assert payload.endswith("...")
    assert len(payload) <= 200


def test_sensitive_data_in_reason_is_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    fake_hook = "https://script.google.com/macros/s/" + "FakeDeployId12345678901234/exec"
    fake_sk = "sk-" + "dummyKeySecret1234567890"
    fake_bearer = "Bearer " + "eyJhbGciOiJIUzI1NiJ9.payload.sig"
    executions = [
        {
            "asset": "ETH",
            "verdict": "ERROR",
            "reason": f"gagal POST {fake_hook} auth {fake_sk} hdr {fake_bearer}",
        }
    ]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    assert "[REDACTED]" in msg
    assert "FakeDeployId" not in msg
    assert "dummyKeySecret" not in msg
    assert "eyJhbGci" not in msg


def test_skip_active_position_keeps_legacy_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    executions = [{"asset": "ETH", "verdict": "SKIP", "reason": "posisi sudah terbuka"}]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    assert "⏭️ [SKIP - AKTIF]" in msg
    assert "ℹ️ _Posisi untuk kontrak ini sudah terbuka di akun._" in msg
    assert "Alasan SKIP:" not in msg


def test_executed_verdict_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walt_bot, "decide_go_nogo", lambda opp, res: ("GO", "ok", 1.0))
    executions = [
        {
            "asset": "ETH",
            "verdict": "EXECUTED",
            "side": "long",
            "margin": 2.5,
            "price": 3000.0,
            "tp": 3075.0,
            "sl": 2955.0,
            "order_id": "ord-1234567890",
        }
    ]
    msg = walt_bot.format_summary_telegram(_base_summary(), _researches(), executions=executions)
    assert "✅ [EXECUTED]" in msg
    assert "⚡ Order: Margin `$2.50` (lev 2x) | Order: `ord-1234...`" in msg
    assert "🎯 TP: `$3075.0000` | 🛡️ SL: `$2955.0000`" in msg
    assert "Alasan" not in msg
