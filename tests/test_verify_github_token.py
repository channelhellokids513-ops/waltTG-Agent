"""Verifikasi izin token GitHub untuk Variables (read-only, tanpa jaringan).

Prasyarat aktivasi trading: `ACCOUNT_LOCK_STATE` dan `WALT_REFRESH_TOKEN_LATEST` adalah repository
VARIABLE. Tanpa izin tulis, lock gagal-tertutup dan mirror rotasi gagal — dua kegagalan yang baru
terlihat tepat saat trading berjalan.
"""
import pytest

import tools.verify_github_token as v


class _Resp:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text

    def json(self):
        return {}


@pytest.fixture
def fake_http(monkeypatch):
    log = []

    def make(get=None, post=None, patch=None, delete=None):
        monkeypatch.setattr(v.httpx, "get", get or (lambda *a, **k: log.append("get") or _Resp(404)))
        monkeypatch.setattr(v.httpx, "post", post or (lambda *a, **k: _Resp(201)))
        monkeypatch.setattr(v.httpx, "patch", patch or (lambda *a, **k: _Resp(200)))
        monkeypatch.setattr(v.httpx, "delete", delete or (lambda *a, **k: _Resp(204)))
        return log

    return make


def _by_name(results, key):
    return next(r for r in results if r[0] == key)


def test_write_permission_ok_on_create(fake_http):
    fake_http(get=lambda *a, **k: _Resp(404))
    res = v.check("o/r", "tok")
    assert _by_name(res, "tulis variabel")[1] is True
    assert _by_name(res, "bersihkan probe")[1] is True


def test_existing_probe_falls_back_to_patch(fake_http):
    calls = []
    fake_http(
        get=lambda *a, **k: _Resp(404),
        post=lambda *a, **k: calls.append("post") or _Resp(422, "already_exists"),
        patch=lambda *a, **k: calls.append("patch") or _Resp(204),
    )
    res = v.check("o/r", "tok")
    assert calls == ["post", "patch"]
    assert _by_name(res, "tulis variabel")[1] is True


def test_missing_write_permission_is_reported_not_raised(fake_http):
    fake_http(get=lambda *a, **k: _Resp(404), post=lambda *a, **k: _Resp(403, "forbidden"))
    res = v.check("o/r", "tok")
    ok, note = _by_name(res, "tulis variabel")[1], _by_name(res, "tulis variabel")[2]
    assert ok is False
    assert "Variables" in note


def test_unauthorized_read_stops_early(fake_http):
    fake_http(get=lambda *a, **k: _Resp(401))
    res = v.check("o/r", "tok")
    assert len(res) == 1
    assert res[0][1] is False


def test_no_token_exits_nonzero(monkeypatch):
    for k in ("GH_PAT", "GH_PATH", "GITHUB_PAT", "PAT"):
        monkeypatch.delenv(k, raising=False)
    assert v.main(["--repo", "o/r"]) == 2


def test_missing_repo_exits_nonzero(monkeypatch):
    monkeypatch.setenv("GH_PAT", "tok")
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert v.main([]) == 2


def test_token_never_appears_in_output(monkeypatch, fake_http, capsys):
    monkeypatch.setenv("GH_PAT", "ghp_SECRETVALUE123")
    fake_http(get=lambda *a, **k: _Resp(404))
    v.main(["--repo", "o/r"])
    out = capsys.readouterr()
    assert "ghp_SECRETVALUE123" not in out.out
    assert "ghp_SECRETVALUE123" not in out.err
