from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from app.worker.csv_read import CsvReadHandler

from backend.tests.support.worker_tool_context import make_read_context


@pytest.mark.asyncio
async def test_csv_read_returns_snapshot_and_row_locators(tmp_path: Path) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("name,amount\nAlice,10\nBob,20\n", encoding="utf-8")

    result = await CsvReadHandler().execute(make_read_context(source, "csv"))

    assert result.status == "succeeded"
    assert result.snapshot is not None
    assert result.snapshot.format == "csv"
    assert result.snapshot.content_hash == hashlib.sha256(
        source.read_bytes(),
    ).hexdigest()
    assert result.message is not None
    assert "row:2" in result.message
    assert "Alice" in result.message
    assert result.output_path is None


@pytest.mark.asyncio
async def test_csv_read_exposes_table_and_encoding_evidence(tmp_path: Path) -> None:
    source = tmp_path / "orders.csv"
    source.write_text("name,amount\nAlice,10\n", encoding="utf-8")

    result = await CsvReadHandler().execute(make_read_context(source, "csv"))

    assert result.snapshot is not None
    assert result.snapshot.metadata["column_names"] == ["name", "amount"]
    assert result.snapshot.metadata["row_count"] == 1
    assert result.evidence["source_format"] == "csv"
