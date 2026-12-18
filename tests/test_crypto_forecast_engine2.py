"""Unit tests untuk aktivasi Engine 2 Crypto (`V5_4H_REJ_COMFORT` + `V4_1H_EXTREME_FADE`)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

import llm_research
import price_forecast
import walt_bot
from walt_bot import Opportunity, Position, evaluate_and_apply_position_risk


def _make_mock_client() -> MagicMock:
    client = MagicMock()
    client.preview_order.side_effect = lambda *a, **kw: {
        "ok": True, "confirmationToken": "tok_open",
        "action": {"request": {"autoClose": {"stopLoss": {"priceQuote": str(kw["sl"])}}}},
    }
    client.preview_auto_close.return_value = {"ok": True, "confirmationToken": "tok_ac"}
    client.preview_close.return_value = {"ok": True, "confirmationToken": "tok_close"}
    client.execute.return_value = {"ok": True, "order": {"order_id": "ord_e2_1"}}
    return client


def _healthy_research(asset: str) -> llm_research.Research:
    return llm_research.Research(
        ticker=asset,
        days_to_earnings=None,
        news_sentiment="neutral",
        narrative="No significant directional catalyst identified.",
        confidence=0.70,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        consensus="STRONG",
        overall_consensus_level="STRONG",
        vendor_alignment="aligned",
        final_score=0.05,
    )


def _flat_candles(n: int = 120, base: float = 100.0) -> list[dict]:
    out = []
    px = base
    for i in range(n):
        step = 0.003 if i % 2 == 0 else -0.0028
        o = px
        c = o * (1.0 + step)
        out.append({
            "t": 1763500000000 + i * 3_600_000,
            "o": o,
            "h": max(o, c) * 1.003,
            "l": min(o, c) * 0.997,
            "c": c,
            "v": 2000.0,
        })
        px = c
    return out


# ---------------------------------------------------------------------------
# 1. Deteksi Sinyal Engine 2 (`V4_1H_EXTREME_FADE` & `V5_4H_REJ_COMFORT`)
# ---------------------------------------------------------------------------


def test_evaluate_crypto_live_fade_signal_v4_1h_and_v5_4h(monkeypatch):
    c4 = _flat_candles(160, base=100.0)
    c1 = _flat_candles(160, base=100.0)
    # Buat lonjakan ekstrem pada 8 bar terakhir c1 -> memicu V4_1H_EXTREME_FADE SHORT
    px = c1[-9]["c"]
    for j in range(len(c1) - 8, len(c1)):
        o = px
        c = o * 1.014
        c1[j] = {"t": c1[j]["t"], "o": o, "h": c * 1.002, "l": o * 0.999, "c": c, "v": 4000.0}
        px = c

    sig_v4 = price_forecast.evaluate_crypto_live_fade_signal(
        "SOL", c4, c1, funding_daily=0.0005  # funding rendah (< 0.50%/hari)
    )
    assert sig_v4 is not None
    assert sig_v4["setup"] == "V4_1H_EXTREME_FADE"
    assert sig_v4["side"] == "short"
    assert sig_v4["max_hold_hours"] == 24.0
    assert 0.015 <= sig_v4["sl_pct"] <= price_forecast.FORECAST_SL_CAP_PCT
    assert sig_v4["expected_net_edge_pct"] > 0.0

    # Uji V5_4H_REJ_COMFORT SHORT dengan stub struktur magnet Rejected (RSI >= 50)
    c4_up = _flat_candles(160, base=100.0)
    c4_up[-1]["c"] = c4_up[-2]["c"] * 1.006
    c4_up[-1]["h"] = c4_up[-1]["c"] * 1.002
    monkeypatch.setattr(
        price_forecast,
        "_extract_gravity_fade_state",
        lambda candles: (float(candles[-1]["c"]) * 0.96, True, False, [float(candles[-1]["c"]) * 1.002], []),
    )
    sig_v5 = price_forecast.evaluate_crypto_live_fade_signal(
        "ETH", c4_up, candles_1h=None, funding_daily=-0.0010  # adverse funding 0.10%/hari <= 0.30%/hari
    )
    assert sig_v5 is not None
    assert sig_v5["setup"] == "V5_4H_REJ_COMFORT"
    assert sig_v5["side"] == "short"
    assert sig_v5["max_hold_hours"] == 72.0
    assert 0.015 <= sig_v5["sl_pct"] <= price_forecast.FORECAST_SL_CAP_PCT

    # Tolak bila adverse funding melampaui 0.30%/hari
    sig_adverse = price_forecast.evaluate_crypto_live_fade_signal(
        "ETH", c4_up, candles_1h=None, funding_daily=-0.0040
    )
    assert sig_adverse is None


def test_scan_crypto_price_opportunities_filters_volume_and_excluded(monkeypatch):
    monkeypatch.setattr(
        price_forecast,
        "evaluate_crypto_live_fade_signal",
        lambda asset, c4, c1, **kw: {
            "asset": asset,
            "side": "long",
            "setup": "V5_4H_REJ_COMFORT",
            "sl_pct": 0.030,
            "tp_pct": 0.030,
            "max_hold_hours": 72.0,
            "expected_net_edge_pct": 0.0025 if asset == "SOL" else 0.0020,
            "reason": f"fade {asset}",
        },
    )
    contracts = [
        {"contract_id": 1, "base_asset": "BTC", "volume_24h_usd": "50000000", "funding_rate_hourly": "0.00002", "max_leverage": 2, "min_size_base": "0.001", "price_slippage": "0.0005"},
        {"contract_id": 2, "base_asset": "SOL", "volume_24h_usd": "20000000", "funding_rate_hourly": "0.00003", "max_leverage": 2, "min_size_base": "0.01", "price_slippage": "0.0005"},
        {"contract_id": 3, "base_asset": "AAVE", "volume_24h_usd": "250000", "funding_rate_hourly": "0.00001", "max_leverage": 2, "min_size_base": "0.01", "price_slippage": "0.0005"},
    ]
    res = price_forecast.scan_crypto_price_opportunities(
        contracts,
        allowed_assets={"BTC", "SOL", "AAVE"},
        exclude_assets={"BTC"},
        min_vol_24h=1_000_000.0,
        fetcher=lambda asset, interval, limit: ([], "stub"),
    )
    assert [x["asset"] for x in res] == ["SOL"]


# ---------------------------------------------------------------------------
# 2. Integrasi market_execute(ALLOWED_CRYPTO): Eksekusi Saat Funding < 0.50%
# ---------------------------------------------------------------------------


def test_crypto_execute_opens_engine2_trade_and_saves_meta(monkeypatch):
    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "on")
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "check_daily_circuit_breaker", lambda *a, **kw: (False, "OK"))
    monkeypatch.setattr(walt_bot, "check_cold_state_entry_gate", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "_is_asset_in_cooldown", lambda *a, **kw: (False, 0.0))
    monkeypatch.setattr(walt_bot, "check_entry_frequency_limits", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "record_entry_execution", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "crypto_research_set", lambda *a, **kw: {"SOL"})

    import sheet_logger
    monkeypatch.setattr(sheet_logger, "fetch_latest_research_from_sheet", lambda **kw: {"SOL": _healthy_research("SOL")})
    monkeypatch.setattr(sheet_logger, "log_execution", lambda *a, **kw: {"executions_count": 1})

    import price_forecast as pf_mod
    monkeypatch.setattr(
        pf_mod,
        "scan_crypto_price_opportunities",
        lambda contracts, **kw: [
            {
                "contract_id": 22,
                "asset": "SOL",
                "side": "short",
                "setup": "V5_4H_REJ_COMFORT",
                "sl_pct": 0.032,
                "tp_pct": 0.032,
                "max_hold_hours": 72.0,
                "expected_net_edge_pct": 0.0022,
                "funding_daily": 0.0008,  # Hanya 0.08%/hari (< 0.50%/hari Engine 1)
                "volume_24h": 30_000_000.0,
                "max_leverage": 2,
                "min_size_base": 0.01,
                "price_slippage": 0.0005,
                "reason": "V5 4h Fade SHORT",
            }
        ],
    )

    client = _make_mock_client()
    client.balance.return_value = {"accounts": [{"balance_available": "25.0", "currency": "USDC"}]}
    client.list_positions.return_value = {"positions": []}
    client.latest_rate.return_value = {"rate": "150.0"}
    client.list_contracts.return_value = {
        "contracts": [
            {
                "contract_id": 22,
                "base_asset": "SOL",
                "volume_24h_usd": "30000000",
                "funding_rate_hourly": "0.0000333",
                "max_leverage": 2,
                "min_size_base": "0.01",
                "price_slippage": "0.0005",
            }
        ]
    }

    res = walt_bot.crypto_execute(client, dry_run=False)
    execs = [e for e in res["executions"] if e["asset"] == "SOL" and e["verdict"] == "EXECUTED"]
    assert len(execs) == 1
    assert execs[0]["side"] == "short"
    # SL/TP memakai rencana ATR Engine 2 (3.2%), BUKAN SL 1.5% Engine 1
    assert execs[0]["sl"] == pytest.approx(round(150.0 * 1.032, 4))
    assert execs[0]["tp"] == pytest.approx(round(150.0 * 0.968, 4))
    # Metadata tersimpan di logs/market_regime.json (isolated via conftest)
    meta = walt_bot._load_forecast_position_meta()
    assert "22" in meta
    assert meta["22"]["setup"] == "V5_4H_REJ_COMFORT"
    assert meta["22"]["max_hold_hours"] == 72.0


@pytest.mark.parametrize("research", [None, llm_research.Research(
    ticker="SOL", days_to_earnings=None, news_sentiment="unknown", narrative="",
    confidence=0.0, fetched_at="", consensus="NO_DATA",
)])
def test_engine2_crypto_tidak_diblokir_by_riset_hilang(research):
    # P1-5 (keputusan pemilik 2026-12-18): riset hilang HANYA memblokir saham (E3);
    # crypto/komoditas TIDAK diblokir — Engine 2 crypto lolos dengan sinyal murni/degradasi.
    opp = Opportunity(
        contract_id=22, base_asset="SOL", funding_daily=0.0008,
        volume_24h=30_000_000.0, max_leverage=2, side="short",
        signal_source="price_forecast", forecast_setup="V5_4H_REJ_COMFORT",
    )
    verdict, reason, multiplier = walt_bot.decide_go_nogo(opp, research)
    # P1-5: poinnya TIDAK diblokir saat riset hilang (bukan SKIP). Riset None -> GO murni;
    # objek riset rusak (unknown/NO_DATA, vendor default split) -> HALF proteksi — masih
    # tetap tidak memblokir entry crypto.
    assert verdict in ("GO", "HALF"), reason
    assert multiplier > 0.0


def test_crypto_execute_respects_kill_switch_off(monkeypatch):
    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "off")
    import price_forecast as pf_mod

    called = []
    monkeypatch.setattr(pf_mod, "scan_crypto_price_opportunities", lambda *a, **kw: called.append(True) or [])
    monkeypatch.setattr(walt_bot, "_should_run_gear0_cycle", lambda *a, **kw: (False, 10.0))

    client = _make_mock_client()
    client.balance.return_value = {"accounts": [{"balance_available": "25.0", "currency": "USDC"}]}
    client.list_contracts.return_value = {"contracts": []}
    walt_bot.crypto_execute(client, dry_run=False)
    assert called == []


# ---------------------------------------------------------------------------
# 3. Monitor Risiko Engine 2: ATR SL, Adverse Funding 0.30%, & Time-Stop
# ---------------------------------------------------------------------------


def test_risk_monitor_engine2_respects_atr_sl_adverse_funding_and_time_stop(monkeypatch):
    monkeypatch.setattr(walt_bot, "_record_position_close", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "_set_asset_cooldown", lambda *a, **kw: None)

    now_dt = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    recent_open = (now_dt - timedelta(hours=10)).isoformat()
    expired_open = (now_dt - timedelta(hours=73)).isoformat()

    # 1. Rugi -2.0% masih dalam SL ATR 4.0%, funding merugikan kecil 0.15%/hari (< 0.30%) -> TIDAK TUTUP
    c1 = _make_mock_client()
    p1 = Position(
        contract_id=91,
        base_asset="SOL",
        side="long",
        leverage=2,
        margin=3.0,
        entry_price=100.0,
        current_price=98.0,
        tp=104.0,
        sl=96.0,
        funding_paid=0.0,
        liquidation_price=50.0,
        opened_at=recent_open,
        signal_source="price_forecast",
        planned_sl_pct=0.040,
        planned_tp_pct=0.040,
        max_hold_hours=72.0,
    )
    res1 = evaluate_and_apply_position_risk(c1, p1, current_funding_daily=0.0015, now_utc=now_dt)
    assert res1 is None
    c1.preview_close.assert_not_called()

    # 2. Funding berbalik besar 0.35%/hari (>= 0.30%) -> TUTUP Engine 2 Adverse Funding
    c2 = _make_mock_client()
    res2 = evaluate_and_apply_position_risk(c2, p1, current_funding_daily=0.0035, now_utc=now_dt)
    assert res2 is not None and res2["action"] == "CLOSE"
    assert "Engine 2 Adverse Funding" in res2["detail"]

    # 3. Umur 73h >= 72h dengan profit datar (+0.20% < +0.80%) -> TUTUP Engine 2 Time-Stop
    c3 = _make_mock_client()
    p3 = Position(
        contract_id=91,
        base_asset="SOL",
        side="long",
        leverage=2,
        margin=3.0,
        entry_price=100.0,
        current_price=100.2,
        tp=104.0,
        sl=96.0,
        funding_paid=0.0,
        liquidation_price=50.0,
        opened_at=expired_open,
        signal_source="price_forecast",
        planned_sl_pct=0.040,
        planned_tp_pct=0.040,
        max_hold_hours=72.0,
    )
    res3 = evaluate_and_apply_position_risk(c3, p3, current_funding_daily=0.0, now_utc=now_dt)
    assert res3 is not None and res3["action"] == "CLOSE"
    assert "Time-Stop" in res3["detail"]

    # 4. Umur 73h TETAPI profit sudah +2.30% (>= 0.55 * 4.0% = +2.20%) -> TIDAK time-stop, Trailing L4 kunci +0.80%
    c4 = _make_mock_client()
    p4 = Position(
        contract_id=91,
        base_asset="SOL",
        side="long",
        leverage=2,
        margin=3.0,
        entry_price=100.0,
        current_price=102.30,
        tp=104.0,
        sl=96.0,
        funding_paid=0.0,
        liquidation_price=50.0,
        opened_at=expired_open,
        signal_source="price_forecast",
        planned_sl_pct=0.040,
        planned_tp_pct=0.040,
        max_hold_hours=72.0,
    )
    res4 = evaluate_and_apply_position_risk(c4, p4, current_funding_daily=0.0, now_utc=now_dt)
    assert res4 is not None and res4["action"] == "UPDATE_AUTO_CLOSE"
    assert res4["sl"] == pytest.approx(100.80)


# ---------------------------------------------------------------------------
# 4. Integrasi daily_scan, sheet_logger.log_scan_to_csv, & scan_with_research
# ---------------------------------------------------------------------------


def test_daily_scan_includes_engine2_crypto_and_respects_toggle(monkeypatch):
    import sheet_logger

    monkeypatch.setattr(sheet_logger, "get_closed_funding_current_month", lambda **kw: 0.0)
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(
        price_forecast,
        "scan_crypto_price_opportunities",
        lambda contracts, **kw: [
            {
                "contract_id": 55,
                "asset": "SOL",
                "side": "short",
                "setup": "V5_4H_REJ_COMFORT",
                "sl_pct": 0.032,
                "tp_pct": 0.032,
                "max_hold_hours": 72.0,
                "expected_net_edge_pct": 0.0022,
                "funding_daily": 0.0008,
                "volume_24h": 30_000_000.0,
                "max_leverage": 2,
                "min_size_base": 0.01,
                "price_slippage": 0.0005,
                "reason": "V5 4h Fade SHORT",
            }
        ],
    )

    client = _make_mock_client()
    client.readiness.return_value = {"ok": True}
    client.balance.return_value = {"accounts": [{"balance_available": "25.0", "currency": "USDC"}]}
    client.list_positions.return_value = {"positions": []}
    client.latest_rate.return_value = {"rate": "150.0"}
    client.list_contracts.return_value = {
        "contracts": [
            {
                "contract_id": 55,
                "base_asset": "SOL",
                "volume_24h_usd": "30000000",
                "funding_rate_hourly": "0.0000333",
                "max_leverage": 2,
                "min_size_base": "0.01",
                "price_slippage": "0.0005",
            }
        ]
    }

    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "on")
    summary_on = walt_bot.daily_scan(client)
    fc_items = [o for o in summary_on["top_opportunities"] if o.get("signal_source") == "price_forecast"]
    assert len(fc_items) == 1
    assert fc_items[0]["asset"] == "SOL"
    assert fc_items[0]["forecast_setup"] == "V5_4H_REJ_COMFORT"
    assert fc_items[0]["expected_net_edge_pct"] == pytest.approx(0.0022)

    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "off")
    summary_off = walt_bot.daily_scan(client)
    assert all(o.get("signal_source") != "price_forecast" for o in summary_off["top_opportunities"])


def test_sheet_logger_log_scan_to_csv_engine2_row_has_30_cols_and_go(monkeypatch, tmp_path):
    import sheet_logger

    monkeypatch.setattr(sheet_logger, "gravity_diagnostics", lambda asset: {k: "" for k in sheet_logger.MG_COLUMNS})
    summary = {
        "ts": "2026-11-23T12:00:00+00:00",
        "balance": [{"balance_available": "25.0"}],
        "positions_count": 0,
        "top_opportunities": [
            {
                "contract_id": 55,
                "asset": "SOL",
                "side": "short",
                "funding_daily_pct": 0.08,
                "price": 150.0,
                "signal_source": "price_forecast",
                "forecast_setup": "V5_4H_REJ_COMFORT",
                "expected_net_edge_pct": 0.0022,
                "forecast_reason": "V5 4h Fade SHORT",
                "planned_sl_pct": 0.032,
                "planned_tp_pct": 0.032,
                "max_hold_hours": 72.0,
            }
        ],
    }
    res_obj = llm_research.Research(
        ticker="SOL",
        days_to_earnings=None,
        news_sentiment="neutral",
        narrative="Netral",
        confidence=0.70,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        consensus="STRONG",
        overall_consensus_level="STRONG",
        vendor_alignment="aligned",
        final_score=0.05,
    )
    rows = sheet_logger.log_scan_to_csv(
        summary, {"SOL": res_obj}, filepath=str(tmp_path / "scan_history.csv")
    )
    assert len(rows) == 1
    assert len(rows[0]) == len(sheet_logger.DAILY_SCANS_HEADERS) == 30
    verdict_idx = sheet_logger.DAILY_SCANS_HEADERS.index("verdict")
    reason_idx = sheet_logger.DAILY_SCANS_HEADERS.index("reason")
    assert rows[0][verdict_idx] == "GO"
    assert "V5_4H_REJ_COMFORT" in rows[0][reason_idx]


def test_scan_with_research_executes_and_logs_engine2_to_daily_scans(monkeypatch):
    import sheet_logger

    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "on")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dummy_key")
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "check_daily_circuit_breaker", lambda *a, **kw: (False, "OK"))
    monkeypatch.setattr(walt_bot, "check_cold_state_entry_gate", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "_is_asset_in_cooldown", lambda *a, **kw: (False, 0.0))
    monkeypatch.setattr(walt_bot, "check_entry_frequency_limits", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "record_entry_execution", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(sheet_logger, "get_closed_funding_current_month", lambda **kw: 0.0)

    logged_scan_summaries = []
    monkeypatch.setattr(
        sheet_logger,
        "log_scan",
        lambda summary, researches: logged_scan_summaries.append(summary) or {"rows_count": len(summary.get("top_opportunities", []))},
    )
    monkeypatch.setattr(sheet_logger, "log_pnl_tracker", lambda summary: {"ok": True})
    monkeypatch.setattr(sheet_logger, "log_execution", lambda execs: {"executions_count": len(execs)})

    monkeypatch.setattr(
        walt_bot,
        "research_stock",
        lambda asset, **kw: llm_research.Research(
            ticker=asset,
            days_to_earnings=None,
            news_sentiment="neutral",
            narrative="Netral",
            confidence=0.70,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            consensus="STRONG",
            overall_consensus_level="STRONG",
            vendor_alignment="aligned",
            final_score=0.05,
        ),
    )
    monkeypatch.setattr(
        price_forecast,
        "scan_crypto_price_opportunities",
        lambda contracts, **kw: [
            {
                "contract_id": 55,
                "asset": "SOL",
                "side": "short",
                "setup": "V5_4H_REJ_COMFORT",
                "sl_pct": 0.032,
                "tp_pct": 0.032,
                "max_hold_hours": 72.0,
                "expected_net_edge_pct": 0.0022,
                "funding_daily": 0.0008,
                "volume_24h": 30_000_000.0,
                "max_leverage": 2,
                "min_size_base": 0.01,
                "price_slippage": 0.0005,
                "reason": "V5 4h Fade SHORT",
            }
        ],
    )

    client = _make_mock_client()
    client.readiness.return_value = {"ok": True}
    client.balance.return_value = {"accounts": [{"balance_available": "25.0", "currency": "USDC"}]}
    client.list_positions.return_value = {"positions": []}
    client.latest_rate.return_value = {"rate": "150.0"}
    client.list_contracts.return_value = {
        "contracts": [
            {
                "contract_id": 55,
                "base_asset": "SOL",
                "volume_24h_usd": "30000000",
                "funding_rate_hourly": "0.0000333",
                "max_leverage": 2,
                "min_size_base": "0.01",
                "price_slippage": "0.0005",
            }
        ]
    }

    res = walt_bot.scan_with_research(client, auto_execute=True, dry_run=False)
    execs = [e for e in res["executions"] if e["asset"] == "SOL" and e["verdict"] == "EXECUTED"]
    assert len(execs) == 1
    assert "V5_4H_REJ_COMFORT" in execs[0]["reason"]
    meta = walt_bot._load_forecast_position_meta()
    assert "55" in meta and meta["55"]["setup"] == "V5_4H_REJ_COMFORT"
    assert len(logged_scan_summaries) == 1
    assert any(
        o["asset"] == "SOL" and o.get("signal_source") == "price_forecast"
        for o in logged_scan_summaries[0]["top_opportunities"]
    )


# ---------------------------------------------------------------------------
# 5. Perluasan Universe Crypto Engine 2 (`CRYPTO_FORECAST_UNIVERSE=all`)
# ---------------------------------------------------------------------------


def test_scan_crypto_price_opportunities_all_mode_filters_non_crypto_and_caps_signals(monkeypatch):
    def fake_eval(asset, c4, c1, **kw):
        edge_map = {"DOGE": 0.0040, "HYPE": 0.0032, "PEPE": 0.0025, "APT": 0.0020}
        return {
            "asset": asset,
            "side": "long",
            "setup": "V5_4H_REJ_COMFORT",
            "sl_pct": 0.030,
            "tp_pct": 0.030,
            "max_hold_hours": 72.0,
            "expected_net_edge_pct": edge_map.get(asset, 0.0018),
            "reason": f"fade {asset}",
        }

    monkeypatch.setattr(price_forecast, "evaluate_crypto_live_fade_signal", fake_eval)
    contracts = [
        {"contract_id": 1, "base_asset": "NVDA", "volume_24h_usd": "90000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 2, "base_asset": "MSFT", "volume_24h_usd": "80000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 3, "base_asset": "XAU", "volume_24h_usd": "70000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 4, "base_asset": "USDC", "volume_24h_usd": "70000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 5, "base_asset": "EUR", "volume_24h_usd": "70000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 6, "base_asset": "CUSTOM_EQ", "category": "stock", "volume_24h_usd": "70000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 7, "base_asset": "LOWVOL", "volume_24h_usd": "300000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 8, "base_asset": "DOGE", "volume_24h_usd": "45000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 9, "base_asset": "HYPE", "volume_24h_usd": "35000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 10, "base_asset": "PEPE", "volume_24h_usd": "25000000", "funding_rate_hourly": "0.00001"},
        {"contract_id": 11, "base_asset": "APT", "volume_24h_usd": "15000000", "funding_rate_hourly": "0.00001"},
    ]
    res = price_forecast.scan_crypto_price_opportunities(
        contracts,
        allowed_assets=None,
        min_vol_24h=1_000_000.0,
        max_signals=2,
        fetcher=lambda asset, interval, limit: ([], "stub"),
    )
    assert [x["asset"] for x in res] == ["DOGE", "HYPE"]


def test_decide_go_nogo_allows_non_whitelist_crypto_only_on_engine2():
    res_neutral = llm_research.Research(
        ticker="DOGE",
        days_to_earnings=None,
        news_sentiment="neutral",
        narrative="Netral",
        confidence=0.70,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        consensus="STRONG",
        overall_consensus_level="STRONG",
        vendor_alignment="aligned",
        final_score=0.05,
    )
    opp_e1 = Opportunity(
        contract_id=8, base_asset="DOGE", funding_daily=0.0080, volume_24h=20_000_000.0,
        max_leverage=2, side="short", signal_source="funding",
    )
    v1, _, _ = walt_bot.decide_go_nogo(opp_e1, res_neutral)
    assert v1 == "SKIP"

    # K1 (keputusan pemilik 2026-12-18): memecoin di-blacklist PERMANEN di SEMUA jalur
    # Engine — termasuk Engine 2 mode `all` yang sebelumnya lolos. DOGE kini SKIP di
    # kedua Engine; gunakan HYPE (non-whitelist, non-memecoin) untuk membuktikan Engine 2
    # tetap boleh ke aset non-whitelist.
    opp_e2 = Opportunity(
        contract_id=8, base_asset="DOGE", funding_daily=0.0005, volume_24h=20_000_000.0,
        max_leverage=2, side="short", signal_source="price_forecast", forecast_setup="V5_4H_REJ_COMFORT",
    )
    v2, reas2, _ = walt_bot.decide_go_nogo(opp_e2, res_neutral)
    assert v2 == "SKIP"
    assert "blacklist memecoin" in reas2

    opp_nonmeme = Opportunity(
        contract_id=9, base_asset="HYPE", funding_daily=0.0005, volume_24h=35_000_000.0,
        max_leverage=2, side="short", signal_source="price_forecast", forecast_setup="V5_4H_REJ_COMFORT",
    )
    v2b, _, _ = walt_bot.decide_go_nogo(opp_nonmeme, res_neutral)
    assert v2b == "GO"

    # Engine 2B Saham AS (LONG & SHORT) dan Engine 2 Komoditas (LONG & SHORT) kini aktif saat riset netral
    opp_stock_e2 = Opportunity(
        contract_id=1, base_asset="NVDA", funding_daily=0.0005, volume_24h=50_000_000.0,
        max_leverage=2, side="short", signal_source="price_forecast", forecast_setup="S1_1H_SHORT_FADE",
    )
    v3, _, _ = walt_bot.decide_go_nogo(opp_stock_e2, res_neutral)
    assert v3 == "GO"

    opp_comm_e2 = Opportunity(
        contract_id=3, base_asset="XAU", funding_daily=0.0005, volume_24h=50_000_000.0,
        max_leverage=2, side="short", signal_source="price_forecast", forecast_setup="C1_1H_SHORT_FADE",
    )
    v4, _, _ = walt_bot.decide_go_nogo(opp_comm_e2, res_neutral)
    assert v4 == "GO"


def test_crypto_execute_and_daily_scan_support_all_vs_tier1_universe(monkeypatch, tmp_path):
    import sheet_logger

    monkeypatch.setenv("CRYPTO_FORECAST_ENGINE", "on")
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda *a, **kw: True)
    monkeypatch.setattr(walt_bot, "check_daily_circuit_breaker", lambda *a, **kw: (False, "OK"))
    monkeypatch.setattr(walt_bot, "check_cold_state_entry_gate", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "_is_asset_in_cooldown", lambda *a, **kw: (False, 0.0))
    monkeypatch.setattr(walt_bot, "check_entry_frequency_limits", lambda *a, **kw: (True, "OK"))
    monkeypatch.setattr(walt_bot, "record_entry_execution", lambda *a, **kw: None)
    monkeypatch.setattr(walt_bot, "send_telegram", lambda *a, **kw: True)
    monkeypatch.setattr(sheet_logger, "get_closed_funding_current_month", lambda **kw: 0.0)
    monkeypatch.setattr(sheet_logger, "fetch_latest_research_from_sheet", lambda **kw: {"HYPE": _healthy_research("HYPE")})
    monkeypatch.setattr(sheet_logger, "log_execution", lambda *a, **kw: {"executions_count": 1})
    monkeypatch.setattr(sheet_logger, "gravity_diagnostics", lambda asset: {k: "" for k in sheet_logger.MG_COLUMNS})

    def fake_scan(contracts, **kw):
        allowed = kw.get("allowed_assets")
        if allowed is not None and "HYPE" not in allowed:
            return []
        return [
            {
                "contract_id": 77,
                "asset": "HYPE",
                "side": "short",
                "setup": "V4_1H_EXTREME_FADE",
                "sl_pct": 0.035,
                "tp_pct": 0.042,
                "max_hold_hours": 24.0,
                "expected_net_edge_pct": 0.0050,
                "funding_daily": 0.0004,
                "volume_24h": 40_000_000.0,
                "max_leverage": 2,
                "min_size_base": 0.1,
                "price_slippage": 0.0005,
                "reason": "V4 1h Fade SHORT HYPE",
            }
        ]

    monkeypatch.setattr(price_forecast, "scan_crypto_price_opportunities", fake_scan)

    client = _make_mock_client()
    client.readiness.return_value = {"ok": True}
    client.balance.return_value = {"accounts": [{"balance_available": "25.0", "currency": "USDC"}]}
    client.list_positions.return_value = {"positions": []}
    client.latest_rate.return_value = {"rate": "25.0"}
    client.list_contracts.return_value = {
        "contracts": [
            {
                "contract_id": 77,
                "base_asset": "HYPE",
                "volume_24h_usd": "40000000",
                "funding_rate_hourly": "0.0000167",
                "max_leverage": 2,
                "min_size_base": "0.1",
                "price_slippage": "0.0005",
            }
        ]
    }

    monkeypatch.setenv("CRYPTO_FORECAST_UNIVERSE", "tier1")
    scan_t1 = walt_bot.daily_scan(client)
    assert all(o["asset"] != "HYPE" for o in scan_t1["top_opportunities"])

    monkeypatch.setenv("CRYPTO_FORECAST_UNIVERSE", "all")
    scan_all = walt_bot.daily_scan(client)
    assert any(o["asset"] == "HYPE" and o.get("signal_source") == "price_forecast" for o in scan_all["top_opportunities"])
    csv_rows = sheet_logger.log_scan_to_csv(scan_all, {}, filepath=str(tmp_path / "scan_all.csv"))
    assert len(csv_rows) == 1 and len(csv_rows[0]) == 30

    exec_res = walt_bot.crypto_execute(client, dry_run=False)
    hype_execs = [e for e in exec_res["executions"] if e["asset"] == "HYPE" and e["verdict"] == "EXECUTED"]
    assert len(hype_execs) == 1
    meta = walt_bot._load_forecast_position_meta()
    assert "77" in meta and meta["77"]["setup"] == "V4_1H_EXTREME_FADE"


def test_fetch_crypto_candles_never_calls_yahoo_and_supports_meme_alias(monkeypatch):
    import market_chart

    yahoo_calls = []
    hl_calls = []
    bn_calls = []

    monkeypatch.setattr(market_chart, "_fetch_yahoo_candles", lambda *a, **kw: yahoo_calls.append(a) or [])

    def fake_hl(sym, interval="1h", limit=48):
        hl_calls.append(sym)
        if sym == "kPEPE":
            return [{"t": 1, "o": 1.0, "h": 1.1, "l": 0.9, "c": 1.0, "v": 100.0}]
        return []

    monkeypatch.setattr(market_chart, "_fetch_hyperliquid_candles", fake_hl)
    monkeypatch.setattr(
        market_chart,
        "_fetch_binance_candles",
        lambda sym, interval="1h", limit=48: bn_calls.append(sym) or [],
    )

    candles, src = market_chart.fetch_crypto_candles("1000PEPE", interval="1h", limit=48)
    assert src == "Hyperliquid" and len(candles) == 1
    assert hl_calls == ["1000PEPE", "kPEPE"]
    assert yahoo_calls == []
    assert bn_calls == []


def test_mon_in_crypto_universe_and_v6_gravity_vol_dip(monkeypatch):
    import market_chart

    assert "MON" in walt_bot.ALLOWED_CRYPTO
    assert "MON" in market_chart.CRYPTO_ASSETS
    assert "MON" in price_forecast.CRYPTO_SYMBOLS
    assert price_forecast.infer_asset_class("MON") == "crypto"

    def _dip_candles(n: int = 160, vol_tail: float = 7000.0) -> list[dict]:
        rows = []
        px = 100.0
        for i in range(n):
            step = 0.012 if i % 2 == 0 else -0.0115
            o = px
            c = o * (1.0 + step)
            rows.append({
                "t": 1763500000000 + i * 3_600_000,
                "o": o,
                "h": max(o, c) * 1.006,
                "l": min(o, c) * 0.994,
                "c": c,
                "v": 2000.0,
            })
            px = c
        # Turunkan perlahan 10 bar terakhir (~ -6%, high-volume dip, RSI ~28-32, z sekitar -1.3)
        factors = [0.992, 0.993, 1.002, 0.991, 0.993, 1.001, 0.991, 0.992, 0.991, 0.992]
        for k, factor in zip(range(n - 10, n), factors):
            o = rows[k - 1]["c"]
            c = o * factor
            rows[k] = {
                "t": rows[k]["t"],
                "o": o,
                "h": max(o, c) * 1.002,
                "l": min(o, c) * 0.998,
                "c": c,
                "v": vol_tail,
            }
        return rows

    c4 = _dip_candles(160, vol_tail=7000.0)
    c1 = _dip_candles(160, vol_tail=7000.0)

    monkeypatch.setattr(
        price_forecast,
        "_extract_gravity_fade_state",
        lambda candles: (float(candles[-1]["c"]) * 1.15, False, False, [], []),
    )
    monkeypatch.setattr(price_forecast, "_gravity_bull_pressure", lambda candles: 85.0)

    sig = price_forecast.evaluate_crypto_live_fade_signal(
        "MON", c4, c1, funding_daily=-0.000365
    )
    assert sig is not None
    assert sig["setup"] == "V6_GRAVITY_VOL_DIP"
    assert sig["side"] == "long"
    assert sig["max_hold_hours"] == 48.0
    assert sig["expected_net_edge_pct"] > 0.0

    # Ditolak jika gravity < 75
    monkeypatch.setattr(price_forecast, "_gravity_bull_pressure", lambda candles: 60.0)
    assert price_forecast.evaluate_crypto_live_fade_signal("MON", c4, c1, funding_daily=-0.000365) is None

    # Ditolak jika tidak ada volume surge (< 1.5x)
    monkeypatch.setattr(price_forecast, "_gravity_bull_pressure", lambda candles: 85.0)
    c4_low = _dip_candles(160, vol_tail=2000.0)
    c1_low = _dip_candles(160, vol_tail=2000.0)
    assert price_forecast.evaluate_crypto_live_fade_signal("MON", c4_low, c1_low, funding_daily=-0.000365) is None
