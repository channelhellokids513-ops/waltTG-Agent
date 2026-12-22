from __future__ import annotations
import json, math, os, shutil, subprocess, threading, time
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence

DECISION_ENGINE_ENV = "DECISION_ENGINE"
TV_CONTINUOUS_RADAR_ENV = "TV_CONTINUOUS_RADAR"
TV_ENGINE3_ENABLED_ENV = "TV_ENGINE3_ENABLED"
TV_ICHIMOKU_FILTER_ENV = "TV_ICHIMOKU_FILTER"
TV_CLI_BIN_ENV = "TV_CLI_BIN"
TV_CLI_VERSION_ENV = "TV_CLI_VERSION"

def get_decision_engine_mode() -> str:
    value = os.getenv(DECISION_ENGINE_ENV, "tv_weighted").strip().lower()
    return value if value in {"tv_weighted", "tradingview", "ai"} else "tv_weighted"

def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}

def is_tv_continuous_radar_enabled() -> bool: return _env_bool(TV_CONTINUOUS_RADAR_ENV, True)
def is_tv_engine3_enabled() -> bool: return _env_bool(TV_ENGINE3_ENABLED_ENV, True)
def is_tv_ichimoku_filter_enabled() -> bool: return _env_bool(TV_ICHIMOKU_FILTER_ENV, False)

_STOCKS = {"NVDA":"NASDAQ:NVDA","AAPL":"NASDAQ:AAPL","MSFT":"NASDAQ:MSFT","AMZN":"NASDAQ:AMZN","GOOGL":"NASDAQ:GOOGL","META":"NASDAQ:META","TSLA":"NASDAQ:TSLA","AMD":"NASDAQ:AMD","PLTR":"NASDAQ:PLTR","COIN":"NASDAQ:COIN","MSTR":"NASDAQ:MSTR","NBIS":"NASDAQ:NBIS","SNDK":"NASDAQ:SNDK","CRCL":"NYSE:CRCL","SPY":"AMEX:SPY","QQQ":"NASDAQ:QQQ","LIT":"AMEX:LIT","SOXL":"AMEX:SOXL","US100":"CME_MINI:NQ1!"}
_PREIPO = {"ANTHROPIC","OPENAI","SPACEX","SPCX","STRIPE","XAI","DATABRICKS","ANDURIL","ANT"}
_COMMODITIES = {"XAU":"OANDA:XAUUSD","GOLD":"OANDA:XAUUSD","PAXG":"OANDA:XAUUSD","XAUT":"OANDA:XAUUSD","XAG":"OANDA:XAGUSD","SILVER":"OANDA:XAGUSD","BRENTOIL":"TVC:UKOIL","BRENT":"TVC:UKOIL","BZ":"TVC:UKOIL","WTI":"TVC:USOIL","USOIL":"TVC:USOIL","OIL":"TVC:USOIL","CRUDE":"TVC:USOIL","CRUDEOIL":"TVC:USOIL","CL":"TVC:USOIL","COPPER":"OANDA:XCUUSD","XCU":"OANDA:XCUUSD","HG":"OANDA:XCUUSD","NATGAS":"OANDA:NATGASUSD","NG":"OANDA:NATGASUSD","PLATINUM":"TVC:PLATINUM","XPT":"TVC:PLATINUM","PL":"TVC:PLATINUM","PALLADIUM":"TVC:PALLADIUM","XPD":"TVC:PALLADIUM","PA":"TVC:PALLADIUM","WHEAT":"CBOT:ZW1!","CORN":"CBOT:ZC1!","SOYBEAN":"CBOT:ZS1!","COFFEE":"ICEUS:KC1!","COCOA":"ICEUS:CC1!","SUGAR":"ICEUS:SB1!","COTTON":"ICEUS:CT1!","URANIUM":"AMEX:URA","ALUMINUM":"COMEX:ALI1!"}
_CRYPTO_OVERRIDE = {"HYPE":["BYBIT:HYPEUSDT"],"MON":["BYBIT:MONUSDT"],"XMR":["KUCOIN:XMRUSDT","CRYPTO:XMRUSD"],"ZEC":["BINANCE:ZECUSDT"],"VVV":["BYBIT:VVVUSDT"]}

