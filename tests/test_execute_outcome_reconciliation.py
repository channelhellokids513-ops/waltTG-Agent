"""Rekonsiliasi hasil execute ambigu (blocker B).

Transport gagal / HTTP 5xx / timeout TIDAK membuktikan order ditolak. Kasus nyata (sudah
pernah terjadi di sistem ini): execute sampai ke bursa, posisi TERBUKA, tetapi respons hilang.
Kontrak yang dijaga:

1. Tidak pernah mengirim ulang execute setelah outcome ambigu (bahaya, bisa dobel posisi).
2. Posisi baru yang muncul (relatif baseline pra-execute) -> dianggap BERHASIL dan dipulihkan.
3. Tidak ada posisi baru setelah pembacaan berhasil -> benar-benar gagal.
4. Pembacaan posisi gagal -> `ExecuteOutcomeUnknown`, BUKAN kesimpulan "aman".
"""
import pytest

import walt_bot
from walt_bot import Opportunity


def make_opp():
    return Opportunity(contract_id=17, base_asset="BTC", funding_daily=0.006,
                       volume_24h=8e8, max_leverage=2, side="long")


class AmbiguousClient:
    """Execute melempar, tetapi posisi muncul di bursa sesudahnya."""

    def __init__(self, open_before=None, open_after=True, read_fails=False):
        self.open_before = open_before or []
        self.open_after = open_after
        self.read_fails = read_fails
        self.execute_calls = 0
        self.read_calls = 0

    def preview_order(self, contract_id, side, leverage, amount, price, tp=None, sl=None):
        return {"ok": True, "confirmationToken": "tok",
                "action": {"request": {"autoClose": {"takeProfit": {},
                                                     "stopLoss": {"priceQuote": str(sl)}}}}}

    def execute(self, token):
        if token != "tok":
            # execute untuk auto_close_set harus sukses; hanya entry yang ambigu.
            return {"ok": True}
        self.execute_calls += 1
        raise RuntimeError("Walt MCP execute outcome unknown (ReadTimeout); reconcile before retry")

    def list_positions(self, statuses=None):
        self.read_calls += 1
        if self.read_fails:
            raise RuntimeError("exchange unreachable")
        if self.read_calls == 1:
            return {"positions": list(self.open_before)}
        if self.open_after:
            return {"positions": list(self.open_before) + [
                {"contract_id": 17, "position_id": "P_NEW", "margin_quote": "2.75",
                 "side": "long", "avg_entry_price": "100.0"},
            ]}
        return {"positions": list(self.open_before)}

    def record_open_slippage(self, contract_id, result, settle_seconds=3.0):
        return {"fill": 100.0}

    def preview_auto_close(self, contract_id, tp=None, sl=None):
        return {"ok": True, "confirmationToken": "tok_ac"}

    def execute_auto_close(self, token):
        return {"ok": True}


@pytest.fixture(autouse=True)
def fast_job(monkeypatch):
    monkeypatch.setattr(walt_bot, "has_enough_job_time", lambda _m: True)
    monkeypatch.delenv("ENTRY_PAUSED", raising=False)


def test_filled_despite_transport_error_is_recovered_not_duplicated():
    client = AmbiguousClient()
    result = walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                    resolved=(2.5, 100.0))
    assert result is not None, "posisi ada di bursa -> harus dipulihkan, bukan dilaporkan gagal"
    assert client.execute_calls == 1, "execute TIDAK boleh dikirim ulang (risiko posisi dobel)"
    assert result.get("order", {}).get("order_id") == "P_NEW"
    # Margin dicatat dari posisi hasil rekonsiliasi, bukan margin preview.
    assert result.get("actual_margin") == pytest.approx(2.75)


def test_genuine_failure_when_no_new_position_appears():
    client = AmbiguousClient(open_after=False)
    assert walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                  resolved=(2.5, 100.0)) is None
    assert client.execute_calls == 1


def test_unreadable_positions_raise_outcome_unknown():
    """Baseline terbaca, execute gagal, lalu pembacaan rekonsiliasi gagal -> status tak pasti."""
    client = AmbiguousClient()

    def flaky(statuses=None):
        client.read_calls += 1
        if client.read_calls == 1:
            return {"positions": []}
        raise RuntimeError("exchange unreachable")

    client.list_positions = flaky
    with pytest.raises(walt_bot.ExecuteOutcomeUnknown):
        walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                               resolved=(2.5, 100.0))
    assert client.execute_calls == 1


def test_preexisting_position_is_not_mistaken_for_our_fill():
    """Posisi yang sudah ada sebelum execute bukan bukti order kita terisi."""
    existing = [{"contract_id": 17, "position_id": "P_OLD", "margin_quote": "2.0",
                 "side": "long", "avg_entry_price": "99.0"}]
    client = AmbiguousClient(open_before=existing, open_after=False)
    assert walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                  resolved=(2.5, 100.0)) is None


def test_baseline_read_failure_aborts_before_any_order():
    """Tanpa baseline, rekonsiliasi mustahil -> jangan pernah mengirim order."""
    client = AmbiguousClient(read_fails=True)
    assert walt_bot.open_position(client, make_opp(), margin=2.5, leverage=2,
                                  resolved=(2.5, 100.0)) is None
    assert client.execute_calls == 0, "order tidak boleh dikirim bila baseline tak terbaca"
