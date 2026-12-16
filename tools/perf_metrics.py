"""Metrik kinerja dari tab `Closed_Positions` (read-only, tanpa kredensial Walt).

Dipindah dari `logs_audit/perf_metrics.py` (gitignored) agar teruji dan terlacak.

Aturan data (lihat evaluasi 2026-12-02):
- Baris WARISAN (sebelum kolom `Exit Price Source` diisi) yang PnL-nya 0 dikeluarkan dari metrik:
  PnL 0 di sana berarti "tidak tercatat", bukan impas. Sheet TIDAK diubah (ledger = jejak audit).
- Metrik dipisah per sumber harga exit. Hanya fill riil + `autoclose_trigger` yang dipakai untuk klaim edge.
- Gerbang edge (P5): n (fill riil + autoclose_trigger) >= 50, expectancy > 0, profit factor > 1.2 TANPA aset terbaik.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

# Sumber exit yang layak untuk gerbang edge. Fill riil + `autoclose_trigger` (keputusan pemilik
# 2026-12-02: syarat diturunkan karena Walt tidak menyediakan fill/realized PnL untuk auto-close;
# trigger adalah estimasi terdekat ke fill). mark_at_detection & snapshot_estimate tetap TIDAK masuk.
REALIZED_SOURCES = frozenset({
    "exchange_fill", "response_position", "exchange_realized_pnl", "exchange_closed_field",
    "autoclose_trigger",
})
EDGE_MIN_TRADES = 50
EDGE_MIN_PF_EX_TOP = 1.2
CAPITAL_STAGE_0_USD = 20.0
CAPITAL_STAGE_A_USD = 100.0
CAPITAL_STAGE_B_USD = 200.0
STAGE_A_NET_WINDOW_DAYS = 28
STAGE_B_MIN_DAYS = 21
STAGE_B_MAX_DRAWDOWN_PCT = 0.10
SAMPLING_BASELINE_DATE = "2026-12-03"
# Batas ISO yang mencerminkan `drawdown_since_yyyymmdd` (20261203) pada default strategi.
# Dipakai `count_unparsed_pnl_rows` agar baris warisan sebelum reset tidak dianggap
# "menyembunyikan rugi" — baris itu lahir sebelum ledger mencatat PnL, jadi tidak relevan.
_DRAWDOWN_SINCE_ISO = "2026-12-03"


def _reconfigure_stdout() -> None:
    """Konsol Windows (cp1252) crash pada '≈' di alasan close — paksa UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def parse_dt(value: Any) -> Optional[datetime]:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _f(value: Any, default: float = 0.0) -> float:
    try:
        s = str(value).replace(",", "").strip()
        return float(s) if s else default
    except (TypeError, ValueError):
        return default


def parse_trades(rows: list[list[str]]) -> tuple[list[dict], int]:
    """Ubah baris CSV sheet menjadi trade. Return (trades, jumlah_baris_warisan_dikeluarkan)."""
    if not rows:
        return [], 0
    header = [c.strip() for c in rows[0]]

    def idx(name: str) -> int:
        return header.index(name) if name in header else -1

    def cell(r: list[str], i: int) -> str:
        return r[i].strip() if 0 <= i < len(r) else ""

    i_ts, i_asset, i_side = idx("Timestamp (UTC)"), idx("Asset"), idx("Sisi")
    i_margin, i_pnl, i_fund = idx("Margin ($)"), idx("PnL ($)"), idx("Funding ($)")
    i_reason, i_src = idx("Alasan Close"), idx("Exit Price Source")
    i_closed, i_opened = idx("Closed At (exchange)"), idx("Opened At (exchange)")
    i_engine = idx("Engine")

    trades: list[dict] = []
    legacy = 0
    # Baris yang tidak bisa dihitung PnL-nya. Dihitung agar pengaman drawdown bisa memutuskan
    # secara sadar: "tidak ada data" != "tidak ada rugi" (G10).
    for r in rows[1:]:
        pnl_raw = cell(r, i_pnl)
        if not pnl_raw:
            continue
        try:
            pnl = float(pnl_raw.replace(",", ""))
        except ValueError:
            continue
        src = cell(r, i_src)
        if not src and pnl == 0.0:
            legacy += 1
            continue
        trades.append(
            {
                "ts": parse_dt(cell(r, i_ts)),
                "asset": cell(r, i_asset),
                "side": cell(r, i_side),
                "pnl": pnl,
                "margin": _f(cell(r, i_margin)),
                "fund": _f(cell(r, i_fund)),
                "reason": cell(r, i_reason),
                "src": src or "legacy",
                "engine": cell(r, i_engine) or "?",
                "closed": parse_dt(cell(r, i_closed)),
                "opened": parse_dt(cell(r, i_opened)),
            }
        )
    return trades, legacy


