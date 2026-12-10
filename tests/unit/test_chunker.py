"""Section chunker: headings kept, tables never split across chunks, sizes within limits."""

from pathlib import Path

import pytest

from app.core.config import Settings
from app.ingestion.chunker import chunk_document, whitespace_tokens
from app.ingestion.parsers.tabular import parse_csv, parse_excel
from app.ingestion.types import Block, ParsedDocument, Section, Table

SAMPLES = Path(__file__).parents[2] / "sample_docs"


def settings(**kw) -> Settings:
    base = {"chunk_target_tokens": 40, "chunk_overlap_ratio": 0.25, "chunk_table_max_tokens": 500}
    return Settings(_env_file=None, **{**base, **kw})


def words(prefix: str, n: int) -> str:
    return " ".join(f"{prefix}{i}" for i in range(n)) + "."


def table(rows: int, caption: str | None = None) -> Table:
    return Table(
        headers=["Grade", "Title", "Min", "Max"],
        rows=[[f"G{i}", f"Role {i}", str(1000 * i), str(2000 * i)] for i in range(rows)],
        caption=caption,
    )


def doc(*sections: Section, title: str = "HR Policy") -> ParsedDocument:
    return ParsedDocument(title=title, file_type="pdf", parser="test", sections=list(sections))


def section(path: list[str], *blocks: Block, page: int | None = 1) -> Section:
    return Section(heading=path[-1], heading_path=path, level=len(path), page=page,
                   blocks=list(blocks))  # fmt: skip


def text(t: str, page: int | None = 1) -> Block:
    return Block(kind="text", text=t, page=page)


def table_block(t: Table, page: int | None = 2) -> Block:
    return Block(kind="table", text=t.to_markdown(), table=t, page=page)


def test_every_chunk_carries_its_heading_path_and_embeds_it():
    d = doc(
        section(["Leave"], text("Leave intro.")),
        section(["Leave", "Parental leave"], text("Primary carers get 16 weeks.")),
    )
    chunks = chunk_document(d, whitespace_tokens, settings())
    assert [c.heading_path for c in chunks] == [
        ["HR Policy", "Leave"],
        ["HR Policy", "Leave", "Parental leave"],
    ]
    assert chunks[1].heading_text == "HR Policy > Leave > Parental leave"
    assert chunks[1].section == "Parental leave"
    assert chunks[1].embed_text.startswith("HR Policy > Leave > Parental leave\n\n")
    assert chunks[1].text == "Primary carers get 16 weeks."
    assert [c.chunk_index for c in chunks] == [0, 1]


def test_title_is_not_repeated_when_heading_path_starts_with_it():
    d = doc(section(["HR Policy", "Scope"], text("Applies to all.")))
    chunk = chunk_document(d, whitespace_tokens, settings())[0]
    assert chunk.heading_path == ["HR Policy", "Scope"]


def test_chunks_never_cross_sections():
    d = doc(section(["A"], text("alpha text.")), section(["B"], text("beta text.")))
    chunks = chunk_document(d, whitespace_tokens, settings())
    assert [c.text for c in chunks] == ["alpha text.", "beta text."]


def test_long_text_is_split_within_limits_with_overlap():
    paragraphs = [text(words(f"p{j}w", 15)) for j in range(8)]  # 8 x 15 words
    d = doc(section(["Long"], *paragraphs))
    s = settings(chunk_overlap_ratio=0.4)  # 16 tokens: room for one paragraph
    chunks = chunk_document(d, whitespace_tokens, s)
    assert len(chunks) > 2
    assert all(whitespace_tokens(c.text) <= s.chunk_target_tokens for c in chunks)
    # the last paragraph of a chunk is repeated at the start of the next one (overlap)
    for a, b in zip(chunks, chunks[1:], strict=False):
        assert b.text.split("\n\n")[0] == a.text.split("\n\n")[-1]
    # nothing is lost
    joined = " ".join(c.text for c in chunks)
    assert all(p.text in joined for p in paragraphs)


def test_one_huge_paragraph_is_split_by_sentence_then_words():
    sentences = " ".join(f"Sentence {i} says {words('w', 6)}" for i in range(20))
    monster = "x" * 10 + " " + " ".join(["word"] * 100)  # no sentence breaks at all
    d = doc(section(["Big"], text(sentences), text(monster)))
    s = settings()
    chunks = chunk_document(d, whitespace_tokens, s)
    assert all(c.token_count <= s.chunk_target_tokens for c in chunks)
    assert sum(c.text.count("word") for c in chunks) >= 100


