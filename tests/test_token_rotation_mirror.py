"""Regresi race rotasi refresh token antar-job (bukti run 48804850946 vs 48804810957).

Akar masalah: Secret Actions dibekukan saat JOB START. Job yang mengantre di concurrency
group lalu memakai token yang sudah dibakar job sebelumnya -> Walt menjawab `invalid_grant`.
Perbaikan: hasil rotasi dicerminkan ke repository Variable yang bisa dibaca ulang, dan
`_refresh` mencoba sekali memakai mirror sebelum menyerah.
"""
import httpx
import pytest

import token_manager as tm


class _Resp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else ""
        self.request = httpx.Request("POST", tm.TOKEN_URL)

    def json(self):
        if self._payload is None:
            raise ValueError("bukan JSON")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=self.request, response=self,
            )


@pytest.fixture
def no_side_effects(monkeypatch, tmp_path):
    monkeypatch.setattr(tm, "require_persistable_refresh", lambda: None)
    monkeypatch.setattr(tm, "_notify_telegram_safe", lambda _msg: None)
    monkeypatch.setattr(tm.TokenManager, "_update_local_env", lambda _self, _tok: None)
    monkeypatch.setattr(tm, "update_github_secret", lambda *a, **k: True)
    monkeypatch.setattr(tm, "env_file_path", lambda: tmp_path / ".env")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    return tmp_path


def test_invalid_grant_recovers_once_from_mirror(monkeypatch, no_side_effects):
    """Token env basi -> invalid_grant -> pakai mirror -> sukses, bukan crash."""
    calls = []

    def fake_post(_url, data=None, timeout=None):
        calls.append(data["refresh_token"])
        if len(calls) == 1:
            return _Resp(400, {"error": "invalid_grant"}, text='{"error":"invalid_grant"}')
        return _Resp(200, {"access_token": "AT", "expires_in": 3600,
                           "refresh_token": "RT_NEW"})

    monkeypatch.setattr(tm.httpx, "post", fake_post)
    monkeypatch.setattr(tm, "read_rotation_mirror", lambda: "RT_FRESH")
    published = []
    monkeypatch.setattr(tm, "publish_rotation_mirror",
                        lambda repo, tok, pat: published.append(tok) or True)

    mgr = tm.TokenManager(client_id="cid", refresh_token="RT_STALE")
    assert mgr.get_access_token() == "AT"
    assert calls == ["RT_STALE", "RT_FRESH"]
    assert mgr.refresh_token == "RT_NEW"
    # Hasil rotasi WAJIB dicerminkan agar job berikutnya tidak memakai token yang terbakar.
    assert published == ["RT_NEW"]