def count_unparsed_pnl_rows(rows: list[list[str]]) -> int:
    """Jumlah baris ber-PnL KOSONG/tak terbaca yang MASIH RELEVAN untuk pengaman drawdown.

    G10 (fail-closed) hanya boleh menahan entry bila baris tak terbaca itu bisa
    MENYEMBUNYIKAN kerugian baru — yaitu baris sejak tanggal reset drawdown.

    Baris warisan lama (mis. 2026-11-19, sebelum `drawdown_since_yyyymmdd`) memang tidak
    punya PnL karena lahir sebelum ledger mencatatnya; ia tidak bisa menyembunyikan rugi
    yang dihitung pengaman ini. Tanpa batas tanggal, 41 baris warisan akan menghentikan
    SELURUH trading selamanya — pengaman yang membekukan sistem, bukan melindunginya.
    """
    if not rows:
        return 0
    header = [c.strip() for c in rows[0]]
    i_pnl = header.index("PnL ($)") if "PnL ($)" in header else -1
    i_asset = header.index("Asset") if "Asset" in header else -1
    i_ts = header.index("Timestamp (UTC)") if "Timestamp (UTC)" in header else -1
    count = 0
    for r in rows[1:]:
        def cell(i: int) -> str:
            return r[i].strip() if 0 <= i < len(r) else ""
        if not cell(i_asset):
            continue  # baris kosong, bukan baris data
        raw = cell(i_pnl)
        bad = False
        if not raw:
            bad = True
        else:
            try:
                float(raw.replace(",", ""))
            except ValueError:
                bad = True
        if not bad:
            continue
        # Hanya baris dalam jendela drawdown yang dapat menyembunyikan rugi.
        ts = cell(i_ts)[:10]
        if ts and len(ts) == 10 and ts >= _DRAWDOWN_SINCE_ISO:
            count += 1
    return count


def stats(items: Iterable[dict]) -> dict:
    items = list(items)
    wins = [t["pnl"] for t in items if t["pnl"] > 0]
    losses = [-t["pnl"] for t in items if t["pnl"] < 0]
    n = len(items)
    gross_win, gross_loss = sum(wins), sum(losses)
    avg_w = gross_win / len(wins) if wins else 0.0
    avg_l = gross_loss / len(losses) if losses else 0.0
    wr = len(wins) / n if n else 0.0
    return {
        "n": n,
        "wr": wr,
        "gross_win": gross_win,
        "gross_loss": gross_loss,
        "net": gross_win - gross_loss,
        "avg_win": avg_w,
        "avg_loss": avg_l,
        "payoff": (avg_w / avg_l) if avg_l else 0.0,
        "expectancy": (gross_win - gross_loss) / n if n else 0.0,
        "pf": (gross_win / gross_loss) if gross_loss else (float("inf") if gross_win else 0.0),
        "funding": sum(t["fund"] for t in items),
    }


