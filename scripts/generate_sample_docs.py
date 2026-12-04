"""Generate the fictional bank's policy documents used for RAG.

Harbourline Bank is a fictional bank; every figure below is invented for this project.
Output (committed to the repo):
  sample-docs/savings-account-terms.pdf        3 pages
  sample-docs/fees-and-charges-schedule.pdf    3 pages
  sample-docs/loan-eligibility-policy.docx     3 pages (hard page breaks)
  sample-docs/card-dispute-procedure.pdf       3 pages
  sample-docs/privacy-policy.txt               3 pages (form-feed separated)
  sample-docs/demo-new-policy/fixed-deposit-policy.pdf   uploaded live during the demo

Requires: pip install reportlab python-docx
Run:      python scripts/generate_sample_docs.py
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1] / "sample-docs"
BANK = "Harbourline Bank"

# Each document: title, subtitle, pages -> list of (heading, [paragraphs or ("table", rows)])
SAVINGS = {
    "title": f"{BANK} Savings Account - Terms and Conditions",
    "subtitle": "Document SA-TC-2026.2 | Effective 1 April 2026",
    "pages": [
        [
            ("1. Who can open a savings account", [
                "Resident individuals aged 18 years or more may open a savings account in their own name. Minors aged 10 years "
                "or more may open an account operated jointly with a parent or legal guardian.",
                "Know Your Customer (KYC) documents required: Permanent Account Number (PAN) card, plus one proof of identity and "
                "address (Aadhaar, passport, voter ID or driving licence) and a recent photograph.",
                "The initial deposit to open an account is INR 2,500 at metro and urban branches and INR 1,000 at semi-urban "
                "and rural branches.",
            ]),
            ("2. Minimum balance requirement", [
                "Customers must maintain a Monthly Average Balance (MAB), which is the sum of each day's closing balance in a "
                "calendar month divided by the number of days in that month.",
                ("table", [["Branch category", "Required MAB", "Maximum monthly charge if not maintained"],
                           ["Metro and urban", "INR 10,000", "INR 500 + GST"],
                           ["Semi-urban", "INR 5,000", "INR 300 + GST"],
                           ["Rural", "INR 2,500", "INR 150 + GST"]]),
                "The charge for not maintaining the MAB is 6% of the shortfall, subject to the monthly maximum shown above. "
                "Salary accounts and Basic Savings Bank Deposit (BSBD) accounts have no minimum balance requirement.",
            ]),
        ],
        [
            ("3. Interest on savings balances", [
                "Interest is calculated daily on the end-of-day balance and credited quarterly, on 31 March, 30 June, "
                "30 September and 31 December.",
                ("table", [["End-of-day balance", "Interest rate (per annum)"],
                           ["Up to INR 1,00,000", "2.75%"],
                           ["Above INR 1,00,000 up to INR 10,00,000", "3.25%"],
                           ["Above INR 10,00,000", "3.50%"]]),
                "Rates apply to the portion of the balance in each slab. Senior citizens receive the same savings rates; the "
                "additional senior-citizen rate applies only to fixed deposits.",
            ]),
            ("4. Included services", [
                "Each savings account includes a free cheque book of 25 leaves per financial year, free online and mobile "
                "banking, free UPI payments and free monthly e-statements. ATM and card charges are set out in the "
                "Schedule of Fees and Charges.",
            ]),
        ],
        [
            ("5. Inactive and dormant accounts", [
                "An account with no customer-initiated transaction for 12 months is classified as inactive. After 24 months "
                "without a customer-initiated transaction it is classified as dormant. Interest continues to be credited.",
                "To reactivate a dormant account, the customer must submit updated KYC documents at any branch or through "
                "video KYC. Reactivation is free of charge.",
            ]),
            ("6. Nomination", ["Customers may register up to four nominees and may change nominees at any time free of charge."]),
            ("7. Closing the account", [
                "No charge applies if the account is closed within 14 days of opening. An account closed between 15 days and "
                "12 months after opening attracts a closure charge of INR 500 + GST. Closure after 12 months is free.",
            ]),
            ("8. Changes to these terms", [
                f"{BANK} will give at least 30 days' notice by email or SMS before changing any charge or term in this document.",
            ]),
        ],
    ],
}

FEES = {
    "title": f"{BANK} Schedule of Fees and Charges - Retail Banking",
    "subtitle": "Document FEE-2026.07 | Effective 1 July 2026 | GST at 18% applies to all charges",
    "pages": [
        [
            ("A. Debit cards", [
                ("table", [["Service", "Charge"],
                           ["Classic debit card annual fee", "INR 199"],
                           ["Platinum debit card annual fee", "INR 599 (waived if annual card spend is INR 1,50,000 or more)"],
                           ["Card replacement (lost, stolen or damaged)", "INR 249"],
                           ["PIN regeneration", "Free in the mobile app; INR 50 at a branch"]]),
            ]),
            ("B. Overseas and foreign-currency card use", [
                "A cross-currency markup of 3.5% of the transaction amount (plus GST) applies to every card transaction made in "
                "a foreign currency or with a merchant located outside India, including online purchases.",
                "Cash withdrawal at an ATM outside India costs INR 150 per withdrawal plus the 3.5% cross-currency markup. "
                "A balance enquiry at an ATM outside India costs INR 25.",
            ]),
        ],
        [
            ("C. ATM usage in India", [
                f"Five free transactions per month (financial and non-financial) at {BANK} ATMs.",
                "At other banks' ATMs: three free transactions per month in the six metro cities (Mumbai, New Delhi, Chennai, "
                "Kolkata, Bengaluru, Hyderabad) and five free transactions per month elsewhere.",
                "Beyond the free limit: INR 23 per financial transaction and INR 10 per non-financial transaction.",
                "An ATM withdrawal declined because of insufficient balance costs INR 25.",
            ]),
            ("D. Account services", [
                ("table", [["Service", "Charge"],
                           ["SMS alerts", "INR 15 per quarter"],
                           ["Duplicate physical statement", "INR 100 per statement"],
                           ["Stop-payment instruction", "INR 100 per cheque"],
                           ["Cheque returned unpaid - issued by customer (insufficient funds)", "INR 500 per instance"],
                           ["Cheque deposited by customer and returned unpaid", "INR 150 per instance"]]),
            ]),
        ],
        [
            ("E. Payments and transfers", [
                "NEFT, RTGS and IMPS transfers made through internet banking or the mobile app are free. UPI payments are free.",
                ("table", [["NEFT at a branch", "Charge"],
                           ["Up to INR 10,000", "INR 2.50"],
                           ["Above INR 10,000 up to INR 1,00,000", "INR 5"],
                           ["Above INR 1,00,000 up to INR 2,00,000", "INR 15"],
                           ["Above INR 2,00,000", "INR 25"]]),
                "RTGS at a branch: INR 24.50 for INR 2,00,000 to INR 5,00,000 and INR 49.50 above INR 5,00,000.",
            ]),
            ("F. Demand drafts", [
                "Demand draft issue: INR 50 for amounts up to INR 10,000; above that, INR 4 per INR 1,000, with a maximum "
                "charge of INR 12,000 per draft. Demand draft cancellation: INR 150.",
            ]),
        ],
    ],
}

LOAN = {
    "title": f"{BANK} Personal Loan - Eligibility and Documentation Policy",
    "subtitle": "Document PL-POL-2026.3 | Effective 1 May 2026",
    "pages": [
        [
            ("1. Eligibility criteria", [
                "Salaried applicants: age 23 to 58 years at the time of application; minimum net monthly income of INR 25,000 "
                "in metro cities and INR 20,000 elsewhere; at least 2 years of total work experience including at least 1 year "
                "with the current employer.",
                "Self-employed applicants: age 25 to 65 years at loan maturity; minimum annual income of INR 4,00,000 as per the "
                "latest income tax return; at least 3 years of business continuity.",
                "Credit score: a CIBIL score of 720 or above is required. Applications with a score of 700 to 719 are reviewed "
                "case by case and, if approved, priced 1% higher. Applications with a score below 700 are declined.",
                "Total monthly obligations including the new EMI must not exceed 50% of net monthly income (the Fixed "
                "Obligation to Income Ratio, FOIR).",
            ]),
        ],
        [
            ("2. Loan amount, tenure and pricing", [
                "Loan amount: INR 50,000 to INR 25,00,000. Tenure: 12 to 60 months.",
                "Interest rate: 10.75% to 19.00% per annum (reducing balance), based on credit score, income and employer category.",
                "Processing fee: 2% of the loan amount, minimum INR 1,999 and maximum INR 15,000, plus GST.",
            ]),
            ("3. Prepayment and late payment", [
                "Prepayment is allowed only after 12 EMIs have been paid. Full foreclosure between the 13th and 24th EMI attracts a "
                "charge of 4% of the outstanding principal; after 24 EMIs the charge is 2%.",
                "Part-prepayment of up to 25% of the outstanding principal is free once per financial year.",
                "A late payment charge of 2% per month applies to the overdue EMI amount.",
            ]),
        ],
        [
            ("4. Documents required - salaried applicants", [
                "PAN card (mandatory); proof of identity and address (Aadhaar, passport, voter ID or driving licence); salary "
                "slips for the last 3 months; bank statements of the salary account for the last 6 months; Form 16 or income tax "
                "returns for the last 2 years if the loan amount exceeds INR 10,00,000; one passport-size photograph.",
            ]),
            ("5. Documents required - self-employed applicants", [
                "PAN card; proof of identity and address; income tax returns with computation of income for the last 2 years; "
                "audited financial statements if annual turnover exceeds INR 1 crore; bank statements for the last 12 months; "
                "proof of business (GST registration, Udyam registration or shop and establishment licence).",
            ]),
            ("6. Decision and disbursal", [
                "A credit decision is communicated within 2 working days of receiving a complete application. Approved loans are "
                "disbursed within 24 hours of signing the loan agreement.",
            ]),
        ],
    ],
}

DISPUTE = {
    "title": f"{BANK} Card Transaction Dispute Procedure",
    "subtitle": "Document CARD-DSP-2026.1 | Applies to debit and credit cards | Effective 1 January 2026",
    "pages": [
        [
            ("1. How to raise a dispute", [
                "Customers can raise a dispute in the mobile app (Cards > Dispute a transaction), by calling the 24x7 card helpline "
                "on 1800-209-4455, or at any branch using form CD-7.",
                "A dispute must be raised within 75 days of the transaction date. Disputes raised after 75 days cannot be "
                "processed through the card network chargeback process.",
                "Please provide the last four digits of the card, the transaction date, the amount, the merchant name and the "
                "reason for the dispute. For a fraudulent transaction, a signed fraud declaration must reach the bank within "
                "7 days of reporting.",
                "If you suspect fraud, block the card immediately in the mobile app or through the helpline before raising a dispute.",
            ]),
        ],
        [
            ("2. Customer liability for unauthorised electronic transactions", [
                ("table", [["When the customer reports the transaction", "Customer liability"],
                           ["Within 3 working days of receiving the bank's alert", "Zero liability"],
                           ["Within 4 to 7 working days", "Capped at INR 10,000 (savings account debit cards) or INR 25,000 (credit cards with limit up to INR 5,00,000)"],
                           ["After 7 working days", "Decided case by case under the bank's board-approved policy"]]),
                "For unauthorised transactions reported within 7 working days, the bank credits the disputed amount to the account "
                "as a temporary (shadow) credit within 10 working days of the report.",
            ]),
            ("3. Resolution timelines", [
                "Disputes are resolved within 90 days of the report. The customer is updated by SMS and email at each stage.",
                "If a complaint is not resolved within 30 days, the customer may escalate to the Grievance Redressal Officer, and "
                "may then approach the RBI Integrated Ombudsman.",
            ]),
        ],
        [
            ("4. Common dispute types", [
                "ATM cash not dispensed but account debited: the amount is reversed automatically within 5 working days. If it is "
                "not reversed in time, the bank pays compensation of INR 100 per day of delay.",
                "Duplicate charge or wrong amount: provide the charge slip or receipt showing the correct amount.",
                "Goods or services not received: first contact the merchant, then raise the dispute no earlier than 15 days after "
                "the expected delivery date.",
            ]),
            ("5. Fees", [
                "There is no fee to raise a dispute. A request for a copy of a charge slip (retrieval request) costs INR 100 and "
                "is refunded if the dispute is decided in the customer's favour.",
            ]),
        ],
    ],
}

PRIVACY_PAGES = [
    f"""{BANK} Privacy Policy