def map_walt_to_tv_candidates(asset: str, asset_class: Optional[str] = None) -> list[str]:
    sym = str(asset or "").strip().upper().replace("-USD", "").replace("/USDT", "").replace("USDT", "")
    if not sym or sym in _PREIPO: return []
    if sym == "CRCL": return ["NYSE:CRCL", "NASDAQ:CRCL"]
    if sym == "US100": return ["CME_MINI:NQ1!", "NASDAQ:NDX"]
    if sym in _STOCKS: return [_STOCKS[sym]]
    if sym in _COMMODITIES: return [_COMMODITIES[sym]]
    if sym in _CRYPTO_OVERRIDE: return _CRYPTO_OVERRIDE[sym]
    return [f"BINANCE:{sym}USDT"]

def map_walt_to_tv_ticker(asset: str, asset_class: Optional[str] = None) -> Optional[str]:
    candidates = map_walt_to_tv_candidates(asset, asset_class)
    return candidates[0] if candidates else None

def find_tv_binary() -> Optional[str]:
    configured = os.getenv(TV_CLI_BIN_ENV)
    candidates = [configured, str(__import__("pathlib").Path("logs/tv_bin") / ("tv.exe" if os.name == "nt" else "tv")), shutil.which("tv")]
    return next((p for p in candidates if p and os.path.isfile(p)), None)

def parse_tv_cli_bars_payload(raw_json: Any) -> list[dict[str, Any]]:
    if isinstance(raw_json, str):
        try: raw_json = json.loads(raw_json)
        except (ValueError, TypeError): return []
    data = raw_json.get("data", raw_json) if isinstance(raw_json, dict) else raw_json
    rows = data.get("bars", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    result = []
    for row in rows:
        try:
            if isinstance(row, dict):
                t = row.get("t", row.get("time", row.get("timestamp")))
                if isinstance(t, str): t = float(t)
                t = int(float(t)); t = t * 1000 if abs(t) < 10_000_000_000 else t
                vals = [row.get(k) for k in ("o","h","l","c","v")]
            elif isinstance(row, (list, tuple)) and len(row) >= 6:
                t = int(float(row[0])); t = t * 1000 if abs(t) < 10_000_000_000 else t
                vals = row[1:6]
            else: continue
            result.append(dict(zip(("t","o","h","l","c","v"), [t, *map(float, vals)])))
        except (ValueError, TypeError, OverflowError): continue
    return sorted(result, key=lambda x: x["t"])

def _cli_json(asset: str, args: list[str], timeout: float) -> Any:
    binary, ticker = find_tv_binary(), map_walt_to_tv_ticker(asset)
    if not binary or not ticker: return None
    try:
        proc = subprocess.run([binary, *args, ticker], capture_output=True, text=True, timeout=timeout)
        if proc.returncode: return None
        return json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError): return None

def fetch_tv_cli_bars(asset: str, interval: str = "1h", limit: int = 200) -> list[dict[str, Any]]:
    tf = {"15m":"15", "1h":"60", "4h":"60", "1d":"1D"}.get(interval, interval)
    raw = _cli_json(asset, ["bars", "--timeframe", tf, "--count", str(min(500, max(1, int(limit))))], 15)
    return parse_tv_cli_bars_payload(raw)

def fetch_tv_cli_events(asset: str) -> Optional[dict[str, Any]]:
    raw = _cli_json(asset, ["events", "--event-type", "earnings"], 12)
    return raw if isinstance(raw, dict) else None

@dataclass
class TVSignalSnapshot:
    asset: str; tv_symbol: Optional[str] = None; close: float = 0.0; volume: float = 0.0; atr_1d: float = 0.0; atr_1h: float = 0.0
    rec_all_15m: float = 0.0; rec_all_1h: float = 0.0; rec_all_4h: float = 0.0; rec_all_1d: float = 0.0
    rec_ma_15m: float = 0.0; rec_ma_1h: float = 0.0; rec_ma_4h: float = 0.0
    rec_other_15m: float = 0.0; rec_other_1h: float = 0.0; rec_other_4h: float = 0.0
    rsi_15m: float = 50.0; rsi_1h: float = 50.0; rsi_4h: float = 50.0; rsi_1d: float = 50.0
    macd_1h: float = 0.0; macd_signal_1h: float = 0.0; adx_1h: float = 0.0; plus_di_1h: float = 0.0; minus_di_1h: float = 0.0
    ema20_1h: float = 0.0; ema50_1h: float = 0.0; ema200_1h: float = 0.0; bb_upper_1h: float = 0.0; bb_lower_1h: float = 0.0
    rel_vol_10d: float = 0.0; earnings_ts: Optional[float] = None; days_to_earnings: Optional[float] = None; fetched_at: float = 0.0
    ichimoku_kijun_1h: float = 0.0; ichimoku_tenkan_1h: float = 0.0; ichimoku_lead1_1h: float = 0.0; ichimoku_lead2_1h: float = 0.0
    ichimoku_kijun_4h: float = 0.0; ichimoku_tenkan_4h: float = 0.0; ichimoku_lead1_4h: float = 0.0; ichimoku_lead2_4h: float = 0.0