def edge_gate(trades: list[dict]) -> dict:
    """Gerbang klaim edge: hanya trade realized_fill, PF dihitung tanpa aset paling untung."""
    realized = [t for t in trades if t["src"] in REALIZED_SOURCES]
    by_asset: dict[str, float] = defaultdict(float)
    for t in realized:
        by_asset[t["asset"]] += t["pnl"]
    top = max(by_asset, key=by_asset.get) if by_asset else None
    ex_top = [t for t in realized if t["asset"] != top]
    s_all, s_ex = stats(realized), stats(ex_top)
    reasons = []
    if s_all["n"] < EDGE_MIN_TRADES:
        reasons.append(f"n_realized={s_all['n']}<{EDGE_MIN_TRADES}")
    if s_all["expectancy"] <= 0:
        reasons.append("expectancy<=0")
    if s_ex["pf"] <= EDGE_MIN_PF_EX_TOP:
        reasons.append(f"PF_ex_top={s_ex['pf']:.2f}<={EDGE_MIN_PF_EX_TOP}")
    return {"passed": not reasons, "reasons": reasons, "top_asset": top, "realized": s_all, "ex_top": s_ex}


def sampling_progress(trades: list[dict], since: Optional[str] = SAMPLING_BASELINE_DATE,
                      target: int = EDGE_MIN_TRADES) -> dict:
    """Progres pengumpulan sampel sejak baseline — ukuran yang dipakai pemilik untuk
    memutuskan kapan strategi boleh diubah.

    Kenapa tidak cukup `len(trades)`: hitungan total mencampur rezim strategi yang berbeda.
    Per 2026-12-11 tab berisi 60 trade ber-PnL, tetapi hanya 22 yang berada sesudah baseline;
    38 sisanya dari strategi lama. Memakai angka 60 membuat progres tampak 6x lebih cepat
    dari kenyataan.
    """
    since_dt = parse_since(since)
    scoped = filter_trades_since(trades, since_dt) if since_dt is not None else list(trades)
    return {
        "since": since,
        "collected": len(scoped),
        "target": int(target),
        "remaining": max(0, int(target) - len(scoped)),
        "all_pnl_trades": len(trades),
    }


def format_sampling_progress_line(prog: dict) -> str:
    """Satu baris jujur: berapa terkumpul / target, sisanya, dan konteks total mentah."""
    label = f"sejak {prog['since']}" if prog.get("since") else "semua data"
    pct = (prog["collected"] / prog["target"] * 100) if prog["target"] else 0.0
    line = (
        f"🎯 Sampel ({label}): {prog['collected']}/{prog['target']} ({pct:.0f}%)"
        f" — sisa {prog['remaining']}"
    )
    if prog["all_pnl_trades"] > prog["collected"]:
        line += f"\n   (total mentah {prog['all_pnl_trades']} termasuk rezim sebelum baseline — jangan dipakai)"
    return line


