from __future__ import annotations

import pytest
from app.documents.tables.csv_adapter import (
    CsvDialectUncertainError,
    parse_csv_document,
)


def test_parse_csv_document_preserves_quoted_multiline_fields() -> None:
    document = parse_csv_document(
        'id,name,remark\r\n1,Alice,"first line\r\nsecond, line"\r\n2,Bob,ok\r\n'
    )

    assert document.decoded.encoding == "utf-8"
    assert document.dialect.delimiter == ","
    assert document.dialect.has_header is True
    assert document.column_names == ("id", "name", "remark")
    assert [record.line_start for record in document.records] == [2, 4]
    assert document.records[0].values == ("1", "Alice", "first line\r\nsecond, line")
    assert document.records[1].values == ("2", "Bob", "ok")


def test_parse_csv_document_detects_semicolon_dialect() -> None:
    document = parse_csv_document("id;name\n1;Alice\n")

    assert document.dialect.delimiter == ";"
    assert document.column_names == ("id", "name")


def test_parse_csv_document_defaults_to_comma_for_single_column() -> None:
    document = parse_csv_document("name\nAlice\nBob\n")

    assert document.dialect.delimiter == ","
    assert document.column_names == ("name",)
    assert [record.values for record in document.records] == [
        ("Alice",),
        ("Bob",),
    ]


def test_parse_csv_document_accepts_spaces_after_delimiters() -> None:
    document = parse_csv_document(
        '"Name", "Team"\r\n"Alice", "BAL"\r\n"Bob", "SF"\r\n',
    )

    assert document.column_names == ("Name", "Team")
    assert document.records[0].values == ("Alice", "BAL")


def test_parse_csv_document_rejects_inconsistent_record_width() -> None:
    with pytest.raises(CsvDialectUncertainError) as error:
        parse_csv_document("id,name\n1,Alice\n2\n")

    assert error.value.code == "CSV_DIALECT_UNCERTAIN"
    assert error.value.details["row_number"] == 3
    assert error.value.details["expected_fields"] == 2
    assert error.value.details["actual_fields"] == 1


def test_parse_csv_document_rejects_empty_input() -> None:
    with pytest.raises(CsvDialectUncertainError):
        parse_csv_document("")