def test_mirror_equal_to_env_is_not_retried(monkeypatch, no_side_effects):
    """Mirror identik dengan token kita = bukan race; tidak ada gunanya kirim OAuth tambahan."""
    calls = []

    def fake_post(_url, data=None, timeout=None):
        calls.append(data["refresh_token"])
        return _Resp(400, {"error": "invalid_grant"}, text='{"error":"invalid_grant"}')

    monkeypatch.setattr(tm.httpx, "post", fake_post)
    monkeypatch.setattr(tm.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(tm, "read_rotation_mirror", lambda: "RT_SAME")
    mgr = tm.TokenManager(client_id="cid", refresh_token="RT_SAME")
    with pytest.raises(httpx.HTTPStatusError):
        mgr.get_access_token()
    assert calls == ["RT_SAME"], "tidak boleh ada percobaan OAuth kedua"


def test_mirror_written_just_after_first_read_is_picked_up(monkeypatch, no_side_effects):
    """Jendela sempit: mirror belum tertulis saat baca pertama, sudah ada di percobaan berikutnya.

    Mirror ditulis SETELAH Walt membalas, jadi pembaca bisa tiba lebih dulu. Sekali-baca akan
    tetap gagal tepat di jendela itu; percobaan berjeda menutupnya.
    """
    reads = []
    posts = []

    def fake_post(_url, data=None, timeout=None):
        posts.append(data["refresh_token"])
        if len(posts) == 1:
            return _Resp(400, {"error": "invalid_grant"}, text='{"error":"invalid_grant"}')
        return _Resp(200, {"access_token": "AT", "expires_in": 3600, "refresh_token": "RT_NEW"})

    def fake_read():
        reads.append(1)
        # Baca ke-1 (di dalam handler) belum ada; baca ke-2 baru berisi token segar.
        return None if len(reads) == 1 else "RT_FRESH"

    monkeypatch.setattr(tm.httpx, "post", fake_post)
    monkeypatch.setattr(tm.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(tm, "read_rotation_mirror", fake_read)
    monkeypatch.setattr(tm, "publish_rotation_mirror", lambda *a: True)

    mgr = tm.TokenManager(client_id="cid", refresh_token="RT_STALE")
    assert mgr.get_access_token() == "AT"
    assert posts == ["RT_STALE", "RT_FRESH"]


def test_mirror_is_persisted_before_secret(monkeypatch, no_side_effects):
    """Mirror WAJIB ditulis sebelum secret: bila proses mati sesudahnya, job berikutnya
    masih bisa pulih dari Variable (secret tidak bisa dibaca ulang)."""
    order = []

    def fake_post(_url, data=None, timeout=None):
        return _Resp(200, {"access_token": "AT", "expires_in": 3600, "refresh_token": "RT_NEW"})

    monkeypatch.setattr(tm.httpx, "post", fake_post)
    monkeypatch.setattr(tm, "publish_rotation_mirror",
                        lambda *a: order.append("mirror") or True)
    monkeypatch.setattr(tm, "update_github_secret",
                        lambda *a, **k: order.append("secret") or True)
    monkeypatch.setenv("GH_PAT", "pat")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")

    mgr = tm.TokenManager(client_id="cid", refresh_token="RT_OLD")
    mgr.get_access_token()
    assert order == ["mirror", "secret"]


def test_mirror_failure_still_raises(monkeypatch, no_side_effects):
    """Mirror juga ditolak -> tetap gagal keras, jangan menelan error kredensial."""
    monkeypatch.setattr(
        tm.httpx, "post",
        lambda *a, **k: _Resp(400, {"error": "invalid_grant"}, text='{"error":"invalid_grant"}'),
    )
    monkeypatch.setattr(tm, "read_rotation_mirror", lambda: "RT_FRESH")
    mgr = tm.TokenManager(client_id="cid", refresh_token="RT_STALE")
    with pytest.raises(httpx.HTTPStatusError):
        mgr.get_access_token()


def test_publish_mirror_creates_variable_when_absent(monkeypatch):
    seen = []

    def fake_patch(_url, headers=None, json=None, timeout=None):
        seen.append(("PATCH", json["value"]))
        return _Resp(404)

    def fake_post(_url, headers=None, json=None, timeout=None):
        seen.append(("POST", json["value"]))
        return _Resp(201)

    monkeypatch.setattr(tm.httpx, "patch", fake_patch)
    monkeypatch.setattr(tm.httpx, "post", fake_post)
    assert tm.publish_rotation_mirror("o/r", "RT1", "pat") is True
    assert seen == [("PATCH", "RT1"), ("POST", "RT1")]


def test_publish_mirror_handles_already_exists_race(monkeypatch):
    """Dua job bisa sama-sama mencoba membuat variabel; yang kalah dapat 422 already_exists.
    Tanpa fallback ke PATCH, mirror gagal dan race invalid_grant berulang."""
    statuses = []

    def fake_patch(_url, headers=None, json=None, timeout=None):
        statuses.append("PATCH")
        # PATCH pertama 404 (belum ada), PATCH kedua (setelah 422) sukses.
        return _Resp(404) if statuses.count("PATCH") == 1 else _Resp(204)

    def fake_post(_url, headers=None, json=None, timeout=None):
        statuses.append("POST")
        return _Resp(422, '{"message":"Variable already exists"}')

    monkeypatch.setattr(tm.httpx, "patch", fake_patch)
    monkeypatch.setattr(tm.httpx, "post", fake_post)
    assert tm.publish_rotation_mirror("o/r", "RT1", "pat") is True
    assert statuses == ["PATCH", "POST", "PATCH"]


def test_publish_mirror_absent_credentials_returns_false(monkeypatch):
    monkeypatch.delenv("GH_PAT", raising=False)
    assert tm.publish_rotation_mirror("", "RT1", "") is False
    assert tm.read_rotation_mirror() is None


def test_read_mirror_returns_none_on_non_200(monkeypatch):
    monkeypatch.setenv("GH_PAT", "pat")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(tm.httpx, "get", lambda *a, **k: _Resp(404))
    assert tm.read_rotation_mirror() is None