def concentration_check(trades: list[dict], top_n: int = 3) -> dict:
    """Apakah laba bergantung pada segelintir trade?

    PF/expectancy yang positif bisa menipu bila 3 trade menyumbang seluruh laba: tanpa
    tiga itu hasilnya bisa negatif. Ini alat bantu KEPUTUSAN, bukan gerbang otomatis.
    """
    ordered = sorted(trades, key=lambda t: t["pnl"], reverse=True)
    net = sum(t["pnl"] for t in ordered)
    top = ordered[:top_n]
    top_net = sum(t["pnl"] for t in top)
    rest = stats(ordered[top_n:])
    return {
        "net": net,
        "top_n": top_n,
        "top_net": top_net,
        "top_share": (top_net / net) if net else 0.0,
        "rest_n": rest["n"],
        "rest_net": rest["net"],
        "fragile": bool(rest["net"] <= 0 < net and len(ordered) > top_n),
    }


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_since(value: Optional[str]) -> Optional[datetime]:
    """Parse tanggal batas `YYYY-MM-DD` menjadi midnight UTC."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        dt = datetime.strptime(raw, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Format --since tidak valid ({value!r}); gunakan YYYY-MM-DD.") from exc
    return dt.replace(tzinfo=timezone.utc)


def filter_trades_since(trades: list[dict], since_dt: Optional[datetime]) -> list[dict]:
    """Kembalikan subset trade dengan timestamp UTC >= since_dt."""
    since_utc = _to_utc(since_dt)
    if since_utc is None:
        return list(trades)
    return [
        t for t in trades
        if (ts := _to_utc(t.get("ts"))) is not None and ts >= since_utc
    ]


def _parse_yyyymmdd(val: Any) -> Optional[datetime]:
    try:
        ival = int(val or 0)
    except (TypeError, ValueError):
        return None
    if ival <= 0:
        return None
    try:
        return datetime.strptime(str(ival), "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _realized_stats_since(trades: list[dict], since_yyyymmdd: int) -> tuple[float, float]:
    """Kembalikan (net_kumulatif, max_drawdown_dari_puncak) sejak tanggal YYYYMMDD."""
    since_dt = _parse_yyyymmdd(since_yyyymmdd)
    if since_dt is None:
        return 0.0, 0.0
    since_key = since_dt.strftime("%Y-%m-%d")
    rows = []
    for t in trades:
        ts = _to_utc(t.get("ts"))
        if ts is not None and ts.strftime("%Y-%m-%d") >= since_key:
            rows.append((ts, float(t.get("pnl") or 0.0)))
    rows.sort(key=lambda item: item[0])
    cum = peak = worst = 0.0
    for _ts, pnl in rows:
        cum += pnl
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    return cum, worst


def _load_strategy_cfg(cfg: Optional[dict] = None) -> dict[str, Any]:
    if cfg is not None:
        return dict(cfg)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    import strategy_config as sc  # noqa: E402

    return sc.load_strategy_config()


def capital_readiness(
    trades: list[dict],
    cfg: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Evaluasi syarat kenaikan modal bertahap ($20 -> $100 -> $200 batas akhir)."""
    active_cfg = _load_strategy_cfg(cfg)
    now_utc = _to_utc(now) or datetime.now(timezone.utc)

    risk_capital = float(active_cfg.get("risk_capital_usd", 200.0))
    max_dd_pct = float(active_cfg.get("max_drawdown_pct", 0.15))
    dd_since = int(active_cfg.get("drawdown_since_yyyymmdd", 20261203) or 20261203)
    stage_a_yyyymmdd = int(active_cfg.get("capital_stage_a_yyyymmdd", 0) or 0)

    g = edge_gate(trades)
    edge_ok = bool(g["passed"])
    dd_limit = max_dd_pct * risk_capital
    _net_reset, worst_dd_reset = _realized_stats_since(trades, dd_since)
    dd_guard_ok = worst_dd_reset < dd_limit

    cutoff_28d = now_utc - timedelta(days=STAGE_A_NET_WINDOW_DAYS)
    net_28d = sum(
        float(t.get("pnl") or 0.0)
        for t in trades
        if (ts := _to_utc(t.get("ts"))) is not None and ts >= cutoff_28d
    )
    net_28d_ok = net_28d > 0.0
    stage_a_ready = edge_ok and dd_guard_ok and net_28d_ok

    stage_a_dt = _parse_yyyymmdd(stage_a_yyyymmdd)
    stage_a_started = stage_a_dt is not None
    days_since_a = max(0, (now_utc.date() - stage_a_dt.date()).days) if stage_a_dt else 0
    days_21_ok = stage_a_started and days_since_a >= STAGE_B_MIN_DAYS
    net_since_a, dd_since_a = _realized_stats_since(trades, stage_a_yyyymmdd) if stage_a_started else (0.0, 0.0)
    net_since_a_ok = stage_a_started and net_since_a > 0.0
    dd_since_a_limit = STAGE_B_MAX_DRAWDOWN_PCT * CAPITAL_STAGE_A_USD
    dd_since_a_ok = stage_a_started and dd_since_a < dd_since_a_limit
    stage_b_ready = stage_a_ready and days_21_ok and net_since_a_ok and dd_since_a_ok

    current_stage = "A" if stage_a_started else "0"
    current_capital = CAPITAL_STAGE_A_USD if stage_a_started else CAPITAL_STAGE_0_USD
    pf_ex = g["ex_top"]["pf"]
    pf_lbl = "inf" if pf_ex == float("inf") else f"{pf_ex:.2f}"

    checks_a = [
        {
            "label": f"Gerbang edge ({g['realized']['n']}/{EDGE_MIN_TRADES} trade, exp=${g['realized']['expectancy']:+.4f}, PF ex-top={pf_lbl})",
            "passed": edge_ok,
        },
        {
            "label": f"Pengaman drawdown sejak {dd_since} (maks ${worst_dd_reset:.2f} < ${dd_limit:.2f})",
            "passed": dd_guard_ok,
        },
        {
            "label": f"Net {STAGE_A_NET_WINDOW_DAYS} hari terakhir > $0 (${net_28d:+.2f})",
            "passed": net_28d_ok,
        },
    ]
    checks_b = checks_a + [
        {
            "label": f"Durasi Tahap A >= {STAGE_B_MIN_DAYS} hari ({days_since_a} hari)",
            "passed": days_21_ok,
        },
        {
            "label": f"Net sejak Tahap A > $0 (${net_since_a:+.2f})",
            "passed": net_since_a_ok,
        },
        {
            "label": f"Drawdown sejak Tahap A < {STAGE_B_MAX_DRAWDOWN_PCT*100:.0f}% (${dd_since_a:.2f} < ${dd_since_a_limit:.2f})",
            "passed": dd_since_a_ok,
        },
    ]
    active_checks = checks_b if stage_a_started else checks_a

    if not edge_ok:
        if g["realized"]["n"] < EDGE_MIN_TRADES:
            rec = f"Belum setor: {g['realized']['n']}/{EDGE_MIN_TRADES} trade terukur."
        elif g["realized"]["expectancy"] <= 0:
            rec = f"Belum setor: expectancy terukur ${g['realized']['expectancy']:+.4f} (perlu > $0)."
        else:
            rec = f"Belum setor: PF tanpa {g['top_asset'] or '-'} baru {pf_lbl} (perlu > {EDGE_MIN_PF_EX_TOP:.1f})."
    elif not dd_guard_ok:
        rec = f"Belum setor: pengaman drawdown pernah terpicu (${worst_dd_reset:.2f} >= ${dd_limit:.2f})."
    elif not net_28d_ok:
        rec = f"Belum setor: net {STAGE_A_NET_WINDOW_DAYS} hari terakhir ${net_28d:+.2f} (perlu > $0)."
    elif not stage_a_started:
        rec = "Siap setor ke Tahap A ($100): seluruh syarat Tahap A terpenuhi."
    elif not days_21_ok:
        rec = f"Belum naik ke Tahap B: baru {days_since_a}/{STAGE_B_MIN_DAYS} hari di Tahap A."
    elif not net_since_a_ok:
        rec = f"Belum naik ke Tahap B: net sejak Tahap A ${net_since_a:+.2f} (perlu > $0)."
    elif not dd_since_a_ok:
        rec = f"Belum naik ke Tahap B: drawdown Tahap A ${dd_since_a:.2f} >= ${dd_since_a_limit:.2f}."
    else:
        rec = "Siap setor ke Tahap B ($200, batas akhir): seluruh syarat terpenuhi."

    return {
        "current_stage": current_stage,
        "current_capital_usd": current_capital,
        "target_stage": "B" if stage_a_started else "A",
        "target_capital_usd": CAPITAL_STAGE_B_USD if stage_a_started else CAPITAL_STAGE_A_USD,
        "stage_a_ready": stage_a_ready,
        "stage_b_ready": stage_b_ready,
        "edge_ok": edge_ok,
        "dd_guard_ok": dd_guard_ok,
        "net_28d_ok": net_28d_ok,
        "net_28d": net_28d,
        "days_since_a": days_since_a,
        "days_21_ok": days_21_ok,
        "net_since_a": net_since_a,
        "net_since_a_ok": net_since_a_ok,
        "dd_since_a": dd_since_a,
        "dd_since_a_ok": dd_since_a_ok,
        "checks": active_checks,
        "recommendation": rec,
        "projection_line": "Proyeksi batas akhir $200: 3%/bulan ≈ $6/bulan, 5%/bulan ≈ $10/bulan.",
    }


