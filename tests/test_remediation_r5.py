import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import sheet_logger
import walt_bot


def test_r5_1_isolate_writes_captures_closes_without_touching_prod_ledger(
    isolate_writes, captured_closes, monkeypatch
):
    monkeypatch.setenv("GOOGLE_SHEET_WEBHOOK_URL", "")
    prod_csv = Path(__file__).resolve().parent.parent / "logs" / "closed_history.csv"
    before_bytes = prod_csv.read_bytes() if prod_csv.exists() else None

    pos = walt_bot.Position(
        contract_id=99,
        base_asset="NVDA",
        side="short",
        leverage=2,
        margin=2.5,
        entry_price=100.0,
        current_price=101.8,
        tp=97.5,
        sl=101.5,
        funding_paid=0.05,
        liquidation_price=150.0,
        position_id="pos_iso_test",
        opened_at="2026-11-20T00:00:00+00:00",
    )
    walt_bot._record_position_close(pos, "SL 1.50% breached (migrasi)", exit_price=101.8)

    assert len(captured_closes) == 1
    assert captured_closes[0]["asset"] == "NVDA"
    assert Path(captured_closes[0]["filepath"]).parent == isolate_writes
    after_bytes = prod_csv.read_bytes() if prod_csv.exists() else None
    assert after_bytes == before_bytes


def _real_17_key_closed_pos(
    asset="NVDA",
    contract_id=10,
    side="long",
    avg_entry_price="100.0",
    value_base="0.10",
    margin_quote="2.5",
    leverage=2,
    updated_at=None,
    created_at=None,
):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    upd = updated_at or (now - timedelta(minutes=5)).isoformat()
    crt = created_at or (now - timedelta(hours=2)).isoformat()
    return {
        "auto_close": None,
        "avg_entry_price": avg_entry_price,
        "contract_base_asset": asset,
        "contract_id": contract_id,
        "contract_name": f"{asset}-USD-PERP",
        "contract_quote_asset": "USD",
        "created_at": crt,
        "funding_paid_quote": "0.01",
        "leverage": leverage,
        "liquidation_price": "50.0",
        "margin_quote": margin_quote,
        "margin_type": "isolated",
        "side": side,
        "status": "closed",
        "synced_at": upd,
        "updated_at": upd,
        "value_base": value_base,
    }


def test_r5_2_exchange_close_uses_17_key_payload_and_live_mark_at_detection(
    tmp_path, captured_closes
):
    import json
    from unittest.mock import MagicMock

    cp = _real_17_key_closed_pos(
        asset="NVDA", contract_id=10, side="long",
        avg_entry_price="100.0", value_base="0.05", margin_quote="2.5", leverage=2,
    )
    assert len(cp) == 17  # persis 17 kunci diagnostics.yml tanpa field harga keluar

    dedupe_key = walt_bot.make_position_dedupe_key(cp)
    snap_path = tmp_path / "open_snapshot.json"
    snap_path.write_text(json.dumps({
        dedupe_key: {
            "position_id": dedupe_key,
            "contract_id": 10,
            "base_asset": "NVDA",
            "side": "long",
            "leverage": 2,
            "margin": 2.5,
            "entry_price": 100.0,
            "funding_paid": 0.01,
            "tp": 102.5,
            "sl": 98.5,
            "opened_at": cp["created_at"],
            "verdict": "GO",
        }
    }), encoding="utf-8")

    client = MagicMock()
    client.list_positions.return_value = {"positions": [cp]}
    # Mark kembali ke ANTARA SL (98.5) dan TP (102.5): kaki yang kena ambigu -> tetap mark.
    client.latest_rate.return_value = {"rate": "101.6"}

    _, events = walt_bot._detect_and_log_exchange_closes(
        client,
        active_positions=[],
        snapshot_path=str(snap_path),
        closed_ids_path=str(tmp_path / "closed_ids.json"),
        closed_csv_path=str(tmp_path / "closed_history.csv"),
    )
    assert len(events) == 1
    assert len(captured_closes) == 1
    c = captured_closes[0]
    assert c["exit_price"] == pytest.approx(101.6, abs=1e-4)
    assert c["pnl_quote"] == pytest.approx((101.6 - 100.0) * 0.05, abs=1e-6)
    assert c["exit_source"] == "mark_at_detection"
    assert "mark@deteksi" in c["reason"]


