"""Build the fictional "Northwind Demo Ltd" documents in sample_docs/.

Run with `make sample-docs`. Every file is generated from the content in this script, so the
set can be rebuilt or extended. All people, addresses, phone numbers and figures are made up.
"""

from __future__ import annotations

import csv
import random
from datetime import datetime
from pathlib import Path

import yaml
from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pptx import Presentation
from pptx.util import Inches
from pptx.util import Pt as PptPt
from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

rl_config.invariant = 1  # identical PDF bytes on every run

OUT = Path(__file__).resolve().parents[1] / "sample_docs"
COMPANY = "Northwind Demo Ltd"
DISCLAIMER = "Fictional document for testing only"
FIXED_DATE = datetime(2026, 12, 11, 9, 0, 0)

# Each document: file name, title, department, who may read it, short description.
DOCS: list[dict] = [
    dict(
        file="hr_leave_policy.pdf",
        title="Leave Policy",
        department="HR",
        allowed_roles=["all"],
        description="Annual, sick, parental, bereavement and other leave.",
    ),
    dict(
        file="travel_expenses_policy.docx",
        title="Travel and Expenses Policy",
        department="Finance",
        allowed_roles=["all"],
        description="Flights, hotel caps, meal allowances, mileage and how to claim.",
    ),
    dict(
        file="it_security_training.pptx",
        title="IT Security Awareness Training 2026",
        department="IT",
        allowed_roles=["all"],
        description="Passwords, MFA, phishing, lost devices and safe working.",
    ),
    dict(
        file="employee_handbook.html",
        title="Employee Handbook",
        department="General",
        allowed_roles=["all"],
        description="Working hours, hybrid working, conduct, probation, pay and notice.",
    ),
    dict(
        file="notice_office_closure_scan.png",
        title="Notice: Manchester Office Closure",
        department="General",
        allowed_roles=["all"],
        description="Scanned notice about the January 2027 Manchester closure (needs OCR).",
    ),
    dict(
        file="salary_bands_2026.csv",
        title="Salary Bands 2026",
        department="HR",
        allowed_roles=["hr", "admin"],
        description="Pay ranges and bonus targets by grade and job family. Restricted.",
    ),
    dict(
        file="office_locations_contacts.xlsx",
        title="Office Locations and Key Contacts",
        department="General",
        allowed_roles=["all"],
        description="Office addresses, phones, capacity, opening hours and key contacts.",
    ),
    dict(
        file="benefits_overview_2026.pdf",
        title="Benefits Overview 2026",
        department="HR",
        allowed_roles=["all"],
        description="Health plans, pension matching, life assurance and allowances.",
    ),
    dict(
        file="procurement_policy.pdf",
        title="Procurement Policy",
        department="Finance",
        allowed_roles=["all"],
        description="Purchase approval limits, quotes and suppliers.",
    ),
    dict(
        file="q3_2026_budget_summary.pdf",
        title="Q3 2026 Budget Summary",
        department="Finance",
        allowed_roles=["all"],
        description="Budget versus actual spend by department for July to September 2026.",
    ),
    dict(
        file="it_hardware_standard.pdf",
        title="IT Hardware Standard",
        department="IT",
        allowed_roles=["all"],
        description="Standard laptops by role and replacement cycles.",
    ),
    dict(
        file="it_service_desk_sla.pdf",
        title="IT Service Desk Service Levels",
        department="IT",
        allowed_roles=["all"],
        description="Incident priorities, response and resolution times, how to get help.",
    ),
    dict(
        file="onboarding_checklist.docx",
        title="New Starter Onboarding Checklist",
        department="HR",
        allowed_roles=["all"],
        description="What happens before day one, in week one and in the first months.",
    ),
    dict(
        file="remote_access_vpn_guide.docx",
        title="Remote Access (VPN) Guide",
        department="IT",
        allowed_roles=["all"],
        description="How to set up and troubleshoot the NorthConnect VPN.",
    ),
    dict(
        file="company_holidays_2027.xlsx",
        title="Company Holidays 2027",
        department="General",
        allowed_roles=["all"],
        description="Public holidays per office country and company closure days in 2027.",
    ),
]
DOC = {d["file"]: d for d in DOCS}