def format_capital_readiness_lines(readiness: dict[str, Any], markdown: bool = False) -> list[str]:
    stage_lbl = f"Tahap {readiness['current_stage']} (~${readiness['current_capital_usd']:.0f})" if readiness["current_stage"] == "0" else f"Tahap A (${readiness['current_capital_usd']:.0f})"
    next_lbl = f"Tahap {readiness['target_stage']} (${readiness['target_capital_usd']:.0f})"
    header = f"*Kesiapan modal ({stage_lbl} -> {next_lbl})*" if markdown else f"-- Kesiapan modal ({stage_lbl} -> {next_lbl}) --"
    lines = [header]
    for chk in readiness["checks"]:
        mark = "✓" if chk["passed"] else "✗"
        lines.append(f"  {mark} {chk['label']}")
    lines.append(readiness["recommendation"])
    lines.append(readiness["projection_line"])
    return lines


def _line(label: str, s: dict) -> str:
    pf = "inf" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (
        f"{label}: n={s['n']} WR={s['wr']*100:.1f}% net=${s['net']:+.4f} "
        f"avgW=${s['avg_win']:.4f} avgL=${s['avg_loss']:.4f} payoff={s['payoff']:.2f} "
        f"PF={pf} expectancy=${s['expectancy']:+.4f} funding=${s['funding']:+.4f}"
    )


