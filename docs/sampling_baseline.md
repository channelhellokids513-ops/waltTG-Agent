# Baseline Fase Pengambilan Sampel Strategi

- **Tanggal mulai sampling:** `2026-12-03` (UTC)
- **Commit baseline `main`:** `643437ea46d84a0f74c04a473726462f376d2853` (`643437e`, pasca PR #15)
- **Hash versi konfigurasi (`STRATEGY_PARAM_SPECS`):** `07697e23`

## Aturan Freeze Selama Sampling

Untuk menjaga homogenitas sampel gerbang *edge* (`n >= 50` *fill riil* / `autoclose_trigger`, `expectancy > 0`, `profit factor > 1.2` tanpa aset terbaik):

1. Parameter strategi, ambang sinyal, *leverage*, *sizing*, dan logika entry/exit **dibekukan** mulai `2026-12-03` UTC sampai target sampel tercapai (atau dihentikan darurat bila *circuit breaker* / *drawdown guard* terpicu).
2. Evaluasi harian (`tools/perf_metrics.py --since 2026-12-03` dan `.github/workflows/perf-report.yml`) memisahkan blok **Semua data** (historis pra-baseline) dan **Sejak baseline sampling (`2026-12-03`)**, serta menghitung **gerbang *edge*** dan **kesiapan modal** hanya dari trade sejak baseline.
3. Hanya perubahan non-strategi (observabilitas, format notifikasi, sanitasi, tes) yang boleh masuk ke `main` selama periode ini.

## Snapshot `STRATEGY_CONFIG_JSON` (GitHub Repository Variable, Non-Rahasia)

```json
{
  "crypto_research_top_n": 3,
  "daily_loss_limit_pct": 0.03,
  "default_sl_pct": 0.015,
  "expected_hold_hours": 24.0,
  "forecast_max_scan_assets": 0,
  "grav_boost_curve": 1.5,
  "grav_boost_max_pct": 0.3,
  "grav_boost_min_score": 80.0,
  "grav_long_min_bull_pressure": 52.0,
  "grav_short_min_bear_pressure": 55.0,
  "max_entries_per_asset_24h": 2,
  "max_entries_per_day": 6,
  "max_p5_risk": 0.7,
  "max_research_age_hours": 13.0,
  "min_funding_daily": 0.005,
  "reentry_cooldown_hours": 3.0,
  "stock_forecast_max_signals": 2,
  "tp_calm_pct": 0.025,
  "tp_volatile_pct": 0.03
}
```