def test_r5_2_exchange_close_latest_rate_failure_keeps_none_and_unknown(
    tmp_path, captured_closes
):
    import json
    from unittest.mock import MagicMock

    cp = _real_17_key_closed_pos(asset="NVDA", contract_id=10, side="long")
    dedupe_key = walt_bot.make_position_dedupe_key(cp)
    snap_path = tmp_path / "open_snapshot.json"
    snap_path.write_text(json.dumps({
        dedupe_key: {
            "position_id": dedupe_key,
            "contract_id": 10,
            "base_asset": "NVDA",
            "side": "long",
            "leverage": 2,
            "margin": 2.5,
            "entry_price": 100.0,
            "funding_paid": 0.01,
            "tp": 102.5,
            "sl": 98.5,
            "opened_at": cp["created_at"],
            "verdict": "GO",
        }
    }), encoding="utf-8")

    client = MagicMock()
    client.list_positions.return_value = {"positions": [cp]}
    client.latest_rate.side_effect = RuntimeError("rate endpoint down")

    _, events = walt_bot._detect_and_log_exchange_closes(
        client,
        active_positions=[],
        snapshot_path=str(snap_path),
        closed_ids_path=str(tmp_path / "closed_ids.json"),
        closed_csv_path=str(tmp_path / "closed_history.csv"),
    )
    assert len(events) == 1
    assert len(captured_closes) == 1
    c = captured_closes[0]
    assert c["exit_price"] is None
    assert c["pnl_quote"] is None
    assert "UNKNOWN" in c["reason"]


def test_r5_2_exchange_close_stale_updated_at_rejects_mark_proxy(
    tmp_path, captured_closes
):
    import json
    from datetime import datetime, timedelta, timezone
    from unittest.mock import MagicMock

    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    cp = _real_17_key_closed_pos(asset="NVDA", contract_id=10, side="long", updated_at=stale_ts)
    dedupe_key = walt_bot.make_position_dedupe_key(cp)
    snap_path = tmp_path / "open_snapshot.json"
    snap_path.write_text(json.dumps({
        dedupe_key: {
            "position_id": dedupe_key,
            "contract_id": 10,
            "base_asset": "NVDA",
            "side": "long",
            "leverage": 2,
            "margin": 2.5,
            "entry_price": 100.0,
            "funding_paid": 0.01,
            "tp": 102.5,
            "sl": 98.5,
            "opened_at": cp["created_at"],
            "verdict": "GO",
        }
    }), encoding="utf-8")

    client = MagicMock()
    client.list_positions.return_value = {"positions": [cp]}
    client.latest_rate.return_value = {"rate": "102.6"}

    walt_bot._detect_and_log_exchange_closes(
        client,
        active_positions=[],
        snapshot_path=str(snap_path),
        closed_ids_path=str(tmp_path / "closed_ids.json"),
        closed_csv_path=str(tmp_path / "closed_history.csv"),
    )
    assert len(captured_closes) == 1
    c = captured_closes[0]
    assert c["exit_price"] is None
    assert c["pnl_quote"] is None
    assert "UNKNOWN" in c["reason"]
    assert client.latest_rate.call_count == 0


def test_r5_2_exchange_close_pnl_uses_value_base_not_margin_leverage_move(
    tmp_path, captured_closes
):
    import json
    from unittest.mock import MagicMock

    # value_base=0.50 sengaja jauh berbeda dari (margin*leverage)/entry = 5.0/100 = 0.05
    cp = _real_17_key_closed_pos(
        asset="NVDA", contract_id=10, side="short",
        avg_entry_price="100.0", value_base="0.50", margin_quote="2.5", leverage=2,
    )
    dedupe_key = walt_bot.make_position_dedupe_key(cp)
    snap_path = tmp_path / "open_snapshot.json"
    snap_path.write_text(json.dumps({
        dedupe_key: {
            "position_id": dedupe_key,
            "contract_id": 10,
            "base_asset": "NVDA",
            "side": "short",
            "leverage": 2,
            "margin": 2.5,
            "entry_price": 100.0,
            "funding_paid": 0.01,
            "tp": 97.5,
            "sl": 101.5,
            "opened_at": cp["created_at"],
            "verdict": "GO",
        }
    }), encoding="utf-8")

    client = MagicMock()
    client.list_positions.return_value = {"positions": [cp]}
    client.latest_rate.return_value = {"rate": "98.0"}

    walt_bot._detect_and_log_exchange_closes(
        client,
        active_positions=[],
        snapshot_path=str(snap_path),
        closed_ids_path=str(tmp_path / "closed_ids.json"),
        closed_csv_path=str(tmp_path / "closed_history.csv"),
    )
    assert len(captured_closes) == 1
    c = captured_closes[0]
    pnl_by_size_base = (100.0 - 98.0) * 0.50          # = +1.00
    pnl_by_margin_move = 2.5 * 2 * ((100.0 - 98.0) / 100.0)  # = +0.10
    assert pnl_by_size_base != pytest.approx(pnl_by_margin_move)
    assert c["pnl_quote"] == pytest.approx(pnl_by_size_base, abs=1e-6)