def _append_group_breakdown(out: list[str], trades: list[dict], keys: tuple[str, ...]) -> None:
    groups: dict[str, dict[str, list]] = {
        "engine": defaultdict(list), "sumber exit": defaultdict(list), "alasan close": defaultdict(list),
    }
    for t in trades:
        groups["engine"][t.get("engine", "?")].append(t)
        groups["sumber exit"][t["src"]].append(t)
        groups["alasan close"][t["reason"][:48]].append(t)
    for title in keys:
        g = groups[title]
        out.append(f"\n-- per {title} --")
        for key, items in sorted(g.items(), key=lambda kv: -len(kv[1])):
            out.append(_line(key, stats(items)))


def report(
    trades: list[dict],
    legacy: int,
    cfg: Optional[dict] = None,
    now: Optional[datetime] = None,
    since: Optional[str] = None,
) -> str:
    since_dt = parse_since(since)
    if since_dt is None:
        out = [f"trades_dengan_pnl={len(trades)} legacy_excluded={legacy}", _line("SEMUA", stats(trades))]
        for day in sorted({t["ts"].date() for t in trades if t["ts"]}):
            out.append(_line(str(day), stats(t for t in trades if t["ts"] and t["ts"].date() == day)))

        _append_group_breakdown(out, trades, ("engine", "sumber exit", "alasan close"))

        out.append("\n-- per aset --")
        by_asset: dict[str, list] = defaultdict(list)
        for t in trades:
            by_asset[t["asset"]].append(t)
        for asset, items in sorted(by_asset.items(), key=lambda kv: sum(t["pnl"] for t in kv[1])):
            out.append(f"{asset}: n={len(items)} net=${sum(t['pnl'] for t in items):+.4f}")

        g = edge_gate(trades)
        out.append(
            f"\n-- gerbang edge (fill riil + trigger) -- {'LULUS' if g['passed'] else 'BELUM'}"
            f" top_asset={g['top_asset']} {'; '.join(g['reasons'])}"
        )
        out.append("")
        out.extend(format_capital_readiness_lines(capital_readiness(trades, cfg=cfg, now=now), markdown=False))
    else:
        since_trades = filter_trades_since(trades, since_dt)
        out = [
            f"trades_dengan_pnl={len(trades)} legacy_excluded={legacy} "
            f"baseline_since={since} trades_since_baseline={len(since_trades)}",
            "\n-- Semua data --",
            _line("SEMUA", stats(trades)),
        ]
        for day in sorted({t["ts"].date() for t in trades if t["ts"]}):
            out.append(_line(str(day), stats(t for t in trades if t["ts"] and t["ts"].date() == day)))

        _append_group_breakdown(out, trades, ("engine", "sumber exit", "alasan close"))

        out.append("\n-- per aset --")
        by_asset: dict[str, list] = defaultdict(list)
        for t in trades:
            by_asset[t["asset"]].append(t)
        for asset, items in sorted(by_asset.items(), key=lambda kv: sum(t["pnl"] for t in kv[1])):
            out.append(f"{asset}: n={len(items)} net=${sum(t['pnl'] for t in items):+.4f}")

        out.append(f"\n-- Sejak baseline sampling ({since}) --")
        out.append(_line(f"SEJAK {since}", stats(since_trades)))
        out.append(format_sampling_progress_line(sampling_progress(since_trades, since=since)))
        _append_group_breakdown(out, since_trades, ("engine", "sumber exit"))

        conc = concentration_check(since_trades, top_n=1)
        if conc["rest_n"] > 0:
            out.append(
                f"ketahanan: buang {conc['top_n']} trade terbaik -> sisa n={conc['rest_n']} "
                f"net=${conc['rest_net']:+.4f}"
                + ("  ⚠️ laba bergantung pada sedikit trade" if conc["fragile"] else "  (laba menyebar)")
            )

        g = edge_gate(since_trades)
        out.append(
            f"\n-- gerbang edge (fill riil + trigger, sejak {since}) -- {'LULUS' if g['passed'] else 'BELUM'}"
            f" top_asset={g['top_asset']} {'; '.join(g['reasons'])}"
        )
        out.append("")
        out.extend(
            format_capital_readiness_lines(capital_readiness(since_trades, cfg=cfg, now=now), markdown=False)
        )

    out.append("\n-- semua trade (urut waktu) --")
    for t in sorted(trades, key=lambda x: x["ts"].replace(tzinfo=None) if x["ts"] else datetime.min):
        ts = t["ts"].strftime("%m-%d %H:%M") if t["ts"] else "?"
        out.append(
            f"  {ts}Z {t['asset']:8s} {t['side']:5s} pnl=${t['pnl']:+.4f} "
            f"margin=${t['margin']:.2f} src={t['src']} reason={t['reason'][:40]}"
        )
    return "\n".join(out)


