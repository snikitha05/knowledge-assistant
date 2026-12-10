"""Docling parser for PDF, Word, PowerPoint, web pages and images (OCR with Tesseract)."""

import shutil
import threading
from functools import lru_cache
from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.ingestion.types import Block, ParsedDocument, Section, Table

log = get_logger(__name__)
_lock = threading.Lock()


class OcrUnavailable(RuntimeError):
    pass


def ocr_available(settings: Settings) -> bool:
    """Tesseract is installed in the worker image, not on the Mac."""
    if not settings.ocr_enabled:
        return False
    return settings.ocr_engine != "tesseract" or shutil.which("tesseract") is not None


@lru_cache(maxsize=1)
def _converter(
    ocr_enabled: bool, ocr_engine: str, langs: tuple[str, ...], tables: bool, threads: int
):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        AcceleratorOptions,
        PdfPipelineOptions,
        TesseractCliOcrOptions,
    )
    from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

    opts = PdfPipelineOptions(
        do_ocr=ocr_enabled,
        do_table_structure=tables,
        accelerator_options=AcceleratorOptions(num_threads=threads),
    )
    if ocr_engine == "tesseract":
        opts.ocr_options = TesseractCliOcrOptions(lang=list(langs))
    return DocumentConverter(
        allowed_formats=[
            InputFormat.PDF,
            InputFormat.DOCX,
            InputFormat.PPTX,
            InputFormat.HTML,
            InputFormat.IMAGE,
        ],
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=opts),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts),
        },
    )


def get_converter(settings: Settings | None = None):
    s = settings or get_settings()
    return _converter(
        ocr_available(s),
        s.ocr_engine,
        tuple(s.ocr_languages),
        s.docling_table_structure,
        s.docling_num_threads,
    )


def warm_up(settings: Settings | None = None) -> None:
    """Build the converter and download/load its models ahead of the first job."""
    from docling.datamodel.base_models import InputFormat

    converter = get_converter(settings)
    converter.initialize_pipeline(InputFormat.PDF)
    converter.initialize_pipeline(InputFormat.IMAGE)


def _page(item) -> int | None:
    prov = getattr(item, "prov", None)
    return prov[0].page_no if prov else None


def _table(item, doc) -> Table:
    df = item.export_to_dataframe(doc=doc)
    headers = [str(c).strip() for c in df.columns]
    rows = [
        ["" if v is None else str(v).strip() for v in row] for row in df.itertuples(index=False)
    ]
    caption = item.caption_text(doc) or None
    return Table(headers=headers, rows=rows, caption=caption, page=_page(item))


def docling_to_parsed(doc, file_type: str, fallback_title: str) -> ParsedDocument:
    """Turn a DoclingDocument into our ParsedDocument (sections with heading paths)."""
    from docling_core.types.doc import (
        GroupLabel,
        ListItem,
        SectionHeaderItem,
        TableItem,
        TextItem,
        TitleItem,
    )

    title: str | None = None
    sections: list[Section] = [Section()]
    stack: list[tuple[int, str]] = []  # (level, heading)
    last_inline_parent: str | None = None

    def start_section(heading: str, level: int, page: int | None) -> None:
        nonlocal stack
        stack = [(lv, h) for lv, h in stack if lv < level]
        stack.append((level, heading))
        sections.append(
            Section(heading=heading, heading_path=[h for _, h in stack], level=level, page=page)
        )

    for item, _depth in doc.iterate_items():
        page = _page(item)
        if isinstance(item, TitleItem):
            last_inline_parent = None
            text = item.text.strip()
            if not text:
                continue
            if title is None:
                title = text
            else:  # e.g. every slide title after the first one
                start_section(text, 1, page)
        elif isinstance(item, SectionHeaderItem):
            last_inline_parent = None
            text = item.text.strip()
            if text:
                start_section(text, max(int(getattr(item, "level", 1) or 1), 1), page)
        elif isinstance(item, TableItem):
            last_inline_parent = None
            table = _table(item, doc)
            sections[-1].blocks.append(
                Block(kind="table", text=table.to_markdown(), table=table, page=page)
            )
        elif isinstance(item, TextItem):
            parent = item.parent.resolve(doc) if item.parent is not None else None
            is_inline = parent is not None and getattr(parent, "label", None) == GroupLabel.INLINE
            parent_ref = item.parent.cref if is_inline else None
            blocks = sections[-1].blocks
            if is_inline and parent_ref == last_inline_parent and blocks:
                blocks[-1].text += item.text  # web page text split by <b>, <a> etc.
                continue
            last_inline_parent = parent_ref
            kind = "list_item" if isinstance(item, ListItem) else "text"
            blocks.append(Block(kind=kind, text=item.text, page=page))

    if title is None:
        first = next((s.heading for s in sections if s.heading), None)
        title = first or fallback_title
    page_count = len(doc.pages) if getattr(doc, "pages", None) else None
    return ParsedDocument(
        title=title,
        file_type=file_type,
        parser="docling",
        page_count=page_count,
        sections=sections,
    )


def parse_with_docling(
    path: Path, file_type: str, settings: Settings | None = None
) -> ParsedDocument:
    s = settings or get_settings()
    if file_type == "image" and not ocr_available(s):
        raise OcrUnavailable(
            "Reading scanned images needs OCR (Tesseract), which runs in the worker container."
        )
    converter = get_converter(s)
    with _lock:  # Docling models are not guaranteed thread-safe
        result = converter.convert(str(path))
    return docling_to_parsed(result.document, file_type, path.stem.replace("_", " "))
