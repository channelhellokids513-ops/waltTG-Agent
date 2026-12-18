import functools
import hashlib
import inspect
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Determinisme batch 2 (2026-12-18): netralkan env AI yang bocor dari .env lokal
# (Token Plan: DASHSCOPE_BASE_URL=token-plan..., DASHSCOPE_ONLY_SWARM=true, model
# qwen3.8-flash/deepseek) agar hasil pytest SAMA di semua mesin dan CI. Pemilik
# memang memakai Token Plan untuk runtime, tetapi TEST harus menguji DEFAULT KODE
# seperti CI (runner bersih). Test yang sengaja menguji nilai env men-set-nya sendiri
# lewat monkeypatch.setenv / setenv + reload module (mis. test_dashscope_token_plan).
_NEUTRAL_AI_ENV = (
    "DASHSCOPE_ONLY_SWARM", "DASHSCOPE_BASE_URL", "DASHSCOPE_MODEL",
    "DASHSCOPE_MODEL_V1", "DASHSCOPE_MODEL_V3_GLM", "DASHSCOPE_MODEL_V4_GLM",
    "DASHSCOPE_MODEL_AGG", "DASHSCOPE_MODEL_AGG_FALLBACK", "DASHSCOPE_API_KEY",
    "DASHSCOPE_API_GEMINI_KEY", "GEMINI_BASE_URL", "GEMINI_MODEL", "GEMINI_MODEL_V4",
    "CLASSAI_MODEL_AGG", "CLASSAI_MODEL_AGG_FALLBACK", "MULTI_OPP_GLM_FALLBACK",
    "RESEARCH_MODE", "OAK_MCP_ENABLED", "OAK_MCP_URL", "OAK_MCP_PREMIUM",
    "OAK_MCP_CLIENT_ID", "OAK_MCP_REFRESH_TOKEN", "OAK_MCP_ACCESS_TOKEN",
)
for _k in _NEUTRAL_AI_ENV:
    os.environ.pop(_k, None)

# Install before importing application modules or collecting tests. This is a Python-level
# guard, not an OS sandbox: child processes must not be launched without separate isolation.
def _network_blocked(*args, **kwargs):
    raise RuntimeError("Real network access is disabled during tests; mock the transport explicitly")


socket.socket.connect = _network_blocked
socket.socket.connect_ex = _network_blocked
socket.socket.sendto = _network_blocked
if hasattr(socket.socket, "sendmsg"):
    socket.socket.sendmsg = _network_blocked
socket.getaddrinfo = _network_blocked
socket.gethostbyname = _network_blocked
socket.gethostbyname_ex = _network_blocked
socket.gethostbyaddr = _network_blocked
subprocess.Popen = _network_blocked
os.system = _network_blocked
for _name in ("popen", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "fork", "forkpty", "execv", "execve", "execl", "execle", "execlp", "execlpe", "execvp", "execvpe"):
    if hasattr(os, _name):
        setattr(os, _name, _network_blocked)

import sheet_logger
import training_data
import walt_bot

_PROD_LOGS_DIR = REPO_ROOT / "logs"
_STATE_FILES = (
    "closed_history.csv",
    "closed_ids.json",
    "open_snapshot.json",
    "market_regime.json",
    "last_safe_summary.json",
    "executions_history.csv",
    "scan_history.csv",
    "pnl_tracker.csv",
    "strategy_config.json",
    "telegram_auth.json",
    "user_strategies.json",
    # R6-5 [V1]: dua jalur tulis produksi yang sebelumnya di luar pengawasan guard ronde 5.
    "security_audit.jsonl",
    "_tmp_sheet_batch.json",
    "training_dataset.jsonl",
)
_SESSION_STATE_SNAPSHOT: dict[str, tuple[int, str]] = {}


def _snapshot_prod_logs() -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    if not _PROD_LOGS_DIR.exists():
        return snap
    for name in _STATE_FILES:
        p = _PROD_LOGS_DIR / name
        if p.exists() and p.is_file():
            raw = p.read_bytes()
            lines = len(raw.splitlines())
            digest = hashlib.sha256(raw).hexdigest()
            snap[name] = (lines, digest)
    return snap


