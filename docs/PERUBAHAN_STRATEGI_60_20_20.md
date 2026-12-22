# Evolusi Strategi Walt: 3 Engine + 60/20/20

**Tanggal:** 22 Desember 2026 (commit e162725, main branch)  
**Ruang lingkup:** dokumentasi perubahan strategi Walt  
**Status:** Strategi aktif di produksi (PR #35–#39 terintegrasi)

> [!IMPORTANT]
> Strategi Walt berevolusi dari pendekatan yang berpusat pada funding carry dan pemindaian berjeda menjadi arsitektur **3 mesin pencari peluang**, penilaian **TradingView/Funding/Berita berbobot 60/20/20**, dan **Radar 10-Menit Zero-Wait**. Semua sinyal melewati empat veto keras dan tujuh lapis proteksi sebelum eksekusi. Sistem memperluas peluang LONG dan SHORT dengan batas risiko, validasi stop-loss, dan pemantauan posisi.

## Alur keputusan

```mermaid
flowchart LR
    E1["Engine 1: Funding Carry"] --> B["Otak Keputusan: 60/20/20 + 4 Hard Veto"]
    E2["Engine 2: Price Forecast"] --> B
    E3["Engine 3: TradingView MTF Trend"] --> B
    B --> P["7 Lapis Proteksi Anti-Margin-Call"]
    P --> X["Eksekusi Walt"]
    X --> R["Risk Monitor + TV Trend-Break Profit Lock + Radar 10-Menit Zero-Wait"]
```

## Perbandingan strategi

| Dimensi | Strategi Lama | Strategi Baru Terbaik Saat Ini | Dampak Praktis |
|---|---|---|---|
| Sumber peluang | Utamanya pemindaian funding carry | Tiga mesin: funding, price forecast, dan TradingView MTF | Peluang berasal dari carry, pembalikan harga, dan kelanjutan tren |
| Arah trading | Dominan satu arah menurut tanda funding; SHORT Engine 1 pernah dibatasi | LONG dan SHORT pada jalur yang memenuhi aturan mesinnya | Peluang dua arah; pembatas Engine 1 tetap berlaku tersendiri |
| Cakupan komoditas | Cakupan daftar aset lebih sempit | Seluruh komoditas aktif Walt yang lolos filter masing-masing engine | Universe mengikuti kontrak aktif dan syarat likuiditas/risiko |
| Otak keputusan | Filter riset dan aturan per engine | `DECISION_ENGINE=tv_weighted`: 60% TV + 20% Funding + 20% Berita/AI, dengan hard veto | Tren menjadi komponen utama, berita dan funding memberi konteks |
| Efisiensi token AI | Riset swarm hingga 5 panggilan per aset | `RESEARCH_MODE=oak_single`, satu panggilan per aset; `enable_thinking=False` pada jalur yang mendukungnya | Mengurangi panggilan dan latensi; estimasi peningkatan sampai 9x pada kondisi yang sesuai |
| Kecepatan deteksi | Siklus pemindaian berjeda, termasuk tidur 12 jam pada pola lama | Radar kontinu tiap 10 menit, Zero-Wait | Peluang intrahari berpotensi terdeteksi lebih cepat |
| Validasi order dan SL | Preview dan proteksi order standar | `ALLOW_PREVIEW_WITHOUT_STOP_ECHO=true`, konfirmasi SL pasca-fill, dan `_prune_unprotected_positions()` | Posisi tanpa perlindungan dapat ditangani setelah fill |
| Kunci profit dinamis | TP/SL statis atau berbasis kondisi umum | TV Trend-Break Profit Lock | Profit yang memenuhi syarat dapat dikunci saat MA 1H berbalik |
| Sumber data teknikal | Indikator dan pemindai terdahulu | TradingView `/global/scan` melalui TV CLI `v0.42.0`, dengan SHA-256 saat instalasi | Pemindaian MTF punya sumber dan versi CLI teridentifikasi |
| Ranking lintas engine | Ranking terutama menurut skor atau funding jalur masing-masing | Ranking gabungan `Net-Edge` | Peluang lintas jalur diurutkan menurut edge bersih yang diperkirakan |

## Rincian strategi saat ini

### Tiga mesin pencari peluang

#### Engine 1 — Funding Carry

Mencari kontrak dengan funding harian ekstrem, ambang `|FR| >= 0,50%/hari`. SHORT dikendalikan oleh `ALLOW_ENGINE1_SHORT=true`; default dalam kode adalah `false`. Syarat ekonomi tambahan yang diminta adalah E5 + K4 dengan breakeven paling lama 24 jam. Jalur ini tetap tunduk pada whitelist dan filter likuiditas bot.

#### Engine 2 — Price Forecast

- **2A Crypto:** seluruh aset crypto yang diizinkan kecuali memecoin dalam blacklist.
- **2B Saham AS:** LONG pada dip dengan `z <= -1,8` dan `RSI <= 32`. SHORT anti-squeeze dengan `z >= +2,0`, `RSI >= 70`, exhaustion terkonfirmasi, serta `bull_pressure < 65`.
- **2C Komoditas:** seluruh komoditas aktif Walt, LONG maupun SHORT, jika lolos filter engine dan proteksi portofolio.

#### Engine 3 — TradingView MTF Trend

Diaktifkan melalui `TV_ENGINE3_ENABLED=on`. Setup LONG mensyaratkan MA 4 jam minimal `+0,30`, MA 1 jam minimal `+0,40`, `Close > EMA20 > EMA50`, `ADX >= 22`, `+DI > -DI`, `MACD > Signal`, perubahan 15 menit minimal `+0,15`, serta RSI 42 sampai 68. Setup SHORT mencerminkan tren negatif dengan RSI 32 sampai 58.

Filter umum Engine 3: `ATR/Close >= 0,60%`, adverse funding maksimal `0,15%/hari`, `net_edge >= +0,18%`, stop-loss 1,5% sampai 3,5%, take-profit minimal 1,6 kali stop-loss, dan batas tahan 36 jam. Kandidat dirangking berdasarkan net edge.

### Otak keputusan 60/20/20

Dengan `DECISION_ENGINE=tv_weighted`:

```text
S_total = 0.60 * S_TV + 0.20 * S_Fund + 0.20 * S_News
```

| Keputusan | Syarat skor | Ukuran |
|---|---|---|
| GO | `S_total >= +0,35` dan `S_TV >= +0,15` | 1,0x–1,2x sesuai pengali keyakinan dan batas risiko |
| HALF | `S_total >= +0,18` dan `S_TV >= +0,05` | 0,5x; tetap harus memenuhi floor order dan batas portofolio |
| SKIP | Tidak memenuhi syarat atau terkena veto | Tidak membuka posisi |

Empat hard veto membatalkan entry:

1. **Earnings:** saham AS tanpa riset segar E3 atau berada dalam jendela earnings H-7.
2. **Katalis risiko:** `P5 >= 0,70`.
3. **Counter-trend keras:** `S_TV <= -0,45` atau tren berlawanan kuat dengan `ADX >= 35`.
4. **Berita buruk:** `S_News <= -0,55` ketika `S_TV < +0,45`.

Market Gravity bertindak sebagai booster skor/keyakinan. Ia tidak menghapus whitelist, hard veto, validasi order, atau proteksi risiko.

### Radar kontinu 10-Menit Zero-Wait

`TV_CONTINUOUS_RADAR=on` menjalankan pemindaian berkala melalui workflow [risk-monitor.yml](../.github/workflows/risk-monitor.yml). Alur radar dirancang berjalan saat interval workflow kurang dari 55 menit maupun saat `GEAR_0_IDLE`. Implementasi menggunakan cooldown 8 menit, satu lock `walt-trading-account`, tanpa rotasi OAuth tambahan, dan tanpa spam Telegram ketika tidak ada eksekusi. Jalur riset diselaraskan dengan `RESEARCH_MODE=oak_single`.

### Tujuh lapis proteksi anti-margin-call

1. **Leverage:** `MAX_LEVERAGE=2`.
2. **Cadangan kas:** buffer 15% tidak dialokasikan untuk entry.
3. **Konsentrasi posisi:** plafon 15% ekuitas akun per posisi.
4. **Floor order:** minimum margin `$2,50 USDC`; ukuran di bawah floor harus diskip.
5. **Stop-loss terlindungi:** ATR SL maksimal 3,5%; validasi SL diteruskan setelah fill. Preview tanpa echo SL hanya diizinkan bila toggle aktif dan stop valid. `_prune_unprotected_positions()` menangani posisi tanpa proteksi.
6. **Kunci profit dan circuit breaker:** TV Trend-Break Profit Lock aktif mulai profit `+0,75%`; saat MA 1H berbalik, kunci `+0,30%`. Circuit breaker rugi harian `-3%` dan peak drawdown guard 15% dari basis risiko `$200 USDC` menghentikan entry sesuai kondisi guard.
7. **Jeda dan jam nonaktif:** cooldown 3 jam pasca-close serta `OFF_HOURS_HOLD_POLICY=hybrid` untuk pengelolaan posisi di luar jam pasar saham.

## Audit dan status parameter

### Pembersihan variabel dan secret

Daftar pembersihan telah selesai pada PR #35–#39:
- Variabel GitHub `DASHSCOPE_MODEL_V3_GLM`, `DASHSCOPE_MODEL_V4_GLM`, dan `DASHSCOPE_MODEL_AGG_FALLBACK` sudah **dihapus**.
- Secret duplikat salah ketik `GH_PATH` sudah **dihapus**.
- `GH_PAT` tetap aktif sebagai PAT utama dengan izin Secrets + Variables read/write.
- `DASHSCOPE_API_GEMINI_KEY` dipertahankan sebagai cadangan darurat untuk router ClassAI.
- Workflow `risk-monitor.yml` meneruskan `RESEARCH_MODE=oak_single` untuk riset terpusat.

### Perubahan peran `STRATEGY_CONFIG_JSON`

`STRATEGY_CONFIG_JSON` tetap menjadi kanal konfigurasi runtime. Parameter yang historisnya mengatur Engine 1, misalnya ambang funding, harus dibaca sesuai cakupan pemakaiannya: sebagian aturan funding hanya berlaku di Engine 1, sedangkan batas risiko, sizing, cooldown, riset, dan proteksi eksekusi berlaku lintas engine. Toggle engine dan keputusan TV memiliki variabel khusus. Rujuk pemanggil serta fallback aktual di [strategy_config.py](../strategy_config.py) dan [walt_bot.py](../walt_bot.py).

### Parameter inti yang menggerakkan bot

| Kelompok | Parameter inti |
|---|---|
| Keputusan dan radar | `DECISION_ENGINE=tv_weighted`, `TV_CONTINUOUS_RADAR=on`, `TV_ENGINE3_ENABLED=on` |
| Riset | `RESEARCH_MODE=oak_single`, riset segar E3 untuk saham AS, pengayaan snapshot untuk Telegram daily-scan (PR #38) |
| Funding | `MIN_FUNDING_DAILY=0,50%`, `ALLOW_ENGINE1_SHORT` (default kode `false`), `expected_hold_hours=36,0` (selaras Engine 3) |
| Risiko akun | `MAX_LEVERAGE=2`, buffer kas 15%, plafon posisi 15%, `risk_capital_usd=USDC` (peak drawdown guard 15% aktif nyata), circuit breaker harian `-3%`, cooldown 3 jam |
| Eksekusi dan proteksi | `ALLOW_PREVIEW_WITHOUT_STOP_ECHO`, konfirmasi SL pasca-fill, `_prune_unprotected_positions()`, `OFF_HOURS_HOLD_POLICY=hybrid` |
| Data dan ranking | TradingView `/global/scan`, TV CLI `v0.42.0`, ranking `Net-Edge`, filter ATR, adverse funding, SL/TP dan batas tahan per setup |

## Pembaruan produksi: PR #38 dan PR #39

### PR #38 — Pengayaan Snapshot untuk Telegram Daily-Scan

Workflow `daily-scan.yml` sekarang meneruskan `v_snapshots` yang berisi skor tertimbang TV60/F20/N20 untuk setiap sinyal evaluasi. Format pelaporan Telegram diperkaya dengan informasi agregat:
- **Skor tertimbang:** `S_total = 0.60 × S_TV + 0.20 × S_Fund + 0.20 × S_News`
- **Kunci profit (TV Trend-Break):** jika posisi aktif memenuhi syarat MA 1H berbalik, Telegram melaporkan persiapan kunci.
- **Logging Data Training:** setiap riset AI yang divalidasi otomatis dicatat ke tab Google Sheet `Data Training` dengan kolom snapshot tersimpan untuk auditabilitas downstream SFT.

### PR #39 — Uji Out-of-Sample Ichimoku & Fib (Tools)

Peralatan `tools/ichimoku_fib_backtest.py` menguji tiga varian filter penghentian order Engine 3:

| Varian | Jumlah Trade | Win Rate | Net Return | Profit Factor | Max Drawdown | Status Produksi |
|---|---|---|---|---|---|---|
| **Baseline Engine 3 (TV_ICHIMOKU_FILTER=off)** | 49 | 51,0% | +19,44% | 1,31 | 11,47% | ✅ **AKTIF** |
| Engine 3 + Ichimoku Kumo + Kijun SL + Fib 1.618x | 53 | 35,8% | -28,54% | 0,65 | 30,22% | ⚠️ Opt-in (default off) |
| Confirmed Reversal Flip (SAR) | 50 | 38,0% | -19,43% | 0,73 | 26,52% | ❌ Tidak diaktifkan — hindari double whipsaw pada modal modal USDC |

Kesimpulan: varian filter tambahan menunjukkan penurunan performansi OOS signifikan. Baseline Engine 3 tetap dipakai di produksi; varian alternatif tersedia untuk riset masa depan tetapi tidak direkomendasikan pada ekuitas kecil.

## Referensi repositori

- [walt_bot.py](../walt_bot.py) — keputusan engine, validasi order, risiko, proteksi posisi, radar, dan profit lock.
- [tv_signal_engine.py](../tv_signal_engine.py) — keputusan berbobot, sinyal TradingView MTF, dan radar.
- [tools/install_tv_cli.py](../tools/install_tv_cli.py) — pemasangan TV CLI dengan versi dan pemeriksaan integritas.
- [price_forecast.py](../price_forecast.py) — strategi forecast Engine 2.
- [llm_research.py](../llm_research.py) — mode riset dan analisis berita/AI.
- [strategy_config.py](../strategy_config.py) — konfigurasi runtime.
- [market_chart.py](../market_chart.py) — data/chart pasar.
- [.github/workflows/risk-monitor.yml](../.github/workflows/risk-monitor.yml) — workflow pemantauan dan radar.
- [STRATEGY.md](../STRATEGY.md) — dokumentasi strategi sebelumnya dan catatan evolusi.