Document PRIV-2026.1 | Effective 1 February 2026

1. Personal data we collect
We collect identity and contact details (name, date of birth, address, phone number, email), KYC documents (PAN, Aadhaar
or passport details), account and transaction data, device and app usage data, and information from credit information
companies when you apply for credit.

2. How we use personal data
We use personal data to open and operate accounts, process payments, meet legal and regulatory obligations (including
KYC and anti-money-laundering checks), prevent fraud, assess credit applications and, only with your consent, to send
marketing messages.
""",
    """3. Sharing of personal data
We share data only with: regulators and government authorities where the law requires it; credit information companies
(credit bureaus) for credit applications and monthly reporting of loan and card accounts; card networks and payment
systems to process your transactions; and service providers bound by contracts that require confidentiality and security.
We never sell personal data.

4. How long we keep data
We keep account and transaction records for at least 5 years after an account is closed, as required by anti-money-
laundering law, and for up to 10 years after closure where needed for audit, disputes or legal claims. Marketing consent
records are kept for 3 years after consent is withdrawn.

5. Where data is stored and how it is protected
All customer data is stored in data centres located in India. Data is encrypted at rest using AES-256 and in transit
using TLS 1.2 or higher. Access is restricted to staff who need it for their role and is logged.
""",
    """6. Your rights
