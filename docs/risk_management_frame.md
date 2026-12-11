# Rumusan Manajemen Risiko — Walt Perps

Status: **DOKUMEN RANCANGAN, BELUM DIIMPLEMENTASIKAN**
Dibuat: 2026-12-12
Dasar: sampel `22/50` sejak baseline `2026-12-03`

> Dokumen ini **tidak mengubah perilaku trading apa pun**. Ia mencatat apa yang
> harus diputuskan saat sampel 50 terkumpul, dan apa yang saat ini gagal dalam senyap.

---

## 1. Yang memutuskan — dan yang MENGIRA memutuskan

Kesalahpahaman yang perlu dikoreksi lebih dulu, karena ia menentukan seluruh rumusan:

| Anggapan | Kenyataan |
|---|---|
| "Bot Python yang mengambil keputusan" | **Tidak.** Tidak ada loop belajar di repo (`learning`, `auto_adjust`, `tune` = 0 hasil) |
| "Bot menyesuaikan SL/TP dari hasil" | Tidak. Hanya lewat `/set_strategy` manual di Telegram, atau edit kode |
| "Bot mengeksekusi sendiri" | **Benar.** Entry/exit otomatis tanpa konfirmasi |

Jadi sistem saat ini adalah **otomasi eksekusi dengan parameter tetap**, bukan sistem belajar.
Setiap angka (SL 1.5%, TP 2.0%, margin, leverage) ditetapkan manusia.

**Implikasi:** "manajemen risiko yang baik" berarti memilih **berapa banyak keputusan
yang dipindahkan dari manusia ke kode** — dan otonomi tidak boleh datang lebih cepat
daripada bukti yang mendukungnya.

---

## 2. Pengaman yang SUDAH ada

Jangan dibangun ulang. Semua di `strategy_config.py` dengan batas aman di `STRATEGY_PARAM_SPECS`:

| Parameter | Nilai | Fungsi |
|---|---|---|
| `max_entries_per_asset_24h` | 2 | frekuensi per aset |
| `max_entries_per_day` | 8 | frekuensi total |
| `daily_loss_limit_pct` | 0.05 | circuit breaker harian |
| `max_drawdown_pct` | 0.15 | stop entry saat rugi 15% × $200 = $30 |
| `risk_capital_usd` | 200 | modal acuan (batas pemilik) |
| `reentry_cooldown_hours` | 3 | jeda re-entry |
| `max_slots_cap` | 15 | batas slot terbuka |

Batas aman bekerja: `risk_capital_usd` tidak bisa dinaikkan melewati $200 lewat Telegram.

---

## 3. Lubang fail-open — pengaman yang gagal dalam SENYAP

Ini **bukan** pilihan strategi. Ini kasus di mana pengaman seharusnya menahan, tetapi
justru membiarkan. Semua bersifat "gagal-terbuka" (fail-open), sehingga kegagalan
menghasilkan lebih banyak risiko, bukan lebih sedikit.

| # | Lokasi | Perilaku saat gagal | Seharusnya |
|---|---|---|---|
| G1 | `walt_bot.py:4195` | `GO` melewati batas frekuensi | batas berlaku untuk semua jalur entry |
| G2 | `walt_bot.py:4299` | `start_eq <= 0` → `return False, "OK"` (breaker lolos) | fail-closed: anggap tripped |
| G8 | `walt_bot.py:2456` | `unprotected_positions_block_entry` gagal-terbuka | fail-closed bila status tak terbaca |
| G10 | drawdown guard | abaikan baris tanpa PnL | hitung atau blokir, jangan diam |

**Contoh nyata G2:** bila ekuitas awal hari terbaca `0`, circuit breaker harian
**tidak menyala**, dan bot terus entry walau hari itu sudah rugi besar.

**Bukti kode G2:**
```python
start_eq = float(cb.get("start_equity") or total_equity)
if start_eq <= 0:
    return False, "OK"      # ← lolos, padahal data tidak valid
```

---

## 4. Apa yang dikatakan data (n=22)

Ringkas, jangan dipakai sebagai kesimpulan akhir — sampel terlalu kecil.

```
n=22  WR=68.2%  net=+$0.4319  PF=1.35  expectancy=+$0.0196
```

### Uji ketahanan — INI yang paling penting
```
Buang 3 trade terbaik (GRAM +0.311, ZRO +0.309, ENA +0.305):
  sisa n=19 → net = −$0.4932, PF 0.60
```
Tiga trade menyumbang **214%** dari net. Tanpa mereka, 19 sisanya rugi.