def test_r5_3_migration_unifies_10_and_14_col_rows_to_15_and_is_idempotent(tmp_path):
    import csv
    from tools.migrate_closed_ledger import migrate_closed_ledger

    csv_file = tmp_path / "closed_history.csv"
    header_10 = sheet_logger.CLOSED_POSITIONS_HEADERS[:10]
    row_10 = ["2026-11-18T01:00:00+00:00", "NVDA", "LONG", "10", "100.0", "102.0", "2.5", "0.10", "0.01", "TP breached"]
    row_14 = [
        "2026-11-19T02:00:00+00:00", "BTC", "SHORT", "20", "90000.0", "88000.0", "2.5", "0.11", "0.02",
        "Exchange Auto-Close TP", "pos_btc_1", "2026-11-19T02:00:00+00:00", "abcd1234", "2026-11-19T00:00:00+00:00",
    ]
    with csv_file.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header_10)
        w.writerow(row_10)
        w.writerow(row_14)

    # Dry-run default tidak boleh mengubah file
    before_raw = csv_file.read_text(encoding="utf-8")
    res_dry = migrate_closed_ledger(str(csv_file), apply=False)
    assert res_dry["applied"] is False
    assert csv_file.read_text(encoding="utf-8") == before_raw

    # Apply pertama -> semua baris 16 kolom (Engine ditambahkan 2026-12-03), backup terbentuk, semua nilai lama utuh
    res_apply1 = migrate_closed_ledger(str(csv_file), apply=True)
    assert res_apply1["applied"] is True
    assert res_apply1["backup_path"] and Path(res_apply1["backup_path"]).exists()

    rows_after = list(csv.reader(csv_file.open("r", encoding="utf-8")))
    assert len(sheet_logger.CLOSED_POSITIONS_HEADERS) == 16
    assert sheet_logger.CLOSED_POSITIONS_HEADERS[-2:] == ["Exit Price Source", "Engine"]
    assert rows_after[0] == sheet_logger.CLOSED_POSITIONS_HEADERS
    assert all(len(r) == 16 for r in rows_after)
    assert rows_after[1][:10] == row_10 and rows_after[1][10:] == [""] * 6
    assert rows_after[2][:14] == row_14 and rows_after[2][14:] == ["", ""]

    # Apply kedua -> idempoten (tidak mengubah isi)
    snap_after_1 = csv_file.read_text(encoding="utf-8")
    res_apply2 = migrate_closed_ledger(str(csv_file), apply=True)
    assert res_apply2["changed"] is False
    assert csv_file.read_text(encoding="utf-8") == snap_after_1


def test_r5_3_reader_by_column_name_matches_10_col_and_15_col_equivalently(tmp_path, monkeypatch):
    import csv

    monkeypatch.setenv("GOOGLE_SHEET_ID", "")
    f10 = tmp_path / "c10.csv"
    f15 = tmp_path / "c15.csv"

    with f10.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(sheet_logger.CLOSED_POSITIONS_HEADERS[:10])
        w.writerow(["2026-11-19T01:00:00+00:00", "NVDA", "LONG", "10", "100.0", "102.0", "2.5", "0.10", "0.01", "TP breached"])

    with f15.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(sheet_logger.CLOSED_POSITIONS_HEADERS)
        w.writerow([
            "2026-11-19T01:00:00+00:00", "NVDA", "LONG", "10", "100.0", "102.0", "2.5", "0.10", "0.01", "TP breached",
            "", "", "", "", "exchange_fill",
        ])

    s10 = walt_bot.compute_closed_stats(csv_path=str(f10), pnl_tracker_path=str(tmp_path / "none.csv"), send_tg=False)
    s15 = walt_bot.compute_closed_stats(csv_path=str(f15), pnl_tracker_path=str(tmp_path / "none.csv"), send_tg=False)
    assert s10 == s15


