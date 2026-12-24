import re
from pathlib import Path
from typing import Dict, List, Tuple
import pymupdf  # PyMuPDF


# Target sections and how many pages to extract from the start of each section
SECTION_TARGETS: Dict[str, Tuple[List[str], int]] = {
    # "SUMMARY_AND_OFFER": (
    #     ["summary of the offer document", "the offer", "objects of the offer"],
    #     15,
    # ),
    "THE_OFFER": (
        ["summary of the offer document", "the offer"],
        8,
    ),
    "OBJECTS_OF_OFFER": (
        ["objects of the offer"],
        10,
    ),
    "RISK_FACTORS": (
        ["risk factors"],
        20,  # Top ~20 pages hold the most material, SEBI-ordered risks
    ),
    "FINANCIAL_SUMMARY": (
        ["summary of financial information", "restated consolidated financial", "selected financial information"],
        15,
    ),
    "LITIGATION": (
        ["outstanding litigation", "legal and other information"],
        12,
    ),
}


def find_sections_from_toc(doc: pymupdf.Document) -> Dict[str, int]:
    """Try finding 1-indexed start pages from embedded PDF bookmarks."""
    toc = doc.get_toc()  # List of [level, title, page_number]
    found: Dict[str, int] = {}

    if not toc:
        return found

    for _, title, page_num in toc:
        clean_title = title.strip().lower()
        for section_key, (keywords, _) in SECTION_TARGETS.items():
            if section_key not in found and any(kw in clean_title for kw in keywords):
                found[section_key] = page_num
    return found


def find_sections_by_scan(doc: pymupdf.Document, already_found: Dict[str, int]) -> Dict[str, int]:
    """Fallback: scan page headers/first 600 chars if PDF bookmarks are missing."""
    found = dict(already_found)
    missing = [k for k in SECTION_TARGETS if k not in found]
    if not missing:
        return found

    # Skip the first 15 pages (cover + printed TOC) to avoid matching TOC entries
    for page_idx in range(15, len(doc)):
        if not missing:
            break
        top_text = doc[page_idx].get_text("text")[:600].lower()
        top_text = re.sub(r"\s+", " ", top_text)

        for section_key in list(missing):
            keywords, _ = SECTION_TARGETS[section_key]
            if any(kw in top_text for kw in keywords):
                found[section_key] = page_idx + 1  # Convert to 1-indexed
                missing.remove(section_key)

    return found


def slice_drhp(pdf_path: str) -> str:
    """Extract only high-signal sections with explicit [PDF PAGE X] markers."""
    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    print(f"Opened {pdf_path} ({total_pages} pages)")

    sections = find_sections_from_toc(doc)
    sections = find_sections_by_scan(doc, sections)

    print("Detected section start pages:", sections)

    extracted_blocks: List[str] = []
    seen_pages = set()

    # Always include the cover page (Page 1) for company name & filing type
    extracted_blocks.append(f"\n--- [PDF PAGE 1] ---\n{doc[0].get_text('text')}")
    seen_pages.add(1)

    for section_key, (_, max_pages) in SECTION_TARGETS.items():
        start_page = sections.get(section_key)
        if not start_page:
            print(f"Warning: Could not locate section {section_key}")
            continue

        extracted_blocks.append(f"\n========== SECTION: {section_key} ==========\n")
        end_page = min(start_page + max_pages - 1, total_pages)

        for p in range(start_page, end_page + 1):
            if p in seen_pages:
                continue
            seen_pages.add(p)
            page_text = doc[p - 1].get_text("text").strip()
            extracted_blocks.append(f"\n--- [PDF PAGE {p}] ---\n{page_text}")

    doc.close()
    combined = "\n".join(extracted_blocks)
    est_tokens = len(combined) // 4
    print(f"Sliced {len(seen_pages)}/{total_pages} pages (~{est_tokens:,} estimated tokens)")
    return combined


if __name__ == "__main__":
    sample_pdf = "raw_pdfs/Acko drhp.pdf"
    sliced_text = slice_drhp(sample_pdf)

    out_path = Path("data/sliced_preview.txt")
    out_path.write_text(sliced_text, encoding="utf-8")
    print(f"Saved preview to {out_path}")