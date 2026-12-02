"""Metrik kinerja dari tab `Closed_Positions` (read-only, tanpa kredensial Walt).

Dipindah dari `logs_audit/perf_metrics.py` (gitignored) agar teruji dan terlacak.

Aturan data (lihat evaluasi 2026-12-02):
- Baris WARISAN (sebelum kolom `Exit Price Source` diisi) yang PnL-nya 0 dikeluarkan dari metrik:
  PnL 0 di sana berarti "tidak tercatat", bukan impas. Sheet TIDAK diubah (ledger = jejak audit).
- Metrik dipisah per sumber harga exit. Hanya fill riil + `autoclose_trigger` yang dipakai untuk klaim edge.
- Gerbang edge (P5): n (fill riil + autoclose_trigger) >= 50, expectancy > 0, profit factor > 1.2 TANPA aset terbaik.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from datetime import datetime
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


def _line(label: str, s: dict) -> str:
    pf = "inf" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return (
        f"{label}: n={s['n']} WR={s['wr']*100:.1f}% net=${s['net']:+.4f} "
        f"avgW=${s['avg_win']:.4f} avgL=${s['avg_loss']:.4f} payoff={s['payoff']:.2f} "
        f"PF={pf} expectancy=${s['expectancy']:+.4f} funding=${s['funding']:+.4f}"
    )


def report(trades: list[dict], legacy: int) -> str:
    out = [f"trades_dengan_pnl={len(trades)} legacy_excluded={legacy}", _line("SEMUA", stats(trades))]
    for day in sorted({t["ts"].date() for t in trades if t["ts"]}):
        out.append(_line(str(day), stats(t for t in trades if t["ts"] and t["ts"].date() == day)))

    groups: dict[str, dict[str, list]] = {
        "engine": defaultdict(list), "sumber exit": defaultdict(list), "alasan close": defaultdict(list),
    }
    for t in trades:
        groups["engine"][t.get("engine", "?")].append(t)
        groups["sumber exit"][t["src"]].append(t)
        groups["alasan close"][t["reason"][:48]].append(t)
    for title, g in groups.items():
        out.append(f"\n-- per {title} --")
        for key, items in sorted(g.items(), key=lambda kv: -len(kv[1])):
            out.append(_line(key, stats(items)))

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
    out.append("\n-- semua trade (urut waktu) --")
    for t in sorted(trades, key=lambda x: x["ts"].replace(tzinfo=None) if x["ts"] else datetime.min):
        ts = t["ts"].strftime("%m-%d %H:%M") if t["ts"] else "?"
        out.append(
            f"  {ts}Z {t['asset']:8s} {t['side']:5s} pnl=${t['pnl']:+.4f} "
            f"margin=${t['margin']:.2f} src={t['src']} reason={t['reason'][:40]}"
        )
    return "\n".join(out)


def telegram_summary(trades: list[dict], legacy: int, last_days: int = 7) -> str:
    """Ringkasan pendek untuk Telegram: total, N hari terakhir, progres gerbang edge."""
    from datetime import timedelta

    s_all = stats(trades)
    dated = [t for t in trades if t["ts"]]
    recent: list[dict] = []
    if dated:
        last = max(t["ts"] for t in dated)
        cutoff = last - timedelta(days=last_days)
        recent = [t for t in dated if t["ts"] >= cutoff]
    s_rec = stats(recent)
    g = edge_gate(trades)
    pf_ex = "inf" if g["ex_top"]["pf"] == float("inf") else f"{g['ex_top']['pf']:.2f}"
    status = "LULUS" if g["passed"] else "BELUM"
    lines = [
        "📊 *Walt — Laporan Kinerja Harian*",
        f"Total: n={s_all['n']} WR={s_all['wr']*100:.0f}% net=${s_all['net']:+.2f} PF={s_all['pf']:.2f}"
        if s_all["pf"] != float("inf") else f"Total: n={s_all['n']} net=${s_all['net']:+.2f}",
        f"{last_days} hari: n={s_rec['n']} WR={s_rec['wr']*100:.0f}% net=${s_rec['net']:+.2f}",
        f"Gerbang edge: *{status}* — {g['realized']['n']}/{EDGE_MIN_TRADES} trade terukur, "
        f"expectancy=${g['realized']['expectancy']:+.4f}, PF tanpa {g['top_asset'] or '-'}={pf_ex}",
        f"(baris warisan dikeluarkan: {legacy})",
    ]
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


def main() -> int:
    _reconfigure_stdout()
    _load_env()
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import sheet_logger  # noqa: E402

    rows, status = sheet_logger.fetch_sheet_csv_rows_ex("Closed_Positions", expected_col_name="Exit Price ($)")
    print(f"status={status} rows={max(0, len(rows) - 1)}")
    if not rows:
        return 1
    trades, legacy = parse_trades(rows)
    print(report(trades, legacy))
    if "--telegram" in sys.argv:
        from notifier import send_telegram  # noqa: E402

        send_telegram(telegram_summary(trades, legacy))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
