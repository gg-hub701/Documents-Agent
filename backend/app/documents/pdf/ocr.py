# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""Vision-model OCR fallback for PDF pages without a text layer."""

from __future__ import annotations

from pathlib import Path

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from app.documents.snapshot import DocumentBlock, DocumentSnapshot
from app.infrastructure.model_gateway import ModelGateway

OCR_BATCH_SIZE = 8


class PdfOcrPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    text: str
    confidence: float = Field(ge=0.0, le=1.0)


class PdfOcrResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pages: list[PdfOcrPage]


def _no_text_pages(snapshot: DocumentSnapshot) -> list[int]:
    pages: list[int] = []
    for warning in snapshot.warnings:
        prefix, separator, raw_page = warning.partition(":")
        if prefix != "NO_TEXT_PAGE" or not separator:
            continue
        try:
            pages.append(int(raw_page))
        except ValueError:
            continue
    return sorted(set(pages))


def _render_pages(path: Path, page_numbers: list[int]) -> list[bytes]:
    images: list[bytes] = []
    with pymupdf.open(path) as document:
        for page_number in page_numbers:
            page = document.load_page(page_number - 1)
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            images.append(pixmap.tobytes("png"))
    return images


async def enrich_pdf_snapshot_with_ocr(
    path: str | Path,
    snapshot: DocumentSnapshot,
    gateway: ModelGateway,
) -> DocumentSnapshot:
    """OCR textless pages and merge the result into the existing snapshot."""

    page_numbers = _no_text_pages(snapshot)
    if not page_numbers:
        return snapshot
    warnings = list(snapshot.warnings)
    blocks = list(snapshot.blocks)
    applied: set[int] = set()
    for offset in range(0, len(page_numbers), OCR_BATCH_SIZE):
        batch = page_numbers[offset : offset + OCR_BATCH_SIZE]
        try:
            images = _render_pages(Path(path), batch)
            result = await gateway.vision(
                images,
                (
                    "Transcribe all visible text on each supplied PDF page. Return one "
                    "result per page using the supplied page_number order. Preserve line "
                    "breaks, report an honest confidence between 0 and 1, and never invent "
                    "content that is not visible."
                ),
                PdfOcrResult,
            )
        except Exception:
            warnings.append("PDF_OCR_UNAVAILABLE")
            continue
        requested = set(batch)
        for page in result.pages:
            if page.page_number not in requested:
                continue
            text = page.text.strip()
            if not text:
                continue
            applied.add(page.page_number)
            blocks.append(
                DocumentBlock(
                    id=f"page-{page.page_number}-ocr-block-0",
                    kind="text_span",
                    text=text,
                    locator={
                        "page_number": page.page_number,
                        "page_index": page.page_number - 1,
                        "bbox": [],
                        "reading_order": 0,
                    },
                    attributes={
                        "ocr": True,
                        "confidence": page.confidence,
                    },
                ),
            )
            if page.confidence < 0.6:
                warnings.append(f"PDF_OCR_LOW_CONFIDENCE:{page.page_number}")
    for page_number in sorted(applied):
        warnings.append(f"PDF_OCR_APPLIED:{page_number}")
        warnings = [
            warning
            for warning in warnings
            if warning != f"NO_TEXT_PAGE:{page_number}"
        ]
    return snapshot.model_copy(
        update={
            "blocks": blocks,
            "warnings": sorted(set(warnings)),
        },
    )
