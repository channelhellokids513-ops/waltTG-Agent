"""Unit tests untuk _prune_unprotected_positions (auto-clear flag basi saat posisi sudah tutup, tetap fail-closed)."""
from __future__ import annotations

from unittest.mock import MagicMock

import walt_bot


def _seed_unprotected(path: str, flags: dict) -> None:
    walt_bot._save_execution_regime({"unprotected_positions": flags}, path)


def test_prune_clears_stale_flag_when_exchange_has_no_open_position(tmp_path):
    rp = str(tmp_path / "market_regime.json")
    _seed_unprotected(rp, {"27": {"asset": "AAVE", "order_id": "ord-1", "margin": 2.5, "at": 100}})

    client = MagicMock()
    client.list_positions.return_value = {"positions": []}

    removed = walt_bot._prune_unprotected_positions(client, regime_path=rp)
    assert removed == ["AAVE"]
    assert walt_bot.unprotected_positions_block_entry(rp) is None


def test_prune_keeps_flag_when_position_is_still_open(tmp_path):
    rp = str(tmp_path / "market_regime.json")
    _seed_unprotected(rp, {"27": {"asset": "AAVE", "order_id": "ord-1", "margin": 2.5, "at": 100}})

    client = MagicMock()
    client.list_positions.return_value = {"positions": [{"contract_id": 27, "side": "long"}]}

    removed = walt_bot._prune_unprotected_positions(client, regime_path=rp)
    assert removed == []
    blk = walt_bot.unprotected_positions_block_entry(rp)
    assert blk is not None and "AAVE" in blk


def test_prune_stays_fail_closed_when_list_positions_fails(tmp_path):
    rp = str(tmp_path / "market_regime.json")
    _seed_unprotected(rp, {"27": {"asset": "AAVE", "order_id": "ord-1", "margin": 2.5, "at": 100}})

    client = MagicMock()
    client.list_positions.side_effect = RuntimeError("Walt 503")

    removed = walt_bot._prune_unprotected_positions(client, regime_path=rp)
    assert removed == []
    blk = walt_bot.unprotected_positions_block_entry(rp)
    assert blk is not None and "AAVE" in blk


def test_prune_is_noop_and_skips_api_when_no_flags_present(tmp_path):
    rp = str(tmp_path / "market_regime.json")
    _seed_unprotected(rp, {})

    client = MagicMock()
    assert walt_bot._prune_unprotected_positions(client, regime_path=rp) == []
    client.list_positions.assert_not_called()
