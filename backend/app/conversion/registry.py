from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.api.errors import AppError, ErrorCode
from app.api.schemas.uploads import SupportedFormat

ConversionFidelity = Literal["lossless", "lossy", "visual"]


@dataclass(frozen=True, slots=True, order=True)
class ConversionKey:
    source: SupportedFormat
    target: SupportedFormat

    def as_tuple(self) -> tuple[SupportedFormat, SupportedFormat]:
        return self.source, self.target

    @property
    def label(self) -> str:
        return f"{self.source.value}->{self.target.value}"


@dataclass(frozen=True, slots=True)
class ConversionSpec:
    key: ConversionKey
    fidelity: ConversionFidelity
    validators: tuple[str, ...]
    input_rules: tuple[str, ...] = ("readable_source",)
    output_rules: tuple[str, ...] = ("reopen_output",)
    version: int = 1

    @property
    def sort_key(self) -> tuple[str, str]:
        return self.key.source.value, self.key.target.value


class UnsupportedConversionError(AppError):
    def __init__(self, source: SupportedFormat, target: SupportedFormat) -> None:
        super().__init__(
            ErrorCode.UNSUPPORTED_CONVERSION,
            f"unsupported conversion: {source.value}->{target.value}",
            details={
                "source_format": source.value,
                "target_format": target.value,
            },
        )


class ConversionRegistry:
    def __init__(
        self,
        specs: tuple[ConversionSpec, ...],
        *,
        version: int = 1,
    ) -> None:
        by_key: dict[ConversionKey, ConversionSpec] = {}
        for spec in specs:
            if spec.key in by_key:
                raise ValueError(f"duplicate conversion key: {spec.key.label}")
            by_key[spec.key] = spec
        self._by_key = by_key
        self._specs = tuple(sorted(specs, key=lambda item: item.sort_key))
        self.version = version

    def supports_conversion(
        self,
        source: SupportedFormat,
        target: SupportedFormat,
    ) -> bool:
        return ConversionKey(source, target) in self._by_key

    def get(self, source: SupportedFormat, target: SupportedFormat) -> ConversionSpec:
        spec = self._by_key.get(ConversionKey(source, target))
        if spec is None:
            raise UnsupportedConversionError(source, target)
        return spec

    def list_specs(self) -> tuple[ConversionSpec, ...]:
        return self._specs


def _spec(
    source: SupportedFormat,
    target: SupportedFormat,
    fidelity: ConversionFidelity,
    *validators: str,
    input_rules: tuple[str, ...] = ("readable_source",),
) -> ConversionSpec:
    return ConversionSpec(
        key=ConversionKey(source, target),
        fidelity=fidelity,
        validators=validators,
        input_rules=input_rules,
    )


def default_conversion_registry() -> ConversionRegistry:
    f = SupportedFormat
    specs = (
        _spec(f.CSV, f.XLSX, "lossy", "csv_table", "xlsx_structure"),
        _spec(f.XLSX, f.CSV, "lossy", "csv_table"),
        _spec(f.TXT, f.MD, "lossless", "text_encoding", "text_structure"),
        _spec(f.MD, f.TXT, "lossy", "text_encoding", "text_structure"),
        _spec(f.DOCX, f.PDF, "visual", "pdf_reopen", "office_structure"),
        _spec(f.XLSX, f.PDF, "visual", "pdf_reopen", "xlsx_structure"),
        _spec(f.PPTX, f.PDF, "visual", "pdf_reopen", "pptx_structure"),
        _spec(f.DOCX, f.TXT, "lossy", "text_encoding", "docx_structure"),
        _spec(f.DOCX, f.MD, "lossy", "text_encoding", "docx_structure"),
        _spec(f.PPTX, f.TXT, "lossy", "text_encoding", "pptx_structure"),
        _spec(f.PPTX, f.MD, "lossy", "text_encoding", "pptx_structure"),
        _spec(f.PDF, f.TXT, "lossy", "pdf_reopen", "text_encoding"),
        _spec(f.PDF, f.MD, "lossy", "pdf_reopen", "text_encoding"),
        _spec(f.PDF, f.CSV, "lossy", "pdf_reopen", "csv_table"),
        _spec(f.PDF, f.PNG, "visual", "pdf_reopen", "image_probe"),
        _spec(f.PDF, f.JPEG, "visual", "pdf_reopen", "image_probe"),
        _spec(f.PDF, f.WEBP, "visual", "pdf_reopen", "image_probe"),
        _spec(f.TXT, f.DOCX, "lossy", "docx_structure", "text_encoding"),
        _spec(f.TXT, f.PPTX, "lossy", "pptx_structure", "text_encoding"),
        _spec(f.TXT, f.PDF, "visual", "pdf_reopen", "text_encoding"),
        _spec(f.MD, f.DOCX, "lossy", "docx_structure", "text_encoding"),
        _spec(f.MD, f.PPTX, "lossy", "pptx_structure", "text_encoding"),
        _spec(f.MD, f.PDF, "visual", "pdf_reopen", "text_encoding"),
        _spec(f.CSV, f.DOCX, "lossy", "docx_structure", "csv_table"),
        _spec(f.CSV, f.PPTX, "lossy", "pptx_structure", "csv_table"),
        _spec(f.CSV, f.PDF, "visual", "pdf_reopen", "csv_table"),
    )
    image_formats = (f.PNG, f.JPEG, f.WEBP)
    for source in image_formats:
        specs += tuple(
            _spec(
                source, target, "lossy" if f.JPEG in {source, target} else "lossless", "image_probe"
            )
            for target in image_formats
            if target is not source
        )
        specs += tuple(
            _spec(source, target, "visual", "image_probe")
            for target in (f.DOCX, f.PPTX, f.PDF)
        )
    return ConversionRegistry(specs)
