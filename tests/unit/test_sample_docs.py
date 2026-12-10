"""Checks that the fictional Northwind sample documents are complete, readable and labelled."""

import csv
import re
from pathlib import Path

import pytest
import yaml
from docx import Document
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader

SAMPLES = Path(__file__).parents[2] / "sample_docs"
MANIFEST = yaml.safe_load((SAMPLES / "manifest.yaml").read_text())
DOCS = MANIFEST["documents"]
DEPARTMENTS = {"HR", "IT", "Finance", "General"}


def _text(path: Path) -> str:
    """Extract plain text from any sample file (no OCR for the image)."""
    match path.suffix:
        case ".pdf":
            return "\n".join(page.extract_text() for page in PdfReader(path).pages)
        case ".docx":
            d = Document(path)
            cells = [c.text for t in d.tables for r in t.rows for c in r.cells]
            return "\n".join([p.text for p in d.paragraphs] + cells)
        case ".pptx":
            p = Presentation(path)
            return "\n".join(
                sh.text_frame.text for s in p.slides for sh in s.shapes if sh.has_text_frame
            )
        case ".xlsx":
            wb = load_workbook(path, read_only=True)
            props = wb.properties  # company and department live in the file properties
            cells = (
                " ".join(str(v) for v in row if v is not None)
                for ws in wb.worksheets
                for row in ws.iter_rows(values_only=True)
            )
            return "\n".join([props.creator, props.subject, *cells])
        case ".csv" | ".html":
            return path.read_text(encoding="utf-8")
    raise ValueError(path)


def test_about_fifteen_documents_in_every_format():
    assert len(DOCS) == 15
    suffixes = {Path(d["file"]).suffix for d in DOCS}
    assert suffixes == {".pdf", ".docx", ".pptx", ".html", ".png", ".csv", ".xlsx"}
    assert sum(1 for d in DOCS if d["file"].endswith(".pdf")) >= 4


def test_manifest_matches_folder():
    on_disk = {p.name for p in SAMPLES.iterdir()} - {"README.md", "manifest.yaml"}
    assert on_disk == {d["file"] for d in DOCS}


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d["file"])
def test_each_document_has_department_and_roles(doc):
    assert doc["department"] in DEPARTMENTS
    assert doc["allowed_roles"]
    assert doc["title"] and doc["description"]


def test_every_department_is_used():
    assert {d["department"] for d in DOCS} == DEPARTMENTS


def test_salary_bands_are_restricted():
    roles = {d["file"]: d["allowed_roles"] for d in DOCS}
    assert roles["salary_bands_2026.csv"] == ["hr", "admin"]


@pytest.mark.parametrize(
    "doc", [d for d in DOCS if not d["file"].endswith(".png")], ids=lambda d: d["file"]
)
def test_documents_open_and_show_company_and_department(doc):
    text = _text(SAMPLES / doc["file"])
    assert len(text) > 200
    if not doc["file"].endswith(".csv"):  # the CSV is raw data with a department column
        assert "Northwind Demo Ltd" in text or "Northwind" in text
        assert doc["department"] in text


@pytest.mark.parametrize(
    ("file", "facts"),
    [
        ("hr_leave_policy.pdf", ["25 working days", "16 weeks", "31 March"]),
        ("travel_expenses_policy.docx", ["£180", "45p per mile", "30 days"]),
        ("it_security_training.pptx", ["14 characters", "security@northwind-demo.example"]),
        ("employee_handbook.html", ["Tuesday and Thursday", "3 months"]),
        ("salary_bands_2026.csv", ["Software Engineer II,52000,60000,68000"]),
        ("office_locations_contacts.xlsx", ["40 Quay Road", "Daniel Reyes"]),
        ("benefits_overview_2026.pdf", ["5% of salary"]),
        ("procurement_policy.pdf", ["Finance Director", "3 written quotes"]),
        ("q3_2026_budget_summary.pdf", ["+79,800", "+8.4%"]),
        ("it_hardware_standard.pdf", ["NW-Pro 16", "3 years"]),
        ("it_service_desk_sla.pdf", ["15 minutes", "4 hours"]),
        ("remote_access_vpn_guide.docx", ["vpn.northwind-demo.example"]),
        ("onboarding_checklist.docx", ["Within first 5 working days"]),
        ("company_holidays_2027.xlsx", ["2027-12-29", "Company closure"]),
    ],
)
def test_key_facts_used_by_readme_questions(file, facts):
    text = _text(SAMPLES / file)
    for fact in facts:
        assert fact in text, f"{fact!r} missing from {file}"


def test_xlsx_files_have_two_sheets_with_headers():
    for name in ("office_locations_contacts.xlsx", "company_holidays_2027.xlsx"):
        wb = load_workbook(SAMPLES / name, read_only=True)
        assert len(wb.worksheets) == 2
        for ws in wb.worksheets:
            header = next(ws.iter_rows(values_only=True))
            assert all(header)


def test_salary_csv_columns():
    with (SAMPLES / "salary_bands_2026.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 15
    for r in rows:
        assert int(r["min_gbp"]) <= int(r["midpoint_gbp"]) <= int(r["max_gbp"])


def test_scanned_notice_is_an_image_without_text_layer():
    with Image.open(SAMPLES / "notice_office_closure_scan.png") as img:
        assert img.format == "PNG"
        assert img.width >= 1000 and img.height >= 1000
        assert img.mode == "L"  # greyscale, like a scan


def test_readme_lists_20_answerable_and_5_unanswerable_questions():
    readme = (SAMPLES / "README.md").read_text()
    can, cannot = readme.split("## Questions the documents cannot answer")
    can = can.split("## Questions the documents can answer")[1]
    numbered = re.compile(r"^\d+\. ", re.MULTILINE)
    assert len(numbered.findall(can)) == 20
    assert len(numbered.findall(cannot)) == 5


def test_readme_answers_cite_real_files():
    readme = (SAMPLES / "README.md").read_text()
    questions = readme.split("## Questions the documents can answer")[1]
    cited = set(re.findall(r"`([a-z0-9_]+\.[a-z0-9]+)`", questions))
    files = {d["file"] for d in DOCS}
    assert cited == files  # every answer cites a real file, and every file is asked about
