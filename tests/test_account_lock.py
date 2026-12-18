"""Tes modul account_lock + wiring CLI (backend difake, tanpa jaringan)."""
import time

import pytest

import account_lock as al
import walt_bot


@pytest.fixture()
def backend(monkeypatch):
    """In-memory store menggantikan transport GitHub Variables."""
    store = {"value": ""}
    calls = {"read": 0, "write": 0}

    def fake_read():
        import json as _json
        calls["read"] += 1
        return (_json.loads(store["value"]) if store["value"] else {}), ""

    def fake_write(value_json):
        calls["write"] += 1
        store["value"] = value_json
        return True, ""

    monkeypatch.setattr(al, "_read_state", fake_read)
    monkeypatch.setattr(al, "_write_state", fake_write)
    monkeypatch.setenv("ACCOUNT_LOCK", "on")
    monkeypatch.setenv("GH_PAT", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    al._LEASES.clear()
    # percepat settle pada tes
    real_sleep = time.sleep
    monkeypatch.setattr(time, "sleep", lambda s: real_sleep(min(s, 0.01)))
    return store, calls


def _state(store):
    import json
    return json.loads(store["value"]) if store["value"] else {}


def test_acquire_free_then_release(backend):
    store, _calls = backend
    ok, why = al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)
    assert ok and why == "acquired"
    st = _state(store)
    assert st["holder"] == "ci:monitor" and st["token"]
    al.release("ci:monitor")
    assert _state(store)["holder"] == ""
    assert "ci:monitor" not in al._LEASES


def test_held_by_other_blocks_and_takeover_when_expired(backend):
    store, _ = backend
    import json
    fresh = json.dumps({"holder": "telegram", "token": "abc", "acquired_at": time.time(), "ttl_sec": 3600})
    store["value"] = fresh
    ok, why = al.acquire("ci:monitor", ttl_sec=60, wait_sec=0.05)
    assert not ok and "held:telegram" in why

    stale = json.dumps({"holder": "telegram", "token": "abc", "acquired_at": time.time() - 7200, "ttl_sec": 3600})
    store["value"] = stale
    ok2, why2 = al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)
    assert ok2 and why2 == "acquired"
    assert _state(store)["holder"] == "ci:monitor"


def test_reacquire_same_holder_refreshes(backend):
    store, _ = backend
    assert al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)[0] is True
    tok1 = _state(store)["token"]
    assert al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)[0] is True
    assert _state(store)["token"] == tok1  # lease holder sama -> token dipertahankan


def test_race_lost_on_readback_fails_acquire(backend, monkeypatch):
    store, _ = backend
    real_read = al._read_state
    seq = []

    def poisoned_read():
        st, r = real_read()
        if st.get("holder") == "ci:monitor" and not seq:
            seq.append(1)
            return {"holder": "telegram", "token": "zz", "acquired_at": time.time(), "ttl_sec": 600}, ""
        return st, r

    monkeypatch.setattr(al, "_read_state", poisoned_read)
    ok, why = al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)
    assert not ok and "contested" in why


def test_backend_unreadable_fails_closed(backend, monkeypatch):
    monkeypatch.setattr(al, "_read_state", lambda: (None, "backend_error"))
    ok, why = al.acquire("telegram", ttl_sec=60, wait_sec=0)
    assert not ok and why == "backend_error"
    assert al.peek() is None


def test_disabled_switch_skips_transport(backend, monkeypatch):
    monkeypatch.setenv("ACCOUNT_LOCK", "off")
    _store, calls = backend
    ok, why = al.acquire("telegram", ttl_sec=60, wait_sec=0)
    assert ok and why == "disabled" and calls["read"] == 0


def test_release_only_clears_our_token(backend):
    store, _ = backend
    import json
    assert al.acquire("ci:monitor", ttl_sec=60, wait_sec=0)[0]
    # proses lain menimpa lock setelah lease kita
    store["value"] = json.dumps({"holder": "telegram", "token": "zzz",
                                 "acquired_at": time.time(), "ttl_sec": 600})
    al.release("ci:monitor")  # token tidak cocok -> tidak boleh menulis kosong
    assert _state(store)["holder"] == "telegram"


