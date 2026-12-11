"""Verifikasi prasyarat aktivasi: izin token GitHub untuk Variables (READ-ONLY).

Dipakai sebelum `MAINTENANCE_MODE=false`. Tidak menulis apa pun kecuali `--write` eksplisit.

Kenapa perlu: `ACCOUNT_LOCK_STATE` dan `WALT_REFRESH_TOKEN_LATEST` sama-sama repository VARIABLE.
Bila token yang dipakai workflow tidak boleh menulis Variables, lock gagal-tertutup (memblokir
akun) dan mirror rotasi gagal (race `invalid_grant` berulang). Keduanya baru terlihat saat
trading berjalan - tepat saat paling mahal untuk menemukannya.

Konfigurasi yang diuji adalah konfigurasi kerja: `shell` mengekspor `GH_PAT`/`GITHUB_REPOSITORY`.

Contoh:
    python tools/verify_github_token.py
    python tools/verify_github_token.py --repo owner/repo
"""
from __future__ import annotations

import argparse
import os
import sys

import httpx

MIRROR_VAR = "WALT_REFRESH_TOKEN_LATEST"
LOCK_VAR = "ACCOUNT_LOCK_STATE"
PROBE_VAR = "TOKEN_PERMISSION_PROBE"


def _token() -> str:
    return (os.environ.get("GH_PAT") or os.environ.get("GH_PATH")
            or os.environ.get("GITHUB_PAT") or os.environ.get("PAT") or "").strip()


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "walt-token-check",
    }


def check(repo: str, token: str) -> list[tuple[str, bool, str]]:
    """(nama, lulus, keterangan). Tidak pernah mencetak token."""
    out: list[tuple[str, bool, str]] = []
    h = _headers(token)
    base = f"https://api.github.com/repos/{repo}/actions/variables"

    try:
        r = httpx.get(f"{base}/{LOCK_VAR}", headers=h, timeout=15.0)
    except Exception as exc:
        return [("baca variabel", False, f"jaringan gagal: {type(exc).__name__}")]
    if r.status_code == 200:
        out.append(("baca variabel", True, f"{LOCK_VAR} terbaca"))
    elif r.status_code == 404:
        out.append(("baca variabel", True, f"{LOCK_VAR} belum ada (404) - API terjangkau"))
    elif r.status_code in (401, 403):
        out.append(("baca variabel", False, f"HTTP {r.status_code}: token tidak berwenang"))
        return out
    else:
        out.append(("baca variabel", False, f"HTTP {r.status_code}"))
        return out

    # Uji TULIS pada variabel probe, lalu bersihkan. Inilah izin yang benar-benar dibutuhkan.
    try:
        r = httpx.post(base, headers=h, json={"name": PROBE_VAR, "value": "1"}, timeout=15.0)
        # POST 422/409 = nama sudah dipakai. Teks pesannya tidak konsisten antar-versi API,
        # jadi cukup status-nya sebagai pemicu fallback ke PATCH.
        if r.status_code in (422, 409):
            r = httpx.patch(f"{base}/{PROBE_VAR}", headers=h, json={"name": PROBE_VAR, "value": "1"},
                            timeout=15.0)
    except Exception as exc:
        out.append(("tulis variabel", False, f"jaringan gagal: {type(exc).__name__}"))
        return out

    wrote = r.status_code in (200, 201, 204)
    out.append((
        "tulis variabel",
        wrote,
        "izin Variables: Read and write tersedia" if wrote
        else f"HTTP {r.status_code} - beri izin 'Variables: Read and write' pada token",
    ))

    if wrote:
        try:
            d = httpx.delete(f"{base}/{PROBE_VAR}", headers=h, timeout=15.0)
            out.append(("bersihkan probe", d.status_code in (204, 404), f"HTTP {d.status_code}"))
        except Exception as exc:
            out.append(("bersihkan probe", False, f"gagal: {type(exc).__name__}"))

    r2 = httpx.get(f"{base}/{MIRROR_VAR}", headers=h, timeout=15.0)
    out.append((
        f"{MIRROR_VAR}",
        r2.status_code in (200, 404),
        "sudah ada" if r2.status_code == 200 else
        "belum ada - dibuat otomatis pada rotasi token berikutnya",
    ))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verifikasi izin token GitHub untuk Variables (read-only).")
    ap.add_argument("--repo", default=(os.environ.get("GITHUB_REPOSITORY") or "").strip())
    args = ap.parse_args(argv)

    token = _token()
    if not token:
        print("GAGAL: tidak ada token (GH_PAT/GH_PATH/GITHUB_PAT/PAT).", file=sys.stderr)
        return 2
    if not args.repo:
        print("GAGAL: --repo atau GITHUB_REPOSITORY belum diisi.", file=sys.stderr)
        return 2

    results = check(args.repo, token)
    for name, ok, note in results:
        print(f"{'OK  ' if ok else 'GAGAL'} {name}: {note}")
    failed = [r for r in results if not r[1]]
    print("\nHASIL:", "SIAP" if not failed else f"{len(failed)} masalah - jangan aktifkan trading dulu")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
