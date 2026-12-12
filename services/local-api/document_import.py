"""Extract local document text without changing the imported original."""

from collections.abc import Iterator
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pypdf import PdfReader, apply_configuration

OFFICE_EXPANDED_LIMIT = 64 * 1024 * 1024
OFFICE_MEMBER_LIMIT = 10000
PDF_PAGE_LIMIT = 500
PDF_PAGE_STREAM_LIMIT = 8 * 1024 * 1024
WORKBOOK_CELL_LIMIT = 1_000_000
WORKSHEET_COLUMN_LIMIT = 256


class TextExtractionError(Exception):
    """Report a stable error label through the per-file import result."""


def _check_office_package(data: bytes) -> None:
    with ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > OFFICE_MEMBER_LIMIT or sum(item.file_size for item in members) > OFFICE_EXPANDED_LIMIT:
            raise TextExtractionError("content_too_large")
        if any(member.flag_bits & 1 for member in members):
            raise TextExtractionError("password_required")


def _pdf_text(data: bytes) -> Iterator[str]:
    with apply_configuration(
        jbig2dec_binary=None,
        zlib_maximum_output_length=PDF_PAGE_STREAM_LIMIT,
        lzw_maximum_output_length=PDF_PAGE_STREAM_LIMIT,
        run_length_maximum_output_length=PDF_PAGE_STREAM_LIMIT,
        array_based_stream_maximum_output_length=2 * PDF_PAGE_STREAM_LIMIT,
    ), PdfReader(BytesIO(data)) as document:
        if document.is_encrypted:
            raise TextExtractionError("password_required")
        if len(document.pages) > PDF_PAGE_LIMIT:
            raise TextExtractionError("content_too_large")
        for page in document.pages:
            stream = page.get_contents()
            if stream is not None and len(stream.get_data()) > PDF_PAGE_STREAM_LIMIT:
                raise TextExtractionError("content_too_large")
            text = page.extract_text()
            if text.strip():
                yield text.strip()


def _word_text(data: bytes) -> Iterator[str]:
    document = Document(BytesIO(data))
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            if item.text:
                yield item.text
        else:
            for row in item.rows:
                yield "\t".join(cell.text for cell in row.cells)


def _spreadsheet_text(data: bytes) -> Iterator[str]:
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    scanned_cells = 0
    try:
        for sheet in workbook.worksheets:
            yield sheet.title
            if (sheet.max_column or 0) > WORKSHEET_COLUMN_LIMIT:
                raise TextExtractionError("content_too_large")
            for row in sheet.iter_rows(values_only=True):
                scanned_cells += max(1, len(row))
                if scanned_cells > WORKBOOK_CELL_LIMIT or len(row) > WORKSHEET_COLUMN_LIMIT:
                    raise TextExtractionError("content_too_large")
                if any(cell is not None for cell in row):
                    yield "\t".join(str(cell) if cell is not None else "" for cell in row).rstrip("\t")
    finally:
        workbook.close()


def extract_document(data: bytes, suffix: str, limit: int) -> str:
    extractors = {".pdf": _pdf_text, ".docx": _word_text, ".xlsx": _spreadsheet_text}
    try:
        if suffix in (".docx", ".xlsx"):
            _check_office_package(data)
        parts: list[str] = []
        length = 0
        for text in extractors[suffix](data):
            text = text.replace("\x00", "")
            length += len(text) + (2 if parts else 0)
            if length > limit:
                raise TextExtractionError("content_too_large")
            parts.append(text)
        return "\n\n".join(parts)
    except TextExtractionError:
        raise
    except MemoryError:
        raise TextExtractionError("content_too_large") from None
    except Exception:
        # Keep parser diagnostics (including raw data and paths) out of the import response.
        raise TextExtractionError("invalid_document") from None