_CACHE: dict[str, tuple[float, TVSignalSnapshot]] = {}
_CACHE_LOCK = threading.RLock()

def fetch_tv_snapshots(assets: Sequence[str], *, ttl_sec: float = 60.0, http_post: Optional[Any] = None, now_ts: Optional[float] = None) -> dict[str, TVSignalSnapshot]:
    now = time.time() if now_ts is None else float(now_ts)
    output: dict[str, TVSignalSnapshot] = {}; missing = []
    with _CACHE_LOCK:
        for asset in assets:
            hit = _CACHE.get(asset.upper())
            if hit and now - hit[0] <= ttl_sec: output[asset] = hit[1]
            else: missing.append(asset)
    if not missing: return output
    if http_post is None:
        try:
            import requests
            http_post = requests.post
        except ImportError: return output
    fields = ["close|1", "volume|1", "ATR|1", "ATR|60", "Recommend.All|15", "Recommend.All|60", "Recommend.All|240", "Recommend.All|1D", "Recommend.MA|15", "Recommend.MA|60", "Recommend.MA|240", "Recommend.Other|15", "Recommend.Other|60", "Recommend.Other|240", "RSI|15", "RSI|60", "RSI|240", "RSI|1D", "MACD.macd|60", "MACD.signal|60", "ADX|60", "ADX+DI|60", "ADX-DI|60", "EMA20|60", "EMA50|60", "EMA200|60", "BB.upper|60", "BB.lower|60", "relative_volume_10d_calc|60", "earnings_release_next_date", "Ichimoku.BLine|60", "Ichimoku.CLine|60", "Ichimoku.Lead1|60", "Ichimoku.Lead2|60", "Ichimoku.BLine|240", "Ichimoku.CLine|240", "Ichimoku.Lead1|240", "Ichimoku.Lead2|240"]
    for start in range(0, len(missing), 80):
        chunk = missing[start:start+80]; pairs = [(a, map_walt_to_tv_ticker(a)) for a in chunk]; pairs = [(a,s) for a,s in pairs if s]
        if not pairs: continue
        payload = {"symbols":{"tickers":[s for _,s in pairs],"query":{"types":[]}},"columns":fields}
        try:
            response = http_post("https://scanner.tradingview.com/global/scan", json=payload, timeout=10)
            body = response.json() if hasattr(response, "json") else response
            rows = body.get("data", [])
        except (OSError, ValueError, TypeError, AttributeError): continue
        for asset, symbol in pairs:
            row = next((r for r in rows if r.get("s") == symbol), None)
            if not row: continue
            vals = row.get("d", []); vals += [None] * (len(fields)-len(vals)); n = lambda i, d=0.0: _num(vals[i], d)
            snap = TVSignalSnapshot(asset=asset, tv_symbol=symbol, close=n(0), volume=n(1), atr_1d=n(2), atr_1h=n(3), rec_all_15m=n(4), rec_all_1h=n(5), rec_all_4h=n(6), rec_all_1d=n(7), rec_ma_15m=n(8), rec_ma_1h=n(9), rec_ma_4h=n(10), rec_other_15m=n(11), rec_other_1h=n(12), rec_other_4h=n(13), rsi_15m=n(14,50), rsi_1h=n(15,50), rsi_4h=n(16,50), rsi_1d=n(17,50), macd_1h=n(18), macd_signal_1h=n(19), adx_1h=n(20), plus_di_1h=n(21), minus_di_1h=n(22), ema20_1h=n(23), ema50_1h=n(24), ema200_1h=n(25), bb_upper_1h=n(26), bb_lower_1h=n(27), rel_vol_10d=n(28), earnings_ts=n(29,None), fetched_at=now, ichimoku_kijun_1h=n(30), ichimoku_tenkan_1h=n(31), ichimoku_lead1_1h=n(32), ichimoku_lead2_1h=n(33), ichimoku_kijun_4h=n(34), ichimoku_tenkan_4h=n(35), ichimoku_lead1_4h=n(36), ichimoku_lead2_4h=n(37))
            if snap.earnings_ts and snap.earnings_ts > now: snap.days_to_earnings = (snap.earnings_ts-now)/86400
            with _CACHE_LOCK: _CACHE[asset.upper()] = (now, snap)
            output[asset] = snap
    return output

