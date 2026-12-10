from app.core.config import Settings
from app.ingestion.cleaner import clean_document, clean_text
from app.ingestion.types import Block, ParsedDocument, Section, Table


def test_clean_text_fixes_characters_and_spacing():
    raw = "Docu-\nment  with odd​ spacing\x07 and ﬁne liga­tures\n\n\n\nEnd"
    assert clean_text(raw) == "Document with odd spacing and fine ligatures\n\nEnd"


def test_clean_text_keeps_real_hyphens():
    assert clean_text("full-time and part-time") == "full-time and part-time"


def _doc(sections):
    return ParsedDocument(title="T", file_type="pdf", parser="test", sections=sections)


def test_repeated_footer_removed_but_content_kept():
    footer = "Northwind | Page footer"
    sections = [
        Section(
            heading=f"Slide {p}",
            level=1,
            blocks=[
                Block(kind="text", text=f"Body {p}", page=p),
                Block(kind="text", text=footer, page=p),
            ],
        )
        for p in range(1, 6)
    ]
    stats = clean_document(_doc(sections), Settings(_env_file=None))
    assert stats["boilerplate_blocks_removed"] == 5
    texts = [b.text for s in sections for b in s.blocks]
    assert footer not in texts


def test_footer_logic_ignores_short_documents():
    sections = [Section(blocks=[Block(kind="text", text="Same", page=p)]) for p in (1, 2)]
    doc = _doc(sections)
    clean_document(doc, Settings(_env_file=None))
    assert sum(len(s.blocks) for s in doc.sections) == 2


def test_empty_blocks_and_empty_table_rows_removed():
    table = Table(headers=["A", "B"], rows=[["1", "2"], ["", ""]])
    doc = _doc([Section(blocks=[Block(kind="text", text="  "), Block(kind="table", table=table)])])
    stats = clean_document(doc, Settings(_env_file=None))
    assert stats["empty_blocks_removed"] == 1
    assert doc.tables[0].rows == [["1", "2"]]
    assert doc.sections[0].blocks[0].text.startswith("| A | B |")


def test_numbered_headings_get_levels_and_paths():
    doc = _doc(
        [
            Section(heading="1. Intro", level=1),
            Section(heading="2. Leave", level=1),
            Section(heading="2.1 Carry over", level=1),
            Section(heading="2.1.1 Deadline", level=1),
            Section(heading="3. Sick", level=1),
        ]
    )
    clean_document(doc, Settings(_env_file=None))
    assert [s.level for s in doc.sections] == [1, 1, 2, 3, 1]
    assert doc.sections[3].heading_path == ["2. Leave", "2.1 Carry over", "2.1.1 Deadline"]
    assert doc.sections[4].heading_path == ["3. Sick"]
