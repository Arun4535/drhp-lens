from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.validate import save_or_reject_report, validate_report


def _make_shriram_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "shriram_food_rhp.pdf"
    doc = fitz.open()

    p1 = doc.new_page()
    p1.insert_text((50, 72), "THE OFFER\nOffer for Sale of 52,00,000 Equity Shares\n")

    p2 = doc.new_page()
    p2.insert_text(
        (50, 72),
        "RESTATED CONSOLIDATED STATEMENT OF PROFIT AND LOSS (Rs. in Crores)\n"
        "Particulars FY24 FY25 FY26\n"
        "Revenue from operations 666.05 1,359.45 1,346.15\n"
        "Profit after tax 14.48 42.76 32.35\n",
    )

    p3 = doc.new_page()
    p3.insert_text(
        (50, 72),
        "RESTATED CONSOLIDATED STATEMENT OF ASSETS AND LIABILITIES (Rs. in Crores)\n"
        "Particulars FY24 FY25 FY26\n"
        "EQUITY AND LIABILITIES\n"
        "Non-current liabilities\n"
        "Financial liabilities\n"
        "(i) Borrowings 13.68 202.34 129.64\n"
        "Current liabilities\n"
        "Financial liabilities\n"
        "(i) Borrowings 10.35 20.02 33.19\n",
    )

    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _shriram_report(financials: list[dict]) -> dict:
    return {
        "company_name": "Shriram Food Industry Limited",
        "slug": "shriram-food-industry",
        "filing_type": "RHP",
        "board": "Mainboard",
        "issue_structure": {
            "fresh_issue_cr": None,
            "ofs_cr": None,
            "ofs_shares": 5200000,
            "ofs_percentage": None,
            "objects_summary": ["General corporate purposes"],
            "source_page": 1,
        },
        "financials": financials,
        "litigation": {
            "company_cases_count": None,
            "promoter_cases_count": None,
            "subsidiary_cases_count": None,
            "total_amount_involved_cr": None,
            "source_page": 1,
        },
        "valuation": None,
        "top_risk_factors": [],
    }


def test_shriram_verified_borrowings_sum_passes(tmp_path: Path):
    pdf_path = _make_shriram_pdf(tmp_path)
    report = _shriram_report([
        {
            "fiscal_year": "FY24",
            "revenue_cr": 666.05,
            "pat_cr": 14.48,
            "non_current_borrowings_cr": 13.68,
            "current_borrowings_cr": 10.35,
            "total_debt_cr": 24.03,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
        {
            "fiscal_year": "FY25",
            "revenue_cr": 1359.45,
            "pat_cr": 42.76,
            "non_current_borrowings_cr": 202.34,
            "current_borrowings_cr": 20.02,
            "total_debt_cr": 222.36,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
        {
            "fiscal_year": "FY26",
            "revenue_cr": 1346.15,
            "pat_cr": 32.35,
            "non_current_borrowings_cr": 129.64,
            "current_borrowings_cr": 33.19,
            "total_debt_cr": 162.83,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
    ])

    assert validate_report(report, pdf_path) == []


def test_shriram_earlier_wrong_debt_extraction_is_rejected(tmp_path: Path):
    pdf_path = _make_shriram_pdf(tmp_path)
    # Earlier run extracted current borrowings only (10.35, 20.02, 33.19) instead of totals
    bad_report = _shriram_report([
        {
            "fiscal_year": "FY24",
            "revenue_cr": 666.05,
            "pat_cr": 14.48,
            "total_debt_cr": 10.35,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
        {
            "fiscal_year": "FY25",
            "revenue_cr": 1359.45,
            "pat_cr": 42.76,
            "total_debt_cr": 20.02,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
        {
            "fiscal_year": "FY26",
            "revenue_cr": 1346.15,
            "pat_cr": 32.35,
            "total_debt_cr": 33.19,
            "source_page": 2,
            "balance_sheet_page": 3,
        },
    ])

    errors = validate_report(bad_report, pdf_path)
    assert any("FY24" in e and "borrowings" in e.lower() for e in errors)
    assert any("FY25" in e and "borrowings" in e.lower() for e in errors)
    assert any("FY26" in e and "borrowings" in e.lower() for e in errors)

    out_path = save_or_reject_report(bad_report, pdf_path, data_dir=tmp_path / "data")
    assert out_path == tmp_path / "data" / "rejected" / "shriram-food-industry.json"


def test_mismatched_borrowings_sum_is_rejected(tmp_path: Path):
    pdf_path = _make_shriram_pdf(tmp_path)
    bad_sum_report = _shriram_report([
        {
            "fiscal_year": "FY26",
            "revenue_cr": 1346.15,
            "pat_cr": 32.35,
            "non_current_borrowings_cr": 129.64,
            "current_borrowings_cr": 33.19,
            "total_debt_cr": 33.19,
            "source_page": 2,
            "balance_sheet_page": 3,
        }
    ])

    errors = validate_report(bad_sum_report, pdf_path)
    assert any("FY26" in e and "total_debt_cr" in e for e in errors)