def test_read_state_logs_backend_diag_on_403(monkeypatch, caplog):
    import logging as _logging
    monkeypatch.setenv("GH_PAT", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("ACCOUNT_LOCK", "on")
    monkeypatch.setattr(al, "_DIAG_LOGGED", False)

    class _R403:
        status_code = 403
        text = "Resource not accessible by personal access token"

        def json(self):
            return {}

    monkeypatch.setattr(al.httpx, "get", lambda *a, **k: _R403())
    with caplog.at_level(_logging.WARNING, logger="walt_bot"):
        state, reason = al._read_state()
    assert state is None and reason == "backend_error"
    assert any("Variables: Read and write" in r.getMessage() for r in caplog.records)


def test_cli_account_lock_helpers(backend, monkeypatch):
    seen = []
    monkeypatch.setattr(al, "acquire", lambda holder, ttl_sec, wait_sec=0.0, settle_sec=1.2:
                        seen.append(("acquire", holder, ttl_sec)) or (True, "acquired"))
    monkeypatch.setattr(al, "release", lambda holder: seen.append(("release", holder)))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    holder = walt_bot.cli_account_lock_enter("monitor")
    assert holder == "ci:monitor"
    # P1-7: TTL lock disinkronkan dengan JOB_TIMEOUT_MIN (via env pada test ini = 20m)
    acquired = [s for s in seen if s[0] == "acquire" and s[1] == "ci:monitor"]
    assert len(acquired) == 1
    assert 600.0 <= acquired[0][2] <= 1800.0

    walt_bot.cli_account_lock_exit(holder)
    assert ("release", "ci:monitor") in seen

    assert walt_bot.cli_account_lock_enter("stats") is None
    walt_bot.cli_account_lock_exit(None)
    assert len([s for s in seen if s[0] == "acquire"]) == 1  # stats tanpa lock


@pytest.mark.parametrize("reason", ["held:telegram", "contested:telegram", "backend_error", "backend_unavailable"])
def test_cli_lock_denial_stops_command(backend, monkeypatch, reason):
    monkeypatch.setattr(al, "acquire", lambda *args, **kwargs: (False, reason))
    with pytest.raises(SystemExit, match="perintah dibatalkan"):
        walt_bot.cli_account_lock_enter("market_execute")
    assert walt_bot.cli_account_lock_enter("stats") is None


def test_cli_disabled_warns_and_has_no_lease(backend, monkeypatch, caplog):
    monkeypatch.setenv("ACCOUNT_LOCK", "off")
    assert walt_bot.cli_account_lock_enter("monitor") is None
    assert "dinonaktifkan secara eksplisit" in caplog.text


@pytest.mark.parametrize("stage", ["initial", "write", "readback", "waiting"])
def test_backend_failure_at_each_stage_fails_closed(backend, monkeypatch, stage):
    reads = iter(([({}, ""), (None, "backend_error")] if stage == "readback" else
                  [({"holder": "other", "acquired_at": time.time(), "ttl_sec": 60}, ""),
                   (None, "backend_error")] if stage == "waiting" else
                  [(None, "backend_unavailable")] if stage == "initial" else [({}, "")]))
    monkeypatch.setattr(al, "_read_state", lambda: next(reads))
    if stage == "write":
        monkeypatch.setattr(al, "_write_state", lambda value: (False, "backend_error"))
    ok, reason = al.acquire("telegram", 60, wait_sec=1, settle_sec=0)
    assert not ok and reason in ("backend_error", "backend_unavailable")
    assert "telegram" not in al._LEASES


def test_write_state_404_fallback_posts_to_collection_endpoint(monkeypatch):
    monkeypatch.setenv("GH_PAT", "pat_dummy")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    calls = []

    class _Resp:
        def __init__(self, status_code):
            self.status_code = status_code

    def fake_patch(url, **kw):
        calls.append(("PATCH", url, kw.get("json")))
        return _Resp(404)

    def fake_post(url, **kw):
        calls.append(("POST", url, kw.get("json")))
        return _Resp(201)

    monkeypatch.setattr(al.httpx, "patch", fake_patch)
    monkeypatch.setattr(al.httpx, "post", fake_post)

    ok, reason = al._write_state('{"holder":"ci:monitor"}')
    assert ok is True and reason == ""
    assert calls[0][0] == "PATCH" and calls[0][1].endswith("/actions/variables/ACCOUNT_LOCK_STATE")
    assert calls[1][0] == "POST" and calls[1][1].endswith("/actions/variables")
    assert calls[1][2] == {"name": "ACCOUNT_LOCK_STATE", "value": '{"holder":"ci:monitor"}'}

