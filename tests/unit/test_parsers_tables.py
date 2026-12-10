"""Every sample format parses, and tables survive as real tables (headers + rows intact).

Uses the real parsers (Docling, pandas) on the files in sample_docs/.
The OCR test needs Tesseract, which lives in the worker image: `make test-worker` runs it there.
"""

import shutil
from pathlib import Path

import pytest
import yaml

from app.ingestion.cleaner import clean_document
from app.ingestion.parsers import file_type_for, parse_file
from app.ingestion.pipeline import process_file
from app.ingestion.types import ParsedDocument

SAMPLES = Path(__file__).parents[2] / "sample_docs"
MANIFEST = yaml.safe_load((SAMPLES / "manifest.yaml").read_text())["documents"]
NON_OCR = [d["file"] for d in MANIFEST if not d["file"].endswith(".png")]
HAS_TESSERACT = shutil.which("tesseract") is not None


@pytest.fixture(scope="module")
def parsed() -> dict[str, ParsedDocument]:
    out = {}
    for name in NON_OCR:
        path = SAMPLES / name
        doc = parse_file(path, file_type_for(name))
        clean_document(doc)
        out[name] = doc
    return out


def _table_with(doc: ParsedDocument, header: str):
    for t in doc.tables:
        if header in t.headers:
            return t
    raise AssertionError(f"no table with header {header!r}; got {[t.headers for t in doc.tables]}")


def _row(table, first_cell: str) -> dict[str, str]:
    for row in table.rows:
        if row and row[0] == first_cell:
            return dict(zip(table.headers, row, strict=False))
    raise AssertionError(f"no row starting {first_cell!r}")


@pytest.mark.parametrize("name", NON_OCR)
def test_every_format_parses_with_text(parsed, name):
    doc = parsed[name]
    assert doc.title
    assert len(doc.plain_text()) > 200
    assert doc.sections


def test_pdf_table_survives(parsed):
    t = _table_with(parsed["hr_leave_policy.pdf"], "Leave type")
    assert t.headers == ["Leave type", "Entitlement", "Pay", "Notes"]
    assert len(t.rows) == 8
    row = _row(t, "Parental leave (primary carer)")
    assert row["Entitlement"] == "16 weeks"
    assert row["Pay"] == "Full pay"
    assert t.page == 1


def test_pdf_budget_numbers_stay_in_their_columns(parsed):
    doc = parsed["q3_2026_budget_summary.pdf"]
    t = doc.tables[0]
    it_row = next(r for r in t.rows if r and r[0].startswith("IT"))
    assert any("79,800" in c for c in it_row)


def test_word_tables_survive(parsed):
    doc = parsed["onboarding_checklist.docx"]
    assert len(doc.tables) == 2
    for t in doc.tables:
        assert t.headers == ["Task", "Owner", "When"]
        assert all(len(r) == 3 for r in t.rows)


def test_html_table_survives(parsed):
    t = _table_with(parsed["employee_handbook.html"], "Notice period")
    assert t.headers == ["Situation", "Notice period"]
    assert any("3 months" in " ".join(r) for r in t.rows)


def test_excel_sheets_become_tables_with_headers(parsed):
    doc = parsed["office_locations_contacts.xlsx"]
    assert [s.heading for s in doc.sections] == ["Offices", "Key Contacts"]
    contacts = _table_with(doc, "Email")
    assert contacts.headers[:4] == ["Role", "Name", "Department", "Email"]
    row = _row(contacts, "Head of IT")
    assert row["Name"] == "Daniel Reyes"
    assert row["Email"] == "daniel.reyes@northwind-demo.example"
    offices = _table_with(doc, "Main phone")
    assert _row(offices, "Dublin")["Desks"] == "60"  # numbers are not turned into "60.0"


def test_excel_dates_are_readable(parsed):
    t = _table_with(parsed["company_holidays_2027.xlsx"], "Applies to")
    assert [r[0] for r in t.rows] == ["2027-12-29", "2027-12-30", "2027-12-31"]


def test_csv_headers_and_values_kept_exactly(parsed):
    t = parsed["salary_bands_2026.csv"].tables[0]
    assert t.headers[:6] == [
        "grade",
        "job_family",
        "example_title",
        "min_gbp",
        "midpoint_gbp",
        "max_gbp",
    ]
    g4 = next(r for r in t.rows if r[0] == "G4" and r[2] == "Software Engineer II")
    assert g4[3:6] == ["52000", "60000", "68000"]


def test_tables_are_blocks_not_prose(parsed):
    for name, doc in parsed.items():
        for section in doc.sections:
            for block in section.blocks:
                if block.kind == "table":
                    assert block.table is not None, name
                    assert block.text.startswith(("|", block.table.caption or "|")), name


def test_markdown_shows_tables(parsed):
    md = parsed["hr_leave_policy.pdf"].to_markdown()
    assert "| Leave type | Entitlement | Pay | Notes |" in md
    assert "| Parental leave (primary carer) | 16 weeks | Full pay |" in md


def test_pdf_heading_paths_follow_numbering(parsed):
    paths = [" > ".join(s.heading_path) for s in parsed["hr_leave_policy.pdf"].sections]
    assert "3. Annual leave > 3.1 Carrying over unused leave" in paths


def test_slide_footer_removed_and_slides_are_sections(parsed):
    doc = parsed["it_security_training.pptx"]
    text = doc.plain_text()
    assert "Northwind Demo Ltd | IT | Fictional document for testing only" not in text
    assert "Passwords" in [s.heading for s in doc.sections]
    assert "At least 14 characters" in text


def test_web_page_inline_text_is_joined(parsed):
    text = parsed["employee_handbook.html"].plain_text()
    assert "Tuesday and Thursday are anchor days" in text


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract is in the worker image (make test-worker)")
def test_scanned_image_is_ocrd():
    result = process_file(SAMPLES / "notice_office_closure_scan.png", "image")
    text = result.document.plain_text()
    assert "MANCHESTER OFFICE CLOSURE" in text.upper()
    assert "15 January 2027" in text
    assert "18 January 2027" in text
    assert "lifts" in text