def test_r5_3_reader_corrupt_header_logs_single_warning_and_falls_back(tmp_path, monkeypatch, caplog):
    import csv

    monkeypatch.setenv("GOOGLE_SHEET_ID", "")
    fbad = tmp_path / "corrupt_hdr.csv"
    with fbad.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["COL_A", "COL_B", "COL_C"])  # header rusak/kolom inti hilang
        w.writerow(["2026-11-19T01:00:00+00:00", "NVDA", "LONG", "10", "100.0", "102.0", "2.5", "0.10", "0.01", "TP breached"])
        w.writerow(["2026-11-19T02:00:00+00:00", "BTC", "SHORT", "20", "90000.0", "89000.0", "2.5", "0.05", "0.01", "TP breached"])

    with caplog.at_level("WARNING", logger="walt-bot"):
        stats = walt_bot.compute_closed_stats(csv_path=str(fbad), pnl_tracker_path=str(tmp_path / "none.csv"), send_tg=False)

    assert stats["total_trades"] == 2
    hdr_warns = [r for r in caplog.records if r.levelname == "WARNING" and "header" in r.message.lower()]
    assert len(hdr_warns) == 1


def test_r5_4_zero_entry_price_properties_and_all_consumers_do_not_crash(caplog):
    from unittest.mock import MagicMock

    pos_zero = walt_bot.Position(
        contract_id=10,
        base_asset="NVDA",
        side="long",
        leverage=2,
        margin=2.5,
        entry_price=0.0,
        current_price=100.0,
        tp=None,
        sl=None,
        funding_paid=0.0,
        liquidation_price=0.0,
        position_id="pos_zero_1",
        opened_at="2026-11-20T00:00:00+00:00",
    )
    # Properti aman -> 0.0 (tanpa ZeroDivisionError)
    assert pos_zero.pnl_pct_margin == 0.0
    assert pos_zero.profit_pct_price == 0.0

    # Semua konsumen utama tidak raise ZeroDivisionError:
    client = MagicMock()
    # 1. _record_position_close
    walt_bot._record_position_close(pos_zero, reason="TP breached", exit_price=None)
    # 2. evaluate_and_apply_position_risk -> SKIP dengan reason eksplisit
    res_eval = walt_bot.evaluate_and_apply_position_risk(client, pos_zero, current_funding_daily=-0.006)
    assert res_eval is not None
    assert res_eval["action"] == "SKIP"
    assert "entry_price" in res_eval["reason"]
    # 3. apply_layer4_trailing
    assert walt_bot.apply_layer4_trailing(client, pos_zero) is None
    # 4. decide_dynamic_monitor_cadence
    sub, delay, reason_cad = walt_bot.decide_dynamic_monitor_cadence([pos_zero])
    assert isinstance(sub, bool) and isinstance(delay, int) and isinstance(reason_cad, str)

    # Agregasi 1 warning di _run_single_monitor_pass untuk posisi ber-entry_price=0
    client_mon = MagicMock()
    client_mon.list_positions.return_value = {
        "positions": [
            {
                "contract_id": 10,
                "contract_base_asset": "NVDA",
                "side": "long",
                "leverage": 2,
                "margin_quote": "2.5",
                "avg_entry_price": "0",
                "funding_paid_quote": "0",
                "liquidation_price": "0",
                "status": "open",
            }
        ]
    }
    client_mon.latest_rate.return_value = {"rate": "100.0"}
    contracts_by_id = {10: {"contract_id": 10, "funding_rate_hourly": "-0.0003"}}
    with caplog.at_level("WARNING", logger="walt-bot"):
        _rem, _snap, actions, _cnt = walt_bot._run_single_monitor_pass(
            client_mon, contracts_by_id, snapshot_path="logs/open_snapshot.json"
        )
    assert any(a["action"] == "SKIP" for a in actions)
    inv_warns = [r for r in caplog.records if r.levelname == "WARNING" and "invalid_entry_price" in r.message]
    assert len(inv_warns) == 1


