"""The common output of every parser: a ParsedDocument made of sections, each with blocks.

Tables are kept as real tables (header row + data rows), never flattened into prose,
so the chunker (Step 2) can keep each table whole.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()


class Table(BaseModel):
    headers: list[str]
    rows: list[list[str]]
    caption: str | None = None
    page: int | None = None

    def to_markdown(self) -> str:
        width = max([len(self.headers), *(len(r) for r in self.rows)])
        if width == 0:
            return ""
        headers = [*self.headers, *[""] * (width - len(self.headers))]
        lines = [
            "| " + " | ".join(_cell(h) for h in headers) + " |",
            "|" + "---|" * width,
        ]
        for row in self.rows:
            padded = [*row, *[""] * (width - len(row))]
            lines.append("| " + " | ".join(_cell(c) for c in padded) + " |")
        md = "\n".join(lines)
        return f"{self.caption}\n\n{md}" if self.caption else md


class Block(BaseModel):
    kind: Literal["text", "list_item", "table"]
    text: str = ""  # for tables: the Markdown rendering
    table: Table | None = None
    page: int | None = None


class Section(BaseModel):
    heading: str | None = None
    heading_path: list[str] = Field(default_factory=list)
    level: int = 0
    page: int | None = None
    blocks: list[Block] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    title: str
    file_type: str
    parser: str
    page_count: int | None = None
    sections: list[Section] = Field(default_factory=list)

    def replace_storage_title(self, storage_name: str, filename: str) -> bool:
        """Files are stored under their hash, so a parser that names the document after the
        file (CSV/Excel) gives it a hash as title. Use the original file name instead."""
        stem = Path(storage_name).stem
        if self.title != stem:
            return False
        nice = Path(filename).stem.replace("_", " ").strip() or filename
        self.title = nice
        for section in self.sections:
            if section.heading == stem:
                section.heading = nice
            section.heading_path = [nice if h == stem else h for h in section.heading_path]
        return True

    @property
    def tables(self) -> list[Table]:
        return [b.table for s in self.sections for b in s.blocks if b.table is not None]

    def to_markdown(self) -> str:
        """Readable full text: headings, paragraphs, list items and Markdown tables."""
        parts: list[str] = [f"# {self.title}"]
        for i, section in enumerate(self.sections):
            if section.heading and not (i == 0 and section.heading == self.title):
                parts.append("#" * min(section.level + 1, 6) + f" {section.heading}")
            for block in section.blocks:
                if block.kind == "list_item":
                    parts.append(f"- {block.text}")
                else:
                    parts.append(block.text)
        return "\n\n".join(p for p in parts if p)

    def plain_text(self) -> str:
        """Text used for fingerprints (duplicate detection)."""
        out: list[str] = []
        for section in self.sections:
            if section.heading:
                out.append(section.heading)
            for block in section.blocks:
                if block.table is not None:
                    out.append(" ".join(block.table.headers))
                    out.extend(" ".join(r) for r in block.table.rows)
                else:
                    out.append(block.text)
        return "\n".join(out)