def pytest_sessionstart(session: pytest.Session) -> None:
    _SESSION_STATE_SNAPSHOT.clear()
    _SESSION_STATE_SNAPSHOT.update(_snapshot_prod_logs())


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    after = _snapshot_prod_logs()
    violations: list[str] = []
    all_names = sorted(set(_SESSION_STATE_SNAPSHOT) | set(after))
    for name in all_names:
        before_val = _SESSION_STATE_SNAPSHOT.get(name)
        after_val = after.get(name)
        if before_val == after_val:
            continue
        if before_val is None and after_val is not None:
            violations.append(f"LEDGER TERCEMAR: logs/{name} +{after_val[0]} baris (file baru dibuat)")
        elif before_val is not None and after_val is not None:
            delta = after_val[0] - before_val[0]
            if delta > 0:
                violations.append(f"LEDGER TERCEMAR: logs/{name} +{delta} baris")
            else:
                violations.append(
                    f"LEDGER TERCEMAR: logs/{name} berubah (delta={delta:+d} baris, hash berubah)"
                )
        elif before_val is not None and after_val is None:
            violations.append(f"LEDGER TERCEMAR: logs/{name} terhapus selama test")

    if violations:
        for msg in violations:
            print(f"\n{msg}", file=sys.stderr)
        session.exitstatus = 1


def _is_default_logs_path(value: Any) -> bool:
    if not isinstance(value, (str, os.PathLike)):
        return False
    norm = str(value).replace("\\", "/").lstrip("./")
    return norm.startswith("logs/")


def _wrap_default_path_args(fn, iso_logs: Path, path_param_names: tuple[str, ...], capture_list: list[dict] | None = None):
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        for pname in path_param_names:
            if pname in bound.arguments and _is_default_logs_path(bound.arguments[pname]):
                orig_name = Path(str(bound.arguments[pname])).name
                bound.arguments[pname] = str(iso_logs / orig_name)
        if capture_list is not None:
            capture_list.append(dict(bound.arguments))
        return fn(*bound.args, **bound.kwargs)

    return _wrapped


@pytest.fixture
def captured_closes() -> list[dict]:
    """Daftar panggilan sheet_logger.log_close yang tertangkap pada test aktif."""
    return []


@pytest.fixture
def captured_executions() -> list[dict]:
    """Daftar panggilan sheet_logger.log_execution yang tertangkap pada test aktif."""
    return []


@pytest.fixture(autouse=True)
def assume_warm_state(monkeypatch: pytest.MonkeyPatch):
    """
    Prasyarat eksplisit, pengganti default lama yang fail-open.

    Sebelum 2026-11-20 `is_state_warm()` mengembalikan True bila `WALT_STATE_WARM` tidak diset,
    sehingga 7 test selama ini "lulus" tanpa menyatakan kondisi state yang mereka andalkan.
    Sekarang produksi menuntut bukti; test wajib menyebutnya di sini (hangat = kondisi normal CI
    setelah `state_probe` menemukan berkas state). Test yang mengejar perilaku dingin menyetel
    "false" sendiri dan tetap menang karena fixture ini berjalan lebih dulu.
    """
    monkeypatch.setenv("WALT_STATE_WARM", "true")