def _format_summary_stat_line(prefix: str, s: dict) -> str:
    if s["pf"] != float("inf"):
        return f"{prefix}: n={s['n']} WR={s['wr']*100:.0f}% net=${s['net']:+.2f} PF={s['pf']:.2f}"
    return f"{prefix}: n={s['n']} net=${s['net']:+.2f}"


def telegram_summary(
    trades: list[dict],
    legacy: int,
    last_days: int = 7,
    cfg: Optional[dict] = None,
    now: Optional[datetime] = None,
    since: Optional[str] = None,
) -> str:
    """Ringkasan pendek untuk Telegram: total, N hari terakhir, opsional baseline, progres gerbang edge, kesiapan modal."""
    since_dt = parse_since(since)
    s_all = stats(trades)
    dated = [t for t in trades if t["ts"]]
    recent: list[dict] = []
    if dated:
        last = max(t["ts"] for t in dated)
        cutoff = last - timedelta(days=last_days)
        recent = [t for t in dated if t["ts"] >= cutoff]
    s_rec = stats(recent)

    eval_trades = filter_trades_since(trades, since_dt) if since_dt is not None else trades
    g = edge_gate(eval_trades)
    pf_ex = "inf" if g["ex_top"]["pf"] == float("inf") else f"{g['ex_top']['pf']:.2f}"
    status = "LULUS" if g["passed"] else "BELUM"
    total_label = "Semua data" if since_dt is not None else "Total"

    lines = [
        "📊 *Walt — Laporan Kinerja Harian*",
        _format_summary_stat_line(total_label, s_all),
        f"{last_days} hari: n={s_rec['n']} WR={s_rec['wr']*100:.0f}% net=${s_rec['net']:+.2f}",
    ]
    if since_dt is not None:
        s_since = stats(eval_trades)
        lines.append(_format_summary_stat_line(f"Sejak baseline ({since})", s_since))
        gate_label = f"Gerbang edge (sejak {since})"
    else:
        gate_label = "Gerbang edge"

    lines.extend([
        f"{gate_label}: *{status}* — {g['realized']['n']}/{EDGE_MIN_TRADES} trade terukur, "
        f"expectancy=${g['realized']['expectancy']:+.4f}, PF tanpa {g['top_asset'] or '-'}={pf_ex}",
        f"(baris warisan dikeluarkan: {legacy})",
    ])
    # Progres sampel + ketahanan laba: dua hal yang paling sering disalahbaca dari angka total.
    if since_dt is not None:
        lines.append("")
        lines.append(format_sampling_progress_line(sampling_progress(eval_trades, since=since)))
    # top_n=1: dengan sampel kecil, membuang 3 trade terlalu agresif untuk menyimpulkan.
    # Satu trade terbaik yang menyumbang hampir seluruh laba sudah cukup jadi tanda bahaya.
    conc = concentration_check(eval_trades, top_n=1)
    if conc["rest_n"] > 0:
        lines.append(
            f"🧪 Ketahanan: buang {conc['top_n']} trade terbaik -> sisa n={conc['rest_n']} "
            f"net=${conc['rest_net']:+.2f}"
            + ("  ⚠️ laba bergantung pada sedikit trade" if conc["fragile"] else "  (laba menyebar)")
        )
    lines.extend(format_capital_readiness_lines(capital_readiness(eval_trades, cfg=cfg, now=now), markdown=True))
    return "\n".join(lines)


