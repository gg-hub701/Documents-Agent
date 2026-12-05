from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

from app.api.errors import ErrorCode
from app.documents.text.decoder import DecodedText, decode_text

_SUPPORTED_DELIMITERS = ",;\t|"
_HEADER_HINTS = frozenset(
    {
        "id",
        "name",
        "value",
        "amount",
        "city",
        "department",
        "category",
        "date",
        "type",
        "编号",
        "姓名",
        "金额",
        "城市",
        "部门",
        "类别",
        "日期",
        "类型",
        "备注",
        "字段",
        "值",
    },
)


class CsvDialectUncertainError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = ErrorCode.CSV_DIALECT_UNCERTAIN
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class CsvDialectInfo:
    delimiter: str
    quotechar: str
    has_header: bool


@dataclass(frozen=True, slots=True)
class CsvRecord:
    values: tuple[str, ...]
    line_start: int
    line_end: int


@dataclass(frozen=True, slots=True)
class CsvDocument:
    decoded: DecodedText
    dialect: CsvDialectInfo
    column_names: tuple[str, ...]
    records: tuple[CsvRecord, ...]


@dataclass(frozen=True, slots=True)
class _CsvDialectSpec:
    delimiter: str
    quotechar: str


def parse_csv_document(source: str | bytes) -> CsvDocument:
    decoded = decode_text(source) if isinstance(source, bytes) else DecodedText(
        text=source,
        encoding="utf-8",
        confidence=1.0,
        has_bom=False,
        requires_confirmation=False,
    )
    if not decoded.text:
        raise CsvDialectUncertainError("CSV 内容为空")

    dialect = _detect_dialect(decoded.text)
    normalized_text = _strip_spaces_before_quoted_fields(
        decoded.text,
        delimiter=dialect.delimiter,
        quotechar=dialect.quotechar,
    )
    stream = io.StringIO(normalized_text, newline="")
    reader = csv.reader(
        stream,
        delimiter=dialect.delimiter,
        quotechar=dialect.quotechar,
        doublequote=True,
    )

    raw_records: list[tuple[tuple[str, ...], int, int]] = []
    previous_line = 1
    for values in reader:
        line_start = previous_line
        line_end = reader.line_num
        previous_line = line_end + 1
        if not values:
            continue
        raw_records.append((tuple(values), line_start, line_end))

    if not raw_records:
        raise CsvDialectUncertainError("CSV 未包含可解析记录")

    expected_fields = len(raw_records[0][0])
    for values, _line_start, line_end in raw_records[1:]:
        if len(values) != expected_fields:
            raise CsvDialectUncertainError(
                "CSV 记录的字段数量不一致",
                details={
                    "row_number": line_end,
                    "expected_fields": expected_fields,
                    "actual_fields": len(values),
                },
            )

    header_values, _header_start, _header_end = raw_records[0]
    has_header = _has_header(
        decoded.text,
        tuple(values for values, _start, _end in raw_records),
    )
    if has_header:
        column_names = header_values
        data_records = raw_records[1:]
    else:
        column_names = tuple(
            f"column_{index + 1}" for index in range(expected_fields)
        )
        data_records = raw_records

    return CsvDocument(
        decoded=decoded,
        dialect=CsvDialectInfo(
            delimiter=dialect.delimiter,
            quotechar=dialect.quotechar,
            has_header=has_header,
        ),
        column_names=column_names,
        records=tuple(
            CsvRecord(values=values, line_start=line_start, line_end=line_end)
            for values, line_start, line_end in data_records
        ),
    )


def _strip_spaces_before_quoted_fields(
    text: str,
    *,
    delimiter: str,
    quotechar: str,
) -> str:
    """Allow spaces after delimiters without trimming unquoted field values."""
    output: list[str] = []
    in_quotes = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == quotechar:
            if in_quotes and index + 1 < len(text) and text[index + 1] == quotechar:
                output.extend((char, char))
                index += 2
                continue
            in_quotes = not in_quotes
            output.append(char)
            index += 1
            continue
        if not in_quotes and char == delimiter:
            output.append(char)
            spaces_start = index + 1
            next_nonspace = spaces_start
            while next_nonspace < len(text) and text[next_nonspace] in {" ", "\t"}:
                next_nonspace += 1
            if next_nonspace < len(text) and text[next_nonspace] == quotechar:
                index = next_nonspace
            else:
                output.extend(text[spaces_start:next_nonspace])
                index = next_nonspace
            continue
        output.append(char)
        index += 1
    return "".join(output)


def _detect_dialect(text: str) -> _CsvDialectSpec:
    sample = text[:65536]
    try:
        sniffed = csv.Sniffer().sniff(sample, delimiters=_SUPPORTED_DELIMITERS)
        return _CsvDialectSpec(
            delimiter=sniffed.delimiter,
            quotechar=sniffed.quotechar or '"',
        )
    except csv.Error as exc:
        candidates = {
            delimiter: sample.count(delimiter) for delimiter in _SUPPORTED_DELIMITERS
        }
        viable = [delimiter for delimiter, count in candidates.items() if count > 0]
        if not viable:
            # A valid CSV may contain a single column, so no delimiter is
            # present. Comma is the RFC 4180 default.
            return _CsvDialectSpec(delimiter=",", quotechar='"')
        if len(viable) != 1:
            raise CsvDialectUncertainError(
                "无法确定 CSV 分隔符",
                details={
                    "candidate_delimiters": viable,
                    "error": str(exc),
                },
            ) from exc
        return _CsvDialectSpec(delimiter=viable[0], quotechar='"')


def _has_header(
    text: str,
    records: tuple[tuple[str, ...], ...],
) -> bool:
    try:
        if bool(csv.Sniffer().has_header(text[:65536])):
            return True
    except csv.Error:
        pass

    first_record = records[0]
    if (
        any(not value.strip() for value in first_record)
        or len(set(first_record)) != len(first_record)
    ):
        return False
    if len(records) < 2:
        return True
    if all(
        re.fullmatch(
            r"[a-z][a-z0-9_-]*|[\u4e00-\u9fff][\u4e00-\u9fff0-9_-]*",
            value,
            flags=re.IGNORECASE,
        )
        for value in first_record
    ) and any(value.lower() in _HEADER_HINTS for value in first_record):
        return True

    for later_record in records[1:]:
        if any(
            not header.strip().replace("-", "").isdigit()
            and value.strip().replace(".", "", 1).isdigit()
            for header, value in zip(first_record, later_record, strict=True)
        ):
            return True
    return False