@pytest.fixture(autouse=True)
def isolate_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, captured_closes: list[dict], captured_executions: list[dict]):
    """
    Isolasi seluruh penulisan state produksi ke tmp_path/logs secara otomatis.
    Argumen path eksplisit dari test individual (mis. tmp_path sendiri) tetap dihormati.
    """
    iso_logs = tmp_path / "isolated_logs"
    iso_logs.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(walt_bot, "CLOSED_IDS_PATH", str(iso_logs / "closed_ids.json"))
    monkeypatch.setattr(walt_bot, "_estimate_live_atr_24h_pct", lambda *a, **kw: None)
    monkeypatch.setattr(sheet_logger, "FALLBACK_LOG_DIR", str(iso_logs))
    monkeypatch.setattr(training_data, "DEFAULT_JSONL_PATH", str(iso_logs / "training_dataset.jsonl"))
    monkeypatch.setattr(
        training_data,
        "log_training_samples",
        _wrap_default_path_args(training_data.log_training_samples, iso_logs, ("jsonl_path",)),
    )

    # Bungkus fungsi tulis sheet_logger (tetap mengeksekusi fungsi asli ke tmp_path + merekam payload)
    monkeypatch.setattr(
        sheet_logger,
        "log_close",
        _wrap_default_path_args(sheet_logger.log_close, iso_logs, ("filepath",), capture_list=captured_closes),
    )
    monkeypatch.setattr(
        sheet_logger,
        "log_execution",
        _wrap_default_path_args(sheet_logger.log_execution, iso_logs, ("filepath",), capture_list=captured_executions),
    )
    monkeypatch.setattr(
        sheet_logger,
        "log_scan_to_csv",
        _wrap_default_path_args(sheet_logger.log_scan_to_csv, iso_logs, ("filepath",)),
    )
    monkeypatch.setattr(
        sheet_logger,
        "log_pnl_tracker",
        _wrap_default_path_args(sheet_logger.log_pnl_tracker, iso_logs, ("filepath",)),
    )

    # Bungkus fungsi state walt_bot agar default logs/... diarahkan ke iso_logs
    for fn_name, param_names in (
        ("_set_asset_cooldown", ("regime_path",)),
        ("_is_asset_in_cooldown", ("regime_path",)),
        ("_load_execution_regime", ("regime_path",)),
        ("_save_execution_regime", ("regime_path",)),
        ("record_entry_execution", ("regime_path",)),
        ("check_entry_frequency_limits", ("regime_path",)),
        ("check_daily_circuit_breaker", ("regime_path",)),
        ("_update_regime_state", ("regime_path",)),
        ("_save_open_snapshot", ("snapshot_path",)),
        ("_record_open_position_verdict", ("snapshot_path",)),
        ("_load_closed_ids", ("path",)),
        ("_record_closed_id", ("path",)),
        ("_detect_and_log_exchange_closes", ("snapshot_path", "closed_ids_path", "closed_csv_path")),
    ):
        orig_fn = getattr(walt_bot, fn_name, None)
        if callable(orig_fn):
            monkeypatch.setattr(
                walt_bot,
                fn_name,
                _wrap_default_path_args(orig_fn, iso_logs, param_names),
            )

    return iso_logs


# Ronde 8: `require_persistable_refresh()` (guard OAuth) membaca GH_PAT, GITHUB_REPOSITORY,
# GITHUB_ACTIONS, dan keberadaan `.env` di disk. Dibiarkan apa adanya, itu membuat hasil
# pytest BERBEDA antara mesin lokal (`.env` ada, GITHUB_ACTIONS kosong) dan runner CI
# (`GITHUB_ACTIONS=true`, tanpa `.env`) - pelanggaran langsung terhadap invarian Ronde 3
# ("hasil test tidak boleh bergantung pada ada/tidaknya .env lokal atau env runner").
# Terbukti nyata: CI Unit Tests #44930642952 merah 4 test yang hijau di lokal.
#
# Fixture ini mem-pin lingkungan ke keadaan "jalur trading CI yang sehat" (PAT + repo
# tersedia, bukan runner) sehingga SEMUA test mulai dari titik yang sama di mesin mana pun.
# Test yang memang ingin menguji mode gagal memanggil monkeypatch sendiri di badan test,
# dan karena fixture autouse berjalan lebih dulu, nilai test selalu menang.
_OAUTH_PERSIST_ENV = {
    "GH_PAT": "fixture-pat-not-a-real-token",
    "GITHUB_REPOSITORY": "fixture/waltTG-Agent",
}


@pytest.fixture(autouse=True)
def pin_oauth_persistence_env(monkeypatch):
    """Pin kunci persistensi OAuth supaya hasil test tidak bergantung pada mesin/disk."""
    for key, value in _OAUTH_PERSIST_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture(autouse=True)
def drawdown_guard_clear(request, monkeypatch: pytest.MonkeyPatch):
    """
    Prasyarat eksplisit: pengaman drawdown TIDAK terpicu (kondisi normal).

    Produksi fail-closed bila ledger Closed_Positions tidak terbaca, dan test tidak punya sheet,
    sehingga tanpa fixture ini setiap test jalur entry akan terblokir. Test pengaman itu sendiri
    (tests/test_drawdown_guard.py) dikecualikan dan menguji fungsi aslinya.
    """
    if request.module.__name__.endswith("test_drawdown_guard"):
        return
    # Modul khusus pengaman fail-closed wajib menguji fungsi ASLI (G2/G8/G10).
    if request.module.__name__.endswith("test_fail_closed_guards"):
        return
    monkeypatch.setattr(walt_bot, "check_drawdown_guard", lambda *a, **kw: (False, "OK"))
