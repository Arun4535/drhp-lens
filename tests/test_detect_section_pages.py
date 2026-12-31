from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.extractor import detect_section_pages


def _build_pdf(tmp_path: Path, name: str, pages: list[str]) -> fitz.Document:
    pdf_path = tmp_path / name
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((50, 72), text)
    doc.save(pdf_path)
    doc.close()
    return fitz.open(pdf_path)


def test_toc_printed_page_numbers_are_converted_to_pdf_page_numbers(tmp_path: Path):
    # Pages 1-6 are front matter (Cover + TOC + Definitions), so printed page 1 = PDF page 7 (offset +6)
    pages = ["RED HERRING PROSPECTUS\nSAMPLE LIMITED"]  # PDF page 1
    pages.append(  # PDF page 2 (TOC with printed page numbers)
        "TABLE OF CONTENTS\n"
        "SECTION II: RISK FACTORS ........................................ 3\n"
        "SECTION IV: THE OFFER ........................................... 7\n"
        "OBJECTS OF THE OFFER ............................................ 9\n"
        "BASIS FOR OFFER PRICE .......................................... 11\n"
        "RESTATED CONSOLIDATED FINANCIAL INFORMATION .................... 15\n"
        "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS ............... 18\n"
    )
    # PDF pages 3-6: Definitions & Abbreviations (printed pages i-iv)
    for idx in range(3, 7):
        pages.append(f"DEFINITIONS AND ABBREVIATIONS\nFront matter page {idx}")

    # Pad up to PDF page 25 and place true section headings at printed_page + 6
    while len(pages) < 25:
        pages.append(f"GENERAL CORPORATE TEXT\nPDF page {len(pages) + 1}")

    pages[8] = "SECTION II: RISK FACTORS\n1. Concentration risk..."  # PDF page 9 (printed 3)
    pages[12] = "SECTION IV: THE OFFER\nFresh Issue and OFS..."  # PDF page 13 (printed 7)
    pages[14] = "OBJECTS OF THE OFFER\n1. Working capital..."  # PDF page 15 (printed 9)
    pages[16] = "BASIS FOR OFFER PRICE\nQualitative and Quantitative Factors..."  # PDF page 17 (printed 11)
    pages[20] = "RESTATED CONSOLIDATED FINANCIAL INFORMATION\nBalance Sheet..."  # PDF page 21 (printed 15)
    pages[23] = "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS\nSummary..."  # PDF page 24 (printed 18)

    doc = _build_pdf(tmp_path, "offset_rhp.pdf", pages)
    try:
        detected = detect_section_pages(doc)
    finally:
        doc.close()

    assert detected["RISK_FACTORS"] == 9
    assert detected["THE_OFFER"] == 13
    assert detected["OBJECTS_OF_OFFER"] == 15
    assert detected["BASIS_FOR_ISSUE_PRICE"] == 17
    assert detected["RESTATED_FINANCIALS"] == 21
    assert detected["LITIGATION"] == 24


def test_wrapped_toc_entry_does_not_match_toc_page_as_body(tmp_path: Path):
    pages = [
        "COVER PAGE",
        (
            "TABLE OF CONTENTS\n"
            "SECTION II: RISK FACTORS .... 2\n"
            "OUTSTANDING LITIGATION AND\n"
            "MATERIAL DEVELOPMENTS .... 5\n"
        ),
        "DEFINITIONS\nFront matter",
        "INDUSTRY OVERVIEW\nBody text",
        "SECTION II: RISK FACTORS\nRisk 1",
        "INDUSTRY CONTINUED\nBody text",
        "REGULATORY FRAMEWORK\nBody text",
        "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS\nLitigation table",
    ]

    doc = _build_pdf(tmp_path, "wrapped_toc.pdf", pages)
    try:
        detected = detect_section_pages(doc)
    finally:
        doc.close()

    assert detected["RISK_FACTORS"] == 5
    assert detected["LITIGATION"] == 8


def test_embedded_pdf_bookmarks_take_precedence(tmp_path: Path):
    pages = [f"Page {i}" for i in range(1, 13)]
    pages[1] = "TABLE OF CONTENTS\nRISK FACTORS .... 2\n"
    pages[9] = "SECTION II: RISK FACTORS\nActual risk section"

    doc = _build_pdf(tmp_path, "bookmarked.pdf", pages)
    doc.set_toc([[1, "Risk Factors", 10]])
    try:
        detected = detect_section_pages(doc)
    finally:
        doc.close()

    assert detected["RISK_FACTORS"] == 10