"""Split a ParsedDocument into chunks for search (Step 2).

Rules:
- Chunks follow sections and never cross one. Every chunk carries its heading path
  (e.g. ["HR Leave Policy", "3. Annual leave", "3.2 Carry-over"]), and the heading path is put
  in front of the text that gets embedded, so a chunk is findable by its context.
- Text and list items are packed up to `chunk_target_tokens`, with `chunk_overlap_ratio` of the
  previous chunk (in the same section) repeated at the start of the next one. Paragraphs that are
  too long are split by sentence, then by words.
- A table is never split across chunks and never mixed with prose: each table is one chunk.
  Only a table longer than `chunk_table_max_tokens` is cut into row groups, each repeating the
  header row, so every group still reads as a proper table.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.ingestion.types import ParsedDocument, Section, Table

TokenCounter = Callable[[str], int]
HEADING_SEPARATOR = " > "
_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+(?=[\"'(\[]?[A-Z0-9£$€•-])")


class Chunk(BaseModel):
    chunk_index: int
    kind: str  # "text" or "table"
    text: str  # the passage itself (shown to the user and the LLM)
    embed_text: str  # heading context + text (what gets embedded)
    heading_path: list[str] = Field(default_factory=list)
    section: str | None = None  # the closest heading
    page: int | None = None  # first page the chunk is on
    pages: list[int] = Field(default_factory=list)
    token_count: int = 0
    table_rows: str | None = None  # e.g. "1-40 of 120" when a huge table was split

    @property
    def heading_text(self) -> str:
        return HEADING_SEPARATOR.join(self.heading_path)


def whitespace_tokens(text: str) -> int:
    """A rough token counter (words). Used in tests and as a fallback."""
    return len(text.split())


@dataclass
class _Unit:
    text: str
    tokens: int
    page: int | None
    joins_previous: bool = False  # a piece of the same paragraph: join with a space


def _context(title: str, heading_path: list[str]) -> list[str]:
    path = [h for h in heading_path if h]
    if not path or path[0].strip().lower() != title.strip().lower():
        path = [title, *path]
    return path


def _split_words(text: str, limit: int, count: TokenCounter) -> list[str]:
    """Cut text that has no usable sentence breaks into pieces of at most `limit` tokens."""
    pieces, current = [], []
    for word in text.split():
        if current and count(" ".join([*current, word])) > limit:
            pieces.append(" ".join(current))
            current = []
        current.append(word)
        if count(" ".join(current)) > limit:  # one enormous "word" (e.g. a URL): hard cut
            joined = " ".join(current)
            while count(joined) > limit and len(joined) > 1:
                cut = max(1, len(joined) * limit // max(count(joined), 1))
                pieces.append(joined[:cut])
                joined = joined[cut:]
            current = [joined] if joined else []
    if current:
        pieces.append(" ".join(current))
    return [p for p in pieces if p.strip()]


def _text_units(text: str, page: int | None, limit: int, count: TokenCounter) -> list[_Unit]:
    text = text.strip()
    if not text:
        return []
    tokens = count(text)
    if tokens <= limit:
        return [_Unit(text, tokens, page)]
    units: list[_Unit] = []
    for sentence in _SENTENCE_END.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        pieces = [sentence] if count(sentence) <= limit else _split_words(sentence, limit, count)
        for piece in pieces:
            units.append(_Unit(piece, count(piece), page, joins_previous=bool(units)))
    return units


def _join(units: list[_Unit]) -> str:
    out = ""
    for i, unit in enumerate(units):
        if i == 0:
            out = unit.text
        else:
            out += (" " if unit.joins_previous else "\n\n") + unit.text
    return out


def _table_chunks(table: Table, limit: int, count: TokenCounter) -> list[tuple[str, str | None]]:
    """Return [(text, rows-note)]: the whole table, or row groups that repeat the header."""
    whole = table.to_markdown()
    if count(whole) <= limit or len(table.rows) <= 1:
        return [(whole, None)]
    header_only = Table(headers=table.headers, rows=[], caption=table.caption).to_markdown()
    budget = max(limit - count(header_only) - 10, 1)
    groups: list[list[list[str]]] = []
    current: list[list[str]] = []
    used = 0
    for row in table.rows:
        row_tokens = count(" | ".join(row)) + 2
        if current and used + row_tokens > budget:
            groups.append(current)
            current, used = [], 0
        current.append(row)
        used += row_tokens
    if current:
        groups.append(current)
    out, start, total = [], 1, len(table.rows)
    for rows in groups:
        end = start + len(rows) - 1
        note = f"{start}-{end} of {total}"
        caption = f"{table.caption} (rows {note})" if table.caption else f"Table rows {note}"
        part = Table(headers=table.headers, rows=rows, caption=caption).to_markdown()
        out.append((part, note))
        start = end + 1
    return out


def chunk_document(
    parsed: ParsedDocument,
    count_tokens: TokenCounter = whitespace_tokens,
    settings: Settings | None = None,
) -> list[Chunk]:
    s = settings or get_settings()
    target = s.chunk_target_tokens
    overlap = int(target * s.chunk_overlap_ratio)
    chunks: list[Chunk] = []

    def emit(section: Section, kind: str, text: str, pages: list[int], rows: str | None = None):
        path = _context(parsed.title, section.heading_path)
        heading = HEADING_SEPARATOR.join(path)
        page_list = sorted({p for p in pages if p is not None})
        if not page_list and section.page is not None:
            page_list = [section.page]
        chunks.append(
            Chunk(
                chunk_index=len(chunks),
                kind=kind,
                text=text,
                embed_text=f"{heading}\n\n{text}",
                heading_path=path,
                section=section.heading or (path[-1] if path else None),
                page=page_list[0] if page_list else None,
                pages=page_list,
                token_count=count_tokens(text),
                table_rows=rows,
            )
        )

    for section in parsed.sections:
        pending: list[_Unit] = []
        pending_tokens = 0
        new_units = 0  # units in `pending` that are not overlap carried from the last chunk
        lead_in: _Unit | None = None  # a whole short paragraph that may introduce a table

        def flush(keep_overlap: bool, section: Section = section) -> None:
            nonlocal pending, pending_tokens, new_units
            if pending and new_units:
                emit(section, "text", _join(pending), [u.page for u in pending])
            tail: list[_Unit] = []
            if keep_overlap and overlap > 0 and new_units:
                used = 0
                for unit in reversed(pending):
                    if used + unit.tokens > overlap:
                        break
                    tail.insert(0, unit)
                    used += unit.tokens
            if tail:
                tail[0] = _Unit(tail[0].text, tail[0].tokens, tail[0].page, False)
            pending, pending_tokens, new_units = tail, sum(u.tokens for u in tail), 0

        for block in section.blocks:
            if block.kind == "table" and block.table is not None:
                intro: _Unit | None = None
                if lead_in is not None and new_units and pending and pending[-1] is lead_in:
                    intro = pending.pop()
                    pending_tokens -= intro.tokens
                    new_units -= 1
                flush(keep_overlap=False)
                lead_in = None
                limit = s.chunk_table_max_tokens - (intro.tokens if intro else 0)
                for text, rows in _table_chunks(block.table, limit, count_tokens):
                    pages = [block.page or block.table.page]
                    if intro:  # the lead-in goes with every part, so each reads on its own
                        text, pages = f"{intro.text}\n\n{text}", [intro.page, *pages]
                    emit(section, "table", text, pages, rows)
                continue
            raw = f"- {block.text.strip()}" if block.kind == "list_item" else block.text
            units = _text_units(raw, block.page, target, count_tokens)
            for unit in units:
                if pending_tokens + unit.tokens > target:
                    flush(keep_overlap=True)
                    if pending_tokens + unit.tokens > target:  # overlap + unit too big
                        pending, pending_tokens = [], 0
                if not pending:
                    unit = _Unit(unit.text, unit.tokens, unit.page, False)
                pending.append(unit)
                pending_tokens += unit.tokens
                new_units += 1
            short = len(units) == 1 and units[0].tokens <= s.chunk_table_intro_max_tokens
            lead_in = pending[-1] if block.kind == "text" and short and pending else None
        flush(keep_overlap=False)
    return chunks
