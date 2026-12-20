"""Stop pasca-fill: preview bukan bukti, kegagalan konfirmasi = fail-closed (blocker A).

Fakta API yang membatasi (README §"Skema Nyata Kunci"): `perps_list_positions` mengembalikan
`auto_close` = null, dan tidak ada tool baca lain yang mengekspos stop aktif. Maka satu-satunya
bukti yang tersedia adalah konfirmasi `execute` atas `perps_prepare_auto_close_set`.

Konsekuensi yang diuji di sini:
1. `autoClose` di preview TIDAK dianggap bukti -> konfirmasi eksplisit tetap diminta.
2. Bila konfirmasi gagal -> `stop_confirmed` False dan posisi DICATAT sebagai tanpa proteksi.
3. Posisi tanpa proteksi memblokir entry berikutnya (fail-closed lintas job).
"""
import json

import pytest

import walt_bot
from walt_bot import Opportunity


def make_opp(asset="BTC", cid=17):
    return Opportunity(contract_id=cid, base_asset=asset, funding_daily=0.006,
                       volume_24h=8e8, max_leverage=2, side="long")


class StopClient:
    def __init__(self, auto_close_ok=True, preview_has_autoclose=True):
        self.auto_close_ok = auto_close_ok
        self.preview_has_autoclose = preview_has_autoclose
        self.ac_attempts = 0

    def list_positions(self, statuses=None):
        return {"positions": []}

    def preview_order(self, contract_id, side, leverage, amount, price, tp=None, sl=None):
        req = {}
        if self.preview_has_autoclose:
            req["autoClose"] = {"takeProfit": {}, "stopLoss": {"priceQuote": str(sl)}}
        return {"ok": True, "confirmationToken": "tok", "action": {"request": req}}

    def execute(self, token):
        return {"ok": True, "order": {"order_id": "o1"}}

    def record_open_slippage(self, contract_id, result, settle_seconds=3.0):
        return {"fill": 100.0}

    def preview_auto_close(self, contract_id, tp=None, sl=None):
        self.ac_attempts += 1
        return {"ok": True, "confirmationToken": "tok_ac"} if self.auto_close_ok else {"ok": False}

    def execute_autoclose_placeholder(self, token):
        return {"ok": True}


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _m: True)
    monkeypatch.setattr(walt_bot.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.delenv("ENTRY_PAUSED", raising=False)
    regime = tmp_path / "market_regime.json"
    monkeypatch.setattr(walt_bot, "_REGIME_PATH_FOR_TEST", str(regime), raising=False)
    monkeypatch.setattr(walt_bot, "_load_execution_regime",
                        lambda path="logs/market_regime.json": _load(regime))
    monkeypatch.setattr(walt_bot, "_save_execution_regime",
                        lambda data, path="logs/market_regime.json": _save(regime, data))
    yield regime
    if regime.exists():
        regime.unlink()


def _load(regime):
    try:
        return json.loads(regime.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(regime, data):
    regime.write_text(json.dumps(data), encoding="utf-8")


def test_preview_autoclose_alone_does_not_count_as_proof():
    client = StopClient(preview_has_autoclose=True, auto_close_ok=True)
    res = walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                 resolved=(2.5, 100.0))
    assert res["stop_confirmed"] is True
    assert client.ac_attempts == 1, "konfirmasi stop harus diminta walau preview membawa autoClose"


def test_failed_stop_confirmation_marks_position_unprotected(isolate):
    client = StopClient(preview_has_autoclose=True, auto_close_ok=False)
    res = walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                 resolved=(2.5, 100.0))
    assert res["stop_confirmed"] is False
    state = _load(isolate)
    assert "17" in state["unprotected_positions"]
    assert state["unprotected_positions"]["17"]["asset"] == "BTC"


def test_unprotected_position_blocks_next_entry(isolate):
    client = StopClient(auto_close_ok=False)
    walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2, resolved=(2.5, 100.0))
    assert walt_bot.unprotected_positions_block_entry() is not None

    client2 = StopClient(auto_close_ok=True)
    # Simulasikan posisi BTC (cid=17) memang MASIH terbuka di bursa tanpa proteksi
    client2.list_positions = lambda statuses=None: {"positions": [{"contract_id": 17, "side": "long"}]}
    assert walt_bot.open_position(client2, make_opp(cid=99, asset="ETH"), margin=2.5,
                                  leverage=2, resolved=(2.5, 100.0)) is None
    assert client2.ac_attempts == 0, "entry baru tidak boleh berjalan selagi ada posisi tanpa proteksi"


def test_clean_stop_confirmation_does_not_block_entries(isolate):
    client = StopClient(auto_close_ok=True)
    walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2, resolved=(2.5, 100.0))
    assert walt_bot.unprotected_positions_block_entry() is None