def test_r5_4_extract_close_exit_price_terminal_fallback_is_honest_unavailable():
    # entry=0.0, current=0.0 -> (None, "unavailable"), BUKAN (0.0, "entry_fallback")
    pos_both_zero = walt_bot.Position(
        contract_id=10, base_asset="NVDA", side="long", leverage=2, margin=2.5,
        entry_price=0.0, current_price=0.0, tp=None, sl=None,
        funding_paid=0.0, liquidation_price=0.0,
    )
    price, src = walt_bot._extract_close_exit_price({}, pos_both_zero)
    assert price is None
    assert src == "unavailable"

    # entry=0.0, current=None -> tidak boleh raise TypeError
    pos_none_cur = walt_bot.Position(
        contract_id=10, base_asset="NVDA", side="long", leverage=2, margin=2.5,
        entry_price=0.0, current_price=None, tp=None, sl=None,  # type: ignore[arg-type]
        funding_paid=0.0, liquidation_price=0.0,
    )
    price2, src2 = walt_bot._extract_close_exit_price({}, pos_none_cur)
    assert price2 is None
    assert src2 == "unavailable"


def test_r5_5_purge_synthetic_removes_only_fixture_rows_and_preserves_real_trades(tmp_path):
    import csv
    from tools.migrate_closed_ledger import purge_synthetic_rows

    csv_file = tmp_path / "closed_history.csv"
    real_row = [
        "2026-11-20T01:00:00+00:00", "BTC", "SHORT", "42", "91000.0", "89500.0",
        "2.5", "0.0824", "0.012", "Exchange Auto-Close TP [exit≈mark@deteksi]",
        "42:91000.0:2026-11-19T20:00:00Z", "2026-11-20T01:00:00Z", "d11f2da8",
        "2026-11-19T20:00:00Z", "mark_at_detection",
    ]
    synth_row_1 = [
        "2026-11-19T10:00:00+00:00", "NVDA", "SHORT", "1", "100.0", "101.8",
        "2.5", "-0.09", "0.05", "SL 1.50% breached (migrasi)",
        "1:100.0:", "2026-11-19T10:00:00Z", "d11f2da8", "", "",
    ]
    synth_row_legacy = [
        "2026-11-18T10:00:00+00:00", "NVDA", "SHORT", "1", "100.0", "101.8",
        "2.5", "-0.09", "0.05", "TP breached", "", "", "", "", "",
    ]
    with csv_file.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(sheet_logger.CLOSED_POSITIONS_HEADERS)
        w.writerow(synth_row_1)
        w.writerow(real_row)
        w.writerow(synth_row_legacy)

    # Dry-run default tidak mengubah file
    raw_before = csv_file.read_text(encoding="utf-8")
    res_dry = purge_synthetic_rows(str(csv_file), apply=False)
    assert res_dry["applied"] is False
    assert res_dry["removed_count"] == 2
    assert res_dry["kept_count"] == 1
    assert csv_file.read_text(encoding="utf-8") == raw_before

    # Apply membuat backup, menghapus 2 baris sintetis, mempertahankan 1 trade riil
    res_apply = purge_synthetic_rows(str(csv_file), apply=True)
    assert res_apply["applied"] is True
    assert res_apply["backup_path"] and Path(res_apply["backup_path"]).exists()
    rows_after = list(csv.reader(csv_file.open("r", encoding="utf-8")))
    assert len(rows_after) == 2
    assert rows_after[1] == real_row
    assert all(r[10] != "1:100.0:" for r in rows_after[1:])


def test_r5_5_diagnostics_workflow_enables_pipefail():
    diag_path = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "diagnostics.yml"
    raw = diag_path.read_text(encoding="utf-8")
    pf_idx = raw.find("set -o pipefail")
    tee_idx = raw.find("tee -a")
    assert pf_idx != -1, "diagnostics.yml wajib menyetel 'set -o pipefail'"
    assert pf_idx < tee_idx, "'set -o pipefail' harus muncul sebelum pipeline tee"