You may ask for a copy of the personal data we hold about you, ask us to correct inaccurate data, and withdraw consent for
marketing at any time. Correction requests are completed within 15 working days. To stop marketing messages, use the
Privacy settings in the mobile app or send an SMS with the word STOP to 56161.

7. Data breaches
If a personal data breach is likely to harm you, we will notify you within 72 hours of becoming aware of it and tell you
what steps to take.

8. Contact and grievances
Our Data Protection Officer can be contacted at dpo@harbourline.example. We respond to privacy requests and complaints
within 30 days. If you are not satisfied with our response you may escalate to the Grievance Redressal Officer.
""",
]

FIXED_DEPOSIT = {
    "title": f"{BANK} Fixed Deposit - Premature Withdrawal and Renewal Policy",
    "subtitle": "Document FD-POL-2026.4 | Effective 1 December 2026",
    "pages": [
        [
            ("1. Fixed deposit basics", [
                "Fixed deposits (FDs) can be opened for tenures from 7 days to 10 years with a minimum deposit of INR 5,000.",
                "Senior citizens (aged 60 or above) receive an additional 0.50% per annum over the card rate on all FD tenures.",
                "Interest is paid monthly, quarterly or on maturity, as chosen at opening.",
            ]),
            ("2. Premature withdrawal", [
                "A fixed deposit closed before maturity earns interest at the rate applicable for the period it actually remained "
                "with the bank, minus a premature withdrawal penalty of 1% per annum.",
                "For senior citizens with deposits below INR 5,00,000 the penalty is reduced to 0.5% per annum.",
                "No interest is paid on a deposit withdrawn within 7 days of opening.",
                "Five-year tax-saver fixed deposits have a lock-in period of five years and cannot be withdrawn early.",
            ]),
        ],
        [
            ("3. Renewal at maturity", [
                "Unless the customer gives other instructions, a maturing FD is automatically renewed for the same tenure at the "
                "interest rate prevailing on the date of maturity.",
                "If an FD matures without renewal instructions and is paid out, the customer may still renew it within a grace "
                "period of 14 days with interest from the maturity date.",
            ]),
            ("4. Loan against a fixed deposit", [
                "Customers can take a loan or overdraft of up to 90% of the deposit amount. The interest rate is the FD rate plus "
                "2% per annum. Tax-saver FDs are not eligible.",
            ]),
            ("5. Tax", [
                "Tax is deducted at source (TDS) when FD interest exceeds the limit set by income tax law. Customers who are "
                "eligible may submit Form 15G (or Form 15H for senior citizens) at the start of each financial year to avoid TDS.",
            ]),
        ],
    ],
}


def build_pdf(doc: dict, path: Path) -> None:
    styles = getSampleStyleSheet()
    story = [Paragraph(doc["title"], styles["Title"]), Paragraph(doc["subtitle"], styles["Italic"]), Spacer(1, 6 * mm)]
    for page_no, page in enumerate(doc["pages"]):
        if page_no:
            story.append(PageBreak())
        for heading, blocks in page:
            story.append(Paragraph(heading, styles["Heading2"]))
            for block in blocks:
                if isinstance(block, tuple):
                    table = Table(block[1], hAlign="LEFT", colWidths=None)
                    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, "#888888"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                                               ("BACKGROUND", (0, 0), (-1, 0), "#e6ecf5"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
                    story += [table, Spacer(1, 3 * mm)]
                else:
                    story.append(Paragraph(block, styles["BodyText"]))
    SimpleDocTemplate(str(path), pagesize=A4, title=doc["title"], author=BANK,
                      leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm).build(story)


def build_docx(doc: dict, path: Path) -> None:
    d = Document()
    d.core_properties.title = doc["title"]
    d.core_properties.author = BANK
    d.add_heading(doc["title"], level=1)
    d.add_paragraph(doc["subtitle"]).italic = True
    for page_no, page in enumerate(doc["pages"]):
        if page_no:
            d.add_page_break()
        for heading, blocks in page:
            d.add_heading(heading, level=2)
            for block in blocks:
                if isinstance(block, tuple):
                    rows = block[1]
                    table = d.add_table(rows=len(rows), cols=len(rows[0]))
                    table.style = "Table Grid"
                    for r, row in enumerate(rows):
                        for c, value in enumerate(row):
                            table.cell(r, c).text = value
                else:
                    d.add_paragraph(block)
    d.save(path)


def main() -> None:
    ROOT.mkdir(exist_ok=True)
    (ROOT / "demo-new-policy").mkdir(exist_ok=True)
    build_pdf(SAVINGS, ROOT / "savings-account-terms.pdf")
    build_pdf(FEES, ROOT / "fees-and-charges-schedule.pdf")
    build_docx(LOAN, ROOT / "loan-eligibility-policy.docx")
    build_pdf(DISPUTE, ROOT / "card-dispute-procedure.pdf")
    (ROOT / "privacy-policy.txt").write_text("\f".join(PRIVACY_PAGES), encoding="utf-8", newline="\n")
    build_pdf(FIXED_DEPOSIT, ROOT / "demo-new-policy" / "fixed-deposit-policy.pdf")
    for path in sorted(ROOT.rglob("*.*")):
        print(f"{path.relative_to(ROOT.parent)}  {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
