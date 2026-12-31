import json
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.validate import save_or_reject_report, validate_report


def _make_litigation_pdf(tmp_path: Path, page_text: str) -> Path:
    pdf_path = tmp_path / "litigation_rhp.pdf"
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((50, 72), "THE OFFER\nFresh Issue: Rs. 150.00 crore\n")
    p2 = doc.new_page()
    p2.insert_text((50, 72), page_text)
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _base_litigation_report(litigation_block: dict) -> dict:
    return {
        "company_name": "Sample Engineering Limited",
        "slug": "sample-engineering",
        "filing_type": "RHP",
        "board": "Mainboard",
        "issue_structure": {
            "fresh_issue_cr": 150.0,
            "ofs_cr": None,
            "ofs_shares": None,
            "ofs_percentage": None,
            "objects_summary": ["Working capital"],
            "source_page": 1,
        },
        "financials": [],
        "litigation": litigation_block,
        "valuation": None,
        "top_risk_factors": [],
    }


SUMMARY_TABLE_TEXT = (
    "SUMMARY OF OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS (Rs. in crores)\n"
    "Name of Entity Criminal Tax Civil Total Cases Quantifiable Amount\n"
    "Company 1 2 1 4 8.20\n"
    "Promoters 0 2 1 3 3.10\n"
    "Directors 0 1 0 1 1.15\n"
    "Subsidiaries 0 0 0 0 Nil\n"
    "Total 1 5 2 8 12.45\n"
)


def test_litigation_summary_table_with_parties_and_breakdown_passes(tmp_path: Path):
    pdf_path = _make_litigation_pdf(tmp_path, SUMMARY_TABLE_TEXT)
    report = _base_litigation_report({
        "parties_covered": ["Company", "Promoters", "Directors", "Subsidiaries"],
        "coverage_note": "Covers Company, Promoters, Directors, and Subsidiaries per summary table",
        "company_cases_count": 4,
        "promoter_cases_count": 3,
        "directors_cases_count": 1,
        "subsidiary_cases_count": 0,
        "group_companies_cases_count": None,
        "company_amount_cr": 8.20,
        "promoter_amount_cr": 3.10,
        "directors_amount_cr": 1.15,
        "subsidiary_amount_cr": None,
        "group_companies_amount_cr": None,
        "total_amount_involved_cr": 12.45,
        "source_page": 2,
    })

    assert validate_report(report, pdf_path) == []
    out_path = save_or_reject_report(report, pdf_path, data_dir=tmp_path / "data")
    assert out_path == tmp_path / "data" / "sample-engineering.json"


def test_litigation_missing_parties_covered_is_rejected(tmp_path: Path):
    pdf_path = _make_litigation_pdf(tmp_path, SUMMARY_TABLE_TEXT)
    report = _base_litigation_report({
        "parties_covered": [],
        "company_cases_count": 4,
        "promoter_cases_count": 3,
        "subsidiary_cases_count": 0,
        "total_amount_involved_cr": 12.45,
        "source_page": 2,
    })

    errors = validate_report(report, pdf_path)
    assert any("litigation.parties_covered" in e for e in errors)

    out_path = save_or_reject_report(report, pdf_path, data_dir=tmp_path / "data")
    assert out_path == tmp_path / "data" / "rejected" / "sample-engineering.json"


def test_litigation_subrow_or_uncovered_party_is_rejected(tmp_path: Path):
    subrow_pdf_text = (
        "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS (Rs. in crores)\n"
        "Tax litigation involving Company: 2 cases involving Rs. 3.10 crore\n"
        "Promoter proceedings: 1 case involving Rs. 9.35 crore\n"
        "Total quantifiable amount involved: 12.45\n"
    )
    pdf_path = _make_litigation_pdf(tmp_path, subrow_pdf_text)

    # Sub-row amount (3.10) extracted as total_amount_involved_cr, plus unverified party "Subsidiaries"
    bad_report = _base_litigation_report({
        "parties_covered": ["Company", "Promoters", "Subsidiaries"],
        "company_cases_count": 2,
        "promoter_cases_count": 1,
        "subsidiary_cases_count": None,
        "total_amount_involved_cr": 3.10,
        "source_page": 2,
    })

    errors = validate_report(bad_report, pdf_path)
    assert any("litigation.total_amount_involved_cr" in e for e in errors)
    assert any("litigation.parties_covered" in e and "Subsidiaries" in e for e in errors)


def test_litigation_party_amount_sum_mismatch_is_rejected(tmp_path: Path):
    pdf_path = _make_litigation_pdf(tmp_path, SUMMARY_TABLE_TEXT)
    bad_sum_report = _base_litigation_report({
        "parties_covered": ["Company", "Promoters", "Directors"],
        "company_cases_count": 4,
        "promoter_cases_count": 3,
        "directors_cases_count": 1,
        "company_amount_cr": 8.20,
        "promoter_amount_cr": 3.10,
        "directors_amount_cr": 1.15,
        "total_amount_involved_cr": 8.20,
        "source_page": 2,
    })

    errors = validate_report(bad_sum_report, pdf_path)
    assert any("litigation.total_amount_involved_cr" in e for e in errors)