@pytest.mark.parametrize("rows", [1, 5, 20])
def test_a_table_is_one_whole_chunk(rows):
    t = table(rows, caption="Salary bands")
    before, after = text(words("b", 50)), text(words("a", 10))
    d = doc(section(["Pay"], before, table_block(t), after))
    chunks = chunk_document(d, whitespace_tokens, settings())
    table_chunks = [c for c in chunks if c.kind == "table"]
    assert len(table_chunks) == 1
    assert t.to_markdown() in table_chunks[0].text
    assert table_chunks[0].page == 2
    # no table row leaks into a text chunk
    for c in chunks:
        if c.kind == "text":
            assert "| G0 |" not in c.text


def test_short_lead_in_sentence_travels_with_its_table():
    t = table(3)
    d = doc(section(["Hotels"], text("The maximum hotel cost per night is:"), table_block(t)))
    chunks = chunk_document(d, whitespace_tokens, settings())
    assert len(chunks) == 1
    assert chunks[0].kind == "table"
    assert chunks[0].text.startswith("The maximum hotel cost per night is:\n\n")
    assert chunks[0].pages == [1, 2]


def test_a_huge_table_becomes_row_groups_that_repeat_the_header():
    t = table(120)
    s = settings(chunk_table_max_tokens=150)
    chunks = chunk_document(doc(section(["Pay"], table_block(t))), whitespace_tokens, s)
    assert len(chunks) > 1
    header = "| Grade | Title | Min | Max |"
    seen_rows = []
    for c in chunks:
        assert c.kind == "table"
        assert header in c.text
        assert c.token_count <= s.chunk_table_max_tokens
        assert c.table_rows and c.table_rows.endswith("of 120")
        seen_rows += [ln for ln in c.text.splitlines() if ln.startswith("| G") and ln[3].isdigit()]
    assert len(seen_rows) == 120  # every row exactly once, none cut in half


def test_pages_are_kept():
    d = doc(section(["S"], text("on page three.", page=3), text("on page four.", page=4)))
    c = chunk_document(d, whitespace_tokens, settings())[0]
    assert (c.page, c.pages) == (3, [3, 4])


def test_list_items_become_bullets():
    d = doc(section(["Steps"], Block(kind="list_item", text="Report it"),
                    Block(kind="list_item", text="Call IT")))  # fmt: skip
    assert chunk_document(d, whitespace_tokens, settings())[0].text == "- Report it\n\n- Call IT"


def test_empty_sections_make_no_chunks():
    d = doc(section(["Empty"]), section(["Blank"], text("   ")))
    assert chunk_document(d, whitespace_tokens, settings()) == []


def test_chunking_is_deterministic():
    d = parse_excel(SAMPLES / "office_locations_contacts.xlsx")
    a = chunk_document(d, whitespace_tokens, settings())
    b = chunk_document(d, whitespace_tokens, settings())
    assert [c.model_dump() for c in a] == [c.model_dump() for c in b]


def test_spreadsheet_sheets_stay_whole_with_default_settings():
    s = Settings(_env_file=None)
    for path, parse in [
        (SAMPLES / "salary_bands_2026.csv", parse_csv),
        (SAMPLES / "office_locations_contacts.xlsx", parse_excel),
        (SAMPLES / "company_holidays_2027.xlsx", parse_excel),
    ]:
        parsed = parse(path)
        chunks = chunk_document(parsed, whitespace_tokens, s)
        assert len(chunks) == len(parsed.tables), path.name
        for t, c in zip(parsed.tables, chunks, strict=True):
            assert t.to_markdown() in c.text
            assert c.table_rows is None


def test_storage_name_title_is_replaced_by_the_file_name():
    sha = "ab" * 32
    d = ParsedDocument(title=sha, file_type="csv", parser="pandas",
                       sections=[Section(heading=sha, heading_path=[sha], level=1)])  # fmt: skip
    assert d.replace_storage_title(f"ab/{sha}.csv", "salary_bands_2026.csv")
    assert d.title == "salary bands 2026"
    assert d.sections[0].heading_path == ["salary bands 2026"]
    assert not d.replace_storage_title(f"ab/{sha}.csv", "other.csv")  # already a real title
