import json
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline import sebi_crawler
from pipeline.validate import save_or_reject_report


def _make_shriram_pdf(pdf_path: Path) -> Path:
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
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
        "Non-current liabilities\n"
        "(i) Borrowings 13.68 202.34 129.64\n"
        "Current liabilities\n"
        "(i) Borrowings 10.35 20.02 33.19\n",
    )

    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _bad_report() -> dict:
    return {
        "company_name": "Shriram Food Industry Limited",
        "slug": "shriram-food-industry",
        "filing_type": "RHP",
        "board": "Mainboard",
        "financials": [
            {
                "fiscal_year": "FY26",
                "revenue_cr": 1346.15,
                "pat_cr": 32.35,
                "total_debt_cr": 33.19,
                "source_page": 2,
                "balance_sheet_page": 3,
            }
        ],
        "issue_structure": {
            "fresh_issue_cr": None,
            "ofs_cr": None,
            "ofs_shares": 5200000,
            "ofs_percentage": None,
            "objects_summary": ["General corporate purposes"],
            "source_page": 1,
        },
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


def _valid_report() -> dict:
    return {
        "company_name": "Shriram Food Industry Limited",
        "slug": "shriram-food-industry",
        "filing_type": "RHP",
        "board": "Mainboard",
        "financials": [
            {
                "fiscal_year": "FY26",
                "revenue_cr": 1346.15,
                "pat_cr": 32.35,
                "non_current_borrowings_cr": 129.64,
                "current_borrowings_cr": 33.19,
                "total_debt_cr": 162.83,
                "source_page": 2,
                "balance_sheet_page": 3,
            }
        ],
        "issue_structure": {
            "fresh_issue_cr": None,
            "ofs_cr": None,
            "ofs_shares": 5200000,
            "ofs_percentage": None,
            "objects_summary": ["General corporate purposes"],
            "source_page": 1,
        },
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


def test_bad_report_already_in_data_is_quarantined_and_reextracted(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    raw_dir = tmp_path / "raw_pdfs"
    data_dir.mkdir()
    raw_dir.mkdir()

    pdf_path = _make_shriram_pdf(raw_dir / "shriram-food-industry.pdf")

    # Pre-existing bad report already sitting in data/
    stale_published = data_dir / "shriram-food-industry.json"
    stale_published.write_text(json.dumps(_bad_report(), indent=2), encoding="utf-8")

    feed_path = data_dir / "market_feed.json"
    feed_path.write_text(
        json.dumps({
            "ipos": [
                {
                    "company_name": "Shriram Food Industry Limited",
                    "slug": "shriram-food-industry",
                    "status": "Open",
                    "board": "Mainboard",
                    "price_band": "Rs.52 to Rs.57",
                }
            ]
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(sebi_crawler, "fetch_sebi_candidates", lambda **kwargs: [])
    extract_calls = []

    def fake_extractor(pdf: Path, item: dict) -> dict:
        extract_calls.append(item["slug"])
        return _valid_report()

    monkeypatch.setattr(sebi_crawler, "run_extractor", fake_extractor)

    sebi_crawler.run_crawl(
        active_only=True,
        data_dir=data_dir,
        raw_dir=raw_dir,
        feed_path=feed_path,
        min_cached_pages=1,
    )

    assert extract_calls == ["shriram-food-industry"]
    assert stale_published.exists()
    assert not (data_dir / "rejected" / "shriram-food-industry.json").exists()

    repaired = json.loads(stale_published.read_text(encoding="utf-8"))
    assert repaired["financials"][0]["total_debt_cr"] == 162.83


def test_failed_extraction_unpublishes_and_retries_on_next_run(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    raw_dir = tmp_path / "raw_pdfs"
    data_dir.mkdir()
    raw_dir.mkdir()

    pdf_path = _make_shriram_pdf(raw_dir / "shriram-food-industry.pdf")

    # Seed an older valid report in data/ first to verify a failed re-extraction removes it
    save_or_reject_report(_valid_report(), pdf_path, data_dir=data_dir)
    assert (data_dir / "shriram-food-industry.json").exists()

    feed_path = data_dir / "market_feed.json"
    feed_path.write_text(json.dumps({"ipos": []}), encoding="utf-8")
    monkeypatch.setattr(sebi_crawler, "fetch_sebi_candidates", lambda **kwargs: [])

    # Run 1: force re-extraction, but extractor produces invalid debt (33.19)
    monkeypatch.setattr(sebi_crawler, "run_extractor", lambda pdf, item: _bad_report())
    sebi_crawler.run_crawl(
        force=True,
        data_dir=data_dir,
        raw_dir=raw_dir,
        feed_path=feed_path,
        min_cached_pages=1,
    )

    assert not (data_dir / "shriram-food-industry.json").exists()
    assert (data_dir / "rejected" / "shriram-food-industry.json").exists()

    # Run 2: normal run (without --force) automatically retries the rejected report
    monkeypatch.setattr(sebi_crawler, "run_extractor", lambda pdf, item: _valid_report())
    sebi_crawler.run_crawl(
        data_dir=data_dir,
        raw_dir=raw_dir,
        feed_path=feed_path,
        min_cached_pages=1,
    )

    assert (data_dir / "shriram-food-industry.json").exists()
    assert not (data_dir / "rejected" / "shriram-food-industry.json").exists()