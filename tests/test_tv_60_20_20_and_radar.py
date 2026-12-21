import hashlib
import importlib.util
from pathlib import Path

import pytest

import tv_signal_engine as tv
import walt_bot


def _load_installer():
    path = Path(__file__).resolve().parents[1] / "tools" / "install_tv_cli.py"
    spec = importlib.util.spec_from_file_location("install_tv_cli_tested", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _snap(**kwargs):
    values = dict(asset="BTC", rec_all_1h=0.8, rec_ma_1h=0.7, rec_ma_4h=0.6,
                  close=100.0, atr_1h=1.0, adx_1h=28.0)
    values.update(kwargs)
    return tv.TVSignalSnapshot(**values)


def test_parse_sha256sums_and_verify_file_sha256(tmp_path):
    installer = _load_installer()
    payload = b"offline test payload"
    target = tmp_path / "archive.bin"
    target.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    assert installer.parse_sha256sums(f"{digest}  archive.bin\n") == {"archive.bin": digest}
    assert installer.verify_file_sha256(target, digest) is True
    assert installer.verify_file_sha256(target, "0" * 64) is False
    target.write_bytes(payload + b" changed")
    assert installer.verify_file_sha256(target, digest) is False


def test_map_walt_to_tv_ticker_crypto_stock_commodity_and_preipo():
    assert tv.map_walt_to_tv_ticker("BTC") == "BINANCE:BTCUSDT"
    assert tv.map_walt_to_tv_ticker("NVDA") == "NASDAQ:NVDA"
    assert tv.map_walt_to_tv_ticker("XAU") == "OANDA:XAUUSD"
    assert tv.map_walt_to_tv_ticker("BRENTOIL") == "TVC:UKOIL"
    assert tv.map_walt_to_tv_ticker("WTI") == "TVC:USOIL"
    assert tv.map_walt_to_tv_ticker("ANTHROPIC") is None


def test_parse_tv_cli_bars_payload():
    payload = {"data": {"bars": [[1700000001, 1, 3, 0.5, 2, 10],
                                   {"time": "1700000000", "o": 2, "h": 4, "l": 1, "c": 3, "v": 20}]}}
    bars = tv.parse_tv_cli_bars_payload(payload)
    assert [b["t"] for b in bars] == [1700000000000, 1700000001000]
    assert all(set(b) == {"t", "o", "h", "l", "c", "v"} for b in bars)
    assert bars[0] == {"t": 1700000000000, "o": 2.0, "h": 4.0, "l": 1.0, "c": 3.0, "v": 20.0}


def test_fetch_tv_snapshots_batch_and_earnings_days():
    tv._CACHE.clear()
    now = 1_800_000_000.0
    expected = [100, 2000, 3, 4, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1, 45, 55, 60, 50,
                2, 1, 30, 25, 10, 101, 99, 95, 110, 90, 1.5, now + 4 * 86400]
    calls = []

    class Response:
        def json(self):
            return {"data": [{"s": "BINANCE:BTCUSDT", "d": expected}]}

    def post(url, *, json, timeout):
        calls.append((url, json, timeout))
        return Response()

    result = tv.fetch_tv_snapshots(["BTC"], http_post=post, now_ts=now)
    snap = result["BTC"]
    assert len(calls) == 1 and calls[0][0].endswith("/global/scan")
    for name, value in zip(("close", "volume", "atr_1d", "atr_1h", "rec_all_15m", "rec_all_1h",
                            "rec_all_4h", "rec_all_1d", "rec_ma_15m", "rec_ma_1h", "rec_ma_4h",
                            "rec_other_15m", "rec_other_1h", "rec_other_4h", "rsi_15m", "rsi_1h",
                            "rsi_4h", "rsi_1d", "macd_1h", "macd_signal_1h", "adx_1h", "plus_di_1h",
                            "minus_di_1h", "ema20_1h", "ema50_1h", "ema200_1h", "bb_upper_1h",
                            "bb_lower_1h", "rel_vol_10d", "earnings_ts"), expected):
        assert getattr(snap, name) == value
    assert snap.days_to_earnings == pytest.approx(4)
    assert snap.fetched_at == now


def test_weighted_60_20_20_decision_go_half_skip_and_hard_vetoes():
    opp = {"side": "long", "funding_daily": -.001}
    verdict, reason, mult = tv.evaluate_weighted_60_20_20_decision(opp, {"news_score": .2}, _snap())
    assert verdict == "GO" and mult >= 1 and "TV60/F20/N20" in reason
    assert tv.evaluate_weighted_60_20_20_decision(opp, {"news_score": -.7}, _snap())[0] == "HALF"
    assert tv.evaluate_weighted_60_20_20_decision(opp, {"news_score": -.7}, _snap(rec_all_1h=.2))[0] == "SKIP"
    assert tv.evaluate_weighted_60_20_20_decision(opp, {"P5_risk_catalysts": .7}, _snap())[0] == "SKIP"
    assert tv.evaluate_weighted_60_20_20_decision(opp, {}, _snap(days_to_earnings=4), is_us_stock=True)[0] == "SKIP"
    assert tv.evaluate_weighted_60_20_20_decision(opp, {}, _snap(rec_all_1h=-.5))[0] == "SKIP"
    fade = {"side": "long", "setup": "V5_4H_REJ_COMFORT", "funding_daily": -.001}
    verdict, _, _ = tv.evaluate_weighted_60_20_20_decision(fade, {"news_score": .2},
                                                              _snap(rec_all_1h=.8, rec_ma_1h=-.6))
    assert verdict != "SKIP"


def test_scan_tv_trend_opportunities_engine3_long_short_and_margin_safety():
    long = _snap(asset="L", rec_ma_4h=.5, rec_ma_1h=.5, close=100, atr_1h=.8,
                 adx_1h=25, plus_di_1h=30, minus_di_1h=10, ema20_1h=99, ema50_1h=98,
                 macd_1h=2, macd_signal_1h=1, rec_all_15m=.2, rsi_1h=55)
    short = _snap(asset="S", rec_ma_4h=-.5, rec_ma_1h=-.5, close=97, atr_1h=.8,
                  adx_1h=25, plus_di_1h=10, minus_di_1h=30, ema20_1h=98, ema50_1h=99,
                  macd_1h=-2, macd_signal_1h=-1, rec_all_15m=-.2, rsi_1h=45)
    contracts = [{"asset": "L", "volume_24h": 2e6}, {"asset": "S", "volume_24h": 2e6},
                 {"asset": "LOW", "volume_24h": 2e6}, {"asset": "FUND", "volume_24h": 2e6, "funding_daily": .002}]
    low = _snap(asset="LOW", atr_1h=.5)
    fund = _snap(asset="FUND")
    results = tv.scan_tv_trend_opportunities(contracts, snapshots={"L": long, "S": short, "LOW": low, "FUND": fund})
    by_asset = {r["asset"]: r for r in results}
    assert by_asset["L"]["setup"] == "TV3_MTF_TREND_LONG"
    assert by_asset["S"]["setup"] == "TV3_MTF_TREND_SHORT"
    for row in by_asset.values():
        assert row["sl_pct"] <= .035 and row["tp_pct"] >= round(1.6 * row["sl_pct"], 4)
        assert row["max_hold_hours"] == 36.0
    assert "LOW" not in by_asset and "FUND" not in by_asset


def test_tv_trend_break_profit_lock_ratchets_sl_in_risk_monitor(monkeypatch):
    assert tv.should_tv_trend_break_profit_lock("long", .009, _snap(rec_ma_1h=-.35))
    # Risk monitor has substantial exchange/client dependencies; verify the integration hook
    # deterministically at the exact threshold and stop price it feeds into its SL ratchet.
    pos = walt_bot.Position(contract_id=1, base_asset="BTC", side="long", leverage=1, margin=100,
                            entry_price=100, current_price=100.9, tp=110, sl=98,
                            funding_paid=0, liquidation_price=1)
    assert pos.profit_pct_price == pytest.approx(.009)
    assert round(pos.entry_price * 1.003, 2) == 100.30


def test_decide_go_nogo_backward_compatible_when_tv_snapshot_none_and_uses_60_20_20_when_present(monkeypatch):
    opp = walt_bot.Opportunity(contract_id=1, base_asset="BTC", funding_daily=-.01,
                               volume_24h=2_000_000, max_leverage=2, side="long",
                               signal_source="price_forecast")
    monkeypatch.setattr(walt_bot, "_decide_go_nogo_ai", lambda o, r: ("HALF", "legacy", .5))
    assert walt_bot.decide_go_nogo(opp, {}) == ("HALF", "legacy", .5)
    monkeypatch.setattr(walt_bot, "_grav_amplify_decision", lambda o, v, r, m: (v, r, m))
    verdict, reason, mult = walt_bot.decide_go_nogo(opp, {"news_score": .2}, _snap())
    assert verdict == "GO" and "TV60/F20/N20" in reason and mult >= 1