# --------------------------------------------------------------------------- PDF
def _pdf(file: str, doc_ref: str, blocks: list[tuple]) -> None:
    """Blocks: ("h1"|"h2"|"p", text), ("bullets", [text]), ("table", rows, col_widths_cm)."""
    meta = DOC[file]
    styles = getSampleStyleSheet()
    story = [
        Paragraph(f"{COMPANY}: {meta['title']}", styles["Title"]),
        Paragraph(
            f"Department: {meta['department']} &nbsp;|&nbsp; Reference: {doc_ref} "
            f"&nbsp;|&nbsp; {DISCLAIMER}",
            styles["Italic"],
        ),
        Spacer(1, 0.4 * cm),
    ]
    for block in blocks:
        kind = block[0]
        if kind in ("h1", "h2"):
            story.append(Paragraph(block[1], styles["Heading1" if kind == "h1" else "Heading2"]))
        elif kind == "p":
            story.append(Paragraph(block[1], styles["BodyText"]))
        elif kind == "bullets":
            story.append(
                ListFlowable(
                    [ListItem(Paragraph(t, styles["BodyText"])) for t in block[1]],
                    bulletType="bullet",
                )
            )
        elif kind == "table":
            rows, widths = block[1], [w * cm for w in block[2]]
            cell = styles["BodyText"]
            header = cell.clone("TableHeader", textColor=colors.white)
            data = [[Paragraph(f"<b>{c}</b>", header) for c in rows[0]]]
            data += [[Paragraph(str(c), cell) for c in r] for r in rows[1:]]
            table = Table(data, colWidths=widths, repeatRows=1)
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(table)
        story.append(Spacer(1, 0.25 * cm))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(
            2 * cm, 1.2 * cm, f"{COMPANY} | {meta['department']} | {doc_ref} | {DISCLAIMER}"
        )
        canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Page {doc.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(
        str(OUT / file),
        pagesize=A4,
        title=meta["title"],
        author=f"{COMPANY} {meta['department']}",
        subject=f"Department: {meta['department']}",
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
    )
    pdf.build(story, onFirstPage=footer, onLaterPages=footer)


def make_leave_policy() -> None:
    _pdf(
        "hr_leave_policy.pdf",
        "HR-LV-001 v3.2, effective 1 January 2026",
        [
            ("h1", "1. Purpose and scope"),
            (
                "p",
                "This policy explains the types of leave available to employees of Northwind Demo "
                "Ltd in all offices (London, Manchester, Dublin and Berlin). Part-time employees "
                "receive leave pro rata to their contracted hours. Where local law gives more "
                "generous rights, local law applies.",
            ),
            ("h1", "2. Leave entitlements at a glance"),
            (
                "table",
                [
                    ["Leave type", "Entitlement", "Pay", "Notes"],
                    [
                        "Annual leave",
                        "25 working days per year, plus public holidays",
                        "Full pay",
                        "Rises by 1 day for every 2 full years of service, up to 30 days",
                    ],
                    [
                        "Sick leave",
                        "10 working days per rolling 12 months",
                        "Full pay",
                        "Then statutory sick pay. Self-certify up to 3 days",
                    ],
                    [
                        "Parental leave (primary carer)",
                        "16 weeks",
                        "Full pay",
                        "A further 36 weeks may be taken at statutory pay",
                    ],
                    [
                        "Parental leave (secondary carer)",
                        "4 weeks",
                        "Full pay",
                        "Must be taken within 12 months of the birth or adoption",
                    ],
                    [
                        "Bereavement leave",
                        "5 working days (immediate family); 2 days (others)",
                        "Full pay",
                        "Immediate family: partner, child, parent, sibling",
                    ],
                    [
                        "Jury service",
                        "As required by the court",
                        "Full pay",
                        "Show the court summons",
                    ],
                    [
                        "Volunteering leave",
                        "2 working days per year",
                        "Full pay",
                        "For registered charities, agreed with your manager",
                    ],
                    [
                        "Sabbatical",
                        "Up to 3 months",
                        "Unpaid",
                        "After 5 years of continuous service",
                    ],
                ],
                [3.6, 4.4, 2.0, 7.0],
            ),
            ("h1", "3. Annual leave"),
            ("h2", "3.1 Carrying over unused leave"),
            (
                "p",
                "You may carry over up to <b>5 days</b> of unused annual leave into the next "
                "year. Carried-over days must be used by <b>31 March</b>, after which they are "
                "lost. Leave cannot be exchanged for pay, except on leaving the company.",
            ),
            ("h2", "3.2 Company closure days"),
            (
                "p",
                "The company closes between Christmas and New Year. These closure days are extra "
                "paid days and are <b>not</b> deducted from your annual leave. See the Company "
                "Holidays calendar for the exact dates.",
            ),
            ("h1", "4. Sick leave"),
            (
                "p",
                "Tell your manager before 10:00 on the first day of absence. You can self-certify "
                "for up to 3 consecutive days. From the <b>4th day</b> of absence you must provide "
                "a doctor's note (fit note). A return-to-work conversation takes place after every "
                "absence.",
            ),
            ("h1", "5. Parental leave"),
            (
                "p",
                "Primary carers receive 16 weeks at full pay and secondary carers 4 weeks at full "
                "pay, regardless of gender or how the family was formed (birth, adoption or "
                "surrogacy). Employees need 26 weeks of service by the 15th week before the due "
                "date to qualify for the enhanced pay. Tell HR at least 15 weeks before the "
                "expected week of childbirth or placement.",
            ),
            ("h1", "6. How to request leave"),
            (
                "bullets",
                [
                    "Request all leave in PeopleHub, the HR portal.",
                    "Give at least 2 weeks' notice for annual leave of more than 3 days.",
                    "Your manager approves or declines within 5 working days.",
                    "No more than 10 consecutive working days without Head of Department approval.",
                ],
            ),
            ("p", "Questions: contact HR at hr@northwind-demo.example or extension 2100."),
        ],
    )


def make_benefits() -> None:
    _pdf(
        "benefits_overview_2026.pdf",
        "HR-BEN-2026",
        [
            ("h1", "Health insurance"),
            (
                "p",
                "All permanent employees can join the private health plan from their first day. "
                "Choose one of three tiers. The company pays the full cost of the Core tier.",
            ),
            (
                "table",
                [
                    ["Tier", "Who is covered", "Employee cost per month", "Dental", "Optical"],
                    ["Core", "Employee only", "£0", "No", "Eye test only"],
                    ["Plus", "Employee and partner", "£22", "Yes", "Yes, up to £150 per year"],
                    [
                        "Family",
                        "Employee, partner and children",
                        "£48",
                        "Yes",
                        "Yes, up to £150 per year",
                    ],
                ],
                [2.2, 4.6, 3.6, 2.0, 4.6],
            ),
            (
                "p",
                "You can change tier once a year in November, or within 30 days of a life event "
                "(marriage, birth, adoption).",
            ),
            ("h1", "Pension"),
            (
                "p",
                "Employees are enrolled automatically. The minimum employee contribution is 3% of "
                "salary. The company matches your contribution up to <b>5% of salary</b>. For "
                "example, if you pay 4% the company pays 4%; if you pay 7% the company pays 5%.",
            ),
            ("h1", "Other benefits"),
            (
                "table",
                [
                    ["Benefit", "Value", "How to claim"],
                    ["Life assurance", "4 times annual salary", "Automatic"],
                    [
                        "Wellbeing allowance",
                        "£300 per year (gym, classes, apps)",
                        "Expense claim in SpendWise",
                    ],
                    [
                        "Cycle to work",
                        "Bike and kit up to £1,500, paid from salary over 12 months",
                        "Apply in PeopleHub",
                    ],
                    [
                        "Eye test for screen users",
                        "Up to £25 per test, every 2 years",
                        "Expense claim in SpendWise",
                    ],
                    [
                        "Employee Assistance Programme",
                        "Free, confidential 24/7 helpline and 6 counselling sessions per year",
                        "Call 0800 555 0123",
                    ],
                    ["Learning budget", "£1,000 per employee per year", "Agree with your manager"],
                ],
                [4.5, 7.0, 5.5],
            ),
        ],
    )


def make_procurement() -> None:
    _pdf(
        "procurement_policy.pdf",
        "FIN-PR-004 v2.0",
        [
            ("h1", "1. Why this policy exists"),
            (
                "p",
                "To make sure Northwind Demo Ltd gets good value, treats suppliers fairly and "
                "can show who approved every purchase.",
            ),
            ("h1", "2. Approval limits"),
            (
                "p",
                "The value is the total contract value excluding VAT, over the whole contract "
                "term. Splitting a purchase to stay under a limit is a disciplinary matter.",
            ),
            (
                "table",
                [
                    ["Total value (excl. VAT)", "Who approves", "Quotes needed"],
                    ["Up to £1,000", "Line manager", "None"],
                    ["£1,000.01 to £10,000", "Head of Department", "1 written quote"],
                    ["£10,000.01 to £50,000", "Finance Director", "3 written quotes"],
                    [
                        "Over £50,000",
                        "Chief Financial Officer (CFO)",
                        "Formal tender run by Finance",
                    ],
                ],
                [5.0, 6.0, 6.0],
            ),
            ("h1", "3. Purchase orders"),
            (
                "bullets",
                [
                    "A purchase order (PO) must be raised in SpendWise <b>before</b> "
                    "ordering anything "
                    "over £500.",
                    "Invoices without a PO number are returned to the supplier.",
                    "Standard payment terms are 30 days from the invoice date.",
                ],
            ),
            ("h1", "4. Preferred suppliers"),
            (
                "table",
                [
                    ["Category", "Preferred supplier", "Contact"],
                    ["Office supplies", "Paperleaf Supplies", "orders@paperleaf.example"],
                    ["IT hardware", "Brightbyte Systems", "sales@brightbyte.example"],
                    ["Travel booking", "Compass Travel Desk", "book@compasstravel.example"],
                    ["Catering", "Greenfork Catering", "events@greenfork.example"],
                ],
                [4.0, 5.5, 7.5],
            ),
            ("p", "Using a non-preferred supplier for these categories needs Finance approval."),
            ("h1", "5. Conflicts of interest"),
            (
                "p",
                "Anyone involved in choosing a supplier must declare any personal or family link "
                "to that supplier to procurement@northwind-demo.example before the decision.",
            ),
        ],
    )


def make_budget() -> None:
    rows = [
        ("HR", 420_000, 431_000, "Recruitment fees for 6 engineering hires"),
        ("IT", 950_000, 1_029_800, "Laptop refresh brought forward from Q4"),
        ("Finance", 380_000, 371_500, "Audit fees lower than expected"),
        ("Sales", 1_200_000, 1_236_000, "Trade show in Berlin"),
        ("Marketing", 610_000, 588_000, "Campaign moved to Q4"),
        ("Operations", 740_000, 752_600, "Energy costs at Manchester office"),
    ]
    table = [
        ["Department", "Budget (£)", "Actual (£)", "Variance (£)", "Variance %", "Main reason"]
    ]
    tb = ta = 0
    for dept, budget, actual, reason in rows:
        tb, ta = tb + budget, ta + actual
        var = actual - budget
        table.append(
            [dept, f"{budget:,}", f"{actual:,}", f"{var:+,}", f"{var / budget * 100:+.1f}%", reason]
        )
    table.append(
        ["Total", f"{tb:,}", f"{ta:,}", f"{ta - tb:+,}", f"{(ta - tb) / tb * 100:+.1f}%", ""]
    )
    _pdf(
        "q3_2026_budget_summary.pdf",
        "FIN-BUD-Q3-2026",
        [
            ("h1", "Summary"),
            (
                "p",
                "This report compares budgeted and actual operating spend for the third quarter "
                "of 2026 (1 July to 30 September 2026). A positive variance means the department "
                "spent more than its budget.",
            ),
            ("table", table, [2.4, 2.4, 2.4, 2.3, 2.0, 5.5]),
            ("h1", "Comments"),
            (
                "bullets",
                [
                    "IT had the largest overspend (+£79,800, +8.4%) because the laptop "
                    "refresh planned "
                    "for Q4 was brought forward. The full-year IT budget is unchanged.",
                    "Marketing underspent by £22,000 because the autumn campaign moved to Q4.",
                    f"Overall spend was £{ta - tb:,} ({(ta - tb) / tb * 100:.1f}%) above budget.",
                ],
            ),
            ("p", "Prepared by Finance. Questions: finance@northwind-demo.example."),
        ],
    )


def make_hardware() -> None:
    _pdf(
        "it_hardware_standard.pdf",
        "IT-HW-002 v1.4",
        [
            ("h1", "Standard laptops by role"),
            (
                "table",
                [
                    ["Role profile", "Laptop model", "Memory", "Storage", "Replacement cycle"],
                    ["Standard (most staff)", "NW-Lite 14", "16 GB", "512 GB", "4 years"],
                    ["Developer / data", "NW-Pro 16", "32 GB", "1 TB", "3 years"],
                    [
                        "Designer",
                        "NW-Pro 16 with colour-calibrated screen",
                        "32 GB",
                        "1 TB",
                        "3 years",
                    ],
                    ["Field sales", "NW-Air 13 with 5G", "16 GB", "512 GB", "4 years"],
                ],
                [3.8, 5.2, 2.0, 2.0, 4.0],
            ),
            ("h1", "Accessories"),
            (
                "bullets",
                [
                    "Every desk has one 27-inch monitor, a keyboard and a mouse.",
                    "Home workers may request one monitor and a headset for home use.",
                    "Company mobile phones are issued only to sales staff and on-call engineers.",
                ],
            ),
            ("h1", "Requests and returns"),
            (
                "p",
                "Request hardware through the IT Service Desk portal. Standard items are "
                "delivered within 5 working days. Leavers return all equipment on their last day.",
            ),
            ("h1", "Personal devices"),
            (
                "p",
                "Personal phones may be used for company email and chat only after enrolment in "
                "device management (MDM). Personal laptops must not be used for company work.",
            ),
        ],
    )


def make_sla() -> None:
    _pdf(
        "it_service_desk_sla.pdf",
        "IT-SLA-001 v2.1",
        [
            ("h1", "How to contact the IT Service Desk"),
            (
                "bullets",
                [
                    "Portal: helpdesk.northwind-demo.example (best for non-urgent requests)",
                    "Phone: extension 4357 (H-E-L-P), or +44 20 7946 0435 from outside",
                    "Email: servicedesk@northwind-demo.example",
                    "Opening hours: Monday to Friday, 08:00 to 18:00 UK time",
                    "Priority 1 outside opening hours: on-call line +44 20 7946 0999",
                ],
            ),
            ("h1", "Priorities and target times"),
            (
                "table",
                [
                    ["Priority", "Meaning", "Example", "First response", "Resolution target"],
                    [
                        "P1 Critical",
                        "Many people cannot work",
                        "Email down for an office",
                        "15 minutes",
                        "4 hours (24/7)",
                    ],
                    [
                        "P2 High",
                        "One team or key system badly affected",
                        "Finance system very slow",
                        "1 hour",
                        "8 business hours",
                    ],
                    [
                        "P3 Normal",
                        "One person affected, workaround exists",
                        "Printer not working",
                        "4 business hours",
                        "3 business days",
                    ],
                    [
                        "P4 Request",
                        "Something new is needed",
                        "New software or access",
                        "1 business day",
                        "10 business days",
                    ],
                ],
                [2.4, 4.0, 4.0, 2.8, 3.8],
            ),
            ("h1", "Escalation"),
            (
                "p",
                "If a target is missed, the ticket is escalated automatically to the IT Service "
                "Manager. You can also ask for escalation by replying 'escalate' to the ticket.",
            ),
        ],
    )


# --------------------------------------------------------------------------- DOCX
def _docx(file: str, doc_ref: str, blocks: list[tuple]) -> None:
    meta = DOC[file]
    d = Document()
    d.core_properties.title = meta["title"]
    d.core_properties.author = f"{COMPANY} {meta['department']}"
    d.core_properties.subject = f"Department: {meta['department']}"
    d.core_properties.created = FIXED_DATE
    d.core_properties.modified = FIXED_DATE
    d.core_properties.last_modified_by = COMPANY
    d.core_properties.revision = 1
    header = d.sections[0].header.paragraphs[0]
    header.text = f"{COMPANY} | {meta['department']} | {doc_ref} | {DISCLAIMER}"
    header.runs[0].font.size = Pt(8)
    d.add_heading(meta["title"], level=0)
    d.add_paragraph(
        f"{COMPANY}. Department: {meta['department']}. Reference: {doc_ref}. {DISCLAIMER}."
    )
    for block in blocks:
        kind = block[0]
        if kind == "h1":
            d.add_heading(block[1], level=1)
        elif kind == "h2":
            d.add_heading(block[1], level=2)
        elif kind == "p":
            d.add_paragraph(block[1])
        elif kind == "bullets":
            for t in block[1]:
                d.add_paragraph(t, style="List Bullet")
        elif kind == "numbers":
            for t in block[1]:
                d.add_paragraph(t, style="List Number")
        elif kind == "table":
            rows = block[1]
            t = d.add_table(rows=len(rows), cols=len(rows[0]))
            t.style = "Table Grid"
            for i, row in enumerate(rows):
                for j, value in enumerate(row):
                    t.cell(i, j).text = str(value)
            d.add_paragraph()
    d.save(OUT / file)


def make_travel_policy() -> None:
    _docx(
        "travel_expenses_policy.docx",
        "FIN-TE-002 v4.1, effective 1 April 2026",
        [
            ("h1", "1. Before you travel"),
            (
                "p",
                "All business travel must be approved by your line manager before booking. "
                "Book flights, trains and hotels through Compass Travel Desk so that costs are "
                "tracked and travellers can be located in an emergency.",
            ),
            ("h1", "2. Flights and trains"),
            (
                "bullets",
                [
                    "Economy class is the standard for all flights.",
                    "Business class is allowed only for flights longer than 6 hours, with Director "
                    "approval.",
                    "Standard class rail travel; first class only if it is cheaper than standard.",
                ],
            ),
            ("h1", "3. Hotels"),
            ("p", "The maximum hotel cost per night, including taxes and excluding breakfast, is:"),
            (
                "table",
                [
                    ["City", "Hotel cap per night", "Daily meal allowance (per diem)"],
                    ["London", "£180", "£50"],
                    ["Manchester", "£120", "£40"],
                    ["Other UK cities", "£130", "£40"],
                    ["Dublin", "€170", "€55"],
                    ["Berlin", "€150", "€50"],
                    ["Anywhere else", "£150 or local equivalent", "£45 or local equivalent"],
                ],
            ),
            ("h1", "4. Meals and entertainment"),
            (
                "bullets",
                [
                    "The daily meal allowance covers breakfast, lunch and dinner while travelling.",
                    "Alcohol is not reimbursed, except as part of approved client entertainment.",
                    "Client entertainment is limited to £75 per person and must be approved in "
                    "advance by your Head of Department.",
                ],
            ),
            ("h1", "5. Using your own car"),
            (
                "p",
                "Business mileage in a private car is paid at 45p per mile for the first 10,000 "
                "miles in a tax year and 25p per mile after that. Commuting to your normal "
                "office is not business mileage.",
            ),
            ("h1", "6. Making a claim"),
            (
                "numbers",
                [
                    "Submit your claim in SpendWise within 30 days of the expense.",
                    "Attach a receipt for every item over £10.",
                    "Your manager approves the claim; Finance pays approved claims in the next "
                    "monthly payroll.",
                ],
            ),
            (
                "p",
                "Claims submitted more than 90 days late will not be paid. Questions: "
                "expenses@northwind-demo.example.",
            ),
        ],
    )


def make_onboarding() -> None:
    _docx(
        "onboarding_checklist.docx",
        "HR-ON-003",
        [
            (
                "p",
                "Use this checklist for every new starter. The hiring manager owns the checklist "
                "and HR checks it at the end of the first month.",
            ),
            ("h1", "Before day one"),
            (
                "table",
                [
                    ["Task", "Owner", "When"],
                    [
                        "Send contract and collect right-to-work documents",
                        "HR",
                        "On offer acceptance",
                    ],
                    ["Order laptop and accounts", "IT", "10 working days before start"],
                    ["Prepare desk and building pass", "Facilities", "3 working days before start"],
                    ["Choose an onboarding buddy", "Hiring manager", "1 week before start"],
                ],
            ),
            ("h1", "Week one"),
            (
                "table",
                [
                    ["Task", "Owner", "When"],
                    ["Welcome meeting and office tour", "Hiring manager", "Day 1, 09:30"],
                    ["Collect laptop and set up MFA", "IT", "Day 1"],
                    [
                        "Complete IT security awareness training",
                        "New starter",
                        "Within first 5 working days",
                    ],
                    [
                        "Read the Employee Handbook and Leave Policy",
                        "New starter",
                        "Within first week",
                    ],
                    ["Lunch with onboarding buddy", "Buddy", "Week 1"],
                ],
            ),
            ("h1", "First months"),
            (
                "bullets",
                [
                    "Agree objectives for probation with your manager in the first 30 days.",
                    "Probation review meetings at 3 months and at 6 months.",
                    "Probation lasts 6 months and may be extended once by up to 3 months.",
                ],
            ),
        ],
    )


def make_vpn_guide() -> None:
    _docx(
        "remote_access_vpn_guide.docx",
        "IT-VPN-005 v1.2",
        [
            ("h1", "When you need the VPN"),
            (
                "p",
                "Use the NorthConnect VPN whenever you work outside a Northwind office and need "
                "the finance system, PeopleHub (HR portal) or shared drives. Email and chat work "
                "without the VPN.",
            ),
            ("h1", "Setting up NorthConnect"),
            (
                "numbers",
                [
                    "Open Company Portal on your laptop and install NorthConnect VPN.",
                    "Open NorthConnect and enter the server address vpn.northwind-demo.example.",
                    "Sign in with your normal Northwind username and password.",
                    "Approve the push notification in the authenticator app (MFA).",
                    "Wait for the status to show Connected (a green shield).",
                ],
            ),
            ("h1", "Rules"),
            (
                "bullets",
                [
                    "Connections are disconnected automatically after 12 hours.",
                    "Split tunnelling is disabled: all traffic goes through the VPN "
                    "while connected.",
                    "Do not use the VPN on shared or public computers.",
                ],
            ),
            ("h1", "Troubleshooting"),
            (
                "table",
                [
                    ["Problem or error", "What to do"],
                    [
                        "Error 809: cannot reach server",
                        "Check your internet connection; hotel or guest Wi-Fi may block VPNs, "
                        "try a phone "
                        "hotspot.",
                    ],
                    [
                        "No MFA push arrives",
                        "Open the authenticator app and pull down to refresh; check "
                        "the phone's time is set automatically.",
                    ],
                    [
                        "Connected but shared drives missing",
                        "Disconnect, wait 30 seconds and reconnect.",
                    ],
                    ["Account locked", "Call the IT Service Desk on extension 4357."],
                ],
            ),
        ],
    )


# --------------------------------------------------------------------------- PPTX
def make_security_deck() -> None:
    meta = DOC["it_security_training.pptx"]
    p = Presentation()
    p.core_properties.title = meta["title"]
    p.core_properties.author = f"{COMPANY} IT"
    p.core_properties.subject = "Department: IT"
    p.core_properties.created = FIXED_DATE
    p.core_properties.modified = FIXED_DATE
    p.core_properties.last_modified_by = COMPANY
    p.core_properties.revision = 1

    title = p.slides.add_slide(p.slide_layouts[0])
    title.shapes.title.text = meta["title"]
    title.placeholders[1].text = f"{COMPANY} | Department: IT | {DISCLAIMER}"

    slides = [
        (
            "Why security matters",
            [
                "Most breaches start with a person, not a computer",
                "Training is mandatory for all staff every year, completed by 31 March",
                "New starters complete it within their first 5 working days",
            ],
            "Explain that one click on a phishing link can expose customer data.",
        ),
        (
            "Passwords",
            [
                "At least 14 characters: use a passphrase of 3 or 4 random words",
                "Never reuse your Northwind password anywhere else",
                "Store passwords in NorthPass, the company password manager",
                "Passwords no longer expire, but change it at once if you think it is known",
            ],
            "Example passphrase style: 'tulip-kettle-orbit-seven' (do not use this one).",
        ),
        (
            "Multi-factor authentication (MFA)",
            [
                "MFA is required on every company system",
                "Approve only push notifications that you started yourself",
                "Unexpected MFA prompt? Deny it and call the Service Desk",
            ],
            "MFA fatigue attacks send many prompts hoping someone taps Approve.",
        ),
        (
            "Spotting phishing",
            [
                "Urgent tone, unexpected attachments, odd sender addresses",
                "Hover over links before clicking",
                "Report it with the Report Phish button in Outlook",
                "Or forward it to security@northwind-demo.example",
            ],
            "Reporting a phish quickly protects colleagues who received the same email.",
        ),
        (
            "Lost or stolen device",
            [
                "Report it to the IT Service Desk within 1 hour (extension 4357)",
                "IT will lock and wipe the device remotely",
                "Also report theft to the police and get a crime reference number",
            ],
            "Laptops are encrypted, but fast reporting still matters.",
        ),
        (
            "Working safely",
            [
                "Lock your screen when you leave your desk (Windows key + L)",
                "Screens lock automatically after 5 minutes",
                "USB memory sticks are blocked, except encrypted company-issued ones",
                "Use the NorthConnect VPN outside the office",
            ],
            None,
        ),
        (
            "Questions?",
            [
                "IT Service Desk: extension 4357",
                "Security team: security@northwind-demo.example",
                "Information Security Policy: IT-SEC-001 on the intranet",
            ],
            None,
        ),
    ]
    for heading, bullets, notes in slides:
        s = p.slides.add_slide(p.slide_layouts[1])
        s.shapes.title.text = heading
        body = s.placeholders[1].text_frame
        body.text = bullets[0]
        for b in bullets[1:]:
            body.add_paragraph().text = b
        for para in body.paragraphs:
            for run in para.runs:
                run.font.size = PptPt(22)
        foot = s.shapes.add_textbox(Inches(0.3), Inches(7.0), Inches(9), Inches(0.4))
        foot.text_frame.text = f"{COMPANY} | IT | {DISCLAIMER}"
        foot.text_frame.paragraphs[0].runs[0].font.size = PptPt(10)
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    p.save(OUT / "it_security_training.pptx")


# --------------------------------------------------------------------------- HTML
HANDBOOK_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Employee Handbook | Northwind Demo Ltd</title>
<meta name="department" content="General">
<meta name="description" content="Fictional document for testing only">
<style>
 body { font-family: Georgia, serif; max-width: 52rem; margin: 2rem auto; line-height: 1.5; }
 nav { background: #eef2f7; padding: .5rem 1rem; }
 table { border-collapse: collapse; } td, th { border: 1px solid #999; padding: .3rem .6rem; }
 footer { font-size: .8rem; color: #555; border-top: 1px solid #ccc; margin-top: 2rem; }
</style>
</head>
<body>
<header>
  <p>Northwind Demo Ltd intranet &raquo; General &raquo; Employee Handbook</p>
  <h1>Employee Handbook</h1>
  <p><em>Department: General. Version 5, updated 1 September 2026. Fictional document for
  testing only.</em></p>
</header>
<nav>
  <a href="#welcome">Welcome</a> | <a href="#hours">Working hours</a> |
  <a href="#hybrid">Hybrid working</a> | <a href="#conduct">Conduct</a> |
  <a href="#pay">Pay</a> | <a href="#probation">Probation and notice</a>
</nav>
<main>
<section id="welcome">
  <h2>1. Welcome to Northwind</h2>
  <p>Northwind Demo Ltd builds planning software for logistics companies. We have about 400
  employees in four offices: London (head office), Manchester, Dublin and Berlin.
  Our Chief Executive is Eleanor Marsh.</p>
  <p>Our values are <strong>Be clear</strong>, <strong>Be kind</strong> and
  <strong>Own the outcome</strong>.</p>
</section>
<section id="hours">
  <h2>2. Working hours</h2>
  <p>The standard working week is 37.5 hours, Monday to Friday. Normal office hours are
  09:00 to 17:30 with an unpaid lunch break of one hour.</p>
  <h3>2.1 Flexible hours</h3>
  <p>You may start between 07:30 and 10:00 and finish between 16:00 and 19:00, as long as you
  are available during the <strong>core hours of 10:00 to 16:00</strong>.</p>
</section>
<section id="hybrid">
  <h2>3. Hybrid working</h2>
  <p>Employees spend at least <strong>two days per week in the office</strong>.
  <strong>Tuesday and Thursday</strong> are anchor days when everyone in a team is in the office.
  Other days may be worked from home with your manager's agreement.</p>
  <p>Working from another country is allowed for up to 20 working days per year with HR
  approval. Outside the office, use the NorthConnect VPN (see the Remote Access Guide).</p>
</section>
<section id="conduct">
  <h2>4. Code of conduct</h2>
  <h3>4.1 Dress code</h3>
  <p>Smart casual. Dress for your day: if you are meeting clients, dress as they would.</p>
  <h3>4.2 Gifts and hospitality</h3>
  <p>You may accept gifts worth up to £50. Any gift or hospitality over £50 must be declared to
  your manager and recorded in the gifts register.</p>
  <h3>4.3 Speaking up</h3>
  <p>Concerns about wrongdoing can be raised confidentially at
  speakup@northwind-demo.example.</p>
</section>
<section id="pay">
  <h2>5. Pay and benefits</h2>
  <p>Salaries are paid monthly on the <strong>last working day of the month</strong>. Pay is
  reviewed every year in April. Annual leave is 25 days plus public holidays; details are in
  the <a href="hr_leave_policy.pdf">Leave Policy</a>. Health insurance, pension and other
  benefits are in the <a href="benefits_overview_2026.pdf">Benefits Overview</a>.
  Travel costs are covered by the <a href="travel_expenses_policy.docx">Travel and Expenses
  Policy</a>.</p>
</section>
<section id="probation">
  <h2>6. Probation and notice periods</h2>
  <table>
    <tr><th>Situation</th><th>Notice period</th></tr>
    <tr><td>During probation (first 6 months)</td><td>1 month</td></tr>
    <tr><td>After probation</td><td>3 months</td></tr>
    <tr><td>Directors</td><td>6 months</td></tr>
  </table>
</section>
</main>
<footer>Northwind Demo Ltd | General | Fictional document for testing only.
Questions about this handbook: hr@northwind-demo.example</footer>
</body>
</html>
"""


def make_handbook() -> None:
    (OUT / "employee_handbook.html").write_text(HANDBOOK_HTML, encoding="utf-8")


# --------------------------------------------------------------------------- PNG "scan"
NOTICE_LINES = [
    ("NORTHWIND DEMO LTD", 64),
    ("FACILITIES NOTICE", 52),
    ("", 30),
    ("MANCHESTER OFFICE CLOSURE", 46),
    ("", 30),
    ("The Manchester office (Unit 5, Mill Street) will be", 34),
    ("CLOSED from Friday 15 January 2027 to", 34),
    ("Monday 18 January 2027 (inclusive).", 34),
    ("", 24),
    ("Reason: replacement of both passenger lifts.", 34),
    ("", 24),
    ("All Manchester staff should work from home on", 34),
    ("these days. Meeting rooms are cancelled.", 34),
    ("The office reopens on Tuesday 19 January 2027", 34),
    ("at 08:00.", 34),
    ("", 24),
    ("Questions: Priya Raman, Facilities Manager,", 34),
    ("extension 2210.", 34),
    ("", 40),
    ("Department: General   Ref: FAC-2027-01", 28),
    ("Fictional document for testing only", 28),
]


def make_scanned_notice() -> None:
    rng = random.Random(42)
    w, h = 1240, 1754  # A4 at 150 dpi
    page = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(page)
    y = 140
    for text, size in NOTICE_LINES:
        font = ImageFont.load_default(size=size)
        if text:
            tw = draw.textlength(text, font=font)
            x = (w - tw) / 2 if size >= 46 else 120
            draw.text((x, y), text, fill=20, font=font)
        y += int(size * 1.45)
    draw.rectangle((80, 100, w - 80, y + 40), outline=60, width=4)

    # Make it look scanned: slight tilt, grey paper, speckles, soft blur.
    page = page.rotate(1.3, resample=Image.Resampling.BICUBIC, fillcolor=235, expand=False)
    px = page.load()
    for _ in range(9000):
        x, yy = rng.randrange(w), rng.randrange(h)
        px[x, yy] = rng.choice([90, 140, 170])
    paper = Image.new("L", (w, h), 232)
    page = Image.composite(page, paper, page.point(lambda v: 255 if v < 230 else 0))
    page = page.filter(ImageFilter.GaussianBlur(0.8))
    page.save(OUT / "notice_office_closure_scan.png", optimize=True)


# --------------------------------------------------------------------------- CSV
SALARY_BANDS = [
    # grade, job family, example title, min, max, bonus target %
    ("G1", "Operations", "Office Assistant", 24_000, 30_000, 0),
    ("G2", "Operations", "Office Coordinator", 28_000, 35_000, 0),
    ("G2", "Sales", "Sales Development Rep", 30_000, 36_000, 20),
    ("G3", "Finance", "Accounts Assistant", 32_000, 40_000, 5),
    ("G3", "HR", "HR Advisor", 34_000, 42_000, 5),
    ("G3", "Engineering", "Software Engineer I", 40_000, 48_000, 5),
    ("G4", "Engineering", "Software Engineer II", 52_000, 68_000, 8),
    ("G4", "Sales", "Account Executive", 45_000, 55_000, 30),
    ("G4", "Finance", "Financial Analyst", 44_000, 54_000, 8),
    ("G4", "HR", "HR Business Partner", 46_000, 56_000, 8),
    ("G5", "Engineering", "Senior Software Engineer", 68_000, 85_000, 10),
    ("G5", "Sales", "Senior Account Executive", 58_000, 70_000, 35),
    ("G5", "Finance", "Finance Manager", 58_000, 72_000, 10),
    ("G6", "Engineering", "Staff Engineer", 85_000, 105_000, 12),
    ("G6", "Engineering", "Engineering Manager", 88_000, 108_000, 12),
    ("G6", "HR", "Head of People Operations", 72_000, 88_000, 12),
    ("G7", "Engineering", "Director of Engineering", 110_000, 135_000, 15),
    ("G7", "Finance", "Finance Director", 105_000, 128_000, 15),
    ("G8", "Executive", "Chief Officer", 140_000, 190_000, 25),
]


def make_salary_bands() -> None:
    with (OUT / "salary_bands_2026.csv").open("w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(
            [
                "grade",
                "job_family",
                "example_title",
                "min_gbp",
                "midpoint_gbp",
                "max_gbp",
                "bonus_target_pct",
                "department_owner",
                "confidentiality",
            ]
        )
        for grade, family, title, lo, hi, bonus in SALARY_BANDS:
            wr.writerow(
                [grade, family, title, lo, (lo + hi) // 2, hi, bonus, "HR", "HR restricted"]
            )


# --------------------------------------------------------------------------- XLSX
def _sheet(wb: Workbook, name: str, rows: list[list], first: bool = False) -> None:
    ws = wb.active if first else wb.create_sheet()
    ws.title = name
    for row in rows:
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
    for col in ws.columns:
        width = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(width + 2, 60)
    ws.freeze_panes = "A2"


def _workbook(file: str) -> Workbook:
    meta = DOC[file]
    wb = Workbook()
    wb.properties.title = meta["title"]
    wb.properties.creator = f"{COMPANY} {meta['department']}"
    wb.properties.subject = f"Department: {meta['department']}"
    wb.properties.description = DISCLAIMER
    wb.properties.created = FIXED_DATE
    wb.properties.modified = FIXED_DATE
    return wb


def make_offices() -> None:
    wb = _workbook("office_locations_contacts.xlsx")
    _sheet(
        wb,
        "Offices",
        [
            [
                "Office",
                "Type",
                "Address",
                "Country",
                "Main phone",
                "Desks",
                "Opening hours",
                "Facilities contact",
            ],
            [
                "London",
                "Head office",
                "12 Harbour Row, London EC2A 4XZ",
                "United Kingdom",
                "+44 20 7946 0100",
                220,
                "Mon-Fri 07:00-20:00",
                "Sam Whitfield, ext. 2200",
            ],
            [
                "Manchester",
                "Regional office",
                "Unit 5, Mill Street, Manchester M1 7QZ",
                "United Kingdom",
                "+44 161 496 0200",
                90,
                "Mon-Fri 07:30-19:00",
                "Priya Raman, ext. 2210",
            ],
            [
                "Dublin",
                "Regional office",
                "Floor 3, 40 Quay Road, Dublin 2, D02 XY99",
                "Ireland",
                "+353 1 555 0300",
                60,
                "Mon-Fri 08:00-19:00",
                "Ciara Byrne, ext. 2220",
            ],
            [
                "Berlin",
                "Sales office",
                "Lindenhof 8, 10117 Berlin",
                "Germany",
                "+49 30 5555 0400",
                45,
                "Mon-Fri 08:00-18:30",
                "Jonas Weber, ext. 2230",
            ],
        ],
        first=True,
    )
    _sheet(
        wb,
        "Key Contacts",
        [
            ["Role", "Name", "Department", "Email", "Phone / extension", "Based in"],
            [
                "Chief Executive Officer",
                "Eleanor Marsh",
                "General",
                "eleanor.marsh@northwind-demo.example",
                "ext. 1000",
                "London",
            ],
            [
                "Chief Financial Officer",
                "Tomasz Nowak",
                "Finance",
                "tomasz.nowak@northwind-demo.example",
                "ext. 1100",
                "London",
            ],
            [
                "Finance Director",
                "Grace Adeyemi",
                "Finance",
                "grace.adeyemi@northwind-demo.example",
                "ext. 1110",
                "Manchester",
            ],
            [
                "Head of HR",
                "Aisha Okafor",
                "HR",
                "aisha.okafor@northwind-demo.example",
                "ext. 2100",
                "London",
            ],
            [
                "Head of IT",
                "Daniel Reyes",
                "IT",
                "daniel.reyes@northwind-demo.example",
                "ext. 4300",
                "Manchester",
            ],
            [
                "IT Service Desk",
                "Service Desk team",
                "IT",
                "servicedesk@northwind-demo.example",
                "ext. 4357",
                "All offices",
            ],
            [
                "Information Security Lead",
                "Mei Lin",
                "IT",
                "security@northwind-demo.example",
                "ext. 4310",
                "London",
            ],
            [
                "Data Protection Officer",
                "Robert Hale",
                "General",
                "dpo@northwind-demo.example",
                "ext. 1200",
                "Dublin",
            ],
            [
                "Facilities Manager (London)",
                "Sam Whitfield",
                "General",
                "facilities@northwind-demo.example",
                "ext. 2200",
                "London",
            ],
            [
                "Facilities Manager (Manchester)",
                "Priya Raman",
                "General",
                "facilities@northwind-demo.example",
                "ext. 2210",
                "Manchester",
            ],
        ],
    )
    wb.save(OUT / "office_locations_contacts.xlsx")


def make_holidays() -> None:
    wb = _workbook("company_holidays_2027.xlsx")
    _sheet(
        wb,
        "Public holidays 2027",
        [
            ["Date", "Day", "Holiday", "London & Manchester (UK)", "Dublin (IE)", "Berlin (DE)"],
            ["2027-01-01", "Friday", "New Year's Day", "Yes", "Yes", "Yes"],
            ["2027-02-01", "Monday", "St Brigid's Day", "No", "Yes", "No"],
            ["2027-03-08", "Monday", "International Women's Day", "No", "No", "Yes"],
            ["2027-03-17", "Wednesday", "St Patrick's Day", "No", "Yes", "No"],
            ["2027-03-26", "Friday", "Good Friday", "Yes", "No", "Yes"],
            ["2027-03-29", "Monday", "Easter Monday", "Yes", "Yes", "Yes"],
            ["2027-05-03", "Monday", "Early May bank holiday / May Day", "Yes", "Yes", "No"],
            ["2027-05-06", "Thursday", "Ascension Day", "No", "No", "Yes"],
            ["2027-05-17", "Monday", "Whit Monday", "No", "No", "Yes"],
            ["2027-05-31", "Monday", "Spring bank holiday", "Yes", "No", "No"],
            ["2027-06-07", "Monday", "June bank holiday", "No", "Yes", "No"],
            ["2027-08-02", "Monday", "August bank holiday", "No", "Yes", "No"],
            ["2027-08-30", "Monday", "Summer bank holiday", "Yes", "No", "No"],
            ["2027-10-25", "Monday", "October bank holiday", "No", "Yes", "No"],
            ["2027-12-27", "Monday", "Christmas Day (substitute day)", "Yes", "Yes", "No"],
            [
                "2027-12-28",
                "Tuesday",
                "Boxing Day / St Stephen's Day (substitute day)",
                "Yes",
                "Yes",
                "No",
            ],
        ],
        first=True,
    )
    _sheet(
        wb,
        "Company closure days",
        [
            ["Date", "Day", "Applies to", "Notes"],
            [
                "2027-12-29",
                "Wednesday",
                "All offices",
                "Company closure: extra paid day, not annual leave",
            ],
            [
                "2027-12-30",
                "Thursday",
                "All offices",
                "Company closure: extra paid day, not annual leave",
            ],
            [
                "2027-12-31",
                "Friday",
                "All offices",
                "Company closure: extra paid day, not annual leave",
            ],
        ],
    )
    wb.save(OUT / "company_holidays_2027.xlsx")


# --------------------------------------------------------------------------- manifest
def make_manifest() -> None:
    manifest = {
        "company": COMPANY,
        "note": "All documents are fictional and generated by scripts/make_sample_docs.py.",
        "documents": DOCS,
    }
    with (OUT / "manifest.yaml").open("w", encoding="utf-8") as f:
        yaml.safe_dump(manifest, f, sort_keys=False, allow_unicode=True, width=100)


BUILDERS = [
    make_leave_policy,
    make_travel_policy,
    make_security_deck,
    make_handbook,
    make_scanned_notice,
    make_salary_bands,
    make_offices,
    make_benefits,
    make_procurement,
    make_budget,
    make_hardware,
    make_sla,
    make_onboarding,
    make_vpn_guide,
    make_holidays,
    make_manifest,
]


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for build in BUILDERS:
        build()
    print(f"Wrote {len(DOCS)} documents and manifest.yaml to {OUT}")


if __name__ == "__main__":
    main()
