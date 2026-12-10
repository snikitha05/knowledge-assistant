from app.core.config import Settings
from app.guardrails.pii import PiiMasker, mask_document
from app.ingestion.types import Block, ParsedDocument, Section, Table

S = Settings(_env_file=None)


def mask(text):
    return PiiMasker(S).mask(text)


def test_masks_high_risk_identifiers():
    text = (
        "Card 4111 1111 1111 1111. IBAN GB82 WEST 1234 5698 7654 32. "
        "NI number AB 12 34 56 C. NHS number 943 476 5919. SSN 536-22-1234. "
        "Passport number AB1234567."
    )
    masked, counts = mask(text)
    for raw in ("4111", "GB82", "AB 12 34 56 C", "943 476 5919", "536-22-1234", "AB1234567"):
        assert raw not in masked
    assert counts == {
        "CREDIT_CARD": 1,
        "IBAN_CODE": 1,
        "UK_NINO": 1,
        "UK_NHS": 1,
        "US_SSN": 1,
        "UK_PASSPORT": 1,
    }
    assert "<CREDIT_CARD>" in masked


def test_masks_personal_email_but_keeps_work_contacts():
    text = (
        "Email jane.doe@gmail.com or daniel.reyes@northwind-demo.example, "
        "office +44 20 7946 0100, ext. 4300."
    )
    masked, counts = mask(text)
    assert "jane.doe@gmail.com" not in masked
    assert "<PERSONAL_EMAIL>" in masked
    assert "daniel.reyes@northwind-demo.example" in masked
    assert "+44 20 7946 0100" in masked
    assert counts == {"PERSONAL_EMAIL": 1}


def test_ordinary_numbers_are_not_masked():
    text = "Grade G4 pays 52000 to 68000. Desks: 220. Ref HR-LV-001. Call 0800 555 0123."
    assert mask(text) == (text, {})


def test_phone_masking_can_be_switched_on():
    s = Settings(_env_file=None, pii_entities=["PHONE_NUMBER"])
    masked, counts = PiiMasker(s).mask("Mobile: +44 7911 123456")
    assert counts == {"PHONE_NUMBER": 1}
    assert "7911" not in masked


def test_mask_document_covers_text_and_table_cells():
    table = Table(headers=["Name", "Bank"], rows=[["Sam", "GB82 WEST 1234 5698 7654 32"]])
    doc = ParsedDocument(
        title="T",
        file_type="csv",
        parser="test",
        sections=[
            Section(
                blocks=[
                    Block(kind="text", text="Reach me at sam.lee@hotmail.com"),
                    Block(kind="table", text=table.to_markdown(), table=table),
                ]
            )
        ],
    )
    counts = mask_document(doc, S)
    assert counts == {"PERSONAL_EMAIL": 1, "IBAN_CODE": 1}
    assert doc.tables[0].rows[0][1] == "<IBAN_CODE>"
    assert "GB82" not in doc.sections[0].blocks[1].text
