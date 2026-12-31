import logging
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.extractor import build_sliced_context


def _add_wrapped_page(doc: fitz.Document, text: str) -> None:
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(40, 40, 555, 800), text, fontsize=8)


def _make_rhp_with_risk_size(tmp_path: Path, name: str, risk_chars_per_page: int) -> fitz.Document:
    pdf_path = tmp_path / name
    doc = fitz.open()

    # Page 1: Cover
    _add_wrapped_page(doc, "RED HERRING PROSPECTUS\nACME LOGISTICS LIMITED\n")

    # Page 2: Table of Contents (exact PDF pages for clarity)
    _add_wrapped_page(
        doc,
        "TABLE OF CONTENTS\n"
        "RISK FACTORS .... 3\n"
        "THE OFFER .... 8\n"
        "OBJECTS OF THE OFFER .... 10\n"
        "BASIS FOR OFFER PRICE .... 12\n"
        "RESTATED CONSOLIDATED FINANCIAL INFORMATION .... 14\n"
        "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS .... 17\n",
    )

    # Pages 3-7: Risk Factors (wrapped inside MediaBox so PyMuPDF extracts full length)
    filler = "Risk exposure detail text. " * ((risk_chars_per_page // 27) + 1)
    for pg in range(3, 8):
        _add_wrapped_page(
            doc, f"RISK FACTORS\nRisk item on page {pg}\n{filler[:risk_chars_per_page]}"
        )

    # Pages 8-9: The Offer
    for pg in range(8, 10):
        _add_wrapped_page(doc, f"THE OFFER\nOffer details page {pg}\nFresh Issue Rs. 200 Cr")

    # Pages 10-11: Objects of the Offer
    for pg in range(10, 12):
        _add_wrapped_page(doc, f"OBJECTS OF THE OFFER\nObject details page {pg}")

    # Pages 12-13: Basis for Offer Price
    for pg in range(12, 14):
        _add_wrapped_page(doc, f"BASIS FOR OFFER PRICE\nPeer P/E comparison page {pg}")

    # Pages 14-16: Restated Consolidated Financial Information
    for pg in range(14, 17):
        _add_wrapped_page(
            doc,
            f"RESTATED CONSOLIDATED FINANCIAL INFORMATION\n"
            f"Financial statement table page {pg}: Revenue 500 Cr, Borrowings 80 Cr",
        )

    # Pages 17-18: Outstanding Litigation
    for pg in range(17, 19):
        _add_wrapped_page(
            doc,
            f"OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS\n"
            f"Litigation summary table page {pg}: 4 company cases, Rs. 15 Cr",
        )

    doc.save(pdf_path)
    doc.close()
    return fitz.open(pdf_path)


def test_bloated_early_sections_do_not_starve_financials_or_litigation(tmp_path: Path, caplog):
    compact_doc = _make_rhp_with_risk_size(tmp_path, "compact.pdf", risk_chars_per_page=120)
    bloated_doc = _make_rhp_with_risk_size(tmp_path, "bloated.pdf", risk_chars_per_page=4_500)

    try:
        compact_ctx = build_sliced_context(compact_doc, max_chars=8_000)
        with caplog.at_level(logging.WARNING):
            bloated_ctx = build_sliced_context(bloated_doc, max_chars=8_000)
    finally:
        compact_doc.close()
        bloated_doc.close()

    assert len(bloated_ctx) <= 8_000

    # Later sections must retain their budgeted pages even when RISK_FACTORS is 22,500 chars
    for expected_marker in (
        "--- [PAGE 14] ---",
        "--- [PAGE 15] ---",
        "--- [PAGE 17] ---",
        "--- [PAGE 18] ---",
    ):
        assert expected_marker in compact_ctx
        assert expected_marker in bloated_ctx

    # Cut pages in RISK_FACTORS must be logged explicitly
    assert any(
        "[Budget Cut] RISK_FACTORS" in rec.message and "cut pages" in rec.message
        for rec in caplog.records
    )


def test_tight_budget_logs_cuts_for_every_trimmed_section(tmp_path: Path, caplog):
    doc = _make_rhp_with_risk_size(tmp_path, "tight.pdf", risk_chars_per_page=800)
    try:
        with caplog.at_level(logging.WARNING):
            ctx = build_sliced_context(doc, max_chars=1_100)
    finally:
        doc.close()

    assert len(ctx) <= 1_100
    assert "--- [PAGE 14] ---" in ctx
    assert "--- [PAGE 17] ---" in ctx
    assert any("[Budget Cut] RESTATED_FINANCIALS" in rec.message for rec in caplog.records)
    assert any("[Budget Cut] LITIGATION" in rec.message for rec in caplog.records)