"""Text cleaning: tidy characters and whitespace, drop page headers/footers, fix heading levels."""

import re
import unicodedata
from collections import defaultdict

from app.core.config import Settings, get_settings
from app.ingestion.types import Block, ParsedDocument, Section

_INVISIBLE = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(?=[a-z])")
_SPACES = re.compile(r"[ \t  -   　]+")
_MANY_NEWLINES = re.compile(r"\n{3,}")
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+\S")


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").translate(_INVISIBLE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _HYPHEN_BREAK.sub(r"\1", text)  # "docu-\nment" -> "document"
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _MANY_NEWLINES.sub("\n\n", text).strip()


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def _boilerplate(doc: ParsedDocument, settings: Settings) -> set[str]:
    """Text blocks that repeat on many pages (running headers, footers, slide footers)."""
    pages_by_text: dict[str, set[int]] = defaultdict(set)
    all_pages: set[int] = set()
    for section in doc.sections:
        for block in section.blocks:
            if block.page is None:
                continue
            all_pages.add(block.page)
            if block.kind != "table":
                pages_by_text[_norm(block.text)].add(block.page)
    total = len(all_pages)
    if total < settings.boilerplate_min_pages:
        return set()
    return {
        text
        for text, pages in pages_by_text.items()
        if text
        and len(pages) >= settings.boilerplate_min_pages
        and len(pages) / total >= settings.boilerplate_min_page_ratio
    }


def _fix_heading_levels(sections: list[Section]) -> None:
    """PDF headings often all come out as level 1. Use their numbering ("3.1") instead."""
    headed = [s for s in sections if s.heading]
    if not headed or len({s.level for s in headed}) > 1:
        return
    numbered = [s for s in headed if _NUMBERED.match(s.heading)]
    if len(numbered) < 2:
        return
    for s in headed:
        m = _NUMBERED.match(s.heading)
        s.level = len(m.group(1).split(".")) if m else 1


def _rebuild_paths(sections: list[Section]) -> None:
    stack: list[tuple[int, str]] = []
    for s in sections:
        if not s.heading:
            s.heading_path = []
            continue
        stack = [(lv, h) for lv, h in stack if lv < s.level]
        stack.append((s.level, s.heading))
        s.heading_path = [h for _, h in stack]


def clean_document(doc: ParsedDocument, settings: Settings | None = None) -> dict:
    """Clean the document in place. Returns counts of what was changed."""
    s = settings or get_settings()
    doc.title = clean_text(doc.title) or doc.title
    repeated = _boilerplate(doc, s)
    stats = {"boilerplate_blocks_removed": 0, "empty_blocks_removed": 0}

    sections: list[Section] = []
    for section in doc.sections:
        if section.heading is not None:
            section.heading = clean_text(section.heading) or None
        blocks: list[Block] = []
        for block in section.blocks:
            if block.table is not None:
                t = block.table
                t.headers = [clean_text(h) for h in t.headers]
                t.rows = [[clean_text(c) for c in row] for row in t.rows]
                t.rows = [row for row in t.rows if any(row)]
                if t.caption:
                    t.caption = clean_text(t.caption) or None
                if not t.rows and not any(t.headers):
                    stats["empty_blocks_removed"] += 1
                    continue
                block.text = t.to_markdown()
            else:
                block.text = clean_text(block.text)
                if not block.text:
                    stats["empty_blocks_removed"] += 1
                    continue
                if _norm(block.text) in repeated:
                    stats["boilerplate_blocks_removed"] += 1
                    continue
            blocks.append(block)
        section.blocks = blocks
        if section.heading or section.blocks:
            sections.append(section)

    _fix_heading_levels(sections)
    _rebuild_paths(sections)
    doc.sections = sections
    return stats
