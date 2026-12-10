"""Pick the right parser for a file. Docling for documents and images, pandas for tables."""

from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.ingestion.types import ParsedDocument

log = get_logger(__name__)

FILE_TYPES = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".html": "html",
    ".htm": "html",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".tif": "image",
    ".tiff": "image",
    ".csv": "csv",
    ".xlsx": "xlsx",
}


class UnsupportedFileType(ValueError):
    pass


def file_type_for(filename: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    ext = Path(filename).suffix.lower()
    if ext not in s.supported_extensions or ext not in FILE_TYPES:
        raise UnsupportedFileType(
            f"'{ext or filename}' files are not supported. "
            f"Supported: {', '.join(s.supported_extensions)}"
        )
    return FILE_TYPES[ext]


def parse_file(path: Path, file_type: str, settings: Settings | None = None) -> ParsedDocument:
    s = settings or get_settings()
    if file_type == "csv":
        from app.ingestion.parsers.tabular import parse_csv

        return parse_csv(path)
    if file_type == "xlsx":
        from app.ingestion.parsers.tabular import parse_excel

        return parse_excel(path)

    from app.ingestion.parsers.docling_parser import parse_with_docling

    try:
        return parse_with_docling(path, file_type, s)
    except Exception as exc:
        if not s.parser_fallback_enabled or file_type not in s.parser_fallback_types:
            raise
        log.warning("docling_failed_using_fallback", file=path.name, error=str(exc)[:300])
        from app.ingestion.parsers.fallback import parse_with_unstructured

        return parse_with_unstructured(path, file_type)