Statistik pendukung:
- Wilson 95% CI win rate: **47.3% – 83.6%** → memuat 50%, keunggulan **belum terbukti**
- Bootstrap expectancy: **−$0.049 .. +$0.089**, probabilitas positif **70%**

### Sumber kerugian
```
SL         : n=6  net=−$1.1359  WR 0%
Non-SL     : n=16 net=+$1.5678  WR 94%
```
`avgLoss ($0.175) > avgWin ($0.111)` → payoff 0.63. SL terlalu lebar relatif TP.

### Kandidat terlemah
- **Komoditas**: n=7 net=−$0.170 vs crypto n=15 net=+$0.602
- **BRENTOIL**: n=5 net=−$0.197, menang kecil (+0.015/+0.035/+0.041), kalah besar (−0.143/−0.145)
- Catatan: komoditas bisa `GO` saat riset menyatakan **"tidak ada data sama sekali"**

---

## 5. Urutan keputusan saat 50 trade tercapai

Jangan lompat urutan. Setiap langkah menunggu bukti dari langkah sebelumnya.

### Langkah 0 — Gratis, tanpa risiko strategi
- Tutup lubang fail-open (G1, G2, G8, G10). **Tidak mengubah entry/exit sama sekali**,
  hanya memastikan pengaman benar-benar menyala.
- Prasyarat: tetap wajib pass `tests` hijau di PR.

### Langkah 1 — Ukur ulang dengan sampel penuh
- Jalankan `tools/perf_metrics.py` (default sudah baseline).
- Wajib lolos **uji ketahanan**: buang 3 trade terbaik, sisa harus tetap positif.
- Wajib lolos **gerbang edge**: `n_realized >= 50`, `PF ex-top > 1.2`, `expectancy > 0`.

### Langkah 2 — Baru pertimbangkan perubahan strategi
Hanya jika Langkah 1 lolos:
- **SL vs TP**: perbaiki payoff 0.63 lebih dulu, karena inilah akar kerugian.
- **Komoditas**: pertimbangkan turunkan ke HALF size atau SKIP bila tanpa data.
- **BRENTOIL**: pertimbangkan batas rugi per aset.
- Setiap perubahan: **satu variabel per PR**, lalu lanjutkan pengumpulan sampel baru.

### Langkah 3 — Otonomi (paling akhir, opsional)
- Baru bermakna setelah ada edge terbukti **dan** mekanisme evaluasi.
- Tanpa edge, bot belajar dari kebisingan → memindahkan kerugian ke sistem.

---

## 6. Aturan yang tidak boleh dilanggar

1. **Modal maksimum $200.** Tidak pernah dinaikkan.
2. **Leverage tidak pernah dinaikkan.**
3. **Fail-closed, bukan fail-open** untuk semua pengaman baru.
4. **Satu variabel per PR.** Perubahan campuran tidak bisa dievaluasi.
5. **Tes hijau sebelum merge.** Branch `main` dilindungi.
6. **Data sampel tidak dicampur antar-rezim strategi.** Baseline `2026-12-03` adalah batasnya.
7. **Angka laporan harus jujur.** Rasio >100%, atau total lintas-rezim tanpa tanda, akan menyesatkan.

---

## 7. Yang sengaja TIDAK dilakukan sekarang

Dicatat agar tidak dianggap kelalaian:

- SL/TP tidak diubah (pemilik: strategi dibekukan sampai 50 trade)
- Batas rugi per aset tidak ditambahkan (keputusan pemilik 2026-12-12)
- Komoditas `GO` pada `neutral` tidak diubah (akan merusak homogenitas sampel)
- Loop belajar otomatis tidak dibuat (tanpa edge terbukti = belajar dari kebisingan)

---

## 8. Ringkasan satu paragraf

Sistem sekarang adalah otomasi eksekusi dengan parameter tetap yang ditetapkan manusia,
bukan bot yang belajar. Pengaman dasar sudah ada dan berbatas aman, tetapi empat
pengaman masih gagal-terbuka (G1, G2, G8, G10) — ini cacat keandalan, bukan pilihan
strategi, dan menutupnya tidak mengubah perilaku entry/exit. Dengan 22 sampel, hasil
yang terlihat bagus (PF 1.35) ternyata **bergantung pada 3 trade** dan keunggulannya
belum terbukti secara statistik; oleh sebab itu strategi tetap dibekukan sampai 50 trade,
dg evaluasi wajib menyertakan uji ketahanan sebelum ada perubahan apa pun.
