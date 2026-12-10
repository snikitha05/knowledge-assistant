"""Fallback parser (Unstructured), used only when Docling fails on a file."""

from pathlib import Path

from app.ingestion.types import Block, ParsedDocument, Section, Table


def parse_with_unstructured(path: Path, file_type: str) -> ParsedDocument:
    from unstructured.partition.auto import partition

    elements = partition(filename=str(path))
    title: str | None = None
    sections: list[Section] = [Section()]
    for el in elements:
        category = getattr(el, "category", "")
        text = (el.text or "").strip()
        page = getattr(el.metadata, "page_number", None)
        if not text:
            continue
        if category == "Title":
            if title is None:
                title = text
            else:
                sections.append(Section(heading=text, heading_path=[text], level=1, page=page))
        elif category == "Table":
            html = getattr(el.metadata, "text_as_html", None)
            table = _html_table(html) if html else None
            if table is None:
                sections[-1].blocks.append(Block(kind="text", text=text, page=page))
            else:
                table.page = page
                sections[-1].blocks.append(
                    Block(kind="table", text=table.to_markdown(), table=table, page=page)
                )
        else:
            kind = "list_item" if category == "ListItem" else "text"
            sections[-1].blocks.append(Block(kind=kind, text=text, page=page))
    return ParsedDocument(
        title=title or path.stem.replace("_", " "),
        file_type=file_type,
        parser="unstructured",
        sections=sections,
    )


def _html_table(html: str) -> Table | None:
    from io import StringIO

    import pandas as pd

    try:
        frames = pd.read_html(StringIO(html))
    except ValueError:
        return None
    if not frames:
        return None
    df = frames[0].fillna("")
    return Table(
        headers=[str(c) for c in df.columns],
        rows=[[str(v) for v in row] for row in df.itertuples(index=False)],
    )
