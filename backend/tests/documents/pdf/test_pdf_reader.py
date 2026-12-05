# pyright: reportMissingTypeStubs=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf
import pytest
from app.infrastructure.model_gateway import FakeModelGateway, ModelOperation

from backend.app.documents.pdf.ocr import enrich_pdf_snapshot_with_ocr
from backend.app.documents.pdf.reader import PdfReadError, read_pdf_snapshot


def _make_two_page_pdf(path: Path) -> None:
    document = pymupdf.open()
    first = document.new_page(width=300, height=240)
    first.insert_text((48, 64), "Second line", fontsize=12)
    first.insert_text((48, 40), "First line", fontsize=12)
    second = document.new_page(width=300, height=240)
    second.insert_text((36, 72), "Page two", fontsize=12)
    document.save(path)
    document.close()


def test_pdf_snapshot_orders_blocks_with_page_coordinates_and_stable_hash(
    tmp_path: Path,
) -> None:
    path = tmp_path / "source.pdf"
    _make_two_page_pdf(path)
    original = path.read_bytes()

    snapshot = read_pdf_snapshot(path)

    assert snapshot.format == "pdf"
    assert snapshot.content_hash == hashlib.sha256(original).hexdigest()
    assert snapshot.metadata["total_pages"] == 2
    assert path.read_bytes() == original

    first_page = [block for block in snapshot.blocks if block.locator["page_number"] == 1]
    assert [block.text for block in first_page] == ["First line", "Second line"]
    assert [block.locator["reading_order"] for block in first_page] == [0, 1]
    assert all(len(block.locator["bbox"]) == 4 for block in first_page)

    second_page = [block for block in snapshot.blocks if block.locator["page_number"] == 2]
    assert [block.text for block in second_page] == ["Page two"]


def test_pdf_reader_rejects_documents_above_page_limit(tmp_path: Path) -> None:
    path = tmp_path / "too-many-pages.pdf"
    document = pymupdf.open()
    for _ in range(201):
        document.new_page(width=100, height=100)
    document.save(path)
    document.close()

    with pytest.raises(PdfReadError) as error:
        read_pdf_snapshot(path)

    assert error.value.code == "PDF_PAGE_LIMIT"


@pytest.mark.asyncio
async def test_pdf_ocr_enriches_pages_without_a_text_layer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scanned.pdf"
    document = pymupdf.open()
    document.new_page(width=300, height=240)
    document.save(path)
    document.close()
    snapshot = read_pdf_snapshot(path)
    assert "NO_TEXT_PAGE:1" in snapshot.warnings
    gateway = FakeModelGateway(
        responses={
            ModelOperation.VISION: {
                "pages": [
                    {
                        "page_number": 1,
                        "text": "Recognized invoice total 42",
                        "confidence": 0.93,
                    },
                ],
            },
        },
    )

    enriched = await enrich_pdf_snapshot_with_ocr(
        path,
        snapshot,
        gateway,
    )

    ocr_blocks = [
        block
        for block in enriched.blocks
        if block.attributes.get("ocr") is True
    ]
    assert [block.text for block in ocr_blocks] == [
        "Recognized invoice total 42",
    ]
    assert ocr_blocks[0].locator["page_number"] == 1
    assert "NO_TEXT_PAGE:1" not in enriched.warnings
    assert "PDF_OCR_APPLIED:1" in enriched.warnings
    assert len(gateway.calls) == 1
    assert gateway.calls[0].operation is ModelOperation.VISION


@pytest.mark.asyncio
async def test_pdf_ocr_keeps_text_layer_pages_unchanged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "text.pdf"
    _make_two_page_pdf(path)
    snapshot = read_pdf_snapshot(path)
    gateway = FakeModelGateway(responses={})

    enriched = await enrich_pdf_snapshot_with_ocr(
        path,
        snapshot,
        gateway,
    )

    assert enriched == snapshot
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_pdf_ocr_processes_all_textless_pages_in_batches(
    tmp_path: Path,
) -> None:
    path = tmp_path / "many-scanned-pages.pdf"
    document = pymupdf.open()
    for _ in range(9):
        document.new_page(width=200, height=160)
    document.save(path)
    document.close()
    snapshot = read_pdf_snapshot(path)
    first_batch = {
        "pages": [
            {
                "page_number": page_number,
                "text": f"Batch one page {page_number}",
                "confidence": 0.9,
            }
            for page_number in range(1, 9)
        ],
    }
    second_batch = {
        "pages": [
            {
                "page_number": 9,
                "text": "Batch two page 9",
                "confidence": 0.9,
            },
        ],
    }
    gateway = FakeModelGateway(
        responses={
            ModelOperation.VISION: [first_batch, second_batch],
        },
    )

    enriched = await enrich_pdf_snapshot_with_ocr(path, snapshot, gateway)

    ocr_blocks = [
        block
        for block in enriched.blocks
        if block.attributes.get("ocr") is True
    ]
    assert len(ocr_blocks) == 9
    assert len(gateway.calls) == 2
    assert "PDF_OCR_APPLIED:9" in enriched.warnings
