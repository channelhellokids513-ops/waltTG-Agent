"""Batch 2 (2026-12-18, temuan audit CI): tiga invarian baru.

(a) Margin waktu: `JOB_TIMEOUT_MIN` (anggaran aplikasi) WAJIB lebih kecil dari `timeout-minutes`
    job, karena setup (checkout + setup-python + pip install) makan 2-5 menit SEBELUM
    JOB_START_MONO dihitung. Tanpa margin, GitHub mematikan job di tengah execute()/reconcile()
    -> invariant ExecuteOutcomeUnknown.
(b) Default `DASHSCOPE_MODEL_AGG` diseragamkan ke 'glm-5.3' (pemenang #1 OAK Benchmark,
    aggregator keputusan akhir, kode llm_research.py:101) di keempat workflow trading.
(c) Watchdog: kegagalan `gh` TIDAK boleh terbaca sebagai "belum pernah sukses" (yang memicu
    alert + dispatch tiap jam padahal trading sehat) — harus sentinel, tanpa alert/dispatch.
"""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

TRADING_WORKFLOWS = [
    "risk-monitor.yml",
    "daily-scan.yml",
    "market-execute.yml",
    "crypto-execute.yml",
]


def _load(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _run_steps_env(wf: dict) -> dict:
    merged: dict[str, str] = {}
    for job in wf["jobs"].values():
        for step in job.get("steps", []) or []:
            if step.get("run"):
                merged.update(step.get("env") or {})
    return merged


# ---------------------------------------------------------------------------
# (a) margin JOB_TIMEOUT_MIN < timeout-minutes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fname", TRADING_WORKFLOWS)
def test_job_timeout_min_wajib_dibawah_timeout_minutes(fname):
    wf = _load(f".github/workflows/{fname}")
    job = next(iter(wf["jobs"].values()))
    to_min = int(job["timeout-minutes"])
    env = _run_steps_env(wf)
    app_min = float(env["JOB_TIMEOUT_MIN"])
    assert app_min < to_min, (
        f"{fname}: JOB_TIMEOUT_MIN={app_min:g} harus LEBIH KECIL dari timeout-minutes={to_min} — "
        "setup (checkout+python+pip) makan 2-5 menit sebelum JOB_START_MONO dihitung; tanpa margin "
        "GitHub mematikan job di tengah execute/reconcile -> ExecuteOutcomeUnknown"
    )


def test_diagnostics_juga_punya_margin_job_timeout():
    """diagnostics dipakai untuk langkah yang memegang kredensial Walt; anggarannya juga harus
    di bawah timeout-minutes job (5) supaya tidak ada langkah yang dipotong GitHub."""
    wf = _load(".github/workflows/diagnostics.yml")
    job = next(iter(wf["jobs"].values()))
    to_min = int(job["timeout-minutes"])
    nilai = [
        float(s.get("env", {}).get("JOB_TIMEOUT_MIN"))
        for s in job["steps"]
        if "JOB_TIMEOUT_MIN" in (s.get("env") or {})
    ]
    assert nilai, "diagnostics.yml harus menyetel JOB_TIMEOUT_MIN pada langkah walt_bot.py"
    assert all(v < to_min for v in nilai), (
        f"diagnostics: JOB_TIMEOUT_MIN {nilai} harus < timeout-minutes {to_min}"
    )


# ---------------------------------------------------------------------------
# (b) DASHSCOPE_MODEL_AGG default seragam 'glm-5.3'
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fname", TRADING_WORKFLOWS)
def test_dashscope_model_agg_default_glm53_di_semua_workflow(fname):
    env = _run_steps_env(_load(f".github/workflows/{fname}"))
    expr = str(env.get("DASHSCOPE_MODEL_AGG", ""))
    assert "|| 'glm-5.3'" in expr, (
        f"{fname}: DASHSCOPE_MODEL_AGG {expr!r} harus default 'glm-5.3' (aggregator pemenang #1 "
        "OAK, kode llm_research.py:101) — default lama 'glm-5.2-fast-preview' tidak konsisten"
    )


def test_model_voter_lain_tidak_ikut_diubah():
    """F-2 hanya menyatukan DEFAULT AGGREGATOR; model voter tetap seperti yang dikunci test lain."""
    for fname in TRADING_WORKFLOWS:
        env = _run_steps_env(_load(f".github/workflows/{fname}"))
        assert "|| 'glm-5.2-fast-preview'" in str(env.get("DASHSCOPE_MODEL_V1", "")), fname
        assert "|| 'glm-5.3-prime'" in str(env.get("DASHSCOPE_MODEL_V4_GLM", "")), fname


# ---------------------------------------------------------------------------
# (c) watchdog: kegagalan gh != "belum pernah sukses"
# ---------------------------------------------------------------------------
def _load_watchdog():
    spec = importlib.util.spec_from_file_location("watchdog_check", Path("tools/watchdog_check.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = _load_watchdog()


def _gh_fails():
    calls: list[list[str]] = []

    def run(cmd, *a, **k):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=1, stdout="", stderr="boom: rate limit or auth")

    return run, calls


def _gh_ok_by_workflow(payload_by_wf: dict[str, list[dict]]):
    calls: list[list[str]] = []

    def run(cmd, *a, **k):
        calls.append(list(cmd))
        if cmd[:3] == ["gh", "workflow", "run"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        wf = cmd[cmd.index("--workflow") + 1]
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload_by_wf.get(wf, [])), stderr="")

    return run, calls


def test_gh_json_failure_dikembalikan_none_bukan_list_kosong():
    run_fail, _ = _gh_fails()
    assert wd._gh_json(["run", "list", "--workflow", "risk-monitor.yml"], run=run_fail) is None
    run_ok, _ = _gh_ok_by_workflow({"risk-monitor.yml": []})
    assert wd._gh_json(["run", "list", "--workflow", "risk-monitor.yml"], run=run_ok) == []


def test_latest_success_age_membedakan_query_gagal_dari_belum_pernah():
    now = datetime.now(timezone.utc)
    run_fail, _ = _gh_fails()
    assert wd.latest_success_age_minutes("risk-monitor.yml", now, run=run_fail) is wd.GH_QUERY_FAILED
    run_kosong, _ = _gh_ok_by_workflow({"risk-monitor.yml": []})
    assert wd.latest_success_age_minutes("risk-monitor.yml", now, run=run_kosong) is None


def test_collect_rows_query_gagal_berverdict_query_failed_bukan_stale():
    now = datetime.now(timezone.utc)
    run_fail, _ = _gh_fails()
    rows = wd.collect_rows(now, run=run_fail)
    assert len(rows) == 4
    assert all(r["query_failed"] is True for r in rows)
    assert all(r["verdict"] == "QUERY FAILED (gh)" for r in rows)
    assert all("STALE" not in r["verdict"] for r in rows)
    assert all("belum pernah sukses" not in r["verdict"] for r in rows)


def test_main_gh_gagal_tidak_alert_dan_tidak_dispatch(monkeypatch, capsys, tmp_path):
    calls: list[str] = []
    monkeypatch.setattr(wd, "send_alert", lambda text: calls.append("alert") or True)
    monkeypatch.setattr(wd, "dispatch_workflow", lambda wf, run=None: calls.append(f"dispatch:{wf}") or "x")
    monkeypatch.setenv("MAINTENANCE_MODE", "false")
    monkeypatch.setenv("WATCHDOG_RECHECK_DELAY_SEC", "0")
    monkeypatch.delenv("WALT_WATCHDOG_DISPATCH_ENTRY", raising=False)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run_fail, _ = _gh_fails()
    monkeypatch.setattr(wd, "RUNNER", run_fail)

    assert wd.main([]) == 0
    assert calls == [], "query gh gagal tidak boleh memicu alert maupun dispatch"
    out = capsys.readouterr().out
    assert "QUERY FAILED (gh)" in out, "tabel harus transparan bahwa query gagal"
    assert "gh gagal" in out
    assert "belum pernah sukses" not in out, "gh gagal tidak boleh dikira 'belum pernah sukses'"


def test_query_sukses_tapi_nol_run_sukses_tetap_stale():
    """Kontras: query OK + nol run sukses TETAP berarti STALE (belum pernah sukses) — yang PALSU
    hanya yang berasal dari gh GAGAL menjawab."""
    now = datetime.now(timezone.utc)
    run, _ = _gh_ok_by_workflow({
        "risk-monitor.yml": [{
            "status": "completed", "conclusion": "failure",
            "updatedAt": (now - timedelta(minutes=5)).isoformat(), "databaseId": 2,
        }],
    })
    rows = wd.collect_rows(now, run=run)
    rm = next(r for r in rows if r["workflow"] == "risk-monitor.yml")
    assert rm["query_failed"] is False
    assert rm["age_min"] is None
    assert rm["verdict"] == "STALE (belum pernah sukses)"


def test_keepalive_query_gagal_tidak_dispatch(monkeypatch, capsys):
    monkeypatch.delenv("MAINTENANCE_MODE", raising=False)
    monkeypatch.delenv("WATCHDOG_KEEPALIVE", raising=False)
    run_fail, calls = _gh_fails()
    assert wd.keep_watchdog_alive(now=datetime.now(timezone.utc), run=run_fail) == 0
    assert not any(c[:3] == ["gh", "workflow", "run"] for c in calls), (
        "keepalive tidak boleh dispatch saat usia tidak bisa dinilai"
    )
    assert "gagal" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# bonus: komentar header watchdog.yml sinkron dengan implementasi SPECS
# ---------------------------------------------------------------------------
def test_watchdog_yml_header_cadence_daily_scan_sinkron_dengan_specs():
    raw = Path(".github/workflows/watchdog.yml").read_text(encoding="utf-8")
    assert "cadence 1200 m" in raw and "ambang 1320 m" in raw, (
        "komentar header tidak boleh lagi menyebut 720/840 yang lama (implementasi SPECS = 1200/1320)"
    )
    assert "720 m" not in raw and "840 m" not in raw