def _num(x: Any, default: Optional[float] = 0.0) -> Optional[float]:
    try: return float(x) if x is not None else default
    except (TypeError, ValueError): return default

def _clamp(x: float, lo: float, hi: float) -> float: return max(lo, min(hi, x))

def scan_tv_trend_opportunities(contracts, *, snapshots=None, exclude_assets=None, allow_stocks=True, allow_commodities=True, allow_crypto=True, min_vol_24h=1_000_000.0, max_signals=4, allowed_stocks=None, commodity_checker=None, blacklist=None, allowed_crypto=None) -> list[dict[str, Any]]:
    contracts = [c for c in (contracts or []) if isinstance(c, dict)]
    excluded = {str(x).upper() for x in (exclude_assets or [])}
    blocked = {str(x).upper() for x in (blacklist or [])}
    allowed = None if allowed_stocks is None else {str(x).upper() for x in allowed_stocks}
    allowed_crypto_set = None if allowed_crypto is None else {str(x).upper() for x in allowed_crypto}
    # Pass 1: normalisasi simbol (base_asset > asset) + dedupe per simbol pilih volume terbesar
    # (fallback ke snapshot.volume hanya bila snapshots disediakan & volume kontrak 0).
    best: dict[str, dict[str, Any]] = {}
    vols: dict[str, float] = {}
    for c in contracts:
        asset = str(c.get("base_asset") or c.get("asset") or "")
        key = asset.strip().upper()
        if not key or key in excluded or key in blocked: continue
        vol = _num(c.get("volume_24h_usd", c.get("volume_24h", c.get("volume", 0))), 0.0) or 0.0
        if snapshots:
            s = snapshots.get(asset) or snapshots.get(key)
            if vol <= 0 and s is not None: vol = float(getattr(s, "volume", 0) or 0)
        if key not in best or vol > vols.get(key, 0.0):
            best[key] = c
            vols[key] = vol
    # Pass 2: deteksi kelas aset (aman untuk kontrak live Walt tanpa asset_class) + gate +
    # pra-filter volume SEBELUM fetch snapshot (hemat request).
    candidates: dict[str, dict[str, Any]] = {}
    cand_vols: dict[str, float] = {}
    for key, c in best.items():
        raw_cls = str(c.get("asset_class") or c.get("class") or "").strip().lower()
        is_comm = ("commod" in raw_cls) or (key in _COMMODITIES)
        if not is_comm and commodity_checker is not None:
            try:
                is_comm = bool(commodity_checker(key))
            except TypeError:
                is_comm = bool(commodity_checker(c))
        is_stock = (not is_comm) and (any(t in raw_cls for t in ("stock", "etf", "index")) or
                                      (allowed is not None and key in allowed) or
                                      (allowed is None and key in _STOCKS))
        is_crypto = (not is_comm) and (not is_stock)
        if is_comm:
            if not allow_commodities: continue
        elif is_stock:
            if not allow_stocks or (allowed is not None and key not in allowed): continue
        else:
            if not allow_crypto or (allowed_crypto_set is not None and key not in allowed_crypto_set): continue
        if vols[key] < min_vol_24h: continue
        candidates[key] = c
        cand_vols[key] = vols[key]
    snaps = snapshots
    if snaps is None:
        snaps = fetch_tv_snapshots([str(c.get("base_asset") or c.get("asset") or "") for c in candidates.values()])
    results = []
    for key, c in candidates.items():
        asset = str(c.get("base_asset") or c.get("asset") or "")
        s = snaps.get(asset) or snaps.get(key)
        if not s: continue
        close = float(s.close or 0); atr = float(s.atr_1h or 0)
        if close <= 0 or atr / close < .006: continue
        side = "long" if (s.rec_ma_4h >= .30 and s.rec_ma_1h >= .40 and close > s.ema20_1h > s.ema50_1h and s.adx_1h >= 22 and s.plus_di_1h > s.minus_di_1h and s.macd_1h > s.macd_signal_1h and s.rec_all_15m >= .15 and 42 <= s.rsi_1h <= 68) else "short" if (s.rec_ma_4h <= -.30 and s.rec_ma_1h <= -.40 and close < s.ema20_1h < s.ema50_1h and s.adx_1h >= 22 and s.minus_di_1h > s.plus_di_1h and s.macd_1h < s.macd_signal_1h and s.rec_all_15m <= -.15 and 32 <= s.rsi_1h <= 58) else None
        if not side: continue
        use_ichi = is_tv_ichimoku_filter_enabled()
        if use_ichi and s.ichimoku_lead1_1h > 0 and s.ichimoku_lead2_1h > 0:
            kumo_hi, kumo_lo = max(s.ichimoku_lead1_1h, s.ichimoku_lead2_1h), min(s.ichimoku_lead1_1h, s.ichimoku_lead2_1h)
            if side == "long" and (close <= kumo_hi or (s.ichimoku_tenkan_1h > 0 and s.ichimoku_kijun_1h > 0 and s.ichimoku_tenkan_1h < s.ichimoku_kijun_1h * 0.998)):
                continue
            if side == "short" and (close >= kumo_lo or (s.ichimoku_tenkan_1h > 0 and s.ichimoku_kijun_1h > 0 and s.ichimoku_tenkan_1h > s.ichimoku_kijun_1h * 1.002)):
                continue
        funding = float(c["funding_daily"]) if c.get("funding_daily") is not None else float(c.get("funding_rate_hourly", 0.0) or 0.0) * 24.0
        adverse = max(0.0, funding if side == "long" else -funding)
        if adverse > .0015: continue
        slip = float(c.get("price_slippage", c.get("slippage", 0)) or 0); atr_est = _clamp((atr/close)*math.sqrt(24), .014, .060); sl = round(_clamp(1.1*atr_est, .015, .035), 4)
        if use_ichi and s.ichimoku_kijun_1h > 0:
            kijun_dist = abs(close - s.ichimoku_kijun_1h) / close + 0.002
            if 0.015 <= kijun_dist <= 0.035:
                sl = round(min(sl, kijun_dist), 4)
        tp = round(max(.022, (1.618 if use_ichi else 1.6)*sl), 4); cost = max(.0028, .0018+max(0, slip)); gross = round(max(.0075, .45*tp), 6); edge = round(gross-cost-adverse, 6)
        if edge < .0018: continue
        results.append({"contract_id":c.get("contract_id",c.get("id",asset)),"asset":asset,"side":side,"setup":"TV3_MTF_TREND_LONG" if side=="long" else "TV3_MTF_TREND_SHORT","sl_pct":sl,"tp_pct":tp,"max_hold_hours":36.0,"expected_gross_pct":gross,"expected_net_edge_pct":edge,"adverse_funding_daily":adverse,"funding_daily":funding,"volume_24h":cand_vols[key],"max_leverage":c.get("max_leverage",1),"min_size_base":c.get("min_size_base",0),"max_size_base":c.get("max_size_base",0),"max_size_quote":c.get("max_size_quote",0),"price_slippage":slip,"reason":f"TV MTF trend {side}; MA4h={s.rec_ma_4h:+.2f}, MA1h={s.rec_ma_1h:+.2f}, ADX={s.adx_1h:.1f}, edge={edge:.4%}"})
    return sorted(results,key=lambda x:x["expected_net_edge_pct"],reverse=True)[:max(0,int(max_signals))]

