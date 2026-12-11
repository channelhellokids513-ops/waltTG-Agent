"""Smoke test untuk 6 skrip tooling dataset Asisten di `tools/`."""
from __future__ import annotations

import importlib.util
import runpy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_TOOLS = (
    "eval_asisten.py",
    "export_messages_jsonl.py",
    "import_hf_stock_qa.py",
    "push_rows_to_sheet.py",
    "translate_hf_stock_qa.py",
    "verify_hf_import.py",
)


@pytest.mark.parametrize("script_name", DATASET_TOOLS)
def test_dataset_tool_import_safe(script_name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    script_path = REPO_ROOT / "tools" / script_name
    assert script_path.exists(), f"Skrip hilang: {script_path}"

    mod_name = f"_smoke_{script_path.stem}"
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


@pytest.mark.parametrize("script_name", DATASET_TOOLS)
def test_dataset_tool_help_cli(script_name: str, tmp_path: Path, monkeypatch, capsys) -> None:
    script_path = REPO_ROOT / "tools" / script_name
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [str(script_path), "--help"])
    monkeypatch.syspath_prepend(str(script_path.parent))
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script_path), run_name="__main__")
    output = capsys.readouterr()
    assert exc.value.code == 0, f"{script_name} --help gagal: {output}"
    assert "usage:" in (output.out + output.err).lower()


def test_push_rows_to_sheet_no_hardcoded_sheet_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    script_path = REPO_ROOT / "tools" / "push_rows_to_sheet.py"
    spec = importlib.util.spec_from_file_location("_smoke_push_clean", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.DEFAULT_SPREADSHEET == ""