def _load_env() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            key, sep, val = line.strip().partition("=")
            if sep and key.strip() == "GOOGLE_SHEET_ID":
                os.environ.setdefault("GOOGLE_SHEET_ID", val.strip().strip("\"'"))


def main(argv: Optional[list[str]] = None) -> int:
    _reconfigure_stdout()
    _load_env()
    parser = argparse.ArgumentParser(description="Metrik kinerja dari tab Closed_Positions (read-only).")
    parser.add_argument("--telegram", action="store_true", help="kirim ringkasan ke Telegram")
    parser.add_argument("--since", default=None, help="filter blok sampling sejak YYYY-MM-DD (UTC)")
    parser.add_argument(
        "--baseline",
        action="store_true",
        help=f"pakai tanggal baseline sampling bawaan ({SAMPLING_BASELINE_DATE})",
    )
    parser.add_argument(
        "--all-regimes",
        action="store_true",
        help="hitung semua trade lintas rezim strategi (default: hanya sejak baseline sampel)",
    )
    args = parser.parse_args(argv)
    # Default = hanya rezim strategi yang sedang diukur. Angka lintas-rezim mencampur
    # strategi lama dan baru, sehingga bisa menyesatkan (60 vs 22 pada 2026-12-11).
    if args.all_regimes:
        since = args.since
    else:
        since = args.since or SAMPLING_BASELINE_DATE
    try:
        parse_since(since)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import sheet_logger  # noqa: E402

    rows, status = sheet_logger.fetch_sheet_csv_rows_ex("Closed_Positions", expected_col_name="Exit Price ($)")
    print(f"status={status} rows={max(0, len(rows) - 1)}")
    if not rows:
        return 1
    trades, legacy = parse_trades(rows)
    print(report(trades, legacy, since=since))
    if args.telegram:
        from notifier import send_telegram  # noqa: E402

        send_telegram(telegram_summary(trades, legacy, since=since))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
