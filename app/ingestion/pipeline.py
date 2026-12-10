"""File -> clean, masked ParsedDocument. Pure function: no database, no queue."""

from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import Settings, get_settings
from app.guardrails.pii import mask_document
from app.ingestion.cleaner import clean_document
from app.ingestion.dedup import content_hash, simhash
from app.ingestion.parsers import parse_file
from app.ingestion.types import ParsedDocument


@dataclass
class ProcessedFile:
    document: ParsedDocument
    cleaning: dict
    pii_masked: dict[str, int]
    content_sha256: str
    simhash: int
    text_chars: int
    extra: dict = field(default_factory=dict)


def process_file(path: Path, file_type: str, settings: Settings | None = None) -> ProcessedFile:
    s = settings or get_settings()
    doc = parse_file(path, file_type, s)
    cleaning = clean_document(doc, s)
    pii = mask_document(doc, s) if s.pii_masking_enabled else {}
    text = doc.plain_text()
    return ProcessedFile(
        document=doc,
        cleaning=cleaning,
        pii_masked=pii,
        content_sha256=content_hash(text),
        simhash=simhash(text),
        text_chars=len(text),
    )
