"""Generate the synthetic sample documents in data/docs (PDF and DOCX).

Everything here is invented for the demo: Larkspur Robotics is a fictional company and
no policy below belongs to a real employer. Run inside the dev image:

    docker compose --profile test run --rm --no-deps --user "$(id -u)" \
        -v "$PWD/data:/app/data" tests python scripts/make_sample_docs.py
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from docx import Document
from docx.shared import Pt
from fpdf import FPDF

OUT = Path(__file__).resolve().parents[1] / "data" / "docs"
COMPANY = "Larkspur Robotics (fictional)"
FIXED_DATE = dt.datetime(2026, 1, 5, 9, 0, tzinfo=dt.UTC)

HANDBOOK: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "1 About this handbook",
        [
            (
                "1.1 Scope",
                "This handbook applies to all employees of Larkspur Robotics in the Rotterdam "
                "and Lisbon offices. Contractors and agency staff are covered by the terms of "
                "their own contracts. Where local law gives employees more favourable terms, "
                "local law applies.",
            ),
            (
                "1.2 Questions and updates",
                "The People team owns this handbook and reviews it every January. Questions "
                "can be sent to the People team through the internal service portal. Changes "
                "are announced on the intranet at least 30 days before they take effect.",
            ),
        ],
    ),
    (
        "2 Working hours and remote work",
        [
            (
                "2.1 Working hours",
                "A full-time working week is 38 hours. Core hours are 10:00 to 15:00 local time "
                "from Monday to Thursday; on Fridays there are no core hours. Outside core hours "
                "employees choose their own start and finish times in agreement with their team.",
            ),
            (
                "2.2 Remote work",
                "Employees may work remotely up to 3 days per week. Working fully remotely "
                "requires written approval from a director. Working from another country is "
                "allowed for at most 20 working days per calendar year and must be approved by "
                "the People team at least 10 working days in advance, because of tax and "
                "insurance rules.",
            ),
            (
                "2.3 Overtime",
                "Overtime must be approved by your manager before it is worked. Approved "
                "overtime is compensated as time off in lieu, hour for hour. At most 40 hours "
                "of time off in lieu can be banked; hours above that limit expire.",
            ),
        ],
    ),
    (
        "3 Leave",
        [
            (
                "3.1 Annual leave",
                "Full-time employees receive 25 days of paid annual leave per calendar year; "
                "part-time employees receive a pro-rata amount. Requests for more than 3 "
                "consecutive days must be made at least 2 weeks in advance. Up to 5 unused "
                "days can be carried over to the next year and must be taken before 31 March; "
                "any other unused days expire on 31 December.",
            ),
            (
                "3.2 Public holidays",
                "Public holidays follow the calendar of the country of the office where the "
                "employee is based. The People team publishes the list for each office in "
                "December for the following year.",
            ),
            (
                "3.3 Sick leave",
                "If you are ill, tell your manager before 10:00 on the first day of absence. "
                "A medical certificate is required from the fourth consecutive day of sick "
                "leave. Sick leave does not reduce your annual leave balance.",
            ),
            (
                "3.4 Parental leave",
                "The primary caregiver of a new child receives 16 weeks of fully paid parental "
                "leave. The secondary caregiver receives 6 weeks of fully paid parental leave. "
                "Parental leave can be taken in one block or in parts within the first 12 "
                "months after the birth or adoption.",
            ),
            (
                "3.5 Special leave",
                "Employees receive 2 days of paid special leave when they move house, once per "
                "calendar year. Bereavement leave is 5 days for the death of a partner, child, "
                "parent or sibling.",
            ),
        ],
    ),
    (
        "4 Expenses",
        [
            (
                "4.1 What can be claimed",
                "Business travel, meals with clients and approved training can be claimed. "
                "Personal expenses, fines and alcohol without a client present cannot be "
                "claimed.",
            ),
            (
                "4.2 Submitting a claim",
                "Submit expense claims in the Ledgerly finance portal within 30 days of the "
                "expense, with an itemised receipt for every item. Claims submitted more than "
                "90 days after the expense are not reimbursed.",
            ),
            (
                "4.3 Limits",
                "Meals with clients are reimbursed up to EUR 60 per person, including tips. "
                "Taxis are allowed when public transport is not practical or after 22:00.",
            ),
            (
                "4.4 Reimbursement",
                "Claims approved by your manager by the 20th of the month are paid with that "
                "month's salary. Claims approved later are paid the following month.",
            ),
        ],
    ),
    (
        "5 Travel",
        [
            (
                "5.1 Booking travel",
                "Book all business travel through the travel desk. Rail is preferred for "
                "journeys under 4 hours. Flights are booked in economy class; business class is "
                "allowed for flights longer than 6 hours with a director's approval.",
            ),
            (
                "5.2 Hotels",
                "Hotel costs are reimbursed up to EUR 180 per night, or EUR 220 per night in "
                "London and Paris.",
            ),
            (
                "5.3 Daily allowance",
                "For business trips with an overnight stay, employees receive a daily allowance "
                "of EUR 45 for meals. Meals already paid by the company or a client are "
                "deducted from the allowance.",
            ),
        ],
    ),
    (
        "6 IT and information security",
        [
            (
                "6.1 Equipment",
                "Every employee receives a laptop, which is replaced every 3 years. Employees "
                "who work from home can order a monitor and peripherals from the IT catalogue "
                "up to EUR 400.",
            ),
            (
                "6.2 Accounts and passwords",
                "Multi-factor authentication is mandatory for all company accounts. Passwords "
                "must be at least 14 characters long and must never be shared, not even with "
                "the IT service desk.",
            ),
            (
                "6.3 Lost or stolen devices",
                "Report a lost or stolen laptop or phone to the IT service desk within 24 hours, "
                "so the device can be locked and wiped remotely. Theft must also be reported to "
                "the police.",
            ),
            (
                "6.4 Data classification",
                "Company information is classified as Public, Internal, Confidential or "
                "Restricted. Restricted information must never be stored on personal devices "
                "or shared outside the company without approval from the security officer.",
            ),
        ],
    ),
    (
        "7 Code of conduct",
        [
            (
                "7.1 Gifts and hospitality",
                "Employees may accept gifts from suppliers or customers worth up to EUR 50. "
                "Gifts above that value must be declined or registered in the gift register "
                "and approved by your manager.",
            ),
            (
                "7.2 Speaking up",
                "Concerns about unethical or illegal behaviour can be reported to your manager, "
                "to the People team or anonymously through the ethics line. Larkspur does not "
                "tolerate retaliation against anyone who reports a concern in good faith.",
            ),
            (
                "7.3 Conflicts of interest",
                "Declare side jobs, investments in suppliers or competitors and close personal "
                "relationships at work to your manager and the People team.",
            ),
        ],
    ),
]

BENEFITS: list[tuple[str, list[str]]] = [
    (
        "Health insurance",
        [
            "Larkspur pays 100% of the premium of the supplementary health insurance plan for "
            "every employee.",
            "Partners and children can be added to the plan at the employee's own cost, with a "
            "15% group discount on their premium.",
        ],
    ),
    (
        "Pension",
        [
            "Larkspur contributes 5% of the base salary to the company pension plan.",
            "If you contribute extra, the company matches your extra contribution up to a "
            "further 3% of base salary. Contributions vest immediately.",
        ],
    ),
    (
        "Learning budget",
        [
            "Every employee has a learning budget of EUR 1,500 per calendar year and 3 study "
            "days for courses, conferences or certifications.",
            "Requests go through your manager. Unused budget does not carry over to the next year.",
        ],
    ),
    (
        "Wellbeing",
        [
            "Larkspur reimburses up to EUR 40 per month for sports or wellness activities, such "
            "as a gym membership, yoga classes or swimming.",
            "Every employee can use 6 free, confidential counselling sessions per year through "
            "the employee assistance programme.",
        ],
    ),
    (
        "Mobility",
        [
            "Public transport costs for commuting are reimbursed in full.",
            "Employees can lease a bicycle or e-bike through the bike lease scheme, paid from "
            "the gross salary. The company does not provide parking spaces or company cars.",
        ],
    ),
    (
        "Home office",
        [
            "After the probation period, employees receive a one-time allowance of EUR 300 for "
            "home-office furniture such as a desk or chair.",
        ],
    ),
]

ELIGIBILITY = [
    ("Benefit", "Who", "From"),
    ("Health insurance", "All employees", "First day"),
    ("Pension", "All employees", "First day"),
    ("Learning budget", "All employees", "First day"),
    ("Home-office allowance", "Employees past probation", "After 2 months"),
]


class HandbookPdf(FPDF):
    """A4 handbook with a running footer (the loader must strip it)."""

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font("Helvetica", size=8)
        self.set_text_color(110)
        self.cell(0, 10, f"{COMPANY} - Employee Handbook 2026 - page {self.page_no()}", align="C")


def make_handbook(path: Path) -> None:
    pdf = HandbookPdf(format="A4")
    pdf.set_creation_date(FIXED_DATE)
    pdf.set_title("Employee Handbook 2026")
    pdf.set_author(COMPANY)
    pdf.set_margins(22, 20, 22)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 22)
    pdf.multi_cell(0, 12, "Employee Handbook 2026", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(
        0, 6, f"{COMPANY}. Version 2026.1, effective 1 January 2026.", new_x="LMARGIN", new_y="NEXT"
    )
    for chapter, sections in HANDBOOK:
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 15)
        pdf.multi_cell(0, 9, chapter, new_x="LMARGIN", new_y="NEXT")
        for heading, body in sections:
            pdf.ln(2)
            pdf.set_font("Helvetica", "B", 12)
            pdf.multi_cell(0, 7, heading, new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", size=11)
            pdf.multi_cell(0, 6, body, new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))


def make_benefits(path: Path) -> None:
    doc = Document()
    doc.core_properties.author = COMPANY
    doc.core_properties.title = "Benefits Guide 2026"
    doc.core_properties.created = FIXED_DATE.replace(tzinfo=None)
    doc.core_properties.modified = FIXED_DATE.replace(tzinfo=None)
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading("Benefits Guide 2026", level=0)
    doc.add_paragraph(f"{COMPANY}. This guide summarises the benefits for employees in 2026.")
    for heading, paragraphs in BENEFITS:
        doc.add_heading(heading, level=1)
        for paragraph in paragraphs:
            doc.add_paragraph(paragraph)
    doc.add_heading("Eligibility", level=1)
    table = doc.add_table(rows=0, cols=3)
    for row in ELIGIBILITY:
        cells = table.add_row().cells
        for cell, value in zip(cells, row, strict=True):
            cell.text = value
    doc.save(str(path))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    make_handbook(OUT / "employee-handbook-2026.pdf")
    make_benefits(OUT / "benefits-guide-2026.docx")
    print("wrote", sorted(p.name for p in OUT.iterdir()))
