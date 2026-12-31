import json
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.validate import save_or_reject_report, validate_report


def _make_test_pdf(tmp_path: Path, pages_text: list[str]) -> Path:
    pdf_path = tmp_path / "sample_rhp.pdf"
    doc = fitz.open()
    for text in pages_text:
        page = doc.new_page()
        page.insert_text((50, 72), text)
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _base_report() -> dict:
    return {
        "company_name": "Sample Foods Limited",
        "slug": "sample-foods",
        "filing_type": "RHP",
        "board": "Mainboard",
        "issue_structure": {
            "fresh_issue_cr": 120.79,
            "ofs_cr": 29.64,
            "ofs_shares": 5200000,
            "ofs_percentage": 19.7,
            "objects_summary": ["Repayment of borrowings"],
            "source_page": 1,
        },
        "financials": [
            {
                "fiscal_year": "FY24",
                "revenue_cr": 666.05,
                "pat_cr": 14.48,
                "non_current_borrowings_cr": 13.68,
                "current_borrowings_cr": 10.35,
                "total_debt_cr": 24.03,
                "source_page": 2,
            },
            {
                "fiscal_year": "FY25",
                "revenue_cr": 1359.45,
                "pat_cr": 42.76,
                "non_current_borrowings_cr": 202.34,
                "current_borrowings_cr": 20.02,
                "total_debt_cr": 222.36,
                "source_page": 2,
            },
            {
                "fiscal_year": "FY26",
                "revenue_cr": 1346.15,
                "pat_cr": 32.35,
                "non_current_borrowings_cr": 129.64,
                "current_borrowings_cr": 33.19,
                "total_debt_cr": 162.83,
                "source_page": 2,
            },
        ],
        "litigation": {
            "parties_covered": ["Company", "Promoters"],
            "company_cases_count": 3,
            "promoter_cases_count": 1,
            "subsidiary_cases_count": None,
            "total_amount_involved_cr": 12.45,
            "source_page": 3,
        },
        "valuation": None,
        "top_risk_factors": [],
    }


def test_valid_units_indian_commas_row_and_year_pass(tmp_path: Path):
    page1 = (
        "THE OFFER\n"
        "Fresh Issue aggregating up to Rs. 12,079.00 lakhs\n"
        "Offer for Sale of 52,00,000 Equity Shares aggregating up to Rs. 2,964.00 lakhs\n"
    )
    page2 = (
        "RESTATED CONSOLIDATED FINANCIAL INFORMATION (Rs. in millions)\n"
        "Particulars FY24 FY25 FY26\n"
        "Revenue from operations 6,660.50 13,594.50 13,461.50\n"
        "Profit after tax 144.80 427.60 323.50\n"
        "Non-current borrowings 136.80 2,023.40 1,296.40\n"
        "Current borrowings 103.50 200.20 331.90\n"
    )
    page3 = (
        "OUTSTANDING LITIGATION (Rs. in crores)\n"
        "Litigation against Company: 3 cases; Promoters: 1 case\n"
        "Total quantifiable amount involved: 12.45\n"
    )
    pdf_path = _make_test_pdf(tmp_path, [page1, page2, page3])
    report = _base_report()

    errors = validate_report(report, pdf_path)
    assert errors == []

    data_dir = tmp_path / "data"
    out_path = save_or_reject_report(report, pdf_path, data_dir=data_dir)
    assert out_path == data_dir / "sample-foods.json"
    assert out_path.exists()


def test_wrong_row_or_wrong_year_rejects_to_data_rejected(tmp_path: Path):
    page1 = (
        "THE OFFER\n"
        "Fresh Issue: Rs. 120.79 crore\n"
        "Offer for Sale of 52,00,000 Equity Shares: Rs. 29.64 crore\n"
    )
    page2 = (
        "RESTATED CONSOLIDATED FINANCIAL INFORMATION (Rs. in crore)\n"
        "Particulars FY24 FY25 FY26\n"
        "Revenue from operations 666.05 1,359.45 1,346.15\n"
        "Profit after tax 14.48 42.76 32.35\n"
        "Total borrowings 24.03 222.36 162.83\n"
        "Return on Net Worth (%) 18.10 24.50 33.19\n"
    )
    page3 = "OUTSTANDING LITIGATION\nTotal amount involved: Rs. 12.45 crore (3 company, 1 promoter)\n"
    pdf_path = _make_test_pdf(tmp_path, [page1, page2, page3])

    bad_report = _base_report()
    bad_report["financials"][2]["total_debt_cr"] = 33.19

    errors = validate_report(bad_report, pdf_path)
    assert any("total_debt_cr" in err and "FY26" in err for err in errors)

    data_dir = tmp_path / "data"
    out_path = save_or_reject_report(bad_report, pdf_path, data_dir=data_dir)
    assert out_path == data_dir / "rejected" / "sample-foods.json"
    assert out_path.exists()
    assert not (data_dir / "sample-foods.json").exists()

    rejected_payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert rejected_payload["validation_errors"]


def test_missing_nullable_fields_stay_null_and_do_not_fail(tmp_path: Path):
    page1 = "THE OFFER\nFresh Issue: Rs. 120.79 crore\n"
    pdf_path = _make_test_pdf(tmp_path, [page1])
    report = _base_report()
    report["issue_structure"]["ofs_cr"] = None
    report["issue_structure"]["ofs_shares"] = None
    report["financials"] = []
    report["litigation"]["parties_covered"] = []
    report["litigation"]["company_cases_count"] = None
    report["litigation"]["promoter_cases_count"] = None
    report["litigation"]["subsidiary_cases_count"] = None
    report["litigation"]["total_amount_involved_cr"] = None

    assert validate_report(report, pdf_path) == []