def _score(v: Any) -> float:
    if v is None: return 0.0
    if isinstance(v, (int,float)): return _clamp(float(v),-1,1)
    if isinstance(v, dict):
        for k in ("final_score","score","sentiment_score","value"):
            if k in v: return _score(v[k])
    return 0.0

def _opp_get(opp: Any, key: str, default: Any = None) -> Any:
    if isinstance(opp, dict):
        return opp.get(key, default)
    return getattr(opp, key, default)


def evaluate_weighted_60_20_20_decision(opp, research, tv_snap, *, is_us_stock: bool = False, max_p5_risk: float = 0.70, mode: str = "tv_weighted") -> tuple[Literal["GO", "HALF", "SKIP"], str, float]:
    side = str(_opp_get(opp, "side", "long")).lower(); direction = 1 if side in ("long","buy") else -1
    tv = _score(getattr(tv_snap,"rec_all_1h",0))*direction if tv_snap else 0.0
    funding_val = _num(_opp_get(opp, "funding_daily", _opp_get(opp, "funding_rate_daily", 0)), 0) or 0
    fund = _clamp((-funding_val if direction > 0 else funding_val)/.005,-1,1)
    if isinstance(research, dict):
        # Perilaku dict lama (unit test lama): skor berita mentah, P5 langsung, dst.
        news = _score(research.get("news_score", research.get("sentiment_score", research.get("news_sentiment",0))))
        p5 = _score(research.get("P5_risk_catalysts", research.get("p5_risk_catalysts",0)))
        days_r = _num(research.get("days_to_earnings"),None)
        news_status = str(research.get("news_status", "") or "").upper()
        news_available = research.get("news_available", bool(research))
        is_split = False
    elif research is None:
        news = 0.0; p5 = 0.0; days_r = None
        news_status = ""; news_available = False; is_split = False
        if is_us_stock:
            return "SKIP", "riset tidak tersedia (saham wajib riset segar E3)", 0.0
    else:
        # Objek Research (dataclass walt_bot.Research / llm_research.Research) tanpa AttributeError.
        sent = str(getattr(research, "news_sentiment", "") or "").strip().lower()
        cons = str(getattr(research, "consensus", "") or "").strip().upper()
        news_usable = sent in ("bullish", "bearish", "neutral") and cons not in ("NO_DATA", "NONE", "UNKNOWN")
        if is_us_stock and not news_usable:
            return "SKIP", "riset basi / tidak tersedia (saham wajib riset segar E3)", 0.0
        days_r = _num(getattr(research, "days_to_earnings", None), None)
        p1_p7 = getattr(research, "p1_to_p7_scores", None) or {}
        p5 = _score(p1_p7.get("P5_risk_catalysts", p1_p7.get("p5_risk_catalysts", 0.0)))
        if news_usable:
            raw_fs = float(getattr(research, "final_score", 0.0) or 0.0)
            if abs(raw_fs) < 1e-9 and sent in ("bullish", "bearish"):
                conf = _clamp(float(getattr(research, "confidence", 0.5) or 0.5), 0.0, 1.0)
                raw_fs = conf if sent == "bullish" else -conf
            news = _clamp(raw_fs * direction, -1.0, 1.0)
        else:
            news = 0.0
        news_status = ""; news_available = news_usable
        is_split = (str(getattr(research, "overall_consensus_level", "") or "").upper() == "SPLIT"
                    or str(getattr(research, "vendor_alignment", "") or "").lower() == "split"
                    or cons in ("SPLIT", "CONFLICT"))
    days_t = getattr(tv_snap,"days_to_earnings",None) if tv_snap else None
    if is_us_stock and any(d is not None and d <= 7 for d in (days_r,days_t)): verdict="SKIP"
    elif p5 >= max_p5_risk: verdict="SKIP"
    else: verdict=None
    adx = float(getattr(tv_snap,"adx_1h",0) or 0) if tv_snap else 0; rec_all = float(getattr(tv_snap,"rec_all_1h",0) or 0) if tv_snap else 0; rec_ma = float(getattr(tv_snap,"rec_ma_1h",0) or 0) if tv_snap else 0
    setup = str(_opp_get(opp, "setup", "")).upper()
    counter = (tv <= -.45 or (adx >= 35 and direction*rec_all <= -.45)) if "FADE" not in setup else (adx > 42 and direction*rec_ma <= -.75)
    if counter: verdict="SKIP"
    severe_cap = False
    if news <= -.55:
        if tv < .45: verdict="SKIP"
        else: severe_cap=True
    if verdict is None:
        if mode == "tradingview": total=.8*tv+.2*fund
        else: total=.6*tv+.2*fund+.2*news
        if total >= .35 and tv >= .15:
            verdict="GO"; mult=round(_clamp(1+(total-.35)*.4,1,1.2),2)
            if news_status in {"SPLIT","CONFLICT"} or (is_us_stock and not news_available) or is_split: verdict,mult="HALF",.5
        elif total >= .18 and tv >= .05: verdict,mult="HALF",.5
        else: verdict,mult="SKIP",0.0
        if severe_cap and verdict == "GO": verdict,mult="HALF",.5
    else: total=.6*tv+.2*fund+.2*news if mode != "tradingview" else .8*tv+.2*fund; mult=0.0
    reason=f"TV60/F20/N20 skor={total:+.2f} (TV={tv:+.2f}, Fund={fund:+.2f}, News={news:+.2f})"
    return verdict,reason,mult

def should_tv_trend_break_profit_lock(side: str, profit_pct_price: float, tv_snap: Optional[TVSignalSnapshot]) -> bool:
    if profit_pct_price < .0075 or tv_snap is None: return False
    rec = float(tv_snap.rec_ma_1h or 0); side = side.strip().lower()
    return (side == "long" and rec <= -.20) or (side == "short" and rec >= .20)

